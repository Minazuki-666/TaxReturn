"""帳簿（取引・明細・証憑・科目）の保存と取り出し。

データはすべて data_dir の下に置く。

    data_dir/
      ledger.sqlite3      帳簿データベース
      evidence/YYYY/      取り込んだ証憑ファイル（元ファイルのコピー）
      evidence/_removed/  取引から外した証憑（法定保存期間があるため削除せず退避）

構造：

    取引（transactions）  … 証憑1枚に対応する単位。日付・取引先・合計額を持つ
      └ 明細（transaction_lines）… 科目・摘要・金額・事業割合。1取引に1行以上
    証憑（evidences）      … 取引と 1:1

Amazon の注文のように1枚の領収書に複数の品目が載っている場合は、
取引を1件にして明細を品目ごとに分ける。明細の合計は取引の合計と一致しなければならない。

証憑と取引の 1:1 は DB の制約で保証する。
- evidences.transaction_id に UNIQUE 制約 → 1つの取引に証憑は最大1件
- evidences.sha256 に UNIQUE 制約 → 同じファイルを2つの取引に紐づけられない

関連するモジュール：
- schema.py          … 表の定義と、古い版のデータベースの移行
- models.py          … 取引・明細・科目などのデータの型（ここからも import できる）
- evidence_files.py  … 証憑ファイルの種類・ハッシュ・保存名（ここからも import できる）
"""

from __future__ import annotations

import shutil
import sqlite3
from datetime import date, datetime
from pathlib import Path

