"""One profile, one resume (Vatsal, 2027-01-01): where a career site keeps his resume for every application, a new posting's
resume is written for his other open roles there too. Companies, people and links here are made up."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional

import pytest
from typer.testing import CliRunner

from helper import shared_profile as sp
from helper.assist import assist
from helper.cli import app
from helper.config import Paths, load_config, load_yaml
from helper.convert import run_convert
from helper.errors import EXIT_WAITING_FOR_CLAUDE
from helper.latex import find_binary
from helper.models import Job, Profile, TailorOutput
from helper.render import build_content
from helper.tracker import queue
from helper.tracker.commands import open_db
from helper.tracker.repo import insert
from helper.validate import Report, RunOptions, load_context

FIXTURES = Path(__file__).resolve().parent / "fixtures"
JD = FIXTURES / "jd_backend_intern.txt"
COMPANY = "Northwind Labs"
OWN = "https://jobs.northwindlabs.com/job/Seattle-Role/{}/"
SF = OWN + "?ats=successfactors"
DIRECT = "https://career4.successfactors.com/career?company=northwindl&career_job_req_id={}"
ORACLE = "https://{}.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/{}"
RUN = RunOptions(grad_date="May 2027", projects_per_resume=5, bullets_per_item=2)
runner = CliRunner()
needs_tex = pytest.mark.skipif(find_binary("pdflatex") is None, reason="needs pdflatex")


@pytest.fixture
def ready(repo: Path, sample_profile_text: str) -> Path:
    (repo / "data" / "profile.yaml").write_text(sample_profile_text, encoding="utf-8")
    run_convert(Paths(repo), load_config(Paths(repo)))
    return repo


def role(root: Path, title: str, url: Optional[str], keywords: list[str], *, status: str = "applied", days: int = 10,
         company: str = COMPANY, ats: Optional[str] = None, listed: Optional[str] = None, grad: str = "May 2027",
         built: bool = True, bullets: tuple[str, ...] = ()) -> str:
    """An application on the tracker, with the run its resume came from. Returns its "#<number>"."""
    paths = Paths(root)
    day = str(date.today() - timedelta(days=days))
    run = f"old-{title.lower().replace(' ', '-')}" if built else None
    if run:
        folder = paths.runs / run
        folder.mkdir(parents=True)
        (folder / "tailor_output.json").write_text(json.dumps(
            {"keyword_audit": {"matched": keywords, "skills_only": [], "gaps": ["Scala"]},
             "projects": [{"project_id": "pnwer", "bullets": list(bullets)}]}), encoding="utf-8")
        (folder / "state.json").write_text(json.dumps({"options": {"run": {"grad_date": grad}}}), encoding="utf-8")
    conn = open_db(paths, load_config(paths))
    try:
        fields: dict[str, Any] = {"ats": ats} if ats else {}
        number = insert(conn, status=status, company=company, role_title=title, job_url=url, run_id=run, source="helper",
                        created_at=f"{day}T09:00:00", date_applied=day if status not in ("drafted", "filled") else None, **fields)
        if listed:
            queue.add(conn, url=url or "", company=company, title=title, ats=ats, status=listed)
            queue.link_run(conn, url or "", run, number)
        conn.commit()
    finally:
        conn.close()
    return f"#{number}"


def start(root: Path, url: str, company: str = COMPANY, title: str = "Backend SWE Intern") -> Path:
    before = set((root / "runs").iterdir()) if (root / "runs").is_dir() else set()
    result = runner.invoke(app, ["resume", url, "--jd-file", str(JD), "--company", company, "--role", title])
    assert result.exit_code == EXIT_WAITING_FOR_CLAUDE, result.output
    (folder,) = set((root / "runs").iterdir()) - before
    return folder


def handoff(folder: Path) -> dict[str, Any]:
    return json.loads((folder / "tailor_input.json").read_text(encoding="utf-8"))


def resume_for(folder: Path) -> dict[str, Any]:
    """The sample resume, with the graduation date the run chose."""
    data = json.loads((FIXTURES / "tailor_output_northwind.json").read_text(encoding="utf-8"))
    return {**data, "grad_date": handoff(folder)["run"]["grad_date"]}


# --------------------------------------------------------------------------- which sites keep one


@pytest.mark.parametrize(("url", "ats", "expected"), [
    (SF.format(1), None, ("SuccessFactors", "successfactors:jobs.northwindlabs.com")),
    (OWN.format(1), "successfactors", ("SuccessFactors", "successfactors:jobs.northwindlabs.com")),
    (DIRECT.format(1), None, ("SuccessFactors", "successfactors:northwindl")),
    ("https://career4.successfactors.com/sfcareer/jobreqcareer?jobId=1", None, ("SuccessFactors", "")),
    (ORACLE.format("eabc", 1), None, ("Oracle", "oracle:eabc.fa.us2.oraclecloud.com")),
    ("https://careers-northwind.icims.com/jobs/1/x/job", None, ("iCIMS", "icims:northwind")),
    ("https://interns-northwind.icims.com/jobs/2/x/job", None, ("iCIMS", "icims:northwind")),
    ("https://northwind.avature.net/careers/JobDetail/1", None, ("Avature", "avature:northwind.avature.net")),
    ("https://northwind.eightfold.ai/careers/job/1", None, ("Eightfold", "eightfold:northwind.eightfold.ai")),
    ("https://recruiting.ultipro.com/NOR1000NWL/JobBoard/x/OpportunityDetail?opportunityId=1", None, ("UKG", "ukg:nor1000nwl")),
    ("https://careers.ibm.com/careers/JobDetail?jobId=1", None, ("IBM", "ibm")),
    ("https://jobs.siemens.com/careers/job/1", None, ("Siemens", "siemens")),
    ("https://siemens.avature.net/careers/JobDetail/1", None, ("Siemens", "siemens")),
    ("https://www.amazon.jobs/en/jobs/1/software", "generic", ("Amazon", "amazon")),
    ("https://www.google.com/about/careers/applications/jobs/results/1-x", None, ("Google", "google")),
    ("https://apply.careers.microsoft.com/careers/job/1", None, ("Microsoft", "microsoft")),
    # each application there carries its own files
    ("https://northwind.wd5.myworkdayjobs.com/External/job/Seattle/Intern_R1", None, None),
    ("https://job-boards.greenhouse.io/northwind/jobs/1", None, None),
    ("https://jobs.ashbyhq.com/northwind/1", None, None),
    ("https://www.google.com/search?q=careers", None, None),
    ("https://careers.northwindlabs.com/jobs/1", "generic", None),
    ("", "oracle", None),
    (None, None, None),
])
def test_which_sites_keep_one_resume(url: Optional[str], ats: Optional[str], expected: Optional[tuple[str, str]]) -> None:
    assert sp.site_of(url, ats) == expected


# --------------------------------------------------------------------------- what the handoff asks for


def test_the_handoff_lists_his_other_open_roles_there(ready: Path) -> None:
    data = role(ready, "Data Intern", SF.format(11), ["Tableau", "Terraform", "SQL", "customers"], grad="December 2027",
                bullets=("Presented it to **customers**.", "Another one."))
    talked = role(ready, "Analyst Intern", DIRECT.format(12), ["Tableau", "Excel"], status="phone_screen", days=40)
    unsent = role(ready, "Web Intern", SF.format(13), ["React", "Terraform"], status="drafted", days=3, listed="needs_you")
    his = role(ready, "Platform Intern", SF.format(14), [], days=20, built=False)  # he applied to this one himself
    role(ready, "Rejected Intern", SF.format(15), ["Tableau"], status="rejected")
    role(ready, "Last Season Intern", SF.format(16), ["Tableau"], days=sp.DAYS + 1)
    role(ready, "Dropped Intern", SF.format(17), ["Tableau"], status="drafted", days=3)  # not on the list any more
    role(ready, "Old Draft Intern", SF.format(18), ["Tableau"], status="drafted", days=sp.UNSENT_DAYS + 1, listed="needs_you")
    role(ready, "Elsewhere Intern", "https://jobs.contoso.com/job/x/19/?ats=successfactors", ["Tableau"], company="Contoso")
    role(ready, "Own Files Intern", "https://job-boards.greenhouse.io/northwind/jobs/20", ["Tableau"])

    given = handoff(start(ready, SF.format(1)))
    shared = given["shared_profile"]
    assert (shared["site"], shared["company"]) == ("SuccessFactors", COMPANY)
    assert [r["ref"] for r in shared["roles"]] == [talked, unsent, data, his]  # the phone screen first, then the newest
    by_ref = {r["ref"]: r for r in shared["roles"]}
    assert by_ref[data]["keywords"] == ["Tableau", "Terraform", "SQL", "customers"]
    assert by_ref[his]["keywords"] == [] and by_ref[unsent]["status"] == "not sent yet" and not by_ref[unsent]["applied"]
    assert by_ref[data]["graduation"] is None and by_ref[talked]["graduation"] == "May 2027"  # this one says December 2027
    # SQL is on the resume anyway, since this posting asks for it: so the data role needs two more of its four. After
    # Tableau one word brings the analyst role there, so that one goes before Terraform, which brings no role there alone
    assert [(a["term"], a["kind"], a["roles"], a["needed"]) for a in shared["add"]] == [
        ("Tableau", "skill", 2, True), ("Excel", "skill", 1, True), ("Terraform", "skill", 2, True), ("React", "skill", 1, True)]
    assert shared["bullets"] == []  # no role needs a word that only a bullet can say
    (rule,) = [r for r in given["rules"] if r.startswith(sp.RULE)]
    assert "this posting first" in rule and "at least 75%" in rule and "profile: #<number>" in rule


def test_what_to_add_is_the_soonest_way_to_every_role(ready: Path) -> None:
    role(ready, "Data Intern", SF.format(11), ["Tableau", "Excel", "customers", "sales forecasts"], bullets=(
        "Checked the **sales forecasts** nightly.", "Showed **customers** a dashboard over the sales forecasts."))
    role(ready, "Analyst Intern", SF.format(12), ["Tableau", "customers", "forecasts", "accuracy"], days=12, bullets=(
        "Checked the **accuracy** of every figure.", "Showed customers the results."))
    role(ready, "Web Intern", SF.format(13), ["React", "Tableau", "Angular", "Vue.js"], days=14)
    shared = handoff(start(ready, SF.format(1)))["shared_profile"]
    needed = [(a["term"], a["roles"]) for a in shared["add"] if a["needed"]]
    # all three ask for Tableau; "sales forecasts" says "forecasts" too; then only the web role is still short, by two
    assert needed[:3] == [("Tableau", 3), ("customers", 2), ("sales forecasts", 2)] and len(needed) == 5
    assert {t for t, _ in needed[3:]} < {"React", "Angular", "Vue.js"}
    extra = [a["term"] for a in shared["add"] if not a["needed"]]
    assert "Excel" in extra and "accuracy" not in extra  # worth having with room left: skills, not words
    assert shared["bullets"] == [{"item": "pnwer", "bullet": "Showed **customers** a dashboard over the sales forecasts.",
                                  "names": ["customers", "sales forecasts"]}]  # one bullet says both


@pytest.mark.parametrize("url", ["https://job-boards.greenhouse.io/northwind/jobs/1",
                                 "https://northwind.wd5.myworkdayjobs.com/External/job/Seattle/Intern_R1", SF.format(1)])
def test_a_posting_with_its_own_files_or_the_rule_off_is_written_for_itself(ready: Path, url: str) -> None:
    role(ready, "Data Intern", SF.format(11), ["Tableau"])
    if url == SF.format(1):
        config = ready / "config.yaml"
        config.write_text(config.read_text(encoding="utf-8").replace("shared_profile_resume: true", "shared_profile_resume: false"),
                          encoding="utf-8")
    given = handoff(start(ready, url))
    assert "shared_profile" not in given and not [r for r in given["rules"] if r.startswith(sp.RULE)]


def test_an_oracle_profile_belongs_to_its_address(ready: Path) -> None:
    same = role(ready, "Data Intern", ORACLE.format("eabc", 11), ["Tableau"], company="Northwind Logistics")
    role(ready, "Analyst Intern", ORACLE.format("ezzz", 12), ["Tableau"])  # the same name on another tenant
    shared = handoff(start(ready, ORACLE.format("eabc", 1)))["shared_profile"]
    assert [r["ref"] for r in shared["roles"]] == [same]


def test_a_career_page_logged_before_helper_knew_its_system_counts(ready: Path) -> None:
    """State of Indiana's own address is "successfactors" in three rows and "generic" in the rest; Sephora's moved from
    join. to jobs.; and a direct SuccessFactors link reaches PACCAR's older rows through the ones known to be there."""
    known = role(ready, "Data Intern", SF.format(11), ["Tableau"])
    older = role(ready, "Analyst Intern", OWN.format(12), ["Excel"], ats="generic", days=20, company="Northwind")
    moved = role(ready, "Web Intern", "https://join.northwindlabs.com/careers/job/13", ["React"], ats="unknown", days=30)
    role(ready, "Other Intern", "https://join.northwindlabs.com/careers/job/14", ["React"], ats="unknown", company="Contoso")
    role(ready, "Board Intern", "https://app.jobboard.example/jobs/15", ["React"], ats="unknown")
    for url in (SF.format(1), DIRECT.format(1)):
        shared = handoff(start(ready, url))["shared_profile"]
        assert [r["ref"] for r in shared["roles"]] == [known, older, moved], url


