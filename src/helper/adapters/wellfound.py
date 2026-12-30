"""Wellfound postings (Vatsal, 2026-12-29: "do steps 1 and 2 for now, skip the platform filling").

helper never signs in to or fills Wellfound. Its pages answer helper's plain requests with HTTP 403 (its bot
protection), and helper never gets around a site that turns it away, so the job description comes from Vatsal: he
pastes it into a file for `helper resume <link> --jd-file <file> --company <C> --role <R>` (rule 12), and the run keeps the link.
"""

from __future__ import annotations

from typing import Any, Optional

from ..ats import clean_url, detect_ats, job_id_from_url
from ..errors import HelperError, NeedsUser
from ..htmltext import html_to_text
from ..models import Job
from ..tracker.db import now_iso
from .yc import job_posting_ld, ld_location


def refusal(url: str) -> NeedsUser:
    return NeedsUser(f"Wellfound turns helper away (HTTP 403 from its bot protection), and helper doesn't get around "
                     "that. Paste the job description into a file and run `helper resume "
                     f"{clean_url(url)} --jd-file <file> --company <C> --role <R>` (rule 12).")


def fetch_job(url: str, session: Optional[Any] = None) -> Job:
    """One plain GET, in case the page is ever served to helper; a refusal (403) or a page without the posting's data
    stops with the paste-it-yourself message."""
    import requests

    if detect_ats(url) != "wellfound":
        raise HelperError(f"{url} isn't a Wellfound link")
    link = clean_url(url)
    session = session or requests.Session()
    try:
        r = session.get(link, timeout=30)
    except requests.RequestException:
        raise refusal(link) from None
    ld = job_posting_ld(r.text) if r.status_code == 200 else {}
    org = ld.get("hiringOrganization") if isinstance(ld.get("hiringOrganization"), dict) else {}
    body = html_to_text(ld["description"]) if isinstance(ld.get("description"), str) else ""
    if not (ld.get("title") and org.get("name") and body.strip()):
        raise refusal(link)
    return Job(url=link, ats="wellfound", company=str(org["name"]).strip(), role_title=str(ld["title"]).strip(),
               location=ld_location(ld) or None, job_id=job_id_from_url(link), description_text=body,
               description_html=ld["description"], source="wellfound_page", fetched_at=now_iso(), apply_url=link)
