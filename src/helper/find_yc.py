"""YC companies in `helper find` (Vatsal, 2026-12-29: "do steps 1 and 2 for now, skip the platform filling").

Read-only, with plain requests that say who they are. YC's directory of hiring companies comes from a public daily
mirror (yc-oss), fetched at most once a day. Each company in the U.S. (or remote) is checked once for its own
Greenhouse, Lever or Ashby board, through the same public feeds the scanners read; a company with none is checked again
after 30 days. Boards found join the search's feeds, so helper reads those postings and fills them as usual.

A company with no board of its own is read on YC's public jobs page (robots.txt allows /companies/<slug>/jobs), at most
once every 20 hours, so five searches a day don't read it five times. Its early-career postings from the search window
are "you apply": helper never signs in to or fills Work at a Startup (`helper resume`, a founder note, `helper assist`).

Everything is remembered in data/yc_companies.json (git-ignored): the day's company list, and for each company when its
boards were checked, the board found ("ashby:acme"), and when its YC page was last read.
"""

from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .adapters.yc import SITE, page_data
from .config import Paths
from .find import FEEDS, Found, Sources, wanted

HIRING_URL = "https://yc-oss.github.io/api/companies/hiring.json"
JOBS_PAGE = SITE + "/companies/{}/jobs"
CACHE_FILE = "yc_companies.json"
US_REGIONS = frozenset({"United States of America", "America / Canada", "Remote", "Partly Remote", "Fully Remote"})
LIST_EVERY_HOURS = 24
REPROBE_AFTER_DAYS = 30  # a company with no board of its own is checked again after this long
MAX_PROBES = 400  # companies checked per search: the first big check is spread over the day's searches
PAGE_EVERY_HOURS = 20
MAX_PAGES = 400  # YC pages read per search, the longest-unread first
WORKERS_PER_HOST = 3
HOSTS = ("greenhouse", "ashby", "lever")  # when one name has boards on several, the first wins (Lever is "you apply")
KEEP_TYPES = ("full-time", "internship")
MAX_YEARS = 2  # "Any (new grads ok)", "1+ years" and "2+ years" stay; "3+ years" and up don't

Fetch = Callable[[str], tuple[int, Any]]  # (HTTP status, JSON or text); status 0 when the site couldn't be reached


# --------------------------------------------------------------------------- the company list


def us_hiring(companies: Iterable[Any]) -> list[dict[str, str]]:
    """Active companies that are hiring in the U.S., North America or remotely: their slug and name."""
    out = []
    for c in companies:
        if not isinstance(c, dict) or c.get("status") != "Active" or c.get("isHiring") is False:
            continue
        if not US_REGIONS & {str(r) for r in c.get("regions") or []}:
            continue
        slug, name = str(c.get("slug") or "").strip(), str(c.get("name") or "").strip()
        if slug and name:
            out.append({"slug": slug, "name": name})
    return out


