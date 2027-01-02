"""Career sites that keep one profile for Vatsal, with one resume for every application there.

Vatsal, 2027-01-01: "everytime a new role comes up and if that is a profile like posting, where older resume is still
there on the portal, u just update the resume and make the resume compatible for all the job roles that use that career
profile". So at a company whose site already holds his profile, the resume is written for the new posting first and for
his other open roles there too. The fill puts it on the profile in place of the old one (SuccessFactors and Oracle do
that themselves); where he applies himself, `helper assist` says to.

"make sure almost all keywords are included (more than 70-75%)": a resume written for one posting named 48% of the
keywords of his other open roles on the same profile, and sometimes none (28 companies, 2027-01-01). About ten more words
bring every role to 75%, and a page usually has room for them.
"""

from __future__ import annotations

import re
import sqlite3
import tempfile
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
from .latex import compile_tex
from .models import Config, Job, StrictModel, TailorOutput
from .render import ResumeContent, SkillsLineContent, render_tex, write_tex
from .runs import read_json, run_dir, write_json
from .validate import Context, Report, RunOptions, in_text, load_context, resume_text

INPUT, OUTPUT = "tailor_input.json", "tailor_output.json"
DAYS = 120  # an application older than this is for a season that has passed
UNSENT_DAYS = 14  # a resume built longer ago and still not sent isn't on its way there
SHARE = 0.75  # of each open role's keywords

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
_FLAG_RE = re.compile(r"(?i)^\s*profile:\s*(?P<refs>[^:]+?)\s*:\s*(?P<why>\S.*)$")
# one printed line of skills, for trying whether the page has room for another
_LINE = SkillsLineContent(label="More", items=["Data Integration", "Data Visualization", "Statistical Analysis",
                                               "Process Improvement", "Technical Writing"])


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
    add: list[dict[str, Any]] = Field(default_factory=list)  # {"term", "kind", "roles", "needed"}, the most useful first
    bullets: list[dict[str, Any]] = Field(default_factory=list)  # {"item", "bullet", "names"}: they name "wording" terms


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
    built: list[Path] = []
    for i, r in enumerate(rows):
        posting = {normalize_url(r["url"]) or "", oracle_job_key(r["url"]), job_id_key(r["job_id"])} - {""}
        if i in itself or posting & seen:  # this posting, or one already counted
            continue
        seen |= posting
        if r["id"] and r["run_id"]:
            built.append(run_dir(paths, r["run_id"]))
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
    add = _to_add(ordered, job.description_text, ctx)  # this posting's own words are on the resume anyway
    return SharedProfile(site=here.name, company=job.company, roles=ordered, add=add, bullets=_earlier_bullets(
        built, [a["term"] for a in add if a["kind"] == "wording"]))


def _asked(role: OpenRole, ctx: Context) -> dict[str, str]:
    """The role's keywords by the name helper knows them under: "Postgres" and "PostgreSQL" are one."""
    terms: dict[str, str] = {}
    for term in role.keywords:
        terms.setdefault((ctx.canonical_of(term) or term).lower(), term)
    return terms


def _missing(asked: dict[str, str], text: str, ctx: Context) -> dict[str, str]:
    named = _canonicals(text, ctx)
    return {key: term for key, term in asked.items() if key not in named and not in_text(term, text)}


def _to_add(roles: list[OpenRole], text: str, ctx: Context, extra: int = 15) -> list[dict[str, Any]]:
    """What to name beyond `text` so that each role has SHARE of its keywords, the most useful first. Each role still short
    votes for its keywords, and the closer it is the more its vote counts: when the page fills up before the list ends, more
    roles are there (after eight terms 70 of his 99 such roles, against 55 by plain votes, 2027-01-01). A skill comes before
    a word like "accuracy". Then the most asked of the other skills."""
    asked = [_asked(role, ctx) for role in roles]
    left = [_missing(terms, text, ctx) for terms in asked]
    terms = {key: term for missing in left for key, term in missing.items()}
    known = {s.lower() for s in (*ctx.skill_canonicals, *ctx.all_tech, *ctx.synonyms.approved_terms())}
    skills = {key for key, term in terms.items() if key in known or term.lower() in known}
    names = {key: {k for k, t in terms.items() if k == key or in_text(t, term)} for key, term in terms.items()}
    wanted = {key: sum(bool(names[key] & missing.keys()) for missing in left) for key in terms}
    out: list[dict[str, Any]] = []
    while True:
        needs = [(m, SHARE * len(of) - (len(of) - len(m))) for m, of in zip(left, asked)]
        short = [(m, 1 / n) for m, n in needs if n > 0]
        pool = [key for key in terms if short or key in skills]
        gain = {key: round(sum(len(names[key] & m.keys()) * vote for m, vote in short or [(m, 1) for m in left]), 6)
                for key in pool}
        best = max(pool, key=lambda key: (gain[key], key in skills), default="")
        if not gain.get(best) or not short and sum(not a["needed"] for a in out) == extra:
            return out
        out.append({"term": terms[best], "kind": "skill" if best in skills else "wording", "roles": wanted[best],
                    "needed": bool(short)})
        for missing in left:
            for key in names[best]:
                missing.pop(key, None)


