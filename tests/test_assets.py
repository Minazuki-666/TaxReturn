from datetime import date

import pytest

from taxreturn.core.accounts import Kind
from taxreturn.core.depreciation import Method
from taxreturn.core.ledger import AssetDraft, Ledger, LedgerError, LineDraft, TransactionDraft


@pytest.fixture
def ledger(tmp_path):
    lg = Ledger(tmp_path)
    yield lg
    lg.close()


def acc(ledger, code):
    return next(a for a in ledger.accounts() if a.code == code).id


def buy_pc(ledger, cost=250_000, day=date(2026, 10, 20)):
    """PC を買った取引（固定資産の購入＋送料の明細）を登録する。"""
    return ledger.add_transaction(TransactionDraft(
        day, Kind.EXPENSE,
        [LineDraft(acc(ledger, "fixed_asset"), cost, "ノートPC"),
         LineDraft(acc(ledger, "shipping"), 1_000, "送料")],
        counterparty="家電店",
    ))


def pc_draft(tx_id=None, **kw):
    base = dict(name="ノートPC", acquired_date=date(2026, 10, 20), cost=250_000,
                method=Method.STRAIGHT, useful_life=4, transaction_id=tx_id)
    base.update(kw)
    return AssetDraft(**base)


def test_asset_purchase_is_not_an_expense(ledger):
    buy_pc(ledger)
    t = ledger.totals(2026)
    assert t["asset_purchases"] == 250_000
    assert t["expense"] == 1_000  # 送料だけ（資産未登録なので償却もまだない）


def test_registered_asset_adds_depreciation(ledger):
    tx = buy_pc(ledger)
    ledger.add_asset(pc_draft(tx))
    t = ledger.totals(2026)
    assert t["depreciation"] == 15_625  # 250,000 × 0.250 × 3/12
    assert t["expense"] == 1_000 + 15_625
    assert ledger.totals(2027)["depreciation"] == 62_500


def test_breakdown_in_form_order_with_depreciation(ledger):
    tx = buy_pc(ledger)
    ledger.add_asset(pc_draft(tx, business_ratio=80))
    ledger.add_transaction(TransactionDraft.single(date(2026, 3, 1), Kind.EXPENSE,
                                                   acc(ledger, "supplies"), 3_000))
    ledger.add_transaction(TransactionDraft.single(date(2026, 3, 1), Kind.INCOME,
                                                   acc(ledger, "sales"), 500_000))
    rows = ledger.breakdown(2026)
    assert [(r.account.name, r.amount) for r in rows] == [
        ("減価償却費", 12_500), ("荷造運賃", 1_000), ("消耗品費", 3_000)
    ]
    assert sum(r.share for r in rows) == pytest.approx(1.0)
    assert [r.account.name for r in ledger.breakdown(2026, Kind.INCOME)] == ["売上（収入）金額"]


def test_unregistered_purchases(ledger):
    tx = buy_pc(ledger)
    assert [(t.id, amt) for t, amt in ledger.asset_purchases()] == [(tx, 250_000)]
    ledger.add_asset(pc_draft(tx))
    assert ledger.asset_purchases() == []
    assert len(ledger.asset_purchases(unregistered_only=False)) == 1


def test_assets_for_year(ledger):
    ledger.add_asset(pc_draft(acquired_date=date(2020, 1, 10)))  # 2023年で償却終了
    ledger.add_asset(pc_draft(name="カメラ", useful_life=5))
    assert [a.name for a in ledger.assets(2026)] == ["カメラ"]
    assert len(ledger.assets()) == 2


def test_lump_sum_asset(ledger):
    aid = ledger.add_asset(pc_draft(name="タブレット", cost=150_000, method=Method.LUMP3,
                                    useful_life=None))
    a = ledger.asset(aid)
    assert a.useful_life is None
    assert [r.depreciation for r in a.schedule()] == [50_000] * 3


def test_asset_validation(ledger):
    with pytest.raises(LedgerError, match="名称"):
        ledger.add_asset(pc_draft(name=" "))
    with pytest.raises(LedgerError, match="20万円未満"):
        ledger.add_asset(pc_draft(method=Method.LUMP3))
    with pytest.raises(LedgerError, match="取得日以降"):
        ledger.add_asset(pc_draft(start_date=date(2026, 1, 1)))


def test_update_and_delete_asset(ledger):
    aid = ledger.add_asset(pc_draft())
    ledger.update_asset(aid, pc_draft(start_date=date(2027, 1, 1), business_ratio=50))
    a = ledger.asset(aid)
    assert a.start_date == date(2027, 1, 1)
    assert ledger.totals(2026)["depreciation"] == 0
    assert ledger.totals(2027)["depreciation"] == 31_250
    ledger.delete_asset(aid)
    assert ledger.assets() == []


def test_deleting_purchase_keeps_asset(ledger):
    tx = buy_pc(ledger)
    aid = ledger.add_asset(pc_draft(tx))
    ledger.delete_transaction(tx)
    assert ledger.asset(aid).transaction_id is None


def test_migrates_v2_database(tmp_path):
    import sqlite3

    from taxreturn.core import ledger as mod

    conn = sqlite3.connect(tmp_path / "ledger.sqlite3")
    conn.executescript(mod._SCHEMA_V1)
    conn.executescript(mod._MIGRATE_V1_TO_V2)
    conn.execute(
        "INSERT INTO accounts (code, name, category, auto_only, is_system, sort_order)"
        " VALUES ('supplies', '消耗品費', 'expense', 0, 1, 10)"
    )
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()
    lg = Ledger(tmp_path)
    # v3 で固定資産の購入、v5 で研究奨励費向けの科目が足される
    assert [a.code for a in lg.accounts()] == [
        "stipend", "supplies", "tuition", "books", "conference", "fixed_asset"]
    assert lg.assets() == []
    lg.close()


def test_transaction_booked_excludes_asset(ledger):
    tx = ledger.transaction(buy_pc(ledger))
    assert tx.total == 251_000
    assert tx.asset_amount == 250_000
    assert tx.booked_amount == 1_000
