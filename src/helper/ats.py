"""Which applicant tracking system a posting URL belongs to (spec 9 step 2)."""

from __future__ import annotations

import re
from typing import Optional
from urllib.parse import parse_qsl, unquote, urlparse

_HOSTS: list[tuple[str, str]] = [
    ("greenhouse", r"(^|\.)greenhouse\.io$"),
    ("lever", r"(^|\.)lever\.co$"),
    ("ashby", r"(^|\.)ashbyhq\.com$"),
    ("workday", r"(^|\.)myworkdayjobs\.com$|(^|\.)myworkdaysite\.com$|(^|\.)workday\.com$"),
    ("icims", r"(^|\.)icims\.com$"),
    ("smartrecruiters", r"(^|\.)smartrecruiters\.com$"),
    ("taleo", r"(^|\.)taleo\.net$"),
    # SAP's own career site runs on SuccessFactors (its iXp internships, 2026-11-23)
    # SAP NS2's SuccessFactors cloud too (Entergy, 2026-12-21: career-hcm20.ns2cloud.com)
    ("successfactors", r"(^|\.)successfactors\.(com|eu)$|(^|\.)sapsf\.com$|^(careers|jobs)\.sap\.com$"
                       r"|^career[\w-]*\.ns2cloud\.com$"),
    ("workable", r"(^|\.)workable\.com$"),
    ("dover", r"(^|\.)dover\.(io|com)$"),
    ("rippling", r"(^|\.)rippling\.com$"),
    ("jazzhr", r"(^|\.)applytojob\.com$"),
    ("ukg", r"(^|\.)ultipro\.com$|(^|\.)ukg\.net$"),
    ("adp", r"(^|\.)workforcenow\.adp\.com$|^myjobs\.adp\.com$"),
    ("bamboohr", r"(^|\.)bamboohr\.com$"),
    ("clearcompany", r"(^|\.)clearcompany\.com$"),
    ("cornerstone", r"(^|\.)csod\.com$"),
    ("dayforce", r"(^|\.)dayforcehcm\.com$"),
    ("jobvite", r"(^|\.)jobvite\.com$"),
    # IBM's own careers site (an Avature form): its dropdown searches never answer helper's window, so Vatsal applies
    # (2026-12-26: "put all IBM openings in helper assist"). Before Avature, which would claim ibmglobal.avature.net
    ("ibm", r"^careers\.ibm\.com$|(^|\.)ibmglobal\.avature\.net$"),
    ("avature", r"(^|\.)avature\.net$"),
    ("oracle", r"(^|\.)oraclecloud\.com$"),
    ("eightfold", r"(^|\.)eightfold\.ai$"),
    ("linkedin", r"(^|\.)linkedin\.com$"),
    ("handshake", r"(^|\.)joinhandshake\.com$"),
    # YC's Work at a Startup and Wellfound: helper reads their postings for a resume and never signs in or fills there
    # (Vatsal, 2026-12-29: "do steps 1 and 2 for now, skip the platform filling")
    ("yc", r"(^|\.)ycombinator\.com$|(^|\.)workatastartup\.com$"),
    ("wellfound", r"(^|\.)wellfound\.com$|(^|\.)angel\.co$"),
]


def detect_ats(url: Optional[str]) -> str:
    if not url:
        return "unknown"
    host = (urlparse(url).hostname or "").lower()
    for name, pattern in _HOSTS:
        if re.search(pattern, host):
            return name
    if re.match(r"(?i)/hcmUI/CandidateExperience/", urlparse(url).path or ""):
        return "oracle"  # Oracle Candidate Experience on a company's own domain (Dell, 2026-11-23)
    if re.search(r"(?i)(^|&)ats=successfactors(&|$)", urlparse(url).query or ""):
        return "successfactors"  # a company career site Simplify tags as applying on SuccessFactors (Hyundai, 2026-12-03)
    return "unknown"


