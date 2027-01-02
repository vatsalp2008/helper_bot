"""The ATS check: what an applicant tracking system reads from the built resume (Vatsal, 2027-01-01: "make sure almost all
keywords are included (more than 70-75%) and ATS check passes").

These systems take the text out of the PDF and look in it for his contact details, the sections, each job and the posting's
words. So this reads the file itself, not the data it was made from: a word split at a line's end, a symbol the font has no
name for, or a block out of order looks right on the page and is lost to them.
"""

from __future__ import annotations

import re
import subprocess
import unicodedata
from pathlib import Path
from typing import Iterable, Optional

from .latex import find_binary
from .render import _SUP2, _WORD_SUBS, ExperienceContent, ResumeContent
from .validate import Report, in_text

SECTIONS = ("Education", "Technical Skills", "Experience", "Projects", "Relevant Coursework")  # the template's, in order
# the forms a parser's own pattern expects. A long dash isn't one: the phone printed as "(206) 555–0100" until 2027-01-01
_PHONE_RE = re.compile(r"(?:\(\d{3}\)|\d{3})[-. ]?\d{3}[-. ]?\d{4}(?!\d)")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_SAME = {**dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"), "-"), 0x2018: "'", 0x2019: "'", 0x201C: '"',
         0x201D: '"', 0x223C: "~"}  # $\sim$, the centered tilde
# render.py's own placeholders, and an underscore, which the font draws as a rule: "with_umask" reads as "with umask"
_PRINTED = {0xE000: '"', 0xE001: '"', 0xE002: "'", 0xB2: _SUP2, 0xB3: "3", 0xD7: "x", ord("_"): " "}


def read(pdf: Path) -> Optional[str]:
    """The PDF's text in reading order. None when pdftotext isn't there."""
    binary = find_binary("pdftotext")
    if binary is None:
        return None
    proc = subprocess.run([str(binary), "-enc", "UTF-8", str(pdf), "-"], capture_output=True, text=True, timeout=60)
    return proc.stdout if proc.returncode == 0 else None


def plain(text: str) -> str:
    """One form for comparing: lowercase, single spaces, plain dashes and quotes. A ligature stays one ("ﬁ" isn't "fi"), since
    a parser that looks for "efficient" wouldn't find it."""
    return " ".join(unicodedata.normalize("NFC", text).translate(_SAME).split()).lower()


def as_printed(text: str) -> str:
    """Resume text the way the page prints it: no bold marks, one dash for "--", and render.py's words for symbols ("≥5" is
    "at least 5")."""
    for pattern, words in _WORD_SUBS:
        text = pattern.sub(words, text)
    return plain(text.replace("**", "").replace("--", "-").translate(_PRINTED))


def _expected(content: ResumeContent) -> Iterable[tuple[str, str]]:
    """Every heading and line a parser should find, from the top down."""
    yield "name", content.header.name
    yield "section", SECTIONS[0]
    yield "section", SECTIONS[1]
    for line in content.skills_lines:
        yield f"skills line ({line.label})", f"{line.label}: {', '.join(line.items)}"
    yield "section", SECTIONS[2]
    for job in content.experience:
        name = job.title.split(",")[0]
        yield name, job.title
        for n, b in enumerate(job.bullets, 1):
            yield f"{name} bullet {n}", b
    yield "section", SECTIONS[3]
    for p in content.projects:
        name = p.title.split(":")[0]
        yield name, p.title
        for n, b in enumerate(p.bullets, 1):
            yield f"{name} bullet {n}", b
    yield "section", SECTIONS[4]
    yield "coursework", " | ".join(content.coursework)


def check(pdf: Path, content: ResumeContent, keywords: Iterable[str], r: Report) -> None:
    """Errors for whatever a parser would miss. `keywords` are the posting's words the resume is meant to show."""
    raw = read(pdf)
    if raw is None:
        r.warn("ats", "pdf", "pdftotext is unavailable, so the ATS check didn't run")
        return
    before, text = len(r.errors), plain(raw)
    if not text:
        r.error("ats", "pdf", "has no text a parser can read")
        return
    _contact(raw, text, content, r)
    lines = [plain(line) for line in raw.splitlines()]
    for section in SECTIONS:
        if section.lower() not in lines:
            r.error("ats", section, "a parser doesn't find this section's heading on a line of its own")
    at = 0
    for where, words in _expected(content):
        want = as_printed(words)
        if _SUP2 in want:  # "R²" reads as "R2", or as R with the 2 on a line of its own
            want = next((w for d in ("2", "") if (w := want.replace(_SUP2, d)) in text), want.replace(_SUP2, "2"))
        found = text.find(want, at)
        if found >= 0:
            at = found + len(want)
        elif want in text:
            r.error("ats", where, "a parser reads it out of order")
        else:
            r.error("ats", where, f"a parser doesn't read it whole: it stops after '{_read_part(want, text)}'. Reword it there")
    details = [("Education", content.grad_date_display)]
    for row in (*content.experience, *content.projects):
        name = re.split("[,:]", row.title)[0]
        beside = (row.org, row.location) if isinstance(row, ExperienceContent) else (", ".join(row.tech_tags),)
        details += [(name, d) for d in (*beside, row.dates)]
    for where, detail in details:
        if as_printed(detail) not in text:
            r.error("ats", where, f"a parser doesn't read '{detail}'")
    words = list(dict.fromkeys(keywords))
    lost = [w for w in words if not in_text(w, text)]
    if lost:
        r.error("ats", "keywords", f"on the resume, but not in the text a parser reads: {', '.join(lost)}")
    r.ats = {"ok": len(r.errors) == before, "keywords": len(words) - len(lost)}


def _contact(raw: str, text: str, content: ResumeContent, r: Report) -> None:
    """From the profile's header, so a problem here is fixed there (data/profile.yaml), not in the wording."""
    top = content.header
    if top.email.lower() not in (m.lower() for m in _EMAIL_RE.findall(raw)):
        r.error("ats", "contact", "a parser doesn't find the email address (the header in data/profile.yaml)")
    digits = re.sub(r"\D", "", top.phone)[-10:]
    if digits not in (re.sub(r"\D", "", m) for m in _PHONE_RE.findall(raw)):
        r.error("ats", "contact", "a parser doesn't find the phone number (the header in data/profile.yaml)")
    if as_printed(top.location) not in text:
        r.error("ats", "contact", "a parser doesn't find the location (the header in data/profile.yaml)")


def _read_part(want: str, text: str) -> str:
    """The last words of `want` a parser still reads, for the message."""
    n = len(want)
    while n and want[:n] not in text:
        n -= 1
    return want[max(0, n - 40):n].strip() or "its start"


def lines(r: Report) -> list[str]:
    """For the message when the resume is built."""
    if not r.ats:
        return []
    return [f"ATS check passed: a parser reads your contact details, all {len(SECTIONS)} sections in order, every bullet and "
            f"skills line, and all {r.ats['keywords']} matched keywords from the PDF"]
