from datetime import date

import pytest

from taxreturn.core.depreciation import (
    AssetClass,
    AssetSpec,
    Method,
    classify,
    for_year,
    schedule,
    straight_rate_milli,
)


@pytest.mark.parametrize(
    "life, rate",
    # 耐用年数省令 別表第八（平成19年4月1日以後取得）の定額法償却率
    [(2, 500), (3, 334), (4, 250), (5, 200), (6, 167), (7, 143), (8, 125), (9, 112),
     (10, 100), (11, 91), (12, 84), (15, 67), (20, 50), (22, 46), (47, 22), (50, 20)],
)
def test_straight_rates(life, rate):
    assert straight_rate_milli(life) == rate


def test_nta_example_full_years():
    """国税庁 No.2106 の計算例：100万円・10年・1月から使用 → 9年間10万円、10年目99,999円。"""
    rows = schedule(AssetSpec(1_000_000, date(2026, 1, 1), Method.STRAIGHT, 10))
    assert [r.depreciation for r in rows] == [100_000] * 9 + [99_999]
    assert rows[-1].closing == 1


def test_first_year_is_prorated_by_month():
    # 4年・25万円のPCを10月から使用：250,000 × 0.250 × 3/12 = 15,625
    rows = schedule(AssetSpec(250_000, date(2026, 10, 20), Method.STRAIGHT, 4))
    assert (rows[0].year, rows[0].months, rows[0].depreciation) == (2026, 3, 15_625)
    assert rows[1].depreciation == 62_500
    assert rows[-1].closing == 1
    assert sum(r.depreciation for r in rows) == 249_999
    assert rows[-1].year == 2030  # 3か月 + 12×3 + 残り9か月分


def test_fraction_rounded_up():
    # 6年(0.167)・123,457円・5月から：123,457 × 0.167 × 8/12 = 13,744.88… → 13,745
    row = schedule(AssetSpec(123_457, date(2026, 5, 1), Method.STRAIGHT, 6))[0]
    assert row.depreciation == 13_745


def test_business_ratio_applies_to_expense_only():
    rows = schedule(AssetSpec(300_000, date(2026, 1, 1), Method.STRAIGHT, 4, business_ratio=60))
    assert rows[0].depreciation == 75_000
    assert rows[0].expensed == 45_000
    assert rows[0].closing == 225_000  # 未償却残高は償却費の全額で減る


def test_disposal_stops_depreciation():
    spec = AssetSpec(400_000, date(2026, 4, 1), Method.STRAIGHT, 4, disposed_date=date(2027, 6, 30))
    rows = schedule(spec)
    assert [(r.year, r.months) for r in rows] == [(2026, 9), (2027, 6)]
    assert rows[1].depreciation == 50_000


def test_lump_sum_three_years():
    rows = schedule(AssetSpec(150_001, date(2026, 11, 1), Method.LUMP3, business_ratio=50))
    assert [r.depreciation for r in rows] == [50_001, 50_001, 49_999]
    assert [r.months for r in rows] == [12, 12, 12]  # 月割りしない
    assert rows[0].expensed == 25_000
    assert rows[-1].closing == 0


def test_lump_sum_continues_after_disposal():
    spec = AssetSpec(120_000, date(2026, 1, 1), Method.LUMP3, disposed_date=date(2026, 6, 1))
    assert len(schedule(spec)) == 3


def test_for_year():
    spec = AssetSpec(1_000_000, date(2026, 1, 1), Method.STRAIGHT, 10)
    assert for_year(spec, 2025) is None
    assert for_year(spec, 2030).opening == 600_000
    assert for_year(spec, 2040) is None


@pytest.mark.parametrize("cost, cls", [(99_999, AssetClass.SMALL), (100_000, AssetClass.LUMP_OR_STRAIGHT),
                                       (199_999, AssetClass.LUMP_OR_STRAIGHT), (200_000, AssetClass.STRAIGHT_ONLY)])
def test_classify(cost, cls):
    assert classify(cost) is cls


@pytest.mark.parametrize(
    "spec, msg",
    [
        (AssetSpec(250_000, date(2026, 1, 1), Method.LUMP3), "20万円未満"),
        (AssetSpec(250_000, date(2026, 1, 1), Method.STRAIGHT), "耐用年数"),
        (AssetSpec(250_000, date(2026, 1, 1), Method.STRAIGHT, 1), "2年以上"),
        (AssetSpec(0, date(2026, 1, 1), Method.STRAIGHT, 4), "1円以上"),
        (AssetSpec(250_000, date(2026, 5, 1), Method.STRAIGHT, 4, disposed_date=date(2026, 4, 1)), "処分日"),
    ],
)
def test_validation(spec, msg):
    with pytest.raises(ValueError, match=msg):
        schedule(spec)
