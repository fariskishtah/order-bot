import sqlite3
from contextlib import closing
from datetime import timedelta

from app.db import utcnow

from .conftest import new_bound_order, private


def test_one_backup_a_day_that_opens_and_old_ones_go(db, settings):
    order = new_bound_order(db, settings)
    now = utcnow()
    first = db.backup_once_a_day(now)
    assert db.backup_once_a_day(now + timedelta(minutes=5)) is None
    with closing(sqlite3.connect(first)) as copy:  # Windows cannot delete an open file
        assert copy.execute("SELECT order_number FROM orders").fetchall() == [(order["order_number"],)]
        assert copy.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    for day in range(1, 20):
        db.backup_once_a_day(now + timedelta(days=day))
    kept = sorted(first.parent.glob("*.sqlite3"))
    assert len(kept) == 14 and first not in kept
    assert private(first.parent)


def test_files_that_are_not_backups_are_left_alone(db):
    folder = db.path.parent / "backups"
    folder.mkdir()
    (folder / "mine.sqlite3").write_text("x")
    for day in range(20):
        db.backup_once_a_day(utcnow() + timedelta(days=day))
    assert (folder / "mine.sqlite3").exists()


def test_old_photos_of_finished_orders_are_deleted_only_when_asked(db, settings):
    from app.proofs import delete_old_photos
    names = {}
    for user, state in ((1, "CONFIRMED"), (2, "NEEDS_REVIEW"), (3, "CONFIRMED")):
        order = new_bound_order(db, settings, user_id=user, chat_id=user)["id"]
        names[user] = f"{user}.png"
        (settings.uploads_dir / names[user]).write_bytes(b"x")
        with db.transaction() as conn:
            conn.execute("INSERT INTO payment_proofs(order_id, stored_filename, media_type, size_bytes, sha256, analysis_mode, analysis_status, created_at) "
                         "VALUES (?, ?, 'image/png', 1, ?, 'local', 'ok', ?)", (order, names[user], str(user), utcnow().isoformat()))
            days = 10 if user == 3 else 100
            conn.execute("UPDATE orders SET status = ?, updated_at = ? WHERE id = ?", (state, (utcnow() - timedelta(days=days)).isoformat(), order))
    assert delete_old_photos(db, settings) == 0  # off unless the shop asks for it
    settings.keep_photos_days = 90
    assert delete_old_photos(db, settings) == 1
    assert [(settings.uploads_dir / names[u]).exists() for u in (1, 2, 3)] == [False, True, True]
    assert delete_old_photos(db, settings) == 0
