from datetime import datetime

import pytest

from app.bank_inbox import read_inbox
from app.config import CAIRO
from app.states import OrderStatus as S

from .test_settlement import REAL_SHAPE, REF, auto, send_screenshot, status  # noqa: F401


def sms(ref=REF, amount=100):
    return REAL_SHAPE.format(amount=amount, ref=ref).replace("2026-12-20 الساعه 00:27",
                                                              datetime.now(CAIRO).strftime("%Y-%m-%d الساعه %H:%M"))


@pytest.fixture
def inbox(auto, tmp_path):  # noqa: F811
    folder = tmp_path / "bank-sms"
    folder.mkdir()
    auto.bank_sms_folder = folder
    return folder


async def test_message_from_the_phone_confirms_the_order(db, auto, notifier, inbox):  # noqa: F811
    order = await send_screenshot(db, auto, notifier)
    (inbox / "a.txt").write_text(sms(), encoding="utf-8")
    assert len(await read_inbox(db, auto, notifier)) == 1
    assert status(db, order) == S.CONFIRMED
    assert list(inbox.iterdir()) == []  # nothing personal is left behind


async def test_message_that_arrives_before_the_screenshot(db, auto, notifier, inbox):  # noqa: F811
    (inbox / "a.txt").write_text(sms(), encoding="utf-8")
    assert await read_inbox(db, auto, notifier) == []
    assert status(db, await send_screenshot(db, auto, notifier)) == S.CONFIRMED


async def test_the_same_message_twice_counts_once(db, auto, notifier, inbox):  # noqa: F811
    for name in ("a.txt", "b.txt"):
        (inbox / name).write_text(sms(), encoding="utf-8")
    await read_inbox(db, auto, notifier)
    assert db.one("SELECT COUNT(*) AS n FROM received_transfers")["n"] == 1


@pytest.mark.parametrize("content", ["تم خصم مبلغ 100 جم".encode(), b"", b"\xff\xfe\x00", b"x" * 10_000])
async def test_other_messages_are_kept_aside_and_change_nothing(db, auto, notifier, inbox, content):  # noqa: F811
    (inbox / "a.txt").write_bytes(content)
    assert await read_inbox(db, auto, notifier) == []
    assert (inbox / "not-understood" / "a.txt").read_bytes() == content
    assert db.one("SELECT COUNT(*) AS n FROM received_transfers")["n"] == 0
    assert await read_inbox(db, auto, notifier) == []


async def test_a_link_to_another_file_is_never_followed(db, auto, notifier, inbox, tmp_path):  # noqa: F811
    outside = tmp_path / "outside.txt"
    outside.write_text(sms(), encoding="utf-8")
    (inbox / "a.txt").symlink_to(outside)
    assert await read_inbox(db, auto, notifier) == []
    assert outside.exists()


async def test_off_or_missing_folder(db, auto, notifier, tmp_path):  # noqa: F811
    assert await read_inbox(db, auto, notifier) == []
    auto.bank_sms_folder = tmp_path / "gone"
    assert await read_inbox(db, auto, notifier) == []


async def test_a_hidden_text_file_is_read_and_system_files_are_left_alone(db, auto, notifier, inbox):  # noqa: F811
    order = await send_screenshot(db, auto, notifier)
    (inbox / ".4821.txt").write_text(sms(), encoding="utf-8")  # the phone's file name can start with a dot
    for name in (".DS_Store", ".7.txt.icloud"):
        (inbox / name).write_bytes(b"system")
    await read_inbox(db, auto, notifier)
    assert status(db, order) == S.CONFIRMED
    assert sorted(f.name for f in inbox.iterdir()) == [".7.txt.icloud", ".DS_Store"]


async def test_only_messages_about_our_own_account_count(db, auto, notifier, inbox):  # noqa: F811
    auto.bank_sms_account = "0000"
    order = await send_screenshot(db, auto, notifier)
    for n, wrong in enumerate(("رقم xxx9999", "رقم xxx00001", "")):  # another account, a longer number, no account
        (inbox / f"{n}.txt").write_text(sms().replace("رقم xxx0000", wrong), encoding="utf-8")
    assert await read_inbox(db, auto, notifier) == []
    assert status(db, order) == S.NEEDS_REVIEW
    (inbox / "right.txt").write_text(sms(), encoding="utf-8")
    assert len(await read_inbox(db, auto, notifier)) == 1


async def test_only_messages_from_the_bank_count(db, auto, notifier, inbox):  # noqa: F811
    auto.bank_sms_sender = "Banque Misr"
    order = await send_screenshot(db, auto, notifier)
    fakes = (sms(), "+201000000000\n" + sms(), "+201000000000\nBanque Misr\n" + sms(), sms() + "\nBanque Misr",
             "Banque Misr 2\n" + sms(), "Banque Misr " + sms())
    for n, text in enumerate(fakes):  # the first line is written by the phone, the rest by whoever sent the message
        (inbox / f"{n}.txt").write_text(text, encoding="utf-8")
    assert await read_inbox(db, auto, notifier) == []
    assert status(db, order) == S.NEEDS_REVIEW
    (inbox / "right.txt").write_text("banque  misr\n" + sms(), encoding="utf-8")
    assert len(await read_inbox(db, auto, notifier)) == 1
