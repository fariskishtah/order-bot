"""Builds the workflow JSON files and, with --install, loads them into n8n and switches them on.

    python n8n/build.py --install                                          the n8n container on this computer
    python n8n/build.py --client SHOP --server ubuntu@ADDRESS --install     n8n on the shop's server (starts it when needed)
    python n8n/build.py --app-url http://127.0.0.1:8000 --out FOLDER        files to import by hand in an n8n without Docker

Run from the project folder. Secrets come from .env and go to n8n's encrypted credentials; they are never written to the JSON files.
"""

import argparse
import json
import shlex
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
from app.config import client_paths, load_settings  # noqa: E402

parser = argparse.ArgumentParser(prog="python n8n/build.py")
parser.add_argument("--client", default="scent-maison", help="which shop in clients/")
parser.add_argument("--install", action="store_true", help="load them into n8n and switch them on")
parser.add_argument("--server", help="user@address: n8n runs on the shop's server, not here")
parser.add_argument("--key", help="ssh key file for --server")
parser.add_argument("--ssh-port", default="22")
parser.add_argument("--container", default="n8n", help="name of the n8n container")
parser.add_argument("--app-url", help="where n8n finds the app, when it is not the usual address")
parser.add_argument("--out", type=Path, help="folder for the JSON files")
ASKED = parser.parse_args()
CLIENT = ASKED.client
SETTINGS = load_settings(CLIENT)
SHOP = SETTINGS.shop
FIRST = CLIENT == "scent-maison"  # its ids were chosen before there were several shops
# On a server both are containers on one private network; on a computer the app runs outside Docker.
APP = (ASKED.app_url or (f"http://shop-{CLIENT}:8000" if ASKED.server else f"http://host.docker.internal:{SETTINGS.port}")).rstrip("/") + "/api/automation"


def own_id(original):
    return original if FIRST else f"{CLIENT.replace('-', '')[:20]}{original[5:]}"


API_CRED = {"httpHeaderAuth": {"id": own_id("scentMaisonApi01"), "name": f"{SHOP.name} app key"}}
HOOK_CRED = {"httpHeaderAuth": {"id": own_id("scentMaisonHook1"), "name": f"{SHOP.name} website key"}}


def node(name, type_, version, x, y, params, **extra):
    return {"id": name.lower().replace(" ", "-"), "name": name, "type": f"n8n-nodes-base.{type_}",
            "typeVersion": version, "position": [x, y], "parameters": params, **extra}


def call_app(name, path, x, y, body=None, **extra):
    # The app counts every order, message and summary once, so asking again is safe while it restarts.
    extra = {"retryOnFail": True, "maxTries": 3, "waitBetweenTries": 5000} | extra
    params = {"method": "POST", "url": f"{APP}/{path}", "authentication": "genericCredentialType",
              "genericAuthType": "httpHeaderAuth", "options": {"timeout": 20000}}
    if body:
        params |= {"sendBody": True, "specifyBody": "json", "jsonBody": body}
    return node(name, "httpRequest", 4.2, x, y, params, credentials=API_CRED, **extra)


def every(minutes):
    return {"rule": {"interval": [{"field": "minutes", "minutesInterval": minutes}]}}


def note(text, x, y, w=420, h=200):
    return node("Note", "stickyNote", 1, x, y, {"content": text, "width": w, "height": h})


def hook(name, path, x, y):
    return node(name, "webhook", 2, x, y, {
        "httpMethod": "POST", "path": f"{CLIENT}/{path}", "authentication": "headerAuth",
        "responseMode": "responseNode", "options": {}}, webhookId=f"{CLIENT}-{path}", credentials=HOOK_CRED)


def reply(name, x, y):
    return node(name, "respondToWebhook", 1.1, x, y, {
        "respondWith": "json", "responseBody": "={{ JSON.stringify($json) }}", "options": {}})


def route(name, field, values, x, y):
    """A Switch with one named output per value, plus one for anything else."""
    rules = [{"conditions": {
        "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2}, "combinator": "and",
        "conditions": [{"id": f"{name}-{v}", "leftValue": f"={{{{ $json.{field} }}}}", "rightValue": v,
                        "operator": {"type": "string", "operation": "equals"}}]},
        "renameOutput": True, "outputKey": v} for v in values]
    return node(name, "switch", 3.2, x, y, {"rules": {"values": rules}, "options": {"fallbackOutput": "extra"}})


def workflow(id_, name, nodes, links):
    connections = {}
    for src, dst in links:
        connections.setdefault(src, {"main": [[]]})["main"][0].append({"node": dst, "type": "main", "index": 0})
    return {"id": own_id(id_), "name": f"{SHOP.name} {name}", "nodes": nodes, "connections": connections, "active": False,
            "settings": {"executionOrder": "v1", "timezone": "Africa/Cairo"}}