# Job ids by ATS, read from the posting URL (spec 9 step 1: the duplicate check uses them).
_JOB_ID_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("greenhouse", re.compile(r"/jobs/(\d+)")),
    ("greenhouse", re.compile(r"[?&](?:token|gh_jid)=(\d+)")),
    ("lever", re.compile(r"lever\.co/[^/]+/([0-9a-f-]{36})", re.I)),
    ("ashby", re.compile(r"ashbyhq\.com/[^/]+/([0-9a-f-]{36})", re.I)),
    # a 1 or 2 digit repost suffix is dropped, never the id's own part ("_R-26-21766", 2026-12-02; see find.workday_req)
    ("workday", re.compile(r"/job/(?:[^/]+/)*[^/]*?_([A-Za-z]*-?\d[\w-]*?)(?:-\d{1,2})?(?:/|$|\?)")),
    ("smartrecruiters", re.compile(r"smartrecruiters\.com/[^/]+/(\d{6,})")),
    # apply.workable.com/j/164E81E772 and apply.workable.com/evolv-technology/j/164E81E772/apply are one job (Evolv,
    # 2026-12-23: the short link came back as a new posting)
    ("workable", re.compile(r"workable\.com/(?:[^/]+/)?j/([A-Za-z0-9]{6,12})(?:/|$|\?)")),
    ("dover", re.compile(r"/apply/[^/?#]+/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", re.I)),
    # Avature names one job by JobDetail/<n> (or JobDetail/<slug>/<n>) and by ApplicationMethods?jobId=<n>: University
    # of Phoenix's 26122 came back under the second form after he'd applied through the first (2026-12-23)
    ("avature", re.compile(r"(?i)(?:/JobDetail/(?:[^/?#]+/)?|[?&](?:jobId|folderId)=)(\d+)\b")),
    ("icims", re.compile(r"/jobs/(\d+)/")),
    # ADP names a job by jobId=<n> (Workforce Now) or reqId=<n> (MyJobs): iA's Nov 20 postings came back as new when
    # their links gained requisitionId=<the same n> (2026-12-25)
    ("adp", re.compile(r"(?i)[?&](?:jobId|reqId)=([\w-]+)")),
    # Cornerstone numbers requisitions per company site, so the id keeps the site: Chartway's 2372 came back as
    # .../requisition/2372/application after he'd applied at .../home/requisition/2372 (2026-12-26)
    ("cornerstone", re.compile(r"(?i)//([\w-]+)\.csod\.com/ux/ats/careersite/\d+/(?:home/)?requisition/(\d+)")),
    # Dayforce numbers postings per company, whatever the language or board in the link:
    # jobs.dayforcehcm.com/en-US/shamrocktc/CANDIDATEPORTAL/jobs/4664
    ("dayforce", re.compile(r"(?i)dayforcehcm\.com/(?:[a-z]{2}-[a-z]{2}/)?([\w-]+)/[\w-]+/jobs/(\d+)")),
    # Work at a Startup's /jobs/<n> is YC's own posting number (the job id helper stores for a YC posting); a
    # ycombinator.com link names the posting by a short code instead, so it's compared by its link
    ("yc", re.compile(r"workatastartup\.com/jobs/(\d+)")),
    # one Handshake posting under its own page, the search's address and a school's host
    ("handshake", re.compile(r"(?i)joinhandshake\.com/(?:stu/|public/)?(?:jobs|job-search|postings)/(\d+)(?:[/?#]|$)")),
    # wellfound.com/jobs/<n>-<title> and wellfound.com/company/<slug>/jobs/<n>-<title> are one posting
    ("wellfound", re.compile(r"(?:wellfound\.com|angel\.co)/(?:company/[^/]+/)?jobs/(\d+)")),
]


def job_id_from_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    ats = detect_ats(url)
    for name, pattern in _JOB_ID_PATTERNS:
        if name == ats or (name == "greenhouse" and "gh_jid=" in url):
            m = pattern.search(url)
            if m:
                return "-".join(g for g in m.groups() if g).lower()
    return None


# Oracle numbers a job per tenant, and the tenant's career sites share the numbers: INL's job 2517, applied to under
# .../sites/intern/job/2517 (2026-12-22), came back as .../sites/pro/job/2517 and was built again (2026-12-30). The
# number alone isn't an id: another tenant's 2517 is another company's job, so the key keeps the host
_ORACLE_JOB_RE = re.compile(r"(?i)/hcmUI/CandidateExperience/(?:[^/?#]+/)*?job/(\d+)(?:[/?#]|$)")
# Amazon, Google and Microsoft number their own postings, and a link may carry the title after the number or not:
# amazon.jobs/en/jobs/10508336 and .../10508336/software-development-engineer. Compared as links those are two postings,
# so the search would have listed 16 jobs again that Vatsal had applied to himself (2027-01-02)
_OWN_SITE_JOBS = (
    ("amazon", re.compile(r"(^|\.)amazon\.jobs$|^atoz\.amazon$"), re.compile(r"(?i)/jobs/(?:job/)?(\d{6,})(?:/|$)")),
    ("google", re.compile(r"(^|\.)google\.com$"), re.compile(r"(?i)/jobs/results/(\d{10,})")),
    ("microsoft", re.compile(r"(^|\.)careers\.microsoft\.com$"), re.compile(r"(?i)/job/(\d{6,})(?:/|$)")),
)