def _when(value: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def company_list(cache: dict[str, Any], fetch: Fetch, now: datetime) -> list[dict[str, str]]:
    """Today's list, fetched at most once a day; the last one kept when the mirror can't be read."""
    held = cache.setdefault("list", {})
    fetched = _when(held.get("fetched_at"))
    if held.get("companies") and fetched and now - fetched < timedelta(hours=LIST_EVERY_HOURS):
        return held["companies"]
    status, data = fetch(HIRING_URL)
    companies = us_hiring(data) if status == 200 and isinstance(data, list) else []
    if companies:
        cache["list"] = {"fetched_at": now.isoformat(), "companies": companies}
        return companies
    return held.get("companies") or []


# --------------------------------------------------------------------------- the company's own board


def candidate_slugs(company: dict[str, str]) -> list[str]:
    """The YC slug, the name with only letters and digits, and the name with hyphens for spaces."""
    name = company["name"].lower().strip()
    forms = (company["slug"].lower(), re.sub(r"[^a-z0-9]", "", name),
             re.sub(r"-+", "-", re.sub(r"[^a-z0-9-]", "", re.sub(r"\s+", "-", name))).strip("-"))
    return [s for s in dict.fromkeys(forms) if s]


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def same_name(board_name: str, company: str) -> bool:
    """A Greenhouse board's own name against the YC company's, roughly: "Acme" and "Acme, Inc.", "Snap Magic" and
    "SnapMagic". A board that only shares a common word's slug (another company's) doesn't count."""
    from .companies import same_company

    return bool(board_name) and (same_company(board_name, company) or _squash(board_name) == _squash(company))


def lists_jobs(kind: str, data: Any, company: str, fetch: Optional[Fetch] = None, slug: str = "") -> bool:
    """A board counts only when it lists at least one job; a Greenhouse board's name must match the company's too."""
    if kind == "lever":
        return isinstance(data, list) and bool(data)
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        return False
    if kind == "ashby":
        return any(isinstance(j, dict) and j.get("isListed") is not False for j in jobs)
    if not jobs:
        return False
    name = next((str(j.get("company_name")) for j in jobs if isinstance(j, dict) and j.get("company_name")), "")
    if not name and fetch is not None and slug:  # older boards leave the name out of the jobs: the board says it
        status, board = fetch(f"https://boards-api.greenhouse.io/v1/boards/{slug}")
        name = str(board.get("name") or "") if status == 200 and isinstance(board, dict) else ""
    return same_name(name, company)


def probe(companies: list[dict[str, str]], fetch: Fetch,
          workers: int = WORKERS_PER_HOST) -> tuple[dict[str, Optional[str]], list[str]]:
    """Each company's own board ("ashby:acme"), or None when every host answered and none had one. A company a host
    couldn't answer for (its first 429 stops that host for the search, or it couldn't be reached) is left out, so the
    next search checks it again. Also the hosts that stopped."""
    stopped = {kind: threading.Event() for kind in HOSTS}
    lock = threading.Lock()
    hits: dict[str, list[tuple[int, int, str]]] = {}  # slug -> (candidate index, host index, board key)
    answered: dict[str, set[str]] = {}

    def check(kind: str, company: dict[str, str]) -> None:
        for i, slug in enumerate(candidate_slugs(company)):
            if stopped[kind].is_set():
                return
            status, data = fetch(FEEDS[kind].format(slug))
            if status == 429:
                stopped[kind].set()
                return
            if status not in (200, 404):  # unreachable, or a server error: not an answer
                return
            if status == 200 and lists_jobs(kind, data, company["name"], fetch, slug):
                with lock:
                    hits.setdefault(company["slug"], []).append((i, HOSTS.index(kind), f"{kind}:{slug}"))
                break
        with lock:
            answered.setdefault(company["slug"], set()).add(kind)

    def host(kind: str) -> None:
        with ThreadPoolExecutor(workers) as pool:
            list(pool.map(lambda c: check(kind, c), companies))

    with ThreadPoolExecutor(len(HOSTS)) as pool:
        list(pool.map(host, HOSTS))
    out: dict[str, Optional[str]] = {}
    for c in companies:
        if c["slug"] in hits:
            out[c["slug"]] = min(hits[c["slug"]])[2]
        elif answered.get(c["slug"]) == set(HOSTS):
            out[c["slug"]] = None
    return out, [kind for kind in HOSTS if stopped[kind].is_set()]


def due_for_probe(companies: list[dict[str, str]], known: dict[str, dict[str, Any]], now: datetime,
                  cap: int = MAX_PROBES) -> list[dict[str, str]]:
    """New companies first, then those with no board whose check is 30 days old."""
    new, again = [], []
    for c in companies:
        entry = known.get(c["slug"]) or {}
        checked = _when(entry.get("checked_at"))
        if checked is None:
            new.append(c)
        elif not entry.get("board") and now - checked >= timedelta(days=REPROBE_AFTER_DAYS):
            again.append(c)
    return (new + again)[:cap]


# --------------------------------------------------------------------------- YC's own job pages

_AGE = re.compile(r"(?i)^\s*(less than|about|over|almost|half)?\s*(an?|\d+)?\s*"
                  r"(second|minute|hour|day|week|month|year)s?(?:\s+ago)?\s*$")
_UNIT_HOURS = {"second": 1 / 3600, "minute": 1 / 60, "hour": 1, "day": 24, "week": 168, "month": 720, "year": 8760}


def age_hours(text: Any) -> Optional[float]:
    """Rails' time_ago_in_words as hours: "less than a minute" 0, "5 minutes", "about 5 hours" 5, "1 day" 24,
    "15 days" 360, "about 1 month" 720, "over 2 years". None when it can't be read."""
    m = _AGE.match(str(text or ""))
    if not m:
        return None
    if (m.group(1) or "").lower() in ("less than", "half"):
        return 0.0
    count = m.group(2) or "1"
    n = 1 if count.lower() in ("a", "an") else int(count)
    return n * _UNIT_HOURS[m.group(3).lower()]


def in_window(created: Any, hours: float) -> bool:
    """Minutes and hours count; "1 day" counts when the window is at least 24 hours."""
    age = age_hours(created)
    return age is not None and age <= hours


def experience_ok(value: Any) -> bool:
    text = str(value or "").strip().lower()
    m = re.match(r"(\d+)\s*\+?\s*(?:years?|yrs?)\b", text)
    return not m or int(m.group(1)) <= MAX_YEARS


def keep_posting(p: dict[str, Any], hours: float) -> bool:
    """Full-time or internship, open to new grads or up to 2 years, and posted inside the search window."""
    return (str(p.get("type") or "").strip().lower() in KEEP_TYPES and experience_ok(p.get("minExperience"))
            and in_window(p.get("createdAt"), hours))


def says_early(p: dict[str, Any]) -> bool:
    """YC marks the posting itself as early career: "Any (new grads ok)", or an internship. Its title is often a plain
    "Software Engineer" or "Founding Engineer" (2026-12-29)."""
    return bool(re.search(r"(?i)new grads?", str(p.get("minExperience") or ""))) \
        or str(p.get("type") or "").strip().lower() == "internship"


def postings_from_page(text: str, company: str, hours: float, now: datetime) -> list[Found]:
    """A company's YC jobs page: the postings that pass the type, experience, age and title checks."""
    out = []
    for p in page_data(text).get("jobPostings") or []:
        if not isinstance(p, dict) or not isinstance(p.get("url"), str) or not keep_posting(p, hours):
            continue
        url = SITE + p["url"].split("?", 1)[0].split("#", 1)[0]
        title, location = str(p.get("title") or "").strip(), str(p.get("location") or "").strip()
        early = says_early(p)
        if not wanted(title, location, url, early):
            continue
        age = age_hours(p.get("createdAt")) or 0.0
        out.append(Found(url=url, company=str(p.get("companyName") or company).strip(), title=title,
                         location=location, ats="yc", source="yc", posted_at=(now - timedelta(hours=age)).isoformat(),
                         job_id=str(p["id"]) if p.get("id") else None, how="you apply", early=early))
    return out


def due_for_page(companies: list[dict[str, str]], known: dict[str, dict[str, Any]], now: datetime,
                 cap: int = MAX_PAGES) -> list[dict[str, str]]:
    """Companies checked and found with no board of their own whose YC page wasn't read in the last 20 hours, the
    longest-unread first."""
    due = []
    for c in companies:
        entry = known.get(c["slug"]) or {}
        if not entry.get("checked_at") or entry.get("board"):
            continue
        read = _when(entry.get("page_read_at"))
        if read is None or now - read >= timedelta(hours=PAGE_EVERY_HOURS):
            due.append((read.isoformat() if read else "", c))
    return [c for _, c in sorted(due, key=lambda x: x[0])][:cap]


def read_pages(companies: list[dict[str, str]], known: dict[str, dict[str, Any]], fetch: Fetch, hours: float,
               now: datetime, workers: int = WORKERS_PER_HOST) -> tuple[list[Found], int, str]:
    """The due companies' YC pages: their postings, how many pages were read, and why reading stopped ("HTTP 429"),
    if it did. The first 429 or 403 stops every YC page read for the search."""
    stop = threading.Event()
    why: list[str] = []
    read = [0]
    lock = threading.Lock()

    def one(c: dict[str, str]) -> list[Found]:
        if stop.is_set():
            return []
        status, text = fetch(JOBS_PAGE.format(c["slug"]))
        if status in (403, 429):
            if not stop.is_set():
                stop.set()
                why.append(f"HTTP {status}")
            return []
        if status not in (200, 404):
            return []  # unreachable this time: read again by the next search
        entry = known.setdefault(c["slug"], {})
        entry["page_read_at"] = now.isoformat()
        with lock:
            read[0] += 1
        return postings_from_page(text, c["name"], hours, now) if status == 200 and isinstance(text, str) else []

    with ThreadPoolExecutor(workers) as pool:
        found = [f for batch in pool.map(one, due_for_page(companies, known, now)) for f in batch]
    return found, read[0], (why[0] if why else "")


# --------------------------------------------------------------------------- one search's YC part


@dataclass
class YcPart:
    companies: list[dict[str, str]]
    cache: dict[str, Any]
    probed: int = 0
    probes_stopped: list[str] = field(default_factory=list)
    pages_read: int = 0
    pages_stopped: str = ""
    postings: int = 0

    @property
    def known(self) -> dict[str, dict[str, Any]]:
        return self.cache.setdefault("companies", {})

    def boards(self) -> dict[str, str]:
        """slug -> board, for the companies on today's list that have one."""
        return {c["slug"]: board for c in self.companies if (board := (self.known.get(c["slug"]) or {}).get("board"))}

    def counts(self) -> str:
        if not self.companies:
            return "YC's company list couldn't be read"
        text = (f"{len(self.companies):,} YC companies ({len(self.boards())} own boards, {self.pages_read} read on YC"
                + (f", {self.probed} checked for a board today" if self.probed else "") + ")")
        stops = [f"{', '.join(self.probes_stopped)} asked helper to slow down"] if self.probes_stopped else []
        stops += [f"YC turned its page reads away ({self.pages_stopped})"] if self.pages_stopped else []
        return text + (f" [{'; '.join(stops)}: the rest wait for the next search]" if stops else "")


def cache_path(paths: Paths) -> Path:
    return paths.root / "data" / CACHE_FILE


def load_cache(paths: Paths) -> dict[str, Any]:
    try:
        data = json.loads(cache_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    data["list"] = data.get("list") if isinstance(data.get("list"), dict) else {}
    data["companies"] = data.get("companies") if isinstance(data.get("companies"), dict) else {}
    return data


def save_cache(paths: Paths, cache: dict[str, Any]) -> None:
    path = cache_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(cache, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def prepare(paths: Paths, fetch: Fetch, now: datetime) -> YcPart:
    """Today's YC companies and the boards found for them before (the list saved at once)."""
    cache = load_cache(paths)
    part = YcPart(companies=company_list(cache, fetch, now), cache=cache)
    save_cache(paths, cache)
    return part


def add_boards(sources: Sources, part: YcPart, boards: Optional[Iterable[str]] = None) -> None:
    """The boards found join the search's feeds, the way remembered feeds do."""
    for board in part.boards().values() if boards is None else boards:
        kind, _, slug = board.partition(":")
        if kind in HOSTS and slug:
            getattr(sources, kind).add(slug.lower() if kind == "greenhouse" else slug)


def probe_due(part: YcPart, fetch: Fetch, now: datetime, cap: int = MAX_PROBES) -> list[str]:
    """Up to `cap` new (or 30-day-old) companies checked for their own board; the boards found."""
    todo = due_for_probe(part.companies, part.known, now, cap)
    if not todo:
        return []
    boards, part.probes_stopped = probe(todo, fetch)
    names = {c["slug"]: c["name"] for c in todo}
    for slug, board in boards.items():
        part.known.setdefault(slug, {}).update(name=names[slug], checked_at=now.isoformat(), board=board)
    part.probed = len(boards)
    return [b for b in boards.values() if b]


def scan_new_boards(boards: Iterable[str], since: datetime, get: Callable[[str], Any]) -> list[Found]:
    """Postings on boards found during this search (the search's own scans read the ones found before)."""
    from .find import scan_ashby, scan_greenhouse, scan_lever

    scanners = {"greenhouse": scan_greenhouse, "lever": scan_lever, "ashby": scan_ashby}

    def scan(board: str) -> list[Found]:
        kind, _, slug = board.partition(":")
        try:
            return scanners[kind](slug, since, get)
        except Exception:
            return []

    with ThreadPoolExecutor(WORKERS_PER_HOST) as pool:
        return [f for batch in pool.map(scan, boards) for f in batch]


def search_part(paths: Paths, part: YcPart, fetch: Fetch, get: Callable[[str], Any], hours: float, now: datetime,
                scanned: Sources, feeds_done: Optional[threading.Event] = None) -> list[Found]:
    """The YC work that runs beside the feed scans: YC's own pages of the companies known to have no board, then,
    once the feeds are read (`feeds_done`), new companies checked for a board (and those boards read), then the YC
    pages of companies just found with none. Remembered as it goes.

    The board checks ask Greenhouse, Lever and Ashby, the hosts the feed scans read, so they wait for the feeds: a
    feed that gets a 429 is read as an empty board (the first YC search, 2026-12-29: "greenhouse asked helper to slow
    down" while the 388 Greenhouse boards were being read). YC's own site is no feed's host, so its pages go first."""
    try:
        found = read_jobs(part, fetch, hours, now)
        if feeds_done is not None:
            feeds_done.wait()
        new = Sources()
        add_boards(new, part, probe_due(part, fetch, now))
        unread = [f"{kind}:{slug}" for kind in HOSTS for slug in sorted(getattr(new, kind) - getattr(scanned, kind))]
        found += scan_new_boards(unread, now - timedelta(hours=hours), get)
        save_cache(paths, part.cache)
        return found + read_jobs(part, fetch, hours, now)
    finally:
        save_cache(paths, part.cache)


def read_jobs(part: YcPart, fetch: Fetch, hours: float, now: datetime) -> list[Found]:
    """The due companies' YC pages, counted onto the part (a search reads them in two turns: see search_part). After YC
    turned a read away, nothing more is asked of it in this search."""
    if part.pages_stopped:
        return []
    found, read, part.pages_stopped = read_pages(part.companies, part.known, fetch, hours, now)
    part.pages_read += read
    part.postings += len(found)
    return found