SAMPLE = """return [{ json: { body: {
  external_id: 'sample-' + Date.now(),
  name: 'عميل تجريبي',
  phone: '01012345678',
  address: 'عنوان تجريبي، القاهرة',
  items: [{ sku: 'FIRST_SKU', quantity: 1 }],
} } }];""".replace("FIRST_SKU", SHOP.products[0].sku)

WORKFLOWS = [
    workflow("scentOrderIntake", "1 - New order", [
        note("## New order\nThe website POSTs an order here and gets back the customer's Telegram link.\n\n"
             "**Try it:** run from *Test with sample order*.", -40, -240),
        node("Order from website", "webhook", 2, 0, 0, {
            "httpMethod": "POST", "path": f"{CLIENT}/new-order", "authentication": "headerAuth",
            "responseMode": "responseNode", "options": {}}, webhookId=f"{CLIENT}-new-order", credentials=HOOK_CRED),
        node("Test with sample order", "manualTrigger", 1, 0, 300, {}),
        node("Sample order", "code", 2, 220, 300, {"jsCode": SAMPLE}),
        call_app("Register order", "orders", 460, 0, "={{ JSON.stringify($json.body) }}", onError="continueErrorOutput"),
        call_app("Register sample order", "orders", 460, 300, "={{ JSON.stringify($json.body) }}"),
        node("Reply with Telegram link", "respondToWebhook", 1.1, 720, -100, {
            "respondWith": "json", "responseBody": "={{ JSON.stringify($json) }}", "options": {}}),
        node("Reply order not accepted", "respondToWebhook", 1.1, 720, 120, {
            "respondWith": "json", "options": {"responseCode": 502},
            "responseBody": "={{ JSON.stringify({ error: 'order_not_registered', detail: $json.error?.message ?? $json.error }) }}"}),
    ], [("Order from website", "Register order"), ("Test with sample order", "Sample order"),
        ("Sample order", "Register sample order"), ("Register order", "Reply with Telegram link")]),
    workflow("scentReminders01", "2 - Reminders and expiry", [
        note("## Reminders and expiry\nReminder after 45 minutes, cancelled after 24 hours. Change both in the app's `.env`.\n\n"
             "Orders that already have a screenshot are never cancelled here.", -40, -240),
        node("Every 5 minutes", "scheduleTrigger", 1.2, 0, 0, every(5)),
        call_app("Send due reminders", "reminders", 480, 0),
        call_app("Cancel expired orders", "expiry", 240, 0),
    ], [("Every 5 minutes", "Cancel expired orders"),
        # Expiry first: after downtime a customer must not get a reminder and a cancellation together.
        ("Cancel expired orders", "Send due reminders")]),
    workflow("scentStaffAlerts", "3 - Staff alerts", [
        note("## Staff alerts\nMessages staff on Telegram when a screenshot needs review.\n\n"
             "If the screenshot is fine, staff are told only when the bank has not reported the money in time.", -40, -240),
        node("Every minute", "scheduleTrigger", 1.2, 0, 0, every(1)),
        call_app("Alert staff", "staff-alerts", 240, 0),
    ], [("Every minute", "Alert staff")]),
    workflow("scentMoneyIn0001", "4 - Money received", [
        note("## Money received\nThe order is confirmed here, when the bank says the money arrived, not when a screenshot looks right."
             "\n\n**Top:** the bank's SMS for an InstaPay transfer.\n**Bottom:** a card payment reported by the gateway.", -40, -290, 520, 220),
        hook("Bank SMS", "bank-sms", 0, 0),
        call_app("Match SMS to order", "bank-sms", 260, 0, "={{ JSON.stringify({ text: $json.body.text }) }}"),
        reply("Reply to phone", 520, 0),
        route("Result", "result", ["confirmed", "waiting_for_screenshot"], 780, 0),
        node("Order confirmed", "noOp", 1, 1060, -140, {}),
        node("Waiting for screenshot", "noOp", 1, 1060, 20, {}),
        node("Already known or not a transfer", "noOp", 1, 1060, 180, {}),
        hook("Card payment", "card-payment", 0, 340),
        call_app("Confirm card order", "card-payment", 260, 340, "={{ JSON.stringify($json.body) }}"),
        reply("Reply to gateway", 520, 340),
    ], [("Bank SMS", "Match SMS to order"), ("Match SMS to order", "Reply to phone"), ("Reply to phone", "Result"),
        ("Card payment", "Confirm card order"), ("Confirm card order", "Reply to gateway")]),
    workflow("scentDailyDigest", "6 - Twice a day summary", [
        note("## Twice a day summary\nAt 12:00 and 20:00 staff get what sold and every order that waits for their decision, "
             "with buttons to settle each one from Telegram.", -40, -240),
        node("At 12 and 20", "scheduleTrigger", 1.2, 0, 0, {"rule": {"interval": [{"field": "cronExpression", "expression": "0 12,20 * * *"}]}}),
        call_app("Send summary", "digest", 240, 0),
    ], [("At 12 and 20", "Send summary")]),
    workflow("scentDataset0001", "5 - Dataset check", [
        note("## Dataset check\n285 synthetic InstaPay receipts go through the same AI reader and rules as real customers. "
             "Takes about half a minute and sends nothing to anyone.", -40, -330, 520, 170),
        node("Start", "manualTrigger", 1, 0, 0, {}),
        call_app("AI reads 285 receipts", "dataset-check", 240, 0),
        node("One by one", "splitOut", 1, 480, 0, {"fieldToSplitOut": "items", "options": {}}),
        route("Decision", "decision", ["confirm", "ask_again", "wait_for_money"], 720, 0),
        node("Confirm order", "noOp", 1, 1020, -240, {}),
        node("Ask for a new screenshot", "noOp", 1, 1020, -80, {}),
        node("Looks fine but no money", "noOp", 1, 1020, 80, {}),
        node("Send to staff", "noOp", 1, 1020, 240, {}),
    ], [("Start", "AI reads 285 receipts"), ("AI reads 285 receipts", "One by one"), ("One by one", "Decision")]),
]
WORKFLOWS[5]["nodes"][2]["parameters"]["options"]["timeout"] = 180000
for wf, switch, targets in ((3, "Result", ["Order confirmed", "Waiting for screenshot", "Already known or not a transfer"]),
                            (5, "Decision", ["Confirm order", "Ask for a new screenshot", "Looks fine but no money", "Send to staff"])):
    WORKFLOWS[wf]["connections"][switch] = {"main": [[{"node": t, "type": "main", "index": 0}] for t in targets]}
