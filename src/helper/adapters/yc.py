"""YC's Work at a Startup postings, read only (Vatsal, 2026-12-29: "do steps 1 and 2 for now, skip the platform
filling").

helper never signs in to or fills Work at a Startup: its Apply needs a YC account. A posting's public page on
ycombinator.com (/companies/<slug>/jobs/<code>-<title>) is read with one plain request, no browser, so `helper resume`
and `helper find` get the job description. The page carries a schema.org JobPosting (title, description, employer,
location, date) and, in its `data-page` attribute, the posting's own fields (visa, experience, type) and the company's
extra questions. The visa, experience and job type lines are added to the description text, so the eligibility check
and the tailoring see them.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import urlparse

from ..ats import clean_url, startup_posting
from ..errors import HelperError
from ..htmltext import html_to_text
from ..models import FormQuestion, Job
from ..tracker.db import now_iso

SITE = "https://www.ycombinator.com"
SITE_NAMES = ("y combinator", "ycombinator", "work at a startup")  # the site's own names, never the employer's
_DATA_PAGE = re.compile(r"""\bdata-page=(?:"([^"]*)"|'([^']*)')""")
_LD = re.compile(r"""<script[^>]+type=["']application/ld\+json["'][^>]*>(.*?)</script>""", re.S | re.I)


@dataclass(frozen=True)
class YcRef:
    company: Optional[str]  # the company's YC slug (ycombinator.com links)
    posting: str  # the code in a ycombinator.com link, or Work at a Startup's job number


def parse_ref(url: str) -> Optional[YcRef]:
    link = startup_posting(url)
    if not link or "wellfound.com" in link:
        return None
    path = urlparse(link).path
    if m := re.match(r"^/companies/([\w.-]+)/jobs/([A-Za-z0-9]+)", path):
        return YcRef(m.group(1), m.group(2))
    if m := re.match(r"^/jobs/(\d+)", path):
        return YcRef(None, m.group(1))
    return None


def page_data(text: str) -> dict[str, Any]:
    """The page's Inertia data (`data-page`, HTML-escaped JSON): its props, or {} when the page has none."""
    m = _DATA_PAGE.search(text or "")
    if not m:
        return {}
    try:
        data = json.loads(html.unescape(m.group(1) if m.group(1) is not None else m.group(2)))
    except ValueError:
        return {}
    props = data.get("props") if isinstance(data, dict) else None
    return props if isinstance(props, dict) else {}


def job_posting_ld(text: str) -> dict[str, Any]:
    """The page's schema.org JobPosting, or {}."""
    for raw in _LD.findall(text or ""):
        try:
            data = json.loads(raw.strip())
        except ValueError:
            continue
        for item in data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []:
            kind = item.get("@type") if isinstance(item, dict) else None
            if "JobPosting" in (kind if isinstance(kind, list) else [kind]):
                return item
    return {}


def ld_location(ld: dict[str, Any]) -> str:
    places = ld.get("jobLocation")
    places = places if isinstance(places, list) else [places] if isinstance(places, dict) else []
    out = []
    for place in places:
        address = place.get("address") if isinstance(place, dict) else None
        if isinstance(address, dict):
            parts = [address.get(k) for k in ("addressLocality", "addressRegion", "addressCountry")]
            text = ", ".join(str(p) for p in parts if isinstance(p, str) and p.strip())
            if text:
                out.append(text)
    if str(ld.get("jobLocationType") or "").upper() == "TELECOMMUTE":
        out.append("Remote")
    return "; ".join(dict.fromkeys(out))


def custom_questions(raw: Any) -> list[FormQuestion]:
    """The company's own questions for applicants (`customQuestions`), whose shape YC doesn't document: a list of
    texts or of objects naming the question. Anything else is left out quietly."""
    out: list[FormQuestion] = []
    for i, item in enumerate(raw if isinstance(raw, list) else []):
        options: list[str] = []
        required = False
        if isinstance(item, str):
            label = item
        elif isinstance(item, dict):
            label = next((item[k] for k in ("question", "label", "title", "text", "prompt", "body", "name")
                          if isinstance(item.get(k), str) and item[k].strip()), "")
            choices = next((item[k] for k in ("options", "choices", "answers") if isinstance(item.get(k), list)), [])
            options = [str(c.get("label") or c.get("text") or c.get("value") or "") if isinstance(c, dict) else str(c)
                       for c in choices]
            options = [o.strip() for o in options if o and o.strip()]
            required = bool(item.get("required") or item.get("isRequired"))
        else:
            continue
        label = " ".join(html_to_text(label).split())
        if label:
            out.append(FormQuestion(label=label, field_name=f"yc_question_{i + 1}",
                                    type="select" if options else "textarea", required=required, options=options))
    return out


