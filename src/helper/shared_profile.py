"""Career sites that keep one profile for Vatsal, with one resume for every application there.

Vatsal, 2027-01-01: "everytime a new role comes up and if that is a profile like posting, where older resume is still
there on the portal, u just update the resume and make the resume compatible for all the job roles that use that career
profile". So at a company whose site already holds his profile, the resume is written for the new posting first and for
his other open roles there too. The fill puts it on the profile in place of the old one (SuccessFactors and Oracle do
that themselves); where he applies himself, `helper assist` says to.

A resume written for one posting named 48% of the keywords of his other open roles on the same profile, and sometimes
none (28 companies, 2027-01-01).
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Any, NamedTuple, Optional
from urllib.parse import urlparse

from pydantic import Field

from .ats import detect_ats, job_id_key, normalize_url, oracle_job_key
from .companies import same_company
from .config import Paths
from .eligibility import CompanyApplication, find_duplicates
from .models import Config, Job, StrictModel, TailorOutput
from .runs import read_json, run_dir, write_json
from .validate import Context, Report, RunOptions, in_text, load_context, resume_text

INPUT, OUTPUT = "tailor_input.json", "tailor_output.json"
DAYS = 120  # an application older than this is for a season that has passed
UNSENT_DAYS = 14  # a resume built longer ago and still not sent isn't on its way there
SHARE = 0.5  # of each open role's keywords

# Workday isn't one of these: each application there carries its own files. UKG saves what an application was given in a
# "Presence", and starts the next one from it.
_KINDS = {"successfactors": "SuccessFactors", "oracle": "Oracle", "icims": "iCIMS", "avature": "Avature",
          "eightfold": "Eightfold", "ibm": "IBM", "ukg": "UKG"}
_OWN_SITES: tuple[tuple[str, re.Pattern[str]], ...] = (  # host and path; he named the first three
    ("Amazon", re.compile(r"(^|\.)amazon\.jobs/")),
    ("Google", re.compile(r"^(www\.)?google\.com/about/careers|^careers\.google\.com/")),
    ("Microsoft", re.compile(r"(^|\.)careers\.microsoft\.com/")),
    ("Apple", re.compile(r"^jobs\.apple\.com/")),
    ("Meta", re.compile(r"(^|\.)metacareers\.com/")),
    ("Siemens", re.compile(r"^jobs\.(sw\.)?siemens\.com/|^siemens\.avature\.net/")),  # Avature under two addresses
    ("Netflix", re.compile(r"^explore\.jobs\.netflix\.net/")),  # Eightfold on its own address
)

_SENT = ("applied", "submitted_unverified", "oa", "phone_screen", "interview")
_STAGE = {"interview": 0, "phone_screen": 1, "oa": 2}  # someone there is reading about him now
_UNSENT = ("drafted", "filled")
_LISTED = ("queued", "applying", "needs_you", "apply_manually", "ready_for_you")
RULE = "One profile, one resume:"
_FLAG_RE = re.compile(r"(?i)^\s*profile:\s*(?P<refs>[^:]+?)\s*:\s*\S")


class Site(NamedTuple):
    name: str
    key: str  # "" when the link doesn't say whose account it is (a shared SuccessFactors host)


class OpenRole(StrictModel):
    ref: str  # "#2527", or the run's id while its resume isn't built
    role_title: str
    status: str
    applied: Optional[str] = None
    keywords: list[str] = Field(default_factory=list)  # what its posting asks for and the master list has
    graduation: Optional[str] = None  # the date its own resume gave, when this one gives another


class SharedProfile(StrictModel):
    site: str
    company: str
    roles: list[OpenRole]
    most_asked: list[dict[str, Any]]  # {"term", "roles"}: skills this posting doesn't name, by how many roles do


def site_of(url: Optional[str], ats: Optional[str] = None) -> Optional[Site]:
    """The career site a posting's application goes to, when it keeps one resume on his profile there."""
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    for name, pattern in _OWN_SITES:
        if pattern.search(f"{host}{parsed.path or '/'}"):
            return Site(name, name.lower())
    kind = detect_ats(url)
    kind = ats if kind == "unknown" and ats else kind  # a company's own address that applies on SuccessFactors
    if kind not in _KINDS:
        return None
    if kind == "successfactors":
        from .adapters.successfactors import is_sf_host, parse_ref

        ref = parse_ref(url or "")
        who = (ref.company if ref else "") or ("" if is_sf_host(url or "") else host)
        return Site(_KINDS[kind], f"{kind}:{who.lower()}" if who else "")
    if kind == "ukg":  # recruiting.ultipro.com/<company code>/JobBoard/...: one address for every company
        code = parsed.path.strip("/").split("/")[0].lower()
        return Site(_KINDS[kind], f"{kind}:{code}" if code else "")
    if kind == "icims":  # careers-, uscareers-, interns-cotiviti.icims.com are one customer's
        host = host.split(".")[0].partition("-")[2] or host
    return Site(_KINDS[kind], kind if kind == "ibm" else f"{kind}:{host}")


