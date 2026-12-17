"""Lever and Ashby (spec 10.2): links, intake, reading the real saved forms, and filling them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

import pytest
import yaml

from helper.adapters import adapter_for, ashby, dom, lever
from helper.answers import AnswerContext, plan_answers
from helper.models import Config, FormQuestion, Job, Profile

FIXTURES = Path(__file__).resolve().parent / "fixtures"
LEVER_FORM = (FIXTURES / "lever_zoox_form.html").resolve()
ASHBY_FORM = (FIXTURES / "ashby_notion_form.html").resolve()
SAMPLE = (FIXTURES / "profile_sample.yaml").read_text(encoding="utf-8")
PROFILE = Profile.model_validate(yaml.safe_load(SAMPLE.replace("city: Springfield", "city: Seattle")
                                                .replace("state: ST", "state: WA")))
PROFILE.tier1.how_did_you_hear = "Career site"
PROFILE.tier1.work_location_preferences = "Open to all locations"
PROFILE.tier1.willing_to_relocate = "Yes"
PROFILE.tier1.current_school = "Northeastern University"
PROFILE.tier1.degree = "Master of Science"
PROFILE.tier2.eeo.race_ethnicity = "Asian (South Asian)"  # the sample leaves it blank

playwright_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def browser() -> Iterator[Any]:
    with playwright_api.sync_playwright() as pw:
        try:
            b = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        yield b
        b.close()


def scan(browser: Any, path: Path) -> tuple[Any, list[FormQuestion]]:
    page = browser.new_page(java_script_enabled=False)  # the saved forms are static: no site scripts run
    page.goto(f"file://{path}")
    return page, dom.discover(page.main_frame)


# --------------------------------------------------------------------------- links and intake


def test_links() -> None:
    assert lever.parse_ref("https://jobs.lever.co/zoox/85c6aec7-8da2-445d-9c4d-812365dbce97/apply") == (
        "zoox", "85c6aec7-8da2-445d-9c4d-812365dbce97", False)
    assert lever.parse_ref("https://jobs.eu.lever.co/acme/85c6aec7-8da2-445d-9c4d-812365dbce97")[2] is True
    assert ashby.parse_ref("https://jobs.ashbyhq.com/notion/3fba1c39-c5cb-47d7-9ad2-1cec4d7e9d0c/application") == (
        "notion", "3fba1c39-c5cb-47d7-9ad2-1cec4d7e9d0c")
    assert ashby.parse_ref("https://www.notion.com/careers?ashby_jid=3fba1c39-c5cb-47d7-9ad2-1cec4d7e9d0c") == (
        None, "3fba1c39-c5cb-47d7-9ad2-1cec4d7e9d0c")
    assert adapter_for("https://jobs.lever.co/zoox/85c6aec7-8da2-445d-9c4d-812365dbce97") is lever
    assert adapter_for("https://jobs.ashbyhq.com/notion/3fba1c39-c5cb-47d7-9ad2-1cec4d7e9d0c") is ashby
    assert lever.is_submit_request("https://jobs.lever.co/zoox/85c6aec7-8da2-445d-9c4d-812365dbce97/apply", "POST")
    assert ashby.is_submit_request("https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiSubmitSingleApplicationFormAction",
                                   "POST")
    assert ashby.is_submit_request("https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiSubmitMultipleFormsAction",
                                   "POST")
    assert not ashby.is_submit_request("https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting", "POST")
    # ticking the text-message consent isn't the application's submit (Illumio, 2026-11-28)
    assert not ashby.is_submit_request(
        "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiSubmitCandidateTextingConsent", "POST")
    assert ashby.date_text("May 2027") == "05/01/2027"


class FakeResponse:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code, self._body = status, body

    def json(self) -> Any:
        return self._body


class FakeSession:
    def __init__(self, routes: dict[str, Any]) -> None:
        self.routes = routes

    def get(self, url: str, params: Any = None, timeout: int = 0) -> FakeResponse:
        for prefix, body in self.routes.items():
            if url.startswith(prefix):
                return FakeResponse(200, body)
        return FakeResponse(404, {})


def fake_scan(questions: list[FormQuestion], title: str):  # type: ignore[no-untyped-def]
    return lambda url, anchors, hosts: (questions, title)


def test_lever_intake() -> None:
    posting = json.loads((FIXTURES / "lever_zoox_posting.json").read_text(encoding="utf-8"))
    session = FakeSession({"https://api.lever.co/v0/postings/zoox/": posting})
    job = lever.fetch_job("https://jobs.lever.co/zoox/85c6aec7-8da2-445d-9c4d-812365dbce97", session,
                          scan=fake_scan([], "Zoox - Data Science Intern [Summer 2027]"))
    assert (job.company, job.role_title, job.ats) == ("Zoox", "Data Science Intern [Summer 2027]", "lever")
    assert job.apply_url.endswith("/apply")
    assert "What you'll do\n\n- Analyze autonomy data with Python and SQL" in job.description_text
    assert "Graduating between September 2027 and August 2028." in job.description_text


def test_ashby_intake_including_a_company_page_link() -> None:
    board = {"jobs": [json.loads((FIXTURES / "ashby_notion_job.json").read_text(encoding="utf-8"))]}
    session = FakeSession({"https://api.ashbyhq.com/posting-api/job-board/notion": board})
    scan_ = fake_scan([], "Software Engineer Intern (Summer 2027) @ Notion")
    job = ashby.fetch_job("https://jobs.ashbyhq.com/notion/3fba1c39-c5cb-47d7-9ad2-1cec4d7e9d0c", session, scan=scan_)
    assert (job.company, job.role_title, job.ats) == ("Notion", "Software Engineer Intern (Summer 2027)", "ashby")
    assert job.apply_url == "https://jobs.ashbyhq.com/notion/3fba1c39-c5cb-47d7-9ad2-1cec4d7e9d0c/application"
    page_link = ashby.fetch_job("https://www.notion.com/careers?ashby_jid=3fba1c39-c5cb-47d7-9ad2-1cec4d7e9d0c",
                                session, scan=scan_)
    assert page_link.job_id == "3fba1c39-c5cb-47d7-9ad2-1cec4d7e9d0c"


# --------------------------------------------------------------------------- reading the real forms


def test_every_question_on_the_saved_ashby_form(browser: Any) -> None:
    page, questions = scan(browser, ASHBY_FORM)
    by_label = {q.label: q for q in questions}
    assert len(questions) == 25
    assert by_label["Full Name"].field_name == "ashby:_systemfield_name" and by_label["Full Name"].required
    assert by_label["Resume"].type == "file"
    assert by_label["Current Location"].type == "combobox"
    assert by_label["Are you authorized to work lawfully in the United States?"].type == "yesno"
    assert by_label["How many prior internships have you had?"].options == ["0", "1", "2", "3+"]
    assert by_label["Degree Type"].type == "multi_select"
    assert by_label["Graduation Date"].type == "date"
    assert by_label["Gender"].section == "eeoc" and by_label["Gender"].type == "radio"
    page.close()


def test_every_question_on_the_saved_lever_form(browser: Any) -> None:
    page, questions = scan(browser, LEVER_FORM)
    by_label = {q.label: q for q in questions}
    assert len(questions) == 18
    assert by_label["Full name"].field_name == "lever:name"
    assert by_label["Resume/CV"].type == "file"
    assert by_label["How did you hear about us?"].type == "radio"
    assert "Northeastern University" in by_label["Which school do you attend?"].options
    assert by_label["Veteran status"].section == "eeoc" and by_label["Veteran status"].type == "select"
    page.close()


def plan_for(questions: list[FormQuestion], company: str) -> Any:
    job = Job(company=company, role_title="Intern", description_text="x", source="test", fetched_at="now",
              questions=questions)
    return plan_answers(questions, AnswerContext(profile=PROFILE, cfg=Config(), job=job, grad_date="May 2027",
                                                 employment="internship", season="summer", season_year=2027))


def test_the_ashby_plan(browser: Any) -> None:
    page, questions = scan(browser, ASHBY_FORM)
    plan = {a.label: a for a in plan_for(questions, "Notion").answers}
    page.close()
    assert plan["Degree Type"].value == "Master's" and plan["Degree Type"].kind == "auto"
    hear = plan["How did you hear about this opportunity? (select all that apply)"]
    assert (hear.kind, hear.value) == ("auto", "Notion Website")
    places = plan["Please indicate all of the locations that you would be interested in relocating to for this position."]
    assert places.value == "New York, NY; San Francisco, CA"  # open to all locations
    sponsorship = plan["For this specific internship, will you require any of the below sponsorship for employment?"]
    assert sponsorship.kind == "unknown"  # its choices name F1: Vatsal answers
    assert plan["Race"].value.startswith("Asian (Not Hispanic or Latino)") and plan["Race"].kind == "auto"


def test_filling_the_saved_forms(browser: Any, tmp_path: Path) -> None:
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    for form, company in ((LEVER_FORM, "Zoox"), (ASHBY_FORM, "Notion")):
        page, questions = scan(browser, form)
        plan = plan_for(questions, company)
        results = dom.fill_dom_form(page.main_frame, plan.answers, pdf, city="Seattle", pause=lambda: None,
                                    date_text=ashby.date_text)
        failed = [(r.label, r.detail) for r in results if not r.ok]
        assert not failed, (company, failed)
        if company == "Zoox":
            assert page.input_value("input[name=name]") == PROFILE.tier1.full_name
            assert page.locator("select[name='eeo[gender]']").input_value() == ""  # the fictional profile has no gender
            assert page.evaluate("() => [...document.querySelectorAll('input[type=radio]')].filter(r => r.checked)"
                                 ".map(r => r.value)") == ["Zoox Careers Page"]
            assert page.evaluate("() => document.querySelector('input[name=resume]').files[0].name") == pdf.name
        else:
            assert page.input_value("#_systemfield_email") == PROFILE.tier1.email
            checked = page.evaluate("() => [...document.querySelectorAll('input[type=checkbox]:checked')].map(c => c.name)")
            assert {"Notion Website", "Master's", "New York, NY", "San Francisco, CA"} <= set(checked)
        page.close()


def test_a_numbers_only_box_gets_the_number(browser: Any) -> None:
    # Snowflake's "number of hours per week you can work ... in the office" (2026-11-19): the on-site rule's "Yes" made
    # Playwright fail with "Cannot type text into input[type=number]"
    from types import SimpleNamespace

    page = browser.new_page()
    page.set_content("<div id='b'><label>Hours per week</label><input type='number'></div>")
    block = page.locator("#b")

    def fill(value: str):  # type: ignore[no-untyped-def]
        a = SimpleNamespace(type="text", value=value, key="hours_per_week")
        return dom._fill_one(page.main_frame, block, a, Path("r.pdf"), None, lambda s: s)

    assert fill("40") == (True, "40", "") and page.input_value("#b input") == "40"
    assert fill("40 hours per week") == (True, "40", "")
    assert fill("Yes") == (False, "Yes", "a numbers-only box can't take 'Yes'")
    page.close()


def test_a_degree_search_box_gets_a_pick_from_its_list(browser: Any) -> None:
    # Snowflake's Ashby form (2026-12-01): "Master of Science" listed nothing, the typed text stayed, helper counted it
    # filled, and the form refused the submit: "Missing entry for required field: DEGREE"
    from types import SimpleNamespace

    page = browser.new_page()
    page.set_content("""<div id='b'><label>Degree</label><input role='combobox' aria-autocomplete='list'></div>
      <script>
        const box = document.querySelector('#b input');
        const all = ["Associate's Degree", "Bachelor's Degree", "Master's Degree", "Master of Business Administration",
                     "Doctorate"];
        box.addEventListener('input', () => {
          document.querySelectorAll('[role=listbox]').forEach(l => l.remove());
          const hits = all.filter(d => d.toLowerCase().startsWith(box.value.toLowerCase()));
          if (!box.value || !hits.length) return;
          const list = document.createElement('div'); list.setAttribute('role', 'listbox');
          hits.forEach(h => { const o = document.createElement('div'); o.setAttribute('role', 'option');
            o.textContent = h; o.onclick = () => { box.value = h; list.remove(); }; list.appendChild(o); });
          document.body.appendChild(list);
        });
      </script>""")
    block = page.locator("#b")
    a = SimpleNamespace(type="combobox", value="Master of Science", key="degree")
    assert dom._fill_one(page.main_frame, block, a, Path("r.pdf"), None, lambda s: s) == (True, "Master's Degree", "")
    assert page.input_value("#b input") == "Master's Degree"  # not the MBA, and not the typed text
    a = SimpleNamespace(type="combobox", value="Doctor of Pharmacy", key="degree")
    ok, _, why = dom._fill_one(page.main_frame, block, a, Path("r.pdf"), None, lambda s: s)
    assert not ok and "no degree in the list matches" in why and page.input_value("#b input") == ""
    page.close()


# --------------------------------------------------------------------------- Ashby's Education History

EDUCATION_FORM = (FIXTURES / "ashby_education_form.html").resolve()


def schools() -> list[Any]:
    from helper.adapters.workday_page import SchoolEntry
    from helper.dates import MonthYear

    return [SchoolEntry("Springfield University", "Master of Science", "Computer Science", MonthYear(2025, 9),
                        MonthYear(2099, 5)),  # still studying there
            SchoolEntry("University of Shelbyville", "Bachelor of Engineering", "Computer Engineering",
                        MonthYear(2021, 10), MonthYear(2025, 5))]


def test_ashby_education_history_is_not_read_as_a_checkbox(browser: Any) -> None:
    # Secureframe (2026-11-21): the whole widget came to Claude as a yes/no box "Education History" that nobody could
    # answer, and Vatsal had to fill it in the window; ashby.fill_education fills it instead
    page = browser.new_page()
    page.goto(f"file://{EDUCATION_FORM}")
    labels = [q.label for q in dom.discover(page.main_frame)]
    assert labels == ["Email"], labels
    page.close()


def test_ashby_education_history_gets_one_entry_per_school(browser: Any) -> None:
    page = browser.new_page()
    page.goto(f"file://{EDUCATION_FORM}")
    results = ashby.fill_education(page.main_frame, schools, lambda: None)
    assert [(r.field, r.ok) for r in results] == [("education-0", True), ("education-1", True)], results
    entries = page.locator(".ashby-application-form-input-education-entry")
    assert entries.count() == 2

    def entry(i: int) -> dict[str, Any]:
        e = entries.nth(i)
        return {"school": e.locator("input[role=combobox]").input_value(),
                "degree": e.locator("input[id$='-degree']").input_value(),
                "major": e.locator("input[id$='-major']").input_value(),
                "start": [s.input_value() for s in e.locator("[id$='-startDate'] select").all()],
                "end": [s.input_value() for s in e.locator("[id$='-endDate'] select").all()],
                "current": e.locator("input[type=checkbox]").is_checked()}

    # the school the list names exactly, not the first "Springfield" it shows; a graduation year the list doesn't offer
    # yet stays blank, with "Still Student?" ticked
    assert entry(0) == {"school": "Springfield University", "degree": "Master of Science", "major": "Computer Science",
                        "start": ["9", "2025"], "end": ["", ""], "current": True}
    assert entry(1) == {"school": "University of Shelbyville", "degree": "Bachelor of Engineering",
                        "major": "Computer Engineering", "start": ["10", "2021"], "end": ["5", "2025"],
                        "current": False}
    page.close()


def test_a_short_education_field_gets_the_current_school(browser: Any) -> None:
    # Quora (2026-12-16): "School Name" was Education History as one school search, with no entries and no Add
    # Education button; helper skipped it without a word and the form refused the submit ("Missing entry for required
    # field: School Name")
    page = browser.new_page()
    page.set_content("""<form><div class="ashby-application-form-field-entry"
        data-field-path="_systemfield_education_history">
      <label class="ashby-application-form-question-title" for="_systemfield_education_history">School Name</label>
      <div><label for="_systemfield_education_history-school">School</label>
        <input class="ashby-application-form-input-autocomplete" placeholder="Search schools..." role="combobox"
               aria-autocomplete="list" value=""></div></div></form>
      <script>
        const box = document.querySelector('input[role=combobox]');
        const all = ["Springfield College", "Springfield University", "University of Shelbyville"];
        box.addEventListener('input', () => {
          document.querySelectorAll('[role=listbox]').forEach(l => l.remove());
          const hits = all.filter(d => d.toLowerCase().includes(box.value.toLowerCase()));
          if (!box.value || !hits.length) return;
          const list = document.createElement('div'); list.setAttribute('role', 'listbox');
          hits.forEach(h => { const o = document.createElement('div'); o.setAttribute('role', 'option');
            o.textContent = h; o.onclick = () => { box.value = h; list.remove(); }; list.appendChild(o); });
          document.body.appendChild(list);
        });
      </script>""")
    assert [q.label for q in dom.discover(page.main_frame)] == []  # filled here, not asked as a question
    results = ashby.fill_education(page.main_frame, schools, lambda: None)
    assert [(r.field, r.ok) for r in results] == [("education-0", True)], results  # the current school only
    assert page.input_value("input[role=combobox]") == "Springfield University"
    page.close()


def test_a_school_the_list_lacks_is_reported_not_guessed(browser: Any) -> None:
    from helper.adapters.workday_page import SchoolEntry
    from helper.dates import MonthYear

    page = browser.new_page()
    page.goto(f"file://{EDUCATION_FORM}")
    results = ashby.fill_education(page.main_frame, [SchoolEntry("Capital City Polytechnic", "Master of Science",
                                                                 "Computer Science", MonthYear(2025, 9),
                                                                 MonthYear(2027, 5))], lambda: None)
    assert len(results) == 1 and not results[0].ok and "school" in results[0].detail, results
    entry = page.locator(".ashby-application-form-input-education-entry").first
    assert entry.locator("input[role=combobox]").input_value() == ""  # nothing typed is left behind as an answer
    assert entry.locator("input[id$='-degree']").input_value() == "Master of Science"
    page.close()


def test_an_ashby_phone_box_with_a_consent_choice_is_two_questions(browser: Any) -> None:  # Illumio, 2026-11-23
    # "Phone Number" held a tel box and a text-message consent radio: helper read only the radio, the required number
    # stayed empty, and Illumio's form never sent
    from types import SimpleNamespace

    page = browser.new_page()
    page.set_content("""<form><div data-field-path="a0fc">
      <label class="ashby-application-form-question-title _required">Phone Number</label>
      <div class="ashby-application-form-question-description">By providing your mobile number you consent...</div>
      <div><input type="tel" name="phone"></div>
      <fieldset><label><input type="radio" name="c" value="y"> Yes - I consent to receiving text messages</label>
        <label><input type="radio" name="c" value="n"> No - I do not consent to receiving text messages</label></fieldset>
    </div></form>""")
    questions = dom.discover(page.main_frame)
    assert [(q.label, q.type) for q in questions] == [
        ("Phone Number", "text"), ("Consent to receive text messages (Phone Number)", "radio")]
    answers = [SimpleNamespace(field="ashby:a0fc:box", label="Phone Number", type="text", value="+1 206 555 0100",
                               kind="auto", required=True, key="phone"),
               SimpleNamespace(field="ashby:a0fc", label="Consent", type="radio", kind="auto", required=True,
                               value="Yes - I consent to receiving text messages", key="sms_consent")]
    results = dom.fill_dom_form(page.main_frame, answers, Path("r.pdf"), city=None, pause=lambda: None,
                                date_text=lambda s: s)
    assert all(r.ok for r in results), results
    assert page.input_value("input[name=phone]") == "+1 206 555 0100"
    assert page.is_checked("input[value=y]")
    # the live form put the box right in the field, beside the choices: the field's key replaced the box's
    page.set_content("""<form><div data-field-path="a0fc">
      <label class="ashby-application-form-question-title _required">Phone Number</label>
      <input type="tel" name="phone">
      <label><input type="radio" name="c" value="y"> Yes - I consent to receiving text messages</label>
      <label><input type="radio" name="c" value="n"> No - I do not consent to receiving text messages</label>
    </div></form>""")
    assert [q.type for q in dom.discover(page.main_frame)] == ["text", "radio"]
    results = dom.fill_dom_form(page.main_frame, answers, Path("r.pdf"), city=None, pause=lambda: None,
                                date_text=lambda s: s)
    assert all(r.ok for r in results), results
    assert page.input_value("input[name=phone]") == "+1 206 555 0100" and page.is_checked("input[value=y]")
    page.close()


SEARCH_BOX = """<form><div data-field-path="625c">
  <label class="ashby-application-form-question-title _required" for="625c">How did you hear about us?</label>
  <div><input class="ashby-application-form-input-autocomplete" placeholder="Start typing..." role="combobox"
              aria-autocomplete="list" aria-haspopup="listbox" value=""><button type="button">v</button></div>
