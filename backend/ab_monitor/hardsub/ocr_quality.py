"""Conservative checks for text that is safe to send for visual translation."""
from __future__ import annotations

import unicodedata

STRONG_READ_SCORE = 0.80


def normalize_text(text: str) -> str:
    return "\n".join(
        " ".join(line.split())
        for line in unicodedata.normalize("NFKC", text).splitlines()
        if line.strip()
    )


def readable_ocr_text(raw: str) -> str:
    """Keep legitimate short and mixed-script labels, but reject likely OCR noise."""
    if "\ufffd" in raw or any(not char.isspace() and unicodedata.category(char).startswith("C")
                             for char in raw):
        return ""
    text = normalize_text(raw)
    for line in text.splitlines():
        visible = [char for char in line if not char.isspace()]
        letters = [char for char in visible if char.isalpha()]
        if not letters or (len(letters) + sum(char.isdecimal() for char in visible)) * 2 < len(visible):
            return ""
        if len(letters) >= 4 and len({char.casefold() for char in letters}) == 1:
            return ""
    return text