def _site(job: Job) -> Optional[Site]:
    return site_of(job.url, job.ats) or site_of(job.apply_url, job.ats)


def _host(url: Optional[str]) -> str:
    return (urlparse(url or "").hostname or "").lower()


def _domain(host: str) -> str:
    return ".".join(host.split(".")[-2:])


def _on_profile(job: Job, here: Site, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows on one account: the same address, or the same company under another one (BMW on SuccessFactors:
    jobs.bmwgroup.com and company=bmwag). An Oracle address is the company's own, so there only the address counts."""
    def company(r: dict[str, Any]) -> bool:
        return same_company(job.company, r["company"] or "")

    sites = [site_of(r["url"], r["ats"]) for r in rows]
    known = [s is not None and s.name == here.name and bool(here.key and s.key == here.key or here.name != "Oracle" and company(r))
             for r, s in zip(rows, sites)]
    # and the company's own career page, logged before helper knew what it applies on: three of State of Indiana's seven
    # say "successfactors" and the rest "generic"; Sephora's are on join.sephora.com and jobs.sephora.com
    hosts = {_host(u) for u in (job.url, job.apply_url, *(r["url"] for r, k in zip(rows, known) if k))} - {""}
    domains = {_domain(h) for h in hosts}
    return [r for r, s, k in zip(rows, sites, known) if k or s is None and (h := _host(r["url"]))
            and (h in hosts or _domain(h) in domains and company(r))]


def _json(path: Path) -> dict[str, Any]:
    try:
        data = read_json(path)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _keywords(paths: Paths, run_id: Optional[str]) -> list[str]:
    """A role's keywords that are true of him: the ones its own resume named, else the technologies its posting names
    that the master list has. Empty for a posting helper never read (one he applied to himself)."""
    if not run_id:
        return []
    folder = run_dir(paths, run_id)
    audit = _json(folder / OUTPUT).get("keyword_audit") or {}
    terms = [*(audit.get("matched") or []), *(audit.get("skills_only") or [])]
    if not terms:
        terms = [(t.get("spellings") or [t.get("canonical")])[0] for t in _json(folder / "keywords.json").get("tech") or []
                 if t.get("status") != "not_in_master"]
    seen: dict[str, str] = {}
    for term in terms:
        seen.setdefault(str(term).strip().lower(), str(term).strip())
    return [t for t in seen.values() if t]


def _rows(paths: Paths, cfg: Config, today: date) -> list[dict[str, Any]]:
    """His open applications, and the ones on the list whose resume is built or being written, newest first."""
    db = paths.db(cfg)
    if not db.is_file():
        return []
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        try:
            found = [dict(r) for r in conn.execute(
                "SELECT a.id, a.company, a.role_title, a.status, a.job_url AS url, a.ats, a.job_id, a.location, a.run_id, "
                "COALESCE(a.date_applied, substr(a.created_at, 1, 10)) AS day, p.status AS listed FROM applications a "
                "LEFT JOIN postings p ON p.run_id = a.run_id AND a.run_id IS NOT NULL")]
            found += [dict(r) for r in conn.execute(
                "SELECT NULL AS id, company, title AS role_title, 'writing' AS status, url, ats, job_id, location, run_id, "
                "substr(updated_at, 1, 10) AS day, status AS listed FROM postings WHERE run_id IS NOT NULL AND "
                "run_id NOT IN (SELECT run_id FROM applications WHERE run_id IS NOT NULL)")]
        except sqlite3.OperationalError:
            return []
    sent, unsent = (str(today - timedelta(days=n)) for n in (DAYS, UNSENT_DAYS))
    rows = [r for r in found if (r["status"] in _SENT and (r["day"] or "") >= sent)
            or (r["status"] in (*_UNSENT, "writing") and r["listed"] in _LISTED and (r["day"] or "") >= unsent)]
    return sorted(rows, key=lambda r: (r["day"] or "", r["id"] or 0), reverse=True)


def find(paths: Paths, cfg: Config, job: Job, run_id: str, ctx: Context,
         today: Optional[date] = None) -> Optional[SharedProfile]:
    """His other open roles on the profile this posting's application uses. None when there are none, or when the site
    keeps each application's own files."""
    here = _site(job)
    if here is None or not cfg.shared_profile_resume:
        return None
    rows = [r for r in _on_profile(job, here, _rows(paths, cfg, today or date.today())) if r["run_id"] != run_id]
    itself = {d.application.id for d in find_duplicates(job.url, job.company, job.role_title, [CompanyApplication(
        id=i, company=r["company"] or "", role_title=r["role_title"] or "", status=r["status"], job_url=r["url"],
        job_id=r["job_id"], ats=r["ats"], location=r["location"]) for i, r in enumerate(rows)],
        job.location, job.description_text) if d.kind == "exact"}
    seen: set[str] = set()
    roles: list[tuple[int, OpenRole]] = []
    for i, r in enumerate(rows):
        posting = {normalize_url(r["url"]) or "", oracle_job_key(r["url"]), job_id_key(r["job_id"])} - {""}
        if i in itself or posting & seen:  # this posting, or one already counted
            continue
        seen |= posting
        unsent = r["status"] not in _SENT
        grad = ((_json(run_dir(paths, r["run_id"]) / "state.json").get("options") or {}).get("run") or {}).get("grad_date") \
            if r["run_id"] else None
        roles.append((_STAGE.get(r["status"], 3), OpenRole(
            ref=f"#{r['id']}" if r["id"] else r["run_id"], role_title=r["role_title"] or "?",
            status="not sent yet" if unsent else r["status"], applied=None if unsent else r["day"],
            keywords=_keywords(paths, r["run_id"]), graduation=grad if grad and grad != ctx.run.grad_date else None)))
    if not roles:
        return None
    ordered = [role for _, role in sorted(roles, key=lambda x: x[0])]  # a stable sort: newest first within a stage
    return SharedProfile(site=here.name, company=job.company, roles=ordered,
                         most_asked=_most_asked(ordered, job.description_text, ctx))


def _most_asked(roles: list[OpenRole], posting: str, ctx: Context) -> list[dict[str, Any]]:
    """Skills for the lines: what the other roles ask for and this posting doesn't name, the most asked first. Real skills
    only: "customers" and "accuracy" are keywords of a posting too, and belong in a bullet."""
    named = _canonicals(posting, ctx)
    skills = {s.lower() for s in (*ctx.skill_canonicals, *ctx.all_tech, *ctx.synonyms.approved_terms())}
    count: Counter[str] = Counter()
    shown: dict[str, str] = {}
    for role in roles:
        keys = {key: t for t in role.keywords for key in [(ctx.canonical_of(t) or t).lower()]
                if key in skills or t.lower() in skills}
        count.update(list(keys))
        for key, term in keys.items():
            shown.setdefault(key, term)
    return [{"term": shown[key], "roles": n} for key, n in count.most_common()
            if not in_text(shown[key], posting) and key not in named][:40]


def _canonicals(text: str, ctx: Context) -> set[str]:
    return {m.canonical.lower() for m in ctx.vocab.find(text)}


def rule(shared: SharedProfile) -> str:
    return (f"{RULE} {shared.company} keeps one profile, with one resume, for all of Vatsal's applications there, and this "
            "resume replaces the one on it. Write it for this posting first, then so that it also fits his other open "
            "roles, in shared_profile.roles: choose projects, bullets and skills that name what they ask for too, "
            "shared_profile.most_asked first. Never drop one of this posting's own keywords for another role's. At least "
            "half of each role's keywords must be on the resume; for the ones one page can't fit, add the flag "
            "'profile: #<number>, #<number>: <why>'. keyword_audit stays about this posting only.")


def put(data: dict[str, Any], shared: Optional[SharedProfile]) -> dict[str, Any]:
    """tailor_input.json with the open roles and their rule, or without them."""
    data["rules"] = [r for r in data.get("rules") or [] if not r.startswith(RULE)] + ([rule(shared)] if shared else [])
    data.pop("shared_profile", None)
    if shared:
        data["shared_profile"] = shared.model_dump()
    return data


def refresh(paths: Paths, cfg: Config, run_id: str) -> list[str]:
    """Several new postings at one company: each handoff lists the others, also the ones started after it. Only handoffs
    nobody has answered yet change. Returns the runs whose file changed."""
    def waiting(rid: str) -> Optional[Job]:
        folder = run_dir(paths, rid)
        if not (folder / INPUT).is_file() or (folder / OUTPUT).is_file():
            return None
        return Job.model_validate(read_json(folder / "job.json"))

    job = Job.model_validate(read_json(run_dir(paths, run_id) / "job.json"))
    here = _site(job)
    if here is None or not cfg.shared_profile_resume:
        return []
    others = [r["run_id"] for r in _on_profile(job, here, _rows(paths, cfg, date.today()))
              if r["status"] == "writing" and r["run_id"] != run_id]
    changed: list[str] = []
    for rid in [run_id, *others]:
        its_job = waiting(rid)
        if its_job is None:
            continue
        path = run_dir(paths, rid) / INPUT
        data = read_json(path)
        before = data.get("shared_profile")
        ctx = load_context(paths, cfg, RunOptions.model_validate(data["run"]))
        shared = find(paths, cfg, its_job, rid, ctx)
        if (shared.model_dump() if shared else None) != before:
            write_json(path, put(data, shared))
            changed.append(rid)
    return changed


def load(folder: Path) -> Optional[SharedProfile]:
    """What the run's handoff asked for: the check uses the same roles Claude was given."""
    block = _json(folder / INPUT).get("shared_profile")
    return SharedProfile.model_validate(block) if block else None


def check(out: TailorOutput, ctx: Context, shared: Optional[SharedProfile], report: Report) -> None:
    """Each open role's keywords on this resume: at least half, or a flag that says why not."""
    if shared is None:
        return
    text = resume_text(out, ctx)
    named = _canonicals(text, ctx)
    excused = {ref.strip().lower() for flag in out.flags if (m := _FLAG_RE.match(flag))
               for ref in re.split(r"[,\s]+(?:and\s+)?", m.group("refs")) if ref.strip()}
    for role in shared.roles:
        if not role.keywords:
            continue
        missing = [t for t in role.keywords if not (in_text(t, text) or (ctx.canonical_of(t) or "").lower() in named)]
        have, of = len(role.keywords) - len(missing), len(role.keywords)
        report.shared_profile.append({"ref": role.ref, "role": role.role_title, "status": role.status, "have": have, "of": of})
        if have < SHARE * of and role.ref.lower() not in excused:
            report.error("profile", f"{role.ref} {role.role_title}", (
                f"{have} of its {of} keywords are on this resume, which replaces the one {shared.company} keeps for it. "
                f"Name more of them ({', '.join(missing[:12])}), or flag 'profile: {role.ref}: <why>'"))


def lines(shared: Optional[SharedProfile], report: Report, grad_date: str) -> list[str]:
    """For the message when the resume is built: how well it fits the other roles on the profile."""
    if shared is None:
        return []
    fit = {r["ref"]: r for r in report.shared_profile}
    n = len(shared.roles)
    out = [f"One profile: {shared.company} keeps one resume for all your applications there ({shared.site}), so this one is "
           f"also written for your {n} other open role{'s' if n != 1 else ''}:"]
    for role in shared.roles:
        r = fit.get(role.ref)
        share = f"{r['have']} of {r['of']} keywords" if r else "only its title is known"
        out.append(f"  {share}: {role.role_title} ({role.ref}, {role.status.replace('_', ' ')})"
                   + (f"; its own resume said {role.graduation}, this one says {grad_date}" if role.graduation else ""))
    return out


def sheet_line(result: dict[str, Any]) -> str:
    """For `helper assist`: he puts the file on his profile himself."""
    shared = result.get("shared_profile") or {}
    n = len(shared.get("roles") or [])
    if not n:
        return ""
    return (f"{shared.get('company')}'s site keeps your profile, so your last resume may still be on it: replace it with "
            f"this one (also written for your {n} other open role{'s' if n != 1 else ''} there)")