from taxreturn.core import depreciation as dep
from taxreturn.core.accounts import BUSINESS_ONLY, Category, IncomeType, Kind
from taxreturn.core.evidence_files import (  # noqa: F401  (ここから import している所のために再エクスポート)
    EVIDENCE_SUFFIXES,
    evidence_filename,
    file_sha256,
    is_evidence_suffix,
)
from taxreturn.core.models import (  # noqa: F401  (同上)
    DEFAULT_INCOME_TYPE,
    Account,
    AssetDraft,
    BreakdownRow,
    Evidence,
    FixedAsset,
    LedgerError,
    Line,
    LineDraft,
    SalarySlip,
    Transaction,
    TransactionDraft,
    YearSettings,
    booked_amount,
    normalize_payer_ref,
)
from taxreturn.core.schema import SCHEMA_VERSION, migrate  # noqa: F401  (SCHEMA_VERSION は再エクスポート)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Ledger:
    DB_NAME = "ledger.sqlite3"
    EVIDENCE_DIR = "evidence"
    REMOVED_DIR = "_removed"

    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.data_dir / self.DB_NAME)
        self.conn.row_factory = sqlite3.Row
        migrate(self.conn)
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._accounts_cache: dict[int, Account] | None = None

    def close(self) -> None:
        self.conn.close()

    # ---------------------------------------------------------------- accounts
    def accounts(self, kind: Kind | None = None, *, include_auto: bool = True,
                 income_type: IncomeType | None = None) -> list[Account]:
        """科目の一覧。income_type に雑所得を渡すと、事業でしか使わない科目（仕入・給料賃金など）を外す。"""
        rows = self.conn.execute("SELECT * FROM accounts ORDER BY sort_order, id").fetchall()
        result = [self._account(r) for r in rows]
        if kind is not None:
            result = [a for a in result if kind.allows(a.category)]
        if not include_auto:
            result = [a for a in result if not a.auto_only]
        if income_type is not None and IncomeType(income_type).is_misc:
            result = [a for a in result if a.code not in BUSINESS_ONLY]
        return result

    def account(self, account_id: int) -> Account:
        if self._accounts_cache is None:
            self._accounts_cache = {a.id: a for a in self.accounts()}
        a = self._accounts_cache.get(account_id)
        if a is None:
            raise LedgerError(f"科目が見つかりません（id={account_id}）")
        return a

    def add_account(self, name: str, category: Category) -> Account:
        """利用者独自の科目を追加する（収支内訳書の空欄に記入する科目）。"""
        name = name.strip()
        if not name:
            raise LedgerError("科目名を入力してください。")
        if category is not Category.EXPENSE:
            raise LedgerError("独自に追加できるのは経費の科目だけです。")
        misc_order = self.conn.execute(
            "SELECT sort_order FROM accounts WHERE code = 'misc'"
        ).fetchone()[0]
        # 雑費の直前（様式の空欄の位置）に並べる
        prev = self.conn.execute(
            "SELECT MAX(sort_order) FROM accounts WHERE sort_order < ?", (misc_order,)
        ).fetchone()[0]
        order = (prev + misc_order) / 2
        try:
            with self.conn:
                cur = self.conn.execute(
                    "INSERT INTO accounts (code, name, category, auto_only, is_system, sort_order)"
                    " VALUES (?, ?, ?, 0, 0, ?)",
                    (f"user_{_now()}_{name}", name, category.value, order),
                )
        except sqlite3.IntegrityError as e:
            raise LedgerError(f"科目「{name}」はすでにあります。") from e
        self._accounts_cache = None
        return self.account(cur.lastrowid)

    @staticmethod
    def _account(r: sqlite3.Row) -> Account:
        return Account(
            id=r["id"],
            code=r["code"],
            name=r["name"],
            category=Category(r["category"]),
            auto_only=bool(r["auto_only"]),
            is_system=bool(r["is_system"]),
        )

    # ------------------------------------------------------------ transactions
    def years(self) -> list[int]:
        """取引のある年分と今年を、新しい順に返す。"""
        rows = self.conn.execute(
            "SELECT DISTINCT year FROM transactions UNION SELECT DISTINCT year FROM salary_slips"
        ).fetchall()
        years = {r[0] for r in rows} | {date.today().year}
        return sorted(years, reverse=True)

    def transactions(self, year: int) -> list[Transaction]:
        rows = self.conn.execute(
            "SELECT * FROM transactions WHERE year = ? ORDER BY tx_date, id", (year,)
        ).fetchall()
        return [self._transaction(r) for r in rows]

    def transaction(self, tx_id: int) -> Transaction:
        row = self.conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        if row is None:
            raise LedgerError(f"取引が見つかりません（id={tx_id}）")
        return self._transaction(row)

    def add_transaction(self, draft: TransactionDraft, evidence_file: Path | None = None) -> int:
        """取引を登録する。証憑ファイルを渡すと同時に紐づける（どちらかが失敗したら両方取り消す）。"""
        self._validate(draft)
        stored: Path | None = None
        try:
            with self.conn:
                now = _now()
                cur = self.conn.execute(
                    "INSERT INTO transactions (tx_date, year, kind, counterparty, total, memo,"
                    " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (*self._header_values(draft), now, now),
                )
                tx_id = cur.lastrowid
                self._insert_lines(tx_id, draft.lines)
                if evidence_file is not None:
                    stored = self._insert_evidence(tx_id, draft, Path(evidence_file))
        except Exception:
            if stored is not None and stored.exists():
                stored.unlink()
            raise
        return tx_id

    def update_transaction(self, tx_id: int, draft: TransactionDraft) -> None:
        self.transaction(tx_id)  # 存在確認
        self._validate(draft)
        with self.conn:
            self.conn.execute(
                "UPDATE transactions SET tx_date = ?, year = ?, kind = ?, counterparty = ?,"
                " total = ?, memo = ?, updated_at = ? WHERE id = ?",
                (*self._header_values(draft), _now(), tx_id),
            )
            self.conn.execute("DELETE FROM transaction_lines WHERE transaction_id = ?", (tx_id,))
            self._insert_lines(tx_id, draft.lines)
        self._rename_evidence(tx_id)

    def delete_transaction(self, tx_id: int) -> None:
        """取引を削除する。紐づいた証憑ファイルは _removed に退避する。"""
        self.transaction(tx_id)
        with self.conn:
            self._detach_evidence(tx_id)
            self.conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))

    def _validate(self, draft: TransactionDraft) -> None:
        if not draft.lines:
            raise LedgerError("明細を1行以上入力してください。")
        for i, ln in enumerate(draft.lines, start=1):
            where = f"明細{i}行目：" if len(draft.lines) > 1 else ""
            if not isinstance(ln.amount, int) or ln.amount <= 0:
                raise LedgerError(f"{where}金額は1円以上の整数で入力してください。")
            if not 0 <= ln.business_ratio <= 100:
                raise LedgerError(f"{where}事業割合は0〜100%で入力してください。")
            account = self.account(ln.account_id)
            if not draft.kind.allows(account.category):
                raise LedgerError(
                    f"{where}取引分類「{draft.kind.label}」では科目「{account.name}」を選べません。"
                )
            if account.auto_only:
                raise LedgerError(
                    f"{where}「{account.name}」は固定資産台帳から自動で計算するため、"
                    "取引としては入力できません。"
                )
        total = draft.resolved_total()
        line_sum = sum(ln.amount for ln in draft.lines)
        if total != line_sum:
            raise LedgerError(
                f"明細の合計（{line_sum:,}円）が証憑の合計（{total:,}円）と一致しません。"
                f"差額は {total - line_sum:,}円 です。"
            )

    @staticmethod
    def _header_values(d: TransactionDraft) -> tuple:
        return (
            d.tx_date.isoformat(),
            d.tx_date.year,
            d.kind.value,
            d.counterparty.strip(),
            d.resolved_total(),
            d.memo.strip(),
        )

    def _insert_lines(self, tx_id: int, lines: list[LineDraft]) -> None:
        self.conn.executemany(
            "INSERT INTO transaction_lines (transaction_id, line_no, account_id, description,"
            " amount, business_ratio) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (tx_id, i, ln.account_id, ln.description.strip(), ln.amount, ln.business_ratio)
                for i, ln in enumerate(lines, start=1)
            ],
        )

    def _transaction(self, r: sqlite3.Row) -> Transaction:
        line_rows = self.conn.execute(
            "SELECT * FROM transaction_lines WHERE transaction_id = ? ORDER BY line_no", (r["id"],)
        ).fetchall()
        lines = tuple(
            Line(
                id=lr["id"],
                line_no=lr["line_no"],
                account=self.account(lr["account_id"]),
                description=lr["description"],
                amount=lr["amount"],
                business_ratio=lr["business_ratio"],
            )
            for lr in line_rows
        )
        return Transaction(
            id=r["id"],
            tx_date=date.fromisoformat(r["tx_date"]),
            kind=Kind(r["kind"]),
            counterparty=r["counterparty"],
            total=r["total"],
            memo=r["memo"],
            lines=lines,
            evidence=self.evidence_for(r["id"]),
        )

    # --------------------------------------------------------------- evidence
    def evidence_for(self, tx_id: int) -> Evidence | None:
        row = self.conn.execute(
            "SELECT * FROM evidences WHERE transaction_id = ?", (tx_id,)
        ).fetchone()
        return Evidence(**dict(row)) if row else None

    def evidence_path(self, ev: Evidence) -> Path:
        """証憑ファイルの場所。データフォルダの evidence の外を指していたら LedgerError。"""
        path = self._safe_evidence_path(ev.stored_path)
        if path is None:
            raise LedgerError(
                f"証憑の保存場所が正しくありません（{ev.stored_path}）。"
                "データが壊れているか、書き換えられている可能性があります。")
        return path

    def _safe_evidence_path(self, stored_path: str) -> Path | None:
        """stored_path が evidence フォルダの中を指すときだけその場所を返す（../ や絶対パスは None）。

        帳簿データベースは他人のバックアップを開くこともあるので、記録されたパスをそのまま信用しない。
        """
        root = (self.data_dir / self.EVIDENCE_DIR).resolve()
        path = self.data_dir / stored_path
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError):
            return None
        return path if root in resolved.parents else None

    def attach_evidence(self, tx_id: int, file: Path | str, *, replace: bool = False) -> Evidence:
        """取引に証憑を紐づける。すでにある場合は replace=True のときだけ差し替える。"""
        tx = self.transaction(tx_id)
        if tx.evidence is not None and not replace:
            raise LedgerError("この取引にはすでに証憑が紐づいています。")
        # 差し替え前に重複を確認しておく（古い証憑を退避した後で失敗しないように）
        self._check_new_file(Path(file))
        stored: Path | None = None
        try:
            with self.conn:
                if tx.evidence is not None:
                    self._detach_evidence(tx_id)
                stored = self._insert_evidence(tx_id, tx, Path(file))
        except Exception:
            if stored is not None and stored.exists():
                stored.unlink()
            raise
        ev = self.evidence_for(tx_id)
        assert ev is not None
        return ev

    def detach_evidence(self, tx_id: int) -> None:
        with self.conn:
            self._detach_evidence(tx_id)

    def find_evidence_by_hash(self, sha256: str) -> Evidence | None:
        row = self.conn.execute("SELECT * FROM evidences WHERE sha256 = ?", (sha256,)).fetchone()
        return Evidence(**dict(row)) if row else None

    def _check_new_file(self, src: Path) -> str:
        """ファイルが存在し、まだどの取引にも紐づいていないことを確かめてハッシュを返す。"""
        if not src.is_file():
            raise LedgerError(f"ファイルが見つかりません: {src}")
        if not is_evidence_suffix(src):
            raise LedgerError(
                f"この種類のファイル（{src.suffix or '拡張子なし'}）は証憑にできません。"
                "写真（JPEG・PNG・HEIC など）か PDF にしてください。")
        digest = file_sha256(src)
        dup = self.find_evidence_by_hash(digest)
        if dup is not None:
            other = self.transaction(dup.transaction_id)
            raise LedgerError(
                "同じファイルがすでに別の取引の証憑として登録されています"
                f"（{other.tx_date.isoformat()} {other.counterparty or other.account_label}"
                f" {other.total:,}円）。"
            )
        return digest

    def _evidence_relpath(self, tx: Transaction | TransactionDraft, suffix: str,
                          current: str | None = None) -> Path:
        """証憑の保存先。同じ名前の別のファイルがあれば _2, _3 … を付ける（current は今の自分の場所）。"""
        if isinstance(tx, Transaction):
            total = tx.total
            accounts = [(ln.account.name, ln.amount) for ln in tx.lines]
        else:
            total = tx.resolved_total()
            accounts = [(self.account(ln.account_id).name, ln.amount) for ln in tx.lines]
        folder = Path(self.EVIDENCE_DIR) / str(tx.tx_date.year)
        number = 1
        while True:
            rel = folder / evidence_filename(tx.tx_date, tx.counterparty.strip(), total, accounts, suffix, number)
            taken = self.conn.execute(
                "SELECT 1 FROM evidences WHERE lower(stored_path) = lower(?)", (rel.as_posix(),)).fetchone()
            if rel.as_posix() == current or not (taken or (self.data_dir / rel).exists()):
                return rel
            number += 1

    def _insert_evidence(self, tx_id: int, tx: Transaction | TransactionDraft, src: Path) -> Path:
        """証憑をコピーして DB に登録する。呼び出し側の DB トランザクション内で使う。"""
        digest = self._check_new_file(src)
        rel = self._evidence_relpath(tx, src.suffix)
        dest = self.data_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        self.conn.execute(
            "INSERT INTO evidences (transaction_id, sha256, stored_path, original_name, size, added_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (tx_id, digest, rel.as_posix(), src.name, dest.stat().st_size, _now()),
        )
        return dest

    def _rename_evidence(self, tx_id: int) -> None:
        """取引の日付・取引先・金額が変わったら、証憑の保存名も合わせる。"""
        tx = self.transaction(tx_id)
        ev = tx.evidence
        if ev is None:
            return
        old = self._safe_evidence_path(ev.stored_path)
        if old is None:  # evidence の外を指す記録は動かさない（よそのファイルを動かさないため）
            return
        rel = self._evidence_relpath(tx, old.suffix, current=ev.stored_path)
        if rel.as_posix() == ev.stored_path or not old.exists():
            return
        new = self.data_dir / rel
        new.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old), new)
        try:
            with self.conn:
                self.conn.execute(
                    "UPDATE evidences SET stored_path = ? WHERE id = ?", (rel.as_posix(), ev.id)
                )
        except Exception:
            shutil.move(str(new), old)
            raise

    def rename_all_evidence(self) -> int:
        """すべての証憑の保存名を今の命名規則に合わせる（古い形式の名前を直す）。直した数を返す。"""
        ids = [r[0] for r in self.conn.execute("SELECT transaction_id FROM evidences ORDER BY id")]
        changed = 0
        for tx_id in ids:
            before = self.evidence_for(tx_id)
            self._rename_evidence(tx_id)
            after = self.evidence_for(tx_id)
            changed += before is not None and after is not None and before.stored_path != after.stored_path
        return changed

    def _detach_evidence(self, tx_id: int) -> None:
        ev = self.evidence_for(tx_id)
        if ev is None:
            return
        self.conn.execute("DELETE FROM evidences WHERE id = ?", (ev.id,))
        src = self._safe_evidence_path(ev.stored_path)
        if src is not None and src.exists():
            removed = self.data_dir / self.EVIDENCE_DIR / self.REMOVED_DIR
            removed.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d%H%M%S")
            shutil.move(str(src), removed / f"{stamp}-{src.name}")

    # ---------------------------------------------------------- year settings
    def year_settings(self, year: int) -> YearSettings:
        """年ごとの入力値。未入力なら、期首棚卸高に前年の期末棚卸高を、所得区分に前年の区分を入れて返す。"""
        row = self.conn.execute("SELECT * FROM year_settings WHERE year = ?", (year,)).fetchone()
        if row is not None:
            return YearSettings(row["year"], row["opening_inventory"], row["closing_inventory"],
                                row["family_deduction"], IncomeType(row["income_type"]))
        prev = self.conn.execute(
            "SELECT closing_inventory, income_type FROM year_settings WHERE year = ?", (year - 1,)
        ).fetchone()
        if prev is None:
            return YearSettings(year)
        return YearSettings(year, opening_inventory=prev[0], income_type=IncomeType(prev[1]))

    def save_year_settings(self, s: YearSettings) -> None:
        for name in ("opening_inventory", "closing_inventory", "family_deduction"):
            if getattr(s, name) < 0:
                raise LedgerError("金額は0円以上で入力してください。")
        with self.conn:
            self.conn.execute(
                "INSERT INTO year_settings (year, opening_inventory, closing_inventory,"
                " family_deduction, income_type, updated_at) VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(year) DO UPDATE SET opening_inventory = excluded.opening_inventory,"
                " closing_inventory = excluded.closing_inventory,"
                " family_deduction = excluded.family_deduction,"
                " income_type = excluded.income_type, updated_at = excluded.updated_at",
                (s.year, s.opening_inventory, s.closing_inventory, s.family_deduction,
                 IncomeType(s.income_type).value, _now()),
            )

    def set_income_type(self, year: int, income_type: IncomeType) -> None:
        s = self.year_settings(year)
        s.income_type = income_type
        self.save_year_settings(s)

    # ---------------------------------------------------------- salary slips
    def salary_slips(self, year: int) -> list[SalarySlip]:
        rows = self.conn.execute(
            "SELECT * FROM salary_slips WHERE year = ? ORDER BY payment DESC, id", (year,)
        ).fetchall()
        return [self._slip(r) for r in rows]

    def salary_slip(self, slip_id: int) -> SalarySlip:
        row = self.conn.execute("SELECT * FROM salary_slips WHERE id = ?", (slip_id,)).fetchone()
        if row is None:
            raise LedgerError("源泉徴収票が見つかりません。")
        return self._slip(row)

    @staticmethod
    def _slip(r: sqlite3.Row) -> SalarySlip:
        return SalarySlip(r["id"], r["year"], r["payer"], r["payment"], r["withholding"],
                          r["social_insurance"], r["memo"], r["payer_ref"])

    @staticmethod
    def _check_slip(s: SalarySlip) -> None:
        if not s.payer.strip():
            raise LedgerError("支払者（勤務先）を入力してください。")
        if min(s.payment, s.withholding, s.social_insurance) < 0:
            raise LedgerError("金額は0円以上で入力してください。")
        if s.payment <= 0:
            raise LedgerError("支払金額を入力してください。")
        if s.withholding > s.payment or s.social_insurance > s.payment:
            raise LedgerError("源泉徴収税額・社会保険料等の金額が支払金額を超えています。")
        ref = normalize_payer_ref(s.payer_ref)
        if ref.isdigit() and len(ref) != 13:
            raise LedgerError("法人番号は13桁の数字です。法人番号がわからない場合は、支払者の所在地（住所）を入力してください。")

    def add_salary_slip(self, s: SalarySlip) -> int:
        self._check_slip(s)
        now = _now()
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO salary_slips (year, payer, payment, withholding, social_insurance, memo,"
                " payer_ref, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (s.year, s.payer.strip(), s.payment, s.withholding, s.social_insurance, s.memo,
                 normalize_payer_ref(s.payer_ref), now, now),
            )
        return cur.lastrowid

    def update_salary_slip(self, s: SalarySlip) -> None:
        if s.id is None:
            raise LedgerError("更新する源泉徴収票が指定されていません。")
        self._check_slip(s)
        with self.conn:
            self.conn.execute(
                "UPDATE salary_slips SET year = ?, payer = ?, payment = ?, withholding = ?,"
                " social_insurance = ?, memo = ?, payer_ref = ?, updated_at = ? WHERE id = ?",
                (s.year, s.payer.strip(), s.payment, s.withholding, s.social_insurance, s.memo,
                 normalize_payer_ref(s.payer_ref), _now(), s.id),
            )

    def delete_salary_slip(self, slip_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM salary_slips WHERE id = ?", (slip_id,))

    # ---------------------------------------------------------------- assets
    def assets(self, year: int | None = None) -> list[FixedAsset]:
        """固定資産の一覧。year を渡すと、その年に台帳に載る（償却が残っている・その年に使い始めた）資産だけ。"""
        rows = self.conn.execute(
            "SELECT * FROM fixed_assets ORDER BY start_date, id"
        ).fetchall()
        result = [self._asset(r) for r in rows]
        if year is not None:
            result = [a for a in result if a.for_year(year) is not None]
        return result

    def asset(self, asset_id: int) -> FixedAsset:
        row = self.conn.execute("SELECT * FROM fixed_assets WHERE id = ?", (asset_id,)).fetchone()
        if row is None:
            raise LedgerError(f"固定資産が見つかりません（id={asset_id}）")
        return self._asset(row)

    def add_asset(self, draft: AssetDraft) -> int:
        self._validate_asset(draft)
        now = _now()
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO fixed_assets (name, quantity, acquired_date, start_date, cost, method,"
                " useful_life, business_ratio, disposed_date, transaction_id, memo, created_at,"
                " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*self._asset_values(draft), now, now),
            )
        return cur.lastrowid

    def update_asset(self, asset_id: int, draft: AssetDraft) -> None:
        self.asset(asset_id)
        self._validate_asset(draft)
        with self.conn:
            self.conn.execute(
                "UPDATE fixed_assets SET name = ?, quantity = ?, acquired_date = ?, start_date = ?,"
                " cost = ?, method = ?, useful_life = ?, business_ratio = ?, disposed_date = ?,"
                " transaction_id = ?, memo = ?, updated_at = ? WHERE id = ?",
                (*self._asset_values(draft), _now(), asset_id),
            )

    def delete_asset(self, asset_id: int) -> None:
        self.asset(asset_id)
        with self.conn:
            self.conn.execute("DELETE FROM fixed_assets WHERE id = ?", (asset_id,))

    def asset_purchases(self, *, unregistered_only: bool = True) -> list[tuple[Transaction, int]]:
        """「固定資産の購入」の明細を含む取引と、その明細の金額の合計。

        unregistered_only のときは、まだ台帳に登録した資産の取得価額の合計が届いていない取引だけ。
        """
        rows = self.conn.execute(
            "SELECT l.transaction_id AS tx_id, SUM(l.amount) AS amount"
            " FROM transaction_lines l JOIN accounts a ON a.id = l.account_id"
            " WHERE a.category = 'asset' GROUP BY l.transaction_id"
        ).fetchall()
        result = []
        for r in rows:
            registered = self.conn.execute(
                "SELECT COALESCE(SUM(cost), 0) FROM fixed_assets WHERE transaction_id = ?",
                (r["tx_id"],),
            ).fetchone()[0]
            if unregistered_only and registered >= r["amount"]:
                continue
            result.append((self.transaction(r["tx_id"]), r["amount"] - registered))
        result.sort(key=lambda x: (x[0].tx_date, x[0].id))
        return result

    def _validate_asset(self, d: AssetDraft) -> None:
        if not d.name.strip():
            raise LedgerError("資産の名称を入力してください。")
        if d.start_date is not None and d.start_date < d.acquired_date:
            raise LedgerError("使い始めた日は取得日以降にしてください。")
        try:
            dep.validate(d.spec())
        except ValueError as e:
            raise LedgerError(str(e)) from e
        if d.transaction_id is not None:
            tx = self.transaction(d.transaction_id)
            if tx.kind is not Kind.EXPENSE:
                raise LedgerError("購入取引には支出の取引を選んでください。")

    @staticmethod
    def _asset_values(d: AssetDraft) -> tuple:
        return (
            d.name.strip(),
            d.quantity.strip(),
            d.acquired_date.isoformat(),
            (d.start_date or d.acquired_date).isoformat(),
            d.cost,
            d.method.value,
            d.useful_life if d.method is dep.Method.STRAIGHT else None,
            d.business_ratio,
            d.disposed_date.isoformat() if d.disposed_date else None,
            d.transaction_id,
            d.memo.strip(),
        )

    @staticmethod
    def _asset(r: sqlite3.Row) -> FixedAsset:
        return FixedAsset(
            id=r["id"],
            name=r["name"],
            quantity=r["quantity"],
            acquired_date=date.fromisoformat(r["acquired_date"]),
            start_date=date.fromisoformat(r["start_date"]),
            cost=r["cost"],
            method=dep.Method(r["method"]),
            useful_life=r["useful_life"],
            business_ratio=r["business_ratio"],
            disposed_date=date.fromisoformat(r["disposed_date"]) if r["disposed_date"] else None,
            transaction_id=r["transaction_id"],
            memo=r["memo"],
        )

    def depreciation_total(self, year: int) -> int:
        """その年の減価償却費（必要経費算入額）の合計。"""
        return sum(row.expensed for a in self.assets() if (row := a.for_year(year)) is not None)

    # ----------------------------------------------------------------- totals
    def totals(self, year: int) -> dict[str, int]:
        """年分の合計（事業割合を反映した計上額）。

        expense には固定資産の購入を含めず、代わりに減価償却費（depreciation）を含める。
        asset_purchases は固定資産の購入額（参考）。
        """
        result = {"income": 0, "expense": 0, "depreciation": 0, "asset_purchases": 0,
                  "count": 0, "missing_evidence": 0}
        for tx in self.transactions(year):
            for ln in tx.lines:
                if ln.account.category is Category.INCOME:
                    result["income"] += ln.booked_amount
                elif ln.account.category is Category.ASSET:
                    result["asset_purchases"] += ln.amount
                else:
                    result["expense"] += ln.booked_amount
            result["count"] += 1
            if tx.evidence is None:
                result["missing_evidence"] += 1
        result["depreciation"] = self.depreciation_total(year)
        result["expense"] += result["depreciation"]
        return result

    def breakdown(self, year: int, kind: Kind = Kind.EXPENSE) -> list[BreakdownRow]:
        """科目ごとの計上額。経費は収支内訳書の並び順で、減価償却費を含む。金額0の科目は除く。"""
        amounts: dict[int, int] = {}
        counts: dict[int, int] = {}
        for tx in self.transactions(year):
            for ln in tx.lines:
                if ln.account.category is Category.ASSET or not kind.allows(ln.account.category):
                    continue
                amounts[ln.account.id] = amounts.get(ln.account.id, 0) + ln.booked_amount
                counts[ln.account.id] = counts.get(ln.account.id, 0) + 1
        if kind is Kind.EXPENSE:
            depr = [row for a in self.assets() if (row := a.for_year(year)) is not None]
            dep_account = next(a for a in self.accounts() if a.code == "depreciation")
            total_dep = sum(row.expensed for row in depr)
            if total_dep:
                amounts[dep_account.id] = total_dep
                counts[dep_account.id] = len(depr)
        grand = sum(amounts.values())
        rows = []
        for a in self.accounts(kind):
            if amounts.get(a.id):
                rows.append(BreakdownRow(a, amounts[a.id], counts[a.id], amounts[a.id] / grand))
        return rows
