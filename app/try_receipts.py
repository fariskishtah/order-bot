"""Shows what the on-device reader finds in real receipts. Saves and sends nothing.

    python -m app.try_receipts [folder]      default folder: data/real-receipts (kept out of git)
"""

from __future__ import annotations

import sys
from pathlib import Path

from .analysis.local_ocr import extract_fields, read_images
from .config import PROJECT_ROOT

FIELDS = {"amount_egp": "amount", "transfer_datetime": "date", "recipient": "to",
          "transaction_reference": "reference", "transfer_status": "status"}


def main() -> None:
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else PROJECT_ROOT / "data" / "real-receipts"
    images = sorted(p for p in folder.glob("*") if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".heic"})
    if not images:
        sys.exit(f"No images in {folder}")
    complete = 0
    for path, result in zip(images, read_images(images), strict=True):
        print(f"\n{path.name}")
        if "error" in result:
            print("  could not open this image")
            continue
        values = extract_fields(result["lines"]).model_dump()
        for key, label in FIELDS.items():
            print(f"  {label:10} {values[key] if values[key] is not None else 'NOT FOUND'}")
        complete += all(values[k] is not None for k in FIELDS)
    print(f"\n{complete} of {len(images)} read completely")


if __name__ == "__main__":
    main()
