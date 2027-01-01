"""Emailed codes and account links, read by helper itself (Vatsal, 2026-11-27).

Sites send a one-time code or an account link to the application email: Oracle's "Confirm your identity" code,
Greenhouse's security code at Submit, and Workday's "Verify your candidate account" link. helper waits for that email in
Gmail (read-only, the app password `helper inbox` uses), takes the code or the link, and uses it once, only on the page
that asked for it:
- the email has to arrive after the page asked (with two minutes' grace for clocks);
- it has to come from that site's own mail for this company: Oracle by its tenant (egup.fa.sender... for the careers
  site at egup.fa...oraclecloud.com) or the company's name, Greenhouse by the company in its subject, and Workday by the
  link's host being the window's own host;
- a code is never printed, logged, saved, or shown to Claude;
- each email is used once, across windows too: a used email's Message-ID is kept only as a hash (USED), so a window
  opened minutes after another doesn't type the first window's spent code (WM, 2026-12-01);
- one window per company at a time between helper's Submit click and its Greenhouse code (CodeTurn): Greenhouse's code
  email names the company but not the job, so three Roblox windows that asked in the same second took each other's
  codes and none of them went through (2026-12-15).
CAPTCHAs stay Vatsal's (rule 6). Without GMAIL_* in .env, or when no email comes, the window waits for him as before.
"""

from __future__ import annotations

import email
import email.policy
import fcntl
import hashlib
import email.utils
import html
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Protocol
from urllib.parse import urlparse

from .config import Paths, env_value

GRACE = 120  # seconds: an email dated a little before the page asked still counts
USED = Path.home() / ".helper" / "used_code_emails.txt"  # hashes of the Message-IDs whose code or link was used
LOCKS = Path.home() / ".helper" / "locks"  # one file per company whose code a window is waiting for (CodeTurn)
WAIT = 240  # seconds to wait for the email
POLL = 6
# seconds after the page asks before a code is chosen: the page's own email lands a few seconds later, and until then an
# unused code from the window before (same tenant, inside GRACE) looks like the newest (DC Water, 2026-12-30: four of
# seven windows typed the previous window's leftover code and Oracle refused it)
SETTLE = 15
KINDS = ("oracle", "greenhouse", "workday", "successfactors", "ibmid")


@dataclass
class Request:
    kind: str  # oracle | greenhouse | workday | successfactors
    since: float  # when the page asked (epoch seconds)
    host: str  # the window's host
    company: str = ""
    hint: str = ""  # what the page shows of the code: IBMid's "V3280-" prefix


class Recent(Protocol):
    def recent(self) -> list[bytes]: ...  # whole messages from the last hour, oldest first
    def close(self) -> None: ...


def _when(msg: Any) -> Optional[float]:
    try:
        return email.utils.parsedate_to_datetime(str(msg.get("Date", ""))).timestamp()
    except (TypeError, ValueError, IndexError):
        return None


def _texts(msg: Any) -> tuple[str, str]:
    """(plain text, html) of a message."""
    plain, markup = "", ""
    for part in msg.walk():
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html"):
            continue
        try:
            content = part.get_content()
        except (LookupError, UnicodeError, AssertionError):
            payload = part.get_payload(decode=True) or b""
            content = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else str(payload)
        if kind == "text/plain":
            plain += content + "\n"
        else:
            markup += content + "\n"
    return plain, markup


def _words(plain: str, markup: str) -> str:
    from .htmltext import html_to_text

    text = plain if len(plain.strip()) >= 40 else (html_to_text(markup) if markup else plain)
    return re.sub(r"\s+", " ", text)


def links(plain: str, markup: str) -> list[str]:
    found = [html.unescape(u) for u in re.findall(r"""href\s*=\s*["'](https?://[^"']+)["']""", markup, re.I)]
    found += re.findall(r"https?://[^\s<>\"')\]]+", plain)
    # a link written out as text in an HTML-only email: Workday's "Verify your candidate account" (otp.workday.com)
    # has no href, so TruStage's and Thornton Tomasetti's links were never found (2026-11-30)
    shown = html.unescape(re.sub(r"<[^>]+>", " ", markup))
    found += [u for u in re.findall(r"https?://[^\s<>\"')\]]+", shown) if u not in found]
    return found


