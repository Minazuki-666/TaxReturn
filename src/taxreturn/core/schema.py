"""帳簿データベースの表の定義と、古い版のデータベースを今の形に直す移行。

版（PRAGMA user_version）ごとに移行を順に当てる。表を作り直す移行があるため、
外部キー検査は止めた状態で行う（呼び出し元が移行の後で ON にする）。
"""

from __future__ import annotations

import sqlite3

from taxreturn.core.accounts import DEFAULT_ACCOUNTS, RESEARCH_ACCOUNTS, RESEARCH_CODES, Category
from taxreturn.core.models import LedgerError

SCHEMA_VERSION = 6

SCHEMA_V1 = """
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
    tx_date         TEXT    NOT NULL,
    year            INTEGER NOT NULL,
    kind            TEXT    NOT NULL CHECK (kind IN ('income', 'expense')),
    account_id      INTEGER NOT NULL REFERENCES accounts(id),
    description     TEXT    NOT NULL DEFAULT '',
    counterparty    TEXT    NOT NULL DEFAULT '',
    amount          INTEGER NOT NULL CHECK (amount > 0),
    business_ratio  INTEGER NOT NULL DEFAULT 100 CHECK (business_ratio BETWEEN 0 AND 100),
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
    stored_path     TEXT    NOT NULL,
    original_name   TEXT    NOT NULL,
    size            INTEGER NOT NULL,
    added_at        TEXT    NOT NULL
);
"""

# v2: 1取引に複数の明細を持てるようにする（1枚の領収書に複数品目があるケース）
MIGRATE_V1_TO_V2 = """
CREATE TABLE transactions_v2 (
    id              INTEGER PRIMARY KEY,
    tx_date         TEXT    NOT NULL,              -- YYYY-MM-DD
    year            INTEGER NOT NULL,              -- 年分（tx_date の年）
    kind            TEXT    NOT NULL CHECK (kind IN ('income', 'expense')),
    counterparty    TEXT    NOT NULL DEFAULT '',   -- 取引先
    total           INTEGER NOT NULL CHECK (total > 0),  -- 証憑の合計額（円・税込）
    memo            TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    CHECK (year = CAST(substr(tx_date, 1, 4) AS INTEGER))
);
INSERT INTO transactions_v2 (id, tx_date, year, kind, counterparty, total, memo, created_at, updated_at)
    SELECT id, tx_date, year, kind, counterparty, amount, memo, created_at, updated_at FROM transactions;

CREATE TABLE transaction_lines (
    id              INTEGER PRIMARY KEY,
    transaction_id  INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    line_no         INTEGER NOT NULL,
    account_id      INTEGER NOT NULL REFERENCES accounts(id),
    description     TEXT    NOT NULL DEFAULT '',   -- 摘要
    amount          INTEGER NOT NULL CHECK (amount > 0),  -- 金額（円・税込）
    business_ratio  INTEGER NOT NULL DEFAULT 100
                    CHECK (business_ratio BETWEEN 0 AND 100), -- 事業割合（家事按分, %）
    UNIQUE (transaction_id, line_no)
);
INSERT INTO transaction_lines (transaction_id, line_no, account_id, description, amount, business_ratio)
    SELECT id, 1, account_id, description, amount, business_ratio FROM transactions;

DROP INDEX idx_transactions_year;
DROP TABLE transactions;
ALTER TABLE transactions_v2 RENAME TO transactions;
CREATE INDEX idx_transactions_year ON transactions(year, tx_date);
CREATE INDEX idx_lines_tx ON transaction_lines(transaction_id);
"""


# v3: 固定資産台帳。科目に「資産」区分（固定資産の購入）を足すため accounts も作り直す
MIGRATE_V2_TO_V3 = """
CREATE TABLE accounts_v3 (
    id          INTEGER PRIMARY KEY,
    code        TEXT    NOT NULL UNIQUE,
    name        TEXT    NOT NULL UNIQUE,
    category    TEXT    NOT NULL CHECK (category IN ('income', 'cost', 'expense', 'asset')),
    auto_only   INTEGER NOT NULL DEFAULT 0,
    is_system   INTEGER NOT NULL DEFAULT 0,
    sort_order  REAL    NOT NULL
);
INSERT INTO accounts_v3 SELECT id, code, name, category, auto_only, is_system, sort_order FROM accounts;
DROP TABLE accounts;
ALTER TABLE accounts_v3 RENAME TO accounts;
INSERT OR IGNORE INTO accounts (code, name, category, auto_only, is_system, sort_order)
    VALUES ('fixed_asset', '固定資産の購入', 'asset', 0, 1, 10000);

CREATE TABLE fixed_assets (
    id              INTEGER PRIMARY KEY,
    name            TEXT    NOT NULL,                 -- 減価償却資産の名称
    quantity        TEXT    NOT NULL DEFAULT '',      -- 面積又は数量
    acquired_date   TEXT    NOT NULL,                 -- 取得年月日
    start_date      TEXT    NOT NULL,                 -- 事業に使い始めた日
    cost            INTEGER NOT NULL CHECK (cost > 0),-- 取得価額
    method          TEXT    NOT NULL CHECK (method IN ('straight', 'lump3')),
    useful_life     INTEGER CHECK (useful_life IS NULL OR useful_life >= 2),
    business_ratio  INTEGER NOT NULL DEFAULT 100 CHECK (business_ratio BETWEEN 0 AND 100),
    disposed_date   TEXT,                             -- 売却・除却した日
    transaction_id  INTEGER REFERENCES transactions(id) ON DELETE SET NULL,  -- 購入した取引
    memo            TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    CHECK (start_date >= acquired_date)
);
CREATE INDEX idx_assets_tx ON fixed_assets(transaction_id);
"""


