"""SQLite storage: schema, connections and small helpers.

All money columns are integer piastres. All timestamps are ISO-8601 strings in UTC
with an explicit offset; the UI converts them to Africa/Cairo for display.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id                  INTEGER PRIMARY KEY,
    order_number        TEXT NOT NULL UNIQUE,
    start_token         TEXT NOT NULL UNIQUE,   -- opaque Telegram deep-link token
    view_token          TEXT NOT NULL UNIQUE,   -- opaque web order-summary token
    customer_name       TEXT NOT NULL,
    phone               TEXT NOT NULL,
    address             TEXT NOT NULL,
    total_piastres      INTEGER NOT NULL,
    deposit_piastres    INTEGER NOT NULL,
    status              TEXT NOT NULL,
    failed_attempts     INTEGER NOT NULL DEFAULT 0,
    needs_staff_contact INTEGER NOT NULL DEFAULT 0,
    is_demo             INTEGER NOT NULL DEFAULT 1,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    confirmed_at        TEXT,
    cancelled_at        TEXT
);

-- Order ids from the website (via n8n). The primary key makes repeated webhooks safe.
CREATE TABLE IF NOT EXISTS external_orders (
    external_id  TEXT PRIMARY KEY,
    order_id     INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS order_items (
    id                   INTEGER PRIMARY KEY,
    order_id             INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    sku                  TEXT NOT NULL,
    name                 TEXT NOT NULL,
    size_ml              INTEGER NOT NULL,         -- old orders only; size_label is what is shown
    size_label           TEXT NOT NULL DEFAULT '',
    unit_price_piastres  INTEGER NOT NULL,
    quantity             INTEGER NOT NULL CHECK (quantity > 0),
    line_total_piastres  INTEGER NOT NULL
);

-- One Telegram account per order. order_id is the primary key, so a second
-- account can never bind the same order, even under a race.
CREATE TABLE IF NOT EXISTS telegram_bindings (
    order_id          INTEGER PRIMARY KEY REFERENCES orders(id) ON DELETE CASCADE,
    telegram_user_id  INTEGER NOT NULL,
    chat_id           INTEGER NOT NULL,
    username          TEXT,
    bound_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bindings_user ON telegram_bindings(telegram_user_id);

-- Per-customer state, including the explicitly selected active order.
CREATE TABLE IF NOT EXISTS telegram_customers (
    telegram_user_id  INTEGER PRIMARY KEY,
    chat_id           INTEGER NOT NULL,
    active_order_id   INTEGER REFERENCES orders(id) ON DELETE SET NULL,
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payment_proofs (
    id                 INTEGER PRIMARY KEY,
    order_id           INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    telegram_user_id   INTEGER,
    stored_filename    TEXT NOT NULL,
    media_type         TEXT NOT NULL,
    size_bytes         INTEGER NOT NULL,
    sha256             TEXT NOT NULL,
    analysis_mode      TEXT NOT NULL,           -- simulation | anthropic | seed
    simulation_scenario TEXT,
    analysis_status    TEXT NOT NULL,           -- pending | ok | failed | not_configured
    analysis_error     TEXT,
    extraction_json    TEXT,
    txn_ref_normalized TEXT,
    overall_result     TEXT,                    -- match | mismatch | unreadable | flagged | uncertain | analysis_failed
    review_status      TEXT NOT NULL DEFAULT 'PENDING',  -- PENDING | ACCEPTED | REJECTED | REPLACEMENT_REQUESTED
    review_reason      TEXT,
    reviewed_at        TEXT,
    is_demo            INTEGER NOT NULL DEFAULT 1,
    created_at         TEXT NOT NULL,
    UNIQUE (order_id, sha256)
);
CREATE INDEX IF NOT EXISTS idx_proofs_sha ON payment_proofs(sha256);
CREATE INDEX IF NOT EXISTS idx_proofs_ref ON payment_proofs(txn_ref_normalized);

CREATE TABLE IF NOT EXISTS rule_checks (
    id           INTEGER PRIMARY KEY,
    proof_id     INTEGER NOT NULL REFERENCES payment_proofs(id) ON DELETE CASCADE,
    check_key    TEXT NOT NULL,
    outcome      TEXT NOT NULL,                 -- pass | fail | uncertain
    explanation  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    id          INTEGER PRIMARY KEY,
    order_id    INTEGER REFERENCES orders(id) ON DELETE CASCADE,
    actor       TEXT NOT NULL,                  -- customer | bot | system | staff
    event_type  TEXT NOT NULL,
    details     TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id                  INTEGER PRIMARY KEY,
    order_id            INTEGER REFERENCES orders(id) ON DELETE CASCADE,
    chat_id             INTEGER NOT NULL,
    kind                TEXT NOT NULL,
    body                TEXT NOT NULL,
    dedupe_key          TEXT UNIQUE,
    status              TEXT NOT NULL,          -- pending | sent | failed
    attempts            INTEGER NOT NULL DEFAULT 0,
    last_error          TEXT,
    telegram_message_id INTEGER,
    created_at          TEXT NOT NULL,
    sent_at             TEXT
);

-- Money that arrived. A transfer can pay for one order only.
CREATE TABLE IF NOT EXISTS received_transfers (
    id               INTEGER PRIMARY KEY,
    reference_norm   TEXT NOT NULL UNIQUE,
    amount_piastres  INTEGER NOT NULL,
    received_at      TEXT NOT NULL,
    order_id         INTEGER REFERENCES orders(id) ON DELETE SET NULL,
    created_at       TEXT NOT NULL,
    sender_name      TEXT NOT NULL DEFAULT ''  -- erased after two days when the money was not for an order
);

-- InstaPay requests sent through Kashier. One open request per order.
CREATE TABLE IF NOT EXISTS payment_requests (
    id                INTEGER PRIMARY KEY,
    order_id          INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    reference         TEXT NOT NULL UNIQUE,      -- our reference at Kashier
    amount_piastres   INTEGER NOT NULL,
    payer_address     TEXT NOT NULL,
    status            TEXT NOT NULL,             -- unknown | pending | paid | failed | review
    response_code     TEXT,
    kashier_order_id  TEXT,
    transaction_id    TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_payment_requests_order ON payment_requests(order_id);

-- What the customer and the assistant wrote to each other.
CREATE TABLE IF NOT EXISTS chat_messages (
    id                INTEGER PRIMARY KEY,
    telegram_user_id  INTEGER NOT NULL,
    order_id          INTEGER REFERENCES orders(id) ON DELETE SET NULL,
    role              TEXT NOT NULL,             -- user | assistant
    source            TEXT NOT NULL,             -- customer | ai | rules
    text              TEXT NOT NULL,
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_user ON chat_messages(telegram_user_id, id);

-- A change the assistant prepared. Nothing happens until the customer agrees to it.
CREATE TABLE IF NOT EXISTS pending_actions (
    id                INTEGER PRIMARY KEY,
    telegram_user_id  INTEGER NOT NULL,
    order_id          INTEGER REFERENCES orders(id) ON DELETE CASCADE,
    kind              TEXT NOT NULL,             -- cancel | address | items | new_order
    payload           TEXT NOT NULL,
    summary           TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'waiting',  -- waiting | done | dropped
    created_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pending_user ON pending_actions(telegram_user_id, status);

CREATE TABLE IF NOT EXISTS processed_updates (
    update_id     INTEGER PRIMARY KEY,
    processed_at  TEXT NOT NULL
);

-- WhatsApp customers. `id` stands in for a Telegram user id in the tables above (see FIRST_WHATSAPP_ID).
CREATE TABLE IF NOT EXISTS wa_people (
    id       INTEGER PRIMARY KEY,
    user_id  TEXT NOT NULL UNIQUE,              -- Meta's id for the customer, or phone:<number> until it is known
    phone    TEXT NOT NULL DEFAULT '',          -- empty when the customer hides it
    last_in  INTEGER NOT NULL DEFAULT 0         -- when they last wrote; free replies are allowed for 24 hours
);

-- Messages from Meta, saved before it gets its answer. The text is erased once handled; the key stops repeats.
CREATE TABLE IF NOT EXISTS wa_inbox (
    key         TEXT PRIMARY KEY,
    person      INTEGER NOT NULL,
    event       TEXT NOT NULL,
    tries       INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    done_at     TEXT
);

-- What the shop's Google Sheet already has. A row whose mark differs is sent again.
CREATE TABLE IF NOT EXISTS sheet_rows (
    order_id  INTEGER PRIMARY KEY REFERENCES orders(id) ON DELETE CASCADE,
    mark      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS demo_settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
"""