def test_the_posting_itself_is_not_another_role(ready: Path) -> None:
    paths, cfg = Paths(ready), load_config(Paths(ready))
    role(ready, "Backend SWE Intern", SF.format(1), ["Java"], status="drafted", days=2, listed="needs_you")
    role(ready, "Backend Intern", ORACLE.format("eabc", 1).replace("CX_1", "pro"), ["Java"])  # one number on both sites
    twice = role(ready, "Data Intern", ORACLE.format("eabc", 2), ["Java"], days=5)
    role(ready, "Data Intern imported", ORACLE.format("eabc", 2) + "?utm_source=x", ["Java"], days=6)
    ctx = load_context(paths, cfg, RUN)

    def others(url: str) -> list[str]:
        job = Job(url=url, company=COMPANY, role_title="Backend SWE Intern", description_text="Java and Kafka.",
                  source="test", fetched_at="now")
        shared = sp.find(paths, cfg, job, "new-run", ctx)
        return [r.ref for r in shared.roles] if shared else []

    assert others(SF.format(1)) == []
    assert others(ORACLE.format("eabc", 1)) == [twice]  # and the one he's listed for twice counts once


def test_postings_found_together_list_each_other(ready: Path) -> None:
    paths, cfg = Paths(ready), load_config(Paths(ready))
    conn = open_db(paths, cfg)
    for n in (1, 2, 3):
        queue.add(conn, url=SF.format(n), company=COMPANY, title=f"Role {n}", ats="successfactors")
    conn.commit()
    conn.close()
    first = start(ready, SF.format(1), title="Role 1")
    assert "shared_profile" not in handoff(first)
    second = start(ready, SF.format(2), title="Role 2")
    assert [r["ref"] for r in handoff(first)["shared_profile"]["roles"]] == [second.name]  # told after it was written
    assert [r["ref"] for r in handoff(second)["shared_profile"]["roles"]] == [first.name]
    assert "Kafka" in handoff(second)["shared_profile"]["roles"][0]["keywords"]  # its posting's, with no resume yet
    (first / "tailor_output.json").write_text("{}", encoding="utf-8")  # Claude has answered this one
    third = start(ready, SF.format(3), title="Role 3")
    assert len(handoff(first)["shared_profile"]["roles"]) == 1
    assert {r["ref"] for r in handoff(second)["shared_profile"]["roles"]} == {first.name, third.name}