# v4: 年ごとに手で入れる値（棚卸高・専従者控除）
MIGRATE_V3_TO_V4 = """
CREATE TABLE year_settings (
    year                INTEGER PRIMARY KEY,
    opening_inventory   INTEGER NOT NULL DEFAULT 0 CHECK (opening_inventory >= 0),  -- 期首商品棚卸高
    closing_inventory   INTEGER NOT NULL DEFAULT 0 CHECK (closing_inventory >= 0),  -- 期末商品棚卸高
    family_deduction    INTEGER NOT NULL DEFAULT 0 CHECK (family_deduction >= 0),   -- 専従者控除
    updated_at          TEXT    NOT NULL
);
"""


# v5: 研究奨励費を受ける人向け。年分ごとの所得区分、源泉徴収票（給与）、研究向けの科目
MIGRATE_V4_TO_V5 = """
ALTER TABLE year_settings ADD COLUMN income_type TEXT NOT NULL DEFAULT 'misc_other'
    CHECK (income_type IN ('business', 'misc_business', 'misc_other'));
CREATE TABLE salary_slips (
    id                INTEGER PRIMARY KEY,
    year              INTEGER NOT NULL,
    payer             TEXT    NOT NULL,                                      -- 支払者
    payment           INTEGER NOT NULL CHECK (payment >= 0),                 -- 支払金額
    withholding       INTEGER NOT NULL DEFAULT 0 CHECK (withholding >= 0),   -- 源泉徴収税額
    social_insurance  INTEGER NOT NULL DEFAULT 0 CHECK (social_insurance >= 0),  -- 社会保険料等の金額
    memo              TEXT    NOT NULL DEFAULT '',
    created_at        TEXT    NOT NULL,
    updated_at        TEXT    NOT NULL
);
CREATE INDEX idx_salary_year ON salary_slips(year);
"""

# v6: 確定申告書 第二表の「所得の内訳」に書く、給与の支払者の法人番号又は所在地
MIGRATE_V5_TO_V6 = """
ALTER TABLE salary_slips ADD COLUMN payer_ref TEXT NOT NULL DEFAULT '';
"""


def migrate(conn: sqlite3.Connection) -> None:
    """データベースを今の版（SCHEMA_VERSION）にする。新しい版のソフトで作ったデータなら LedgerError。"""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise LedgerError(
            "このデータは新しいバージョンのソフトで作成されています。ソフトを更新してください。"
        )
    if version < 1:
        with conn:
            conn.executescript(SCHEMA_V1)
            conn.executemany(
                "INSERT INTO accounts (code, name, category, auto_only, is_system, sort_order)"
                " VALUES (?, ?, ?, ?, 1, ?)",
                [
                    (a.code, a.name, a.category.value, int(a.auto_only), (i + 1) * 10)
                    for i, a in enumerate(DEFAULT_ACCOUNTS)
                    if a.category is not Category.ASSET  # v1 の制約にない区分は v3 で足す
                    and a.code not in RESEARCH_CODES
                ],
            )
            conn.execute("PRAGMA user_version = 1")
    if version < 2:
        # テーブルを作り直すため、外部キー検査は止めた状態で行う（呼び出し元で ON にする）
        conn.executescript("BEGIN;" + MIGRATE_V1_TO_V2 + "PRAGMA user_version = 2; COMMIT;")
    if version < 3:
        conn.executescript("BEGIN;" + MIGRATE_V2_TO_V3 + "PRAGMA user_version = 3; COMMIT;")
    if version < 4:
        conn.executescript("BEGIN;" + MIGRATE_V3_TO_V4 + "PRAGMA user_version = 4; COMMIT;")
    if version < 5:
        seeds = "".join(
            "INSERT OR IGNORE INTO accounts (code, name, category, auto_only, is_system, sort_order)"
            f" VALUES ('{a.code}', '{a.name}', '{a.category.value}', 0, 1, {order});"
            for a, order in RESEARCH_ACCOUNTS
        )
        conn.executescript(
            "BEGIN;" + MIGRATE_V4_TO_V5 + seeds + "PRAGMA user_version = 5; COMMIT;"
        )
    if version < 6:
        conn.executescript("BEGIN;" + MIGRATE_V5_TO_V6 + "PRAGMA user_version = 6; COMMIT;")
