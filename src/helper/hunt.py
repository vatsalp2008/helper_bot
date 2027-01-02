"""The unattended job hunt's list, kept in step with every run (Vatsal, 2026-11-16).

`helper find` adds what it found (ineligible postings as skipped, with the reason); a run started for a listed
posting is "applying"; a fill that stops for Vatsal is "needs_you" (its window stays open); a resume-only run is
"ready_for_you" with its `helper assist` command; a confirmed submit, or `helper mark <id> applied`, takes the posting
off the list. Every change rewrites exports/postings_queue.md. None of this ever stops a run: a list problem is
ignored and the run carries on.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from .config import Paths
from .tracker import queue

QUEUE_MD = "postings_queue.md"
_STUCK_WORDS = ("yourself", "didn't accept", "CAPTCHA", "Paused", "verification", "ran out", "Only you can answer",
                "Fix it in the window", "can't find", "keeps returning", "helper stopped before", "the test is yours")


def _open(paths: Paths, cfg: Any):  # type: ignore[no-untyped-def]
    from .tracker.commands import open_db

    return open_db(paths, cfg)


def refresh(paths: Paths, conn: Any) -> Path:
    return queue.write_markdown(conn, paths.exports / QUEUE_MD)


def _quiet(func):  # type: ignore[no-untyped-def]
    """List bookkeeping never breaks a run."""
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except Exception:
            return None
    return wrapper


# --------------------------------------------------------------------------- finding


PLACEHOLDER_COMPANIES = ("", "?", "unknown")


def named_job(paths: Paths, cfg: Any, job: Any, url: str, company: Optional[str] = None) -> Any:
    """The job with its employer and role named: `--company` when given, else the list's company when the posting
    page named none (UKG boards without a footer link came out "Unknown" and would have put that in the letter; Werner,
    AFL, Encore, 2026-11-20), and the list's title when the page's was only "Jobs" (TalentLink, 2026-12-20)."""
    from .adapters.generic import PLACEHOLDER_TITLE

    update: dict[str, str] = {"company": company} if company else {}
    no_company = not company and (job.company or "").strip().lower() in PLACEHOLDER_COMPANIES
    no_title = not (job.role_title or "").strip() or bool(PLACEHOLDER_TITLE.match(job.role_title or ""))
    if no_company or no_title:
        listed = _listed(paths, cfg, url) or {}
        if no_company and listed.get("company"):
            update["company"] = listed["company"]
        if no_title and listed.get("title"):
            update["role_title"] = listed["title"]
    return job.model_copy(update=update) if update else job


@_quiet
def _listed(paths: Paths, cfg: Any, url: str) -> Optional[dict[str, str]]:
    """The list's company and title for this link, leaving out placeholders."""
    from .adapters.generic import PLACEHOLDER_TITLE

    conn = _open(paths, cfg)
    try:
        row = queue.find(conn, url)
        if row is None:
            return None
        name, title = (row["company"] or "").strip(), (row["title"] or "").strip()
        return {"company": name if name.lower() not in PLACEHOLDER_COMPANIES else "",
                "title": title if not PLACEHOLDER_TITLE.match(title) else ""}
    finally:
        conn.close()


def latest_find(paths: Paths) -> Optional[Path]:
    found = sorted(paths.runs.glob("find-*/candidates.json"))
    return found[-1] if found else None


