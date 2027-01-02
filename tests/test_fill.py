"""Filling Greenhouse forms in a real (headless) browser: the saved Figma form and an interactive stand-in."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

import pytest
import yaml

from helper.adapters.greenhouse import css_id, dom_id, fill_form, is_confirmation, job_from_api
from helper.answers import AnswerContext, plan_answers
from helper.apply import fill_run
from helper.config import Paths, load_config
from helper.models import Config, FormQuestion, Job, Profile, RunState
from helper.runs import save_state, set_step, write_json
from helper.tracker import repo as tracker_repo
from helper.tracker.commands import open_db

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FIGMA_JSON = json.loads((FIXTURES / "greenhouse_figma_job.json").read_text(encoding="utf-8"))
MINI = (FIXTURES / "greenhouse_mini_form.html").resolve()
SAMPLE = (FIXTURES / "profile_sample.yaml").read_text(encoding="utf-8")
# The stand-in form's location search knows Seattle; the fictional profile gets a Seattle address for these tests.
SEATTLE = SAMPLE.replace("city: Springfield", "city: Seattle").replace("state: ST", "state: WA")
PROFILE = Profile.model_validate(yaml.safe_load(SEATTLE))

playwright_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def browser() -> Iterator[Any]:  # per test: fill_run starts its own Playwright, which can't run inside another
    with playwright_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch(headless=True)
        except Exception as exc:  # Chromium not downloaded
            pytest.skip(f"Chromium isn't installed: {exc}")
        yield b
        b.close()


MINI_QUESTIONS = [
    FormQuestion(label="First Name", field_name="first_name", required=True),
    FormQuestion(label="Last Name", field_name="last_name", required=True),
    FormQuestion(label="Email", field_name="email", required=True),
    FormQuestion(label="Phone", field_name="phone", required=True),
    FormQuestion(label="Location", field_name="location", required=True, section="location"),
    FormQuestion(label="Resume/CV", field_name="resume", type="file", required=True),
    FormQuestion(label="LinkedIn Profile", field_name="question_1"),
    FormQuestion(label="Are you authorized to work in the country for which you applied?", field_name="question_2",
                 type="select", options=["Yes", "No"], required=True),
    FormQuestion(label="If you are currently enrolled in university, what is your expected graduation date?",
                 field_name="question_3", type="select", options=["Spring 2027", "Fall 2027", "Spring 2028", "Other"],
                 required=True),
    FormQuestion(label="Why do you want to join Acme?", field_name="question_4", type="textarea", required=True),
    FormQuestion(label="Gender", field_name="gender", type="select", options=["Decline To Self Identify", "Female", "Male"],
                 section="eeoc"),
    FormQuestion(label="Are you Hispanic/Latino?", field_name="hispanic_ethnicity", type="select",
                 options=["Yes", "No", "Decline To Self Identify"], section="eeoc"),
]


def mini_plan() -> Any:
    job = Job(company="Acme", role_title="Software Engineer Intern", description_text="x", source="greenhouse_api",
              fetched_at="now", questions=MINI_QUESTIONS)
    ctx = AnswerContext(profile=PROFILE, cfg=Config(), job=job, grad_date="May 2027", employment="internship",
                        season="summer", season_year=2027)
    plan = plan_answers(MINI_QUESTIONS, ctx)
    why = plan.get("question_4")
    assert why is not None
    why.kind, why.value, why.status = "auto", "Acme builds the tools I use every day.", "approved"
    return plan


def test_every_planned_field_exists_on_the_real_figma_form(browser: Any) -> None:
    page = browser.new_page(java_script_enabled=False)
    page.goto(f"file://{(FIXTURES / 'greenhouse_figma_form.html').resolve()}")
    job = job_from_api(FIGMA_JSON, "https://job-boards.greenhouse.io/figma/jobs/6178851004", "figma")
    ctx = AnswerContext(profile=PROFILE, cfg=Config(), job=job, grad_date="May 2027")
    for a in plan_answers(job.questions, ctx).answers:
        if a.section == "eeoc" and a.field == "race":
            continue  # shown only after the Hispanic/Latino answer
        target = page.locator(css_id(dom_id(a.field)))
        assert target.count() == 1, a.field
        if a.type == "file":
            assert target.get_attribute("type") == "file"
        elif a.type in ("select", "multi_select") or a.field == "location":
            assert target.get_attribute("role") == "combobox", a.field
    assert page.locator("#country").get_attribute("role") == "combobox"  # the phone's country, filled too
    page.close()


def test_filling_the_form_never_submits_it(browser: Any, tmp_path: Path) -> None:
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    page = browser.new_page()
    page.goto(f"file://{MINI}")
    results = fill_form(page, mini_plan().answers, pdf, country="United States", city="Seattle", pause=lambda: None)
    failed = [(r.label, r.detail) for r in results if not r.ok]
    assert not failed, failed
    assert page.input_value("#first_name") == PROFILE.tier1.first_name
    assert page.input_value("#question_4") == "Acme builds the tools I use every day."
    selected = lambda i: page.get_attribute(f"#{i}", "data-selected")  # noqa: E731
    assert (selected("question_2"), selected("question_3"), selected("country")) == ("Yes", "Spring 2027",
                                                                                     "United States +1")
    assert selected("candidate-location") == "Seattle, Washington, United States"
    assert selected("hispanic_ethnicity") == "Decline To Self Identify"
    assert page.evaluate("() => document.getElementById('resume').files[0].name") == pdf.name
    assert page.evaluate("() => window.submitted === undefined")  # helper never clicks Submit
    assert not is_confirmation(page)
    page.close()


@pytest.mark.parametrize("page_file", ["greenhouse_mini_form.html#autosubmit", "greenhouse_company_page.html",
                                       "greenhouse_mini_form.html#autosubmit-code"],
                         ids=["greenhouse page", "form embedded in a company page", "emailed code after Submit"])
def test_fill_run_waits_for_the_submit_and_logs_it(repo: Path, page_file: str) -> None:
    (repo / "data" / "profile.yaml").write_text(SEATTLE, encoding="utf-8")
    paths = Paths(repo)
    cfg = load_config(paths)
    run_id = "20261114-200000-acme-swe-intern"
    folder = paths.runs / run_id
    folder.mkdir(parents=True)
    pdf = paths.resumes / run_id / "AlexExample_Resume.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-1.4 test")
    job = Job(url="https://job-boards.greenhouse.io/acme/jobs/1", ats="greenhouse", company="Acme",
              role_title="Software Engineer Intern", description_text="x", source="greenhouse_api", fetched_at="now",
              questions=MINI_QUESTIONS, apply_url=f"file://{FIXTURES.resolve()}/{page_file}")
    write_json(folder / "job.json", job.model_dump(mode="json"))
    write_json(folder / "answers_plan.json", mini_plan().model_dump(mode="json"))
    conn = open_db(paths, cfg)
    app_id = tracker_repo.insert(conn, company="Acme", role_title="Software Engineer Intern", job_url=job.url, run_id=run_id,
                         resume_path=f"resumes/{run_id}/AlexExample_Resume.pdf")
    conn.commit()
    conn.close()
    state = RunState(run_id=run_id, created_at="now", command="apply", url=job.url, application_id=app_id,
                     options={"run": {"projects_per_resume": 5, "bullets_per_item": 2, "grad_date": "May 2027"},
                              "result": {"pdf": f"resumes/{run_id}/AlexExample_Resume.pdf"}})
    set_step(state, "answers", "done")
    save_state(paths, state)

    outcome = fill_run(paths, cfg, run_id, headless=True, wait_minutes=0.5, poll_seconds=0.3)
    assert outcome.status == "applied", outcome.message
    assert "Notion: not set up" in outcome.message
    conn = open_db(paths, cfg)
    clean = conn.execute("SELECT clean FROM fill_runs WHERE run_id = ?", (run_id,)).fetchone()[0]
    conn.close()
    assert clean == 1  # an emailed code at Submit doesn't make the run unclean (Vatsal, 2026-11-16)
    conn = open_db(paths, cfg)
    row = tracker_repo.get(conn, app_id)
    conn.close()
    assert (row["status"], row["confirmation_screenshot"]) == ("applied", f"runs/{run_id}/confirmation.png")
    assert [h for h in ("filled.png", "confirmation.png", "fill_log.json") if not (folder / h).exists()] == []
    assert (paths.exports / "applications.csv").is_file()
    saved = json.loads((folder / "state.json").read_text(encoding="utf-8"))
    assert saved["steps"]["submit"]["message"] == "applied"


def test_greenhouse_sends_a_closed_postings_link_to_the_board() -> None:  # Appodeal, 2026-11-27
    from helper.adapters import greenhouse

    class Page:
        def __init__(self, url: str) -> None:
            self.url = url

    assert "error=true" in (greenhouse.posting_closed(Page("https://job-boards.greenhouse.io/appodeal?error=true")) or "")
    assert greenhouse.posting_closed(Page("https://job-boards.greenhouse.io/appodeal/jobs/4918549008")) is None
    assert greenhouse.posting_closed(Page("https://job-boards.greenhouse.io/appodeal")) is None
    assert greenhouse.posting_closed(Page("https://example.com/careers?error=true")) is None


def test_a_closed_posting_ends_the_fill_at_once_and_is_skipped(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Appodeal (2026-11-27): the posting came down before a refill; helper said "fill it in the window yourself" and
    # would have waited a day on the company's job board
    from helper.adapters import greenhouse

    (repo / "data" / "profile.yaml").write_text(SEATTLE, encoding="utf-8")
    paths = Paths(repo)
    cfg = load_config(paths)
    run_id = "20261127-073501-acme-junior-swe"
    folder = paths.runs / run_id
    folder.mkdir(parents=True)
    pdf = paths.resumes / run_id / "AlexExample_Resume.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-1.4 test")
    job = Job(url="https://job-boards.greenhouse.io/acme/jobs/1", ats="greenhouse", company="Acme",
              role_title="Junior Software Engineer", description_text="x", source="greenhouse_api", fetched_at="now",
              questions=MINI_QUESTIONS, apply_url=f"file://{FIXTURES.resolve()}/greenhouse_company_page.html")
    write_json(folder / "job.json", job.model_dump(mode="json"))
    write_json(folder / "answers_plan.json", mini_plan().model_dump(mode="json"))
    conn = open_db(paths, cfg)
    app_id = tracker_repo.insert(conn, company="Acme", role_title="Junior Software Engineer", job_url=job.url,
                                 run_id=run_id, resume_path=f"resumes/{run_id}/AlexExample_Resume.pdf")
    conn.commit()
    conn.close()
    state = RunState(run_id=run_id, created_at="now", command="apply", url=job.url, application_id=app_id,
                     options={"run": {"projects_per_resume": 5, "bullets_per_item": 2, "grad_date": "May 2027"},
                              "result": {"pdf": f"resumes/{run_id}/AlexExample_Resume.pdf"}})
    set_step(state, "answers", "done")
    save_state(paths, state)
    monkeypatch.setattr(greenhouse, "find_form", lambda page, timeout_ms=0: None)
    monkeypatch.setattr(greenhouse, "posting_closed", lambda page: "the board opened instead (error=true)")

    outcome = fill_run(paths, cfg, run_id, headless=True, wait_minutes=5, poll_seconds=0.3)
    assert outcome.status == "skipped" and "posting is closed" in outcome.message, outcome.message
    conn = open_db(paths, cfg)
    row = tracker_repo.get(conn, app_id)
    conn.close()
    assert row["status"] == "skipped"


def test_dry_run_opens_no_browser(repo: Path) -> None:
    paths = Paths(repo)
    run_id = "20261114-200001-acme"
    folder = paths.runs / run_id
    folder.mkdir(parents=True)
    write_json(folder / "job.json", Job(url="https://job-boards.greenhouse.io/acme/jobs/1", company="Acme",
                                        role_title="SWE Intern", description_text="x", source="greenhouse_api",
                                        fetched_at="now", apply_url="https://job-boards.greenhouse.io/acme/jobs/1")
               .model_dump(mode="json"))
    write_json(folder / "answers_plan.json", mini_plan().model_dump(mode="json"))
    state = RunState(run_id=run_id, created_at="now", command="apply", options={"result": {"pdf": "x.pdf"}})
    set_step(state, "answers", "done")
    save_state(paths, state)
    outcome = fill_run(paths, load_config(paths), run_id, dry_run=True)
    assert outcome.status == "dry_run" and "Would fill https://job-boards.greenhouse.io/acme/jobs/1" in outcome.message


def test_greenhouse_demographic_questions_use_their_bare_number_as_the_id() -> None:  # Soros, 2026-11-17
    from helper.adapters.greenhouse import css_id, dom_id

    assert dom_id("demographic_4000319003") == "4000319003"  # <input id="4000319003" role="combobox">
    assert css_id(dom_id("demographic_4000319003")) == "[id='4000319003']"  # "#4000319003" isn't valid CSS
    assert css_id(dom_id("question_123")) == "#question_123"
    assert dom_id("location") == "candidate-location"


def test_replan_uses_todays_rules_and_keeps_claudes_answers(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Scout, 2026-11-18: a refill reused the first fill's plan, so a rule fixed since ("highest level completed" is
    the bachelor's) never reached the form."""
    import helper.apply as ap
    from helper.answers import AnswerPlan, PlannedAnswer
    from helper.runs import read_json

    paths = Paths(repo)
    cfg = load_config(paths)
    run_id = "20261118-000000-acme"
    folder = paths.runs / run_id
    folder.mkdir(parents=True)
    questions = [FormQuestion(label="Highest level completed", field_name="q1", type="select",
                              options=["Bachelor's", "Master's"]),
                 FormQuestion(label="Any conflicts of interest?", field_name="q2", type="textarea")]
    write_json(folder / "job.json", Job(url="https://job-boards.greenhouse.io/acme/jobs/1", company="Acme",
                                        role_title="Associate", description_text="x", source="greenhouse_api",
                                        fetched_at="now", questions=questions).model_dump(mode="json"))

    def answer(field: str, label: str, value: Any, source: str, kind: str = "auto", status: str = "ready") -> Any:
        return PlannedAnswer(field=field, label=label, type="select" if field == "q1" else "textarea", required=True,
                             kind=kind, value=value, confidence=1.0, source=source, status=status)

    old = AnswerPlan(answers=[answer("q1", "Highest level completed", "Master's", "profile degree"),
                              answer("q2", "Any conflicts of interest?", "No conflicts.", "Claude draft",
                                     status="approved")])
    write_json(folder / "answers_plan.json", old.model_dump(mode="json"))
    new = AnswerPlan(answers=[answer("q1", "Highest level completed", "Bachelor's", "profile education"),
                              answer("q2", "Any conflicts of interest?", None, "", kind="free_text")])
    monkeypatch.setattr(ap, "_context", lambda *args: None)
    monkeypatch.setattr(ap, "plan_answers", lambda qs, ctx: new)
    changes = ap.replan(paths, cfg, run_id)
    saved = AnswerPlan.model_validate(read_json(folder / "answers_plan.json"))
    assert [(a.value, a.status) for a in saved.answers] == [("Bachelor's", "ready"), ("No conflicts.", "approved")]
    assert changes == ["Highest level completed: \"Master's\" -> \"Bachelor's\""]

    # a question a rule answered before and no longer does goes to Claude (Quora, 2026-12-16: the source rule had put
    # "Career site" in a 200-word project question, and the refill after the fix left it empty instead of asking)
    from helper.errors import WaitingForClaude
    from helper.runs import load_state

    state = RunState(run_id=run_id, created_at="now", command="apply", url="https://job-boards.greenhouse.io/acme/jobs/1")
    set_step(state, "answers", "done")
    save_state(paths, state)
    write_json(folder / "answers_provided.json", {"answers": [{"field": "q2", "answer": "No conflicts."}]})
    essay = "Pick one project (coursework, internship, personal, or open source) and tell us about it."
    old = AnswerPlan(answers=[answer("q1", "Highest level completed", "Bachelor's", "profile education"),
                              answer("q2", essay, "Career site", "profile how_did_you_hear")])
    write_json(folder / "answers_plan.json", old.model_dump(mode="json"))
    new = AnswerPlan(answers=[answer("q1", "Highest level completed", "Bachelor's", "profile education"),
                              answer("q2", essay, None, "", kind="free_text")])
    monkeypatch.setattr(ap, "_needed", lambda plan, *args: {"questions": [a.label for a in plan.open_items()]})
    with pytest.raises(WaitingForClaude, match="these now need Claude"):
        ap.replan(paths, cfg, run_id)
    assert read_json(folder / "questions_needed.json") == {"questions": [essay]}
    assert (folder / "answers_provided.before-replan.json").is_file()
    assert not (folder / "answers_provided.json").exists()  # `helper continue` waits for Claude's new answers
    assert load_state(paths, run_id).steps["answers"].status == "waiting_for_claude"
    # a question that was already open (one only Vatsal answers) doesn't stop a refill
    write_json(folder / "answers_plan.json", new.model_dump(mode="json"))
    assert ap.replan(paths, cfg, run_id) == []


