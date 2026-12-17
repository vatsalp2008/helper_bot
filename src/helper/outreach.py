"""Recruiter emails as Gmail drafts that Vatsal sends himself (Vatsal, 2026-12-16: "fill out those emails for me and
wait for me to hit send").

The drafts file (exports/recruiter_emails_*.md, written by Claude from the master list and the tracker) holds one
section per email: To, Subject, Attach (a markdown link to a tailored resume), a fenced body, and notes. helper turns
each ready section into a complete Gmail draft over IMAP (an APPEND into his Drafts folder, with the resume attached)
using the app password `helper inbox` already uses. He opens Drafts, reads each one, and clicks Send.

helper never sends email: there is no SMTP and no send call anywhere. A draft created twice is skipped (a record in
~/.helper/outreach.json, keyed by a hash of address and subject). Addresses are never printed in full.
"""

from __future__ import annotations

import hashlib
import imaplib
import json
import re
import time
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path
from typing import Any, Callable, Optional

from .config import Paths, env_value, load_yaml
from .errors import HelperError

STATE = Path.home() / ".helper" / "outreach.json"
HOST = "imap.gmail.com"
ALL_MAIL = '"[Gmail]/All Mail"'
_SECTION_RE = re.compile(r"^## (\d+)\. (.+?)\s*$", re.M)
_ADDRESS_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_FENCE_RE = re.compile(r"^```[^\n]*\n(.*?)^```\s*$", re.M | re.S)
# a To line that isn't simply an address: LinkedIn, no address, a guessed address
_NOT_DIRECT_RE = re.compile(r"(?i)linkedin|no address|unverified|likely|probably|guess|if you find")
_DASH_RE = re.compile("[—–]")


@dataclass
class Draft:
    number: int
    heading: str
    to: Optional[str] = None
    subject: str = ""
    attachment: Optional[Path] = None
    body: str = ""
    notes: list[str] = field(default_factory=list)
    manual: str = ""  # why this one stays with Vatsal (LinkedIn, no address, ...)

    @property
    def label(self) -> str:
        return f"{self.number}. {self.heading}"


def _field(section: str, name: str) -> str:
    m = re.search(rf"^\*\*{name}[^*]*:\*\*\s*(.*)$", section, re.M)
    return m.group(1).strip() if m else ""


def _signature(text: str) -> str:
    m = re.search(r"\*\*Signature used below\*\*\s*\n\s*```[^\n]*\n(.*?)\n```", text, re.S)
    return m.group(1).strip() if m else ""


def parse(md: Path) -> tuple[list[Draft], str]:
    """Every numbered section of the drafts file, and the signature block. Unnumbered sections (Millennium, with no
    contact) aren't emails."""
    text = md.read_text(encoding="utf-8")
    heads = list(_SECTION_RE.finditer(text))
    drafts = []
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        nxt = re.search(r"^## ", text[m.end():end], re.M)
        section = text[m.end(): m.end() + nxt.start()] if nxt else text[m.end():end]
        d = Draft(number=int(m.group(1)), heading=m.group(2))
        to_line = _field(section, "To")
        found = _ADDRESS_RE.findall(to_line)
        if len(found) == 1 and not _NOT_DIRECT_RE.search(to_line):
            d.to = found[0]
        else:
            d.manual = "no address on its To line" if not found else "its To line isn't a plain address"
            if re.search(r"(?i)linkedin", to_line):
                d.manual = "a LinkedIn message"
        d.subject = _field(section, "Subject")
        attach = _field(section, "Attach")
        link = next((target for _text, target in _LINK_RE.findall(attach) if target.lower().endswith(".pdf")), None)
        if link:
            d.attachment = (md.parent / link).resolve()
        body = _FENCE_RE.search(section)
        d.body = body.group(1).strip() if body else ""
        notes = section.split("**Notes:**", 1)[1] if "**Notes:**" in section else ""
        d.notes = [n.strip()[2:].strip() for n in notes.splitlines() if n.strip().startswith("- ")]
        drafts.append(d)
    return drafts, _signature(text)


def check(d: Draft) -> list[str]:
    """What keeps a draft from going to Gmail. Manual ones (LinkedIn, no address) stay with Vatsal."""
    if d.manual:
        return [d.manual]
    problems = []
    if not d.to or not _ADDRESS_RE.fullmatch(d.to):
        problems.append("no valid address")
    if not d.subject:
        problems.append("no subject")
    if not d.body:
        problems.append("no body")
    if d.attachment is None:
        problems.append("no resume linked on its Attach line")
    elif not d.attachment.is_file() or d.attachment.suffix.lower() != ".pdf":
        problems.append(f"the resume file is missing ({d.attachment.parent.name}/{d.attachment.name})")
    if _DASH_RE.search(f"{d.subject}\n{d.body}"):  # rule 4
        problems.append("an em or en dash")
    if re.search(r"\bGPA\b", f"{d.subject}\n{d.body}"):  # rule 3
        problems.append("it mentions GPA")
    return problems


def with_signature(body: str, signature: str) -> str:
    """The body, then the signature. A body that already ends on its own closing ("Thank you,") keeps it and drops
    the signature's "Best," so the email doesn't sign off twice."""
    lines = signature.splitlines()
    last = body.rstrip().splitlines()[-1].strip() if body.strip() else ""
    if last.endswith(",") and lines and lines[0].strip().endswith(","):
        lines = lines[1:]
    return body.rstrip() + "\n\n" + "\n".join(lines) + "\n"


