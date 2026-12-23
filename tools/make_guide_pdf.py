"""Makes docs/handoff/order-bot-guide.pdf from the chapters beside it. Run it after changing a chapter.

    python tools/make_guide_pdf.py        needs pandoc and Google Chrome (CHROME=path when it is somewhere unusual)
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "docs" / "handoff"
REPO = "https://github.com/fariskishtah/order-bot"
PLACES = (os.getenv("CHROME"), "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", shutil.which("google-chrome"),
          shutil.which("chromium"), r"C:\Program Files\Google\Chrome\Application\chrome.exe")

CSS = """
@page { size: A4; margin: 19mm 17mm 18mm; @bottom-right { content: counter(page); font: 9pt Helvetica, Arial; color: #66727d }
        @bottom-left { content: "order-bot guide"; font: 9pt Helvetica, Arial; color: #66727d } }
@page :first { @bottom-right { content: none } @bottom-left { content: none } }
body { font: 10.4pt/1.5 "Helvetica Neue", Helvetica, Arial, sans-serif; color: #1d2730; margin: 0 }
h1 { font-size: 21pt; line-height: 1.2; color: #1f5f45; margin: 0 0 5mm; break-before: page }
h2 { font-size: 13.5pt; margin: 7mm 0 2mm; color: #1d2730 } h3 { font-size: 11.2pt; margin: 5mm 0 1.5mm }
h1, h2, h3 { break-after: avoid } p, li { orphans: 3; widows: 3 } p { margin: 0 0 2.6mm }
ul, ol { margin: 0 0 3mm; padding-left: 6mm } li { margin-bottom: 1mm } li > p { margin-bottom: 1.4mm }
a { color: #1f5f45; text-decoration: none }
code { font: 8.9pt Menlo, Consolas, monospace; background: #eef1f3; padding: .3mm 1mm; border-radius: 1mm; overflow-wrap: anywhere }
pre { background: #f3f5f7; border: .3mm solid #d5dbe0; border-radius: 1.5mm; padding: 2.6mm 3.2mm; margin: 0 0 3.4mm; white-space: pre-wrap; break-inside: avoid }
pre code { background: none; padding: 0; font-size: 8.5pt; line-height: 1.5; overflow-wrap: anywhere }
table { border-collapse: collapse; width: 100% !important; margin: 0 0 4mm; font-size: 9.3pt; line-height: 1.4 }
th { text-align: left; border-bottom: .5mm solid #1f5f45; padding: 1.4mm 2mm } td { border-bottom: .2mm solid #cfd6dc; padding: 1.5mm 2mm; vertical-align: top }
thead:not(:has(th:not(:empty))) { display: none } tr { break-inside: avoid } table:not(:has(tbody tr:nth-child(9))) { break-inside: avoid } td code { font-size: 8.2pt }
blockquote { margin: 0 0 4mm; padding: 2.6mm 4mm; background: #fdf0e4; border: .3mm solid #e3b98f; border-radius: 1.5mm; break-inside: avoid } blockquote p { margin: 0 }
img { max-width: 100%; display: block; margin: 0 auto } figure { margin: 0 0 4mm } figcaption { display: none }
.cover { padding-top: 48mm } .cover b.t { display: block; font-size: 34pt; line-height: 1.12; color: #1f5f45; margin-bottom: 5mm }
.cover p { font-size: 13pt; max-width: 135mm } .cover ol { list-style: none; padding: 0; margin-top: 14mm; font-size: 11.5pt } .cover ol li { margin-bottom: 2.2mm }
.cover small { display: block; margin-top: 14mm; color: #66727d; font-size: 9.5pt }
"""


def main() -> None:
    chrome = next((p for p in PLACES if p and Path(p).exists()), None)
    if not (chrome and shutil.which("pandoc")):
        raise SystemExit("This needs pandoc and Google Chrome.")
    chapters = [*sorted(HERE.glob("0*.md")), HERE / "CODEX-PROMPTS.md"]
    body, contents = [], []
    for number, chapter in enumerate(chapters, 1):
        html = subprocess.run(["pandoc", "-f", "gfm", "-t", "html", "--no-highlight", "--id-prefix", f"c{number}-", str(chapter)],
                              check=True, capture_output=True, encoding="utf-8").stdout
        title = re.sub(r"^\d+\. ", "", chapter.read_text(encoding="utf-8").splitlines()[0].lstrip("# "))
        html = re.sub(r"<h1[^>]*>.*?</h1>", f'<h1 id="chapter{number}">{number}. {title}</h1>', html, count=1, flags=re.S)
        contents.append(f'<li><a href="#chapter{number}">{number}. {title}</a></li>')
        body.append(html)
    cover = f"""<div class="cover"><b class="t">order-bot<br>Partner guide</b>
<p>How the project works, how to run it on Windows and Ubuntu, how to connect your VPS, n8n, a phone and WhatsApp, and what is left to build.</p>
<ol>{"".join(contents)}</ol><small>Code: <a href="{REPO}">{REPO}</a> (private, by invitation)<br>
{date.today():%d %B %Y}. The same text is in docs/handoff in the repository, where it is kept up to date.</small></div>"""
    page = f'<!doctype html><html lang="en"><meta charset="utf-8"><title>order-bot partner guide</title><base href="{HERE.as_uri()}/"><style>{CSS}</style>{cover}{"".join(body)}</html>'
    # Links between pages of the documentation lead to GitHub, because the PDF travels alone.
    page = re.sub(r'href="(?!https?:|#|file:)([^"]+)"', lambda m: f'href="{REPO}/blob/main/docs/handoff/{m[1]}"', page)
    page = page.replace(f'<base href="{REPO}/blob/main/docs/handoff/', '<base href="')
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "guide.html"
        source.write_text(page, encoding="utf-8")
        subprocess.run([chrome, "--headless=new", "--disable-gpu", f"--user-data-dir={folder}/chrome", "--no-pdf-header-footer", "--generate-pdf-document-outline",
                        f"--print-to-pdf={HERE / 'order-bot-guide.pdf'}", source.as_uri()], check=True, capture_output=True, timeout=90)
    print(HERE / "order-bot-guide.pdf")


if __name__ == "__main__":
    main()
