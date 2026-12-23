"""FastAPI routes: demo storefront (customer, Arabic) and admin dashboard (staff, Arabic RTL)."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from pathlib import Path

import httpx
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from . import orders as O
from . import rules as R
from . import sheet
from .analysis.simulation import SCENARIO_SETTING_KEY, SCENARIOS
from .bot import deep_link
from .config import CAIRO
from .db import on_whatsapp, utcnow
from .demo import RECEIPT_KINDS, demo_receipt, make_fixtures, reset_demo, seed
from .money import format_egp
from .proofs import extraction_dict, load_checks
from .security import check_password, csrf_token, require_admin, verify_csrf, visitor_address
from .states import STATUS_LABELS_AR, OrderStatus
from .whatsapp_chat import order_link

TEMPLATES_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

S = OrderStatus


def _cairo(value: str | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    if not value:
        return "—"
    return datetime.fromisoformat(value).astimezone(CAIRO).strftime(fmt)


def _cairo_if_aware(value: str | None) -> str:
    """Show an extracted timestamp in Cairo time only when it carries a timezone."""
    try:
        parsed = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return ""
    return parsed.astimezone(CAIRO).strftime("%Y-%m-%d %H:%M") if parsed.tzinfo else ""


templates.env.filters["egp"] = format_egp
templates.env.filters["cairo_if_aware"] = _cairo_if_aware
templates.env.filters["cairo"] = _cairo
templates.env.globals["STATUS_LABELS"] = {str(k): v for k, v in STATUS_LABELS_AR.items()}
templates.env.globals["RESULT_LABELS"] = R.RESULT_LABELS_AR

store = APIRouter()
admin = APIRouter(prefix="/admin")


def deps(request: Request):
    return request.app.state.deps


def _flash(request: Request, message: str, kind: str = "ok") -> None:
    request.session["flash"] = {"message": message, "kind": kind}


def _render(request: Request, name: str, **ctx) -> HTMLResponse:
    d = deps(request)
    ctx.setdefault("flash", request.session.pop("flash", None))
    return templates.TemplateResponse(request, name, {
        "settings": d.settings,
        "shop": d.settings.shop,
        "csrf": csrf_token(request),
        "telegram": request.app.state.telegram_status,
        **ctx,
    })


# ============================== storefront =================================

@store.get("/", response_class=HTMLResponse)
async def storefront(request: Request):
    return _render(request, "store.html", errors={}, form={})


@store.post("/checkout")
async def checkout(request: Request):
    d = deps(request)
    form = await request.form()
    if request.app.state.order_guard.too_many(visitor_address(request, bool(d.settings.public_url)), time.monotonic()):
        page = _render(request, "store.html", errors={"products": "في طلبات كتير اتبعتت من عندك في وقت قصير. استنى شوية وجرّب تاني."}, form=dict(form))
        page.status_code = 429
        return page
    quantities = {}
    for p in d.settings.shop.products:
        raw = str(form.get(f"qty_{p.sku}", "0") or "0").strip()
        quantities[p.sku] = int(raw) if raw.isdigit() else 0
    try:
        order = O.checkout_order(d.db, d.settings, str(form.get("name", "")), str(form.get("phone", "")),
                               str(form.get("address", "")), quantities)
    except O.ValidationFailed as exc:
        return _render(request, "store.html", errors=exc.errors,
                       form=dict(form))
    return RedirectResponse(f"/order/{order['view_token']}", status_code=303)


@store.get("/privacy", response_class=HTMLResponse)
async def privacy(request: Request):
    return _render(request, "privacy.html")


def chat_links(request: Request, order) -> dict:
    """Where the customer goes on: WhatsApp when it is on, unless the order is already in a Telegram chat."""
    d, username = deps(request), request.app.state.bot_username
    binding = O.get_binding(d.db, order["id"])
    shown = d.settings.whatsapp_on and (not d.settings.whatsapp_test or "whatsapp" in request.query_params)
    if shown and not (binding and not on_whatsapp(binding["chat_id"])):
        return {"telegram_link": None, "whatsapp_link": order_link(d.settings, order)}
    return {"telegram_link": deep_link(username, order["start_token"]) if username else None, "whatsapp_link": None}


@store.get("/order/{view_token}", response_class=HTMLResponse)
async def order_summary(request: Request, view_token: str):
    d = deps(request)
    order = d.db.one("SELECT * FROM orders WHERE view_token = ?", (view_token,))
    if order is None:
        raise HTTPException(404)
    paid = O.money_received(d.db, order["id"])
    return _render(request, "order_summary.html", order=order, items=O.get_items(d.db, order["id"]), **chat_links(request, order),
                   remaining=O.left_to_collect(d.db, order), paid=paid)


# ================================ admin ====================================

@admin.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    return _render(request, "admin_login.html", error=None)


@admin.post("/login")
async def login(request: Request, password: str = Form(""), csrf: str = Form("")):
    verify_csrf(request, csrf)
    d = deps(request)
    if not d.settings.admin_password:
        return _render(request, "admin_login.html", error="ADMIN_PASSWORD مش متظبط في ملف .env")
    guard = request.app.state.login_guard
    if guard.closed(time.monotonic()):
        page = _render(request, "admin_login.html", error="محاولات كتير غلط. استنى ربع ساعة وجرّب تاني.")
        page.status_code = 429
        return page
    if not check_password(d.settings.admin_password, password):
        guard.wrong(time.monotonic())
        return _render(request, "admin_login.html", error="كلمة السر غلط.")
    guard.right()
    request.session.clear()
    request.session["admin"] = True
    return RedirectResponse("/admin", status_code=303)


@admin.post("/logout")
async def logout(request: Request, csrf: str = Form("")):
    verify_csrf(request, csrf)
    request.session.clear()
    return RedirectResponse("/admin/login", status_code=303)


def _metrics(db) -> list[tuple[str, str]]:
    """The numbers the plan asks to watch."""
    waits = sorted((datetime.fromisoformat(r["confirmed_at"]) - datetime.fromisoformat(r["created_at"])).total_seconds() / 60
                   for r in db.all("SELECT created_at, confirmed_at FROM orders WHERE confirmed_at IS NOT NULL"))
    by = {r["actor"]: r["n"] for r in db.all("SELECT actor, COUNT(DISTINCT order_id) AS n FROM audit_events "
                                             "WHERE event_type = 'payment_confirmed' GROUP BY actor")}
    total = db.one("SELECT COUNT(*) AS n, SUM(cancelled_at IS NOT NULL) AS gone, "
                   "SUM(cancelled_at IS NOT NULL AND confirmed_at IS NOT NULL) AS undone FROM orders")
    def share(part, whole):
        return f"{100 * (part or 0) / whole:.0f}%" if whole else "—"
    middle = waits[len(waits) // 2] if waits else None
    return [("الوقت المعتاد من الطلب للتأكيد", "—" if middle is None else f"{middle:.0f} دقيقة" if middle < 120 else f"{middle / 60:.0f} ساعة"),
            ("اتأكد لوحده من غير موظف", share(by.get("system"), sum(by.values()))),
            ("اتأكد وبعدين اتلغى (راجعهم)", str(total["undone"] or 0)),
            ("نسبة الإلغاء", share(total["gone"], total["n"]))]


@admin.get("", response_class=HTMLResponse)
async def dashboard(request: Request, status: str | None = None):
    require_admin(request)
    d = deps(request)
    counts = {r["status"]: r["n"] for r in d.db.all("SELECT status, COUNT(*) AS n FROM orders GROUP BY status")}
    rejected = d.db.one("SELECT COUNT(*) AS n FROM payment_proofs WHERE review_status IN ('REJECTED', 'AUTO_MISMATCH')")["n"]
    cards = [
        ("إجمالي الطلبات التجريبية" if d.settings.shop.demo else "إجمالي الطلبات", sum(counts.values()), None),
        ("في انتظار صورة التحويل", counts.get(S.AWAITING_CUSTOMER_START, 0) + counts.get(S.AWAITING_PROOF, 0), "AWAITING_PROOF"),
        ("في انتظار المراجعة", counts.get(S.NEEDS_REVIEW, 0) + counts.get(S.PROCESSING_PROOF, 0), "NEEDS_REVIEW"),
        ("مؤكدة", counts.get(S.CONFIRMED, 0), "CONFIRMED"),
        ("صور تحويل مرفوضة", rejected, None),
    ]
    sql = ("SELECT o.*, (SELECT COUNT(*) FROM telegram_bindings b WHERE b.order_id = o.id) AS bound, "
           "(SELECT COUNT(*) FROM notifications n WHERE n.order_id = o.id AND n.status = 'failed') AS failed_notifications "
           "FROM orders o")
    params: tuple = ()
    if status == "AWAITING_PROOF":
        sql += " WHERE o.status IN ('AWAITING_CUSTOMER_START', 'AWAITING_PROOF')"
    elif status == "NEEDS_REVIEW":
        sql += " WHERE o.status IN ('NEEDS_REVIEW', 'PROCESSING_PROOF')"
    elif status in {s.value for s in S}:
        sql += " WHERE o.status = ?"
        params = (status,)
    sql += " ORDER BY o.created_at DESC LIMIT 200"
    return _render(request, "admin_dashboard.html", cards=cards, metrics=_metrics(d.db), orders=d.db.all(sql, params), active_filter=status)


@admin.get("/orders/{order_id}", response_class=HTMLResponse)
async def order_detail(request: Request, order_id: int):
    require_admin(request)
    d = deps(request)
    order = O.get_order(d.db, order_id)
    if order is None:
        raise HTTPException(404)
    proofs = []
    for p in d.db.all("SELECT * FROM payment_proofs WHERE order_id = ? ORDER BY id DESC", (order_id,)):
        proofs.append({"row": p, "extraction": extraction_dict(p), "checks": load_checks(d.db, p["id"]),
                       "scenario_label": SCENARIOS.get(p["simulation_scenario"] or "", {}).get("label_ar")})
    binding = O.get_binding(d.db, order_id)
    whatsapp = d.db.one("SELECT * FROM wa_people WHERE id = ?", (binding["chat_id"],)) if binding else None
    events = []
    for e in d.db.all("SELECT * FROM audit_events WHERE order_id = ? ORDER BY id DESC", (order_id,)):
        events.append({"row": e, "details": json.loads(e["details"]) if e["details"] else {}})
    return _render(
        request, "admin_order.html",
        order=order, items=O.get_items(d.db, order_id), binding=binding, whatsapp=whatsapp, proofs=proofs,
        events=events, notifications=d.db.all("SELECT * FROM notifications WHERE order_id = ? ORDER BY id DESC", (order_id,)),
        chat=d.db.all("SELECT * FROM (SELECT * FROM chat_messages WHERE order_id = ? ORDER BY id DESC LIMIT 40) ORDER BY id", (order_id,)),
        payment_requests=d.db.all("SELECT * FROM payment_requests WHERE order_id = ? ORDER BY id DESC", (order_id,)),
        remaining=O.left_to_collect(d.db, order), all_pass_summary=R.ALL_PASS_SUMMARY,
        all_pass_summary_ar=R.ALL_PASS_SUMMARY_AR,
    )


@admin.get("/sheet", response_class=HTMLResponse)
async def sheet_page(request: Request):
    require_admin(request)
    db = deps(request).db
    page = _render(request, "admin_sheet.html", script=sheet.script(db), connected=bool(db.get_setting(sheet.URL_KEY)), broken=bool(db.get_setting(sheet.BROKEN_KEY)))
    page.headers["Cache-Control"] = "no-store"
    return page


@admin.post("/sheet")
async def connect_sheet(request: Request, url: str = Form(""), csrf: str = Form("")):
    require_admin(request)
    verify_csrf(request, csrf)
    if await sheet.connect(deps(request).db, url):
        _flash(request, "الشيت اتوصل ✅ كل الطلبات هتظهر فيه خلال دقيقة.")
    else:
        _flash(request, "العنوان ده ما ردّش صح. لازم يبدأ بـ script.google.com وينتهي بـ exec، ويكون Who has access: Anyone.", "error")
    return RedirectResponse("/admin/sheet", status_code=303)


@admin.get("/orders.xlsx")
async def orders_file(request: Request):
    require_admin(request)
    d, today = deps(request), utcnow().astimezone(CAIRO).date()
    return Response(await asyncio.to_thread(sheet.excel, d.db, d.settings, today), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{d.settings.shop.slug}-{today}.xlsx"', "Cache-Control": "no-store"})


async def _staff_action(request: Request, order_id: int, action) -> RedirectResponse:
    require_admin(request)
    form = await request.form()
    verify_csrf(request, str(form.get("csrf", "")))
    try:
        outcome = await action(form)
    except O.ActionRejected as exc:
        _flash(request, str(exc), "error")
    else:
        if outcome is not None and outcome.status == "failed":
            _flash(request, "تم تنفيذ الإجراء وحالة الطلب اتحفظت، لكن الرسالة للعميل فشلت. "
                            "تقدر تعيد إرسالها من قسم «الرسائل للعميل».", "error")
        else:
            _flash(request, "تم تنفيذ الإجراء.")
    return RedirectResponse(f"/admin/orders/{order_id}", status_code=303)


@admin.post("/orders/{order_id}/confirm")
async def confirm(request: Request, order_id: int):
    d = deps(request)
    return await _staff_action(request, order_id, lambda f: O.staff_confirm_payment(
        d.db, d.notifier, order_id, verified_receipt=f.get("verified_receipt") == "yes", staff="admin"))


@admin.post("/orders/{order_id}/request-replacement")
async def request_replacement(request: Request, order_id: int):
    d = deps(request)
    return await _staff_action(request, order_id, lambda f: O.staff_request_replacement(
        d.db, d.notifier, order_id, reason=str(f.get("reason", "")), staff="admin"))


@admin.post("/orders/{order_id}/reject-proof")
async def reject_proof(request: Request, order_id: int):
    d = deps(request)
    return await _staff_action(request, order_id, lambda f: O.staff_reject_proof(
        d.db, d.notifier, order_id, reason=str(f.get("reason", "")), staff="admin"))


@admin.post("/orders/{order_id}/cancel")
async def cancel(request: Request, order_id: int):
    d = deps(request)
    return await _staff_action(request, order_id, lambda f: O.staff_cancel_order(
        d.db, d.notifier, order_id, reason=str(f.get("reason", "")), confirmed=f.get("confirm_cancel") == "yes",
        staff="admin"))


@admin.post("/notifications/{notification_id}/retry")
async def retry_notification(request: Request, notification_id: int, csrf: str = Form("")):
    require_admin(request)
    verify_csrf(request, csrf)
    d = deps(request)
    row = d.db.one("SELECT order_id FROM notifications WHERE id = ?", (notification_id,))
    if row is None:
        raise HTTPException(404)
    outcome = await d.notifier.retry(notification_id)
    if outcome.status == "sent":
        _flash(request, "اتبعتت الرسالة بنجاح.")
    elif outcome.status == "failed":
        _flash(request, f"لسه فاشلة: {outcome.error}", "error")
    else:
        _flash(request, "الرسالة دي مش في حالة فشل؛ مفيش إعادة إرسال.", "error")
    return RedirectResponse(f"/admin/orders/{row['order_id']}", status_code=303)


@admin.get("/proofs/{proof_id}/image")
async def proof_image(request: Request, proof_id: int):
    require_admin(request)
    d = deps(request)
    proof = d.db.one("SELECT stored_filename, media_type FROM payment_proofs WHERE id = ?", (proof_id,))
    if proof is None:
        raise HTTPException(404)
    uploads = d.settings.uploads_dir.resolve()
    path = (uploads / proof["stored_filename"]).resolve()
    if path.parent != uploads or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type=proof["media_type"], headers={"Cache-Control": "no-store"})


# ----------------------------- demo controls --------------------------------

def _practice_only(request: Request) -> None:
    """A real shop has no such pages: made-up orders must not appear among real ones."""
    require_admin(request)
    settings = deps(request).settings
    if not (settings.shop.demo or settings.is_simulation):
        raise HTTPException(404)


@admin.get("/demo", response_class=HTMLResponse)
async def demo_panel(request: Request):
    _practice_only(request)
    d = deps(request)
    fixtures = sorted(p.name for p in d.settings.fixtures_dir.glob("*.png")) if d.settings.fixtures_dir.exists() else []
    return _render(request, "admin_demo.html", scenarios=SCENARIOS,
                   current_scenario=d.db.get_setting(SCENARIO_SETTING_KEY), fixtures=fixtures)


@admin.post("/demo/scenario")
async def set_scenario(request: Request, scenario: str = Form(""), csrf: str = Form("")):
    _practice_only(request)
    verify_csrf(request, csrf)
    if scenario not in SCENARIOS:
        _flash(request, "اختار سيناريو صحيح.", "error")
    else:
        deps(request).db.set_setting(SCENARIO_SETTING_KEY, scenario)
        _flash(request, f"السيناريو المختار: {SCENARIOS[scenario]['label_ar']}")
    return RedirectResponse("/admin/demo", status_code=303)


LAST_RECEIPT = "demo_last_receipt"
n8n_transport: httpx.AsyncBaseTransport | None = None  # replaced in tests


def _demo_shop_only(request: Request, csrf: str):
    require_admin(request)
    verify_csrf(request, csrf)
    d = deps(request)
    if not d.settings.shop.demo:
        raise HTTPException(404)
    return d


@admin.post("/demo/receipt")
async def new_receipt(request: Request, kind: str = Form(""), csrf: str = Form("")):
    d = _demo_shop_only(request, csrf)
    if kind not in RECEIPT_KINDS:
        raise HTTPException(404)
    picture, receipt = demo_receipt(d.settings, kind)
    d.db.set_setting(LAST_RECEIPT, json.dumps(receipt))
    name = f"demo-receipt-{kind}-{receipt['reference'][-4:]}.png"
    return Response(picture, media_type="image/png", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@admin.post("/demo/money")
async def money_arrived(request: Request, csrf: str = Form("")):
    """Plays the bank: sends the message for the last made-up receipt through n8n, the way a phone would."""
    d = _demo_shop_only(request, csrf)
    last = d.db.get_setting(LAST_RECEIPT)
    if not last:
        _flash(request, "اعمل إيصال الأول وابعته للبوت.", "error")
        return RedirectResponse("/admin/demo", status_code=303)
    try:
        async with httpx.AsyncClient(timeout=20, transport=n8n_transport) as client:
            answer = await client.post(f"{d.settings.n8n_url}/webhook/scent-maison/bank-sms", json={"text": json.loads(last)["sms"]},
                                       headers={"X-Webhook-Key": d.settings.n8n_webhook_key})
        answer.raise_for_status()
        result = answer.json()
    except (httpx.HTTPError, ValueError):
        _flash(request, "n8n مش شغال أو الـ workflow رقم 4 مقفول، فرسالة البنك ما وصلتش.", "error")
        return RedirectResponse("/admin/demo", status_code=303)
    _flash(request, {"confirmed": f"الفلوس وصلت والطلب اتأكد: {'، '.join(result.get('confirmed_orders', []))} ✅",
                     "waiting_for_screenshot": "رسالة البنك وصلت، بس مفيش طلب مطابق ليها. مستنيين صورة سليمة من العميل.",
                     "already_recorded": "التحويل ده اتسجل قبل كده، فما اتحسبش تاني."}.get(result.get("result"), "رسالة البنك ما اتفهمتش."))
    return RedirectResponse("/admin/demo", status_code=303)


@admin.post("/demo/seed")
async def seed_data(request: Request, csrf: str = Form("")):
    _practice_only(request)
    verify_csrf(request, csrf)
    d = deps(request)
    created = seed(d.db, d.settings)
    _flash(request, f"اتعمل {len(created)} طلب تجريبي." if created else "البيانات التجريبية موجودة بالفعل.")
    return RedirectResponse("/admin/demo", status_code=303)


@admin.post("/demo/fixtures")
async def regenerate_fixtures(request: Request, csrf: str = Form("")):
    _practice_only(request)
    verify_csrf(request, csrf)
    make_fixtures(deps(request).settings, fresh_variants=True)
    _flash(request, "اتعملت نسخ جديدة من صور الديمو (بصمة SHA-256 جديدة).")
    return RedirectResponse("/admin/demo", status_code=303)


@admin.post("/demo/reset")
async def demo_reset(request: Request, confirm_text: str = Form(""), csrf: str = Form("")):
    _practice_only(request)
    verify_csrf(request, csrf)
    if confirm_text.strip() != "RESET":
        _flash(request, "اكتب RESET بالظبط علشان تأكد المسح.", "error")
        return RedirectResponse("/admin/demo", status_code=303)
    d = deps(request)
    result = reset_demo(d.db, d.settings)
    _flash(request, f"اتمسح {result['orders']} طلب تجريبي و{result['files']} صورة.")
    return RedirectResponse("/admin/demo", status_code=303)


@admin.get("/fixtures/{name}")
async def fixture_file(request: Request, name: str):
    require_admin(request)
    d = deps(request)
    base = d.settings.fixtures_dir.resolve()
    path = (base / name).resolve()
    if path.parent != base or path.suffix != ".png" or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="image/png", filename=name)