# --------------------------------------------------------------------------- what the resume has to do


def _shared(*roles: tuple[str, list[str]]) -> sp.SharedProfile:
    return sp.SharedProfile(site="Oracle", company=COMPANY, roles=[
        sp.OpenRole(ref=ref, role_title=f"Role {ref}", status="applied", keywords=words) for ref, words in roles])


def test_three_quarters_of_each_open_roles_keywords_or_a_flag(ready: Path) -> None:
    paths, cfg = Paths(ready), load_config(Paths(ready))
    data = json.loads((FIXTURES / "tailor_output_northwind.json").read_text(encoding="utf-8"))
    ctx = load_context(paths, cfg, RUN)
    # "Postgres" and "k8s" are PostgreSQL and Kubernetes, which the sample names; "#3" has only its title
    shared = _shared(("#1", ["Postgres", "k8s", "Kafka", "Tableau", "PostgreSQL"]), ("#2", ["Tableau", "Excel", "Kafka"]),
                     ("#3", []), ("run-4", ["Tableau", "accuracy", "Java"]))

    def checked(*flags: str) -> Report:
        report = Report()
        sp.check(TailorOutput.model_validate({**data, "flags": [*data.get("flags", []), *flags]}), ctx, shared, report)
        return report

    report = checked()
    assert [(r["ref"], r["have"], r["of"]) for r in report.shared_profile] == [("#1", 3, 4), ("#2", 1, 3), ("run-4", 1, 3)]
    assert [i.where for i in report.errors] == ["#2 Role #2", "run-4 Role run-4"] and not report.ok
    assert "1 of its 3 keywords" in report.errors[0].message and "Missing: Tableau, Excel" in report.errors[0].message
    (soonest,) = report.warnings
    assert soonest.message.endswith("Tableau (2), Excel (1), accuracy (1)")
    flagged = checked("profile: #2: an analyst role; one page can't hold both")
    assert [i.where for i in flagged.errors] == ["run-4 Role run-4"]
    assert flagged.shared_profile[1]["why"] == "an analyst role; one page can't hold both"
    assert checked("Profile: #2 and run-4: analyst roles").ok
    both = checked("profile: #2, run-4: analyst roles")
    assert both.ok and not both.warnings
    assert [r.get("skills") for r in both.shared_profile] == [None, ["Tableau", "Excel"], ["Tableau"]]
    assert not checked("profile: #2, run-4").ok  # no reason
    assert not checked("qualitative: pulsetrader bullet 1: #2, run-4").ok
    assert json.loads(json.dumps(report.to_json()))["shared_profile"][0]["ref"] == "#1"