def _earlier_bullets(folders: list[Path], terms: list[str]) -> list[dict[str, Any]]:
    """Bullets of the resumes his open roles there were built with that name these terms, the fewest that name the most. Each
    was checked against the master list then."""
    found: dict[str, tuple[str, set[str]]] = {}
    for folder in folders:
        data = _json(folder / OUTPUT)
        for item in (*(data.get("experience") or []), *(data.get("projects") or [])):
            for bullet in item.get("bullets") or []:
                names = {t for t in terms if in_text(t, bullet.replace("**", ""))}
                found.setdefault(bullet, (item.get("entry_id") or item.get("project_id") or "", names))
    out: list[dict[str, Any]] = []
    left = set(terms)
    while found:
        bullet, (item_id, names) = max(found.items(), key=lambda x: len(x[1][1] & left))
        if not names & left:
            break
        out.append({"item": item_id, "bullet": bullet, "names": [t for t in terms if t in names]})
        left -= names
    return out


def _canonicals(text: str, ctx: Context) -> set[str]:
    return {m.canonical.lower() for m in ctx.vocab.find(text)}


def rule(shared: SharedProfile) -> str:
    return (f"{RULE} {shared.company} keeps one profile, with one resume, for all of Vatsal's applications there, and this "
            "resume replaces the one on it. Write it for this posting first, with every one of its own keywords that is true. "
            f"Then name at least {SHARE:.0%} of the keywords of each of his other open roles too, in shared_profile.roles. To "
            "make room, drop skills no role asks for and cut bullets to one printed line. "
            "shared_profile.add lists what gets every role there soonest, in that order, and the ones after that are worth "
            "having while the page has room. A 'skill' goes on the skills lines, which may run over several printed lines, or "
            "in a project that used it. A 'wording' term goes where it is true: a practice (data analysis, process "
            "improvement) on a skills line, any other word in a bullet; shared_profile.bullets are bullets of his earlier "
            "resumes there that already name some. Never drop one of this posting's own keywords for another role's. Only when "
            "the page is full, leave a role short with the flag 'profile: #<number>, #<number>: <why>': helper tries the page "
            "with one more line of skills, and refuses the flag while it fits. keyword_audit stays about this posting only.")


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
    """Each open role's keywords on this resume: at least SHARE of them, or a flag that says why not."""
    if shared is None:
        return
    text = resume_text(out, ctx)
    why = {ref.strip().lower(): m.group("why") for flag in out.flags if (m := _FLAG_RE.match(flag))
           for ref in re.split(r"[,\s]+(?:and\s+)?", m.group("refs")) if ref.strip()}
    known = {s.lower() for s in (*ctx.skill_canonicals, *ctx.all_tech, *ctx.synonyms.approved_terms())}
    short: list[OpenRole] = []
    for role in shared.roles:
        asked = _asked(role, ctx)
        if not asked:
            continue
        missing = _missing(asked, text, ctx)
        have, of = len(asked) - len(missing), len(asked)
        row: dict[str, Any] = {"ref": role.ref, "role": role.role_title, "status": role.status, "have": have, "of": of,
                               "missing": list(missing.values())}
        report.shared_profile.append(row)
        if have >= SHARE * of:
            continue
        if role.ref.lower() in why:
            row["why"] = why[role.ref.lower()]
            row["skills"] = [t for key, t in missing.items() if key in known or t.lower() in known]
            continue
        short.append(role)
        report.error("profile", f"{role.ref} {role.role_title}", (
            f"{have} of its {of} keywords are on this resume, which replaces the one {shared.company} keeps for it; at least "
            f"{SHARE:.0%} have to be. Missing: {', '.join(missing.values())}"))
    if short:
        add = ", ".join(f"{a['term']} ({a['roles']})" for a in _to_add(short, text, ctx, extra=0))
        report.warn("profile", "shared_profile", f"the soonest way there, with how many of these roles ask for each: {add}")


def check_page(content: ResumeContent, template: Path, engine: str, report: Report) -> None:
    """A role is left short only because the page is full. So the same resume is tried with one more line of skills, and
    while that still fits on the page, the role's missing skills go there."""
    left = [row for row in report.shared_profile if row.get("why") and row["skills"]]
    if not left:
        return
    longer = content.model_copy(update={"skills_lines": [*content.skills_lines, _LINE]})
    with tempfile.TemporaryDirectory() as folder:
        tried = compile_tex(write_tex(render_tex(longer, template), Path(folder) / "trial.tex"), engine=engine)
    if tried.ok and tried.pages == 1:
        for row in left:
            report.error("profile", f"{row['ref']} {row['role']}", (
                f"{row['have']} of its {row['of']} keywords, and the page still has room for another printed line of skills. "
                f"Name more of these on the skills lines before leaving it short: {', '.join(row['skills'])}"))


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
        share = f"{r['have']} of {r['of']} keywords ({100 * r['have'] // r['of']}%)" if r else "only its title is known"
        out.append(f"  {share}: {role.role_title} ({role.ref}, {role.status.replace('_', ' ')})"
                   + (f"; under {SHARE:.0%}: {r['why']}" if r and r.get("why") else "")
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