</div></form>
<script>
  // Ashby's search box (Shield AI, 2026-12-06): clicking lists nothing, typing lists the choices that contain the
  // words, the arrow lists every choice, and only a picked choice is kept
  const box = document.querySelector('input'), all = ['Campus visit', 'LinkedIn Post', 'LinkedIn Sponsored Job/Ad',
    'Industry Conference', 'Twitter/X', 'Instagram', 'Referral', 'Handshake', 'Other'];
  const close = () => document.querySelectorAll('[role=listbox]').forEach(l => l.remove());
  const show = names => {
    close();
    if (!names.length) return;
    const list = document.createElement('div'); list.setAttribute('role', 'listbox');
    names.forEach(n => { const o = document.createElement('div'); o.setAttribute('role', 'option'); o.textContent = n;
      o.onclick = () => { box.value = n; box.dataset.picked = n; close(); }; list.appendChild(o); });
    document.body.appendChild(list);
  };
  box.addEventListener('input', () => show(box.value ? all.filter(n => n.toLowerCase().includes(box.value.toLowerCase())) : []));
  document.querySelector('button').addEventListener('click', () => show(all));
  document.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
</script>"""


def test_an_ashby_search_box_gets_one_of_its_choices(browser: Any) -> None:
    # Shield AI (2026-12-06): "How did you hear about us?" was read with no choices, so the profile's "Career site" was
    # planned, typed into the box (which listed nothing), counted as filled, and the submit came back "Missing entry
    # for required field: How did you hear about us?"
    from types import SimpleNamespace

    page = browser.new_page()
    page.set_content(SEARCH_BOX)
    questions = dom.discover(page.main_frame)
    assert [(q.label, q.type, q.options) for q in questions] == [
        ("How did you hear about us?", "combobox", ['Campus visit', 'LinkedIn Post', 'LinkedIn Sponsored Job/Ad',
                                                    'Industry Conference', 'Twitter/X', 'Instagram', 'Referral',
                                                    'Handshake', 'Other'])]
    assert page.locator("[role=option]").count() == 0  # the list was closed again, nothing picked
    hear = plan_for(questions, "Shield").answers[0]
    assert (hear.kind, hear.value) == ("auto", "Other")  # "Career site" isn't offered, and no social media choice

    def fill(value: str):  # type: ignore[no-untyped-def]
        a = SimpleNamespace(type="combobox", value=value, key="how_did_you_hear")
        return dom._fill_one(page.main_frame, page.locator("[data-field-path='625c']"), a, Path("r.pdf"), None,
                             lambda s: s)

    ok, _, why = fill("Career site")  # the old blind plan: reported, never counted as filled
    assert not ok and why.startswith("no option matches 'Career site' (choices: Campus visit")
    assert page.input_value("input") == "" and page.locator("[role=option]").count() == 0
    assert fill("Other") == (True, "Other", "")
    assert page.input_value("input") == "Other" and page.get_attribute("input", "data-picked") == "Other"
    assert fill("LinkedIn Post") == (True, "LinkedIn Post", "")  # typed words that list it: picked from the matches
    page.close()
