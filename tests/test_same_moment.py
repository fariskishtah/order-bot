"""Everything at once: bank messages, photos, staff taps and the every-minute checks run together on one database."""
import asyncio
import random

import pytest

from app.automation import automation_since, run_everything
from app.proofs import handle_proof_upload
from app.settlement import record_transfer, settle
from app.states import OrderStatus as S

from .conftest import make_png, new_bound_order
from .test_automation import later
from .test_matching import auto  # noqa: F401
from .test_proofs import matching
from .test_settlement import RealReader, status


@pytest.mark.parametrize("seed", range(8))
async def test_nothing_is_counted_or_said_twice(db, auto, notifier, sender, seed):
    rng = random.Random(seed)
    automation_since(db)
    auto.staff_chat_id = 999
    orders = {user: new_bound_order(db, auto, user_id=user, chat_id=user)["id"] for user in range(1, 6)}

    async def bank(user, part):
        await asyncio.sleep(rng.random() / 20)
        ref = f"70000000{user}00{part}"
        for _ in range(2):  # the phone and the computer both report it
            record_transfer(db, reference=ref, amount_piastres=50_00, received_at=later().isoformat(), sender_name=f"عميل رقم {'أبجدهوز'[user]}{'أبجدهوز'[user]}")
        await settle(db, auto, notifier)

    async def photo(user, part):
        await asyncio.sleep(rng.random() / 20)
        for _ in range(20):
            outcome = await handle_proof_upload(db, auto, RealReader(matching(ref=f"70000000{user}00{part}", amount_egp=50)), notifier,
                                                order_id=orders[user], telegram_user_id=user, chat_id=user, image_bytes=make_png())
            if outcome.kind != "processing":
                break
            await asyncio.sleep(.02)

    async def staff():
        await asyncio.sleep(rng.random() / 20)
        await run_everything(db, auto, notifier)

    jobs = [f(user, part) for user in orders for part in (1, 2) for f in (bank, photo)] + [staff() for _ in range(4)]
    rng.shuffle(jobs)
    await asyncio.gather(*jobs)
    await settle(db, auto, notifier)
    for user, order in orders.items():
        assert status(db, order) == S.CONFIRMED
        paid = db.all("SELECT reference_norm FROM received_transfers WHERE order_id = ?", (order,))
        assert [r["reference_norm"][8] for r in paid] == [str(user)] * 2
        assert sum(c == user and "تم تأكيد طلبك" in t for c, t in sender.sent) == 1
