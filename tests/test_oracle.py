"""Oracle Recruiting Cloud (Vatsal, 2026-11-19): the email step with only the application email (never the honeypot
box), Oracle's emailed code left to Vatsal, each section filled by its labels, the resume through Oracle's upload
button, and a stop at Submit."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Iterator

import pytest
import yaml

from helper.adapters import adapter_for, oracle
from helper.answers import AnswerContext, plan_answers
from helper.models import Config, FormQuestion, Job, Profile

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PROFILE = Profile.model_validate(yaml.safe_load((FIXTURES / "profile_sample.yaml").read_text(encoding="utf-8")))
POSTING = "https://mockco.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/123"


def test_links_and_routing() -> None:
    ref = oracle.parse_ref(POSTING)
    assert ref == oracle.OracleRef("mockco.fa.us2.oraclecloud.com", "en", "CX", "123")
    assert ref.apply_url == POSTING + "/apply/email"
    assert oracle.parse_ref("https://edel.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_2001/job/24969"
                            "/apply/section/2").job_id == "24969"
    # Oracle's app under a company's own domain is still Oracle's app (Dell, 2026-11-23); other company pages aren't
    assert oracle.parse_ref("https://careers.example.com/hcmUI/CandidateExperience/en/sites/CX/job/1").job_id == "1"
    assert oracle.parse_ref("https://careers.example.com/jobs/CX/job/1") is None
    assert adapter_for(POSTING) is oracle


class _Answer:
    def __init__(self, status: int, payload: Any) -> None:
        self.status_code, self.payload = status, payload

    def json(self) -> Any:
        return self.payload


class _Session:
    def __init__(self, status: int = 200, payload: Any = None) -> None:
        self.status, self.payload, self.calls = status, payload, []

    def get(self, url: str, headers: Any = None, timeout: Any = None) -> _Answer:
        self.calls.append((url, headers))
        return _Answer(self.status, self.payload)


def test_the_posting_comes_from_oracle_s_job_api_without_the_page_around_it(monkeypatch: Any) -> None:
    # Ralliant (2026-11-19): the page read took in the map credits ("OpenStreetMap" became a keyword), "Similar Jobs"
    # and "TRENDING", and found no location
    page_text = ("Software Engineering Intern (Summer 2027) TRENDING Our codebase is written in C++. "
                 "Similar Jobs APPLY NOW © MapTiler © OpenStreetMap contributors | © Oracle Corporation")
    # Honeywell (2026-11-20): the page showed Oracle's email step, whose boxes aren't the application's questions
    email_step = [FormQuestion(label="Email Address", field_name="generic:primary-email", type="text", required=True),
                  FormQuestion(label="honeypot", field_name="generic:honey-pot", type="text", required=False)]
    monkeypatch.setattr(oracle.generic, "fetch_job", lambda url, session=None: Job(
        url=url, ats="generic", company="Mockco", role_title="Software Engineering Intern (Summer 2027)",
        description_text=page_text, source="page", fetched_at="now", apply_url=url, questions=list(email_step)))
    details = {"items": [{
        "Title": "Software Engineering Intern (Summer 2027)", "PrimaryLocation": "Beaverton, OR, United States",
        "secondaryLocations": [], "ExternalDescriptionStr": "<p><strong>About the Role</strong></p><p>Our codebase is "
        "written in C++.</p>", "ExternalResponsibilitiesStr": "", "ExternalQualificationsStr": "<ul><li>Pursuing a "
        "degree in Computer Science</li></ul>", "OrganizationDescriptionStr": "<div>About Mockco</div>",
        "CorporateDescriptionStr": None}]}
    session = _Session(payload=details)
    job = oracle.fetch_job(POSTING, session)
    assert (job.company, job.location, job.ats) == ("Mockco", "Beaverton, OR, United States", "oracle")
    assert "C++" in job.description_text and "Pursuing a degree in Computer Science" in job.description_text
    assert not any(w in job.description_text for w in ("OpenStreetMap", "TRENDING", "Similar Jobs"))
    assert job.apply_url == POSTING + "/apply/email"
    assert job.questions == []  # so the run answers Oracle's questions page by page, like every Oracle run
    url, headers = session.calls[0]
    assert "/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?" in url
    assert "finder=ById;Id=%22123%22,siteNumber=CX" in url and headers == {"ora-irc-language": "en"}
    # when the API doesn't answer, the page's own text stays
    for quiet in (_Session(status=500), _Session(payload={"items": []})):
        job = oracle.fetch_job(POSTING, quiet)
        assert job.description_text == page_text and job.location is None and job.ats == "oracle"


@pytest.fixture
def page() -> Iterator[Any]:
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        context = browser.new_context()
        body = (FIXTURES / "oracle_apply.html").read_text(encoding="utf-8")
        context.route("https://mockco.fa.us2.oraclecloud.com/**",
                      lambda route: route.fulfill(status=200, content_type="text/html", body=body))
        yield context.new_page()
        browser.close()


def flow(said: list[str], pdf: Path, email: str = "alex@mockmail.test") -> Any:
    job = Job(company="Mockco", role_title="Data Intern", description_text="x", source="page", fetched_at="now",
              ats="oracle")  # as fetch_job sets it
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.citizenship = "Canada"  # the fictional sample profile has none
    profile.tier1.address.postal_code, profile.tier1.address.state = "55555", "WA"  # a ZIP past the list's first places
    eeo = profile.tier2.eeo
    eeo.race_ethnicity, eeo.hispanic_latino, eeo.disability_status = "Asian", "No", "No, I do not have a disability"
    actx = AnswerContext(profile=profile, cfg=Config(), job=job, grad_date="May 2027", employment="internship",
                         season="summer", season_year=2027)

    def ask_claude(answers: list[Any], moved_on: Any) -> None:
        for a in answers:
            if a.label.startswith("Why"):
                a.kind, a.value, a.status = "auto", "Mockco's data tools are what I want to build.", "needs_review"

    return oracle.FlowContext(company="Mockco", plan=lambda qs: plan_answers(qs, actx).answers, ask_claude=ask_claude,
                              resume_pdf=pdf, work=[], schools=[], say=said.append, pause=lambda: None,
                              credentials=oracle.Credentials(email, ""), wait_seconds=1, poll_seconds=0.2)


def test_every_section_is_filled_up_to_submit(page: Any, tmp_path: Path) -> None:
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    page.goto(POSTING)  # the posting page: the flow goes to its apply page
    result = oracle.run_flow(page, flow(said, pdf))
    rec = page.evaluate("() => window.recorded")
    assert (rec["email"], rec["honeypot"], rec["terms"]) == ("alex@mockmail.test", "", True)
    assert (rec["first"], rec["last"]) == (PROFILE.tier1.first_name, PROFILE.tier1.last_name) and rec["phone"]
    # Vertiv (2026-11-19): the country-code dropdown shares the "Phone Number" label, and the profile import box
    # would have Oracle parse the resume over the typed answers
    assert rec["code"] == "United States (+1)" and not any(c.isdigit() for c in rec["code"].replace("+1", ""))
    assert rec["imported"] == 0
    assert rec["nationality"] == "Canada"  # picked from the cx-select's grid, not just typed
    # Fortinet and Ralliant (2026-11-20): the ZIP box shows only its list's first places until a search; the profile's
    # own town is picked, not another one with the same ZIP code
    assert rec["zip"] == "55555, Springfield, Example, WA"
    # Ralliant and Honeywell (2026-11-20): a State pick after the ZIP cleared it; the State goes first now
    assert rec["state"] == "WA"
    assert (rec["auth"], rec["why"]) == ("Yes", "Mockco's data tools are what I want to build.")
    # Honeywell (2026-11-20): the race boxes were read one by one and all left blank
    assert (rec["races"], rec["hispanic"]) == (["Asian"], False)
    assert rec["disability"] == ["No, I do not have a disability and have not had one in the past"]
    # Honeywell (2026-11-20): Oracle's multi-select pills were never read; every statement is one his rules say No to
    assert rec["statements"] == ["No statements apply to me"]
    assert rec["resume"] == pdf.name  # through the Upload Resume button's file picker
    assert result.reached_review and result.account == "email entered"
    assert page.input_value("#sig") == PROFILE.tier1.full_name  # the e-signature, typed; Submit is Vatsal's
    assert rec["submitted"] is False
    assert any("click 'Submit' yourself" in s for s in said), said


def test_work_and_education_history_and_links_are_filled(page: Any, tmp_path: Path) -> None:
    # Fortinet ("You must add at least one experience and one education"), Honeywell and Vertiv (2026-11-20): entries
    # come only through Oracle's Add buttons, which helper never clicked; and "Link 1" took no link
    from helper.adapters.workday_page import SchoolEntry, WorkEntry
    from helper.dates import MonthYear

    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    ctx = flow(said, pdf)
    ctx.work = [WorkEntry(title="Software Development Intern", company="Example Corp", location="Seattle, WA",
                          start=MonthYear(2024, 5), end=MonthYear(2024, 8), current=False, description="- built things"),
                WorkEntry(title="Teaching Assistant", company="Example University", location="Seattle, WA",
                          start=MonthYear(2026, 1), end=None, current=True, description="")]
    ctx.schools = [SchoolEntry(school="Example University", degree="Master of Science", field_of_study="Computer Science",
                               start=MonthYear(2025, 9), end=MonthYear(2027, 12))]
    ctx.websites = ["https://linkedin.com/in/alex-example", "https://github.com/alex-example", ""]
    page.goto(POSTING + "/apply/documents#documents")
    result = oracle.run_flow(page, ctx)
    rec = page.evaluate("() => window.recorded")
    assert rec["experiences"] == [
        {"employer": "Example Corp", "title": "Software Development Intern", "start": "May 2024", "end": "August 2024",
         "current": False},
        {"employer": "Example University", "title": "Teaching Assistant", "start": "January 2026", "end": "",
         "current": True}]
    # the school is added though a job at the same university is listed already
    assert rec["educations"] == [{"school": "Example University", "degree": "Master's Degree",
                                  "major": "Computer Science", "start": "September 2025", "end": "December 2027"}]
    assert rec["links"] == ["https://linkedin.com/in/alex-example", "https://github.com/alex-example"]
    assert result.reached_review and not any("couldn't finish" in s for s in said), said
    # a second pass over the same page adds nothing twice
    page.goto(POSTING + "/apply/documents#documents")
    page.wait_for_selector("#timeline-add-experience-button")
    first, again = oracle._fill_history(page, ctx), oracle._fill_history(page, ctx)
    rec = page.evaluate("() => window.recorded")
    assert [r.ok for r in first] == [True, True, True] and again == []
    assert (len(rec["experiences"]), len(rec["educations"])) == (2, 1)


def test_required_fields_left_empty_are_named_before_submit(page: Any) -> None:
    # Honeywell and Ralliant (2026-11-20): helper said "stops here" while City, County and ZIP were empty; Oracle named
    # them only after SUBMIT
    page.set_content("""<div class="input-row input-row--filled"><label class="input-row__label input-row__label--required">
        State</label><input value="WA"></div>
      <div class="input-row"><label class="input-row__label input-row__label--required">City</label><input></div>
      <div class="input-row"><label class="input-row__label">Address Line 3</label><input></div>
      <div class="input-row"><label class="input-row__label input-row__label--required">Pick one</label>
        <ul role="list"><li><button class="cx-select-pill-section cx-select-pill-section--selected">A</button></li></ul></div>""")
    assert oracle._required_gaps(page) == ["City"]


def test_a_typed_signature_is_not_named_empty(page: Any) -> None:
    # JPMC (2026-11-23 and 24): the e-signature's Full Name was typed last and kept the focus, so Oracle hadn't marked
    # its row filled and helper said "These required fields look empty: Full Name"; a search box still needs its pick
    page.set_content("""<div class="input-row"><label class="input-row__label input-row__label--required">Full Name
        </label><input name="fullName" value="Alex Example"></div>
      <div class="input-row"><label class="input-row__label input-row__label--required">City</label>
        <input role="combobox" value="Sea"></div>""")
    page.focus("input[name=fullName]")
    assert oracle._required_gaps(page) == ["City"]
    assert page.evaluate("() => document.activeElement.tagName") == "BODY"


def test_a_box_oracle_locked_with_its_value_is_left_alone(page: Any) -> None:
    # Vertiv and Ralliant (2026-11-20): the email Oracle verified sits in a read-only box; helper waited 30 seconds to
    # type into it, then said "These required fields look empty: Email Address"
    page.set_content("""<div class="input-row" data-helper-key="generic:email"><label class="input-row__label
        input-row__label--required">Email Address</label><input type="email" readonly value="alex@mockmail.test"></div>
      <div class="input-row" data-helper-key="generic:city"><label class="input-row__label input-row__label--required">
        City</label><input></div>""")
    assert oracle._required_gaps(page) == ["City"]
    assert oracle._locked(page.main_frame, "generic:email") and not oracle._locked(page.main_frame, "generic:city")


def test_oracle_s_planned_outage_page_says_so(page: Any) -> None:
    # Honeywell (2026-11-20): the maintenance page was reported as "couldn't find a Next button"
    page.set_content("<h1>Planned Outage</h1><p>The Oracle Cloud Fusion Applications service you are trying to access "
                     "is currently undergoing scheduled maintenance. Rest assured, the service will be restored once "
                     "the maintenance is complete.</p>")
    assert oracle._stage(page) == "outage"
    # a posting that asks for outage experience is no outage
    page.set_content("<div class='apply-flow'><h2>Plant Engineer</h2><p>Support planned outage work and scheduled "
                     "maintenance.</p><input name='x'></div>")
    assert oracle._stage(page) != "outage"


def test_the_fill_summary_names_the_site_signed_in_to() -> None:
    from helper.apply import _flow_summary

    result = oracle.FlowResult()
    result.account = "email entered"
    assert "Oracle sign-in: email entered." in _flow_summary(result, [], 1, "oracle")  # Ralliant's said "Workday account"
    assert "Workday account: email entered." in _flow_summary(result, [], 1, "workday")
    result.reached_review = True  # Stantec, 2026-11-23: an Oracle run said "Reached Workday's Review page"
    assert "Workday" not in _flow_summary(result, [], 1, "oracle")
    assert "Reached Workday's Review page." in _flow_summary(result, [], 1, "workday")


def test_a_field_that_filled_on_a_later_try_is_not_reported_unfilled() -> None:  # RTX's resume, 2026-12-08
    from helper.adapters.common import FieldResult
    from helper.apply import _flow_summary

    result = oracle.FlowResult()
    result.results = [FieldResult("workday:resume", "Resume/CV", False, "VatsalPatel_Resume.pdf", "the upload didn't finish"),
                      FieldResult("workday:jobTitle", "Job Title", False, "Teaching Assistant", "not found"),
                      FieldResult("workday:resume", "Resume/CV", True, "VatsalPatel_Resume.pdf"),
                      FieldResult("workday:jobTitle", "Job Title", True, "Software Development Intern")]
    summary = _flow_summary(result, [], 1, "workday")
    assert "Filled 2 of 3 field(s)." in summary
    assert "Resume/CV" not in summary
    assert "NOT filled: Job Title: not found" in summary  # another entry's box, not a retry of the same one


def test_an_entry_oracle_marks_invalid_is_finished(page: Any, tmp_path: Path) -> None:
    # Vertiv (2026-11-20): an education entry carried over without its Degree: "The Degree field is required."
    from helper.adapters.workday_page import SchoolEntry
    from helper.dates import MonthYear

    page.set_content("""<div class="beautiful-timeline-item beautiful-timeline-item--educations__1
          beautiful-timeline-item--invalid">Example University<button class="beautiful-timeline-item__edit-icon"
          id="edit">edit</button></div><div id="form"></div>
      <script>
        document.getElementById('edit').addEventListener('click', () => {
          document.getElementById('form').innerHTML = `<div class="standard-apply-flow-timeline-form"><div
            class="timeline-form-content"><form><div class="input-row"><label for="deg">Degree *</label>
            <select id="deg"><option value=""></option><option>Bachelor's Degree</option><option>Master's Degree</option>
            </select></div><div class="input-row input-row--filled"><label for="sch">School</label>
            <input id="sch" value="Example University"></div></form></div><div class="timeline-form-footer"><button
            class="button save-btn" type="button">Done</button></div></div>`;
          document.querySelector('.save-btn').addEventListener('click', () => {
            if (!document.getElementById('deg').value) return;
            window.saved = {degree: document.getElementById('deg').value, school: document.getElementById('sch').value};
            document.getElementById('form').innerHTML = '';
          });
        });
      </script>""")
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    ctx = flow([], pdf)
    ctx.schools = [SchoolEntry(school="Example University", degree="Master of Science", field_of_study="Computer Science",
                               start=MonthYear(2025, 9), end=MonthYear(2027, 12))]
    results = oracle._fill_history(page, ctx)
    assert [(r.ok, r.value) for r in results] == [(True, "completed")], results
    assert page.evaluate("() => window.saved") == {"degree": "Master's Degree", "school": "Example University"}


def test_oracle_s_diversity_groups_are_one_question_each(page: Any) -> None:
    # Honeywell, Ralliant, Vertiv and Fortinet (2026-11-20): the race boxes have no name, so each race was its own
    # question; each disability radio names its own option, so the question read as its first option
    page.goto(POSTING + "/apply/email#questions")
    questions = {q.label: q for q in oracle.generic.discover(page.main_frame)}
    race = questions["Select the races you identify with."]
    assert (race.type, race.options) == ("multi_select", ["American Indian or Alaska Native", "Asian",
                                                          "Black or African American", "White"])
    disability = questions["Do you have a disability?"]
    assert disability.type == "radio" and disability.options[1].startswith("No, I do not have a disability")
    assert questions["I am Hispanic or Latino."].type == "boolean"  # a group of one box keeps the box's own words
    assert not {"Asian", "White", "Yes, I have a disability, or have had one in the past"} & set(questions)


def test_a_hidden_terms_box_is_ticked_through_oracle_s_styled_box(page: Any, tmp_path: Path) -> None:
    # Fortinet (2026-11-19): helper looked only at visible boxes, so Oracle answered "You need to agree to the terms
    # and conditions" and the window was handed over at the first step
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    page.goto(POSTING + "/apply/email#hidden-terms")
    result = oracle.run_flow(page, flow(said, pdf))
    rec = page.evaluate("() => window.recorded")
    assert rec["terms"] is True and not rec["menu"]  # the site menu's checkbox stays as it was
    assert not rec.get("dialog")  # the privacy statement link inside the label wasn't clicked
    assert result.reached_review and not any("didn't take the email" in s for s in said), said


def test_oracle_s_idle_check_is_answered_while_helper_waits(page: Any, tmp_path: Path) -> None:
    # Ralliant and Vertiv (2026-11-19): half an hour at Submit brought "Are You Still With Us?". helper took the dialog
    # for a new page and filled the form again, and Oracle signed out under it ("couldn't find a Next button")
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    ctx = flow(said, pdf)
    ctx.wait_seconds = 3

    def ask_claude(answers: list[Any], moved_on: Any) -> None:  # like apply.py's wait: the page is watched meanwhile
        if not any(a.label.startswith("Why") for a in answers):
            return
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            if moved_on():
                return
            time.sleep(0.2)
        for a in answers:
            if a.label.startswith("Why"):
                a.kind, a.value, a.status = "auto", "Mockco's data tools are what I want to build.", "needs_review"

    ctx.ask_claude = ask_claude
    page.goto(POSTING + "/apply/email#idle")
    result = oracle.run_flow(page, ctx)
    rec = page.evaluate("() => window.recorded")
    assert rec.get("kept") == 2 and not rec.get("signedOut"), rec  # once while Claude answered, once at Submit
    assert rec["why"] == "Mockco's data tools are what I want to build."
    assert result.reached_review and sum("helper stops here" in s for s in said) == 1, said
    assert not any("couldn't find a Next button" in s for s in said), said
    assert oracle._NEXT_RE.search("Continue") and not oracle._NEXT_RE.search("Continue Working")


def test_oracle_s_profile_page_after_submit_is_the_confirmation(page: Any, tmp_path: Path) -> None:
    # Ralliant (2026-11-20): after Vatsal's SUBMIT, Oracle showed "Saving job application info" and his profile page;
    # helper read neither as a confirmation and logged "not submitted" when the window closed
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    ctx = flow(said, pdf)
    ctx.wait_seconds = 12
    page.goto(POSTING + "/apply/email#profile")
    result = oracle.run_flow(page, ctx)
    assert page.evaluate("() => window.recorded.submitted") and page.url.endswith("/my-profile")
    assert result.reached_review and oracle.is_confirmation(page), said
    assert sum("helper stops here" in s for s in said) == 1, said
    assert not any("Paused for you" in s for s in said), said


def test_oracle_s_code_after_submit_is_typed_in_before_it_counts_as_sent(page: Any, tmp_path: Path) -> None:
    # Oceaneering (2026-12-25): after SUBMIT, Oracle showed "Saving job application info" and then "Confirm Your
    # Identity"; helper logged that page as the confirmation and closed the window, and the application stayed a draft
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    asked: list[str] = []
    ctx = flow(said, pdf)
    ctx.wait_seconds, ctx.submit, ctx.on_submit_click = 12, True, lambda: None
    ctx.from_email = lambda kind, since, host: asked.append(kind) or "482913"
    page.goto(POSTING + "/apply/email#code-after")
    oracle.run_flow(page, ctx)
    assert asked == ["oracle"], said  # the code after SUBMIT is read and typed in
    assert page.evaluate("() => window.recorded.submitted") and page.url.endswith("/my-profile"), said
    assert oracle.is_confirmation(page), said


def test_oracle_s_code_page_after_submit_is_not_the_confirmation(page: Any, tmp_path: Path) -> None:
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    ctx = flow(said, pdf)
    ctx.wait_seconds, ctx.submit, ctx.on_submit_click = 4, True, lambda: None  # no Gmail: the code is his
    page.goto(POSTING + "/apply/email#code-after")
    oracle.run_flow(page, ctx)
    assert not page.evaluate("() => window.recorded.submitted"), said
    assert not oracle.is_confirmation(page), said
    assert any("Oracle emailed you a verification code" in s for s in said), said


def test_a_run_vatsal_said_to_send_clicks_submit_once(page: Any, tmp_path: Path) -> None:
    # Vatsal, 2026-12-07: "submit these ... auto submit" (GM Financial); helper otherwise stops at Oracle's Submit
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    clicks: list[int] = []
    ctx = flow(said, pdf)
    ctx.wait_seconds, ctx.submit, ctx.on_submit_click = 12, True, lambda: clicks.append(1)
    page.goto(POSTING)
    result = oracle.run_flow(page, ctx)
    assert page.evaluate("() => window.recorded.submitted") and clicks == [1], said
    assert result.reached_review and any("helper clicks 'Submit' once" in s for s in said), said
    assert not any("helper stops here" in s for s in said), said


def test_a_submit_oracle_refuses_is_never_clicked_again(page: Any, tmp_path: Path) -> None:
    # GM Financial (2026-12-07): Oracle refused SUBMIT and showed the questions page; helper filled its way back and
    # clicked SUBMIT three times (rule 10)
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    clicks: list[int] = []
    ctx = flow(said, pdf)
    ctx.wait_seconds, ctx.submit, ctx.on_submit_click = 2, True, lambda: clicks.append(1)
    page.goto(POSTING + "/apply/email#refuse")
    oracle.run_flow(page, ctx)
    assert page.evaluate("() => window.recorded.submits") == 1 and clicks == [1], said
    assert sum("helper clicks 'Submit' once" in s for s in said) == 1, said
    assert any("helper stops here" in s for s in said), said  # the second time at Submit, it's Vatsal's


def test_a_redrawn_submit_page_is_not_filled_again(page: Any, tmp_path: Path) -> None:
    # Vertiv (2026-11-20): Oracle redrew a section while Vatsal reviewed at SUBMIT; helper took it for a new page,
    # asked Claude again and filled it again, which could undo what he had changed
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    ctx = flow(said, pdf)
    ctx.wait_seconds = 3
    page.goto(POSTING + "/apply/email#redraw")
    result = oracle.run_flow(page, ctx)
    assert page.locator("h3", has_text="Disability Information").count() == 1  # the redraw happened
    assert result.reached_review and sum("helper stops here" in s for s in said) == 1, said
    assert not page.evaluate("() => window.recorded.submitted")  # and nobody clicked SUBMIT


def test_fields_that_appear_after_filling_are_filled_too(page: Any, tmp_path: Path) -> None:
    # TI (2026-12-01): the address block showed only after helper filled the page, so Address Line 1, ZIP Code, City,
    # State and County were left empty at SUBMIT
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    page.goto(POSTING + "/apply/email#late-address")
    result = oracle.run_flow(page, flow(said, pdf))
    rec = page.evaluate("() => window.recorded")
    assert rec["street"] == PROFILE.tier1.address.street, said
    assert result.reached_review and rec["submitted"] is False
    assert not any("look empty" in s for s in said), said


def test_a_job_search_page_says_oracle_left_the_application(page: Any, tmp_path: Path) -> None:
    # Ralliant (2026-11-20): Oracle ended a 13-hour session and showed its job search; helper said "couldn't find a
    # Next button"
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    page.goto(POSTING + "/apply/email")
    page.evaluate("""() => { history.replaceState(null, '', '/hcmUI/CandidateExperience/en/sites/CX/requisitions');
      document.body.innerHTML = '<h1>Search Jobs</h1><input placeholder="Job title, skill, keyword"><p>378 Open Jobs</p>'; }""")
    oracle.run_flow(page, flow(said, pdf))
    assert any("Oracle left the application" in s for s in said), said
    assert not any("couldn't find a Next button" in s for s in said), said


def test_the_welcome_back_prompt_is_not_a_confirmation(page: Any) -> None:
    # Ralliant (2026-11-19): a returning candidate's form opens with this, long before anything is sent
    page.set_content("<h2>You're all set, Alex!</h2><p>Welcome Back</p><p>We've got your profile from 12/31/1969 and "
                     "we loaded it into this application form. Do you want to use this profile, or import your data "
                     "from Indeed?</p><button>Use My Profile</button><button>Import Profile from Indeed</button>")
    assert not oracle.is_confirmation(page)
    page.set_content("<h1>Thank you for applying</h1><p>Your application was submitted.</p>")
    assert oracle.is_confirmation(page)


def test_oracle_s_emailed_code_is_left_to_vatsal(page: Any, tmp_path: Path) -> None:
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    page.goto(POSTING + "/apply/email#code")
    oracle.run_flow(page, flow(said, pdf))
    assert any("Oracle emailed you a verification code" in s for s in said), said
    assert page.input_value("#pin") == ""  # helper never types the code
    assert page.evaluate("() => window.recorded.first") is None  # nothing past the code step


def test_oracle_s_emailed_code_is_read_from_gmail_and_typed_in_once(page: Any, tmp_path: Path) -> None:
    # Vatsal, 2026-11-27: helper reads the code from Gmail; asked by this tenant's host, typed only into the code box
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    asked: list[tuple[str, str]] = []
    ctx = flow(said, pdf)
    ctx.from_email = lambda kind, since, host: asked.append((kind, host)) or "482913"
    page.goto(POSTING + "/apply/email#code")
    oracle.run_flow(page, ctx)
    assert asked == [("oracle", "mockco.fa.us2.oraclecloud.com")]
    assert any("Oracle took it" in s for s in said), said
    assert not any("482913" in s for s in said)  # the code is never shown
    assert page.evaluate("() => window.recorded.first") is not None  # the application went on past the code step


def test_the_email_is_typed_only_on_oracle_s_own_page(tmp_path: Path) -> None:
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        page = browser.new_page()
        page.set_content((FIXTURES / "oracle_apply.html").read_text(encoding="utf-8"))  # not an oraclecloud.com page
        said: list[str] = []
        ctx = flow(said, tmp_path / "r.pdf")
        ctx.wait_seconds = 0.5
        oracle._email_step(page, ctx, oracle.FlowResult())
        assert page.input_value("#primary-email-0") == ""
        assert any("type your email in the window" in s for s in said), said
        browser.close()


def test_the_page_is_read_once_oracle_has_drawn_it(page: Any, tmp_path: Path) -> None:
    # Vertiv (2026-11-19): the first look found only Oracle's empty shell and handed the window over
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    page.goto(POSTING + "/apply/email#slow")
    result = oracle.run_flow(page, flow(said, pdf))
    assert result.reached_review and not any("couldn't find a Next button" in s for s in said), said


def test_the_email_step_is_waited_for_when_another_box_comes_first(page: Any, tmp_path: Path) -> None:
    # Oceaneering (2026-12-25): its chat box came first, helper read the email step as a form page, and the terms box
    # was left to Vatsal
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    page.goto(POSTING + "/apply/email#chat-first")
    result = oracle.run_flow(page, flow(said, pdf))
    assert page.evaluate("() => window.recorded.terms") and result.account == "email entered", said
    assert result.reached_review and not any("Paused for you" in s for s in said), said


def test_a_submit_button_oracle_draws_again_is_waited_for(page: Any, tmp_path: Path) -> None:
    # Staples (2026-12-02): "couldn't find a Next button" after filling a page whose Submit was there before
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    page.goto(POSTING + "/apply/email#blink")
    result = oracle.run_flow(page, flow(said, pdf))
    assert result.reached_review and not any("couldn't find a Next button" in s for s in said), said
    assert any("click 'Submit' yourself" in s for s in said), said


def test_a_page_with_no_way_on_is_saved_for_tuning(page: Any, tmp_path: Path, monkeypatch: Any) -> None:
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    monkeypatch.setattr(oracle, "DEBUG_DIR", tmp_path)
    monkeypatch.setattr(oracle, "PAGINATION_WAIT_MS", 1000)
    page.goto(POSTING + "/apply/email#no-submit")
    result = oracle.run_flow(page, flow(said, pdf))
    assert not result.reached_review and any("couldn't find a Next button" in s for s in said), said
    assert "Review and Submit" in (tmp_path / "oracle_page_stuck.html").read_text(encoding="utf-8")


def test_a_site_named_for_a_division_takes_the_posting_s_own_employer_name() -> None:
    # Honeywell (2026-11-20): its Oracle site is "Aerospace", so the runs, tracker and list said "Aerospace", and the
    # earlier-applications note matched GE Aerospace and Heart Aerospace
    text = ("Join Honeywell Aerospace. At Honeywell Aerospace we build the future of flight. Honeywell Aerospace "
            "Technologies serves pilots. Interns at Honeywell Aerospace grow fast. About Aerospace programs.")
    assert oracle.fuller_employer("Aerospace", text) == "Honeywell Aerospace"
    # a sentence's own words are no part of a name, and a full name stays
    assert oracle.fuller_employer("Ralliant", "About Ralliant. At Ralliant we test. Ralliant builds. Join Ralliant.") \
        == "Ralliant"
    assert oracle.fuller_employer("Vertiv Holdings", "Vertiv Holdings and More Vertiv Holdings") == "Vertiv Holdings"
    assert oracle.fuller_employer("Fortinet", "Fortinet is hiring.") == "Fortinet"
    # Akamai, 2026-12-15: its Oracle site is "Akamai Career Site"; the tracker and Notion read that as the company
    assert oracle._without_site_words("Akamai Career Site") == "Akamai"
    assert oracle._without_site_words("Dell - Careers") == "Dell"
    assert oracle._without_site_words("Careers") == "Careers"  # only site words: left as it is
    assert oracle._without_site_words("Honeywell Aerospace") == "Honeywell Aerospace"
    # INL, 2026-12-22: its intern site is "Search Jobs - INL Interns", and the posting spells the acronym out
    assert oracle._without_site_words("Search Jobs - INL Interns") == "INL"
    text = ("Idaho National Laboratory (INL) is seeking an Embedded Software Engineering Intern. INL is a science-based "
            "national laboratory.")
    assert oracle.spelled_out("INL", text) == "Idaho National Laboratory"
    assert oracle.spelled_out("INL", "Join Idaho National Laboratory (INL) today") == "Idaho National Laboratory"
    assert oracle.spelled_out("IBM", "We are IBM. International Business Machines (IBM) builds") == \
        "International Business Machines"  # never the sentence before it
    assert oracle.spelled_out("XYZ", "Some Other Words (XYZ)") == "XYZ"  # initials that don't match
    assert oracle.spelled_out("Fortinet", "Fortinet Inc (Fortinet)") == "Fortinet"  # not an acronym


def test_a_company_domain_and_a_lettered_job_id_are_oracle() -> None:  # Dell, 2026-11-23
    ref = oracle.parse_ref("https://enterpriseplatform.dell.com/hcmUI/CandidateExperience/en/sites/careers/job/"
                           "R271283/?utm_medium=jobshare")
    assert ref is not None and (ref.host, ref.site, ref.job_id) == ("enterpriseplatform.dell.com", "careers", "R271283")
    assert oracle.is_oracle_page("https://enterpriseplatform.dell.com/hcmUI/CandidateExperience/en/sites/careers/"
                                 "job/R271283/apply/email")
    # the email still goes only into Oracle's app, never a company page around it
    assert not oracle.is_oracle_page("https://www.dell.com/careers/login")
    assert oracle.parse_ref("https://www.dell.com/careers/job/R271283") is None


def test_a_profile_landing_counts_only_after_the_submit_page() -> None:  # Dell, 2026-11-23
    # Vatsal went back to a section from SUBMIT, then submitted; Oracle showed his profile and helper logged "closed"
    class Page:
        url = "https://enterpriseplatform.dell.com/hcmUI/CandidateExperience/en/sites/careers/my-profile"

    before, after = Page(), Page()
    assert not oracle._landed_after_submit(before)  # a returning candidate's profile before any SUBMIT isn't it
    oracle._AT_SUBMIT.add(id(after))
    assert oracle._landed_after_submit(after) and id(after) in oracle._SUBMITTED


def test_oracle_s_quick_apply_chooser_goes_to_the_form(page: Any, tmp_path: Path) -> None:
    # WM (2026-12-01): "Let's make this quick" (resume import, Indeed, or "manually fill out your application") has no
    # Next button, so helper stopped there
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    said: list[str] = []
    page.goto(POSTING + "/apply/email#quick")
    result = oracle.run_flow(page, flow(said, pdf))
    rec = page.evaluate("() => window.recorded")
    assert rec.get("manually") is True, said
    assert not any("couldn't find a Next button" in s for s in said), said
    assert result.reached_review and rec["submitted"] is False


def test_an_experience_entry_shown_on_the_page_takes_the_resumes_first_job(page: Any, tmp_path: Path) -> None:
    # WM's quick apply (2026-12-01): its first Experience entry sits right on the page, so the page rules filled it,
    # with his own email and phone in Supervisor Email and Phone and his start month in the job's Start Date
    from helper.adapters.workday_page import WorkEntry
    from helper.dates import MonthYear

    months = "<option></option>" + "".join(f"<option>{m}</option>" for m in ("January", "March", "December"))
    years = "<option></option>" + "".join(f"<option>{y}</option>" for y in (2024, 2025, 2026))
    row = lambda i, words, control: (f'<div class="input-row"><label class="input-row__label" for="{i}">{words}</label>'
                                     f'{control}</div>')  # noqa: E731
    page.set_content(f"""<div class="apply-flow-block"><h3 class="apply-flow-block__title">Experience</h3>
        {row('emp', 'Employer Name', '<input id="emp">')}{row('jt', 'Job Title', '<input id="jt">')}
        {row('sm', 'Start Date Month', f'<select id="sm">{months}</select>')}
        {row('sy', 'Start Date Year', f'<select id="sy">{years}</select>')}
        {row('em', 'End Date Month', f'<select id="em">{months}</select>')}
        {row('ey', 'End Date Year', f'<select id="ey">{years}</select>')}
        {row('ctry', 'Employer Country', '<input id="ctry">')}
        {row('sn', 'Supervisor Name', '<input id="sn">')}{row('stt', 'Supervisor Title', '<input id="stt">')}
        {row('se', 'Supervisor Email', '<input id="se" type="email">')}{row('sp', 'Supervisor Phone', '<input id="sp">')}
        </div>
      <div class="apply-flow-block"><h3 class="apply-flow-block__title">Application Questions</h3>
        {row('q1', 'Why Mockco?', '<textarea id="q1"></textarea>')}</div>""")
    said: list[str] = []
    ctx = flow(said, tmp_path / "r.pdf")
    ctx.work = [WorkEntry(title="Teaching Assistant", company="Example University", location="Seattle, WA",
                          start=MonthYear(2026, 1), end=MonthYear(2026, 3), current=False, description=""),
                WorkEntry(title="Machine Learning Intern", company="Example Corp", location="Mumbai, India",
                          start=MonthYear(2024, 12), end=MonthYear(2025, 3), current=False, description="")]
    out = oracle.FlowResult()
    root = page.main_frame
    rest = oracle._fill_inline_entries(root, ctx, out, oracle._page_questions(root))
    assert [q.label for q in rest] == ["Why Mockco?"]
    value = lambda i: page.eval_on_selector(f"#{i}", "e => e.value")  # noqa: E731
    assert [value(i) for i in ("emp", "jt", "sm", "sy", "em", "ey")] == [
        "Example University", "Teaching Assistant", "January", "2026", "March", "2026"]
    assert [value(i) for i in ("sn", "stt", "se", "sp")] == ["", "", "", ""]


def test_an_open_entry_forms_boxes_are_not_page_questions(page: Any) -> None:
    page.set_content("""<div class="standard-apply-flow-timeline-form">
        <label for="se">Supervisor Email</label><input id="se" type="email">
        <button class="button save-btn">Done</button></div>
      <label for="ph">Phone Number</label><input id="ph" type="tel">""")
    assert [q.label for q in oracle._page_questions(page.main_frame)] == ["Phone Number"]


def test_supervisor_and_reason_boxes_take_nothing_from_the_job() -> None:
    from helper.adapters.workday_page import WorkEntry
    from helper.dates import MonthYear

    job = WorkEntry(title="Teaching Assistant", company="Example University", location="Seattle, WA",
                    start=MonthYear(2026, 1), end=None, current=True, description="")
    for label in ("Supervisor Title", "Supervisor Name", "Supervisor Email", "Supervisor Phone", "Reason for Leaving",
                  "Achievements", "OK to Contact Supervisor"):
        assert oracle._entry_value(label, [], "experience", job) is None, label
    assert oracle._entry_value("Job Title", [], "experience", job) == "Teaching Assistant"
    assert oracle._entry_value("Employer Name", [], "experience", job) == "Example University"


def test_a_field_of_study_list_without_his_field_takes_computer_science() -> None:  # Vatsal, 2026-12-02
    from helper.adapters.workday_page import SchoolEntry
    from helper.dates import MonthYear

    school = SchoolEntry("University of Mumbai", "Bachelor of Engineering", "Computer Engineering",
                         MonthYear(2021, 8), MonthYear(2025, 5))
    assert oracle._entry_value("Field of Study", ["Computer Science", "Electrical Engineering"], "education",
                               school) == "Computer Science"
    assert oracle._entry_value("Major", ["Computer Engineering", "Computer Science"], "education",
                               school) == "Computer Engineering"
    assert oracle._entry_value("Field of Study", [], "education", school) == "Computer Engineering"  # a text box


def test_the_street_is_filled_after_the_other_address_parts() -> None:
    # CORSAIR (2026-12-19): City, State, ZIP and County filled after the address search emptied Address Line 1
    from types import SimpleNamespace

    from helper.adapters.oracle import _street_last

    keys = ["address_country", "address_street", "address_line2", "address_city", "address_zip", "years", "address_county"]
    answers = [SimpleNamespace(key=k) for k in keys]
    assert [a.key for a in _street_last(answers)] == ["address_country", "address_line2", "address_city", "address_zip",
                                                      "years", "address_county", "address_street"]
    alone = [SimpleNamespace(key="address_street"), SimpleNamespace(key="years")]
    assert _street_last(alone) == alone


def test_a_link_box_out_of_sight_is_skipped_quickly(page: Any, tmp_path: Path) -> None:
    # Manitowoc and First Solar (2026-12-25): "Link 1" waited 30 seconds, failed, and held a submit Vatsal had asked for
    import time

    ctx = flow([], tmp_path / "r.pdf")
    ctx.websites = ["https://example.com/portfolio"]
    page.set_content("<div style='display:none'><input name='siteLink-1' type='url'></div>")
    start = time.monotonic()
    results = oracle._fill_links(page, ctx)
    assert time.monotonic() - start < 5 and not [r for r in results if not r.ok], results


def test_an_answer_over_oracles_late_character_limit_is_drafted_again(page: Any, tmp_path: Path) -> None:
    # MAPEI (2026-12-25): "Enter a maximum of 200 characters." showed under the career question only once its
    # 552-character draft was in, and Oracle refused SUBMIT
    from types import SimpleNamespace

    from helper.answers import PlannedAnswer

    page.set_content("""<div class="input-row"><label for="t">Would you please share some details about your future
      career aspirations?</label><textarea id="t" data-helper-key="generic:300000069398556"></textarea>
      <p class="input-row__validation">Enter a maximum of 200 characters.<span> (1 out of 1 issues)</span></p></div>""")
    long = PlannedAnswer(field="generic:300000069398556", label="Would you please share some details about your future "
                         "career aspirations?", type="textarea", required=True, kind="auto", value="x" * 552,
                         source="Claude draft")
    page.fill("#t", long.value)
    asked: list[Any] = []

    def ask(answers: list[Any], moved: Any) -> None:
        asked.extend((a.field, a.max_length) for a in answers)
        for a in answers:
            a.kind, a.value = "auto", "A shorter answer that fits."

    said: list[str] = []
    ctx = SimpleNamespace(say=said.append, ask_claude=ask, resume_pdf=tmp_path / "r.pdf", pause=lambda: None)
    out = SimpleNamespace(results=[])
    oracle._redraft_too_long(page, ctx, out, [long], "sig")
    assert asked == [("generic:300000069398556", 200)], said
    assert page.input_value("#t") == "A shorter answer that fits."
    assert long.max_length == 200


def test_an_address_line_emptied_by_later_boxes_is_picked_again_last(page: Any, tmp_path: Path) -> None:
    # MAPEI (2026-12-26): Address Line 1 was empty at SUBMIT though helper had picked a suggestion: picking a place box
    # again afterwards had emptied it
    from types import SimpleNamespace

    from helper.answers import PlannedAnswer

    page.set_content("""<div class="input-row" data-helper-key="generic:addressLine1"><label for="a1">Address Line 1</label>
      <input id="a1" name="addressLine1" role="combobox" aria-autocomplete="list" aria-controls="a1-list"
        aria-invalid="false" class="cx-select-input cx-select-input--auto-suggest"></div><ul id="a1-list" role="listbox"></ul>
      <script>
        const box = document.getElementById('a1'), list = document.getElementById('a1-list');
        box.addEventListener('input', () => {
          box.setAttribute('aria-invalid', 'true');
          list.innerHTML = /springfield/i.test(box.value)
            ? '<li role="option">1200 EXAMPLE AVE NE, SPRINGFIELD, STATE, 00000</li>' : '';
          list.querySelectorAll('li').forEach(li => li.addEventListener('click', () => {
            box.value = '1200 EXAMPLE AVE NE'; list.innerHTML = ''; box.setAttribute('aria-invalid', 'false'); }));
        });
      </script>""")
    street = PlannedAnswer(field="generic:addressLine1", label="Address Line 1", type="text", required=True,
                           kind="auto", key="address_street", value="1200 Example Ave NE", confidence=1.0,
                           source="profile address", match_hint="Springfield 00000")
    said: list[str] = []
    ctx = SimpleNamespace(say=said.append, resume_pdf=tmp_path / "r.pdf", pause=lambda: None)
    out = SimpleNamespace(results=[])
    oracle._street_again(page, ctx, out, [street])  # empty: picked again
    assert page.input_value("#a1") == "1200 EXAMPLE AVE NE" and page.get_attribute("#a1", "aria-invalid") == "false"
    assert any("Oracle took it" in s for s in said) and not any("00000" in s or "1200" in s for s in said), said
    said.clear()
    oracle._street_again(page, ctx, out, [street])  # filled and valid: left alone
    assert said == []


_INL_BLOCKS = """<h2>Documents</h2>BLOCKS<script>document.querySelectorAll('input').forEach(i => i.onchange = () => {
  i.closest('.apply-flow-block').insertAdjacentHTML('beforeend', [...i.files].map(f => `<p>${f.name}</p>`).join('')); });</script>"""


def _inl_block(title: str, kind: str = "document-types-upload-button") -> str:
    return (f"<div class='apply-flow-block'><div class='apply-flow-block__region' aria-label='{title} '><p>{title}</p>"
            f"<{kind}><p>Drop attachment here</p><input type='file' multiple></{kind}></div></div>")


def test_a_transcript_goes_in_the_form_s_own_block_for_it(page: Any, tmp_path: Path) -> None:
    """INL (seen 2027-01-01): "Unofficial Transcript/Course Schedule", a block whose file box has no name of its own."""
    files = [tmp_path / "Alex Transcript.pdf", tmp_path / "Alex Undergrad.pdf"]
    for f in files:
        f.write_bytes(b"%PDF-1.4 test")
    resume = _inl_block("Resume, Cover Letter and Other Documents", "resume-upload-button")
    own, other = _inl_block("Unofficial Transcript/Course Schedule"), _inl_block("Other Documents")
    put = "() => Object.fromEntries([...document.querySelectorAll('input')].map(i => [i.closest('[aria-label]')." \
          "getAttribute('aria-label').trim(), [...i.files].map(f => f.name)]).filter(x => x[1].length))"
    ctx = flow([], tmp_path / "r.pdf")
    for blocks, where in ((resume + other + own, "Unofficial Transcript/Course Schedule"), (resume + other, "Other Documents")):
        page.set_content(_INL_BLOCKS.replace("BLOCKS", blocks))
        ctx.transcripts = files
        (result,) = oracle._upload_transcripts(page, ctx)
        assert (result.ok, result.label) == (True, where)
        assert page.evaluate(put) == {where: ["Alex Transcript.pdf", "Alex Undergrad.pdf"]}
    page.set_content(_INL_BLOCKS.replace("BLOCKS", resume))  # no block for it, and never the resume's own box
    assert oracle._upload_transcripts(page, ctx) == [] and page.evaluate(put) == {}
    ctx.transcripts = []  # the posting asks for none
    page.set_content(_INL_BLOCKS.replace("BLOCKS", own))
    assert oracle._upload_transcripts(page, ctx) == [] and page.evaluate(put) == {}


# Oracle's two document boxes, as its own pages hold them (read 2027-01-01): both file inputs have one name, the button is
# only a label, an uploaded file shows a little later with "Remove ...", and removing it brings the empty box back
_DOCUMENT_BOXES = r"""<div class="apply-flow-block"><h3 class="apply-flow-block__title">Supporting Documents and URLs</h3>
  <resume-upload-button></resume-upload-button><cover-letter-upload-button></cover-letter-upload-button></div>BLOCKS
  <button type="button" class="apply-flow-pagination__button apply-flow-pagination__submit-button">Submit</button><script>
  window.put = {}; window.removed = []; const held = HELD; let n = 4;
  const draw = (tag, kind) => { const el = document.querySelector(tag), id = 'attachment-upload-' + n++;
    const files = [].concat(held[kind] || []);  // the first one shows; the next one does once it's removed
    el.innerHTML = files.length ? `<div><div class="attachment-upload-button attachment-upload-button--filled" role="application">
        <div class="attachment-upload-button__container"><div class="attachment-upload-button__filled">
        <button type="button" class="attachment-upload-button__download">${files[0]}</button>
        <button type="button" class="attachment-upload-button__bottom-button">Remove ${kind}</button></div></div></div></div>`
      : `<div><div class="attachment-upload-button attachment-upload-button--waiting" role="application">
        <div class="attachment-upload-button__container"><div class="attachment-upload-button__drag-and-drop">
        <span class="attachment-upload-button__drag-and-drop-label"><span>Drop ${kind} Here</span></span></div>
        <div class="attachment-upload-button__upload-button"><span class="attachment-upload-button__or">Or</span>
        <div class="file-form-element"><input type="file" class="file-form-element__input upload-button" multiple id="${id}"
        name="attachment-upload" accept=".txt, .rtf, .doc, .docx, .pdf"><label class="file-form-element__label" for="${id}">
        <span>Upload ${kind}</span></label></div></div></div></div><div id="file-upload-errors-${id}"></div></div>`;
    const box = el.querySelector('input'), remove = el.querySelector('.attachment-upload-button__bottom-button');
    if (box) box.onchange = async () => { const name = box.files[0].name; window.put[kind] = await box.files[0].text();
      el.querySelector('.attachment-upload-button').className = 'attachment-upload-button attachment-upload-button--saved';
      setTimeout(() => { held[kind] = name; draw(tag, kind); }, 700); };
    if (remove) remove.onclick = () => { if (window.stuck) return; window.removed.push(kind);
      setTimeout(() => { held[kind] = files.slice(1); draw(tag, kind); }, 300); }; };
  draw('resume-upload-button', 'Resume'); draw('cover-letter-upload-button', 'Cover Letter'); </script>"""


def _documents(page: Any, tmp_path: Path, held: dict[str, str], said: list[str], blocks: str = "") -> Any:
    """The form page with its documents, and a context whose resume and letter are this run's."""
    import json

    pdf, letter = tmp_path / "AlexExample_Resume.pdf", tmp_path / "AlexExample_CoverLetter.pdf"
    pdf.write_bytes(b"%PDF-1.4 this run's resume")
    letter.write_bytes(b"%PDF-1.4 this run's letter")
    page.goto(POSTING + "/apply/section/1")
    page.set_content(_DOCUMENT_BOXES.replace("HELD", json.dumps(held)).replace("BLOCKS", blocks))
    ctx = flow(said, pdf)
    job = Job(company="Mockco", role_title="Data Intern", description_text="x", source="page", fetched_at="now", ats="oracle")
    actx = AnswerContext(profile=PROFILE, cfg=Config(), job=job, grad_date="May 2027", employment="internship",
                   season="summer", season_year=2027, documents={"cover_letter": str(letter)})
    ctx.plan = lambda qs: plan_answers(qs, actx).answers
    return ctx


