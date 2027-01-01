"""Company-name matching shared by the eligibility check, caps, and the duplicate check."""

from __future__ import annotations

import re

_SUFFIX_RE = re.compile(r"(?i)\b(?:inc|llc|ltd|corp|corporation|co|company|plc|gmbh|technologies)\b\.?")


def norm_company(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", _SUFFIX_RE.sub(" ", name).lower()).split())


def _run_together(name: str) -> set[str]:
    """The name as one word, with its endings taken off one at a time: "Gainwell Technologies LLC" is
    "gainwelltechnologiesllc", "gainwelltechnologies" and "gainwell"."""
    words, forms = re.sub(r"[^a-z0-9 ]+", " ", name.lower()).split(), set()
    while words:
        forms.add("".join(words))
        if not _SUFFIX_RE.fullmatch(words.pop()):
            break
    return forms


def contains_word(haystack: str, needle: str) -> bool:
    return bool(re.search(rf"(?<![A-Za-z0-9]){re.escape(needle)}(?![A-Za-z0-9])", haystack, re.IGNORECASE))


def same_company(a: str, b: str) -> bool:
    """"Salesforce" and "Salesforce, Inc." match; "Meta" and "Metabase" don't. A name run together from a site's address
    matches its proper spelling: "Bmwgroup" and "BMW Group" (2026-12-31)."""
    na, nb = norm_company(a), norm_company(b)
    return bool(na and nb) and (na == nb or contains_word(na, nb) or contains_word(nb, na)
                               or not _run_together(a).isdisjoint(_run_together(b)))


def mask_company(text: str, company: str, placeholder: str = "the company") -> str:
    """The text with the company's own name ("Seven Research", or "Acme Robotics" for "Acme Robotics, Inc.") swapped
    for a placeholder, so the number words in a name aren't read as claims: "Seven Research" read as the number 7 and
    every sentence that named the company was refused (2026-12-05)."""
    forms = {company.strip(), " ".join(_SUFFIX_RE.sub(" ", company).replace(",", " ").split())}
    for name in sorted((f for f in forms if f), key=len, reverse=True):
        text = re.sub(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", placeholder, text, flags=re.IGNORECASE)
    return text


def norm_title(title: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9+#]+", " ", title.lower()).split())