def build_message(d: Draft, signature: str, sender_name: str, sender: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((sender_name, sender))
    msg["To"] = d.to
    msg["Subject"] = d.subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[-1])
    msg.set_content(with_signature(d.body, signature))
    if d.attachment is not None:
        msg.add_attachment(d.attachment.read_bytes(), maintype="application", subtype="pdf",
                           filename=d.attachment.name)
    return msg


def masked(address: str) -> str:
    """j***@example.com: enough to recognise, never the whole address on screen."""
    user, _, domain = (address or "").partition("@")
    return f"{user[:1]}***@{domain}" if domain else "?"


def key(d: Draft) -> str:
    return hashlib.sha256(f"{(d.to or '').lower()}|{d.subject}".encode()).hexdigest()[:20]


def _state(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        return {}


def drafts_folder(imap: Any) -> str:
    """The Drafts mailbox, by its \\Drafts flag (Gmail's is "[Gmail]/Drafts"), quoted for IMAP."""
    typ, lines = imap.list()
    for raw in lines or []:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        if "\\Drafts" in line:
            m = re.search(r'"([^"]+)"\s*$', line) or re.search(r"(\S+)\s*$", line)
            if m:
                return f'"{m.group(1)}"'
    raise HelperError("Gmail didn't show a Drafts folder over IMAP.")


def _connect(paths: Paths, connect: Callable[..., Any]) -> tuple[Any, str]:
    address = env_value(paths, "GMAIL_ADDRESS")
    password = (env_value(paths, "GMAIL_APP_PASSWORD") or "").replace(" ", "")
    if not address or not password:
        raise HelperError("Gmail isn't set up: put GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env (the app password "
                          "`helper inbox` uses).")
    try:
        imap = connect(HOST, 993, timeout=60)
        imap.login(address, password)
    except imaplib.IMAP4.error:
        raise HelperError("Gmail refused the sign-in: check GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env.") from None
    except OSError as exc:
        raise HelperError(f"couldn't reach Gmail ({exc}); check the internet connection and try again") from None
    return imap, address


def create_drafts(paths: Paths, md: Path, *, only: Optional[set[int]] = None, dry_run: bool = False,
                  say: Callable[[str], None] = print, connect: Callable[..., Any] = imaplib.IMAP4_SSL,
                  state_path: Optional[Path] = None) -> list[Draft]:
    """Put each ready draft in Gmail's Drafts with its resume attached. Never sends. Returns the drafts created."""
    from .models import Profile

    state_path = state_path or STATE
    drafts, signature = parse(md)
    if only:
        drafts = [d for d in drafts if d.number in only]
    state = _state(state_path)
    ready, blocked = [], []
    for d in drafts:
        problems = check(d)
        (blocked if problems else ready).append((d, problems))
    for d, problems in blocked:
        say(f"yours: {d.label}: {'; '.join(problems)}")
    todo = [d for d, _ in ready if key(d) not in state]
    for d, _ in ready:
        if key(d) in state:
            say(f"already in Drafts: {d.label} (created {state[key(d)].get('created', '?')})")
    if dry_run or not todo:
        for d in todo:
            attach = d.attachment.name if d.attachment else "no attachment"
            say(f"ready: {d.label} -> {masked(d.to or '')} | {d.subject} | {attach}")
        say(f"{len(todo)} ready, {len(blocked)} yours, {len(ready) - len(todo)} already drafted"
            + (" (dry run: nothing written)" if dry_run else "") + ".")
        return []
    name = Profile.model_validate(load_yaml(paths.profile)).header.name
    imap, sender = _connect(paths, connect)
    created = []
    try:
        folder = drafts_folder(imap)
        for d in todo:
            msg = build_message(d, signature, name, sender)
            typ, _ = imap.append(folder, "(\\Draft)", imaplib.Time2Internaldate(time.time()), msg.as_bytes())
            if typ != "OK":
                say(f"Gmail didn't take the draft for {d.label}; nothing else was tried for it.")
                continue
            state[key(d)] = {"number": d.number, "subject": d.subject, "message_id": msg["Message-ID"],
                             "created": time.strftime("%Y-%m-%d %H:%M")}
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps(state, indent=1), encoding="utf-8")
            created.append(d)
            say(f"drafted: {d.label} -> {masked(d.to or '')}"
                + (f" ({d.attachment.name} attached)" if d.attachment else ""))
            for note in d.notes:
                if re.match(r"(?i)before sending|\*\*apply", note):
                    say(f"   note: {note[:160]}")
    finally:
        try:
            imap.logout()
        except Exception:
            pass
    say(f"{len(created)} draft(s) are in Gmail's Drafts. Open each one, read it, and send it yourself.")
    return created


def status(paths: Paths, md: Path, *, say: Callable[[str], None] = print,
           connect: Callable[..., Any] = imaplib.IMAP4_SSL, state_path: Optional[Path] = None) -> None:
    """Which of the drafts helper created are still in Drafts, and which he has sent (Gmail search, read-only)."""
    state = _state(state_path or STATE)
    drafts, _ = parse(md)
    mine = [d for d in drafts if key(d) in state]
    if not mine:
        say("No drafts from this file yet: run `helper outreach drafts` first.")
        return
    imap, _ = _connect(paths, connect)
    try:
        imap.select(ALL_MAIL, readonly=True)

        def found(where: str, d: Draft) -> bool:
            subject = d.subject.replace('"', "")
            typ, data = imap.uid("SEARCH", "X-GM-RAW", f'"in:{where} to:{d.to} subject:(\\"{subject}\\")"')
            return typ == "OK" and bool(data and data[0] and data[0].split())

        for d in mine:
            where = "sent" if found("sent", d) else "still in Drafts" if found("drafts", d) else "not found"
            say(f"{d.label}: {where}")
    finally:
        try:
            imap.logout()
        except Exception:
            pass
