"""Handshake's job search for `helper find` (Vatsal, 2026-12-15: "search and scrape on both websites, its not an issue").

It runs in the university browser he signed in to, in a tab of helper's own, at a person's pace: one search address per
term, newest first, a few seconds apart, and it stops for good at the first "too many requests" or robot check. The
results are read from the data the search page itself asks for. Each new posting that fits is then opened once, to learn
how it's applied to: one applied to on the employer's own site goes on the list under that link, where helper fills it
with the adapters it has; the others keep their Handshake link and are filled in Handshake's Apply window.
"""

from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode

from . import find
from . import university as uni
from .adapters import handshake as hs
from .ats import detect_ats, job_id_from_url, normalize_url, site_job_key
from .config import Paths
from .errors import HelperError
from .models import Job

SOURCE = find.HANDSHAKE
PER_PAGE = 25
KINDS = ("JOB", "INTERNSHIP", "CO_OP")  # not on-campus work, fellowships, graduate school or volunteering
SIGN_IN_URL = f"https://{hs.HOST}/login"  # the list's one row while nobody is signed in


@dataclass
class HandshakePart:
    found: list[find.Found] = field(default_factory=list)
    near: list[dict[str, str]] = field(default_factory=list)
    signed_in: Optional[bool] = None  # None: it didn't run, or couldn't tell
    said: str = ""  # for the search's first line


def search_url(term: str, page: int) -> str:
    return f"https://{hs.HOST}/job-search?" + urlencode({"query": term, "per_page": PER_PAGE, "sort": "posted_date_desc",
                                                         "page": page})


def posted(job: dict[str, Any]) -> Optional[datetime]:
    return find._ts(job.get("createdAt"))


def to_found(job: dict[str, Any]) -> find.Found:
    when = posted(job)
    number = str(job["id"])
    return find.Found(url=hs.HandshakeRef(number).url, company=str((job.get("employer") or {}).get("name") or "?").strip(),
                      title=" ".join(str(job.get("title") or "").split()), location=hs.location(job) or "", ats=hs.SITE,
                      source=SOURCE, posted_at=when.isoformat() if when else None, job_id=number,
                      # a student job site: a plain "Software Engineer" there is open to new graduates
                      early=True)


def _kind(job: dict[str, Any]) -> str:
    return str((job.get("jobType") or {}).get("behaviorIdentifier") or "")


def _results(page: Any, term: str, number: int, seconds: float = 30) -> list[dict[str, Any]]:
    """One page of results, as the search page itself was told them."""
    heard = hs.Heard(page)
    try:
        reply = page.goto(search_url(term, number), wait_until="domcontentloaded")
        if reply is not None and reply.status in (403, 429):
            raise uni.Blocked(f"Handshake answered {reply.status} to helper's search, so it stops for now.")
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            heard.take()
            hs.stop_if_away(page, heard)
            if heard.searches:
                edges = heard.searches[-1].get("edges") or []
                jobs = [((e or {}).get("node") or {}).get("job") or {} for e in edges]
                return [j for j in jobs if j.get("id")]
            page.wait_for_timeout(300)
    finally:
        heard.stop()
    raise HelperError("Handshake's search page showed no results in time")


def _pause(page: Any, cfg: Any) -> None:
    low, high = cfg.university_search.pause_seconds
    page.wait_for_timeout(int(random.uniform(low, high) * 1000))


def _search(page: Any, cfg: Any, since: datetime, jobs: dict[str, dict[str, Any]]) -> int:
    """Every term's fresh postings into `jobs`, by number. The number of result pages read."""
    read = 0
    for term in cfg.university_search.terms:
        for number in range(1, cfg.university_search.max_pages + 1):
            if read:
                _pause(page, cfg)
            results = _results(page, term, number)
            read += 1
            fresh = [j for j in results if (when := posted(j)) is not None and when >= since]
            for job in fresh:
                jobs.setdefault(str(job["id"]), job)
            if len(results) < PER_PAGE or len(fresh) < len(results):  # newest first: the rest are older
                break
    return read


def _applied_there(f: find.Found, data: dict[str, Any]) -> Optional[find.Found]:
    """The posting under the link it's applied to at: the employer's own, or Handshake's. None when he applied already."""
    if hs.apply_type(data) != "EXTERNAL":
        return None if data.get("applied_on") else f
    link = hs.employer_link(data)
    if link is None or not _names_a_job(link):  # Handshake's link stays: `read` looks at the employer's page
        return f
    return find.Found(url=link, company=f.company, title=f.title, location=f.location, ats=detect_ats(link), source=SOURCE,
                      posted_at=f.posted_at, early=True, also=f.url)


def _names_a_job(link: str) -> bool:
    """One posting's own link, by a number or id in it. A careers page many postings share (www.acme.com/careers) would
    make all of them one posting, and hide each new one after the first."""
    return bool(job_id_from_url(link) or site_job_key(link) or find._path_key(link) or "?" in (normalize_url(link) or ""))


# a job board that posts other employers' openings there, and names the employer in its link only: 8 postings in one
# night, Trinzic's, NASA's and BAE's among them, all listed as SpaceJobs.Now's own (2027-01-02)
_RELAYED_RE = re.compile(r"(?i)https?://(?:www\.)?spacejobs\.now/jobs/([a-z0-9-]+)/")