def _oracle_tenants(host: str) -> set[str]:
    """The tenant an Oracle careers host names: "egup" in egup.fa.us6.oraclecloud.com, "exvu" in
    fa-exvu-saasfaprod1.fa.ocs.oraclecloud.com (its sender is exvu.fa.sender@...)."""
    first = (host or "").lower().split(".")[0]
    m = re.match(r"fa-([a-z0-9]+)-", first)
    return {t for t in (first, m.group(1) if m else "") if t}


def _names(company: str, text: str) -> bool:
    from .inbox import _norm, company_keys

    hay = _norm(text)
    return any(f" {key} " in hay for key in company_keys(company))


def _initials(company: str, sender: str) -> bool:
    """An all-capitals company name of three letters or more spelled by the sender's capitals in order: "JPMC" is
    "JPMorgan Chase & Co. Human Resources" (2026-12-02; the run's company is the site's own short name)."""
    short = (company or "").strip()
    if not re.fullmatch(r"[A-Z]{3,6}", short):
        return False
    return "".join(re.findall(r"[A-Z]", sender or "")).startswith(short)


# "group": BMW's code came from BMW Group Recruiting at bmwgroup.com, and the window waited for it (2027-01-01)
_MAIL_WORDS = ("careers", "career", "jobs", "job", "recruiting", "recruitment", "talent", "hiring", "hr", "group")


def _own_domain(company: str, domain: str) -> bool:
    """The company's own mail domain: wm.com for WM, ralliant.com for Ralliant (its name, squashed, is the domain's
    name), or its careers domain: staples-careers.com for Staples (2026-12-02: Staples' Oracle code came from
    NoReply@staples-careers.com, and the window waited). A short name like "WM" has no inbox company keys, so this
    compares the whole name."""
    from .inbox import _GENERIC, _PLATFORMS, company_keys

    label = domain.split(".")[-2] if domain.count(".") >= 1 else ""
    squash = lambda t: re.sub(r"[^a-z0-9]", "", t.lower())  # noqa: E731
    names = ({squash(company or "")} | {squash(k) for k in company_keys(company or "")}) - {""}
    # a short first word names the company too: "Dell" in Dell Technologies, whose code came from
    # dellrecruiting@recruiting.dell.com (2026-12-08); the inbox keys skip words under five letters
    first = re.findall(r"[a-z0-9]+", (company or "").lower())[:1]
    if first and len(first[0]) >= 3 and first[0] not in _GENERIC | _PLATFORMS:
        names.add(first[0])
    # its first two or three words run together: GM Financial United States' code came from
    # noreply@oracle.gmfinancial.com (2026-12-18: two windows waited for codes that had come)
    words = re.findall(r"[a-z0-9]+", (company or "").lower())
    names |= {"".join(words[:n]) for n in (2, 3) if len(words) > n and len("".join(words[:n])) >= 6}
    # its initials: Idaho National Laboratory's code came from INL.GOV (2026-12-23: the window waited for a code that
    # had come)
    initials = "".join(w[0] for w in words if w not in {"of", "the", "and", "inc", "llc", "co", "corp", "ltd"})
    if len(initials) >= 3 and len(words) >= 3:
        names.add(initials)
    bare = squash(label)
    forms = {bare} | {bare[:-len(w)] for w in _MAIL_WORDS if bare.endswith(w)} \
        | {bare[len(w):] for w in _MAIL_WORDS if bare.startswith(w)}
    return bool(bare) and bool({f for f in forms if len(f) >= 2} & names)


def _sf_tenant(company: str, tenant: str) -> bool:
    """SuccessFactors names the company's site in its X-SuccessFactors-Sender header: "netjets" on NetJets' passcode
    email, sent as "Talent Acquisition Notification" with the company named nowhere else (2026-12-14: the window
    waited for a code that had come). "crocsinc" names Crocs too."""
    from .inbox import company_keys

    squash = lambda t: re.sub(r"[^a-z0-9]", "", t.lower())  # noqa: E731
    bare = squash(tenant)
    names = {n for n in {squash(company or "")} | {squash(k) for k in company_keys(company or "")} if len(n) >= 3}
    return len(bare) >= 3 and any(bare == n or bare.startswith(n) for n in names)


