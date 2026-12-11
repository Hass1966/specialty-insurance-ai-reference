"""Small, dependency free text helpers shared by retrieval, generation and grounding checks."""

from __future__ import annotations

import re

STOPWORDS = frozenset(
    """a an and are as at be been before but by can do does for from has have how if in into is it its
    must no not of on or our over that the their them then there these this those to under up was we
    what when where which while who will with within would you your any each every than once only
    after about also less more most other same so such too very should may might shall""".split()
)

# Words that appear in almost every document of a class. Filters already scope the class, so these
# carry no signal for picking a sentence and would make the extractive baseline over confident.
GENERIC = frozenset(
    """policy policies cover covered insurance insured insurer insure wording kestrel bay specialty
    cyber marine cargo commercial property professional indemnity business businesses""".split()
)

_WORD = re.compile(r"[a-z0-9][a-z0-9,.%]*[a-z0-9%]|[a-z0-9]")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


def stem(tok: str) -> str:
    for suffix in ("ification", "ified", "ifies", "ify"):  # notify, notified, notification -> notif
        if len(tok) > len(suffix) + 2 and tok.endswith(suffix):
            return tok[: -len(suffix)] + "if"
    if len(tok) > 4 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def tokens(text: str) -> list[str]:
    out = []
    for raw in _WORD.findall(text.lower()):
        raw = raw.strip(",.")
        if raw and raw not in STOPWORDS:
            out.append(stem(raw))
    return out


def content_tokens(text: str) -> set[str]:
    return {t for t in tokens(text) if t not in GENERIC and not _NUMBER.fullmatch(t)}


def numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in _NUMBER.findall(text)}


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT.split(text.strip()) if s.strip()]


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