@dataclass
class YcPosting:
    url: str
    company: str
    title: str
    location: str
    description_text: str
    description_html: Optional[str]
    job_id: Optional[str]
    posted: Optional[str]  # the JobPosting's datePosted (ISO)
    visa: str = ""
    experience: str = ""
    job_type: str = ""
    questions: list[FormQuestion] = field(default_factory=list)


def read_posting(text: str, url: str) -> YcPosting:
    """A YC posting page's details. Raises HelperError when the page holds no posting."""
    ld, props = job_posting_ld(text), page_data(text)
    job = props.get("job") if isinstance(props.get("job"), dict) else {}
    company_props = props.get("company") if isinstance(props.get("company"), dict) else {}
    org = ld.get("hiringOrganization") if isinstance(ld.get("hiringOrganization"), dict) else {}
    title = str(ld.get("title") or job.get("title") or "").strip()
    description_html = ld.get("description") if isinstance(ld.get("description"), str) else None
    body = html_to_text(description_html or "").strip()
    if not title or not body:
        raise HelperError(f"couldn't read a job posting at {url}: it may be closed. If it isn't, save the job "
                          "description as text and use `--jd-file`.")
    # the employer is the company named on YC, never "Y Combinator" (whose site this is)
    names = (str(n).strip() for n in (job.get("companyName"), org.get("name"), company_props.get("name")) if n)
    company = next((n for n in names if n.lower() not in SITE_NAMES), "")
    location = str(job.get("location") or "").strip() or ld_location(ld)
    visa, experience = str(job.get("visa") or "").strip(), str(job.get("minExperience") or "").strip()
    job_type = str(job.get("type") or "").strip()
    extra = [f"{name}: {value}" for name, value in (("Visa", visa), ("Experience", experience), ("Job type", job_type))
             if value]
    own = clean_url(f"{SITE}{job['url']}") if isinstance(job.get("url"), str) and job["url"].startswith("/") else None
    link = startup_posting(own or str(ld.get("url") or "")) or clean_url(url)
    return YcPosting(url=link, company=company, title=title, location=location,
                     description_text=body + ("\n\n" + "\n".join(extra) if extra else ""),
                     description_html=description_html, job_id=str(job["id"]) if job.get("id") else None,
                     posted=str(ld.get("datePosted") or "") or None, visa=visa, experience=experience,
                     job_type=job_type, questions=custom_questions(props.get("customQuestions")))


def fetch_job(url: str, session: Optional[Any] = None) -> Job:
    """One plain GET of the posting page (redirects followed: a Work at a Startup link leads to YC's page)."""
    import requests

    if parse_ref(url) is None:
        raise HelperError(f"{url} isn't a YC job posting link (ycombinator.com/companies/<company>/jobs/<id>-<title> "
                          "or workatastartup.com/jobs/<id>). Open the posting and use its link.")
    url = clean_url(url)
    session = session or requests.Session()
    try:
        r = session.get(url, timeout=30)
    except requests.RequestException as exc:
        raise HelperError(f"Couldn't reach YC ({type(exc).__name__}). Check your internet connection and try "
                          "again.") from None
    if r.status_code in (403, 429):
        raise HelperError(f"YC turned helper's request away (HTTP {r.status_code}); helper doesn't get around that. "
                          f"Try again later, or save the job description as text and run `helper resume {url} "
                          "--jd-file <file> --company <C> --role <R>`.")
    if r.status_code != 200:
        raise HelperError(f"YC has no open posting at {url} (HTTP {r.status_code}); it may be closed. If it isn't, "
                          "save the job description as text and use `--jd-file`.")
    p = read_posting(r.text, getattr(r, "url", None) or url)
    # a page that names no company leaves it empty: `--company`, else the list's name, fills it in (hunt.named_job)
    return Job(url=p.url, ats="yc", company=p.company, role_title=p.title, location=p.location or None,
               job_id=p.job_id, description_text=p.description_text, description_html=p.description_html,
               questions=p.questions, source="yc_page", fetched_at=now_iso(), apply_url=p.url)