def site_job_key(url: Optional[str]) -> str:
    """One name for a job on its company's own site, whatever the link around its number: "oracle:<host>#<number>" for
    an Oracle Candidate Experience link, "amazon#<number>" and the like for a company with its own site, else ""."""
    parsed = urlparse(url or "")
    host, path = (parsed.hostname or "").lower(), parsed.path or ""
    m = _ORACLE_JOB_RE.search(path)
    if host and m:
        return f"oracle:{host}#{m.group(1)}"
    for name, site, job in _OWN_SITE_JOBS:
        if site.search(host) and (m := job.search(path)):
            return f"{name}#{m.group(1)}"
    return ""


# ADP gives one job two numbers: its item id, and the shorter one its career page's links carry. ASTM's Data Analyst
# internship, built that morning as 9202099531856_92, came back from another list as 674120 (2027-01-01); the Milwaukee
# Bucks' two and Illinois Housing's did the same in December
_ADP_ITEM_RE = re.compile(r"^\d{10,}_\d+$")


def adp_job(url: Optional[str]) -> Optional[tuple[str, str]]:
    """(client id, job number) for a posting on workforcenow.adp.com, else None."""
    parsed = urlparse(url or "")
    if (parsed.hostname or "").lower() != "workforcenow.adp.com":
        return None
    query = {k.lower(): v for k, v in parse_qsl(parsed.query)}
    job = query.get("jobid") or query.get("requisitionid") or ""
    return (query.get("cid", ""), job.lower()) if job else None


def adp_other_number(a: Optional[str], b: Optional[str]) -> bool:
    """Whether two ADP job numbers are of its two kinds, so that they can differ and still name one job."""
    return bool(a and b) and bool(_ADP_ITEM_RE.match(a or "")) != bool(_ADP_ITEM_RE.match(b or ""))


# The posting's own labelled id in its text: "Req ID: 531443" on jobs.sw.siemens.com, whose links carry a GUID, and
# "Job ID\n531443" on siemens.avature.net/.../JobDetail/531443. One Siemens job on its two sites read as two postings,
# and three were built again five days after he'd applied (2026-12-25)
_TEXT_JOB_ID_RE = re.compile(r"(?im)\b(?:job|req(?:uisition)?)\.?[ \t]*(?:id|#|number|no\.?)[ \t]*[:#]?[ \t]*\n?[ \t]*"
                             r"([A-Za-z]{0,6}[-_]?\d[\w-]{3,})")


def text_job_id(text: Optional[str], min_length: int = 5) -> Optional[str]:
    """The first labelled job or requisition id in a posting's text, lowercased; short ones ("Requisition ID: 2082")
    are too likely to match another company's posting to be kept as an id."""
    m = _TEXT_JOB_ID_RE.search(text or "")
    if not m or len(m.group(1)) < min_length:
        return None
    return m.group(1).lower()


def job_id_key(job_id: Optional[str]) -> str:
    """A job id in one form for comparing: Workday's API gives "REQ_84731" and "R7599" where the link reads "84731"
    and "r7599", so Signet's Developer Intern came back as new after he applied (2026-12-23). Case, separators and a
    leading "REQ" don't count."""
    key = re.sub(r"[^a-z0-9]", "", (job_id or "").lower())
    return re.sub(r"^req(?=\d)", "", key)


# Taleo's jobdetail.ftl?job=54700 and classic SuccessFactors' career?company=teleflex&career_job_req_id=14912 name the job
# only in the query: without these keys every posting on one site read as one link (Chicago Transit's four, 2026-12-20).
# UKG's OpportunityDetail?opportunityId=<uuid> too: CoServ's Business Systems Analyst read as its Software Engineering
# posting (2026-12-23). And Avature's ApplicationMethods?folderId=<n>: once one Siemens posting was sent, the others read
# as already applied (2026-12-23). And Kronos's ta/<company number>.careers?ShowJob=<n> (2027-01-01)
_ID_QUERY_KEYS = {"token", "gh_jid", "jobid", "job_id", "jid", "id", "req", "reqid", "requisitionid", "job",
                  "career_job_req_id", "company", "opportunityid", "folderid", "showjob"}
