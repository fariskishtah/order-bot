# 5. Your VPS and our workflows

The server runs each shop as its own container. A small web server (Caddy) stands in front and gets free https certificates by itself. n8n on the server is optional.

```
Internet ──https──> Caddy ──> shop container (app + bot + database)
                                    ▲
                       n8n container (private, optional)
```

You send everything **from your own computer** with one command. Nothing is typed into the server by hand except the first preparation.

## What you need

| | |
|---|---|
| Server | **Ubuntu 24.04**, 2 GB of memory for one shop without n8n, **4 GB with n8n** |
| Access | Its address, and login with an SSH key |
| A name | A domain or subdomain that points to the server, for example `shop.example.com` |
| Open ports | 22, 80 and 443 in the VPS company's firewall page |

> **Does the VPS already run something else?** Then stop here. `setup-server.sh` turns off password logins and allows restarts at 02:00 UTC for updates, and Caddy needs ports 80 and 443 for itself. It is written for a fresh server. Use a new VPS, or ask Codex to adapt `deploy/` to the web server that is already there (prompt 4 in `CODEX-PROMPTS.md`).

## Step 1: SSH key

On your computer (PowerShell or Ubuntu). Skip the first line if you already have a key:

```bash
ssh-keygen -t ed25519
```

Put the public key on the server. Many VPS panels have a box for it. Otherwise, on Windows:

```powershell
type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh root@ADDRESS "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 700 ~/.ssh && chmod 600 ~/.ssh/authorized_keys"
```

On Ubuntu: `ssh-copy-id root@ADDRESS`

Check that `ssh root@ADDRESS` logs in **without a password** before going on. Some companies use the name `ubuntu` in place of `root`.

If your key has a passphrase, load it first with `ssh-add`, because the tools here cannot ask for it.

## Step 2: Point the name at the server

At your domain company add a record: type `A`, name `shop`, value = the server's address. A free name from duckdns.org also works. Check with `nslookup shop.example.com`; it must show the server's address, or the certificate will fail.

## Step 3: Prepare the server (once)

```bash
scp deploy/setup-server.sh root@ADDRESS:
ssh root@ADDRESS "sudo bash setup-server.sh"
```

It installs Docker, allows logins by key only, turns on security updates, and adds swap memory.

## Step 4: Make a shop

The demo shop `scent-maison` stays on your computer. A server shop needs its own folder. On Windows write `.venv\Scripts\python` where you see `.venv/bin/python`.

```bash
.venv/bin/python -m app.manage new-client my-shop
```

1. Edit `clients/my-shop/shop.toml`: name, products, prices, deposit, InstaPay account. Keep `demo = true` until you take real money.
2. Check it: `.venv/bin/python -m app.manage check-client my-shop`
3. Give it its own new bot: `.venv/bin/python -m app.manage --client my-shop set-token`
4. In `clients/my-shop/.env` set these. Change the line if the name is already there, add it if not:

```ini
STAFF_CHAT_ID=your number from /myid
BANK_SMS_SENDER=the bank's sender name exactly as the phone shows it
AUTO_CONFIRM=true
MATCH_WITHOUT_REFERENCE=true
SERVER_N8N=on
```

`SERVER_N8N=on` only if you want n8n on the server. Without it the app does reminders, alerts and summaries by itself, and you can skip step 6.

5. Start it once here so its database exists, look at it, then stop it with `Ctrl+C`. The address is `http://127.0.0.1:` and the `PORT` in its `.env`:

```bash
.venv/bin/python -m app --client my-shop
```

If it says `ANALYSIS_MODE=local needs the free receipt reader`, either finish the picture reading step of chapter 2 or 3, or write `ANALYSIS_MODE=simulation` for this moment and put `local` back before step 5. On the server the reader is always installed.

## Step 5: Send it

Stop the shop on your computer first. One bot cannot run in two places.

```bash
.venv/bin/python -m tools.server send my-shop --first --to root@ADDRESS --host shop.example.com
```

The first time takes several minutes. It ends with `The shop is running.` Open `https://shop.example.com` and `https://shop.example.com/admin`.

## Step 6: n8n on the server, connected to our workflows

```bash
.venv/bin/python n8n/build.py --client my-shop --server root@ADDRESS --install
```

This starts n8n on the server, gives it the shop's keys, imports the workflows with the right inside address, and switches them on.

n8n is **not** open to the internet, on purpose: whoever opens it can read customers' orders. To see it, keep this running and open <http://localhost:5679>:

```bash
ssh -N -L 5679:127.0.0.1:5678 root@ADDRESS
```

Create the owner account at once. Then test the connection in another window (it adds one made-up order):

```bash
.venv/bin/python tools/try_n8n.py --client my-shop --n8n http://localhost:5679
```

If n8n ever stops, the app takes over after 5 minutes and tells staff.

## Orders from an outside website

A shop with its own website can send orders in, from the website's **server** (never from the page itself, because the key would be visible):

```bash
curl -X POST https://shop.example.com/api/automation/orders -H "X-API-Key: AUTOMATION_API_KEY of this shop" -H "Content-Type: application/json" -d '{"external_id":"web-1001","name":"Test","phone":"01012345678","address":"Cairo","items":[{"sku":"LB-DRESS-M","quantity":1}]}'
```

The answer holds the customer's Telegram link. The `sku` must exist in `shop.toml`. Sending the same `external_id` again returns the first order. This key can also report payments, so treat it like a password.

## Every day after that

| I want to | Command |
|---|---|
| Send new code | `python -m tools.server send my-shop --to root@ADDRESS --host shop.example.com` |
| Send a changed `.env` | `python -m tools.server settings my-shop --to root@ADDRESS --host shop.example.com` |
| Save a copy of the orders | `python -m tools.server backup my-shop --to root@ADDRESS` |
| Read the log | `ssh root@ADDRESS docker logs --tail 100 shop-my-shop-shop-1` |
| Stop the shop | `ssh root@ADDRESS "cd /opt/shops && bash deploy/on-server.sh stop my-shop"` |
| See what runs | `ssh root@ADDRESS docker ps` |

- Changed `shop.toml` goes with `send`. Changed `.env` goes with `settings`.
- The server's `.env` is replaced by yours, so keep each shop's `.env` on **one** person's computer.
- Run `backup` often. The daily copies the app makes are on the same server and are lost with it.
- Set `HEARTBEAT_URL` to an address from healthchecks.io, or nobody hears when the server stops.

Where things are on the server: code in `/opt/shops`, orders and photos in `/opt/shop-data/<shop>`.

## Moving the owner's live shop

The shop that runs now is on the owner's Mac and is not on GitHub, because it holds a real number and real orders. The owner moves it from the Mac:

1. You prepare the server (steps 1 to 3) and add the owner's public SSH key to it.
2. You give the owner two things: the address and the host name. No passwords.
3. The owner stops the shop on the Mac and runs the `send --first` command.

Whoever controls the server can read that shop's orders and secrets. Agree on that together first.
