from datetime import date

import pytest

from taxreturn.core.accounts import Category, Kind
from taxreturn.core.ledger import Ledger, LedgerError, LineDraft, TransactionDraft


@pytest.fixture
def ledger(tmp_path):
    lg = Ledger(tmp_path / "data")
    yield lg
    lg.close()


@pytest.fixture
def receipt(tmp_path):
    def make(name="receipt.jpg", content=b"receipt-1"):
        p = tmp_path / name
        p.write_bytes(content)
        return p

    return make


def acc(ledger, code):
    return next(a for a in ledger.accounts() if a.code == code)


def draft(ledger, code="supplies", amount=1100, **kw):
    a = acc(ledger, code)
    kind = Kind.INCOME if a.category is Category.INCOME else Kind.EXPENSE
    return TransactionDraft.single(kw.pop("tx_date", date(2026, 3, 15)), kind, a.id, amount, **kw)


def test_default_accounts_follow_form_order(ledger):
    names = [a.name for a in ledger.accounts()]
    assert names[:2] == ["研究奨励費", "売上（収入）金額"]
    assert names[-2] == "雑費"
    assert names[-1] == "固定資産の購入"
    assert "減価償却費" in names
    assert "減価償却費" not in [a.name for a in ledger.accounts(include_auto=False)]


def test_kind_filters_accounts(ledger):
    income = {a.category for a in ledger.accounts(Kind.INCOME)}
    expense = {a.category for a in ledger.accounts(Kind.EXPENSE)}
    assert income == {Category.INCOME}
    assert expense == {Category.COST, Category.EXPENSE, Category.ASSET}


def test_add_and_read_transaction(ledger):
    tx_id = ledger.add_transaction(
        draft(ledger, description="プリンタ用紙", counterparty="文具店", business_ratio=100)
    )
    tx = ledger.transaction(tx_id)
    assert tx.account_label == "消耗品費"
    assert tx.description == "プリンタ用紙"
    assert tx.counterparty == "文具店"
    assert tx.total == 1100
    assert len(tx.lines) == 1
    assert tx.evidence is None


def test_business_ratio_rounds_down(ledger):
    tx_id = ledger.add_transaction(draft(ledger, "communication", amount=3333, business_ratio=50))
    assert ledger.transaction(tx_id).booked_amount == 1666


@pytest.mark.parametrize("amount", [0, -1])
def test_rejects_non_positive_amount(ledger, amount):
    with pytest.raises(LedgerError):
        ledger.add_transaction(draft(ledger, amount=amount))


def test_rejects_kind_account_mismatch(ledger):
    d = draft(ledger, "sales")
    d.kind = Kind.EXPENSE
    with pytest.raises(LedgerError, match="選べません"):
        ledger.add_transaction(d)


def test_rejects_manual_depreciation(ledger):
    with pytest.raises(LedgerError, match="固定資産台帳"):
        ledger.add_transaction(draft(ledger, "depreciation"))


def test_evidence_is_copied_and_linked(ledger, receipt):
    src = receipt()
    tx_id = ledger.add_transaction(draft(ledger), evidence_file=src)
    ev = ledger.transaction(tx_id).evidence
    assert ev is not None
    assert ev.original_name == "receipt.jpg"
    stored = ledger.evidence_path(ev)
    assert stored.read_bytes() == b"receipt-1"
    assert stored.parent.name == "2026"
    assert stored.name.startswith("20260315_取引先なし_1100_")


def test_same_file_cannot_link_to_two_transactions(ledger, receipt):
    ledger.add_transaction(draft(ledger), evidence_file=receipt())
    copy = receipt("copy.jpg")  # 名前が違っても中身が同じなら重複
    with pytest.raises(LedgerError, match="すでに別の取引"):
        ledger.add_transaction(draft(ledger, amount=500), evidence_file=copy)
    # 失敗した取引は登録されない
    assert len(ledger.transactions(2026)) == 1