def test_no_shared_profile_checks_nothing(ready: Path) -> None:
    report = Report()
    data = json.loads((FIXTURES / "tailor_output_northwind.json").read_text(encoding="utf-8"))
    ctx = load_context(Paths(ready), load_config(Paths(ready)), RUN)
    sp.check(TailorOutput.model_validate(data), ctx, None, report)
    assert report.ok and "shared_profile" not in report.to_json()
    assert sp.lines(None, report, "May 2027") == [] and sp.sheet_line({}) == ""


@needs_tex
def test_a_resume_for_a_shared_profile_from_start_to_paste_sheet(ready: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fits = role(ready, "Data Platform Intern", ORACLE.format("eabc", 11), ["Kafka", "Java", "Redis", "Tableau"], grad="May 2027")
    far = role(ready, "Sales Analyst Intern", ORACLE.format("eabc", 12), ["Tableau", "Excel", "Power BI", "accuracy"], days=20)
    folder = start(ready, ORACLE.format("eabc", 1))
    data = resume_for(folder)

    def build(**changes: Any) -> str:
        (folder / "tailor_output.json").write_text(json.dumps({**data, **changes}), encoding="utf-8")
        result = runner.invoke(app, ["continue", folder.name])
        assert result.exit_code == EXIT_WAITING_FOR_CLAUDE, result.output  # a fix, or the cover letter
        return result.output

    refused = build()
    assert f"[profile] {far} Sales Analyst Intern: 0 of its 4 keywords" in refused and fits not in refused
    assert not (ready / "resumes" / folder.name).exists()

    flags = [*data.get("flags", []), f"profile: {far}: a sales role, and this one is backend work"]
    room = build(flags=flags)  # the sample's page isn't full
    assert "still has room for another printed line of skills" in room and "leaving it short: Tableau, Excel, Power BI" in room
    assert not (ready / "resumes" / folder.name).exists()

    *first, last = data["skills_lines"]
    named = [*first, {**last, "items": [*last["items"], "Tableau", "Excel", "Power BI"]}]
    monkeypatch.setattr(sp, "compile_tex", lambda *a, **k: pytest.fail("no role is short, so the page isn't tried"))
    built = build(skills_lines=named)
    assert f"One profile: {COMPANY} keeps one resume for all your applications there (Oracle)" in built
    assert f"4 of 4 keywords (100%): Data Platform Intern ({fits}, applied)" in built
    assert "its own resume said May 2027, this one says December 2027" in built
    assert f"3 of 4 keywords (75%): Sales Analyst Intern ({far}, applied)" in built and "ATS check passed" in built
    result = json.loads((folder / "state.json").read_text(encoding="utf-8"))["options"]["result"]
    assert result["shared_profile"] == {"site": "Oracle", "company": COMPANY, "roles": [fits, far]}
    sheet = assist(Paths(ready), folder.name, open_browser=False)
    assert "Your profile:" in sheet and "your 2 other open roles there" in sheet


@needs_tex
def test_a_role_is_left_short_only_when_the_page_is_full(ready: Path) -> None:
    """The page is tried with one more line of skills: the sample has room for some, and a fuller one has none."""
    paths, cfg = Paths(ready), load_config(Paths(ready))
    data = json.loads((FIXTURES / "tailor_output_northwind.json").read_text(encoding="utf-8"))
    header = Profile.model_validate(load_yaml(paths.profile)).header
    ctx = load_context(paths, cfg, RUN)
    content = build_content(TailorOutput.model_validate(data), ctx.master, ctx.meta, header)

    def tried(more_lines: int, skills: list[str], why: str = "a sales role") -> Report:
        report = Report(shared_profile=[{"ref": "#2", "role": "Analyst", "have": 1, "of": 3, "why": why, "skills": skills}])
        full = content.model_copy(update={"skills_lines": [*content.skills_lines, *[sp._LINE] * more_lines]})
        sp.check_page(full, paths.resume_template, cfg.latex_engine, report)
        return report

    assert not tried(0, ["Tableau"]).ok
    assert tried(12, ["Tableau"]).ok
    assert tried(0, []).ok  # only words are missing, and a skills line can't say those
    assert tried(0, ["Tableau"], why="").ok  # not short