def match(raw: bytes, req: Request) -> Optional[str]:
    """The code (Oracle, Greenhouse, SuccessFactors) or the link (Workday) in this email, if it's the one this page
    asked for."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    when = _when(msg)
    if when is None or when < req.since - GRACE:
        return None
    name, addr = email.utils.parseaddr(str(msg.get("From", "")))
    addr = addr.lower()
    domain = addr.rpartition("@")[2]
    subject = re.sub(r"\s+", " ", str(msg.get("Subject", "")))
    plain, markup = _texts(msg)
    text = _words(plain, markup)
    if req.kind == "greenhouse":
        if not (domain.endswith("greenhouse-mail.io") or domain.endswith("greenhouse.io")) \
                or not re.search(r"(?i)security code", subject):
            return None
        if req.company and not _names(req.company, subject):
            return None
        m = re.search(r"(?i)security code field on your application:?\s*([A-Za-z0-9]{6,12})\b", text)
        return m.group(1) if m else None
    if req.kind == "oracle":
        own = _own_domain(req.company, domain)  # WM's code comes from noreply...@wm.com (2026-12-01)
        local = addr.split("@")[0]
        tenants = _oracle_tenants(req.host)
        # GM Financial's comes from exvu.fa.sender@oracle.gmfinancial.com, the tenant of its careers site
        # fa-exvu-saasfaprod1.fa.ocs.oraclecloud.com (2026-12-07): the window waited for a code that had come
        fa_sender = bool(re.fullmatch(r"[a-z0-9]+\.fa\.sender(\.\d+)?", local)) and "oracle" in domain.split(".") \
            and local.split(".")[0] in tenants
        if "oraclecloud.com" not in domain and not domain.endswith("oracle.com") and not own and not fa_sender:
            return None
        if not re.search(r"(?i)identity|verification code|pass ?code", f"{subject} {text}"):
            return None
        if local.split(".")[0] not in tenants:
            if not (own or (req.company and (_names(req.company, f"{name} {text}") or _initials(req.company, name)))):
                return None
        m = re.search(r"(?i)(?:pass ?code|verification code|confirm your identity[^:]{0,80})\s*:?\s*(\d{4,8})\b", text)
        return m.group(1) if m else None
    if req.kind == "successfactors":
        # "One-Time Password for Candidate Account Verification" from <company>'s SuccessFactors, sent as "Hyundai
        # Recruiting Team" (2026-12-03): the code is the first 6 to 8 digit number after the words. Or from the
        # company's own domain: Grainger's came as "Grainger Careers <noreply@grainger.com>" (2026-12-04)
        own = _own_domain(req.company, domain)
        if not re.search(r"(?:^|\.)(successfactors|sapsf)\.(com|eu)$|(?:^|\.)ns2cloud\.com$", domain) and not own:
            return None
        # Crocs' says only "OTP": "Please use the below OTP to log into your account with Crocs Careers. OTP 123456",
        # from "Recruitment Department" at crocs.com (2026-12-14: the window waited for a code that had come)
        words = r"(?i:one[- ]time password|pass ?code|verification code)|\bOTP\b"
        if not re.search(words, f"{subject} {text}"):
            return None
        if req.company and not (own or _names(req.company, f"{name} {subject} {text}") or _initials(req.company, name)
                                or _sf_tenant(req.company, str(msg.get("X-SuccessFactors-Sender", "") or ""))):
            return None
        m = re.search(rf"(?:{words})[\s\S]{{0,200}}?(?<!\d)(\d{{6,8}})(?!\d)", text)
        return m.group(1) if m else None
    if req.kind == "ibmid":
        # IBMid's "Enter the code sent to your email": a 6-digit code from ibmacct@iam.ibm.com, shown on the page after
        # its prefix ("V3280-"); only the email with that prefix is this page's (IBM, 2026-12-25)
        if not (domain == "iam.ibm.com" or domain.endswith(".iam.ibm.com")):
            return None
        prefix = re.escape(req.hint.strip().rstrip("-"))
        m = re.search(rf"\b{prefix}\s*-\s*(\d{{6}})\b", text) if prefix else None
        return m.group(1) if m else None
    if req.kind == "workday":
        if not re.search(r"(?i)verify|activate|confirm", subject):
            return None
        for url in links(plain, markup):
            parsed = urlparse(url)
            if (parsed.hostname or "").lower() == req.host.lower() and "/activate/" in parsed.path:
                return url
        return None
    return None


# ------------------------------------------------------------------- the employer's "thank you for applying" email

_APPLIED_RE = re.compile(r"(?i)\bthank(?:s| you) for (?:applying|your application|submitting|your interest in)\b"
                         r"|\b(?:your )?application (?:has been |was |is )?(?:successfully )?(?:received|submitted)\b"
                         r"|\bwe(?:'ve| have)? received your (?:job )?application\b|\bsuccessfully (?:applied|submitted)\b"
                         r"|\bapplication (?:confirmation|received)\b")
# a rejection thanks him for applying too
_NOT_APPLIED_RE = re.compile(r"(?i)\bunfortunately\b|\bnot (?:be )?(?:moving|move) forward\b|\bother candidates\b"
                             r"|\bregret\b|\bdecided (?:not )?to\b|\bno longer (?:being )?considered\b"
                             r"|\b(?:verification|security|one[- ]time) (?:code|password)\b|\bpass ?code\b")
_TITLE_FILLER = {"intern", "interns", "internship", "summer", "fall", "spring", "winter", "the", "and", "for", "with",
                 "program", "student", "co", "op", "coop", "hybrid", "remote", "onsite", "site", "position", "role"}


def _title_words(role: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", re.sub(r"['’]s\b", "", (role or "").lower()))
    return {w for w in words if len(w) >= 2 and not w.isdigit() and w not in _TITLE_FILLER}


def match_applied(raw: bytes, company: str, role: str, since: float) -> bool:
    """The employer's confirmation for this posting: it came after `since`, thanks him for applying, isn't a
    rejection or a code, names the company (or comes from its own or its SuccessFactors domain) and names every
    telling word of the job's title. SuccessFactors and Oracle leave the application to Vatsal, and their thank-you
    pages read differently per site: five windows he had sent waited on, and he closed them by hand (State of
    Indiana, Bunge and INL, 2026-12-23)."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    when = _when(msg)
    if when is None or when < since - GRACE:
        return False
    name, addr = email.utils.parseaddr(str(msg.get("From", "")))
    domain = addr.lower().rpartition("@")[2]
    subject = re.sub(r"\s+", " ", str(msg.get("Subject", "")))
    plain, markup = _texts(msg)
    text = f"{subject} {_words(plain, markup)}"
    if not _APPLIED_RE.search(text) or _NOT_APPLIED_RE.search(text):
        return False
    if not (_own_domain(company, domain) or _names(company, f"{name} {text}") or _initials(company, name)
            or _sf_tenant(company, str(msg.get("X-SuccessFactors-Sender", "") or ""))):
        return False
    wanted = _title_words(role)
    have = set(re.findall(r"[a-z0-9]+", re.sub(r"['’]s\b", "", text.lower())))
    return bool(wanted) and wanted <= have


