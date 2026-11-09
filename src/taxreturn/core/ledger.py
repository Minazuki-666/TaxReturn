"""帳簿（取引・証憑・科目）の保存と取り出し。

データはすべて data_dir の下に置く。

    data_dir/
      ledger.sqlite3      帳簿データベース
      evidence/YYYY/      取り込んだ証憑ファイル（元ファイルのコピー）
      evidence/_removed/  取引から外した証憑（法定保存期間があるため削除せず退避）

証憑と取引は 1:1 で対応させる。
- evidences.transaction_id に UNIQUE 制約 → 1つの取引に証憑は最大1件
- evidences.sha256 に UNIQUE 制約 → 同じファイルを2つの取引に紐づけられない
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from taxreturn.core.accounts import DEFAULT_ACCOUNTS, Category, Kind

SCHEMA_VERSION = 1

_SCHEMA_V1 = """
CREATE TABLE accounts (
    id          INTEGER PRIMARY KEY,
    code        TEXT    NOT NULL UNIQUE,
    name        TEXT    NOT NULL UNIQUE,
    category    TEXT    NOT NULL CHECK (category IN ('income', 'cost', 'expense')),
    auto_only   INTEGER NOT NULL DEFAULT 0,
    is_system   INTEGER NOT NULL DEFAULT 0,
    sort_order  REAL    NOT NULL
);

CREATE TABLE transactions (
    id              INTEGER PRIMARY KEY,
    tx_date         TEXT    NOT NULL,              -- YYYY-MM-DD
    year            INTEGER NOT NULL,              -- 年分（tx_date の年）
    kind            TEXT    NOT NULL CHECK (kind IN ('income', 'expense')),
    account_id      INTEGER NOT NULL REFERENCES accounts(id),
    description     TEXT    NOT NULL DEFAULT '',   -- 摘要
    counterparty    TEXT    NOT NULL DEFAULT '',   -- 取引先
    amount          INTEGER NOT NULL CHECK (amount > 0),  -- 支払/受取の総額（円）
    business_ratio  INTEGER NOT NULL DEFAULT 100
                    CHECK (business_ratio BETWEEN 0 AND 100), -- 事業割合（家事按分, %）
    memo            TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    CHECK (year = CAST(substr(tx_date, 1, 4) AS INTEGER))
);
CREATE INDEX idx_transactions_year ON transactions(year, tx_date);