_MINE = {"Resume": "%PDF-1.4 this run's resume", "Cover Letter": "%PDF-1.4 this run's letter"}


def _filled(page: Any, ctx: Any) -> Any:
    out = oracle.FlowResult()
    oracle._form_page(page, ctx, out, set())
    return out


def test_the_resume_and_the_letter_go_up_in_one_pass(page: Any, tmp_path: Path) -> None:
    """Cummins, EXL, Akamai and others went out without a cover letter: both upload boxes are named attachment-upload, so
    the letter's was taken for the resume's and dropped (seen 2027-01-01)."""
    said: list[str] = []
    ctx = _documents(page, tmp_path, {}, said)
    out = _filled(page, ctx)
    assert page.evaluate("() => window.put") == _MINE and page.evaluate("() => window.removed") == []
    assert all(r.ok for r in out.results) and not any("earlier application" in s for s in said)
    assert set(ctx.attached) == {"resume", "cover_letter"}


def test_an_earlier_application_s_files_are_taken_out_first(page: Any, tmp_path: Path) -> None:
    """CORSAIR's, Ralliant's and DC Water's later applications went out with the first one's files: Oracle copies the
    account's resume and letter into each new draft, and a filled box has no upload button (seen 2027-01-01)."""
    said: list[str] = []
    ctx = _documents(page, tmp_path, {"Resume": "AlexExample_Resume.pdf", "Cover Letter": "AlexExample_CoverLetter.pdf"}, said)
    out = _filled(page, ctx)
    assert page.evaluate("() => [window.put, window.removed]") == [_MINE, ["Resume", "Cover Letter"]]
    assert all(r.ok for r in out.results) and sum("the file of an earlier application" in s for s in said) == 2
    page.evaluate("() => { window.put = {}; }")  # the page is read again in this window: its own files stay
    _filled(page, ctx)
    assert page.evaluate("() => [window.put, window.removed.length]") == [{}, 2]