def test_one_evidence_per_transaction(ledger, receipt):
    tx_id = ledger.add_transaction(draft(ledger), evidence_file=receipt())
    other = receipt("b.jpg", b"receipt-2")
    with pytest.raises(LedgerError, match="すでに証憑"):
        ledger.attach_evidence(tx_id, other)
    ev = ledger.attach_evidence(tx_id, other, replace=True)
    assert ev.original_name == "b.jpg"
    removed = ledger.data_dir / "evidence" / "_removed"
    assert len(list(removed.iterdir())) == 1


def test_failed_replace_keeps_old_evidence(ledger, receipt):
    a = ledger.add_transaction(draft(ledger), evidence_file=receipt())
    b = ledger.add_transaction(draft(ledger), evidence_file=receipt("b.jpg", b"receipt-2"))
    with pytest.raises(LedgerError):
        ledger.attach_evidence(a, receipt("c.jpg", b"receipt-2"), replace=True)
    ev = ledger.transaction(a).evidence
    assert ev is not None and ledger.evidence_path(ev).exists()
    assert ledger.transaction(b).evidence is not None


def test_delete_transaction_moves_evidence_aside(ledger, receipt):
    tx_id = ledger.add_transaction(draft(ledger), evidence_file=receipt())
    stored = ledger.evidence_path(ledger.transaction(tx_id).evidence)
    ledger.delete_transaction(tx_id)
    assert not stored.exists()
    assert ledger.transactions(2026) == []
    # 退避後は同じファイルを別の取引に付け直せる
    ledger.add_transaction(draft(ledger), evidence_file=receipt())


def test_update_changes_year(ledger):
    tx_id = ledger.add_transaction(draft(ledger))
    d = draft(ledger, tx_date=date(2027, 1, 5))
    ledger.update_transaction(tx_id, d)
    assert ledger.transactions(2026) == []
    assert [t.id for t in ledger.transactions(2027)] == [tx_id]
    assert 2027 in ledger.years()


def test_totals(ledger, receipt):
    ledger.add_transaction(draft(ledger, "sales", amount=100_000))
    ledger.add_transaction(draft(ledger, "communication", amount=8_000, business_ratio=50))
    ledger.add_transaction(draft(ledger, amount=2_000), evidence_file=receipt())
    t = ledger.totals(2026)
    assert t == {"income": 100_000, "expense": 6_000, "depreciation": 0, "asset_purchases": 0,
                 "count": 3, "missing_evidence": 2}


def test_custom_account_sorted_before_misc(ledger):
    a = ledger.add_account("研修費", Category.EXPENSE)
    names = [x.name for x in ledger.accounts()]
    assert names.index("研修費") == names.index("雑費") - 1
    with pytest.raises(LedgerError):
        ledger.add_account("研修費", Category.EXPENSE)
    assert a.is_system is False


def test_reopen_keeps_data(tmp_path):
    lg = Ledger(tmp_path)
    tx_id = lg.add_transaction(draft(lg))
    lg.close()
    lg2 = Ledger(tmp_path)
    assert lg2.transaction(tx_id).total == 1100
    assert len(lg2.accounts()) == 27
    lg2.close()


def test_multi_item_receipt_is_one_transaction(ledger, receipt):
    """Amazon の注文のように、1枚の領収書に複数品目があるケース。"""
    supplies = acc(ledger, "supplies").id
    d = TransactionDraft(
        tx_date=date(2026, 10, 13),
        kind=Kind.EXPENSE,
        counterparty="Amazon",
        total=8427,
        lines=[
            LineDraft(supplies, 840, "プロテインシェイカー"),
            LineDraft(supplies, 7587, "ワイヤレスイヤホン", business_ratio=50),
        ],
    )
    tx_id = ledger.add_transaction(d, evidence_file=receipt("amazon.pdf"))
    tx = ledger.transaction(tx_id)
    assert tx.total == 8427
    assert [ln.description for ln in tx.lines] == ["プロテインシェイカー", "ワイヤレスイヤホン"]
    assert tx.booked_amount == 840 + 3793
    assert tx.description == "プロテインシェイカー ／ ワイヤレスイヤホン"
    assert ledger.evidence_path(tx.evidence).name.startswith("20261013_Amazon_8427_")