# Second output of "Register order" is its error branch.
WORKFLOWS[0]["connections"]["Register order"]["main"].append([{"node": "Reply order not accepted", "type": "main", "index": 0}])


def run(command, data=None):
    """One command here, or on the server through ssh."""
    if ASKED.server:
        key = ["-i", ASKED.key, "-o", "IdentitiesOnly=yes"] if ASKED.key else []
        command = ["ssh", "-p", ASKED.ssh_port, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", *key, ASKED.server, shlex.join(command)]
    try:
        out = subprocess.run(command, input=data, text=True, encoding="utf-8", capture_output=True)
    except FileNotFoundError:
        sys.exit(f"{command[0]} is not installed on this computer.")
    if out.returncode:
        sys.exit(f"This step failed:\n{out.stderr or out.stdout}")
    return out.stdout


def in_n8n(script, data=None):
    out = run(["docker", "exec", "-i", ASKED.container, "sh", "-c", script], data).strip()
    print(out.splitlines()[-1] if out else "ok")


def wait_for_n8n():
    """Ready, not only awake: a new n8n prepares its database first, and a command in that moment breaks it."""
    run(["docker", "exec", ASKED.container, "sh", "-c",
         "for i in $(seq 60); do wget -qO- http://127.0.0.1:5678/healthz/readiness && exit 0; sleep 2; done; echo n8n does not answer >&2; exit 1"])


def main():
    if not FIRST:
        WORKFLOWS.pop()  # the dataset belongs to the demo shop
    usual = not (ASKED.server or ASKED.app_url)
    folder = ASKED.out or (HERE if FIRST and usual else HERE / CLIENT if usual else None)
    if folder:
        folder.mkdir(parents=True, exist_ok=True)
        for wf in WORKFLOWS:
            (folder / f"{wf['id']}.json").write_text(json.dumps(wf, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"Wrote {len(WORKFLOWS)} workflow files to {folder}")
    if not ASKED.install:
        return
    env = dotenv_values(client_paths(CLIENT)[0])
    creds = []
    for cred, header, key in ((API_CRED, "X-API-Key", "AUTOMATION_API_KEY"), (HOOK_CRED, "X-Webhook-Key", "N8N_WEBHOOK_KEY")):
        if not env.get(key):
            sys.exit(f"{key} is empty in {client_paths(CLIENT)[0]}")
        creds.append({**cred["httpHeaderAuth"], "type": "httpHeaderAuth", "data": {"name": header, "value": env[key]}})
    if ASKED.server:
        run(["docker", "compose", "-f", "/opt/shops/deploy/n8n/compose.yaml", "up", "-d"])
    wait_for_n8n()
    load = "f=$(mktemp); trap 'rm -f $f' EXIT; cat > $f; n8n import:{0} --input=$f"
    in_n8n(load.replace("{0}", "credentials"), json.dumps(creds))
    in_n8n(load.replace("{0}", "workflow"), json.dumps(WORKFLOWS, ensure_ascii=False))
    for wf in WORKFLOWS[:5]:  # the dataset check is started by hand
        in_n8n(f"n8n publish:workflow --id={wf['id']}")
    print("Installed. n8n opens them within about a minute; tools/try_n8n.py tells when.")


if __name__ == "__main__":
    main()
