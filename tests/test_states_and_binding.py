import re

import pytest

from app.orders import bind_order, create_order, select_active_order
from app.states import InvalidTransition, OrderStatus as S, can_transition, transition


def test_valid_transitions():
    assert can_transition(S.AWAITING_CUSTOMER_START, S.AWAITING_PROOF)
    assert can_transition(S.AWAITING_PROOF, S.PROCESSING_PROOF)
    assert can_transition(S.PROCESSING_PROOF, S.NEEDS_REVIEW)
    assert can_transition(S.NEEDS_REVIEW, S.CONFIRMED)
    assert can_transition(S.NEEDS_REVIEW, S.AWAITING_PROOF)


@pytest.mark.parametrize("src, dst", [
    (S.AWAITING_PROOF, S.CONFIRMED),          # no confirmation without review
    (S.PROCESSING_PROOF, S.CONFIRMED),        # analysis can never confirm
    (S.AWAITING_CUSTOMER_START, S.NEEDS_REVIEW),
    (S.CONFIRMED, S.AWAITING_PROOF),          # a new upload cannot reopen a confirmed order
    (S.CONFIRMED, S.PROCESSING_PROOF),
    (S.CANCELLED, S.AWAITING_PROOF),
])
def test_invalid_transitions(src, dst):
    assert not can_transition(src, dst)


def test_transition_is_conditional_and_not_repeatable(db, settings):
    order = create_order(db, settings, "عميل", "01012345678", "عنوان تجريبي طويل كفاية", {"SM-NILE-50": 1})
    with db.transaction() as conn:
        transition(conn, order["id"], S.AWAITING_PROOF)
    with pytest.raises(InvalidTransition):
        with db.transaction() as conn:
            transition(conn, order["id"], S.AWAITING_PROOF)  # already there
    with pytest.raises(InvalidTransition):
        with db.transaction() as conn:
            transition(conn, order["id"], S.CONFIRMED)


def test_start_token_is_opaque_and_telegram_safe(db, settings):
    order = create_order(db, settings, "منى", "+20 101 234 5678", "عنوان تجريبي طويل كفاية", {"SM-NILE-50": 1})
    token = order["start_token"]
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,64}", token)
    assert len(token) >= 32
    assert order["order_number"] not in token and "0101234" not in token
    assert order["phone"] == "01012345678"


def test_first_start_binds_and_repeat_is_safe(db, settings):
    order = create_order(db, settings, "منى", "01012345678", "عنوان تجريبي طويل كفاية", {"SM-NILE-50": 1})
    first = bind_order(db, order["start_token"], 42, 4200, "mona")
    assert first.status == "bound" and first.order["status"] == S.AWAITING_PROOF
    again = bind_order(db, order["start_token"], 42, 4200, "mona")
    assert again.status == "already_bound_same_user"
    assert db.one("SELECT COUNT(*) n FROM telegram_bindings")["n"] == 1


def test_other_telegram_user_cannot_claim_bound_order(db, settings):
    order = create_order(db, settings, "منى", "01012345678", "عنوان تجريبي طويل كفاية", {"SM-NILE-50": 1})
    bind_order(db, order["start_token"], 42, 4200, "mona")
    intruder = bind_order(db, order["start_token"], 99, 9900, "intruder")
    assert intruder.status == "bound_to_other_user"
    binding = db.one("SELECT * FROM telegram_bindings WHERE order_id = ?", (order["id"],))
    assert binding["telegram_user_id"] == 42
    # the intruder also cannot select the order as their active order
    assert select_active_order(db, 99, 9900, order["id"]) is None


@pytest.mark.parametrize("token", ["", "x" * 65, "abc def", "abc$", "../etc"])
def test_malformed_tokens_are_rejected(db, token):
    assert bind_order(db, token, 1, 1, None).status == "invalid_token"
