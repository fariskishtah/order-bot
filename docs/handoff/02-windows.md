# 2. Run it on Windows

Windows 10 or 11, 64-bit. Use **PowerShell** (Start menu > type `PowerShell`). Run one line at a time.

## Step 1: Install the tools

```powershell
winget install --id Git.Git -e
winget install --id GitHub.cli -e
winget install --id Python.Python.3.12 -e
```

Close PowerShell and open it again, or the new programs are not found. Then check:

```powershell
git --version
py -3.12 --version
```

The second line must say `Python 3.12.x`. Other versions are refused by the setup.

## Step 2: Get the project

Accept the GitHub invitation from your email first, or the project looks as if it does not exist.

```powershell
gh auth login
cd $HOME
gh repo clone fariskishtah/order-bot
cd order-bot
```

Keep it out of OneDrive and Google Drive folders: they lock the database file.

## Step 3: Prepare it

```powershell
py -3.12 tools\first_setup.py
```

This makes `.venv` (the project's own Python), installs the packages, writes a `.env` file with fresh secrets, and adds demo orders. Running it again is safe: it never replaces your `.env`.

## Step 4: Make your own test bot

One bot can run in one place only. Use your own, not the shop's.

1. In Telegram open **@BotFather** (with the blue tick) and send `/newbot`.
2. Give it any name, then a username that ends in `bot`.
3. BotFather sends a token. Copy it, run the next line, paste it (nothing shows while you paste) and press Enter.

```powershell
.venv\Scripts\python -m app.manage set-token
```

## Step 5: Start

```powershell
.venv\Scripts\python -m app
```

- Shop: <http://127.0.0.1:8000>
- Staff panel: <http://127.0.0.1:8000/admin>. The password is `ADMIN_PASSWORD` in `.env` (`notepad .env`).
- Stop with `Ctrl+C`.

If Windows Firewall asks, choose **Cancel** or private networks only. Nothing needs to reach your PC from outside.

## Step 6: Get staff alerts

1. Send `/myid` to your bot. It answers with a number.
2. Write it in `.env`: `STAFF_CHAT_ID=that number`
3. Stop the app and start it again.

## Step 7: Try the whole journey

1. Open the shop page, order something, open the bot from the link and press **Start**.
2. In the panel open **لوحة الديمو** (demo panel), choose the first scenario, and download its screenshot.
3. Send that picture to the bot.
4. The order now waits for review in the panel. Confirm it, and watch the message arrive in Telegram.

In this default mode (`ANALYSIS_MODE=simulation`) the picture is **not** read; the result comes from the scenario you chose. The next step turns on real reading.

## Step 8: Real picture reading (optional)

```powershell
winget install --id UB-Mannheim.TesseractOCR -e
```

Tesseract needs its Arabic file. Open PowerShell **as administrator** and run:

```powershell
Invoke-WebRequest https://github.com/tesseract-ocr/tessdata_fast/raw/main/ara.traineddata -OutFile "C:\Program Files\Tesseract-OCR\tessdata\ara.traineddata"
[Environment]::SetEnvironmentVariable("Path", [Environment]::GetEnvironmentVariable("Path","Machine") + ";C:\Program Files\Tesseract-OCR", "Machine")
```

Open a new normal PowerShell in the project folder:

```powershell
tesseract --list-langs
py -3.12 tools\first_setup.py --reader
```

The first line must list both `ara` and `eng`. Then set `ANALYSIS_MODE=local` in `.env` and start the app again. If it complains about a missing DLL, install Microsoft's "Visual C++ Redistributable x64".

Test it without touching any order. It reads 285 pictures and took 14 minutes on a small Windows machine:

```powershell
.venv\Scripts\python -m app.dataset
```

## Step 9: Run the tests

```powershell
.venv\Scripts\python -m pytest -q
```

This takes about five minutes on Windows. A few tests for the Mac's reader are skipped; none may fail.

## Keeping it on

For trying things, leave the PowerShell window open and turn sleep off in Windows power settings. A paying shop belongs on the server (chapter 5), not on a PC.