FIRST_WHATSAPP_ID = 10**15  # above every Telegram id, so both kinds of customer share the same columns


def on_whatsapp(chat_id: int) -> bool:
    return chat_id >= FIRST_WHATSAPP_ID


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return utcnow().isoformat(timespec="seconds")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value)


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)

    def init_schema(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            if "size_label" not in {r["name"] for r in conn.execute("PRAGMA table_info(order_items)")}:
                conn.execute("ALTER TABLE order_items ADD COLUMN size_label TEXT NOT NULL DEFAULT ''")
                conn.execute("UPDATE order_items SET size_label = size_ml || ' مل'")
            if "sender_name" not in {r["name"] for r in conn.execute("PRAGMA table_info(received_transfers)")}:
                conn.execute("ALTER TABLE received_transfers ADD COLUMN sender_name TEXT NOT NULL DEFAULT ''")
            conn.execute("PRAGMA journal_mode=WAL")

    def backup_once_a_day(self, now: datetime | None = None) -> Path | None:
        """A copy next to the database, safe while the shop is running. Two weeks are kept. It does not survive a lost disk."""
        folder = self.path.parent / "backups"
        target = folder / f"{self.path.stem}-{(now or utcnow()):%Y-%m-%d}.sqlite3"
        if target.exists():
            return None
        folder.mkdir(exist_ok=True)
        folder.chmod(0o700)
        unfinished = target.with_suffix(".part")
        unfinished.unlink(missing_ok=True)
        with closing(sqlite3.connect(self.path)) as source, closing(sqlite3.connect(unfinished)) as copy:
            source.backup(copy)
        unfinished.rename(target)
        for old in sorted(folder.glob(f"{self.path.stem}-????-??-??.sqlite3"))[:-14]:
            old.unlink()
        return target

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """BEGIN IMMEDIATE so concurrent writers serialize instead of racing."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            else:
                conn.execute("COMMIT")

    # --- tiny query helpers -------------------------------------------------
    def one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(sql, params).fetchone()

    def all(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self.connect() as conn:
            return conn.execute(sql, params).fetchall()

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self.one("SELECT value FROM demo_settings WHERE key = ?", (key,))
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO demo_settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )


def add_audit(conn: sqlite3.Connection, order_id: int | None, actor: str, event_type: str, **details: Any) -> None:
    conn.execute(
        "INSERT INTO audit_events(order_id, actor, event_type, details, created_at) VALUES (?, ?, ?, ?, ?)",
        (order_id, actor, event_type, json.dumps(details, ensure_ascii=False, default=str) if details else None, now_iso()),
    )
