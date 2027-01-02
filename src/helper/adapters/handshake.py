"""Handshake, Northeastern's student job site (Vatsal, 2026-12-15: "helper fills, I click Submit"; build started 2027-01-02).

Everything here runs in the university browser he signed in to himself (university.py), in a tab of helper's own:
- **Reading a posting:** helper opens it and reads the data Handshake's own page asks for. It sends no request of its own.
  A posting read once is kept for 21 days (~/.helper/captures/handshake), without anything about him.
- **Filling:** Apply (or Quick apply) opens a window over the posting: a box for each document the employer asks for,
  sometimes a few Yes/No questions, and Submit Application. helper puts this run's files in the boxes, answers the
  questions, and stops. Submit Application is always his: while helper works, the request that sends an application is
  held back in its tab, so not even a button that turned out to send at once could send one.
- **Applied to on the employer's own site:** filled there instead, with the adapter for that site. Handshake counts a
  click on "Apply externally" as an application, so helper never clicks it on such a posting. Only where the employer
  wants the documents on Handshake first and an application on its own site after, it opens the window of step 1.
- **Never touched:** his university login (SSO and Duo), "Withdraw application", and the "Did you apply?" buttons.

How the pages look comes from his recording of 2026-12-15 (`helper capture handshake --trial`).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from urllib.parse import urlparse

from .. import university as uni
from ..browser import captcha_visible
from ..errors import HelperError, NeedsUser
from ..htmltext import html_to_text
from ..models import FormQuestion, Job
from ..tracker.db import now_iso
from . import common, generic
from .common import FieldResult
from .icims import FlowContext  # noqa: F401  (the shape apply.py drives every flow with)
from .workday import FlowResult

SITE = "handshake"
Blocked = uni.Blocked
HOST = "app.joinhandshake.com"
MAX_STEPS = 12
MAX_FILE = 1_000_000  # "Max file size: 1 MB"
DEBUG_DIR: Optional[Path] = None  # set per run by apply.py: each page's markup goes there


@dataclass(frozen=True)
class HandshakeRef:
    job_id: str

    @property
    def url(self) -> str:
        return f"https://{HOST}/jobs/{self.job_id}"


def parse_ref(url: str) -> Optional[HandshakeRef]:
    link = uni.job_link(url)
    return HandshakeRef(link.rsplit("/", 1)[-1]) if link else None


# --------------------------------------------------------------------------- what the page is told

_DATA_RE = re.compile(r"/graphql\b", re.I)  # also handed to the page (Guard), which knows no inline (?i)
# What sends, confirms or takes back an application: held back while helper works in the tab (Guard), and the first is the
# proof of a sent one afterwards
_SENDS_RE = re.compile(r'(?i)"operationName"\s*:\s*"\w*(?:createjobapplication|confirmexternalapply|withdraw)\w*"'
                       r"|\bmutation\s+\w*(?:createjobapplication|confirmexternalapply|withdraw)")
_SEND = "createjobapplication"
# The posting's own fields, and nothing about him or about the people who post there
_JOB_FIELDS = ("id", "title", "employer", "locations", "remote", "onSite", "hybrid", "salaryRange", "salaryType", "jobType",
               "employmentType", "duration", "startDate", "endDate", "createdAt", "applyStart", "expirationDate",
               "description", "studentScreen", "jobApplySetting", "screeningQuestions", "requiredDocumentTypes",
               "atsIntegrated", "atsProvider", "otherDocumentNotes")


def _operation(request: Any) -> tuple[str, str]:
    """(the data request's name, its whole body): what a request to Handshake's one data address is for."""
    try:
        body = (request.post_data_buffer or b"").decode("latin-1")
    except Exception:
        return "", ""
    try:
        name = json.loads(body).get("operationName") or ""
    except (ValueError, AttributeError):
        name = ""
    return str(name), body


def _jobs(node: Any) -> Iterator[dict[str, Any]]:
    """Every posting in one of Handshake's answers."""
    if isinstance(node, dict):
        if node.get("__typename") == "Job" and node.get("id"):
            yield node
        for value in node.values():
            yield from _jobs(value)
    elif isinstance(node, list):
        for value in node:
            yield from _jobs(value)


def _merge(old: Any, new: Any) -> Any:
    if isinstance(old, dict) and isinstance(new, dict):
        return {k: _merge(old.get(k), new.get(k)) for k in {**old, **new}}
    return old if new is None else new


class Heard:
    """What Handshake's page is told while it loads: helper listens to the page's own requests and sends none. `job_id`
    keeps only what concerns one posting, so a window left open for a day doesn't fill the memory."""

    def __init__(self, page: Any, job_id: Optional[str] = None) -> None:
        self.page, self.job_id = page, job_id
        self.limited = False  # the site answered "too many requests"
        self.jobs: dict[str, dict[str, Any]] = {}
        self.user: dict[str, Any] = {}  # Handshake's own view of him and this posting: when he applied, what it asks for
        self.sent: list[Any] = []  # the answers to an application that was sent
        self.searches: list[dict[str, Any]] = []
        self._waiting: list[Any] = []
        page.on("response", self._hear)

    def _hear(self, reply: Any) -> None:
        self._waiting.append(reply)

    def stop(self) -> None:
        try:
            self.page.remove_listener("response", self._hear)
        except Exception:
            pass

    def take(self) -> None:
        """Read what came in since the last look (never inside the browser's own event)."""
        while self._waiting:
            reply = self._waiting.pop(0)
            try:
                url = urlparse(reply.url)
                if uni.portal_of(reply.url) != SITE:
                    continue
                if reply.status == 429:
                    self.limited = True
                    continue
                if not _DATA_RE.search(url.path):
                    continue
                name, _ = _operation(reply.request)
                body = reply.json()
            except Exception:
                continue
            self._keep(name.lower(), body if isinstance(body, dict) else {})

    def _keep(self, name: str, body: dict[str, Any]) -> None:
        if _SEND in name:
            self.sent.append(body)
            return
        data = body.get("data") or {}
        for job in _jobs(data):
            number = str(job["id"])
            if self.job_id is None or number == self.job_id:
                known = self.jobs.get(number, {})
                self.jobs[number] = _merge(known, {k: job[k] for k in _JOB_FIELDS if k in job})
        if "jobApplicationQualifications" in data:
            self.user = data
        if isinstance(data.get("jobSearch"), dict):
            self.searches.append(data["jobSearch"])


class Guard:
    """While helper works in its tab, nothing can be sent there: the requests that send, confirm or take back an application
    are dropped before they leave. Off again before Vatsal gets the window, so his own click goes through."""

    def __init__(self, page: Any) -> None:
        self.page = page
        self.held = 0

    def _look(self, route: Any) -> None:
        if _SENDS_RE.search(_operation(route.request)[1]):
            self.held += 1
            route.abort()
        else:
            route.fallback()  # as if nothing looked at it

    def start(self) -> None:
        if id(self.page) not in _GUARDED:
            self.page.route(_DATA_RE, self._look)
            _GUARDED.add(id(self.page))

    def stop(self) -> None:
        if id(self.page) in _GUARDED:
            _GUARDED.discard(id(self.page))
            try:
                self.page.unroute(_DATA_RE, self._look)
            except Exception:
                pass


_GUARDED: set[int] = set()  # tabs (id) where helper is working: a request dropped there was never sent
_WATCHED: dict[int, Heard] = {}  # tabs (id) left to Vatsal with a filled window: is_confirmation and refused read them


# --------------------------------------------------------------------------- reading a posting

_GONE_RE = re.compile(r"(?i)\b(?:this (?:job|posting|position) (?:is|has been|was) (?:no longer available|closed|removed|"
                      r"expired|deleted|filled)|(?:job|posting) (?:has )?expired|no longer accepting applications|"
                      r"applications? (?:are|is) closed|(?:we )?(?:couldn.t|can.t|could not) find (?:that|this) (?:job|page)|"
                      r"page (?:isn.t|is not) available|page not found)\b")
PANEL = "[data-hook=job-details-page], [data-hook=right-content]"  # the posting on its own page, or beside the search results


def _panel(page: Any) -> Any:
    panel = page.main_frame.locator(PANEL)
    return panel.first if panel.count() else page.main_frame.locator("body")


def _text(where: Any) -> str:
    try:
        return str(where.inner_text(timeout=3000))
    except Exception:
        return ""


def _signed_out(page: Any) -> bool:
    url = page.url
    return uni.is_sso(url) or (uni.portal_of(url) == SITE and not uni.signed_in(url, SITE)) or uni._password_box(page) \
        or (urlparse(url).hostname or "").lower() in ("joinhandshake.com", "www.joinhandshake.com")


def stop_if_away(page: Any, heard: Heard) -> None:
    """The site wants something only Vatsal can give, or asks helper to slow down: stop there."""
    if heard.limited:
        raise Blocked("Handshake answered 'too many requests', so helper stops asking it for now. Try again later.")
    if _signed_out(page):
        raise uni.SignInNeeded(SITE)
    if captcha_visible(page):
        raise Blocked("Handshake is showing a robot check, which helper never gets past (rule 6): solve it in the "
                      "university window (`helper login handshake`).")


def read_posting(page: Any, job_id: str, seconds: float = 30) -> dict[str, Any]:
    """The posting as Handshake's own fields, read from its page in the signed-in browser, and kept for later commands."""
    heard = Heard(page, job_id)
    try:
        reply = page.goto(HandshakeRef(job_id).url, wait_until="domcontentloaded")
        if reply is not None and reply.status in (403, 429):
            raise Blocked(f"Handshake answered {reply.status} to helper's window, so helper stops asking it for now.")
        deadline = time.monotonic() + seconds
        full_at: Optional[float] = None
        while time.monotonic() < deadline:
            heard.take()
            stop_if_away(page, heard)
            job = heard.jobs.get(job_id, {})
            if job.get("description") and job.get("jobApplySetting"):
                full_at = full_at or time.monotonic()
                if heard.user or time.monotonic() - full_at > 4:  # what Handshake says about him comes a moment later
                    break
            elif _GONE_RE.search(_text(_panel(page))[:1500]):
                break
            page.wait_for_timeout(300)
        job = heard.jobs.get(job_id, {})
        shown = _text(_panel(page))
        if not job.get("description") and not job.get("title"):
            gone = _GONE_RE.search(shown[:1500])
            raise HelperError(f"couldn't read the Handshake posting {HandshakeRef(job_id).url}"
                              + (f": the site says '{gone.group(0)}'" if gone else " (its page showed no posting)"))
        if not job.get("description"):  # the page's own text, when its data came another way
            job["description"] = shown
        return uni.store(SITE, job_id, {"job": job, "asks": _asks(heard.user), "applied_on": _applied_by_data(heard.user)})
    finally:
        heard.stop()


def _asks(user: dict[str, Any]) -> dict[str, Any]:
    """The graduation date and school years the employer asks for (never how he compares)."""
    asked = user.get("jobApplicationQualifications") or {}
    return {"graduates_by": asked.get("gradDateRequired"),
            "school_years": [y.get("name") for y in asked.get("schoolYearsRequired") or [] if y.get("name")]}


def _applied_by_data(user: dict[str, Any]) -> Optional[str]:
    """The day he applied to this posting on Handshake, when he did."""
    sent = ((user.get("currentUser") or {}).get("jobDetailsJobApplications") or {}).get("nodes") or []
    days = sorted(str(n.get("createdAt") or n.get("appliedAt") or "")[:10] for n in sent if isinstance(n, dict))
    return (days[0] or "yes") if days else None


def complete(data: Optional[dict[str, Any]]) -> bool:
    """Whether a stored posting has its text and the way to apply: a search result has only the first."""
    job = (data or {}).get("job") or {}
    return bool(job.get("description") and job.get("jobApplySetting"))


def posting(job_id: str) -> dict[str, Any]:
    """The posting, from what helper read there in the last 21 days, else from its page in the signed-in browser."""
    data = uni.stored(SITE, job_id)
    if data is not None and complete(data):
        return data
    from ..config import Paths, find_root, load_config

    paths = Paths(find_root())
    with uni.tab(paths, load_config(paths)) as mine:
        return read_posting(mine.pages[0], job_id)


# --------------------------------------------------------------------------- the posting as a job

_PAY_PER = {"ANNUAL_SALARY": "year", "HOURLY_WAGE": "hour", "MONTHLY_STIPEND": "month"}


def apply_type(data: dict[str, Any]) -> str:
    return str(((data.get("job") or {}).get("jobApplySetting") or {}).get("applyType") or "HANDSHAKE").upper()


def employer_link(data: dict[str, Any]) -> Optional[str]:
    """The employer's own address for applying, without Handshake's tracking."""
    from ..ats import clean_url

    link = str(((data.get("job") or {}).get("jobApplySetting") or {}).get("externalUrl") or "").strip()
    return clean_url(link) if re.match(r"(?i)https?://\S+$", link) else None


def _places(job: dict[str, Any]) -> list[str]:
    places = []
    for at in job.get("locations") or []:
        city, state, country = (str(at.get(k) or "").strip() for k in ("city", "state", "country"))
        name = ", ".join(dict.fromkeys(p for p in (city, state) if p)) or str(at.get("name") or at.get("displayName")
                                                                               or "").strip()
        if country and not re.search(r"(?i)^(united states|us|usa)\b", country) and country.lower() not in name.lower():
            name = f"{name}, {country}" if name else country
        if name:
            places.append(name)
    return list(dict.fromkeys(places))


def location(job: dict[str, Any]) -> Optional[str]:
    places = _places(job)
    if job.get("remote") and not (job.get("hybrid") or job.get("onSite")):
        return "; ".join(f"Remote, {p}" for p in places) if places else "Remote"
    return "; ".join(places) or None


def _money(cents: Any) -> str:
    value = float(cents) / 100
    return f"${value:,.0f}" if value == int(value) else f"${value:,.2f}"


def _month(day: Any) -> str:
    return datetime.fromisoformat(str(day)[:10]).strftime("%B %Y")


def details(data: dict[str, Any]) -> list[str]:
    """What Handshake shows beside the description ("At a glance"), one line each: the pay the salary answer comes from,
    and what the eligibility check reads (work authorization, the graduation date)."""
    job = data.get("job") or {}
    lines = []
    hours = str((job.get("employmentType") or {}).get("name") or "").lower()
    kind = str((job.get("jobType") or {}).get("behaviorIdentifier") or "")
    name = {"INTERNSHIP": "internship", "CO_OP": "co-op", "JOB": "job"}.get(kind) \
        or str((job.get("jobType") or {}).get("name") or "").lower()
    if name:
        lines.append(f"Type: {f'{hours} {name}'.strip()}")
    where = [w for w, on in (("remote", job.get("remote")), ("hybrid", job.get("hybrid")), ("on site", job.get("onSite"))) if on]
    if where:
        lines.append(f"Work arrangement: {' or '.join(where)}")
    pay = job.get("salaryRange") or {}
    per = _PAY_PER.get(str((pay.get("paySchedule") or {}).get("behaviorIdentifier") or ""))
    try:
        amounts = list(dict.fromkeys(_money(pay[k]) for k in ("min", "max") if pay.get(k)))
    except (TypeError, ValueError):
        amounts = []
    if amounts and per and str(pay.get("currency") or "USD") == "USD":
        lines.append(f"Pay: {' to '.join(amounts)} per {per}")
    elif str((job.get("salaryType") or {}).get("behaviorIdentifier") or "") == "UNPAID":
        lines.append("Pay: unpaid")
    screen = job.get("studentScreen") or {}
    if screen.get("workAuthRequired"):
        lines.append("US work authorization required")
    if screen.get("willingToSponsorCandidate"):
        lines.append("Visa sponsorship is available")
    if screen.get("acceptsOptCptCandidates") or screen.get("acceptsOptCandidates") or screen.get("acceptsCptCandidates"):
        lines.append("Candidates on OPT or CPT are welcome")
    asks = data.get("asks") or {}
    try:
        if asks.get("graduates_by"):
            lines.append(f"Graduates by {_month(asks['graduates_by'])}")
    except ValueError:
        pass
    if asks.get("school_years"):
        lines.append(f"School years the employer prefers: {', '.join(asks['school_years'])}")
    return lines


def to_job(data: dict[str, Any], job_id: str) -> Job:
    job = data["job"]
    text = str(job.get("description") or "")
    text = html_to_text(text) if "<" in text else text
    listed = details(data)
    return Job(url=HandshakeRef(job_id).url, ats=SITE, company=str((job.get("employer") or {}).get("name") or "Unknown").strip(),
               role_title=str(job.get("title") or "Unknown role").strip(), location=location(job), job_id=job_id,
               description_text="\n".join([text.strip(), "", "On Handshake:", *listed]) if listed else text.strip(),
               source=SITE, fetched_at=now_iso(),
               # a posting applied to on the employer's own site: that's where its form is (apply.fetch_job)
               apply_url=employer_link(data) if apply_type(data) == "EXTERNAL" else None)


def stored_job(url: str) -> Optional[Job]:
    """The posting as helper read it on Handshake in the last 21 days, without opening anything; None when it hasn't."""
    ref = parse_ref(url)
    data = uni.stored(SITE, ref.job_id) if ref else None
    return to_job(data, ref.job_id) if ref and data is not None and complete(data) else None


def fetch_job(url: str, session: Optional[Any] = None) -> Job:
    ref = parse_ref(url)
    if ref is None:
        raise NeedsUser("This Handshake link isn't a job posting (it should contain /jobs/<number>). Open the posting on "
                        "Handshake and use that link.")
    data = posting(ref.job_id)
    kind = apply_type(data)
    if data.get("applied_on") and kind != "EXTERNAL":  # there, a click on "Apply externally" already counts as applying
        when = "" if data["applied_on"] == "yes" else f" on {data['applied_on']}"
        raise NeedsUser(f"Handshake shows that you already applied to this posting{when}: {ref.url}")
    if kind == "EXTERNAL" and (link := employer_link(data)) and (job := employers_posting(link)) is not None:
        return job
    return to_job(data, ref.job_id)


def employers_posting(link: str) -> Optional[Job]:
    """The same posting on the employer's own site, when helper can read it there: that's where its form is. None when it
    can't (a link to a careers page, say); then Handshake's text builds the resume, and Vatsal applies there."""
    from . import adapter_for

    try:
        return adapter_for(link, "resume").fetch_job(link)
    except Exception:
        return None


def external_stop(job: Job) -> NeedsUser:
    """`helper apply` on a posting whose form is on an employer's page helper couldn't read."""
    return NeedsUser(f"This posting is applied to on the employer's own site, {job.apply_url}, and helper couldn't read a "
                     f"posting there. `helper resume {job.url}` builds the resume and the cover letter from Handshake's "
                     "description; then `helper assist <run_id>` opens the employer's page for you.")


# --------------------------------------------------------------------------- the Apply window

WINDOW = "[role=dialog][aria-labelledby^='apply-modal-title-']"
_SLOT = "fieldset[aria-labelledby^='apply-modal-document-heading-']"
# names of buttons: Playwright hands these to the page as JavaScript patterns, so a flag and never an inline (?i)
_SUBMIT_RE = re.compile(r"^\s*(submit application|step 2: external application)\s*$", re.I)
_IN_APP_RE = re.compile(r"^\s*(?:quick )?apply\s*$", re.I)
_EXTERNAL_RE = re.compile(r"^\s*apply externally\s*$", re.I)
_APPLIED_RE = re.compile(r"(?im)^\s*applied on ([a-z]+ \d{1,2}, \d{4})\b")
_KINDS = (("cover_letter", re.compile(r"(?i)cover letter")), ("transcript", re.compile(r"(?i)transcript")),
          ("resume", re.compile(r"(?i)\bresume\b|\bcv\b")))
_LABELS = {"resume": "Resume", "cover_letter": "Cover Letter", "transcript": "Transcript"}


def start_url(job: Job) -> str:
    return job.url or ""


def is_submit_request(url: str, method: str) -> bool:
    return False  # every request goes to one address: `submits` reads what it is


def submits(request: Any) -> bool:
    """The request that sends an application, once helper has left the window to Vatsal."""
    try:
        if request.method != "POST" or not _DATA_RE.search(urlparse(request.url).path) or uni.portal_of(request.url) != SITE:
            return False
        if id(request.frame.page) in _GUARDED:
            return False  # held back: it never left
    except Exception:
        return False
    return _SEND in _operation(request)[0].lower()


def is_confirmation(page: Any, form: Optional[Any] = None) -> bool:
    """Handshake took the application: its answer names it, or the posting says "Applied on ...". Only once this fill has
    left the window to Vatsal, so a posting he applied to before is never read as one just sent."""
    heard = _WATCHED.get(id(page))
    if heard is None:
        return False
    heard.take()
    return any(_taken(body) for body in heard.sent) or _applied_on(page) is not None


def _taken(body: dict[str, Any]) -> bool:
    reply = (body.get("data") or {}).get("createJobApplication") or {}
    return bool((reply.get("application") or {}).get("id"))


def refused(page: Any) -> str:
    """What Handshake said when it didn't take the application he just sent, once per try. Nothing was sent then."""
    heard = _WATCHED.get(id(page))
    if heard is None or not heard.sent or any(_taken(body) for body in heard.sent):
        return ""
    last = heard.sent[-1]
    heard.sent.clear()
    reply = (last.get("data") or {}).get("createJobApplication") or {}
    said = [str(e.get("message") or "") for e in [*(last.get("errors") or []), *(reply.get("errors") or [])]
            if isinstance(e, dict)]
    return "; ".join(dict.fromkeys(m for m in said if m))[:200] or "its answer named no application"


def _window(page: Any) -> Optional[Any]:
    found = page.main_frame.locator(WINDOW)
    for i in range(found.count()):
        if found.nth(i).is_visible():
            return found.nth(i)
    return None


def _button(where: Any, name: re.Pattern[str]) -> Optional[Any]:
    """The first button shown there with exactly this name (the page has each Apply button twice)."""
    found = where.get_by_role("button", name=name)
    for i in range(found.count()):
        if found.nth(i).is_visible():
            return found.nth(i)
    return None


def _applied_on(page: Any) -> Optional[str]:
    m = _APPLIED_RE.search(_text(_panel(page)))
    return m.group(1) if m else None


def _stage(page: Any, ref: HandshakeRef) -> str:
    if _signed_out(page):
        return "sign-in"
    if captcha_visible(page):
        return "robot"
    if uni.portal_of(page.url) != SITE:
        return "away"
    if _window(page) is not None:
        return "window"
    here = parse_ref(page.url)
    if here is None or here.job_id != ref.job_id:
        return "elsewhere"
    if _applied_on(page):
        return "applied"
    panel = _panel(page)
    if _button(panel, _IN_APP_RE) is not None:
        return "posting"
    if _button(panel, _EXTERNAL_RE) is not None:
        return "external"
    return "closed" if _GONE_RE.search(_text(panel)[:1500]) else "drawing"


def _settle(page: Any, ref: HandshakeRef, seconds: float = 25) -> str:
    """The page's stage once it has drawn itself."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            stage = _stage(page, ref)
        except Exception as exc:
            if page.is_closed():
                raise
            stage = "drawing" if "navigat" in str(exc).lower() or "context was destroyed" in str(exc).lower() else ""
            if not stage:
                raise
        if stage != "drawing" or time.monotonic() >= deadline:
            return stage
        page.wait_for_timeout(400)


def _dump(page: Any, name: Any) -> None:
    if DEBUG_DIR is None:
        return
    try:
        (DEBUG_DIR / f"hs_page_{name}.html").write_text(page.content(), encoding="utf-8")
    except Exception:
        pass


def _wait(page: Any, ctx: Any, done: Callable[[], bool]) -> bool:
    """Wait while Vatsal acts in the window, as long as the fill keeps it open. True once `done`, or his go_on file."""
    deadline = time.monotonic() + ctx.wait_seconds
    while time.monotonic() < deadline:
        try:
            if done() or ctx.go_on():
                return True
        except Exception:
            if page.is_closed():
                raise
        page.wait_for_timeout(int(ctx.poll_seconds * 1000))
    return False


def run_flow(page: Any, ctx: Any) -> FlowResult:
    """From the posting to a filled Apply window, which is Vatsal's to submit."""
    out = FlowResult()
    ref = parse_ref(getattr(ctx, "posting", "") or "") or parse_ref(page.url)
    if ref is None:
        raise NeedsUser("This run's link isn't a Handshake posting.")
    guard, heard = Guard(page), Heard(page, ref.job_id)
    heard.jobs[ref.job_id] = dict((uni.stored(SITE, ref.job_id) or {}).get("job") or {})  # the tab may have loaded already
    guard.start()
    try:
        for n in range(1, MAX_STEPS + 1):
            stage = _settle(page, ref)
            _dump(page, n)
            if _step(page, ctx, out, ref, stage, guard, heard):
                return out
        ctx.say(f"helper stopped after {MAX_STEPS} steps on Handshake; finish the application in the window yourself.")
        _WATCHED[id(page)] = heard
    finally:
        guard.stop()
        if _WATCHED.get(id(page)) is not heard:
            heard.stop()
    return out


def _step(page: Any, ctx: Any, out: FlowResult, ref: HandshakeRef, stage: str, guard: Guard, heard: Heard) -> bool:
    """Handle what the tab shows. True when the flow is over."""
    heard.take()
    if stage == "sign-in":
        ctx.say("Paused for you: sign in to Handshake in the university window (Northeastern SSO and Duo). helper never types "
                "your university login; it goes on with the application once you're in.")
        out.account = "by Vatsal"
        if not _wait(page, ctx, lambda: not _signed_out(page)):
            return True
        page.wait_for_timeout(1500)
        return _back_to(page, ref)
    if stage == "robot":
        ctx.say("Paused for you: Handshake is showing a robot check. Solve it in the university window yourself; helper "
                "never does (rule 6), and goes on once it's gone.")
        return not _wait(page, ctx, lambda: not captcha_visible(page))
    if stage in ("elsewhere", "away"):  # signed in on the home page, say
        return _back_to(page, ref)
    if stage == "applied":
        out.applied = _applied_on(page)
        return True
    if stage == "closed":
        found = _GONE_RE.search(_text(_panel(page)))
        out.closed = found.group(0) if found else "no longer available"
        return True
    if stage == "external" and apply_type({"job": heard.jobs.get(ref.job_id, {})}) != "HANDSHAKE_AND_EXTERNAL":
        link = employer_link({"job": heard.jobs.get(ref.job_id, {})})
        raise NeedsUser("This posting is applied to on the employer's own site" + (f": `helper apply {link}`" if link else "")
                        + ". helper never clicks 'Apply externally' on Handshake.")
    if stage in ("posting", "external"):
        return _open_window(page, ctx, out, guard, heard, _IN_APP_RE if stage == "posting" else _EXTERNAL_RE)
    if stage == "window":
        _fill_window(page, ctx, out, ref, guard, heard)
        _WATCHED[id(page)] = heard
        return True
    _dump(page, "stuck")
    guard.stop()
    ctx.say("helper can't find Handshake's Apply button on this page (saved as hs_page_stuck.html), so it filled nothing. "
            "Click Apply in the university window yourself, and helper fills the window that opens.")
    _WATCHED[id(page)] = heard
    opened = _wait(page, ctx, lambda: _window(page) is not None or is_confirmation(page))
    if not opened or is_confirmation(page):
        return True
    _WATCHED.pop(id(page), None)
    guard.start()
    return False


def _back_to(page: Any, ref: HandshakeRef) -> bool:
    """To the posting again (a sign-in ends on Handshake's home page)."""
    here = parse_ref(page.url)
    if here is None or here.job_id != ref.job_id:
        page.goto(ref.url, wait_until="domcontentloaded")
    return False


def _open_window(page: Any, ctx: Any, out: FlowResult, guard: Guard, heard: Heard, name: re.Pattern[str]) -> bool:
    """Click Apply once and wait for its window. Nothing can be sent meanwhile (Guard)."""
    button = _button(_panel(page), name)
    held = guard.held
    if button is not None:
        ctx.pause()
        button.click(timeout=15000)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if _window(page) is not None:
            page.wait_for_timeout(700)  # its boxes draw just after it
            return False
        if guard.held > held:
            break
        page.wait_for_timeout(300)
    guard.stop()
    if guard.held > held:
        ctx.say("On this posting, Handshake's button sends the application at once, without its window, so helper held it "
                "back: nothing was sent. Click it yourself if you want to send it with the resume in your Handshake "
                "documents.")
    else:
        _dump(page, "stuck")
        ctx.say("Handshake's Apply window didn't open (the page is saved as hs_page_stuck.html). Click Apply in the "
                "university window yourself, and helper fills the window that opens.")
    _WATCHED[id(page)] = heard  # his own click may send it without a window
    opened = _wait(page, ctx, lambda: _window(page) is not None or is_confirmation(page))
    if not opened or is_confirmation(page):
        return True
    _WATCHED.pop(id(page), None)
    guard.start()
    return False


# --------------------------------------------------------------------------- filling it


def _slots(window: Any) -> list[tuple[str, str, str]]:
    """The window's document boxes: (its heading's id, the heading, which document)."""
    found = window.locator(_SLOT)
    out = []
    for i in range(found.count()):
        key = found.nth(i).get_attribute("aria-labelledby") or ""
        heading = " ".join(_text(found.nth(i).locator("h4").first).split())
        kind = next((k for k, rx in _KINDS if rx.search(heading)), "other")
        out.append((key, heading or "Document", kind))
    return out


_DOC_RE = re.compile(r"/docs/(\d+)")


def _card(slot: Any) -> Optional[Any]:
    """The card a box shows once it holds a file: its name, a link to preview it, and a Close button."""
    card = slot.locator("[role=status]")
    for i in range(card.count()):
        if card.nth(i).is_visible() and card.nth(i).locator("h5").count():
            return card.nth(i)
    return None


def _attached(slot: Any) -> tuple[str, str]:
    """(the file's number in his Handshake documents, its name) for the file a box holds, or ("", "")."""
    card = _card(slot)
    if card is None:
        return "", ""
    link = card.locator("a[href*='/docs/']")
    m = _DOC_RE.search(link.first.get_attribute("href") or "") if link.count() else None
    return (m.group(1) if m else ""), " ".join(_text(card.locator("h5").first).split())


def _attach(page: Any, window: Any, key: str, kind: str, label: str, path: Path, ctx: Any) -> FieldResult:
    """This run's own file in a document box. Handshake starts with the last file he used there, and every run's file has the
    same name, so the one it shows is taken out first: whatever card the box shows after the upload is the new one's."""
    field = f"handshake:{kind}"
    slot = window.locator(f'fieldset[aria-labelledby="{key}"]')
    if not path.is_file():
        return FieldResult(field, label, False, path.name, "the file is missing")
    if path.stat().st_size > MAX_FILE:
        return FieldResult(field, label, False, path.name, "Handshake takes files up to 1 MB, and this one is larger")
    if _card(slot) is not None:
        if common.own_file(ctx, "", kind, path):
            return FieldResult(field, label, True, path.name, "already attached")
        close = _card(slot).get_by_role("button", name=re.compile(r"^\s*(?:close|remove)\s*$", re.I))
        if close.count():
            close.first.click(timeout=10000)
        if not _until(page, lambda: _card(slot) is None, 10):
            return common.earlier_file(ctx, field, label, kind, path)
    box = slot.locator("input[type=file]")
    try:
        box.first.wait_for(state="attached", timeout=10000)
        ctx.pause()
        box.first.set_input_files(str(path))
    except Exception as exc:
        return FieldResult(field, label, False, path.name, f"Handshake's upload box didn't take it ({common.error_text(exc)})")
    stem = path.stem.lower()  # Handshake may number a second file of one name
    if _until(page, lambda: _attached(slot)[1].lower().startswith(stem), 60):
        common.note_file(ctx, "", kind, path)
        _keep_private(slot)
        return FieldResult(field, label, True, path.name)
    said = "; ".join(common.visible_errors(page.main_frame)[:2])
    return FieldResult(field, label, False, path.name, f"the upload didn't show in the box{f' ({said})' if said else ''}; put it "
                                                       f"there yourself, from {path.parent.parent.name}/{path.parent.name}")


def _until(page: Any, done: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while True:
        try:
            if done():
                return True
        except Exception:  # the box is being drawn again
            if page.is_closed():
                raise
        if time.monotonic() >= deadline:
            return False
        page.wait_for_timeout(300)


def _keep_private(slot: Any) -> None:
    """Handshake offers to make a new resume his public default: never ticked (Vatsal, 2026-12-15: uploads stay private)."""
    box = slot.locator("input[name=makeNewResumePublic]")
    try:
        if box.count() and box.first.is_checked():
            box.first.uncheck(force=True)
    except Exception:
        pass


# The window's questions: every box in it but the document boxes' own search and upload
_KEYS_JS = r"""([win, slot]) => {
  const shown = [...document.querySelectorAll(win)].find(w => w.offsetWidth || w.getClientRects().length);
  if (!shown) return [];
  return [...shown.querySelectorAll('[data-helper-key]')].filter(b => !b.closest(slot) && !b.querySelector(slot))
    .map(b => b.getAttribute('data-helper-key'));
}"""


def _questions(page: Any) -> list[FormQuestion]:
    """The questions in the window. Handshake marks none of them required, and its Submit takes the window as it is, so each
    counts as one to answer unless it says it's optional."""
    root = page.main_frame
    found = generic.discover(root)
    inside = set(root.evaluate(_KEYS_JS, [WINDOW, _SLOT]))
    return [q.model_copy(update={"required": q.required or not re.search(r"(?i)\boptional\b", q.label)})
            for q in found if q.field_name in inside and q.type != "file"]


def _fill_window(page: Any, ctx: Any, out: FlowResult, ref: HandshakeRef, guard: Guard, heard: Heard) -> None:
    window = _window(page)
    slots = _slots(window)
    asked = [FormQuestion(label=_LABELS[kind], field_name=f"handshake:{kind}", type="file", required=True)
             for kind in dict.fromkeys(k for _, _, k in slots) if kind in _LABELS]
    files = {a.field: a for a in ctx.plan(asked)} if asked else {}
    out.answers += files.values()
    for key, heading, kind in slots:
        plan = files.get(f"handshake:{kind}")
        path = ctx.resume_pdf if kind == "resume" else Path(plan.value) if plan is not None and plan.value else None
        if kind == "other" or path is None:
            notes = str((heard.jobs.get(ref.job_id) or {}).get("otherDocumentNotes") or "").strip()
            out.results.append(FieldResult(f"handshake:{kind}", heading, False, None,
                                           (getattr(plan, "note", None) or "a document only you can choose")
                                           + (f" (the employer's note: {notes[:160]})" if notes and kind == "other" else "")))
            continue
        out.results.append(_attach(page, window, key, kind, heading, Path(path), ctx))
    questions = _questions(page)
    if questions:
        answers = ctx.plan(questions)
        ctx.ask_claude(answers, lambda: _window(page) is None)
        out.results += generic.fill_form(page.main_frame, answers, ctx.resume_pdf, country=None, city=None, pause=ctx.pause)
        out.answers += answers
    gaps = [f"{r.label} ({r.detail})" if r.detail else r.label for r in out.results if not r.ok]
    gaps += [a.label for a in out.answers if a.required and a.type != "file" and (a.kind == "unknown" or a.value is None)]
    _dump(page, "filled")
    window = _window(page)
    send = _button(window, _SUBMIT_RE) if window is not None else None
    name = " ".join(_text(send).split()) if send is not None else "Submit Application"
    notice = _mismatch(window) if window is not None else ""
    out.reached_review = window is not None
    link = employer_link({"job": heard.jobs.get(ref.job_id, {})})
    guard.stop()
    try:
        page.bring_to_front()
    except Exception:
        pass
    ctx.say(f"helper stops here: look over Handshake's Apply window in the university browser and click '{name}' yourself "
            "(helper never sends anything on Handshake)."
            + (f" First finish these: {'; '.join(dict.fromkeys(gaps))}." if gaps else "")
            + (f" Handshake notes: '{notice}'" if notice else "")
            + (f" The employer also wants an application on its own site: {link}" if link else ""))


# about one thing, or about several: "Your school year and major do not match what are requested for this job."
_MISMATCH_RE = re.compile(r"(?i)[^.\n]*\b(?:do(?:es)? not|do(?:es)?n.t) match what (?:is|are) requested[^.\n]*\.")


def _mismatch(window: Any) -> str:
    """Handshake's own note that he isn't who the employer asked for ("Your school year does not match..."): it still takes
    the application."""
    m = _MISMATCH_RE.search(_text(window))
    return " ".join(m.group(0).split()) if m else ""