# These name the job only when the path doesn't: Point72's CSJobDetail?jobCode=CSS-0011537 (15 jobs on one page address),
# Taleo Business Edition's requisition.jsp?org=MGE&rid=2158 (every employer on phf01 shares it), Eightfold's
# careers/job?pid=, a company page's ?ashby_jid=, Indeed's viewjob?jk= and PageUp's lJobID. With one of its jobs known,
# each of these pages hid all its others from the search (2027-01-01). On a link whose path has its own job number they
# can be anything, a partner's id say, so there they don't count
_BARE_PATH_ID_KEYS = {"jobcode", "ashby_jid", "pid", "jk", "rid", "org", "ljobid"}
_PATH_JOB_RE = re.compile(r"(?i)\d{5,}|[0-9a-f]{8}-[0-9a-f]{4}-")
# RippleHire's candidate/?token=...#detail/job/56559 and JobDiva's portal/?a=...#/jobs/32957599: the job is in the fragment
_FRAGMENT_JOB_RE = re.compile(r"(?i)(?:^|/)jobs?/(\d{4,})(?:/|$)")


def normalize_url(url: Optional[str]) -> Optional[str]:
    """Host, path and the parts that name the job (query keys, a fragment's job number) only: no scheme, www, tracking
    query, trailing slash, or apply/application suffix."""
    if not url:
        return None
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower().removeprefix("www.")
    # "%2C" and "," are one link: careers.yazaki.com/job/Canton-Intern%2C-Software-... came back as new (2026-12-26)
    path = re.sub(r"/(?:apply|application)(?:/(?:applyManually|autofillWithResume|useMyLastApplication))?/?$", "",
                  unquote(parsed.path).rstrip("/"), flags=re.I)
    names_job = bool(_PATH_JOB_RE.search(path))
    wanted = _ID_QUERY_KEYS if names_job else _ID_QUERY_KEYS | _BARE_PATH_ID_KEYS
    keep: list[str] = []
    for key, value in sorted((k.lower(), v) for k, v in parse_qsl(parsed.query) if k.lower() in wanted):
        if not any(k.endswith(f"={value}") for k in keep):  # ADP's jobId=<n>&requisitionId=<n> names one job twice
            keep.append(f"{key}={value}")
    if not names_job and (m := _FRAGMENT_JOB_RE.search(parsed.fragment)):
        keep.append(f"#job={m.group(1)}")
    return (f"{host}{path}".lower() + (f"?{'&'.join(keep)}" if keep else "")) or None


_TRACKING_KEYS = re.compile(r"^(?:fbclid|gclid|dclid|msclkid|mc_cid|mc_eid|igshid|ref|referrer|source|gh_src|lever-source"
                            r"|lever-origin|jr_id|utm_[a-z]+)$", re.I)


# A Work at a Startup or Wellfound posting link, by its path (Vatsal, 2026-12-29)
_STARTUP_POSTING = (
    (re.compile(r"(?i)(^|\.)ycombinator\.com$"), re.compile(r"^/companies/([\w.-]+)/jobs/([A-Za-z0-9]+-[^/?#]*|[A-Za-z0-9]+)"),
     "www.ycombinator.com"),
    (re.compile(r"(?i)(^|\.)workatastartup\.com$"), re.compile(r"^/jobs/(\d+)"), "www.workatastartup.com"),
    # wellfound.com/company/<slug>/jobs/<n>-<title> is kept as wellfound.com/jobs/<n>-<title>, the same posting
    (re.compile(r"(?i)(^|\.)(wellfound\.com|angel\.co)$"), re.compile(r"^/(?:company/[\w.-]+/)?(jobs/\d+[^/?#]*)"),
     "wellfound.com"),
)


def startup_posting(url: Optional[str]) -> Optional[str]:
    """One link per YC or Wellfound posting: https, the site's own host, the posting's path, and no query, fragment,
    trailing slash or /apply. None for any other link."""
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    for host_re, path_re, canonical in _STARTUP_POSTING:
        if host_re.search(host) and (m := path_re.match(parsed.path)):
            path = "/" + m.group(1) if canonical == "wellfound.com" else m.group(0)
            return f"https://{canonical}{path}"
    return None


_HANDSHAKE_JOB_RE = re.compile(r"(?i)^https?://(?:[\w-]+\.)*joinhandshake\.com/(?:stu/|public/)?(?:jobs|job-search|postings)/(\d+)"
                               r"(?:[/?#]|$)")


def clean_url(url: str) -> str:
    """The posting link without tracking parameters (fbclid, utm_*, gh_src...), so it is what gets stored."""
    from urllib.parse import urlencode, urlunparse

    if (startup := startup_posting(url)) is not None:  # their links carry only tracking in the query
        return startup
    if (number := _HANDSHAKE_JOB_RE.search(url.strip())) is not None:  # /stu/jobs, /job-search/<n>?..., a school's own host
        return f"https://app.joinhandshake.com/jobs/{number.group(1)}"
    parsed = urlparse(url.strip())
    query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if not _TRACKING_KEYS.match(k)]
    return urlunparse(parsed._replace(query=urlencode(query), fragment=""))