def applied_checker(paths: Paths, company: str, role: str, since: float) -> Optional[Callable[[], bool]]:
    """`check()` -> True once this posting's confirmation email is in Gmail (one quick look each call; the window
    asks every couple of minutes). Each email confirms one window only. None when Gmail isn't set up in .env."""
    if not (env_value(paths, "GMAIL_ADDRESS") and env_value(paths, "GMAIL_APP_PASSWORD")):
        return None
    cache: dict[str, bytes] = {}

    def check() -> bool:
        from .inbox import gmail_from_env

        try:
            gmail, _ = gmail_from_env(paths)
        except Exception:
            return False
        try:
            typ, data = gmail.imap.uid("SEARCH", "X-GM-RAW", '"newer_than:1d {applying application applied}"')
            uids = [u.decode() for u in (data[0].split() if typ == "OK" and data and data[0] else [])][-40:]
            for uid in uids:
                if uid not in cache:
                    cache[uid] = gmail.message(uid)
            with _claiming(USED):
                used = _used(USED)
                for uid in reversed(uids):
                    key = email_key(cache[uid])
                    if key not in used and match_applied(cache[uid], company, role, since):
                        _mark_used(USED, key)
                        return True
            return False
        except Exception:
            return False
        finally:
            try:
                gmail.close()
            except Exception:
                pass

    return check