def find_command(paths: Paths, cfg: Any, hours: float, limit: int, check: bool = True) -> str:
    from concurrent.futures import ThreadPoolExecutor

    from . import find

    conn = _open(paths, cfg)
    try:
        urls, ids = queue.known(conn)
        tracker = [r[0] for r in conn.execute("SELECT job_url FROM applications WHERE job_url IS NOT NULL")]
    finally:
        conn.close()
    part = None
    with ThreadPoolExecutor(1) as beside:  # Handshake is read beside the feeds, in the browser he signed in to
        if "handshake" in cfg.university_search.sites:
            from . import find_handshake

            part = beside.submit(find_handshake.search_part, paths, cfg, hours, urls, ids)
        found, sources = find.search(paths, hours, urls, ids, tracker)
    signed_in: Optional[bool] = None
    if part is not None:
        theirs = part.result()
        found = find.dedupe([*found, *theirs.found], urls, ids)
        sources.near += theirs.near
        sources.handshake, signed_in = theirs.said, theirs.signed_in
    found.sort(key=lambda f: str(f.posted_at or ""), reverse=True)  # newest first...
    found.sort(key=lambda f: f.how != "helper fills")  # ...with the postings helper can fill ahead (a stable sort)
    if check:
        listed = {id(f): (f.title, f.location) for f in found}
        find.check_all(paths, cfg, found, limit=limit)
        for f in found:  # the posting's own title can show what the feed's didn't ("(Bachelors Summer 2027)")
            if f.eligibility and not f.eligibility.get("blockers") and not find.wanted(f.title, f.location, f.url, f.early):
                # ...but a page title that only leaves out the field the list named keeps the list's reading: Aon's
                # iCIMS page says "Early Careers: Health Specialist" for its Health Analytics Specialist (2026-11-23).
                # So does a page location that only leaves out the state: TQL's Avature pages say "Cincinnati" where
                # the list said "Cincinnati, OH" (2026-11-25). A page naming a place abroad still skips it.
                title, location = listed[id(f)]
                if (not find.title_blocked(f.title) and not find.abroad(f.location or "")
                        and find.wanted(title, location or f.location, f.url, f.early)):
                    continue
                f.eligibility["blockers"] = [f"not a fit for the search: {f.title}"]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = find.save(paths.runs / f"find-{stamp}", found, sources.near)
    conn = _open(paths, cfg)
    try:
        for f in found:
            blockers = f.eligibility.get("blockers") or []
            if blockers:  # Vatsal, 2026-11-16: ineligible postings are skipped, with the reason on the list
                queue.add(conn, url=f.url, company=f.company, title=f.title, location=f.location, ats=f.ats,
                          source=f.source, posted_at=f.posted_at, job_id=f.job_id, status="skipped",
                          reason=f"ineligible: {blockers[0][:200]}")
        if signed_in is not None:
            find_handshake.note_sign_in(conn, signed_in)
        conn.commit()
        refresh(paths, conn)
    finally:
        conn.close()
    from .runs import rel

    return find.summary(found, sources, hours, rel(paths, path))


def _same_posting(a: str, b: str) -> bool:
    """Two links to one posting: the same link once tracking is gone, or one that adds the job id its path already
    names (asana.com/jobs/apply/8443370 and ...?gh_jid=8443370: Asana, 2026-12-13)."""
    from .ats import normalize_url

    na, nb = normalize_url(a) or "", normalize_url(b) or ""
    if na == nb:
        return bool(na)
    pa, _, qa = na.partition("?")
    pb, _, qb = nb.partition("?")
    if pa != pb or (qa and qb):
        return False
    ids = {part.partition("=")[2] for part in (qa or qb).split("&")}
    return bool(ids & set(pa.split("/")))


# read over HTTP, no browser
_FETCHABLE = {"greenhouse", "lever", "ashby", "workday", "smartrecruiters", "icims", "yc"}


def _fetched(url: str) -> dict[str, Any]:
    """A posting's details read from its site, for a link neither the latest find nor any run has (Genius Sports,
    2026-12-13). Sites read only through a browser window, and postings that can't be read, stay "?"."""
    import requests

    from .adapters import adapter_for
    from .errors import HelperError

    try:
        adapter = adapter_for(url, "resume")
        if adapter.__name__.rsplit(".", 1)[-1] not in _FETCHABLE:
            return {}
        job = adapter.fetch_job(url)
    except (HelperError, requests.RequestException):
        return {}
    return {"company": job.company, "title": job.role_title, "location": job.location, "ats": job.ats,
            "source": job.ats, "job_id": job.job_id}