CREATE TABLE evidences (
    id              INTEGER PRIMARY KEY,
    transaction_id  INTEGER NOT NULL UNIQUE REFERENCES transactions(id) ON DELETE RESTRICT,
    sha256          TEXT    NOT NULL UNIQUE,
    stored_path     TEXT    NOT NULL,              -- data_dir からの相対パス
    original_name   TEXT    NOT NULL,
    size            INTEGER NOT NULL,
    added_at        TEXT    NOT NULL
);
"""


class LedgerError(Exception):
    """利用者に見せてよい入力エラー。"""


@dataclass(frozen=True)
class Account:
    id: int
    code: str
    name: str
    category: Category
    auto_only: bool
    is_system: bool


@dataclass(frozen=True)
class Evidence:
    id: int
    transaction_id: int
    sha256: str
    stored_path: str
    original_name: str
    size: int
    added_at: str


@dataclass
class TransactionDraft:
    """入力画面から渡される、保存前の取引。"""

    tx_date: date
    kind: Kind
    account_id: int
    amount: int
    description: str = ""
    counterparty: str = ""
    business_ratio: int = 100
    memo: str = ""


@dataclass(frozen=True)
class Transaction:
    id: int
    tx_date: date
    kind: Kind
    account: Account
    description: str
    counterparty: str
    amount: int
    business_ratio: int
    memo: str
    evidence: Evidence | None = field(default=None)

    @property
    def booked_amount(self) -> int:
        """収支内訳書に計上する金額（総額 × 事業割合、1円未満切り捨て）。"""
        return booked_amount(self.amount, self.business_ratio)


def booked_amount(amount: int, business_ratio: int) -> int:
    return amount * business_ratio // 100


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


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
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._migrate()

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------ schema
    def _migrate(self) -> None:
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise LedgerError(
                "このデータは新しいバージョンのソフトで作成されています。ソフトを更新してください。"
            )
        if version < 1:
            with self.conn:
                self.conn.executescript(_SCHEMA_V1)
                self.conn.executemany(
                    "INSERT INTO accounts (code, name, category, auto_only, is_system, sort_order)"
                    " VALUES (?, ?, ?, ?, 1, ?)",
                    [
                        (a.code, a.name, a.category.value, int(a.auto_only), (i + 1) * 10)
                        for i, a in enumerate(DEFAULT_ACCOUNTS)
                    ],
                )
                self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    # ---------------------------------------------------------------- accounts
    def accounts(self, kind: Kind | None = None, *, include_auto: bool = True) -> list[Account]:
        rows = self.conn.execute("SELECT * FROM accounts ORDER BY sort_order, id").fetchall()
        result = [self._account(r) for r in rows]
        if kind is not None:
            result = [a for a in result if kind.allows(a.category)]
        if not include_auto:
            result = [a for a in result if not a.auto_only]
        return result

    def account(self, account_id: int) -> Account:
        row = self.conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if row is None:
            raise LedgerError(f"科目が見つかりません（id={account_id}）")
        return self._account(row)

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
        rows = self.conn.execute("SELECT DISTINCT year FROM transactions").fetchall()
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
                    "INSERT INTO transactions (tx_date, year, kind, account_id, description,"
                    " counterparty, amount, business_ratio, memo, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*self._draft_values(draft), now, now),
                )
                tx_id = cur.lastrowid
                if evidence_file is not None:
                    stored = self._insert_evidence(tx_id, draft.tx_date, Path(evidence_file))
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
                "UPDATE transactions SET tx_date = ?, year = ?, kind = ?, account_id = ?,"
                " description = ?, counterparty = ?, amount = ?, business_ratio = ?, memo = ?,"
                " updated_at = ? WHERE id = ?",
                (*self._draft_values(draft), _now(), tx_id),
            )

    def delete_transaction(self, tx_id: int) -> None:
        """取引を削除する。紐づいた証憑ファイルは _removed に退避する。"""
        self.transaction(tx_id)
        with self.conn:
            self._detach_evidence(tx_id)
            self.conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))

    def _validate(self, draft: TransactionDraft) -> None:
        if not isinstance(draft.amount, int) or draft.amount <= 0:
            raise LedgerError("金額は1円以上の整数で入力してください。")
        if not 0 <= draft.business_ratio <= 100:
            raise LedgerError("事業割合は0〜100%で入力してください。")
        account = self.account(draft.account_id)
        if not draft.kind.allows(account.category):
            raise LedgerError(
                f"取引分類「{draft.kind.label}」では科目「{account.name}」を選べません。"
            )
        if account.auto_only:
            raise LedgerError(
                f"「{account.name}」は固定資産台帳から自動で計算するため、取引としては入力できません。"
            )

    @staticmethod
    def _draft_values(d: TransactionDraft) -> tuple:
        return (
            d.tx_date.isoformat(),
            d.tx_date.year,
            d.kind.value,
            d.account_id,
            d.description.strip(),
            d.counterparty.strip(),
            d.amount,
            d.business_ratio,
            d.memo.strip(),
        )

    def _transaction(self, r: sqlite3.Row) -> Transaction:
        return Transaction(
            id=r["id"],
            tx_date=date.fromisoformat(r["tx_date"]),
            kind=Kind(r["kind"]),
            account=self.account(r["account_id"]),
            description=r["description"],
            counterparty=r["counterparty"],
            amount=r["amount"],
            business_ratio=r["business_ratio"],
            memo=r["memo"],
            evidence=self.evidence_for(r["id"]),
        )

    # --------------------------------------------------------------- evidence
    def evidence_for(self, tx_id: int) -> Evidence | None:
        row = self.conn.execute(
            "SELECT * FROM evidences WHERE transaction_id = ?", (tx_id,)
        ).fetchone()
        return Evidence(**dict(row)) if row else None

    def evidence_path(self, ev: Evidence) -> Path:
        return self.data_dir / ev.stored_path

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
                stored = self._insert_evidence(tx_id, tx.tx_date, Path(file))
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
        digest = file_sha256(src)
        dup = self.find_evidence_by_hash(digest)
        if dup is not None:
            other = self.transaction(dup.transaction_id)
            raise LedgerError(
                "同じファイルがすでに別の取引の証憑として登録されています"
                f"（{other.tx_date.isoformat()} {other.account.name} {other.amount:,}円）。"
            )
        return digest

    def _insert_evidence(self, tx_id: int, tx_date: date, src: Path) -> Path:
        """証憑をコピーして DB に登録する。呼び出し側の DB トランザクション内で使う。"""
        digest = self._check_new_file(src)
        rel = Path(self.EVIDENCE_DIR) / str(tx_date.year) / (
            f"{tx_date.strftime('%Y%m%d')}-{digest[:12]}{src.suffix.lower()}"
        )
        dest = self.data_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        self.conn.execute(
            "INSERT INTO evidences (transaction_id, sha256, stored_path, original_name, size, added_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (tx_id, digest, rel.as_posix(), src.name, dest.stat().st_size, _now()),
        )
        return dest

    def _detach_evidence(self, tx_id: int) -> None:
        ev = self.evidence_for(tx_id)
        if ev is None:
            return
        self.conn.execute("DELETE FROM evidences WHERE id = ?", (ev.id,))
        src = self.evidence_path(ev)
        if src.exists():
            removed = self.data_dir / self.EVIDENCE_DIR / self.REMOVED_DIR
            removed.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d%H%M%S")
            shutil.move(str(src), removed / f"{stamp}-{src.name}")

    # ----------------------------------------------------------------- totals
    def totals(self, year: int) -> dict[str, int]:
        """年分の収入・支出の合計（事業割合を反映した計上額）。"""
        result = {"income": 0, "expense": 0, "count": 0, "missing_evidence": 0}
        for tx in self.transactions(year):
            result[tx.kind.value] += tx.booked_amount
            result["count"] += 1
            if tx.evidence is None:
                result["missing_evidence"] += 1
        return result