def test_a_draft_opened_again_gets_this_run_s_files_again(page: Any, tmp_path: Path) -> None:
    """CORSAIR (2026-12-19): helper had filled these drafts with the right files, but once the account has sent an
    application Oracle shows the account's file in every draft opened after it, so a run's own record proves nothing here.
    The draft's file and the account's can both be behind one box."""
    said: list[str] = []
    ctx = _documents(page, tmp_path, {"Resume": ["AlexExample_Resume.pdf", "AlexExample_Resume.pdf"],
                                      "Cover Letter": "AlexExample_CoverLetter.pdf"}, said)
    ctx.is_own_file = lambda account, kind, path: True
    out = _filled(page, ctx)
    assert page.evaluate("() => [window.put, window.removed]") == [_MINE, ["Resume", "Resume", "Cover Letter"]]
    assert all(r.ok for r in out.results) and sum("the file of an earlier application" in s for s in said) == 2


def test_an_earlier_file_oracle_keeps_holds_submit(page: Any, tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(oracle, "_TAKE_OUT_SECONDS", 1)
    said: list[str] = []
    ctx = _documents(page, tmp_path, {"Resume": "AlexExample_Resume.pdf"}, said)
    page.evaluate("() => { window.stuck = true; }")
    ctx.submit = True  # even at Vatsal's word
    clicked: list[int] = []
    ctx.on_submit_click = lambda: clicked.append(1)
    out = _filled(page, ctx)
    assert clicked == [] and page.evaluate("() => window.put") == {"Cover Letter": _MINE["Cover Letter"]}
    assert [(r.field, r.ok) for r in out.results if not r.ok] == [("oracle:resume", False)]
    assert any("helper couldn't finish: Resume" in s and "earlier application" in s for s in said)


def test_a_required_block_with_no_file_holds_submit_and_never_gets_the_resume(page: Any, tmp_path: Path) -> None:
    """INL's required "Unofficial Transcript/Course Schedule" says only "Drop attachment here", so it was planned to get
    the resume (2026-12-23); and Oracle's chat assistant got it through its own "Attachment" button (seen 2027-01-01)."""
    blocks = """<div class="apply-flow-block"><div class="apply-flow-block__region" aria-label="Unofficial Transcript">
      <h3 class="apply-flow-block__title">Unofficial Transcript</h3><document-types-upload-button><div class="attachment-upload-button">
      <span class="attachment-upload-button__drag-and-drop-label attachment-upload-button__drag-and-drop-label--required">Drop attachment here</span>
      <input type="file" name="attachment-upload" id="attachment-upload-9" aria-required="true"></div></document-types-upload-button></div></div>
      <div class="oda-chat-wrapper"><label>Attachment <input type="file" id="chat-file"></label><textarea aria-label="Ask Me Something"></textarea></div>"""
    said: list[str] = []
    ctx = _documents(page, tmp_path, {}, said, blocks)
    labels = [q.label for q in oracle._page_questions(page.main_frame)]
    assert labels == ["Drop Resume Here", "Drop Cover Letter Here"]
    out = _filled(page, ctx)
    assert page.evaluate("() => window.put") == _MINE
    assert page.evaluate("() => ['attachment-upload-9', 'chat-file'].map(i => document.getElementById(i).files.length)") == [0, 0]
    assert [(r.label, r.ok) for r in out.results if not r.ok] == [("Unofficial Transcript", False)]
    assert any("Unofficial Transcript (the form requires a file here" in s for s in said)
    # with the transcript the posting asks for, nothing is missing
    transcript = tmp_path / "Alex Transcript.pdf"
    transcript.write_bytes(b"%PDF-1.4 test")
    page.evaluate("""() => { const i = document.getElementById('attachment-upload-9'); i.onchange = () =>
      i.closest('.apply-flow-block').insertAdjacentHTML('beforeend', '<div class="document-types-attachments-list">' +
        '<div class="document-types-attachments-list__item">' + i.files[0].name + '</div></div>'); }""")
    ctx.transcripts = [transcript]
    (result,) = oracle._upload_transcripts(page, ctx)
    assert (result.ok, result.label) == (True, "Unofficial Transcript") and oracle._empty_blocks(page) == []


def test_a_transcript_finds_the_other_kind_of_document_block(page: Any, tmp_path: Path) -> None:
    # DC Water's "Current Transcript and Letter/Letters of Recommendation" is an attachment-upload-button, named by its title
    transcript = tmp_path / "Alex Transcript.pdf"
    transcript.write_bytes(b"%PDF-1.4 test")
    page.set_content(_INL_BLOCKS.replace("BLOCKS", _inl_block("Resume", "resume-upload-button") + """<div class="apply-flow-block">
      <h3 class="apply-flow-block__title">Current Transcript and Letters of Recommendation</h3><attachment-upload-button><p>Drop attachment
      here</p><input type="file"></attachment-upload-button></div>"""))
    ctx = flow([], tmp_path / "r.pdf")
    ctx.transcripts = [transcript]
    (result,) = oracle._upload_transcripts(page, ctx)
    assert (result.ok, result.label) == (True, "Current Transcript and Letters of Recommendation")