def _run_for(paths: Paths, url: str) -> Optional[tuple[str, dict[str, Any], Optional[int]]]:
    """The newest run started for this posting link: its id, its job.json and its application id."""
    for job_file in sorted(paths.runs.glob("*/job.json"), reverse=True):
        try:
            job = json.loads(job_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if any(_same_posting(url, u) for u in (job.get("url"), job.get("apply_url")) if u):
            state_file = job_file.parent / "state.json"
            try:
                app_id = json.loads(state_file.read_text(encoding="utf-8")).get("application_id")
            except (OSError, ValueError):
                app_id = None
            return job_file.parent.name, job, app_id
    return None


def _listed_as(conn: sqlite3.Connection, url: str) -> Optional[sqlite3.Row]:
    """The row that already has this posting under another link, by what the search itself compares: the same link once
    tracking is gone, or one job number on one site (iCIMS, Oracle, Amazon, Google, Microsoft). Toll Brothers' job 26870
    and Philadelphia Gas Works' 2226, both built, were queued again from a sheet of links while iCIMS couldn't be read
    (2026-12-23)."""
    from .ats import normalize_url, site_job_key
    from .find import _icims_key

    def keys(link: str) -> set[str]:
        return {normalize_url(link) or "", _icims_key(link), site_job_key(link)} - {""}

    mine = keys(url)
    return next((r for r in conn.execute("SELECT * FROM postings WHERE url != ?", (url,)) if mine & keys(r["url"])),
                None)


def add(paths: Paths, cfg: Any, urls: list[str], *, status: str = "queued", reason: Optional[str] = None,
        fetch: Callable[[str], dict[str, Any]] = _fetched) -> list[str]:
    """Put postings on the list, with their details from the latest `helper find`, else from the posting's run, else
    from the posting's own site, else from the postings that search left out by their titles. One already listed under
    another link isn't queued a second time."""
    from .ats import clean_url
    from .find import NEAR_FILE

    meta: dict[str, dict[str, Any]] = {}
    near: dict[str, dict[str, Any]] = {}
    if (latest := latest_find(paths)) is not None:
        meta = {clean_url(c["url"]): c for c in json.loads(latest.read_text(encoding="utf-8"))}
        if (left_out := latest.with_name(NEAR_FILE)).exists():
            near = {clean_url(c["url"]): c for c in json.loads(left_out.read_text(encoding="utf-8"))}
    out = []
    conn = _open(paths, cfg)
    try:
        for raw in urls:
            url = clean_url(raw)
            c = meta.get(url, {})
            run = None if c else _run_for(paths, url)
            listed = queue.find(conn, url)
            if listed is None and status == "queued" and (same := _listed_as(conn, url)) is not None:
                out.append(f"already listed: {same['company']} | {same['title']} (the same posting as #{same['id']}, "
                           f"{same['status']}, under another link: {same['url']})")
                continue
            if not c and run is None and (listed is None or "?" in (listed["company"], listed["title"])):
                # one it left out by its title, on a site not read here, was listed as "?" (Handshake, 2027-01-02)
                c = {**near.get(url, {}), **{k: v for k, v in fetch(url).items() if v}}
            new = queue.add(conn, url=url, company=c.get("company") or "?", title=c.get("title") or "?",
                            location=c.get("location"), ats=c.get("ats"), source=c.get("source"),
                            posted_at=c.get("posted_at"), job_id=c.get("job_id"), status=status, reason=reason)
            if new is None and status != "queued":
                queue.set_status(conn, url, status, reason)
            if new is None and c:  # already listed by its link alone ("?"): it takes the details now
                queue.fill_details(conn, url, company=c.get("company"), title=c.get("title"),
                                   location=c.get("location"), ats=c.get("ats"), job_id=c.get("job_id"))
            if run is not None:
                # a link listed after its run started stayed "?" (Moderna, Veeva, SAP, 2026-11-23)
                run_id, job, app_id = run
                queue.fill_details(conn, url, company=job.get("company"), title=job.get("role_title"),
                                   location=job.get("location"), ats=job.get("ats"), job_id=job.get("job_id"))
                conn.execute("UPDATE postings SET run_id = COALESCE(run_id, ?), application_id = COALESCE("
                             "application_id, ?) WHERE url = ?", (run_id, app_id, url))
                c = {"company": job.get("company"), "title": job.get("role_title")}
            out.append(f"{'added' if new else 'already listed'}: {c.get('company') or url} | {c.get('title') or ''}")
        conn.commit()
        refresh(paths, conn)
    finally:
        conn.close()
    return out


# --------------------------------------------------------------------------- runs


@_quiet
def on_run_started(paths: Paths, cfg: Any, url: str, state: Any) -> None:
    """`helper apply` / `helper resume` on a listed posting: applying, or skipped when eligibility says skip."""
    conn = _open(paths, cfg)
    try:
        flags = (state.options.get("eligibility") or {}).get("flags") or []
        blockers = [f["message"] for f in flags if f.get("level") == "blocker"]
        if not queue.link_run(conn, url, state.run_id, state.application_id):
            return
        job_file = paths.runs / state.run_id / "job.json"
        if job_file.exists():  # a link Vatsal sent was listed as "?" (Akuna, Disney, 2026-11-18)
            job = json.loads(job_file.read_text(encoding="utf-8"))
            queue.fill_details(conn, url, company=job.get("company"), title=job.get("role_title"),
                               location=job.get("location"), ats=job.get("ats"), job_id=job.get("job_id"))
        if blockers:
            queue.set_status(conn, state.run_id, "skipped", f"ineligible: {blockers[0][:200]}")
        conn.commit()
        refresh(paths, conn)
    finally:
        conn.close()
    if not blockers:  # other postings at the company still waiting for their resume: each one's handoff lists the rest
        from . import shared_profile

        shared_profile.refresh(paths, cfg, state.run_id)


# applied to by hand: Lever (Vatsal, 2026-11-17) and Workable, which took none of the applications sent from helper's
# window (Workable's receipt never came for one, and it did for those he sent himself; 2027-01-02)
_REFUSES_HELPER = {"lever": "Lever", "workable": "Workable"}


@_quiet
def on_resume_ready(paths: Paths, cfg: Any, run_id: str) -> None:
    """A resume-only run (SmartRecruiters, Taleo...) is built: it's Vatsal's to submit."""
    conn = _open(paths, cfg)
    try:
        row = queue.find(conn, run_id)
        site = _REFUSES_HELPER.get((row["ats"] or "") if row is not None else "")
        if site:
            queue.set_status(conn, run_id, "apply_manually", f"{site}'s bot check rejects submits from helper's window, "
                             f"so apply in your normal browser: run `helper assist {run_id}`")
            conn.commit()
            refresh(paths, conn)
        elif row is not None:
            queue.set_status(conn, run_id, "ready_for_you", f"helper can't submit here: run `helper assist {run_id}`")
            conn.commit()
            refresh(paths, conn)
    finally:
        conn.close()


@_quiet
def on_fill_started(paths: Paths, cfg: Any, run_id: str) -> None:
    """A fill (again) for a listed posting: it's being applied to."""
    conn = _open(paths, cfg)
    try:
        row = queue.find(conn, run_id)
        if row is not None and row["status"] != "applying":
            queue.set_status(conn, run_id, "applying")
            conn.commit()
            refresh(paths, conn)
    finally:
        conn.close()


@_quiet
def on_fill_message(paths: Paths, cfg: Any, run_id: str, text: str) -> None:
    """A fill stopped for Vatsal (CAPTCHA, a verification email, a field only he can answer): the window stays open."""
    if not any(w in text for w in _STUCK_WORDS):
        return
    conn = _open(paths, cfg)
    try:
        if queue.find(conn, run_id) is not None:
            lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
            # a heading with its list under it names what's waiting: "Only you can answer these; fill them in the
            # window:" alone left out the question (Wurl, 2026-11-20)
            reason = f"{lines[0]} {'; '.join(lines[1:])}" if lines[0].endswith(":") and len(lines) > 1 else lines[0]
            queue.set_status(conn, run_id, "needs_you", reason[:220])
            conn.commit()
            refresh(paths, conn)
    finally:
        conn.close()


@_quiet
def on_fill_outcome(paths: Paths, cfg: Any, run_id: str, application_id: Optional[int], outcome: str,
                    detail: str = "") -> None:
    conn = _open(paths, cfg)
    try:
        if outcome == "confirmed":
            queue.remove_sent(conn, run_id=run_id, application_id=application_id)
        elif outcome == "posting_closed" and queue.find(conn, run_id) is not None:  # HPE, 2026-11-19
            queue.set_status(conn, run_id, "skipped", detail or "posting closed; nothing was sent")
        elif outcome == "site_down" and queue.find(conn, run_id) is not None:  # Workday's maintenance, 2026-12-04
            queue.set_status(conn, run_id, "applying", detail)
        elif outcome == "rejected" and queue.find(conn, run_id) is not None:  # Vatsal, 2026-11-17: apply manually
            queue.set_status(conn, run_id, "apply_manually", "not sent: the site rejected the submit from helper's "
                             f"window. Apply in your normal browser (`helper assist {run_id}`), then "
                             f"`helper mark {application_id} applied`")
        elif queue.find(conn, run_id) is not None:
            reason = {"unverified": "Submit was clicked but no confirmation showed: check it was sent, then "
                                    f"`helper mark {application_id} applied`",
                      "closed": f"not submitted: the window was closed. `helper fill {run_id} --keep-open` opens it "
                                "again",
                      "timeout": "not submitted: the wait ran out"}.get(outcome, f"not submitted ({outcome})")
            queue.set_status(conn, run_id, "needs_you", reason)
        conn.commit()
        refresh(paths, conn)
    finally:
        conn.close()


@_quiet
def on_marked(paths: Paths, conn: Any, application_id: int, status: str) -> None:
    """`helper mark <id> applied` (or any sent status): the posting leaves the list."""
    from .tracker.db import SUBMITTED_STATUSES

    if status not in SUBMITTED_STATUSES:
        return
    # a posting listed before its application existed carries only the run id (Airbnb, apexanalytix, 2026-11-18)
    row = conn.execute("SELECT run_id FROM applications WHERE id = ?", (application_id,)).fetchone()
    if queue.remove_sent(conn, run_id=row[0] if row else None, application_id=application_id):
        conn.commit()
        refresh(paths, conn)
