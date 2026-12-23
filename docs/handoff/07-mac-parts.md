# 7. Mac parts and their replacements

The project was built on a Mac. This is everything that depends on it.

| On the Mac | What it is | On Windows | On Ubuntu or the VPS |
|---|---|---|---|
| **Apple reader** (`app/analysis/local_ocr.py`, `tools/ocr.swift`) | Apple's own free text reader reads the receipts | **Already replaced:** `app/analysis/server_ocr.py` with RapidOCR + Tesseract. Install it (chapter 2, step 8) | The same. On the VPS it is installed for you |
| **iCloud folder** (`BANK_SMS_FOLDER`) | The iPhone saves each bank SMS as a file, the Mac picks it up | Leave it empty | Leave it empty. The phone sends straight to the server (chapter 6) |
| **Start by itself** (`app/mac_service.py`) | macOS starts the shop at login and after a crash | Not made. Use the VPS for a real shop | Docker does it |
| **Stay awake** (`caffeinate`) | Stops the Mac from sleeping | Windows power settings | Not needed |
| **Local AI chat** (`LOCAL_AI_MODEL`, Ollama with Gemma) | Free AI that understands free text | Works with [Ollama](https://ollama.com) for Windows: `ollama pull gemma3:4b`, then `LOCAL_AI_MODEL=gemma3:4b`. Needs about 4 GB of free memory | Too heavy for a small VPS. The bot uses its built-in replies, or Claude with a paid key |
| **Paste from clipboard** (`pbpaste`) | Lets `set-token` read what you copied | Paste into the window with a right-click | Paste with `Ctrl+Shift+V` |

## How good is the replacement reader?

It was compared on the same pictures as Apple's reader:

- 20 real English InstaPay screens: amount, number and status right on all 20.
- 26 made-up **Arabic** screens: status found on 23, date on 14, amount on 10. Nothing was read **wrong**; the rest was left empty.

- The 285 made-up receipts gave the same result on a clean Windows and a clean Ubuntu machine: 280 decisions as expected, 0 wrongly confirmed, 270 of 271 transfer numbers right. It took 14 minutes on Windows and 5 on Ubuntu. (Apple's reader: 284, 0 and 271, in seconds.)

An empty field does not lose the order. The bank's message still decides, or staff do. Still, Arabic screens are the weak point, and the best thing to improve.

## Better readers you can look at

| Option | Good | Watch out |
|---|---|---|
| Keep RapidOCR + Tesseract | Free, private, already built | Weak on Arabic screens |
| Claude (`ANALYSIS_MODE=anthropic`) | Already built. Needs only a key | Paid per picture, pictures leave the server, not run live yet |
| PaddleOCR or EasyOCR | Free, both have Arabic models | Not built. Heavier: test the memory on your VPS |
| Windows' own OCR | Free on Windows | Not built, and does not exist on the Linux VPS |

To compare models fairly, use `python -m tools.ai_test.compare` (it shows its plan and cost before it sends anything).

**To add a reader:** write one file in `app/analysis/` with a class that has `analyze(image_bytes, media_type, ctx)` and returns an `AnalysisResult`, and choose it in `app/analysis/__init__.py`. If it only returns lines of text with their places, `extract_fields()` in `local_ocr.py` finds the amount, date and reference for you. Leave a value empty when unsure. Never guess an amount.

**To measure it:** `python -m app.dataset` runs 285 made-up receipts through the reader and the rules. `wrongly_confirmed` must stay **0**. For real screenshots put them in `data/real-receipts/` (never uploaded) and run `python -m app.try_receipts`.