def test_replan_of_a_form_read_in_the_window_uses_the_plan_s_questions(repo: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """Anyware Robotics on Gusto, 2026-12-24: the form was read in the window (the hidden browser met a robot check), so
    job.json had no questions and the refill after the cover-letter fix said "no answers changed"."""
    import helper.apply as ap
    from helper.answers import AnswerPlan, PlannedAnswer
    from helper.runs import read_json

    paths = Paths(repo)
    cfg = load_config(paths)
    run_id = "20261224-000000-mock"
    folder = paths.runs / run_id
    folder.mkdir(parents=True)
    write_json(folder / "job.json", Job(url="https://jobs.mockgusto.com/postings/x", company="Mock", role_title="Intern",
                                        description_text="x", source="page", fetched_at="now").model_dump(mode="json"))
    letter = PlannedAnswer(field="generic:job_applicant[cover_letter]", label="Click or drag over to replace the file",
                           type="file", required=False, kind="skip", value="", confidence=1.0, source="")
    write_json(folder / "answers_plan.json", AnswerPlan(answers=[letter]).model_dump(mode="json"))
    seen: list[Any] = []

    def plan(qs: Any, ctx: Any) -> Any:
        seen.extend(qs)
        return AnswerPlan(answers=[letter.model_copy(update={"kind": "file", "value": "VatsalPatel_CoverLetter.pdf",
                                                             "source": "the cover letter PDF"})])

    monkeypatch.setattr(ap, "_context", lambda *args: None)
    monkeypatch.setattr(ap, "plan_answers", plan)
    changes = ap.replan(paths, cfg, run_id)
    assert [(q.field_name, q.type, q.label) for q in seen] == [
        ("generic:job_applicant[cover_letter]", "file", "Click or drag over to replace the file")]
    assert len(changes) == 1 and changes[0].startswith("Click or drag over to replace the file")
    assert AnswerPlan.model_validate(read_json(folder / "answers_plan.json")).answers[0].kind == "file"


def test_rescan_reads_a_company_form_again_and_hands_new_questions_to_claude(
        repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """apexanalytix on Rippling, 2026-11-18: the first read missed the form's dropdowns and rating questions, so a
    refill needed the questions read again, not only the answers planned again."""
    import helper.apply as ap
    from helper.adapters import generic
    from helper.answers import AnswerPlan, PlannedAnswer
    from helper.errors import HelperError, WaitingForClaude
    from helper.runs import read_json

    paths = Paths(repo)
    cfg = load_config(paths)
    run_id = "20261118-000000-rippling"
    folder = paths.runs / run_id
    folder.mkdir(parents=True)
    link = "https://ats.rippling.com/acme/jobs/1/apply"
    write_json(folder / "job.json", Job(url="https://ats.rippling.com/acme/jobs/1", apply_url=link, company="Acme",
                                        role_title="Intern", description_text="x", source="page", fetched_at="now",
                                        questions=[FormQuestion(label="Search", field_name="generic:x", type="text",
                                                                required=True)]).model_dump(mode="json"))
    write_json(folder / "answers_plan.json", AnswerPlan(answers=[PlannedAnswer(
        field="generic:x", label="Search", type="text", required=True, kind="unknown", value=None, confidence=0.0,
        source="")]).model_dump(mode="json"))
    state = RunState(run_id=run_id, created_at="now", command="apply", url=link)
    set_step(state, "answers", "done")
    save_state(paths, state)
    new = [FormQuestion(label="What interests you about working at Acme?", field_name="generic:why",
                        type="textarea", required=True)]
    planned = AnswerPlan(answers=[PlannedAnswer(field="generic:why", label=new[0].label, type="textarea",
                                                required=True, kind="free_text", value=None, confidence=0.0,
                                                source="")])
    monkeypatch.setattr(ap, "_context", lambda *args: None)
    monkeypatch.setattr(ap, "plan_answers", lambda qs, ctx: planned)
    monkeypatch.setattr(ap, "_needed", lambda *args: {"questions": [new[0].label]})
    seen: list[str] = []
    form = "https://ats.rippling.com/acme/jobs/1/apply?step=form"  # where the scan found the form (Disney, 2026-11-18)
    with pytest.raises(WaitingForClaude):
        ap.rescan(paths, cfg, run_id, scan=lambda url: seen.append(url) or generic.Scan(questions=new, apply_url=form))
    assert seen == [link]
    saved = Job.model_validate(read_json(folder / "job.json"))
    assert [q.label for q in saved.questions] == [new[0].label] and saved.apply_url == form
    assert (folder / "answers_plan.before-rescan.json").is_file() and (folder / "questions_needed.json").is_file()
    # a form the page no longer shows leaves everything as it was
    with pytest.raises(HelperError, match="couldn't read the form's questions again"):
        ap.rescan(paths, cfg, run_id, scan=lambda url: generic.Scan())
    # a page that now shows a sign-in or identity step before its form sets the old plan aside: the fill reads the
    # form once Vatsal is past that step (isolvedhire, Capstone Research, 2026-12-23)
    monkeypatch.setattr(ap, "plan_answers", lambda qs, ctx: AnswerPlan(answers=[]))
    monkeypatch.setattr(ap, "_needed", lambda *args: {"questions": []})
    ap.rescan(paths, cfg, run_id, scan=lambda url: generic.Scan(login_wall=True))
    assert Job.model_validate(read_json(folder / "job.json")).questions == []
    assert AnswerPlan.model_validate(read_json(folder / "answers_plan.json")).answers == []
    monkeypatch.setattr(ap, "plan_answers", lambda qs, ctx: planned)
    monkeypatch.setattr(ap, "_needed", lambda *args: {"questions": [new[0].label]})
    # forms from a known system are read from its own data, not rescanned
    job = Job.model_validate(read_json(folder / "job.json"))
    job.url = job.apply_url = "https://job-boards.greenhouse.io/acme/jobs/1"
    write_json(folder / "job.json", job.model_dump(mode="json"))
    with pytest.raises(HelperError, match="--rescan is for company-site and Ashby forms"):
        ap.rescan(paths, cfg, run_id, scan=lambda url: generic.Scan(questions=new))
    # an Ashby form is read from its page, so it can be read again (Illumio's phone box, 2026-11-23)
    job.url = "https://jobs.ashbyhq.com/acme/0e0b3a8f-0000-4000-8000-000000000001"
    job.apply_url = job.url + "/application"
    write_json(folder / "job.json", job.model_dump(mode="json"))
    asked: list[str] = []
    with pytest.raises(WaitingForClaude):
        ap.rescan(paths, cfg, run_id, scan=lambda url: asked.append(url) or (new, "Intern @ Acme"))
    assert asked == [job.apply_url]


def test_a_replan_message_never_shows_his_private_values() -> None:  # Disney, 2026-12-02: it printed his phone
    import helper.apply as ap
    from helper.answers import PlannedAnswer

    phone = PlannedAnswer(field="q", label="WhatsApp", type="boolean", required=False, kind="auto", key="phone",
                          value="555-010-0000", confidence=0.9, source="profile phone")
    assert ap._shown(phone) == "<your phone>" and "555" not in ap._shown(phone)
    plain = phone.model_copy(update={"key": None, "value": "Yes"})
    assert ap._shown(plain) == "'Yes'"


def test_workdays_outage_page_stops_the_fill_before_anything_is_typed(repo: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """NVIDIA and Invesco (2026-12-04, a Friday night): Workday sent the posting to its outage page, which sent the
    window on to the company's careers page, and helper said it couldn't find Workday's application pages. Now it says
    Workday is down, fills nothing, and leaves the run for a later fill."""
    import http.server
    import threading

    from helper import adapters
    from helper.adapters import workday

    monkeypatch.setattr(adapters, "adapter_for", lambda url, *args, **kwargs: workday)  # a local stand-in for Workday

    class Site(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            hops = {"/job": "/wday/drs/outage?t=acme&s=External", "/wday/drs/outage": "/careers"}
            to = hops.get(self.path.split("?")[0])
            if to:
                self.send_response(302)
                self.send_header("Location", to)
                self.end_headers()
                return
            body = b"<html><body><h1>Careers at Acme</h1><a href='/jobs'>Search open positions</a></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        from helper.convert import run_convert

        (repo / "data" / "profile.yaml").write_text(SEATTLE, encoding="utf-8")
        paths = Paths(repo)
        cfg = load_config(paths)
        run_convert(paths, cfg)  # the Workday flow plans answers from the master list
        run_id = "20261204-225419-acme-agentic-ai-intern"
        folder = paths.runs / run_id
        folder.mkdir(parents=True)
        pdf = paths.resumes / run_id / "AlexExample_Resume.pdf"
        pdf.parent.mkdir(parents=True)
        pdf.write_bytes(b"%PDF-1.4 test")
        url = f"http://127.0.0.1:{server.server_port}/job"
        job = Job(url=url, ats="workday", company="Acme", role_title="Agentic AI Intern", description_text="x",
                  source="workday_api", fetched_at="now", questions=[], apply_url=url)
        write_json(folder / "job.json", job.model_dump(mode="json"))
        write_json(folder / "answers_plan.json", {"answers": []})  # Workday's questions come page by page
        write_json(folder / "eligibility.json", {"recommendation": "build", "flags": [], "grad_date": "May 2027"})
        conn = open_db(paths, cfg)
        app_id = tracker_repo.insert(conn, company="Acme", role_title="Agentic AI Intern", job_url=url, run_id=run_id,
                                     resume_path=f"resumes/{run_id}/AlexExample_Resume.pdf")
        conn.commit()
        conn.close()
        state = RunState(run_id=run_id, created_at="now", command="apply", url=url, application_id=app_id,
                         options={"run": {"projects_per_resume": 5, "bullets_per_item": 2, "grad_date": "May 2027"},
                                  "result": {"pdf": f"resumes/{run_id}/AlexExample_Resume.pdf"}})
        set_step(state, "answers", "done")
        save_state(paths, state)

        outcome = fill_run(paths, cfg, run_id, headless=True, wait_minutes=0.5, poll_seconds=0.3)
    finally:
        server.shutdown()
    assert outcome.status == "site_down", outcome.message
    assert "Workday is down for maintenance" in outcome.message and f"helper fill {run_id}" in outcome.message
    conn = open_db(paths, cfg)
    row = tracker_repo.get(conn, app_id)
    conn.close()
    assert row["status"] not in ("filled", "submitted_unverified", "applied")


def test_a_question_a_pick_draws_on_a_company_form_is_filled_too(repo: Path, tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """Eightfold drew a required State after Country was picked, and it stayed empty and held the submit (Boston
    Scientific, 2026-12-08): helper reads the form again after the fill and fills what appeared."""
    from helper.answers import AnswerPlan, PlannedAnswer
    from helper.runs import read_json

    (repo / "data" / "profile.yaml").write_text(SEATTLE, encoding="utf-8")
    page_file = tmp_path / "late_form.html"
    page_file.write_text("""<html><body><form id="application" onsubmit="return false">
      <div><label for="first">First name *</label><input id="first" name="first" required></div>
      <div><label for="email">Email</label><input id="email" name="email" type="email"></div>
      <div><label for="country">Country *</label>
        <select id="country" name="country" required><option value="">Select</option>
          <option>United States</option><option>Canada</option></select></div>
      <div id="state-row"></div>
      <button type="submit">Submit application</button></form>
    <script>
      document.getElementById('country').addEventListener('change', e => {
        if (e.target.value !== 'United States' || document.getElementById('state')) return;
        document.getElementById('state-row').innerHTML = '<label for="state">State *</label>'
          + '<select id="state" name="state" required><option value="">Select</option>'
          + '<option>Oregon</option><option>Washington</option></select>';
      });
    </script></body></html>""", encoding="utf-8")
    paths = Paths(repo)
    cfg = load_config(paths)
    run_id = "20261208-180000-acme-late-field"
    folder = paths.runs / run_id
    folder.mkdir(parents=True)
    pdf = paths.resumes / run_id / "AlexExample_Resume.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-1.4 test")
    questions = [FormQuestion(label="First name", field_name="generic:first", type="text", required=True),
                 FormQuestion(label="Email", field_name="generic:email", type="text", required=False),
                 FormQuestion(label="Country", field_name="generic:country", type="select", required=True,
                              options=["United States", "Canada"])]
    job = Job(url=page_file.as_uri(), ats="generic", company="Acme", role_title="Software Engineer Intern",
              description_text="x", source="page", fetched_at="now", questions=questions, apply_url=page_file.as_uri())
    write_json(folder / "job.json", job.model_dump(mode="json"))
    plan = AnswerPlan(answers=[
        PlannedAnswer(field="generic:first", label="First name", type="text", required=True, kind="auto",
                      value=PROFILE.tier1.first_name, confidence=0.95, source="profile first_name"),
        PlannedAnswer(field="generic:email", label="Email", type="text", required=False, kind="auto",
                      value="alex@example.com", confidence=0.95, source="profile email"),
        PlannedAnswer(field="generic:country", label="Country", type="select", required=True, kind="auto",
                      value="United States", confidence=0.95, source="profile country", options=["United States", "Canada"])])
    write_json(folder / "answers_plan.json", plan.model_dump(mode="json"))
    write_json(folder / "eligibility.json", {"recommendation": "build", "flags": [], "grad_date": "May 2027",
                                             "grad_date_reason": "default", "employment": "internship"})
    state = RunState(run_id=run_id, created_at="now", command="apply", url=job.url,
                     options={"run": {"projects_per_resume": 5, "bullets_per_item": 2, "grad_date": "May 2027"},
                              "result": {"pdf": f"resumes/{run_id}/AlexExample_Resume.pdf"}})
    set_step(state, "answers", "done")
    save_state(paths, state)

    import helper.apply as ap

    monkeypatch.setattr(ap, "_context", lambda *args: AnswerContext(
        profile=PROFILE, cfg=Config(), job=job, grad_date="May 2027", employment="internship", season="summer",
        season_year=2027, past_employers=["Kalini Industries"]))
    fill_run(paths, cfg, run_id, headless=True, wait_minutes=0.05, poll_seconds=0.2)
    log = {r["label"]: r for r in read_json(folder / "fill_log.json")}
    assert log["State"]["ok"] and log["State"]["value"] == "Washington", log
    assert [a["label"] for a in read_json(folder / "answers_plan.json")["answers"]] == ["First name", "Email", "Country", "State"]


def test_disneys_thank_you_wording_is_a_confirmation() -> None:  # Disney's Phenom page, 2026-12-22
    from helper.adapters.common import CONFIRMATION_RE

    assert CONFIRMATION_RE.search("Thanks Vatsal! We have all of the information we need. We will be in touch with "
                                  "you soon!")
    assert not CONFIRMATION_RE.search("We will be in touch with you soon about upcoming events.")


def test_cornerstones_successfully_applied_is_a_confirmation() -> None:  # Linde's Cornerstone page, 2026-12-25
    from helper.adapters.common import CONFIRMATION_RE

    assert CONFIRMATION_RE.search("Thank You! You have successfully applied to Generative Artificial Intelligence & "
                                  "Machine Learning Intern")
    assert not CONFIRMATION_RE.search("Once you have applied, you can track your status here.")


def test_a_window_closed_during_the_robot_check_doesnt_crash() -> None:  # IBM, 2026-12-25
    from helper import apply as ap

    class Gone:
        def locator(self, *_a, **_k):
            raise RuntimeError("Target page, context or browser has been closed")

        frames: list = []

    assert ap._robot_check(Gone()) is False


def test_a_company_forms_numbered_job_rows_get_the_resumes_jobs(monkeypatch: Any) -> None:  # IBM, 2026-12-25
    from helper import apply as ap
    from helper.answers import PlannedAnswer

    jobs = [{"company": "Northeastern University", "title": "Graduate Teaching Assistant", "start": "January 1, 2026",
             "end": "May 1, 2026", "current": False},
            {"company": "Kalini Industries", "title": "Software Development Intern", "start": "January 1, 2024",
             "end": "April 1, 2024", "current": False}]
    monkeypatch.setattr(ap, "_resume_jobs", lambda *a: jobs)

    def a(field: str, label: str, type_: str = "text", options: list[str] = [], value: Any = None) -> Any:
        return PlannedAnswer(field=field, label=label, type=type_, required=True, options=options,
                             kind="auto" if value else "unknown", value=value)

    plan = [a("generic:9017-1-0", "Company"), a("generic:9017-4-0", "Start date", "date", value="January 1, 2027"),
            a("generic:9017-5-0", "End date", "date"), a("generic:9017-2-0", "Position title"),
            a("generic:field-37", "Is current position? * Select an option", "select", ["Yes", "No"]),
            a("generic:9017-3-1", "Is current position? * Select an option", "select", ["Yes", "No"]),
            a("generic:9017-4-1", "Start date", "date", value="January 1, 2027"),
            a("generic:9040", "When can you start?", "date", value="January 1, 2027")]
    ap._job_rows(None, None, "r1", plan)
    got = {p.field: p.value for p in plan}
    assert got["generic:9017-1-0"] == "Northeastern University" and got["generic:9017-2-0"] == "Graduate Teaching Assistant"
    assert (got["generic:9017-4-0"], got["generic:9017-5-0"]) == ("January 1, 2026", "May 1, 2026")
    assert (got["generic:9017-3-1"], got["generic:9017-4-1"]) == ("No", "January 1, 2024")
    assert got["generic:9040"] == "January 1, 2027"  # his availability question stays his availability


def test_a_company_forms_numbered_school_rows_get_the_profiles_schools() -> None:  # IBM, 2026-12-25
    from types import SimpleNamespace

    from helper import apply as ap
    from helper.answers import PlannedAnswer

    schools = [SimpleNamespace(school="Northeastern University", degree="Master of Science", major="Computer Science",
                               start="September 2025", end="per_run"),
               SimpleNamespace(school="University of Mumbai", degree="Bachelor of Engineering",
                               major="Computer Engineering", start="October 2021", end="May 2025")]

    def a(field: str, label: str, type_: str = "text", options: list[str] = [], value: Any = None,
          source: str = "") -> Any:
        return PlannedAnswer(field=field, label=label, type=type_, required=False, options=options,
                             kind="auto" if value else "skip", value=value, source=source)

    kinds = ["Associate's Degree", "Bachelor's Degree", "Master's Degree", "Doctorate"]
    rows = [[(0, a("generic:37299-1-0", "Degree name", value="Master of Science")),
             (0, a("generic:37299-2-0", "Type of Degree", "select", kinds, value="Master's Degree")),
             (0, a("generic:37299-3-0", "University", value="Northeastern University")),
             (0, a("generic:37299-5-0", "Start Date", value="January 1, 2027", source="profile earliest_start_date")),
             (0, a("generic:37299-7-0", "Completed?", "select", ["Yes", "No"])),
             (1, a("generic:37299-1-1", "Degree name", value="Master of Science")),
             (1, a("generic:37299-2-1", "Type of Degree", "select", kinds, value="Master's Degree")),
             (1, a("generic:37299-3-1", "University", value="Northeastern University")),
             (1, a("generic:37299-5-1", "Start Date", value="January 1, 2027", source="profile earliest_start_date")),
             (1, a("generic:37299-4-1", "End date")),
             (1, a("generic:37299-7-1", "Completed?", "select", ["Yes", "No"])),
             (2, a("generic:37299-5-2", "Start Date", value="January 1, 2027", source="profile earliest_start_date"))]]
    ap._fill_school_rows(rows, schools, "December 2027")
    got = {p.field: p.value for _, p in rows[0]}
    assert (got["generic:37299-3-0"], got["generic:37299-5-0"], got["generic:37299-7-0"]) == (
        "Northeastern University", "September 1, 2025", "No")
    assert (got["generic:37299-1-1"], got["generic:37299-2-1"], got["generic:37299-3-1"]) == (
        "Bachelor of Engineering", "Bachelor's Degree", "University of Mumbai")
    assert (got["generic:37299-5-1"], got["generic:37299-4-1"], got["generic:37299-7-1"]) == (
        "October 1, 2021", "May 1, 2025", "Yes")
    assert got["generic:37299-5-2"] is None  # no third school: never his availability date


def test_paycor_s_titled_rows_get_the_resumes_jobs_and_the_profiles_schools(monkeypatch: Any) -> None:
    """Paycor's rows are titled sections ("2nd Previous Employer", "High School", "1st Reference"). The rules had put his
    own name and email into the references, Northeastern into High School, and his home city and availability into the
    job rows (Fishbeck, 2026-12-31)."""
    from types import SimpleNamespace

    from helper import apply as ap
    from helper.answers import PlannedAnswer

    jobs = [{"company": "Northeastern University", "title": "Graduate Teaching Assistant", "start": "January 1, 2026",
             "end": "May 1, 2026", "current": False, "location": "Seattle, WA"},
            {"company": "Kalini Industries", "title": "Machine Learning Intern", "start": "December 1, 2024",
             "end": "March 1, 2025", "current": False, "location": "Mumbai, India"}]
    schools = [SimpleNamespace(school="Northeastern University", degree="Master of Science", major="Computer Science",
                               start="September 2025", end="per_run", location="Seattle, WA"),
               SimpleNamespace(school="University of Mumbai", degree="Bachelor of Engineering",
                               major="Computer Engineering", start="October 2021", end="May 2025",
                               location="Mumbai, India")]
    monkeypatch.setattr(ap, "_resume_jobs", lambda *a: jobs)
    monkeypatch.setattr(ap, "_profile_schools", lambda *a: (schools, "May 2027"))

    plan: list[Any] = []

    def a(label: str, type_: str = "text", options: list[str] = [], value: Any = None, required: bool = False,
          field: str = "") -> None:
        plan.append(PlannedAnswer(field=field or f"generic:gnewton_section_{len(plan)}_question_10_answer", label=label,
                                  type=type_, required=required, options=options, kind="auto" if value else "skip",
                                  value=value, key="email" if value else None, source="profile" if value else ""))

    countries, states = ["Select", "India", "United States of America"], ["Select", "OH", "WA"]
    for title in ("Current or Most Recent Employer", "2nd Previous Employer", "3rd Previous Employer"):
        a(f"{title}: Job Title")
        a(f"{title}: Employer Name", value="Northeastern University")
        a(f"{title}: Country", "select", countries, value="United States of America")
        a(f"{title}: City", value="Boston")
        a(f"{title}: State or Province", "select", states, value="WA")
        a(f"{title}: Currently Employed?", "boolean", ["Yes"], value="No")
        a(f"{title}: Start Date", "date", value="January 1, 2027")
        a(f"{title}: End Date", "date")
        a(f"{title}: Rate of Pay", value="Negotiable")
        a(f"{title}: Company Phone", "phone", value="555-0100")
    yes_no = ["Yes", "No"]
    a("High School: Name of School", value="Northeastern University", required=True)
    a("High School: Graduate or GED?", "radio", yes_no, required=True)
    for title in ("College or University", "Graduate School", "Trade / Other School"):
        a(f"{title}: Name of School", value="Northeastern University")
        a(f"{title}: City and State", value="Boston")
        a(f"{title}: Major", value="Computer Science")
        a(f"{title}: Degree", value="Master of Science")
        a(f"{title}: Graduate?", "radio", yes_no, value="No")
    a("1st Reference: First Name", value="Vatsal")
    a("1st Reference: Email", "email", value="someone@example.com")
    a("1st Reference: Employer Name", value="Northeastern University")
    a("Email", "email", value="someone@example.com")  # his own box, in no titled row
    a("How did you hear about this employer: please tell us", value="Career site", field="generic:7")  # not Paycor's
    ap._job_rows(None, None, "r1", plan)  # type: ignore[arg-type]
    got = {p.label: p.value for p in plan}

    def row(title: str, *boxes: str) -> list[Any]:
        return [got[f"{title}: {b}"] for b in boxes]

    job_boxes = ("Job Title", "Employer Name", "Country", "City", "State or Province", "Currently Employed?",
                 "Start Date", "End Date", "Rate of Pay", "Company Phone")
    assert row("Current or Most Recent Employer", *job_boxes) == [
        "Graduate Teaching Assistant", "Northeastern University", "United States of America", "Seattle", "WA", None,
        "January 1, 2026", "May 1, 2026", None, None]
    assert row("2nd Previous Employer", *job_boxes) == [
        "Machine Learning Intern", "Kalini Industries", "India", "Mumbai", None, None, "December 1, 2024",
        "March 1, 2025", None, None]
    assert row("3rd Previous Employer", *job_boxes) == [None] * 10  # he has no third job
    school_boxes = ("Name of School", "City and State", "Major", "Degree", "Graduate?")
    assert row("College or University", *school_boxes) == [
        "University of Mumbai", "Mumbai, India", "Computer Engineering", "Bachelor of Engineering", "Yes"]
    assert row("Graduate School", *school_boxes) == [
        "Northeastern University", "Seattle, WA", "Computer Science", "Master of Science", "No"]
    assert row("Trade / Other School", *school_boxes) == [None] * 5
    assert row("High School", "Name of School", "Graduate or GED?") == [None, "Yes"]
    asked = next(p for p in plan if p.label == "High School: Name of School")
    assert (asked.kind, asked.required) == ("unknown", True)  # his to type
    assert row("1st Reference", "First Name", "Email", "Employer Name") == [None] * 3  # other people, never himself
    assert got["Email"] == "someone@example.com"
    assert got["How did you hear about this employer: please tell us"] == "Career site"
    # with one college section, his current school goes there
    plan.clear()
    a("College: Name of School")
    a("College: Graduate?", "radio", yes_no)
    ap._job_rows(None, None, "r1", plan)  # type: ignore[arg-type]
    assert [p.value for p in plan] == ["Northeastern University", "No"]


def test_one_paycor_row_s_answer_is_never_remembered(tmp_path: Path) -> None:  # Fishbeck, 2026-12-31
    from helper import apply as ap
    from helper.answers import PlannedAnswer

    (tmp_path / "data").mkdir()

    def box(field: str, label: str) -> Any:
        return PlannedAnswer(field=field, label=label, type="radio", required=True, options=["Yes", "No"], kind="auto",
                             value="No")

    paths = Paths(tmp_path)
    assert ap.remember(paths, [box("generic:gnewton_section_620_question_50_answer", "Graduate School: Graduate?")]) == 0
    assert ap.remember(paths, [box("generic:12", "Have you ever worked at a school: yes or no")]) == 1


def test_paylocity_school_rows_get_one_school_each() -> None:  # Midland Scientific, 2026-12-28
    """Paylocity's educationHistory.<column>.<row> boxes: its second row took his master's too (Northeastern, Computer
    Science, May 2027, United States), both rows said School Type "Other", and Northeastern said "Did you Graduate? Yes"."""
    from types import SimpleNamespace

    from helper import apply as ap
    from helper.answers import PlannedAnswer

    schools = [SimpleNamespace(school="Northeastern University", degree="Master of Science", major="Computer Science",
                               start="September 2025", end="per_run", location="Seattle, WA"),
               SimpleNamespace(school="University of Mumbai", degree="Bachelor of Engineering",
                               major="Computer Engineering", start="October 2021", end="May 2025",
                               location="Mumbai, India")]

    def a(field: str, label: str, type_: str = "text", options: list[str] = [], value: Any = None) -> Any:
        return PlannedAnswer(field=f"generic:{field}", label=label, type=type_, required=True, options=options,
                             kind="auto" if value else "unknown", value=value)

    # Paylocity's whole list: both universities got "Community College", the first with "college" in it (SetPoint,
    # 2027-01-01)
    types = ["--", "Unspecified", "High School", "Community College", "Vocational College", "College / University",
             "Graduate School", "Specialized", "Other"]
    levels = ["--", "N/A", "High School", "Associate", "Bachelor", "Master", "Doctoral", "Other"]
    countries = ["UNITED STATES", "INDIA", "CANADA"]
    plan = []
    for row in (0, 1):
        plan += [a(f"educationHistory.name.{row}", "School Name", value="Northeastern University"),
                 a(f"educationHistory.type.{row}", "School Type", "select", types, value="Other"),
                 a(f"educationHistory.areaOfStudy.{row}", "Area of Study", value="Computer Science"),
                 a(f"educationHistory.didYouGraduate.{row}", "Did you Graduate?", "select", ["Yes", "No"], value="Yes"),
                 a(f"educationHistory.degreeId.{row}", "Degree Obtained", "select", levels),
                 a(f"txt-educationHistory-graduationDate-{row}", "Graduation Date", "date", value="May 2027"),
                 a(f"educationHistory.country.{row}", "Country", "select", countries, value="UNITED STATES"),
                 a(f"educationHistory.city.{row}", "City", value="Boston")]
    groups: dict[str, list[tuple[int, Any]]] = {}
    for p in plan:
        m = ap._PAYLOCITY_ROW_RE.match(p.field)
        assert m, p.field
        groups.setdefault(m.group(1), []).append((int(m.group(3)), p))
    ap._fill_school_rows(list(groups.values()), schools, "May 2027")
    got = {p.field[8:]: p.value for p in plan}
    assert [got[f"educationHistory.{c}.0"] for c in ("name", "type", "areaOfStudy", "didYouGraduate", "degreeId",
                                                     "country", "city")] == [
        "Northeastern University", "Graduate School", "Computer Science", "No", "Master", "UNITED STATES",
        "Seattle"]
    assert [got[f"educationHistory.{c}.1"] for c in ("name", "type", "areaOfStudy", "didYouGraduate", "degreeId",
                                                     "country", "city")] == [
        "University of Mumbai", "College / University", "Computer Engineering", "Yes", "Bachelor", "INDIA", "Mumbai"]
    assert (got["txt-educationHistory-graduationDate-0"], got["txt-educationHistory-graduationDate-1"]) == (
        "May 2027", "May 2025")


def test_a_school_row_s_city_is_asked_and_graduated_comes_last() -> None:  # SetPoint's Paylocity form, 2027-01-01
    """The review page said "Boston, WA" and "Degree Obtained: Other": City was taken for his address's, already planned,
    and a "No" to "Did you Graduate?" hid the degree box before the degree went in."""
    from helper import apply as ap
    from helper.answers import PlannedAnswer
    from helper.models import FormQuestion

    def q(field: str, label: str) -> Any:
        return FormQuestion(label=label, field_name=f"generic:{field}", type="text", required=False)

    known = frozenset({"generic:public-site-address-city", ap._norm_label("City"), "generic:educationHistory.name.0",
                       ap._norm_label("School Name")})
    found = [q("public-site-address-city", "City"), q("public-candidate-work-history-address-0-city", "City"),
             q("educationHistory.name.0", "School Name"), q("educationHistory.city.0", "City"),
             q("educationHistory.city.1", "City"), q("info.nickname", "Preferred Name")]
    assert [x.field_name for x in ap._unplanned(found, known)] == [
        "generic:educationHistory.city.0", "generic:educationHistory.city.1", "generic:info.nickname"]

    rows = [PlannedAnswer(field=f"generic:educationHistory.{c}", label=c, type="text", required=False, kind="auto")
            for c in ("name.0", "didYouGraduate.0", "degreeId.0", "didYouGraduate.1", "degreeId.1", "state.1")]
    ap._graduated_last(rows)
    assert [a.field.split("History.")[1] for a in rows] == ["name.0", "degreeId.0", "degreeId.1", "state.1",
                                                            "didYouGraduate.0", "didYouGraduate.1"]


def test_paylocity_s_past_jobs_are_never_questions(monkeypatch: Any) -> None:  # PURIS, 2027-01-01
    """Its resume reader fills them and helper completes them, so Claude isn't asked for a first row's six boxes."""
    from helper import apply as ap
    from helper.answers import PlannedAnswer

    def box(field: str) -> Any:
        return PlannedAnswer(field=f"generic:{field}", label=field, type="text", required=True, kind="unknown")

    plan = [box(f) for f in ("info.firstName", "workHistory.companyName.0", "workHistory.reasonForLeaving.0",
                             "txt-workHistory-startDate-0", "public-candidate-work-history-address-1-us-state",
                             "public-site-address-city", "screener-question-0-textarea")]
    ap._job_rows(None, None, "r1", plan)  # type: ignore[arg-type]
    assert [a.field for a in plan] == ["generic:info.firstName", "generic:public-site-address-city",
                                       "generic:screener-question-0-textarea"]


def test_why_a_job_on_the_resume_ended() -> None:  # Pennon and CoxHealth, December 2026; PURIS, 2027-01-01
    from helper.apply import _why_it_ended

    assert _why_it_ended("Machine Learning Intern", "2025-03") == "The internship ended as scheduled."
    assistant = "Graduate Teaching Assistant, Data Structures and Algorithms in C"
    assert _why_it_ended(assistant, "2026-05") == "The teaching assistant appointment ended with the Spring 2026 semester."
    assert _why_it_ended(assistant, "2026-12") == "The teaching assistant appointment ended with the Fall 2026 semester."
    for title, end in (("Machine Learning Intern", "present"), ("Software Development Intern", None),
                       ("Operations Assistant", "2026-06"), ("Internal Auditor", "2026-06")):
        assert _why_it_ended(title, end) is None, title  # a job he still has, or one only he can speak for


def test_a_university_s_type_is_never_community_college() -> None:  # SetPoint, 2027-01-01
    from types import SimpleNamespace

    from helper import apply as ap
    from helper.answers import PlannedAnswer

    def chosen(degree: str, options: list[str]) -> Any:
        box = PlannedAnswer(field="generic:educationHistory.type.0", label="School Type", type="select", required=True,
                            options=options, kind="unknown")
        ap._fill_school_rows([[(0, box)]], [SimpleNamespace(school="A University", degree=degree, major="Computing",
                                                            start="September 2025", end="May 2027", location="")], "May 2027")
        return box.value

    master, bachelor = "Master of Science", "Bachelor of Engineering"
    assert chosen(master, ["High School", "College / University", "Trade / Technical", "Other"]) == "College / University"
    assert chosen(bachelor, ["Graduate School", "Community College", "University"]) == "University"
    assert chosen(bachelor, ["High School", "2 Year College", "4 Year College"]) == "4 Year College"
    assert chosen(bachelor, ["High School", "Junior College", "College"]) == "College"
    assert chosen(master, ["High School", "Community College", "Vocational College"]) is None


def test_fills_noting_accounts_at_once_lose_none_and_never_leave_half_a_file(tmp_path: Path) -> None:
    # FHLBank Topeka's fill read accounts.yaml while another fill was writing it and stopped with a YAML error, and two
    # fills that read it together could each write back without the other's account (2026-12-29)
    import threading

    from helper.apply import _accounts_file, _add_account, _update_accounts

    paths = Paths(tmp_path)
    paths.data.mkdir(parents=True, exist_ok=True)
    (paths.data / "accounts.yaml").write_text("workday:\n- workday:mockco.wd1/careers\n", encoding="utf-8")
    stop, bad = threading.Event(), []

    def reader() -> None:
        while not stop.is_set():
            try:
                yaml.safe_load((paths.data / "accounts.yaml").read_text(encoding="utf-8"))
            except yaml.YAMLError as exc:
                bad.append(exc)

    def writer(n: int) -> None:
        for i in range(25):
            _update_accounts(paths, lambda data, k=f"workday:co{n}-{i}.wd1/careers": _add_account(data, "workday", k))

    watching = threading.Thread(target=reader)
    watching.start()
    writers = [threading.Thread(target=writer, args=(n,)) for n in range(6)]
    for w in writers:
        w.start()
    for w in writers:
        w.join()
    stop.set()
    watching.join()
    assert not bad
    assert len(_accounts_file(paths)["workday"]) == 1 + 6 * 25
    assert not list(paths.data.glob("accounts.yaml.*.tmp"))
    assert not _add_account(_accounts_file(paths), "workday", "workday:mockco.wd1/careers")  # known: nothing to write


def test_an_account_s_files_belong_to_the_run_that_last_put_them_there(repo: Path, monkeypatch: Any) -> None:
    """SuccessFactors starts an application with the files the account last got (BMW, 2027-01-01), so the tracker keeps
    which run put them there. Two runs at one company fill in turn, each through apply.py."""
    from types import SimpleNamespace

    from helper import apply
    from helper.adapters import oracle

    (repo / "data" / "profile.yaml").write_text(SAMPLE, encoding="utf-8")
    paths = Paths(repo)
    cfg = load_config(paths)
    url, account = "https://mockco.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/", "mockco"
    seen: list[tuple[str, bool, bool]] = []

    def run_flow(page: Any, ctx: Any) -> Any:  # as an adapter does: asks whose files they are, then puts its own there
        letter = ctx.resume_pdf.with_name("AlexExample_CoverLetter.pdf")
        seen.append((ctx.resume_pdf.parent.name[-3:], ctx.is_own_file(account, "resume", ctx.resume_pdf),
                     ctx.is_own_file(account, "cover_letter", letter)))
        ctx.note_file(account, "resume", ctx.resume_pdf)
        ctx.note_file(account, "cover_letter", letter)
        page.close()
        page.wait_for_timeout(200)

    fake = SimpleNamespace(FlowContext=oracle.FlowContext, run_flow=run_flow, is_submit_request=lambda url, method: False)
    monkeypatch.setattr("helper.adapters.adapter_for", lambda url: fake)
    monkeypatch.setattr(apply, "_context", lambda *args: SimpleNamespace(approved=None))  # no master list here
    monkeypatch.setattr(apply, "_history", lambda *args: ([], []))
    for n in ("one", "two"):
        run_id = f"20270101-000000-mockco-{n}"
        folder, pdf = paths.runs / run_id, paths.resumes / run_id / "AlexExample_Resume.pdf"
        folder.mkdir(parents=True)
        pdf.parent.mkdir(parents=True)
        pdf.write_bytes(f"%PDF-1.4 resume {n}".encode())
        pdf.with_name("AlexExample_CoverLetter.pdf").write_bytes(f"%PDF-1.4 letter {n}".encode())
        job = Job(url=url + n, ats="oracle", company="Mockco", role_title="Data Intern", description_text="x",
                  source="page", fetched_at="now", apply_url=(FIXTURES / "oracle_apply.html").resolve().as_uri())
        write_json(folder / "job.json", job.model_dump(mode="json"))
        write_json(folder / "answers_plan.json", {"answers": []})
        conn = open_db(paths, cfg)
        app_id = tracker_repo.insert(conn, company="Mockco", role_title="Data Intern", job_url=url + n, run_id=run_id,
                                     resume_path=f"resumes/{run_id}/AlexExample_Resume.pdf")
        conn.commit()
        conn.close()
        state = RunState(run_id=run_id, created_at="now", command="apply", url=url + n, application_id=app_id,
                         options={"run": {"projects_per_resume": 5, "bullets_per_item": 2, "grad_date": "May 2027"},
                                  "result": {"pdf": f"resumes/{run_id}/AlexExample_Resume.pdf"}})
        set_step(state, "answers", "done")
        save_state(paths, state)

    def fill(n: str) -> None:
        fill_run(paths, cfg, f"20270101-000000-mockco-{n}", headless=True, wait_minutes=0.05, poll_seconds=0.2)

    fill("one")
    fill("one")  # its next window finds its own files
    fill("two")  # the other posting finds the first one's, with the same names
    fill("one")  # and the first finds the second's
    (paths.resumes / "20270101-000000-mockco-one" / "AlexExample_Resume.pdf").write_bytes(b"%PDF-1.4 built again")
    fill("one")  # a resume built again is another file
    assert seen == [("one", False, False), ("one", True, True), ("two", False, False), ("one", False, False),
                    ("one", False, True)]
    conn = open_db(paths, cfg)
    kept = json.loads(tracker_repo.get_state(conn, f"files:{account}") or "{}")
    conn.close()
    assert kept["run"].endswith("-one") and set(kept["files"]) == {"resume", "cover_letter"}