def _relayed(link: Optional[str]) -> Optional[str]:
    """The employer behind a link of a board that only relays postings."""
    m = _RELAYED_RE.match(link or "")
    return " ".join(w.upper() if len(w) < 4 else w.capitalize() for w in m[1].split("-") if w) if m else None


def read(f: find.Found) -> Job:
    """`_read`, with the real employer's name on a posting a job board relays. helper never fills that board's page: the
    application is on the employer's own site, under a link to look for."""
    job = _read(f)
    employer = _relayed(job.apply_url) or _relayed(f.url)
    if employer is None:
        return job
    f.how = "you apply"
    return job.model_copy(update={"company": f"{employer} (through {f.company})"})


def _read(f: find.Found) -> Job:
    """A posting this part found, as the search's checks need it: from the employer's site when it's applied to there, else
    what helper just read on Handshake. Never through the university browser, so the checks ask Handshake for nothing."""
    from .apply import fetch_job

    if f.ats == hs.SITE:
        own = hs.stored_job(f.url)
        if own is None:
            raise HelperError("not read yet: more new postings there than one search opens; try again next time")
        if own.apply_url is None:
            return own
        theirs = hs.employers_posting(own.apply_url)
        if theirs is not None:
            f.how = "you apply" if theirs.ats in find.YOU_APPLY else "helper fills"
            return theirs
    else:
        try:
            return fetch_job(f.url, purpose="resume" if f.how == "you apply" else "apply")
        except Exception as exc:
            own = hs.stored_job(f.also)
            if own is None or find.TRANSIENT.search(str(exc)):
                raise
    # the employer's page shows helper no posting: the resume is built from Handshake's text, and he applies there himself
    f.url, f.ats, f.how = own.url or f.url, hs.SITE, "you apply"
    f.job_id = own.job_id
    return own


def search_part(paths: Paths, cfg: Any, hours: float, known_urls: set[str], known_ids: set[str]) -> HandshakePart:
    """Handshake's fresh postings that fit, each under the link it's applied to at. Never fails a search: what went wrong
    is said in its first line."""
    part = HandshakePart()
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    jobs: dict[str, dict[str, Any]] = {}
    pages = opened = 0
    stopped = ""
    try:
        with uni.tab(paths, cfg) as mine:
            page = mine.pages[0]
            try:
                pages = _search(page, cfg, since, jobs)
                part.signed_in = True
            except uni.Blocked as exc:
                stopped = str(exc)
            found = [to_found(j) for j in jobs.values() if _kind(j) in KINDS]
            part.near = near_misses(found, known_urls, known_ids)
            new = find.dedupe([f for f in found if find.wanted(f.title, f.location, "", f.early)], known_urls, known_ids)
            for f in new:
                data = uni.stored(hs.SITE, f.job_id or "")
                if not hs.complete(data):
                    if stopped or opened >= cfg.university_search.max_postings:
                        part.found.append(f)  # on the list with Handshake's link; `helper apply` reads it
                        continue
                    _pause(page, cfg)
                    opened += 1
                    try:
                        data = hs.read_posting(page, f.job_id or "")
                    except uni.Blocked as exc:
                        stopped = str(exc)
                        part.found.append(f)
                        continue
                    except uni.SignInNeeded:
                        raise
                    except HelperError:
                        continue  # closed since, or it shows nothing
                if (there := _applied_there(f, data or {})) is not None:
                    part.found.append(there)
    except uni.SignInNeeded:
        part.signed_in = False
        part.said = "Handshake not searched: sign in with `helper login handshake`"
        return part
    except Exception as exc:
        part.said = f"Handshake stopped: {(str(exc).splitlines() or [type(exc).__name__])[0][:140]}"
        return part
    part.said = f"Handshake: {pages} result page(s), {len(jobs)} fresh posting(s), {len(part.found)} that fit" \
        + (f"; {stopped}" if stopped else "")
    return part


def near_misses(found: list[find.Found], known_urls: set[str], known_ids: set[str]) -> list[dict[str, str]]:
    """Early-career titles only a title rule left out. Only titles that say so themselves: every posting there counts as
    early career, nurses' and roofers' too."""
    from dataclasses import replace

    return find.near_misses([replace(f, early=False) for f in found], known_urls, known_ids)


# --------------------------------------------------------------------------- the list's "sign in" row


def note_sign_in(conn: Any, signed_in: Optional[bool]) -> None:
    """One row on the list while helper isn't signed in to Handshake, gone once it is."""
    from .tracker import queue

    if signed_in is None:
        return
    if signed_in:
        queue.remove(conn, SIGN_IN_URL)
    elif queue.add(conn, url=SIGN_IN_URL, company="Handshake", title="Sign in, so helper can search and fill there",
                   ats=hs.SITE, source=SOURCE, status="needs_you", reason=SIGN_IN_REASON) is None:
        queue.set_status(conn, SIGN_IN_URL, "needs_you", SIGN_IN_REASON)


SIGN_IN_REASON = ("run `helper login handshake` and sign in once in the window that opens (Northeastern SSO and Duo); "
                  "helper never types your university login")
