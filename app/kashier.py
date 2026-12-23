"""Talking to Kashier: signatures and the two calls we need. No business rules here (see payments.py).

Documentation: https://developers.kashier.io/docs/accept-payments/instapay and /docs/webhooks
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from urllib.parse import quote

import httpx

from .config import Settings

VALIDITY = "30"  # as in Kashier's example; the documentation does not state the unit


def _js(value) -> str:
    """A JSON value the way Kashier's JavaScript writes it: 100.0 is "100", true is "true"."""
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return "" if value is None else str(value)


def order_hash(mid: str, reference: str, amount: int | float, currency: str, api_key: str) -> str:
    return hmac.new(api_key.encode(), f"/?payment={mid}.{reference}.{_js(amount)}.{currency}".encode(), hashlib.sha256).hexdigest()


def sign_event(data: dict, api_key: str) -> str:
    """KeyError when a key that should be signed is missing."""
    text = "&".join(f"{key}={quote(_js(data[key]), safe='')}" for key in sorted(data["signatureKeys"]))
    return hmac.new(api_key.encode(), text.encode(), hashlib.sha256).hexdigest()


@dataclass
class Sent:
    status: str  # pending | failed | unknown
    code: str = ""
    kashier_order_id: str = ""


def _practice(request: httpx.Request) -> httpx.Response:
    """Stands in for Kashier in practice mode. Nothing leaves this computer."""
    if request.method == "GET":
        return httpx.Response(200, json={"data": []})
    return httpx.Response(200, json={"response": {"status": "SUCCESS", "order": {"systemOrderId": "PRACTICE"}}})


def _client(settings: Settings, transport: httpx.AsyncBaseTransport | None) -> httpx.AsyncClient:
    if settings.kashier_mode == "simulation":
        transport = httpx.MockTransport(_practice)
    return httpx.AsyncClient(timeout=20, transport=transport)


def _host(settings: Settings, name: str) -> str:
    return f"https://{'' if settings.kashier_mode == 'live' else 'test-'}{name}.kashier.io"


async def request_to_pay(settings: Settings, *, reference: str, amount_piastres: int, payer_address: str,
                         transport: httpx.AsyncBaseTransport | None = None) -> Sent:
    """Never repeated automatically: when the answer is unclear, the customer may already have the request."""
    amount = amount_piastres // 100 if amount_piastres % 100 == 0 else amount_piastres / 100
    body = {"apiOperation": "INITIATE_R2P", "interactionSource": "ECOMMERCE", "merchantId": settings.kashier_mid,
            "order": {"reference": reference, "amount": amount, "currency": "EGP"},
            "paymentMethod": {"type": "instapay", "instapay": {"payerAddress": payer_address, "validity": VALIDITY}}}
    try:
        async with _client(settings, transport) as client:
            answer = await client.post(_host(settings, "fep") + "/v3/orders", json=body, headers={
                "Kashier-Hash": order_hash(settings.kashier_mid, reference, amount, "EGP", settings.kashier_api_key)})
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return Sent("failed")  # it never left
    except httpx.HTTPError:
        return Sent("unknown")
    try:
        response = answer.json()["response"]
        status = response["status"]
        code = str(response.get("transactionResponseCode") or "")
        order_id = str((response.get("order") or {}).get("systemOrderId") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        status = code = order_id = ""
    if code == "20909" or answer.status_code in (408, 409) or answer.status_code >= 500:
        return Sent("unknown", code, order_id)
    if answer.status_code >= 400 or status in ("FAILURE", "FAILED"):
        return Sent("failed", code, order_id)
    return Sent("pending" if status in ("SUCCESS", "PENDING") else "unknown", code, order_id)


async def find_order(settings: Settings, reference: str, transport: httpx.AsyncBaseTransport | None = None) -> dict | None:
    """Kashier's own record of a request. None when it has none or cannot be reached."""
    try:
        async with _client(settings, transport) as client:
            answer = await client.get(_host(settings, "api") + "/v3/payment/orders", params={"search": reference},
                                      headers={"Authorization": settings.kashier_secret_key})
        answer.raise_for_status()
        rows = answer.json()["data"]
        return next((row for row in rows if row["merchantOrderId"] == reference), None)  # the search matches parts too
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None