def email_key(raw: bytes) -> str:
    """A hash of the email's Message-ID (of the whole email when it has none): what USED keeps, never the code."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    mid = str(msg.get("Message-ID", "") or "").strip()
    return hashlib.sha256(mid.encode() if mid else raw).hexdigest()[:32]


def _used(path: Optional[Path]) -> set[str]:
    try:
        return set(path.read_text(encoding="utf-8").split()) if path and path.is_file() else set()
    except OSError:
        return set()


def _mark_used(path: Optional[Path], key: str) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(key + "\n")
    except OSError:
        pass


class _claiming:
    """An exclusive lock beside the used-emails file while a window reads it and marks its email (2026-12-15)."""

    def __init__(self, used_file: Optional[Path]) -> None:
        self.path = used_file.with_name(used_file.name + ".lock") if used_file else None
        self.handle: Any = None

    def __enter__(self) -> "_claiming":
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.handle = self.path.open("a")
                fcntl.flock(self.handle, fcntl.LOCK_EX)
            except OSError:
                self.handle = None
        return self

    def __exit__(self, *exc: Any) -> None:
        if self.handle is not None:
            try:
                fcntl.flock(self.handle, fcntl.LOCK_UN)
            finally:
                self.handle.close()
                self.handle = None


class CodeTurn:
    """One window per company between helper's own Submit click and the code that click makes the site email.
    Greenhouse's security code names the company but not the job: three Roblox windows clicked Submit in the same
    second, took each other's codes, and none of their applications went through (2026-12-15). Another window of the
    same company waits for its turn (up to `timeout` seconds; then it goes ahead and says so). Released once the code is
    typed, the wait ends, or `hold` seconds pass with no code asked for."""

    def __init__(self, kind: str, company: str, folder: Optional[Path] = None, timeout: float = 420,
                 hold: float = 240, poll: float = 2, sleep: Callable[[float], None] = time.sleep,
                 now: Callable[[], float] = time.monotonic) -> None:
        slug = re.sub(r"[^a-z0-9]+", "-", f"{kind} {company}".lower()).strip("-") or kind
        self.path = (folder or LOCKS) / f"{slug}.lock"
        self.timeout, self.hold, self.poll, self.sleep, self.now = timeout, hold, poll, sleep, now
        self.handle: Any = None
        self.since: Optional[float] = None

    def acquire(self) -> bool:
        """True once this window holds the company's turn; False when it waited `timeout` seconds without it."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.handle = self.path.open("a")
        except OSError:
            return False
        deadline = self.now() + self.timeout
        while True:
            try:
                fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.since = self.now()
                return True
            except OSError:
                if self.now() >= deadline:
                    self.handle.close()
                    self.handle = None
                    return False
                self.sleep(self.poll)

    @property
    def held(self) -> bool:
        return self.handle is not None and self.since is not None

    def expired(self) -> bool:
        return self.held and self.now() - (self.since or 0) > self.hold

    def release(self) -> None:
        if self.handle is None:
            return
        try:
            fcntl.flock(self.handle, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            self.handle.close()
            self.handle, self.since = None, None


def wait_for(req: Request, source: Recent, *, timeout: float = WAIT, poll: float = POLL, settle: float = SETTLE,
             sleep: Callable[[float], None] = time.sleep, now: Callable[[], float] = time.time,
             used_file: Optional[Path] = None) -> Optional[str]:
    """The newest matching code or link no window has used yet, waiting up to `timeout` seconds for its email. Nothing
    is taken in the first `settle` seconds, so the page's own email, not an older leftover, is the newest."""
    start = now()
    deadline = start + timeout
    try:
        while True:
            mail = source.recent()
            settled = now() >= start + settle
            with _claiming(used_file):  # read and mark under one lock, so two windows never take the same email
                used = _used(used_file)
                hits = [(key, found) for raw in mail
                        if (key := email_key(raw)) not in used and (found := match(raw, req))]
                if hits and (settled or now() >= deadline):
                    key, found = hits[-1]  # a resent code replaces the first
                    _mark_used(used_file, key)
                    return found
            if now() >= deadline:
                return None
            sleep(poll)
    finally:
        source.close()


class GmailRecent:
    """The last hour of mail, read-only. New mail shows after NOOP; messages already read are kept."""

    def __init__(self, gmail: Any) -> None:
        self.gmail = gmail
        self.cache: dict[str, bytes] = {}

    def recent(self) -> list[bytes]:
        imap = self.gmail.imap
        imap.noop()
        typ, data = imap.uid("SEARCH", "X-GM-RAW", '"newer_than:1h"')
        uids = [u.decode() for u in (data[0].split() if typ == "OK" and data and data[0] else [])][-60:]
        for uid in uids:
            if uid not in self.cache:
                self.cache[uid] = self.gmail.message(uid)
        return [self.cache[u] for u in uids]

    def close(self) -> None:
        self.gmail.close()


Fetch = Callable[[str, float, str], Optional[str]]


def fetcher(paths: Paths, company: str, say: Callable[[str], None] = lambda s: None) -> Optional[Fetch]:
    """`get(kind, since, host)` -> the code or link, or None. None when Gmail isn't set up in .env."""
    if not (env_value(paths, "GMAIL_ADDRESS") and env_value(paths, "GMAIL_APP_PASSWORD")):
        return None

    def get(kind: str, since: float, host: str) -> Optional[str]:
        from .errors import HelperError
        from .inbox import gmail_from_env

        try:
            gmail, _ = gmail_from_env(paths)
        except HelperError as exc:
            say(f"helper couldn't read Gmail for the emailed code ({exc}).")
            return None
        return wait_for(Request(kind=kind, since=since, host=host, company=company), GmailRecent(gmail), used_file=USED)

    return get


# --------------------------------------------------------------------------- typing a code into the page

_CODE_INPUTS_JS = r"""
() => {
  const shown = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  // a code box's names, split at dashes, underscores and camelCase ("security-input", "otpCode", Oracle's
  // "pin-code-input__input"). A word has to start with one of these, so "typing" and "shipping" don't count.
  const words = /\b(code|pin|otp|security|verif|passcode|one ?time)/i;
  const other = /\b(zip|postal|post|country|dial|phone|promo|coupon|discount|referral|social|clearance|pinterest)\b/i;
  const split = t => String(t || '').replace(/([a-z])([A-Z])/g, '$1 $2').replace(/[_\-.]+/g, ' ');
  // a question's own words are long: GoFundMe's name box ("By typing my name below ... I authorize GoFundMe to
  // verify all information ...", 2026-12-02) counted as a code box, so the code went nowhere. Only a short label
  // names a code box, and a box that already holds an answer isn't one.
  const short = t => { t = String(t || '').trim(); return t.length <= 60 ? t : ''; };
  document.querySelectorAll('[data-helper-code]').forEach(e => e.removeAttribute('data-helper-code'));
  const boxes = [...document.querySelectorAll('input')].filter(e => {
    if (!shown(e) || e.disabled || e.readOnly || e.value) return false;
    if (!['text', 'tel', 'number', 'password', ''].includes((e.getAttribute('type') || '').toLowerCase())) return false;
    const text = split([e.id, e.name, e.className, short(e.getAttribute('aria-label')), e.placeholder, e.autocomplete,
                        short(e.labels && e.labels[0] ? e.labels[0].innerText : '')].join(' '));
    return words.test(text) && !other.test(text);
  });
  boxes.forEach((e, i) => e.setAttribute('data-helper-code', String(i)));
  return boxes.map(e => e.maxLength > 0 ? e.maxLength : 0);
}
"""


def enter_code(frame: Any, code: str) -> bool:
    """Types the code into the page's code box, or one character per box (Oracle's six digit boxes). True when the
    boxes hold exactly the code afterwards."""
    try:
        sizes = list(frame.evaluate(_CODE_INPUTS_JS))
    except Exception:
        return False
    box = lambda i: frame.locator(f"[data-helper-code='{i}']").first  # noqa: E731
    try:
        if len(sizes) == 1 and (sizes[0] == 0 or sizes[0] >= len(code)):
            box(0).click(timeout=5000)
            box(0).fill("")
            box(0).press_sequentially(code, delay=40)
            got = box(0).input_value(timeout=2000)
        elif len(sizes) == len(code):
            for i, ch in enumerate(code):
                box(i).click(timeout=5000)
                box(i).fill("")
                box(i).press_sequentially(ch, delay=40)
            got = "".join(box(i).input_value(timeout=2000) for i in range(len(code)))
        else:
            return False
    except Exception:
        # Oracle's fixture moves on once six digits are in, so the boxes can be gone by now: that counts as taken
        try:
            return not frame.locator("[data-helper-code]").count()
        except Exception:
            return False
    return got == code