def test_line_sum_must_match_total(ledger):
    a = acc(ledger, "supplies").id
    d = TransactionDraft(date(2026, 1, 1), Kind.EXPENSE, [LineDraft(a, 800), LineDraft(a, 100)], total=1000)
    with pytest.raises(LedgerError, match="差額は 100円"):
        ledger.add_transaction(d)


def test_account_label_for_mixed_accounts(ledger):
    d = TransactionDraft(
        date(2026, 1, 1), Kind.EXPENSE,
        [LineDraft(acc(ledger, "supplies").id, 800), LineDraft(acc(ledger, "shipping").id, 400)],
    )
    tx = ledger.transaction(ledger.add_transaction(d))
    assert tx.account_label == "消耗品費 ほか1科目"
    assert tx.total == 1200


def test_update_replaces_lines_and_renames_evidence(ledger, receipt):
    tx_id = ledger.add_transaction(draft(ledger, counterparty="文具店"), evidence_file=receipt())
    a = acc(ledger, "supplies").id
    d = TransactionDraft(date(2026, 4, 1), Kind.EXPENSE, [LineDraft(a, 500), LineDraft(a, 700)],
                         counterparty="Amazon")
    ledger.update_transaction(tx_id, d)
    tx = ledger.transaction(tx_id)
    assert [ln.amount for ln in tx.lines] == [500, 700]
    path = ledger.evidence_path(tx.evidence)
    assert path.exists() and path.name.startswith("20260401_Amazon_1200_")
    assert len(list(path.parent.iterdir())) == 1


def test_unsafe_characters_removed_from_filename(ledger, receipt):
    tx_id = ledger.add_transaction(draft(ledger, counterparty='A/B: "C" 店'), evidence_file=receipt())
    name = ledger.evidence_path(ledger.transaction(tx_id).evidence).name
    assert name.startswith("20260315_ABC店_1100_")


def test_migrates_v1_database(tmp_path):
    """ステップ1初版（明細なし）のデータを開くと、明細1行の取引に変換される。"""
    import sqlite3

    from taxreturn.core import ledger as mod

    conn = sqlite3.connect(tmp_path / "ledger.sqlite3")
    conn.executescript(mod._SCHEMA_V1)
    conn.execute(
        "INSERT INTO accounts (code, name, category, auto_only, is_system, sort_order)"
        " VALUES ('supplies', '消耗品費', 'expense', 0, 1, 10)"
    )
    conn.execute(
        "INSERT INTO transactions (tx_date, year, kind, account_id, description, counterparty,"
        " amount, business_ratio, memo, created_at, updated_at)"
        " VALUES ('2026-02-01', 2026, 'expense', 1, '用紙', '文具店', 3300, 50, 'm', 'x', 'x')"
    )
    conn.execute(
        "INSERT INTO evidences (transaction_id, sha256, stored_path, original_name, size, added_at)"
        " VALUES (1, 'abc', 'evidence/2026/x.jpg', 'x.jpg', 1, 'x')"
    )
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()

    lg = Ledger(tmp_path)
    tx = lg.transaction(1)
    assert (tx.total, tx.counterparty, tx.memo) == (3300, "文具店", "m")
    assert [(ln.account.name, ln.description, ln.amount, ln.business_ratio) for ln in tx.lines] == [
        ("消耗品費", "用紙", 3300, 50)
    ]
    assert tx.evidence is not None and tx.evidence.sha256 == "abc"
    assert lg.conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert lg.conn.execute("PRAGMA user_version").fetchone()[0] == 5
    assert "固定資産の購入" in [a.name for a in lg.accounts()]
    lg.close()
