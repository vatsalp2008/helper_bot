"""Any other site (milestone 10): known systems behind company pages, reading and filling unfamiliar forms, sign-in
walls, and the stop messages for sites helper never fills."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterator

import pytest
import yaml

from helper.adapters import adapter_for, generic, lever
from helper.answers import AnswerContext, plan_answers
from helper.errors import NeedsUser
from helper.models import Config, Job, Profile

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FORM = f"file://{(FIXTURES / 'generic_company_form.html').resolve()}"
PROFILE = Profile.model_validate(yaml.safe_load((FIXTURES / "profile_sample.yaml").read_text(encoding="utf-8")))
PROFILE.tier1.how_did_you_hear = "Career site"
PROFILE.tier2.eeo.auto_answer, PROFILE.tier2.eeo.gender = True, "Male"


def test_which_adapter_takes_a_link() -> None:
    assert adapter_for("https://careers.mockco.com/jobs/123") is generic
    assert adapter_for("https://apply.workable.com/mockco/j/ABC123/") is generic
    taleo = "https://acme.taleo.net/careersection/2/jobdetail.ftl?job=1234"
    with pytest.raises(NeedsUser, match="helper doesn't fill Taleo") as stop:
        adapter_for(taleo)
    assert f"helper resume {taleo}" in str(stop.value)
    assert adapter_for(taleo, purpose="resume") is generic
    with pytest.raises(NeedsUser, match="never automates LinkedIn"):
        adapter_for("https://www.linkedin.com/jobs/view/123", purpose="resume")
    # UKG Pro boards need an account to apply (rule 8): resume-only, like Taleo (2026-11-20)
    ukg = ("https://recruiting2.ultipro.com/WER1000WERE/JobBoard/9cc9fbca-288f-4c69-99d7-b81d31b89844/"
           "OpportunityDetail?opportunityId=48ee1836-bd71-4533-a83a-a5170a0e984d")
    with pytest.raises(NeedsUser, match="helper doesn't fill UKG"):
        adapter_for(ukg)
    assert adapter_for(ukg, purpose="resume") is generic
    # Dayforce asks for an account before its form (Hightower, WoodmenLife, 2026-12-23): resume-only too
    dayforce = "https://jobs.dayforcehcm.com/en-US/mockco/CANDIDATEPORTAL/jobs/4664"
    with pytest.raises(NeedsUser, match="helper doesn't fill Dayforce") as stop:
        adapter_for(dayforce)
    assert "rule 8" in str(stop.value) and adapter_for(dayforce, purpose="resume") is generic
    # ADP's job page shows its talent community sign-up, not the application: resume-only (2026-12-20)
    adp = ("https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html"
           "?cid=00000000-0000-4000-8000-000000000000&jobId=500001")
    with pytest.raises(NeedsUser, match="Talent Community") as stop:
        adapter_for(adp)
    assert "helper doesn't fill ADP Workforce Now" in str(stop.value) and "rule 8" not in str(stop.value)
    assert adapter_for(adp, purpose="resume") is generic
    # ClearCompany's three-page wizard isn't read yet: resume-only, he applies (2026-12-26)
    clear = "https://mockco.clearcompany.com/careers/jobs/536234b0-0ab5-1521-21b7-1836e5ae3bd0/apply"
    with pytest.raises(NeedsUser, match="helper doesn't fill ClearCompany") as stop:
        adapter_for(clear)
    assert "rule 8" not in str(stop.value)
    assert adapter_for(clear, purpose="resume") is generic


def test_known_systems_behind_a_company_page_are_found() -> None:
    assert generic.known_link(["https://mockco.com/about", "https://jobs.lever.co/acme/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/apply"]) \
        == "https://jobs.lever.co/acme/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/apply"
    assert generic.known_link(["https://job-boards.greenhouse.io/embed/job_app?for=acme&token=123"]).startswith(
        "https://job-boards.greenhouse.io/embed/job_app")
    assert generic.known_link(["https://acme.wd5.myworkdayjobs.com/External/job/Seattle/Intern_R1"])
    assert generic.known_link(["https://jobs.ashbyhq.com/acme/3fba1c39-c5cb-47d7-9ad2-1cec4d7e9d0c"])
    assert generic.known_link(["https://mockco.com/careers", "https://www.lever.co/pricing"]) is None


def test_a_known_system_gets_the_posting(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []
    monkeypatch.setattr(lever, "fetch_job", lambda url, session=None: seen.append(url) or "lever's job")
    link = "https://jobs.lever.co/acme/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"
    assert generic.fetch_job("https://acme.com/careers/42", scan=lambda url: generic.Scan(delegate=link)) == "lever's job"
    assert seen == [link]


def test_a_page_without_a_description_asks_for_the_text() -> None:
    from helper.errors import HelperError

    with pytest.raises(HelperError, match="--jd-file"):  # nor does the page's own HTML have a JobPosting
        generic.fetch_job("https://acme.com/careers/42", FakeSession({}), scan=lambda url: generic.Scan())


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


def test_reading_a_company_page_with_its_own_form(browser: Any) -> None:
    page = browser.new_page()
    page.goto(FORM)
    scan = generic.scan_page(page)
    assert (scan.title, scan.company, scan.delegate) == ("Software Engineer Intern (Summer 2027)", "Mockco", None)
    assert "backend services in Python and SQL" in scan.description and scan.apply_url == FORM
    by_label = {q.label: q for q in scan.questions}
    assert list(by_label) == ["First name", "Last name", "Email address", "Phone", "Resume (PDF)", "LinkedIn profile",
                              "Are you legally authorized to work in the United States?", "How did you hear about us?",
                              "Why do you want to work at Mockco?", "Gender", "I agree to the Mockco privacy policy"]
    assert by_label["Resume (PDF)"].type == "file" and by_label["Resume (PDF)"].required
    assert by_label["Are you legally authorized to work in the United States?"].options == ["Yes", "No"]
    assert by_label["How did you hear about us?"].options == ["LinkedIn", "Company website", "Referral"]
    assert by_label["Gender"].section == "eeoc" and by_label["I agree to the Mockco privacy policy"].type == "boolean"
    page.close()


def test_a_phenom_page_names_its_workday_form_only_in_its_data(browser: Any) -> None:  # United, 2026-12-28
    """careers.united.com's posting has a job-alert sign-up form and names the Workday application only as "applyUrl" in
    its page data; helper planned his email into the alert box instead of handing the run to Workday."""
    page = browser.new_page()
    page.set_content("""<h1>Junior Full Stack Developer</h1><p>Build things.</p>
      <form><label for="alert">Enter Email address</label><input id="alert" name="notifiedEmail" type="email">
        <button type="submit">Sign up for job alerts</button></form>
      <script>var phApp = {"jobDetail": {"data": {"job": {"applyUrl": "https:\\/\\/acme.wd5.myworkdayjobs.com\\/Acme_Careers\\/job\\/Chicago\\/Junior-Full-Stack-Developer_R100-1\\/apply"}}}};</script>""")
    assert generic.scan_page(page).delegate == \
        "https://acme.wd5.myworkdayjobs.com/Acme_Careers/job/Chicago/Junior-Full-Stack-Developer_R100-1"
    page.close()


def test_paylocity_s_form_without_a_form_element_is_found(browser: Any) -> None:  # Midland Scientific, 2026-12-28
    """Paylocity's apply page has no <form>, and its email and phone boxes are plain text boxes, so helper found no form
    (twice) and filled nothing."""
    page = browser.new_page()
    page.set_content("""<h2>Agentic AI Developer Intern</h2><input type="file" id="btn-resume" style="display:none">
      <label for="info.firstName">First Name (required)</label><input type="text" id="info.firstName">
      <label for="info.lastName">Last Name (required)</label><input type="text" id="info.lastName">
      <label for="info.email">Email Address (required)</label><input type="text" id="info.email">
      <label for="info.cellPhone">Mobile Number (required)</label><input type="text" id="info.cellPhone">""")
    assert generic.find_form(page, timeout_ms=2000) is not None
    page.close()


def test_a_company_page_that_links_to_lever(browser: Any) -> None:
    page = browser.new_page()
    page.goto(f"file://{(FIXTURES / 'generic_links_to_lever.html').resolve()}")
    assert generic.scan_page(page).delegate == "https://jobs.lever.co/acme/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/apply"
    page.close()


def test_a_video_player_and_a_get_notified_box_are_not_an_application_form(browser: Any) -> None:
    # Disney's posting page (2026-11-18): a "get notified" email box plus a video player's seek and volume sliders
    # passed for a form, and helper filled the job-alert sign-up and asked for Submit
    page = browser.new_page()
    page.set_content("<body><h1>Data Engineering Intern</h1><p>" + "Build data pipelines for content analytics. " * 20
                     + "</p><form><label>Get notified about similar jobs <input type=email id=notifiedEmail></label>"
                     "</form><div class=plyr><input type=range id=plyr-seek-1><input type=range id=plyr-volume-1>"
                     "</div></body>")
    assert generic._form_frame(page) is None
    assert generic.scan_page(page).questions == []
    page.close()


def test_eightfolds_profile_chooser_takes_manual_entry(browser: Any) -> None:  # Starbucks, Vatsal 2026-12-23
    page = browser.new_page()
    page.set_content("""<div role=dialog><h2>Create your profile with existing information</h2>
      <p>Choose one option to get started.</p>
      <div><p>Resume</p><button id=up>Upload your resume</button></div><span>Or</span>
      <div><p>Manual Entry</p><button id=manual onclick="document.body.insertAdjacentHTML('beforeend',
        '<form><label for=fn>First Name</label><input id=fn name=firstName>'
        + '<label for=em>Email</label><input id=em type=email name=email></form>')">Enter information</button></div>
      </div>""")
    assert generic.find_form(page, timeout_ms=300) is not None
    assert page.locator("#em").count() == 1  # the manual-entry form came up, never the resume upload's chooser
    # Starbucks' own profile form: names and a phone in a dialog, no email, phone-type or upload box
    page.set_content("""<div role=dialog><h2>Create your profile with existing information</h2>
      <button onclick="this.parentElement.innerHTML = '<h2>Create your profile</h2>'
        + '<label for=f>First Name*</label><input id=f value=guess>'
        + '<label for=l>Last Name*</label><input id=l value=guess>'
        + '<label for=p>Phone Number</label><input id=p type=text><button>Submit</button>'">Enter information</button>
      </div>""")
    assert generic.find_form(page, timeout_ms=300) is not None
    assert page.locator("#f").count() == 1
    page.close()


def test_a_successfactors_create_alert_box_is_not_the_form(browser: Any) -> None:  # PACCAR, 2026-12-23
    page = browser.new_page()
    page.set_content("<h1>Pricing & Sales Analytics Intern</h1><a href='/talentcommunity/apply/1'>Apply now</a>"
                     "<form><label for=f>Select how often (in days) to receive an alert:</label><input id=f name=frequency>"
                     "<label for=e>Email</label><input id=e type=email name=email><button type=button>Create Alert</button></form>")
    assert generic._form_frame(page) is None
    page.close()


def test_a_career_site_with_a_successfactors_apply_link_is_read_as_one(browser: Any) -> None:  # Franke, 2026-12-23
    page = browser.new_page()
    page.route("https://jobs.example-co.com/**", lambda r: r.fulfill(body="<h1>Information Technology Intern</h1>"
               "<p>Join our IT team.</p><a href='/talentcommunity/apply/1468386433/?locale=en_US'>Apply now</a>"
               "<form><label for=f>Select how often (in days) to receive an alert:</label><input id=f name=frequency>"
               "<button type=button>Create Alert</button></form>", content_type="text/html"))
    page.goto("https://jobs.example-co.com/job/Smyrna-IT-Intern/1468386433/")
    scan = generic.scan_page(page)
    assert scan.apply_url == "https://jobs.example-co.com/talentcommunity/apply/1468386433/?locale=en_US"
    from helper.adapters import successfactors
    assert successfactors.is_rmk_apply(scan.apply_url)
    page.close()


def test_a_page_that_says_the_job_closed_is_a_closed_posting(browser: Any) -> None:  # NetApp's Eightfold, 2026-12-23
    page = browser.new_page()
    page.set_content("<header>NetApp</header><main><img alt=''><p>The job you are looking for may have closed.</p>"
                     "</main><footer>Powered by eightfold.ai</footer>")
    assert generic.posting_closed(page) == "the site says 'The job you are looking for may have closed'"
    page.set_content("<p>This position is no longer accepting applications.</p>")
    assert generic.posting_closed(page) is not None
    page.set_content("<h1>Software Engineer Intern</h1><p>We closed our Series B and are hiring.</p>"
                     "<p>Apply below.</p>")
    assert generic.posting_closed(page) is None
    page.close()


def test_a_page_about_a_job_thats_gone_is_no_description() -> None:  # Amazon, 2027-01-01
    links = "Jobs\nFind jobs\nMy applications\n" + "Learn about working at Amazon, and read the stories of our pioneers. " * 12
    assert not generic.readable("Sorry, the job you're looking for is not available", links)
    assert not generic.readable("Software Engineer Intern", "This job has expired. Sorry, this job has expired. " + links)
    assert not generic.readable("", "This opportunity is currently not available. Still curious? " + links)
    # benefits wording isn't about the job
    assert generic.readable("Data Intern", "Relocation and housing assistance are not available for this role. " + links)


def test_a_footer_get_updates_box_is_not_the_application(browser: Any) -> None:
    # Ventrilo on rippling-ats.com (HiringThing, 2026-12-25): the footer's one email box ("Get Updates") passed for the
    # form, so helper never clicked "Apply for this position" and found none of the application's fields
    page = browser.new_page()
    page.set_content("<body><h1>Software Engineer Intern</h1><p>" + "Ship production-grade code. " * 20 + "</p>"
                     "<button type=button aria-label='Apply for this position' onclick=\"document.getElementById('slot')"
                     ".innerHTML = document.getElementById('tpl').innerHTML\"><span>Apply for this position</span>"
                     "</button><div id=slot></div><template id=tpl><form id=app><label>First Name <input name=first>"
                     "</label><label>Last Name <input name=last></label><label>Email Address <input type=email "
                     "name=email></label><label>Resume <input type=file name=resume></label><button type=submit>"
                     "Submit Application</button></form></template>"
                     "<div id=careers-page-footer><h4>Get Updates</h4><div>Enter your email address to get a weekly "
                     "email when new positions are posted.</div><form><input name='user[email]' type=email "
                     "placeholder='Enter your email address'><span aria-hidden=true>send</span></form></div></body>")
    assert generic._anchored_form(page, 300) is None
    form = generic.find_form(page, timeout_ms=1000)
    assert form is not None and page.locator("#app").is_visible()
    assert "First Name" in [q.label.rstrip(" *") for q in generic.discover(form)]
    page.close()


def test_a_job_alert_sign_up_beside_the_application_is_not_its_form(browser: Any) -> None:
    # isolvedhire (Capstone Research, 2026-12-23): the application starts with "Apply now: How would you like to
    # verify your identity?", and helper filled the Refer.io "Sign Up For Job Alerts!" box beside it instead
    alert = ("<ul id=job_piper_alerts_widget><li><div id=refer-widget><div class='refer-widget refer-sidebar'>"
             "<h3>Sign Up For Job Alerts!</h3><form id=refer-widget-form>"
             "<input type=text name=name id=refer-name placeholder='Full name'>"
             "<input type=text name=email id=refer-email placeholder='Email'>"
             "<input type=text name=location id=refer-location placeholder='City, state or zip code'>"
             "<div style=display:none><input type=tel name=phone id=refer-phone></div>"
             "<label><input type=checkbox name=tos-accept id=refer-tos-accept aria-label='Accept Terms of Service'>"
             " I agree to the terms of service</label><button type=button>Send Me Jobs</button>"
             "</form></div></div></li></ul>")
    page = browser.new_page()
    page.set_content("<body><a href='#'>Jobs</a> <a href='#'>Login</a><h1>Software Engineer Intern</h1><p>"
                     + "Develop algorithms for software tool automation in Python. " * 15 + "</p>"
                     "<div id=apply_now><h2>Apply now</h2><p>How would you like to verify your identity?</p>"
                     "<button type=button>Continue with phone</button><button type=button>Continue with email"
                     "</button></div>" + alert
                     + "<form id=faq_bar_form><input type=text name=searchCriteria placeholder='Search the FAQ'>"
                     "<button type=submit>Go</button></form></body>")
    assert generic._form_frame(page) is None and generic.find_form(page, timeout_ms=300) is None
    scan = generic.scan_page(page)
    assert scan.questions == [] and scan.login_wall
    assert "sign in or create an account" in generic.no_form_reason(page)
    # once the application shows, its own questions are read and the alert box's are left out
    page.set_content("<body><form id=app><label>First Name <input name=first></label><label>Last Name "
                     "<input name=last></label><label>Email <input type=email name=email></label><label>Resume "
                     "<input type=file name=resume></label><button type=submit>Submit Application</button></form>"
                     + alert + "</body>")
    assert generic._form_frame(page) is not None and generic.find_form(page, timeout_ms=300) is not None
    assert [q.label for q in generic.discover(page.main_frame)] == ["First Name", "Last Name", "Email", "Resume"]
    page.close()


def test_an_oracle_posting_is_read_whole(browser: Any) -> None:
    # Atlantic Health (2026-11-19): the page's JobPosting data held only the description, so "PharmD student" and the
    # work authorization rule in its qualifications never reached the eligibility check
    description = ("<p>The ACO team is seeking a Pharmacy (Data Analytics) Intern.</p>"
                   + "<p>Analyze pharmacy and clinical data to find trends.</p>" * 6)
    ld = json.dumps({"@context": "http://schema.org", "@type": "JobPosting", "title": "Pharmacy (Data Analytics) Intern",
                     "description": description,
                     "hiringOrganization": {"@type": "Organization", "name": "Candidate Experience site"}})
    html = (f'<html><head><script type="application/ld+json">{ld}</script></head><body>'
            f'<h1>Pharmacy (Data Analytics) Intern</h1>{description}</body></html>')
    details = {"items": [{"Title": "Pharmacy (Data Analytics) Intern", "ExternalDescriptionStr": description,
                          "ExternalResponsibilitiesStr": None,
                          "ExternalQualificationsStr": "<ul><li>PharmD student entering the third professional year."
                          "</li><li>Must be legally authorized to work in the United States as a U.S. citizen, "
                          "national, asylee, refugee, or lawful permanent resident.</li></ul>"}]}
    asked: list[str] = []

    def serve(route: Any) -> None:
        if "recruitingCEJobRequisitionDetails" in route.request.url:
            asked.append(route.request.url)
            route.fulfill(status=200, content_type="application/json", body=json.dumps(details))
        else:
            route.fulfill(status=200, content_type="text/html", body=html)

    page = browser.new_page()
    page.route("https://mockhealth.fa.us2.oraclecloud.com/**", serve)
    page.goto("https://mockhealth.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/job/34551")
    _, _, text = generic.read_posting(page)
    assert "PharmD student" in text and "asylee" in text and "clinical data" in text
    assert len(asked) == 1 and "siteNumber%3DCX_1001" in asked[0] and "Id%3D%2234551%22" in asked[0]
    page.close()


def test_a_sign_in_wall_is_left_to_vatsal(browser: Any) -> None:
    page = browser.new_page()
    page.goto(f"file://{(FIXTURES / 'generic_sign_in_wall.html').resolve()}")
    scan = generic.scan_page(page)
    assert scan.login_wall and scan.questions == [] and scan.apply_url is None
    assert "sign in or create an account" in generic.no_form_reason(page)
    page.close()


def test_helper_fills_the_form_once_vatsal_has_signed_in(browser: Any) -> None:
    # D. E. Shaw (2026-12-01): "de shaw is open, start filling it". helper never signs in or creates the account
    # (rule 8), but once Vatsal has, it reads the form off the page and fills it
    from helper.apply import _await_form

    page = browser.new_page()
    page.goto(f"file://{(FIXTURES / 'generic_sign_in_wall.html').resolve()}")
    assert generic.login_wall(page)
    page.evaluate("""() => setTimeout(() => { document.body.innerHTML = `<form><h1>Apply: Software Developer</h1>
        <label for=fn>First name</label><input id=fn name=first_name required>
        <label for=em>Email</label><input id=em name=email type=email required>
        <button type=submit>Submit application</button></form>`; }, 1500)""")
    shown, form = _await_form(page, generic, seconds=15, poll=0.3)
    assert form is not None and shown is page
    assert [q.label for q in generic.discover(form)][:2] == ["First name", "Email"]
    page.close()
    page = browser.new_page()
    page.goto(f"file://{(FIXTURES / 'generic_sign_in_wall.html').resolve()}")
    assert _await_form(page, generic, seconds=1.5, poll=0.3)[1] is None  # never signed in: nothing to fill
    page.close()


def plan(questions: list[Any]) -> Any:
    job = Job(company="Mockco", role_title="Intern", description_text="x", source="page", fetched_at="now",
              questions=questions)
    result = plan_answers(questions, AnswerContext(profile=PROFILE, cfg=Config(), job=job, grad_date="May 2027",
                                                   employment="internship", season="summer", season_year=2027))
    why = next(a for a in result.answers if a.label.startswith("Why"))
    why.kind, why.value, why.status = "auto", "Mockco's logistics tools are the kind of product I want to build.", "approved"
    return result


def test_filling_an_unfamiliar_form_never_submits_it(browser: Any, tmp_path: Path) -> None:
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    page = browser.new_page()
    page.goto(FORM)
    results = generic.fill_form(page.main_frame, plan(generic.discover(page.main_frame)).answers, pdf, country=None,
                                city=None, pause=lambda: None)
    assert [r.label for r in results if not r.ok] == []
    assert page.input_value("#fname") == PROFILE.tier1.first_name and page.input_value("#email") == PROFILE.tier1.email
    assert page.input_value("#li") == PROFILE.tier1.linkedin_url
    assert page.is_checked("input[name=authorized][value=yes]") and page.is_checked("input[name=privacy]")
    assert page.locator("#source").evaluate("s => s.options[s.selectedIndex].text") == "Company website"
    assert page.locator("#gender").evaluate("s => s.options[s.selectedIndex].text") == "Male"
    assert page.evaluate("() => document.getElementById('cv').files[0].name") == pdf.name
    assert page.input_value("#why").startswith("Mockco's logistics")
    assert page.evaluate("() => window.submitted") is False  # never Submit
    page.close()


def test_a_numbers_only_salary_box_is_read_as_a_number_and_gets_his_number(browser: Any) -> None:
    """Tyler Technologies' Jobvite page (2026-12-27): "Desired Annual Base Salary" is an input type=number. Read as
    text, it got the profile's "Negotiable", which a number box can't take, and the page stopped."""
    page = browser.new_page()
    page.set_content('<form><label for="sal">Desired Annual Base Salary<span>*</span></label>'
                     '<input id="sal" name="input-sal" type="number" required></form>')
    [q] = generic.discover(page.main_frame)
    assert (q.label, q.type, q.required) == ("Desired Annual Base Salary", "number", True)
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.salary_number.value, profile.tier2.salary_number.auto_answer = "80000", True
    profile.tier2.salary_expectation.value = "Negotiable"
    job = Job(company="Mockco", role_title="Software Intern", description_text="Build tools.", source="page",
              fetched_at="now", questions=[q])
    [a] = plan_answers([q], AnswerContext(profile=profile, cfg=Config(), job=job, grad_date="May 2027",
                                          employment="internship", season="summer", season_year=2027)).answers
    assert (a.key, a.value) == ("salary", "80000")
    result = generic.fill_form(page.main_frame, [a], None, country=None, city=None, pause=lambda: None)
    assert [r.ok for r in result] == [True] and page.input_value("#sal") == "80000"
    page.close()


def start(repo: Path, apply_url: str, mode: str = "review") -> tuple[Any, str]:
    from helper.config import Paths, load_config
    from helper.models import RunState
    from helper.runs import save_state, set_step, write_json
    from helper.tracker import repo as tracker_repo
    from helper.tracker.commands import open_db

    (repo / "data" / "profile.yaml").write_text(yaml.safe_dump(PROFILE.model_dump(mode="json")), encoding="utf-8")
    config = repo / "config.yaml"
    config.write_text(re.sub(r"(?m)^auto_submit_min_clean_runs:.*$", "auto_submit_min_clean_runs: 1",
                             config.read_text(encoding="utf-8")), encoding="utf-8")
    paths = Paths(repo)
    run_id = "20261115-120000-mockco-swe-intern"
    folder = paths.runs / run_id
    folder.mkdir(parents=True)
    pdf = paths.resumes / run_id / "AlexExample_Resume.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-1.4 test")
    page_questions = generic.Scan  # silence linters about the unused name in some environments
    del page_questions
    job = Job(url="https://careers.mockco.com/jobs/123", ats="generic", company="Mockco", role_title="Intern",
              description_text="x", source="page", fetched_at="now", apply_url=apply_url)
    write_json(folder / "job.json", job.model_dump(mode="json"))
    with playwright_api.sync_playwright() as pw:  # plan from the real form, as intake does
        b = pw.chromium.launch(headless=True)
        page = b.new_page()
        page.goto(FORM)
        questions = generic.discover(page.main_frame)
        b.close()
    write_json(folder / "answers_plan.json", plan(questions).model_dump(mode="json"))
    conn = open_db(paths, load_config(paths))
    app_id = tracker_repo.insert(conn, company="Mockco", role_title="Intern", job_url=job.url, run_id=run_id,
                                 resume_path=f"resumes/{run_id}/AlexExample_Resume.pdf")
    from helper.autosubmit import record_fill_run

    record_fill_run(conn, "earlier", "generic", "review", "applied", [])
    conn.commit()
    conn.close()
    options: dict[str, Any] = {"run": {"projects_per_resume": 5, "bullets_per_item": 2, "grad_date": "May 2027"},
                               "result": {"pdf": f"resumes/{run_id}/AlexExample_Resume.pdf"}, "submit_mode": mode}
    state = RunState(run_id=run_id, created_at="now", command="apply", url=job.url, application_id=app_id, options=options)
    set_step(state, "answers", "done")
    save_state(paths, state)
    return paths, run_id


def test_a_company_site_auto_submits_once_everything_is_filled(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from helper.apply import fill_run
    from helper.config import load_config

    paths, run_id = start(repo, FORM, mode="auto")  # Vatsal, 2026-11-16: company sites auto-submit too
    outcome = fill_run(paths, load_config(paths), run_id, headless=True, wait_minutes=0.5, poll_seconds=0.3)
    printed = capsys.readouterr().out
    assert "helper clicked Submit once" in printed, printed
    assert outcome.status == "applied", outcome.message  # helper saw the thank-you page
    saved = json.loads((paths.runs / run_id / "fill_log.json").read_text(encoding="utf-8"))
    assert all(r["ok"] for r in saved) and len(saved) == 11


def test_blocked_closed_or_empty_pages_are_not_used_as_a_description() -> None:
    assert generic.readable("Engineer Intern", "We build data tools for logistics teams. " * 20)
    assert not generic.readable("Access Denied", "You don't have permission to access this page. " * 20)
    assert not generic.readable("Engineer Intern", "This position is no longer available. " + "More text. " * 60)
    assert not generic.readable("www.example.com", "Loading")


# --------------------------------------------------------------------------- pages that turn helper's browser away


class FakePage:
    def __init__(self, status: int, text: str = "") -> None:
        self.status_code, self.text = status, text


class FakeSession:
    def __init__(self, pages: dict[str, FakePage]) -> None:
        self.pages, self.asked = pages, []

    def get(self, url: str, params: Any = None, timeout: int = 0) -> FakePage:
        self.asked.append(url)
        return self.pages.get(url, FakePage(404))


JIBE_URL = "https://mockbank.jibeapply.com/jobs/6233"
QUALIFICATIONS = "".join(f"<li>Experience building {t} services in Python with FastAPI, SQL and Docker.</li>"
                         for t in ("retrieval", "agent", "evaluation", "ingestion", "search", "reporting", "billing"))
JIBE_PAGE = ("<html><head><script type=\"application/ld+json\">" + json.dumps({
    "@context": "http://schema.org", "@type": "JobPosting", "title": "Machine Learning Engineer",
    "description": "<p>Job ID 2026-6233<br>Type: Full-Time</p>", "qualifications": f"<ul>{QUALIFICATIONS}</ul>",
    "skills": "UNAVAILABLE", "hiringOrganization": {"@type": "Organization", "name": "Mockbank of Florida"},
    "jobLocation": {"@type": "Place", "address": {"addressLocality": "Coral Gables", "addressRegion": "Florida"}},
}) + "</script><script>window._jibe = {\"apply_url\":\"https:\\/\\/careers-mockbank.icims.com\\/jobs\\/6233\\/login\"};"
    "</script></head><body><div ng-app></div></body></html>")


def test_a_page_s_jobposting_data_gives_the_employer_and_description() -> None:
    found = generic.job_posting_ld([JIBE_PAGE.split('ld+json">')[1].split("</script>")[0]])
    assert (found.title, found.company, found.location) == ("Machine Learning Engineer", "Mockbank of Florida",
                                                            "Coral Gables, Florida")
    assert "- Experience building retrieval services" in found.description and "UNAVAILABLE" not in found.description
    assert generic.job_posting_ld(['{"@type": "Organization", "name": "Mockco"}', "not json"]) is None
    remote = generic.job_posting_ld(['{"@type": "JobPosting", "title": "Intern", "jobLocation": {"address": '
                                     '{"addressLocality": "Remote", "addressRegion": "UNAVAILABLE"}}}'])
    assert remote.location == "Remote"  # iCIMS's placeholder isn't a place


def test_a_description_that_holds_its_sections_is_read_once() -> None:  # UHS, 2026-12-10
    found = generic.job_posting_ld([json.dumps({
        "@type": "JobPosting", "title": "Software Engineer Intern*",
        "description": "<p>Responsibilities</p><p>Build reports and dashboards.</p><p>Requirements:</p>"
                       "<ul><li>Basic SQL scripting experience required.</li></ul>",
        "responsibilities": "<p>Build reports and dashboards.</p>",
        "qualifications": "<p>Requirements:</p><ul><li>Basic SQL scripting experience required.</li></ul>",
        "skills": "UNAVAILABLE"})])
    assert found.title == "Software Engineer Intern"
    assert found.description.count("Build reports") == 1 and found.description.count("SQL scripting") == 1


def test_when_the_browser_is_turned_away_the_page_itself_is_read() -> None:
    session = FakeSession({JIBE_URL: FakePage(200, JIBE_PAGE)})
    job = generic.fetch_job(JIBE_URL, session, scan=lambda url: generic.Scan(title="403 Forbidden",
                                                                             description="403 Forbidden"))
    assert (job.company, job.role_title, job.location) == ("Mockbank of Florida", "Machine Learning Engineer",
                                                           "Coral Gables, Florida")
    assert job.apply_url == "https://careers-mockbank.icims.com/jobs/6233/login" and session.asked == [JIBE_URL]


def test_a_company_page_that_applies_on_a_stopped_site_gets_the_stop_message(monkeypatch: pytest.MonkeyPatch) -> None:
    from helper import apply

    taleo_page = JIBE_PAGE.replace("https:\\/\\/careers-mockbank.icims.com\\/jobs\\/6233\\/login",
                                   "https:\\/\\/mockbank.taleo.net\\/careersection\\/2\\/jobapply.ftl?job=6233")
    assert taleo_page != JIBE_PAGE
    session, real = FakeSession({JIBE_URL: FakePage(200, taleo_page)}), generic.fetch_job
    turned_away = generic.Scan(description="403 Forbidden")
    monkeypatch.setattr(generic, "fetch_job", lambda url: real(url, session, scan=lambda u: turned_away))
    with pytest.raises(NeedsUser, match="helper doesn't fill Taleo") as stop:
        apply.fetch_job(JIBE_URL + "?jr_id=6adb96c6389e06bb41ad2d1f")
    assert f"helper resume {JIBE_URL}`" in str(stop.value)  # the tracking tag is gone
    assert apply.fetch_job(JIBE_URL, purpose="resume").company == "Mockbank of Florida"
    # the same page applying on iCIMS is an iCIMS run (helper signs in there; Vatsal, 2026-11-15)
    session.pages[JIBE_URL] = FakePage(200, JIBE_PAGE)
    assert apply.fetch_job(JIBE_URL).ats == "icims"


def test_other_jobs_under_a_posting_are_not_its_description() -> None:
    # Microsoft's careers site (2026-12-07): the panels under the posting named Azure Functions and Linux as gaps and
    # put "Data Science: PhD Internship Opportunities" in the text the eligibility check reads
    page = ("Software Engineer: Intern Opportunities for University Students, CoreAI, Redmond\nApply now\nOverview\n"
            "Come build community, explore your passions and do your best work at Microsoft. " * 4 +
            "\nRequired Qualifications\nCurrently pursuing Master's Degree in Computer Science or related technical "
            "field.\nMicrosoft is an equal opportunity employer.\n\nInsights from previous hires\nTop skills\n"
            "Azure Functions\nPreviously worked as\n1. Software Engineer II\nSimilar jobs\n"
            "Data Science: PhD Internship Opportunities - Redmond\nSenior Software Engineer - Linux Platform Engineer\n")
    job = generic.fetch_job("https://apply.careers.microsoft.com/careers/job/1970393557114913",
                            scan=lambda url: generic.Scan(title="Software Engineer: Intern Opportunities", company="Microsoft",
                                                          description=page))
    text = job.description_text
    assert text.endswith("Microsoft is an equal opportunity employer.") and "Master's Degree" in text
    assert "Azure Functions" not in text and "PhD" not in text and "Linux" not in text
    # a heading like that in a page's first lines is never where the posting ends
    assert generic.drop_related_jobs("Similar jobs\n" + "Build data pipelines. " * 40).startswith("Similar jobs")


def test_an_apply_link_that_ends_at_a_robot_check_is_left_to_vatsal() -> None:
    with pytest.raises(NeedsUser, match="us.bigjobs.example.*check you are not a robot.*rule 6"):
        generic.fetch_job("https://jobs.example.com/x/1", FakeSession({}), scan=lambda url: generic.Scan(
            title="SQL Developer", description="x" * 600, robot_check="us.bigjobs.example"))


def test_a_robot_check_page_is_recognized(browser: Any) -> None:
    page = browser.new_page()
    page.set_content("<body><p>You are now being redirected.</p><p>First we just need to check you are not a robot"
                     "</p></body>")
    assert generic.robot_check(page)
    page.set_content("<body><p>We build robots for warehouses.</p></body>")
    assert not generic.robot_check(page)
    page.close()


def test_a_robot_box_on_a_successfactors_sign_in_doesnt_hide_the_posting(browser: Any) -> None:
    # Moody's and BMW (2026-12-23): the posting was read, and the sign-in its Apply leads to asks "Confirm you are not
    # a robot". helper stopped there, and nine postings got no resume
    posting = ("<title>Career Opportunities: Software Engineering Summer Intern (14597)</title>"
               "<h1>Career Opportunities: Software Engineering Summer Intern (14597)</h1><p>" + "Build backend services. " * 40
               + "</p><button id='applyButton_top' onclick=\"location.href='/career?_s.crb=abc'\">Apply</button>")
    sign_in = ("<title>Career Opportunities: Sign In</title><h1>Career Opportunities: Sign In</h1><p>Already have an account?</p>"
               "<label for=username>Email Address:</label><input id=username><label for=password>Password:</label>"
               "<input id=password type=password><p>Confirm you are not a robot:*</p><button>Sign In</button>")
    page = browser.new_page()
    page.route("https://career8.successfactors.com/**", lambda r: r.fulfill(
        body=sign_in if "_s.crb" in r.request.url else posting, content_type="text/html"))
    page.goto("https://career8.successfactors.com/career?career_job_req_id=14597&career_ns=job_listing&company=MockProd")
    scan = generic.scan_page(page)
    assert scan.robot_check is None and scan.apply_url == "https://career8.successfactors.com/career?_s.crb=abc"
    assert "Software Engineering Summer Intern" in scan.title and "backend services" in scan.description
    page.close()


def test_an_apply_link_that_opens_a_new_tab_is_followed(browser: Any) -> None:
    page = browser.new_page()
    page.goto(f"file://{(FIXTURES / 'generic_apply_new_tab.html').resolve()}")
    scan = generic.scan_page(page)
    assert scan.title == "Data Engineer Intern" and scan.apply_url == FORM
    assert [q.label for q in scan.questions][:3] == ["First name", "Last name", "Email address"]
    page.context.close()  # and the tab the Apply link opened


def test_a_generic_site_name_is_not_the_employer() -> None:  # Fortinet on Oracle, 2026-11-16
    from helper.adapters.generic import _GENERIC_SITE_NAME, copyright_owner
    assert _GENERIC_SITE_NAME.match("Candidate Experience site") and not _GENERIC_SITE_NAME.match("Fortinet")
    assert copyright_owner("Contact Us\nCopyright © 2023 Fortinet, Inc. All Rights Reserved. Terms") == "Fortinet"
    assert copyright_owner("© 2019-2026 Laborie Medical Technologies Corp.") == "Laborie Medical Technologies"
    assert copyright_owner("All rights reserved") == ""
    # TI's Oracle site: both marks, and "Incorporated" spelled out (2026-12-01)
    assert copyright_owner("© Copyright 1995-2024 Texas Instruments Incorporated. All rights reserved.") == \
        "Texas Instruments"


def test_only_a_final_submit_button_counts_as_submitting() -> None:  # Fortinet on Oracle, 2026-11-16
    from playwright.sync_api import sync_playwright

    from helper.adapters.generic import SUBMIT_WATCH_JS, submit_clicked
    html = ("<button id=a>Apply With LinkedIn</button><button id=b>Apply Now</button><button id=c>Next</button>"
            "<button id=d>Submit Application</button>")
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        page = browser.new_page()
        page.set_content(html)
        page.evaluate(SUBMIT_WATCH_JS)
        for b in ("#a", "#b", "#c"):
            page.click(b)
        assert not submit_clicked(page)
        page.click("#d")
        assert submit_clicked(page)
        browser.close()


def test_a_company_sites_draft_saves_are_not_a_submit() -> None:  # Boston Scientific on Eightfold, 2026-11-17
    from helper.adapters.generic import is_submit_request
    assert not is_submit_request("https://bostonscientific.eightfold.ai/api/apply/v2/jobs/563602813862390", "POST")
    assert not is_submit_request("https://acme.com/careers/application/submit", "POST")  # the Submit click decides


def test_a_rippling_posting_names_the_employer_not_the_hiring_site() -> None:  # 2026-11-18
    from helper.adapters.generic import rippling_employer

    assert rippling_employer("https://ats.rippling.com/raptor-maps-inc/jobs/be25d98e") == "Raptor Maps"
    assert rippling_employer("https://ats.rippling.com/apexanalytix-careers/jobs/101ae05c").lower() == "apexanalytix"
    assert rippling_employer("https://ats.rippling.com/jobs/123") == ""
    # a one-word slug takes the posting's own spelling (GreenLancer, 2026-12-17), never a longer word that holds it
    text = "About GreenLancer\u2019s Internship Program. GreenLancer is a clean energy company. greenlancer-tools."
    assert rippling_employer("https://ats.rippling.com/greenlancer/jobs/2881d279", text) == "GreenLancer"
    assert rippling_employer("https://ats.rippling.com/greenlancer/jobs/2881d279", "Greenlancers unite") == "greenlancer"


def test_a_ukg_posting_names_the_employer_by_its_own_site() -> None:  # CAS and Melaleuca, 2026-11-20
    from helper.adapters.generic import _GENERIC_SITE_NAME, ukg_employer

    # UKG's host gave "Unknown" (recruiting.ultipro.com) and "Recruiting2" (recruiting2.ultipro.com); the employer
    # is named only by the footer link to its own site, and spelled as its description spells it
    assert _GENERIC_SITE_NAME.match("Recruiting2")
    assert ukg_employer("https://www.cas.org/careers", "Posting Details ... CAS uses intuitive technology") == "CAS"
    assert ukg_employer("https://melaleucajobs.com/", "At Melaleuca, you can feel it immediately.") == "Melaleuca"
    assert ukg_employer("https://melaleucajobs.com/", "A wellness company in Idaho Falls.") == ""  # never a guess
    assert ukg_employer("", "CAS uses intuitive technology") == ""


_FABRIC_SELECT = """<form>
<div class="field"><label for="fab-select1">State *</label>
  <div class="fab-Select"><div><button data-menu-id="fab-menu1" aria-haspopup="true" type="button">–Select–</button></div>
  <select id="fab-select1" name="state.value" required
          style="opacity:0;position:absolute;width:0;height:0"><option value=""></option></select></div>
</div>
</form>
<div id="fab-menu1" role="menu" style="display:none">
  <div role="menuitem" id="1">Alabama</div><div role="menuitem" id="47">Virginia</div>
  <div role="menuitem" id="48">Washington</div>
</div>
<script>
document.querySelector('button').onclick = () => { document.getElementById('fab-menu1').style.display = 'block'; };
for (const item of document.querySelectorAll('[role=menuitem]')) item.onclick = () => {
  const select = document.getElementById('fab-select1');
  select.innerHTML = '<option value="' + item.id + '" selected>' + item.innerText + '</option>';
  document.querySelector('button').innerText = item.innerText;
  document.getElementById('fab-menu1').style.display = 'none';
};
</script>"""


def test_a_styled_dropdown_with_an_empty_select_is_picked_from_its_menu(browser: Any, tmp_path: Path) -> None:
    """BambooHR keeps a dropdown's choices in a pop-up menu, and its real <select> stays empty until a pick; its
    state list spells the names out (All Options, 2026-11-18)."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content(_FABRIC_SELECT)
    (question,) = generic.discover(page)
    assert (question.field_name, question.label, question.type, question.options) == (
        "generic:state.value", "State", "select", [])
    state = PlannedAnswer(field=question.field_name, label="State", type="select", required=True, kind="auto",
                          value="WA", confidence=1.0, source="profile address")
    (result,) = generic.fill_form(page, [state], tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert (result.ok, result.value) == (True, "Washington")
    assert page.evaluate("() => document.getElementById('fab-select1').value") == "48"
    page.set_content(_FABRIC_SELECT)
    state.value = "Ontario"
    (result,) = generic.fill_form(page, [state], tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert not result.ok and "no option matches 'Ontario'" in result.detail
    page.close()


def test_a_select_whose_label_shares_its_id_is_read_and_filled(browser: Any, tmp_path: Path) -> None:
    """Paylocity gives each EEO question's <label> the select's own id, and the select names that id in
    aria-labelledby, so it has no labels: helper read 0 questions and the page refused Next with "This question is
    required." (Chartway's Gender, Ethnicity and Veteran Status, 2026-12-25)."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form>
      <div><div><span><label id="EEOQuestion-1" for="EEOQuestion-1">Gender</label></span></div>
        <div><div><div><div class="p-dropdownlist"><div class="p-dropdown-list-wrapper">
          <select id="EEOQuestion-1" aria-labelledby="EEOQuestion-1" required>
            <option value="0">Please Select</option><option value="1">Female</option><option value="2">Male</option>
            <option value="3">Decline to specify</option></select><span aria-hidden="true"></span>
        </div></div></div></div></div></div>
      <div><div><span><label id="EEOQuestion--2" for="EEOQuestion--2">Please select your Veteran Status
        (VETS-4212):</label></span></div>
        <div><div><div><div class="p-dropdownlist"><div class="p-dropdown-list-wrapper">
          <select id="EEOQuestion--2" aria-labelledby="EEOQuestion--2" required>
            <option value="0">Please Select</option><option value="-5">I am not a protected veteran</option>
            <option value="-6">I choose not to self-identify</option></select>
        </div></div></div></div></div></div>
    </form>""")
    got = {q.label: q for q in generic.discover(page)}
    assert list(got) == ["Gender", "Please select your Veteran Status (VETS-4212):"]
    gender = got["Gender"]
    assert (gender.type, gender.required, gender.options) == ("select", True, ["Female", "Male", "Decline to specify"])
    answer = PlannedAnswer(field=gender.field_name, label="Gender", type="select", required=True, kind="auto",
                           value="Male", confidence=1.0, source="profile eeo")
    (result,) = generic.fill_form(page, [answer], tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert result.ok
    assert page.evaluate("() => document.querySelector('select#EEOQuestion-1').value") == "2"
    page.close()


def test_a_select_whose_choices_load_late_is_picked_once_they_come(browser: Any, tmp_path: Path) -> None:
    """Avature loads a dataset question's choices from its server, and again after the privacy tick: IBM's "Are you a
    resident of China or South Korea?" held only "Select an option" when helper got there, and the page refused Next
    (2026-12-25). A reload that drops the pick gets it picked again."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form><div><label for="32764">Are you a resident of China or South Korea?</label>
      <div><select name="32764" id="32764" required><option value="">Select an option</option></select></div></div>
      </form>
      <script>
        const s = document.getElementById('32764');
        const load = () => { s.innerHTML = '<option value="">Select an option</option>'
          + '<option value="37">Yes</option><option value="38">No</option>'; };
        setTimeout(load, 800);
        let reloaded = false;  // the first pick sets off one more load, which empties it
        s.addEventListener('change', () => { if (!reloaded) { reloaded = true; setTimeout(load, 50); } });
      </script>""")
    answer = PlannedAnswer(field="generic:32764", label="Are you a resident of China or South Korea?", type="select",
                           required=True, kind="auto", value="No", confidence=1.0, source="rule")
    page.evaluate("() => document.getElementById('32764').parentElement.setAttribute('data-helper-key', 'generic:32764')")
    (result,) = generic.fill_form(page, [answer], tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert (result.ok, result.value) == (True, "No")
    assert page.evaluate("() => document.getElementById('32764').value") == "38"
    page.close()


def test_a_month_box_read_as_text_gets_year_and_month(browser: Any, tmp_path: Path) -> None:
    """Avature's education "Start Date" is a type=month box that discover reads as text: "September 1, 2025" typed in
    as text left it empty (IBM, 2026-12-25)."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form><div><label for="s">Start Date</label><input type="month" id="s" name="37299-5-1"></div>
      <div><label for="e">End date</label><input type="month" id="e" name="37299-4-1"></div></form>""")
    start, end = generic.discover(page)
    plan = [PlannedAnswer(field=q.field_name, label=q.label, type=q.type, required=False, kind="auto", value=v,
                          confidence=1.0, source="the profile's schools")
            for q, v in ((start, "October 1, 2021"), (end, "May 1, 2025"))]
    results = generic.fill_form(page, plan, tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert all(r.ok for r in results)
    assert page.evaluate("() => [s.value, e.value]") == ["2021-10", "2025-05"]
    page.close()


def test_a_numbered_box_never_takes_another_steps_answer(browser: Any, tmp_path: Path) -> None:
    """Cornerstone numbers each step's boxes from field-0 again, and a refill's plan holds every step's answers: step
    1's First Name, Last Name and Email got "Full Legal Name:", "Preferred Name" and "Decline to self identify" from
    later steps (Chartway, 2026-12-25). A label that only shows the picked value after " * " is the same question."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form><div><label>First Name*<input></label></div><div><label>Last Name*<input></label></div>
      <div><label>Email*<input type="email"></label></div></form>""")
    keys = [q.field_name for q in generic.discover(page)]
    assert keys == ["generic:field-0", "generic:field-1", "generic:field-2"]

    def a(field: str, label: str, value: str) -> Any:
        return PlannedAnswer(field=field, label=label, type="text", required=True, kind="auto", value=value,
                             confidence=1.0, source="profile")

    plan = [a("generic:field-0", "First Name", "Alex"), a("generic:field-1", "Last Name", "Example"),
            a("generic:field-2", "Email", "alex@mockmail.test"),
            a("generic:field-0", "Full Legal Name:", "Alex Example"),
            a("generic:field-1", "Preferred Name: (optional)", "Alex Example"),
            a("generic:field-2", "Preferred Pronouns: (optional)", "Decline to self identify")]
    results = generic.fill_form(page, plan, tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert page.evaluate("() => [...document.querySelectorAll('input')].map(i => i.value)") == [
        "Alex", "Example", "alex@mockmail.test"]
    assert [r.ok for r in results][:3] == [True, True, True]
    page.close()


def test_a_required_box_the_page_filled_is_kept_and_not_asked(browser: Any) -> None:
    """IBM's Avature filled Country from his account and Cornerstone filled the job rows from the resume; helper asked
    Claude about every one of them (2026-12-25). An empty required box is still asked."""
    from helper.answers import PlannedAnswer
    from helper.apply import _keep_shown

    page = browser.new_page()
    page.set_content("""<form><div><label for="c">Country *</label><select id="c" name="c" required>
        <option value=""></option><option value="us" selected>United States</option></select></div>
      <div><label for="s">Skill / Certification *</label><input id="s" name="s" required value="Python"></div>
      <div><label for="d">Degree *</label><input id="d" name="d" required></div></form>""")
    questions = generic.discover(page)
    plan = [PlannedAnswer(field=q.field_name, label=q.label, type=q.type, required=True, kind="unknown", value=None)
            for q in questions]
    _keep_shown(generic, page.main_frame, plan)
    assert [(a.label, a.kind) for a in plan] == [("Country", "skip"), ("Skill / Certification", "skip"),
                                                  ("Degree", "unknown")]
    page.close()


def test_a_last_step_that_thanks_him_above_its_submit_button_is_not_the_confirmation(browser: Any) -> None:
    """Cornerstone's step 8 of 8 says "Thank you for applying with Chartway!" above its Submit button; helper logged
    the application as sent and closed the window before anything was sent (2026-12-25)."""
    from helper.adapters import common

    page = browser.new_page()
    page.set_content("""<h1>Summer Internship - Core Developer</h1><p>Step 8 of 8</p><h3>Submit Application</h3>
      <p>Thank you for applying with Chartway! We will be contacting those applicants who best meet our needs.</p>
      <button>Cancel</button><button>Save</button><button>Back</button><button>Submit</button>""")
    assert not common.is_confirmation(page)
    page.set_content("<h1>Thank you for applying with Chartway!</h1><p>We received your application.</p>")
    assert common.is_confirmation(page)
    page.close()


def test_a_dropdown_pick_the_page_drops_later_is_picked_again(browser: Any, tmp_path: Path) -> None:
    """IBM's Avature reloaded "Are you a resident of China or South Korea?" a moment after helper picked "No", and the
    page refused Next with "This field is required" (2026-12-25)."""
    import time as _time

    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form><div><label for="r">Are you a resident of China or South Korea?</label><select id="r"
        name="r" required><option value="">Select an option</option><option value="37">Yes</option>
        <option value="38">No</option></select></div>
      <div><label for="t">Phone</label><input id="t" name="t"></div></form>
      <script>
        const s = document.getElementById('r');
        let reloaded = false;  // the first pick sets off a reload of the choices a little later, which empties it
        s.addEventListener('change', () => {
          if (reloaded) return;
          reloaded = true;
          setTimeout(() => { s.innerHTML = '<option value="">Select an option</option>'
            + '<option value="37">Yes</option><option value="38">No</option>'; }, 450);
        });
      </script>""")
    questions = generic.discover(page)
    plan = [PlannedAnswer(field=q.field_name, label=q.label, type=q.type, required=True, kind="auto", value=v,
                          confidence=1.0, source="rule") for q, v in zip(questions, ["No", "555-0100"])]
    results = generic.fill_form(page, plan, tmp_path / "r.pdf", country=None, city=None,
                                pause=lambda: _time.sleep(0.4))
    assert all(r.ok for r in results), results
    assert page.evaluate("() => document.getElementById('r').value") == "38"
    page.close()


def test_an_earlier_planned_question_that_shows_later_on_the_page_is_filled(browser: Any) -> None:
    """Chartway's Race shows only after Ethnicity is picked; a refill's page plan didn't hold it, the old plan did, and
    the EEO page stalled with Race empty (2026-12-25)."""
    from helper.answers import PlannedAnswer
    from helper.apply import _shown_again

    page = browser.new_page()
    page.set_content("""<form><div><label for="e">Ethnicity</label><select id="e"><option>Please Select</option>
        <option>Hispanic or Latino</option><option>Other</option></select></div>
      <div><label for="r">Race</label><select id="r"><option>Please Select</option><option>Asian</option></select></div>
      <div><label for="field-9">City</label><input id="field-9"></div></form>""")

    def a(field: str, label: str, value: str) -> Any:
        return PlannedAnswer(field=field, label=label, type="select", required=True, kind="auto", value=value)

    ethnicity, race = a("generic:e", "Ethnicity", "Other"), a("generic:r", "Race", "Asian")
    other_step = a("generic:field-9", "Phone", "555")  # another step's box with this number
    got = _shown_again(generic, page.main_frame, [ethnicity, race, other_step], [ethnicity])
    assert got == [race]
    page.close()


def test_a_date_in_parts_takes_its_fieldsets_question(browser: Any) -> None:
    """IBM's Avature names each box of "Please indicate your day and month of birth" only "Month" and "Day"; they
    came to Claude as two bare boxes and held the page (2026-12-25)."""
    page = browser.new_page()
    page.set_content("""<form><div class="fieldSpec DateFormField isRequired"><fieldset>
      <legend id="35979-label">Please indicate your day and month of birth. This data is collected for pre-employment
        verification checks.<span aria-hidden="true"> *</span></legend>
      <input type="hidden" id="35979" name="35979" required>
      <div><div data-x="m"><label for="35979_month">Month</label><select id="35979_month" name="35979_month" required>
        <option value="">Select</option><option value="1">January</option><option value="2">February</option></select>
      </div><div><label for="35979_day">Day</label><select id="35979_day" name="35979_day" required>
        <option value="">Select</option><option value="1">1</option><option value="2">2</option></select></div></div>
      </fieldset></div>
      <div><label for="m2">Month</label><select id="m2" name="m2"><option>January</option></select></div></form>""")
    labels = [q.label for q in generic.discover(page)]
    assert labels[0].startswith("Please indicate your day and month of birth") and labels[0].endswith(": Month")
    assert labels[1].endswith("verification checks.: Day")
    assert labels[2] == "Month"  # no fieldset around it: the label stays as it is
    page.close()


def test_a_question_about_this_requirement_names_it(browser: Any) -> None:
    """IBM's "Can you meet this requirement?" follows "This job role requires the below working arrangement:" and
    "Hybrid" in the boxes before it, and came to Claude without them (2026-12-25)."""
    from helper.answers import plan_answers

    page = browser.new_page()
    page.set_content("""<form><fieldset>
      <div class="fieldSpec"><div>This job role requires the below working arrangement:</div></div>
      <div class="fieldSpec"><label for="20399"></label><div>Hybrid<input type="hidden" id="20399" value="1"></div></div>
      <div class="fieldSpec"><label for="20400">Can you meet this requirement?<span> *</span></label>
        <select name="20400" id="20400" required><option value="">Select an option</option><option>Yes</option>
        <option>No</option></select></div></fieldset></form>""")
    (question,) = generic.discover(page)
    assert question.label == ("This job role requires the below working arrangement: Hybrid Can you meet this "
                              "requirement?")
    page.close()


def test_a_select2_search_that_lists_nothing_until_typed_is_searched(browser: Any, tmp_path: Path) -> None:
    """IBM's Avature university list (Select2) showed "No results found" until a name was typed into the search field
    it opens, and the box stayed empty (2026-12-26)."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form><div class="fieldSpec"><label for="uni" id="uni-label">University *</label>
      <select id="uni" name="uni" class="select2-hidden-accessible" aria-hidden="true" tabindex="-1"><option></option></select>
      <span class="select2 select2-container"><span class="selection"><span class="select2-selection" role="combobox"
        aria-labelledby="uni-label" aria-haspopup="true" aria-expanded="false" aria-required="true" tabindex="0">
        <span class="select2-selection__rendered">Select an option</span></span></span></span></div></form>
    <script>
      const schools = ['Northeastern Illinois University', 'Northeastern University', 'Northwestern University'];
      const combo = document.querySelector('[role=combobox]');
      combo.addEventListener('click', () => {
        if (document.querySelector('.select2-container--open')) return;
        document.body.insertAdjacentHTML('beforeend', `<span class="select2-container select2-container--open">
          <span class="select2-dropdown"><span class="select2-search"><input class="select2-search__field"
          type="search" aria-controls="uni-results"></span><ul id="uni-results" role="listbox">
          <li role="alert" class="select2-results__message">No results found</li></ul></span></span>`);
        combo.setAttribute('aria-expanded', 'true');
        combo.setAttribute('aria-owns', 'uni-results');
        const field = document.querySelector('.select2-search__field');
        field.addEventListener('input', () => {
          const hits = schools.filter(s => field.value.length >= 3 && s.toLowerCase().includes(field.value.toLowerCase()));
          document.getElementById('uni-results').innerHTML = hits.length
            ? hits.map(h => `<li role="treeitem" class="select2-results__option">${h}</li>`).join('')
            : '<li role="alert" class="select2-results__message">No results found</li>';
          document.querySelectorAll('#uni-results [role=treeitem]').forEach(li => li.addEventListener('mouseup', () => {
            const sel = document.getElementById('uni');
            sel.innerHTML = `<option selected>${li.innerText}</option>`;
            document.querySelector('.select2-selection__rendered').innerText = li.innerText;
            document.querySelector('.select2-container--open').remove();
            combo.setAttribute('aria-expanded', 'false');
          }));
        });
      });
    </script>""")
    # the hidden list and the box that searches it read as two questions, as on IBM's page; either one fills it
    hidden, shown = generic.discover(page)
    assert (hidden.field_name, shown.label) == ("generic:uni", "University")
    answer = PlannedAnswer(field=hidden.field_name, label=hidden.label, type="select", required=True,
                           kind="auto", value="Northeastern University", confidence=1.0, source="Claude (confirm)")
    (result,) = generic.fill_form(page, [answer], tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert (result.ok, result.value) == (True, "Northeastern University"), result
    assert page.evaluate("() => document.getElementById('uni').value") == "Northeastern University"
    page.close()


def test_boxes_named_anew_on_every_load_are_found_by_their_label(browser: Any, tmp_path: Path) -> None:
    """Rippling gives its inputs random names on each page load, so the names helper planned with were gone by
    the fill (Raptor Maps, 2026-11-18)."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form><div><label for="a1">First name *</label><input id="a1" name="Zq81kd" required></div>
        <div><label for="a2">Email *</label><input id="a2" name="Pp0x7" required></div></form>""")
    first = PlannedAnswer(field="generic:HXr2ADQd0", label="First name", type="text", required=True, kind="auto",
                          value="Alex", confidence=1.0, source="profile")
    email = PlannedAnswer(field="generic:JvrSJysdPe", label="Email", type="text", required=True, kind="auto",
                          value="alex@example.com", confidence=1.0, source="profile")
    results = generic.fill_form(page, [first, email], tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert [r.ok for r in results] == [True, True]
    assert page.evaluate("() => [document.getElementById('a1').value, document.getElementById('a2').value]") == [
        "Alex", "alex@example.com"]
    page.close()


def test_a_key_that_names_another_question_on_this_load_is_found_by_its_label(browser: Any, tmp_path: Path) -> None:
    """Rippling numbers its boxes by position: the planned input-74 ("currently require") was the next question
    ("in the future") in the window, so that one got both answers and the first stayed empty (apexanalytix, 2026-12-11)."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form>
        <div><label for="input-70">Do you currently require Visa Sponsorship? *</label><input id="input-70" required></div>
        <div><label for="input-74">Will you require Visa Sponsorship in the future? *</label><input id="input-74" required>
        </div></form>""")
    now = PlannedAnswer(field="generic:input-74", label="Do you currently require Visa Sponsorship?", type="text",
                        required=True, kind="auto", value="now", confidence=1.0, source="rule")
    later = PlannedAnswer(field="generic:input-78", label="Will you require Visa Sponsorship in the future?",
                          type="text", required=True, kind="auto", value="later", confidence=1.0, source="rule")
    results = generic.fill_form(page, [now, later], tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert [r.ok for r in results] == [True, True]
    assert page.evaluate("() => [document.getElementById('input-70').value, document.getElementById('input-74').value]"
                         ) == ["now", "later"]
    page.close()


def test_a_required_select_deep_under_a_long_notice_is_read(browser: Any) -> None:
    """apexanalytix's AI consent dropdown on Rippling sits nine levels under its notice, names itself only "Select",
    and was never read, so it stayed empty (2026-12-11). A nameless "Search" box that isn't required stays skipped."""
    page = browser.new_page()
    page.set_content("""<form>
      <div><div><div><p>AI Employment Candidate Notice and Consent Form *</p><p>We use AI to sort applications.</p>
        </div></div>
        <div data-testid="field"><div><div data-testid="customQuestions.x"><div><div data-testid="select-controller">
          <div><div id="field-55" role="combobox" aria-haspopup="listbox" aria-label="Select" aria-required="true"
            tabindex="0"><p>Select</p></div></div></div></div></div></div></div></div>
      <div><div><p>Phone number *</p></div><div><div><div><div><div><div><div>
        <div id="cc" role="combobox" aria-label="Search" tabindex="0"></div></div></div></div></div></div></div></div>
        <input id="ph" name="phone" required></div>
    </form>""")
    fields = page.evaluate(generic.DISCOVER_JS)
    consent = [f for f in fields if f["key"] == "generic:field-55"]
    assert consent and consent[0]["label"].startswith("AI Employment Candidate Notice and Consent Form")
    assert consent[0]["type"] == "select" and consent[0]["required"]
    assert not [f for f in fields if f["key"] == "generic:cc"]
    page.close()


def test_a_choice_whose_own_text_ends_in_a_semicolon_is_ticked(browser: Any, tmp_path: Path) -> None:
    """Port Authority's race options end in ";" (Jobvite, 2026-12-11): the empty piece after it was read as a second
    choice, and "no option matches ''" left the required question empty."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form><fieldset id="race"><legend>What is your race? Select one or more. *</legend>
        <label><input type="checkbox" name="race" value="a"> Asian- A person having origins in Asia, for example
        Thailand, and Vietnam;</label>
        <label><input type="checkbox" name="race" value="w"> White- A person having origins in Europe;</label>
        </fieldset></form>""")
    fields = page.evaluate(generic.DISCOVER_JS)
    race = next(f for f in fields if f["label"].startswith("What is your race"))
    answer = PlannedAnswer(field=race["key"], label=race["label"], type="multi_select", required=True, kind="confirm",
                           value="Asian- A person having origins in Asia, for example Thailand, and Vietnam;",
                           confidence=0.9, source="profile")
    results = generic.fill_form(page, [answer], tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert results[0].ok, results[0].detail
    assert page.evaluate("() => [...document.querySelectorAll('input[name=race]')].map(e => e.checked)") == [True, False]
    page.close()


def test_a_box_drawn_again_after_an_earlier_pick_is_still_found(browser: Any, tmp_path: Path) -> None:
    """Picking Workable's Notice Period redrew the form, and the resume box (named anew on every draw) lost the mark
    helper's reading put on it: "SVGs not supported by this browser.: field not found on the page" (Thorlabs,
    2026-12-08)."""
    from helper.answers import PlannedAnswer

    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    page = browser.new_page()
    page.set_content("""<form>
      <div><label for="np">Notice Period *</label><select id="np" name="notice" required>
        <option value="">Select</option><option>Available immediately</option><option>Other</option></select></div>
      <div id="cvbox"></div></form>
    <script>
      let draws = 0;  // the whole section is drawn anew, as React swaps it, so no mark on it survives
      const draw = () => { draws++; document.getElementById('cvbox').outerHTML =
        `<div id="cvbox"><div><span>Resume *</span><input type="file" id="cv_${draws}" required></div></div>`; };
      draw();
      document.getElementById('np').addEventListener('change', draw);
    </script>""")
    notice = PlannedAnswer(field="generic:notice", label="Notice Period", type="select", required=True, kind="auto",
                           value="Other", confidence=1.0, source="Claude")
    resume = PlannedAnswer(field="generic:cv_0", label="Resume", type="file", required=True, kind="file",
                           value=None, confidence=1.0, source="the tailored resume PDF")
    results = generic.fill_form(page, [notice, resume], pdf, country=None, city=None, pause=lambda: None)
    assert [(r.label, r.ok) for r in results] == [("Notice Period", True), ("Resume", True)]
    assert page.evaluate("() => document.querySelector('#cvbox input').files[0].name") == pdf.name
    # Workable kept an earlier window's upload in its draft, so the box read "Replace file", not the planned label
    page.set_content("""<form><div><label for="em">Email *</label><input id="em" name="email" required></div>
      <div><label for="cv_7">Replace file</label><input type="file" id="cv_7" required></div></form>""")
    (result,) = generic.fill_form(page, [resume], pdf, country=None, city=None, pause=lambda: None)
    assert result.ok and page.evaluate("() => document.getElementById('cv_7').files[0].name") == pdf.name
    page.set_content("""<form><div><label for="a">Replace file</label><input type="file" id="a"></div>
      <div><label for="b">Cover letter</label><input type="file" id="b"></div></form>""")
    (result,) = generic.fill_form(page, [resume], pdf, country=None, city=None, pause=lambda: None)
    assert not result.ok  # two upload boxes: never guess which one is the resume's
    page.close()


def test_upload_boxes_named_file_input_take_the_words_beside_them(browser: Any) -> None:
    """BambooHR's upload boxes are both aria-label="file-input"; the cover letter box got the resume (All Options,
    2026-11-18)."""
    page = browser.new_page()
    page.set_content("""<form>
        <div><p>Cover Letter*</p><div><button type="button">Upload</button><input type="file" aria-label="file-input"></div></div>
        <div><p>Resume*</p><div><button type="button">Upload</button><input type="file" aria-label="file-input"></div></div>
        </form>""")
    assert [q.label for q in generic.discover(page)] == ["Cover Letter", "Resume"]
    page.close()


def test_the_country_is_picked_before_the_state(browser: Any, tmp_path: Path) -> None:
    """A country pick can reset the state list (All Options' BambooHR, 2026-11-18)."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form>
        <div><label for="st">State *</label><select id="st" name="state"><option></option><option>Washington</option></select></div>
        <div><label for="co">Country *</label><select id="co" name="country"><option></option><option>United States</option></select></div>
        </form>
        <script>document.getElementById('co').onchange = () => { document.getElementById('st').value = ''; };</script>""")

    def choice(field: str, label: str, key: str, value: str) -> PlannedAnswer:
        return PlannedAnswer(field=field, label=label, key=key, type="select", required=True, kind="auto", value=value,
                             confidence=1.0, source="profile address")

    results = generic.fill_form(page, [choice("generic:state", "State", "address_state", "Washington"),
                                       choice("generic:country", "Country", "address_country", "United States")],
                                tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert all(r.ok for r in results)
    assert page.evaluate("() => [document.getElementById('st').value, document.getElementById('co').value]") == [
        "Washington", "United States"]
    page.close()


RIPPLING = f"file://{(FIXTURES / 'rippling_form.html').resolve()}"


def test_a_rippling_form_is_read_whole(browser: Any) -> None:
    """Rippling's uploads sit in drop-zone labels, its dropdowns are role=combobox, and its custom questions are
    role=radio divs with the question beside them: helper read the focus area as "Full Stack", asked Vatsal for the
    phone code's "Search" box, and never saw the sponsorship dropdowns (Raptor Maps, apexanalytix, 2026-11-18)."""
    page = browser.new_page()
    page.goto(RIPPLING)
    got = {q.label: q for q in generic.discover(page)}
    assert list(got) == ["Résumé", "First name", "Pronouns", "Phone number", "Cover letter",
                         "Do you currently require Visa Sponsorship?",
                         "Are you able to work in Greensboro, NC May 2027 through August 2027?", "Gender"]
    assert (got["Résumé"].type, got["Résumé"].required) == ("file", True)
    assert (got["Pronouns"].type, got["Pronouns"].options) == ("select", ["He/Him", "She/Her", "They/Them"])
    assert (got["Gender"].type, got["Gender"].options) == ("select", ["Male", "Female", "Decline to self-identify"])
    visa = got["Do you currently require Visa Sponsorship?"]
    assert (visa.type, visa.options) == ("radio", ["Strong No", "No", "Yes", "Strong Yes"])
    # Rippling draws the required mark with CSS (::after "*"), so it's in no text (apexanalytix, 2026-11-18)
    assert visa.required and not got["Gender"].required and not got["Pronouns"].required
    where = got["Are you able to work in Greensboro, NC May 2027 through August 2027?"]
    assert (where.type, where.options, where.required) == ("radio", ["Yes", "No", "I plan to relocate."], True)
    # reading the dropdowns' choices picked nothing
    assert page.evaluate("() => [document.getElementById('f20').value, document.getElementById('f78').innerText]") == [
        "", "Select..."]
    page.close()


def test_a_workable_dropdown_is_read_as_one_named_choice(browser: Any) -> None:
    """Workable wraps each dropdown in a <label> holding only its icon and names it with aria-labelledby; a hidden
    twin input carries the value and the required mark. helper read "Notice Period" as a text box named "SVGs not
    supported by this browser." and the twin as a second required text question "CA_2109" (Thorlabs, 2026-12-08)."""
    page = browser.new_page()
    page.set_content("""<form>
      <div><span><span><strong>*</strong></span><span id="CA_2109_label"><strong>Notice Period</strong></span></span>
        <div><label><div><input id="input_CA_2109_input" role="combobox" aria-haspopup="listbox"
            aria-controls="input_CA_2109_listbox" aria-autocomplete="list" aria-labelledby="CA_2109_label"
            placeholder="Select an option…" type="text" readonly>
          <svg><title>SVGs not supported by this browser.</title></svg><span>SVGs not supported by this browser.</span>
          </div></label>
          <input name="CA_2109" required tabindex="-1" aria-hidden="true" value=""
                 style="position:absolute;opacity:0;width:1px;height:1px">
          <ul id="input_CA_2109_listbox" role="listbox" hidden>
            <li role="option">Available immediately</li><li role="option">2 weeks</li><li role="option">Other</li></ul>
        </div></div>
      <div><label for="pay">What is your required pay rate?</label><input id="pay" name="CA_26547" required></div>
    </form>
    <script>
      const box = document.getElementById('input_CA_2109_input'), list = document.getElementById('input_CA_2109_listbox');
      box.addEventListener('click', () => { list.hidden = false; box.setAttribute('aria-expanded', 'true'); });
      document.addEventListener('keydown', e => { if (e.key === 'Escape') list.hidden = true; });
    </script>""")
    got = {q.label: q for q in generic.discover(page)}
    assert list(got) == ["Notice Period", "What is your required pay rate?"]
    notice = got["Notice Period"]
    assert (notice.field_name, notice.type, notice.required) == ("generic:input_CA_2109_input", "select", True)
    assert notice.options == ["Available immediately", "2 weeks", "Other"]
    page.close()


def test_a_rippling_form_is_filled(browser: Any, tmp_path: Path) -> None:
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.goto(RIPPLING)
    questions = {q.label: q for q in generic.discover(page)}

    def answer(label: str, value: str) -> PlannedAnswer:
        q = questions[label]
        return PlannedAnswer(field=q.field_name, label=label, type=q.type, required=q.required, kind="auto",
                             value=value, confidence=1.0, source="profile")

    page.goto(RIPPLING)  # a new load names the boxes anew, as Rippling does
    results = generic.fill_form(page, [answer("Do you currently require Visa Sponsorship?", "No"),
                                       answer("Are you able to work in Greensboro, NC May 2027 through August 2027?",
                                              "I plan to relocate."),
                                       answer("Gender", "Male"), answer("Pronouns", "He/Him")],
                                tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert [(r.ok, r.value) for r in results] == [(True, "No"), (True, "I plan to relocate."), (True, "Male"),
                                                  (True, "He/Him")], [r.detail for r in results]
    assert page.evaluate("""() => [
        document.querySelector('[role=radio][aria-label=No]').getAttribute('aria-checked'),
        document.querySelector('input[value="I plan to relocate."]').checked,
        document.getElementById('f78').innerText, document.getElementById('f20').value]""") == [
        "true", True, "Male", "He/Him"]
    page.close()


_DROPZONE = """<body><form><h1>Tech Data Analytics Intern</h1>
<div class="phff-field"><label for="fn">First Name*</label><input id="fn" required></div>
<div class="phff-field"><label for="em">Email*</label><input id="em" type="email" required></div>
<div id="phff-field-cloudWidget" class="phff-resume-group"><p>Upload Resume*</p>
  <div class="dz-clickable"><span>Upload Resume</span> RESUME/CV<p>DOC, DOCX, HTML, PDF or TXT</p></div></div>
</form>
<input type="file" class="dz-hidden-input" style="visibility:hidden;position:absolute;top:0;left:0;height:0;width:0">
</body>"""


def test_a_dropzone_upload_box_is_found_and_takes_the_resume(browser: Any, tmp_path: Path) -> None:
    """Disney's careers site (2026-11-18): Dropzone's real file box sits at the end of the page with no name or label,
    so helper never uploaded the resume."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content(_DROPZONE)
    upload = next(q for q in generic.discover(page) if q.type == "file")
    assert (upload.label, upload.required) == ("Upload Resume", True)
    pdf = tmp_path / "VatsalPatel_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    results = generic.fill_form(page, [PlannedAnswer(field=upload.field_name, label=upload.label, type="file",
                                                     required=True, kind="auto", value=str(pdf), confidence=1.0,
                                                     source="resume")],
                                pdf, country=None, city=None, pause=lambda: None)
    assert [r.ok for r in results] == [True], [r.detail for r in results]
    assert page.evaluate("() => document.querySelector('input.dz-hidden-input').files[0].name") == pdf.name
    page.close()


def test_a_phenom_thank_you_page_is_a_confirmation(browser: Any) -> None:
    """Disney's careers site (2026-11-18): a finished application lands on the "apply-thankyou" page, which helper
    didn't know, so it kept waiting after Vatsal submitted."""
    page = browser.new_page()
    page.route("https://join.example.com/**", lambda route: route.fulfill(
        status=200, content_type="text/html", body="<body><h1>You're all set</h1></body>"))
    for path, confirmed in [("global/en/apply-thankyou?jobSeqNo=X1&status=success", True),
                            ("global/en/applythankyou?jobSeqNo=X1", True),
                            ("global/en/hvhapply?jobSeqNo=X1", False),
                            ("global/en/job/10164672/Thank-You-Card-Designer", False)]:
        page.goto(f"https://join.example.com/{path}")
        assert generic.is_confirmation(page) is confirmed, path
    page.close()


def test_a_submit_button_the_site_keeps_turned_off_is_counted_apart(browser: Any) -> None:  # apexanalytix, 2026-11-18
    page = browser.new_page()
    page.set_content('<form><button type="submit" data-testid="Apply" aria-disabled="true">Apply</button></form>')
    assert generic.submit_buttons(page) == [] and generic.disabled_submit_buttons(page) == 1
    page.set_content('<form><button type="submit">Apply</button></form>')
    assert len(generic.submit_buttons(page)) == 1 and generic.disabled_submit_buttons(page) == 0
    page.close()


def test_a_name_from_the_site_s_address_is_spelled_as_the_posting_spells_it() -> None:  # SAP, 2026-11-23
    from helper.adapters.generic import as_spelled

    assert as_spelled("sap", "SAP iXp Intern. At SAP, we help. Join SAP's team.") == "SAP"
    assert as_spelled("veeva", "Veeva Systems builds cloud software.") == "Veeva"
    assert as_spelled("acme", "We build rockets.") == "Acme"  # never named: title case as before
    assert as_spelled("sap", "a sappy story") == "Sap"  # a whole word only


def test_the_careers_sites_brand_beats_a_payroll_entity() -> None:  # Disney, 2026-11-25
    from helper.adapters.generic import employer_brand

    text = ("Technology is at the heart of Disney's past. Disney Entertainment and ESPN Product & Technology builds "
            "for Disney+. Join Disney in The Woodlands, Texas.")
    url = "https://join.disneycareers.com/global/en/job/10164423/Media-Engineering-Intern"
    assert employer_brand("Woodlands Entertainment LLC PAY SVC", url, text) == "Disney"
    assert employer_brand("Disney Entertainment & Sports LLC", url, text) == "Disney Entertainment & Sports"
    # a site named for the employer keeps the posting's own name; a site whose name the posting never uses too
    assert employer_brand("Garmin International, Inc.", "https://careers.garmin.com/jobs/1", "Garmin " * 4) == \
        "Garmin International"
    assert employer_brand("Acme Robotics", "https://jobs.example-host.com/1", "We build robots.") == "Acme Robotics"
    # the site's own name read as the company (Corning, 2026-12-18: "Corningjobs"; Disney: "disneycareers")
    corning = "Corning's Advanced Optics team in Fairport builds software tools."
    assert employer_brand("Corningjobs", "https://corningjobs.corning.com/job/Fairport-Intern/1", corning) == "Corning"
    assert employer_brand("disneycareers", "https://www.disneycareers.com/en/job/orlando/x/391/1", text) == "Disney"
    assert employer_brand("Corning", "https://corningjobs.corning.com/job/Fairport-Intern/1", corning) == "Corning"


def test_oracle_s_site_name_gives_the_employer_in_front() -> None:  # JPMC, 2026-11-23
    from helper.adapters.generic import site_employer

    assert site_employer("JPMC Candidate Experience page") == "JPMC"
    assert site_employer("Candidate Experience site") == ""
    assert site_employer("Veeva Careers") == "Veeva Careers"
    assert site_employer("Amazon.jobs") == "Amazon"  # 2026-11-24


def test_workable_posting_comes_from_its_api_not_the_apply_form():
    """Serko (2026-11-24): the list's link opened Workable's form, so the company read as "Apply" and the description
    was only the form's labels."""
    from helper.adapters.generic import fetch_job, workable_job

    class Resp:
        def __init__(self, data: Any, status: int = 200) -> None:
            self.status_code, self._data = status, data

        def json(self) -> Any:
            return self._data

    class Session:
        def __init__(self) -> None:
            self.urls: list[str] = []

        def get(self, url: str, timeout: int = 30) -> Resp:
            self.urls.append(url)
            if url.endswith("/accounts/serko-ltd"):
                return Resp({"name": "Serko Ltd"})
            if url.endswith("/jobs/2BD3D4F4DE"):
                return Resp({"title": "Software Engineer 1", "remote": False,
                             "locations": [{"city": "Seattle", "region": "Washington", "country": "United States"},
                                           {"city": "Hidden", "hidden": True}],
                             "description": "<p>Build the <b>experience layer</b>.</p>",
                             "requirements": "<ul><li>Web development</li></ul>", "benefits": "<p>$90,000</p>"})
            return Resp({}, 404)

    from helper.models import FormQuestion

    scanned: list[str] = []

    def form_only(url: str) -> Any:  # the form's questions still come from the page: an empty plan filled nothing
        scanned.append(url)
        return generic.Scan(title="Apply", description="AUTOFILL APPLICATION", questions=[
            FormQuestion(label="Expected Salary", field_name="generic:salary", type="text", required=True)])

    session = Session()
    job = fetch_job("https://apply.workable.com/serko-ltd/j/2BD3D4F4DE/apply", session=session, scan=form_only)
    assert [q.label for q in job.questions] == ["Expected Salary"]
    assert scanned == ["https://apply.workable.com/serko-ltd/j/2BD3D4F4DE/apply"]
    assert (job.company, job.role_title, job.location, job.ats) == (
        "Serko Ltd", "Software Engineer 1", "Seattle, Washington", "workable")
    assert "experience layer" in job.description_text and "Web development" in job.description_text
    assert "Requirements" in job.description_text and "Apply" not in job.company
    assert job.apply_url == "https://apply.workable.com/serko-ltd/j/2BD3D4F4DE/apply"
    assert workable_job("https://example.com/careers/1", session=session) is None
    assert workable_job("https://apply.workable.com/gone/j/X1/", session=session) is None  # 404: the page is read



def test_a_successfactors_page_title_names_the_employer() -> None:  # CNH, Gainwell and others, 2026-12-31
    from helper.adapters.generic import sf_site_company as name
    from helper.companies import same_company

    assert name("Firmware Software Intern Job Details | CNH", "Join") == "CNH"  # join.cnh.com
    assert name("Tactical Autonomy Co-Op Job Details | MIT Lincoln Laboratory", "Ll") == "MIT Lincoln Laboratory"
    assert name("Business Analyst Job Details | Gainwell Technologies LLC", "Gainwelltechnologies") == "Gainwell Technologies"
    assert name("Embedded Intern Job Details | Leonardo DRS, Inc.", "Leonardodrs") == "Leonardo DRS"
    assert name("Data Analyst Intern Job Details | Acuity Inc.", "acuityinc") == "Acuity Inc."
    # a name the tracker already holds stays: another spelling could hide an earlier application
    assert name("Product Intern Job Details | TE Connectivity", "TE") == "TE"
    assert name("Software Engineer Job Details | Seagate Technology", "Seagate") == "Seagate"
    assert name("Data Science Intern Job Details | AZGROUPPROD", "Allianz") == "Allianz"
    assert name("Careers at Acme", "Join") == "Join"
    assert same_company("Bmwgroup", "BMW Group") and same_company("Gainwelltechnologies", "Gainwell Technologies")
    assert same_company("Gainwelltechnologies", "Gainwell Technologies LLC") and same_company("acuityinc", "Acuity Inc.")
    assert not same_company("Meta", "Metabase") and not same_company("Loop", "Loopnet") and not same_company("", "")


def test_a_question_labelled_one_level_above_its_choices_is_read(browser: Any) -> None:
    # eGourmet's PrismHR form, 2026-12-31: each question's <label id="<field name>_label"> sits seven levels above its
    # radios, so three required questions read as raw field names, optional, and were skipped
    def radio(name: str, value: str) -> str:
        return (f'<label class="option"><div><label><span><input type="radio" name="{name}" value="{value}" '
                f'aria-label="{value}"></span></label></div>{value}</label>')

    def question(name: str, words: str, label_id: str, *choices: str) -> str:
        return (f'<div class="cell"><div class="field"><label {label_id}>{words}</label><div><div>'
                + "".join(radio(name, c) for c in choices) + "</div></div></div></div>")

    page = browser.new_page()
    page.set_content('<form><div class="cell"><label for="n">First Name *</label><input id="n" name="first"></div>'
                     '<h3>Additional Information</h3>'
                     + question("q.1.response", "Are you eligible for employment in the U.S.? (required)",
                                'id="q.1.response_label"', "Yes", "No")
                     + question("q.2.response", "What is your shift availability? (required)", "", "Mornings", "Nights")
                     + "<button type=submit>Submit</button></form>")
    read = {f["key"]: f for f in page.main_frame.evaluate(generic.DISCOVER_JS)}
    work, shift = read["generic:q.1.response"], read["generic:q.2.response"]
    assert (work["label"], work["required"], work["options"]) == ("Are you eligible for employment in the U.S.?", True,
                                                                  ["Yes", "No"])
    assert (shift["label"], shift["required"], shift["options"]) == ("What is your shift availability?", True,
                                                                     ["Mornings", "Nights"])
    assert page.locator('[data-helper-key="generic:q.1.response"] input').count() == 2  # its own choices, no one else's


_REACT_SELECT_1 = """<form><div class="cell"><label for="st">State/Province: (required)</label>
<div class="Select"><div class="Select-control"><div><div class="Select-input">
<input id="st" role="combobox" aria-expanded="false" aria-haspopup="false" aria-owns="" style="width:5px"></div></div></div></div></div>
<div class="cell"><label id="q.shift_label">What is your shift availability? (required)</label><div><div>
<label for="q.shift"><div><label><span><input type="radio" name="q.shift" aria-label="AM Shift (6am-3pm, 8am-5pm Friday)"
value="AM Shift (6am-3pm, 8am-5pm Friday)"></span></label></div>AM Shift (6am-3pm, 8am-5pm Friday)</label>
<label for="q.shift"><div><label><span><input type="radio" name="q.shift" aria-label="PM Shift (11am-8pm)"
value="PM Shift (11am-8pm)"></span></label></div>PM Shift (11am-8pm)</label></div></div></div>
<button type="submit">Submit</button></form>
<script>
const box = document.querySelector('.Select'), input = box.querySelector('input');
const close = () => { const m = box.querySelector('.Select-menu'); if (m) m.remove();
  input.setAttribute('aria-expanded', 'false'); input.setAttribute('aria-haspopup', 'false'); input.setAttribute('aria-owns', ''); };
const open = () => { close(); const m = document.createElement('div');
  m.className = 'Select-menu'; m.id = 'rs--list'; m.setAttribute('role', 'listbox');
  for (const s of ['Alabama', 'Alaska', 'Washington', 'Wyoming'].filter(s => s.toLowerCase().includes(input.value.toLowerCase()))) {
    const o = document.createElement('div'); o.setAttribute('role', 'option'); o.textContent = s;
    o.addEventListener('mousedown', e => { e.preventDefault(); input.value = ''; close();
      let v = box.querySelector('.Select-value');
      if (!v) { v = document.createElement('div'); v.className = 'Select-value'; input.parentElement.before(v); }
      v.innerHTML = '<span class="Select-value-label" role="option" aria-selected="true">' + s + '</span>'; });
    m.append(o); }
  box.append(m); input.setAttribute('aria-expanded', 'true'); input.setAttribute('aria-haspopup', 'true');
  input.setAttribute('aria-owns', 'rs--list'); };
input.addEventListener('mousedown', open); input.addEventListener('input', open);
input.addEventListener('blur', () => { input.value = ''; close(); });
input.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
</script>"""


_REACT_SELECT_5 = """<form><div class="frow"><div id="address-country"><label class="req">Country</label>
<div class="react-select" data-at="2"><div class="react-select__control"><div class="react-select__value-container">
<div class="react-select__single-value" style="position:absolute">United States</div>
<div class="react-select__input-container"><input id="f[country]" type="text" role="combobox" aria-autocomplete="list"
 aria-expanded="false" aria-haspopup="true" value=""></div></div></div><input type="hidden" name="f[country]" value="US"></div>
<select class="phone" id="f[country]"><option>Canada</option><option selected>United States</option></select></div>
<div><label class="req">State</label><div class="react-select" data-at="3"><div class="react-select__control">
<div class="react-select__value-container"><div class="react-select__placeholder" style="position:absolute">State</div>
<div class="react-select__input-container"><input id="f[town]" type="text" role="combobox" aria-autocomplete="list"
 aria-expanded="false" aria-haspopup="true" value=""></div></div></div><input type="hidden" name="f[town]" value=""></div>
<select class="phone" id="f[town]"><option>blank</option><option>Oregon</option><option>Washington</option></select></div>
<div><label for="zip">Zipcode</label><input id="zip" type="text" required></div></div>
<button type="submit">Submit</button></form><style>.phone {display: none} .req::after {content: "*"}</style>
<script>
const LISTS = {2: ['Canada', 'United States', 'Mexico'], 3: ['Oregon', 'Washington', 'West Virginia']};
for (const box of document.querySelectorAll('.react-select')) {
  const input = box.querySelector('input[role=combobox]'), at = box.dataset.at, control = box.firstElementChild;
  const close = () => { const m = box.querySelector('.react-select__menu'); if (m) m.remove();
    input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-controls'); };
  const open = () => { close(); const m = document.createElement('div');
    m.className = 'react-select__menu'; m.id = 'react-select-' + at + '-listbox';
    LISTS[at].filter(s => s.toLowerCase().includes(input.value.toLowerCase())).forEach((s, i) => {
      const o = document.createElement('div'); o.className = 'react-select__option'; o.textContent = s;
      o.id = 'react-select-' + at + '-option-' + i;
      o.addEventListener('click', () => { input.value = ''; close();
        const shown = box.querySelector('.react-select__single-value, .react-select__placeholder');
        shown.className = 'react-select__single-value'; shown.textContent = s;
        box.querySelector('input[type=hidden]').value = s; });
      m.append(o); });
    box.append(m); input.setAttribute('aria-expanded', 'true'); input.setAttribute('aria-controls', m.id); };
  control.addEventListener('mousedown', () => { input.focus(); box.querySelector('.react-select__menu') ? close() : open(); });
  input.addEventListener('input', open);
  input.addEventListener('keydown', e => { if (e.key === 'Escape') close(); if (e.key === 'ArrowDown') open(); });
}
</script>"""


def test_pinpoints_react_dropdowns_are_read_by_their_label_and_picked(browser: Any, tmp_path: Path) -> None:
    # Wolverine's Pinpoint form, 2027-01-01: every React-Select 5 dropdown read as a text box, and Country was named by
    # the value it shows, "United States", whose remembered answer was "Washington"
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content(_REACT_SELECT_5)
    root = page.main_frame
    country, state, zipcode = generic.discover(root)
    assert (country.label, country.type, country.options) == ("Country", "select", ["Canada", "United States", "Mexico"])
    assert (state.label, state.type, state.options) == ("State", "select", ["Oregon", "Washington", "West Virginia"])
    assert (zipcode.label, zipcode.type, zipcode.required) == ("Zipcode", "text", True)
    assert generic.empty_required(root) == ["State", "Zipcode"]  # Country already shows one
    answers = [PlannedAnswer(field=f.field_name, label=f.label, type=f.type, required=False, options=f.options,
                             kind="auto", value=v, confidence=1.0)
               for f, v in ((country, "United States"), (state, "Washington"))]
    results = generic.fill_form(root, answers, tmp_path / "resume.pdf", country="United States", city="Seattle",
                                pause=lambda: None)
    assert [(r.ok, r.value) for r in results] == [(True, "United States"), (True, "Washington")]
    assert page.locator("input[type=hidden][name='f[town]']").input_value() == "Washington"
    assert generic.empty_required(root) == ["Zipcode"]


def test_yes_no_questions_sharing_one_sections_fieldset_keep_their_own_marks(browser: Any, tmp_path: Path) -> None:
    # Wolverine's Pinpoint form, 2027-01-01: every question sits in one <fieldset>, and four of its five Yes/No
    # questions were "not found on the page" when helper came to fill them
    from helper.answers import PlannedAnswer

    def question(n: int, words: str) -> str:
        return (f'<div class="q"><label for="a_{n}"><span>{words}</span></label><div>' + "".join(
            f'<div><div><div id="l{n}{v}" style="display:none">{words} {v}</div><input type="radio" id="a_{n}_{v}" '
            f'name="a[{n}]" aria-labelledby="l{n}{v}" value="{v}" required><label for="a_{n}_{v}">{text}</label></div></div>'
            for v, text in (("true", "Yes"), ("false", "No"))) + "</div></div>")

    page = browser.new_page()
    page.set_content('<form><fieldset id="questions"><legend>2. Questions</legend>'
                     + question(9, "Are you willing to work in our office 5 days a week?")
                     + question(22, "Are you legally authorized to work in the United States?")
                     + question(23, "Will you now require visa sponsorship?")
                     + '<div><label for="why">Why us?</label><textarea id="why"></textarea></div></fieldset>'
                     # a question's own fieldset, with the box that explains its Yes
                     '<fieldset id="own"><legend>Do you have a relative here?</legend><label><input type="radio" name="r" '
                     'value="1">Yes</label><label><input type="radio" name="r" value="0">No</label>'
                     '<label for="who">If yes, who?</label><input type="text" id="who"></fieldset></form>')
    root = page.main_frame
    found = {f.label: f for f in generic.discover(root)}
    office, allowed, sponsor, relative = (found[label] for label in (
        "Are you willing to work in our office 5 days a week?", "Are you legally authorized to work in the United States?",
        "Will you now require visa sponsorship?", "Do you have a relative here?"))
    answers = [PlannedAnswer(field=f.field_name, label=f.label, type="radio", required=True, options=f.options, kind="auto",
                             value=v, confidence=1.0)
               for f, v in ((office, "Yes"), (allowed, "Yes"), (sponsor, "No"), (relative, "No"))]
    results = generic.fill_form(root, answers, tmp_path / "resume.pdf", country="United States", city="Seattle",
                                pause=lambda: None)
    assert [(r.ok, r.value) for r in results] == [(True, "Yes"), (True, "Yes"), (True, "No"), (True, "No")]
    assert page.locator("input:checked").evaluate_all("all => all.map(e => e.name + e.value)") == [
        "a[9]true", "a[22]true", "a[23]false", "r0"]


def test_an_old_react_dropdown_and_radios_in_empty_labels_are_filled(browser: Any, tmp_path: Path) -> None:
    # eGourmet's PrismHR form, 2026-12-31: the State box (React-Select 1) read as text, so the typed "WA" was gone when
    # helper left it, and no shift choice matched, because each radio sits in a label with no words of its own
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content(_REACT_SELECT_1)
    root = page.main_frame
    state, shift = generic.discover(root)
    assert (state.label, state.type, state.required) == ("State/Province:", "select", True)
    assert state.options == ["Alabama", "Alaska", "Washington", "Wyoming"]
    assert shift.options == ["AM Shift (6am-3pm, 8am-5pm Friday)", "PM Shift (11am-8pm)"]
    assert generic.empty_required(root) == ["State/Province:", "What is your shift availability?"]
    answers = [PlannedAnswer(field=q.field_name, label=q.label, type=q.type, required=True, options=q.options,
                             kind="auto", value=value, confidence=1.0)
               for q, value in ((state, "WA"), (shift, "AM Shift (6am-3pm, 8am-5pm Friday)"))]
    results = generic.fill_form(root, answers, tmp_path / "resume.pdf", country="United States", city="Seattle",
                                pause=lambda: None)
    assert [(r.ok, r.value) for r in results] == [(True, "Washington"), (True, "AM Shift (6am-3pm, 8am-5pm Friday)")]
    assert page.locator(".Select-value-label").inner_text() == "Washington"
    assert page.locator("input[type=radio]").first.is_checked() and generic.empty_required(root) == []


def test_a_check_inside_the_form_doesnt_hold_the_fill(browser: Any, monkeypatch: Any) -> None:
    # Dover's forms hold Cloudflare's check above Submit, and it stays there once passed: helper waited for it to go
    # away and filled nothing (Zingage, 2026-12-31). The check and Submit stay Vatsal's (rule 6)
    from types import SimpleNamespace

    from helper import apply as ap
    from helper.browser import captcha_visible, check_beside_form

    page = browser.new_page()
    page.context.route("https://challenges.cloudflare.com/**", lambda route: route.fulfill(
        status=200, content_type="text/html", body="<p>Verify you are human</p>"))
    form = ('<form><label for="e">Email *</label><input id="e" required>'
            '<iframe src="https://challenges.cloudflare.com/turnstile" width="300" height="{h}"></iframe>'
            '<button type="submit">Submit application</button></form>')
    page.context.route("https://jobs.example.com/apply**", lambda route: route.fulfill(
        status=200, content_type="text/html", body=form.format(h=65)))
    said: list[str] = []
    monkeypatch.setattr(ap, "_say", said.append)
    monkeypatch.setattr(ap, "_wait_out_captcha", lambda *a: pytest.fail("helper waited for the check before filling"))
    adapter = SimpleNamespace(find_form=lambda p: p.main_frame)
    seen = {"captcha": False}
    assert ap._open_form(page, adapter, "https://jobs.example.com/apply/1", 1, 0.1, seen) is page.main_frame
    assert "yours (rule 6)" in said[0] and not seen["captcha"]
    assert captcha_visible(page) and ap._robot_check(page)  # still there: auto mode never submits past it
    page.set_content(form.format(h=600))  # a check that takes the page over is waited out as before
    page.wait_for_timeout(300)
    assert captcha_visible(page) and not check_beside_form(page)


def test_dover_posting_comes_from_its_own_data_not_its_blank_page():
    """Avary.ai and Zingage (2026-12-31): Dover draws its postings by script into a page titled "Dover", so all three
    read as company "Dover", title "Dover"."""
    from helper.adapters.generic import dover_job, fetch_job
    from helper.models import FormQuestion

    posting = {"client_name": "Acme Voice", "title": "\U0001f4bb Software Engineer Intern", "active": True,
               "locations": [{"location_type": "REMOTE", "name": "United States"},
                             {"location_type": "IN_OFFICE", "location_option": {"display_name": "New York, NY"}}],
               "user_provided_description": "<p>Build <b>voice agents</b>.</p>",
               "compensation": {"open_to_sharing_comp": True, "lower_bound": 30, "upper_bound": 45,
                                "salary_range_type": "HOURLY"}}
    live, closed = "11111111-2222-3333-4444-555555555555", "99999999-2222-3333-4444-555555555555"

    class Resp:
        def __init__(self, data: Any, status: int = 200) -> None:
            self.status_code, self._data = status, data

        def json(self) -> Any:
            return self._data

    class Session:
        def get(self, url: str, timeout: int = 30) -> Resp:
            if url == f"https://app.dover.io/api/v1/inbound/application-portal-job/{live}":
                return Resp(posting)
            if url.endswith(closed):
                return Resp({**posting, "active": False})
            return Resp({}, 404)

    def form_only(url: str) -> Any:  # the form's questions still come from the page
        return generic.Scan(title="Dover", description="", questions=[
            FormQuestion(label="First Name", field_name="generic:firstName", type="text", required=True)])

    link = f"https://app.dover.io/apply/job/{live}/"
    job = fetch_job(link, session=Session(), scan=form_only)
    assert (job.company, job.role_title, job.ats) == ("Acme Voice", "Software Engineer Intern", "dover")
    assert job.location == "Remote (United States); New York, NY"
    assert "voice agents" in job.description_text and "$30 - $45 per hour" in job.description_text
    assert [q.label for q in job.questions] == ["First Name"] and job.apply_url == link
    assert dover_job(f"https://app.dover.io/apply/job/{closed}/", session=Session()) is None  # closed: the page is read
    assert dover_job("https://example.com/careers/1", session=Session()) is None


_COVERED_FORM = """<form>
<div><label for="fn">First name *</label><input id="fn" name="firstname" required></div>
<div><label for="em">Email *</label><input id="em" name="email" aria-required="true"></div>
<div><label for="sal">Expected Salary</label><span>*</span><input id="sal" name="salary" required></div>
<div><label for="cv">Resume *</label><input id="cv" name="cv" type="file" required></div>
<div><label for="nt">Notes</label><textarea id="nt" name="notes"></textarea></div>
<button type="submit" onclick="window.sent = true; return false;">Submit application</button>
</form>
<div role="dialog" aria-modal="true" aria-label="Cookie Consent" data-ui="cookie-consent"
     style="position:fixed;left:0;right:0;bottom:0;height:100%;background:rgba(0,0,0,.4);z-index:9">
  <p>This website uses cookies to improve user's experience.</p>
  <button onclick="window.cookies='accepted'; this.parentNode.remove()">Accept all</button>
  <button onclick="window.cookies='declined'; this.parentNode.remove()">Decline all</button>
</div>"""


def test_the_live_form_s_empty_required_fields_and_a_covering_cookie_banner(browser: Any) -> None:
    """Serko's Workable form (2026-11-24): the plan had no questions, so helper typed nothing, found nothing missing,
    and clicked Submit under a cookie notice that covered the page. The form itself says what's still empty."""
    page = browser.new_page()
    page.set_content(_COVERED_FORM)
    root = page.main_frame
    assert generic.empty_required(root) == ["First name", "Email", "Expected Salary", "Resume"]
    # the banner covers the button: the click is refused without pressing it, and the fill goes on in review mode
    form = page.main_frame
    assert generic.submit(form) is False and page.evaluate("() => window.sent") is None
    assert generic.decline_cookies(page) and page.evaluate("() => window.cookies") == "declined"
    assert not generic.decline_cookies(page)  # nothing left to decline
    # Akamai's Oracle site (2026-12-15): a "Your Cookie Choices" box with ACCEPT and DECLINE covered Next
    page.set_content('<button id="next">Next</button><div tabindex="-1" class="cookie-consent-modal">'
                     '<span role="document" id="cookieConsentMessage">Your Cookie Choices. We use cookies to ensure '
                     'the fast, reliable and secure operation of this website.</span>'
                     '<button onclick="window.cookies=\'accepted\'; this.parentNode.remove()">ACCEPT</button>'
                     '<button onclick="window.cookies=\'declined\'; this.parentNode.remove()">DECLINE</button></div>')
    assert generic.decline_cookies(page) and page.evaluate("() => window.cookies") == "declined"
    # Coherent's Oracle site (2026-12-22): OneTrust's preference center over Next, with only "Confirm My Choices":
    # the optional categories are switched off before confirming
    page.set_content('<button id="next">Next</button>'
                     '<div id="onetrust-consent-sdk"><div class="onetrust-pc-dark-filter" style="position:fixed;'
                     'inset:0;background:rgba(0,0,0,.5)"></div><div id="onetrust-pc-sdk" style="position:fixed;'
                     'top:10px;left:10px;width:300px;height:300px;background:#fff">'
                     '<input type="checkbox" checked disabled id="necessary">'
                     '<input type="checkbox" checked id="performance"><input type="checkbox" id="targeting">'
                     '<button class="save-preference-btn-handler onetrust-close-btn-handler" onclick="window.cookies='
                     "[...document.querySelectorAll('#onetrust-pc-sdk input')].map(c => c.checked ? 1 : 0).join('');"
                     "document.getElementById('onetrust-consent-sdk').remove()\">Confirm My Choices</button>"
                     '</div></div>')
    assert generic.decline_cookies(page) and page.evaluate("() => window.cookies") == "100"
    assert not generic.decline_cookies(page)
    # its banner first, over the backdrop, with only "Cookie Preferences" and "Accept All Cookies": the preferences
    # are opened and declined there, never "Accept All"
    page.set_content('<button id="next">Next</button>'
                     '<div id="onetrust-consent-sdk"><div class="onetrust-pc-dark-filter" style="position:fixed;'
                     'inset:0;background:rgba(0,0,0,.5)"></div>'
                     '<div id="onetrust-banner-sdk" style="position:fixed;bottom:0;left:0;width:400px;height:80px;'
                     'background:#fff"><p>We use cookies.</p><button id="onetrust-pc-btn-handler" onclick="document.'
                     "getElementById('onetrust-pc-sdk').style.display='block'\">Cookie Preferences</button>"
                     '<button id="onetrust-accept-btn-handler" onclick="window.cookies=\'accepted\'">Accept All '
                     'Cookies</button></div>'
                     '<div id="onetrust-pc-sdk" style="display:none;position:fixed;top:10px;left:10px;width:300px;'
                     'height:300px;background:#fff"><input type="checkbox" checked id="performance">'
                     '<button class="save-preference-btn-handler" onclick="window.cookies=document.getElementById('
                     "'performance').checked ? 'kept' : 'declined';document.getElementById('onetrust-consent-sdk')"
                     '.remove()">Confirm My Choices</button></div></div>')
    assert generic.decline_cookies(page) and page.evaluate("() => window.cookies") == "declined"
    page.set_content(_COVERED_FORM)
    assert generic.decline_cookies(page)
    page.fill("#fn", "Alex")
    page.fill("#em", "alex@example.com")
    page.fill("#sal", "100000")
    page.set_input_files("#cv", {"name": "AlexExample_Resume.pdf", "mimeType": "application/pdf", "buffer": b"%PDF"})
    assert generic.empty_required(root) == []
    page.close()


def test_an_upload_box_s_format_hint_isn_t_a_file_and_an_ignored_upload_fails(browser: Any, tmp_path: Path,
                                                                               monkeypatch: Any) -> None:
    """Netflix's Eightfold form (2026-12-20): the resume box ignored the file helper set, its hint ".pdf, .doc,
    .docx, .txt" read as an uploaded file's name, and auto-submit clicked a form that answered "cannot be left blank"."""
    import functools

    from helper.adapters import dom
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content('<form><div id="cvbox"><label>Upload your resume/CV *</label><div>Drag &amp; drop file</div>'
                     '<div>.pdf, .doc, .docx, .txt</div><input type="file" required style="display:none" '
                     'onchange="this.value=\'\'"><button type="button">Select file</button></div></form>')
    assert generic.empty_required(page.main_frame) == ["Upload your resume/CV"]
    answer = PlannedAnswer(field="generic:cv", label="Upload your resume/CV", type="file", required=True, kind="file",
                           key="resume", value=None, confidence=1.0, source="resume")
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    monkeypatch.setattr(dom, "wait_for_upload", functools.partial(dom.wait_for_upload, timeout_ms=500))
    ok, _, detail = dom._fill_one(page.main_frame, page.locator("#cvbox"), answer, pdf, None, str)
    assert not ok and "didn't take the file" in detail
    # a page that shows the uploaded file's name has it
    page.evaluate("() => { const d = document.createElement('div'); d.textContent = 'AlexExample_Resume.pdf';"
                  " document.querySelector('#cvbox').appendChild(d); }")
    assert generic.empty_required(page.main_frame) == []
    page.close()


def test_a_cookie_banner_drawn_with_the_form_is_declined_before_its_dropdowns_are_read(browser: Any) -> None:
    """Workable draws its form and its cookie notice after the page loads, so the first decline found nothing and
    the notice's backdrop blocked the clicks that open the dropdowns: "Notice Period" was read with no choices
    (Thorlabs, 2026-12-08)."""
    page = browser.new_page()
    page.set_content("""<div id="app"></div><script>
      setTimeout(() => {
        document.getElementById('app').innerHTML = `<form>
          <div><label for="em">Email *</label><input id="em" type="email" name="email" required></div>
          <div><span id="np_label">Notice Period</span><label><input id="np" role="combobox" aria-haspopup="listbox"
            aria-controls="np_list" aria-labelledby="np_label" readonly></label>
            <input name="CA_2109" required tabindex="-1" aria-hidden="true" style="opacity:0;width:1px">
            <ul id="np_list" role="listbox" hidden><li role="option">Available immediately</li>
              <li role="option">Other</li></ul></div></form>`;
        document.getElementById('np').addEventListener('click', () => {
          document.getElementById('np_list').hidden = false; });
        document.body.insertAdjacentHTML('beforeend', `<div role="dialog" aria-modal="true" aria-label="Cookie Consent"
          style="position:fixed;inset:0;background:rgba(0,0,0,.4);z-index:9"><p>This website uses cookies.</p>
          <button onclick="window.cookies='declined'; this.parentNode.remove()">Decline all</button></div>`);
      }, 300);
    </script>""")
    form = generic.find_form(page, timeout_ms=5000)
    assert form is not None and page.evaluate("() => window.cookies") == "declined"
    notice = {q.label: q for q in generic.discover(form)}["Notice Period"]
    assert (notice.type, notice.options, notice.required) == ("select", ["Available immediately", "Other"], True)
    # the hidden scan that starts a run (and --rescan) reads the same form under a banner already showing
    page.evaluate("""() => { document.getElementById('np_list').hidden = true; window.cookies = undefined;
      document.body.insertAdjacentHTML('beforeend', `<div role="dialog" aria-modal="true" aria-label="Cookie Consent"
        style="position:fixed;inset:0;background:rgba(0,0,0,.4);z-index:9"><p>This website uses cookies.</p>
        <button onclick="window.cookies='declined'; this.parentNode.remove()">Decline all</button></div>`); }""")
    scanned = {q.label: q for q in generic.scan_page(page).questions}["Notice Period"]
    assert (scanned.type, scanned.options) == ("select", ["Available immediately", "Other"])
    assert page.evaluate("() => window.cookies") == "declined"
    page.close()


def test_a_company_site_with_nothing_planned_never_auto_submits(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """An empty plan must not read as 'every required field is filled' (Serko, 2026-11-24)."""
    from helper.apply import fill_run
    from helper.config import load_config
    from helper.runs import write_json

    paths, run_id = start(repo, FORM, mode="auto")
    write_json(paths.runs / run_id / "answers_plan.json", {"answers": []})
    write_json(paths.runs / run_id / "eligibility.json", {"employment": "internship", "season": "summer"})
    from helper.convert import run_convert
    run_convert(paths, load_config(paths))  # the master list, which planning reads
    fill_run(paths, load_config(paths), run_id, headless=True, wait_minutes=0.05, poll_seconds=0.3)
    printed = capsys.readouterr().out
    assert "helper clicked Submit once" not in printed and "every condition holds" not in printed, printed
    # an empty plan on a form helper can read: it reads the form in the window (D. E. Shaw, 2026-12-01: the posting
    # was read behind a sign-in wall) and fills it, but a form read in the window never auto-submits
    assert "helper read the form on the page" in printed, printed
    assert "helper read this form in the window" in printed and "review mode" in printed, printed


def test_ashbys_success_banner_is_a_confirmation(browser: Any) -> None:  # Parallel Web Systems, 2026-11-25
    """Ashby's green banner, "Success. Thank you for submitting your application! We will be in touch if there is a
    fit.", was logged as submitted_unverified."""
    from helper.adapters import ashby

    page = browser.new_page()
    page.set_content("<body><h1>Early Career Software Engineer</h1><div role='alert'><p>Success</p><p>Thank you for "
                     "submitting your application! We will be in touch if there is a fit.</p></div></body>")
    assert ashby.is_confirmation(page) is True
    # CodeRabbit's own wording in the same banner (2026-11-25)
    page.set_content("<body><div role='alert'><p>Success</p><p>Hi there, we have received your application. We'll "
                     "review and will contact you if there are next steps.</p></div></body>")
    assert ashby.is_confirmation(page) is True
    page.set_content("<body><h1>Software Engineer</h1><button>Submit Application</button></body>")
    assert ashby.is_confirmation(page) is False
    page.close()


def test_each_companys_words_in_ashbys_success_banner_are_a_confirmation(browser: Any) -> None:  # Quora, 2026-12-16
    """Quora's banner, "Success. Thanks so much for applying to join us at Quora!", was logged as submitted_unverified
    after Vatsal's submit went through."""
    from helper.adapters import ashby

    page = browser.new_page()
    page.set_content("<body><div role='alert'><p>Success</p><p>Thanks so much for applying to join us at Quora! Our "
                     "hiring managers will review your application and get in touch if there is a fit.</p></div></body>")
    assert ashby.is_confirmation(page) is True  # the wording itself, on any site
    served: dict[str, str] = {}
    page.route("**/*", lambda route: route.fulfill(body=served.get(route.request.url, ""), content_type="text/html"))

    def shown_at(url: str, body: str) -> bool:
        served[url] = f"<html><body>{body}</body></html>"
        page.goto(url)
        return ashby.is_confirmation(page)

    banner = "<div role='alert'><p>Success</p><p>Thanks! Our recruiting team will be in touch.</p></div>"
    # any company's own words under the banner's "Success" title, on Ashby's own page
    assert shown_at("https://jobs.ashbyhq.com/acme/1/application", banner) is True
    # not the same words on a company's own page
    assert shown_at("https://careers.acme.com/jobs/1", banner) is False
    # Ashby's CAPTCHA error over the form, and a "Success" heading in a posting, aren't confirmations
    assert shown_at("https://jobs.ashbyhq.com/acme/2/application", "<form><button>Submit Application</button></form>"
                    "<div role='alert'><p>ERROR</p><p>There was a problem verifying this submission with CAPTCHA.</p>"
                    "</div>") is False
    assert shown_at("https://jobs.ashbyhq.com/acme/3", "<h2>Success</h2><p>Apply now to help our customers grow.</p>") \
        is False
    page.close()


def test_jobvite_and_lifeattiktok_pages_name_the_employer_and_the_role(browser: Any) -> None:  # 2026-12-04
    # McKinstry's Jobvite page was read as company "Jobvite", role "McKinstry Careers"; TikTok's own site as "Lifeattiktok"
    body = "<p>" + "Acme Widgets builds better buildings. " * 8 + "</p>"
    jobvite = ('<html><head><title>Acme Widgets Careers - AI Intern</title>'
               '<meta property="og:title" content="Acme Widgets Co., LLC is looking for AI Intern."></head><body>'
               '<h1>Acme Widgets Careers</h1><h2 class="jv-header">AI Intern</h2>'
               f'<p class="jv-job-detail-meta">Internships Seattle, Washington</p><div class="jv-job-detail-description">'
               f'{body}</div></body></html>')
    tiktok = ('<html><head><title>Data Project Intern - 2027 Start</title></head><body><h2>Data Project Intern - 2027 Start'
              '</h2><div class="description">' + "<p>TikTok builds AI data for model training at TikTok.</p>" * 6
              + "</div></body></html>")
    page = browser.new_page()
    page.route("https://jobs.jobvite.com/**", lambda route: route.fulfill(status=200, content_type="text/html",
                                                                       body=jobvite))
    page.route("https://lifeattiktok.com/**", lambda route: route.fulfill(status=200, content_type="text/html",
                                                                        body=tiktok))
    page.goto("https://jobs.jobvite.com/acmewidgets/job/oAbCdEf")
    title, company, _ = generic.read_posting(page)
    assert (title, company) == ("AI Intern", "Acme Widgets")
    page.goto("https://lifeattiktok.com/search/7715241627905100037")
    title, company, _ = generic.read_posting(page)
    assert (title, company) == ("Data Project Intern - 2027 Start", "TikTok")
    page.close()
    # a heading that names no employer: og:title's "<entity> is looking for", without its legal tail
    assert generic.jobvite_title({"h1": "Open Positions", "ogtitle": "McKinstry Co., LLC is looking for AI Intern.",
                                  "jv": "AI Intern"}, "Open Positions", "Jobvite") == ("AI Intern", "McKinstry")
    assert generic.jobvite_title({"h1": "Careers at Acme", "title": "Acme - Data Intern"}, "Careers at Acme",
                                 "Jobvite") == ("Data Intern", "Acme")


def test_a_heading_with_its_field_label_reads_as_the_role() -> None:  # NetJets on SuccessFactors, 2026-12-14
    from helper.adapters.generic import without_label

    assert without_label("Title:  Software Engineering Intern (NJUS)") == "Software Engineering Intern (NJUS)"
    assert without_label("Job Title: Data Analyst") == "Data Analyst"
    assert without_label("Title IX Coordinator") == "Title IX Coordinator"
    assert without_label("Software Engineer, Title: Platform") == "Software Engineer, Title: Platform"


def test_an_avature_page_whose_heading_is_the_employer_reads_the_job_title_line(browser: Any) -> None:  # 2026-12-14
    # Synopsys's Avature page was read as role "Synopsys": its h1 is the employer, the role sits under "Job Title"
    from helper.adapters.generic import labelled_title

    body = ('<html><head><title>Synopsys</title></head><body><h1>Synopsys</h1><main><h3>General Information</h3>'
            '<div>Job Title </div><div>AI Engineering Summer 2027 Internship</div><div>Job ID </div><div>20050</div>'
            + "<p>Synopsys builds silicon design tools for Synopsys customers.</p>" * 6 + "</main></body></html>")
    page = browser.new_page()
    page.route("https://synopsys.avature.net/**", lambda route: route.fulfill(status=200, content_type="text/html",
                                                                            body=body))
    page.goto("https://synopsys.avature.net/careers/JobDetail/20050")
    title, company, _ = generic.read_posting(page)
    assert (title, company) == ("AI Engineering Summer 2027 Internship", "Synopsys")
    page.close()
    assert labelled_title("General Information\nJob Title:\n  Data Analyst Intern  \nJob ID\n7") == "Data Analyst Intern"
    assert labelled_title("Your job title will be Analyst") == ""
    # Taleo's heading is "Job Description"; the role follows it with the requisition number (MassDOT, 2026-12-14)
    taleo = ('<html><head><title>Job Description</title></head><body><h1>Job Description</h1><main>'
             '<div>Job Description - IT Application Business Analyst Developer Intern Summer 2027 (260007U1)</div>'
             + "<p>MassDOT builds AI applications for MassDOT staff.</p>" * 6 + "</main></body></html>")
    page = browser.new_page()
    page.route("https://massanf.taleo.net/**", lambda route: route.fulfill(status=200, content_type="text/html",
                                                                         body=taleo))
    page.goto("https://massanf.taleo.net/careersection/ex/jobdetail.ftl?job=260007U1")
    title, _, _ = generic.read_posting(page)
    assert title == "IT Application Business Analyst Developer Intern Summer 2027"
    page.close()
    # Kaiser Permanente's Taleo page leads with its "My Account" box (2026-12-24)
    kp = ('<html><head><title>Job Description</title></head><body><h1>My Account</h1><main>'
          '<div>Welcome. You are not signed in.</div><div>Job Description - Data Analytics-Bachelors-Intern (1468655)</div>'
          + "<p>The analytics team builds NLP models for care navigation.</p>" * 6 + "</main></body></html>")
    page = browser.new_page()
    page.route("https://kp.taleo.net/**", lambda route: route.fulfill(status=200, content_type="text/html", body=kp))
    page.goto("https://kp.taleo.net/careersection/external/jobdetail.ftl?job=1468655")
    title, _, _ = generic.read_posting(page)
    assert title == "Data Analytics-Bachelors-Intern"
    page.close()


def test_a_career_site_host_names_the_employer_without_the_sites_own_words() -> None:  # Crocs on SuccessFactors
    from helper.adapters.generic import label_employer

    text = "At Crocs, Inc. we make comfort. Crocs is hiring an Applied AI Intern."
    assert label_employer("careers crocsinc", text) == "Crocs"
    assert label_employer("acme careers", "Acme builds rockets.") == "Acme"
    assert label_employer("zinc", "Zinc makes batteries.") == "Zinc"  # too short to lose an "inc"
    assert label_employer("careers", "") == "Careers"  # nothing else to name


def test_comeet_titles_name_the_employer_and_capitals_read_as_names() -> None:  # VAST Data, Meyer, 2026-11-30
    from helper.adapters.generic import comeet_title, shout_to_title

    assert comeet_title("Job opportunity: Top Graduate Software Engineer -  V-Force - RTP at VAST Data", "Comeet") == (
        "Top Graduate Software Engineer - V-Force - RTP", "VAST Data")
    assert comeet_title("Data Engineer", "Comeet") == ("Data Engineer", "Comeet")
    assert shout_to_title("MEYER DISTRIBUTING") == "Meyer Distributing"
    assert shout_to_title("IBM") == "IBM" and shout_to_title("VAST Data") == "VAST Data"
    assert shout_to_title("SAIC") == "SAIC" and shout_to_title("AT&T SERVICES") == "AT&T SERVICES"


def test_an_address_search_picks_the_suggestion_for_the_typed_street(browser: Any) -> None:
    # WM's Address Line 1 (Oracle, 2026-12-01): its suggestions are whole addresses, and the typed street alone
    # doesn't count until one is picked
    from helper.adapters import dom

    page = browser.new_page()
    page.set_content("""<label for="a1">Address Line 1</label>
      <input id="a1" role="combobox" aria-autocomplete="list" aria-haspopup="listbox" aria-controls="lb">
      <ul id="lb" role="listbox"></ul>
      <script>
        const box = document.getElementById('a1'), list = document.getElementById('lb');
        box.addEventListener('input', () => {
          list.innerHTML = box.value.length < 3 ? '' : ['12 Example Ct, Boise, ID 83702, United States',
            '1200 Example Ave NE, Springfield, ST 00000, United States'].map(t => `<li role="option">${t}</li>`).join('');
          list.querySelectorAll('li').forEach(li => li.addEventListener('click', () => {
            box.value = li.textContent; list.innerHTML = ''; }));
        });
      </script>""")
    ok, picked, why = dom._choose_from_listbox(page.main_frame, page.locator("#a1"), "1200 Example Ave NE")
    assert ok and picked == "1200 Example Ave NE, Springfield, ST 00000, United States", why
    page.close()


def test_a_multi_select_pick_is_read_from_its_label_and_its_list_closes(browser: Any) -> None:
    # Disney's PrimeVue MultiSelect (2026-12-18, 2026-12-22): its hidden input stays empty and the pick shows in its
    # label, so helper said "the dropdown still shows 'nothing'" and the empty-field check named it too
    from helper.adapters import dom, generic

    page = browser.new_page()
    page.set_content("""<style>.p-hidden-accessible{border:0;clip:rect(0 0 0 0);height:1px;margin:-1px;
        overflow:hidden;padding:0;position:absolute;width:1px}</style>
      <div id="blk"><label id="rl">Which of these potential reasons were important to your decision to apply? *</label>
      <div class="p-multiselect" data-pc-name="multiselect" id="ms">
        <div class="p-hidden-accessible"><input id="msi" type="text" readonly role="combobox" aria-haspopup="listbox"
          aria-expanded="false" aria-controls="ms_list" aria-labelledby="rl"></div>
        <div class="p-multiselect-label-container"><div class="p-multiselect-label p-placeholder" id="lab">Select
        </div></div><div class="p-multiselect-trigger">v</div></div></div>
      <script>
        const ms = document.getElementById('ms'), input = document.getElementById('msi');
        const lab = document.getElementById('lab');
        const opts = ['Opportunity for career advancement', 'Compensation', 'Company reputation'];
        const picked = new Set();
        let panel = null;
        const close = () => { if (panel) { panel.remove(); panel = null; input.setAttribute('aria-expanded', 'false'); } };
        const render = () => { lab.textContent = picked.size ? [...picked].join(', ') : 'Select';
                               lab.classList.toggle('p-placeholder', !picked.size); };
        const open = () => {
          panel = document.createElement('div'); panel.className = 'p-multiselect-panel';
          panel.innerHTML = '<ul id="ms_list" role="listbox" aria-multiselectable="true">' + opts.map(o =>
            `<li role="option" aria-selected="${picked.has(o)}"><div class="p-checkbox"></div><span>${o}</span></li>`
          ).join('') + '</ul>';
          panel.querySelectorAll('li').forEach(li => li.addEventListener('click', ev => {
            ev.stopPropagation(); const t = li.innerText.trim();
            picked.has(t) ? picked.delete(t) : picked.add(t);
            li.setAttribute('aria-selected', picked.has(t)); render(); }));
          document.body.appendChild(panel); input.setAttribute('aria-expanded', 'true');
        };
        ms.addEventListener('click', () => panel ? close() : open());
        document.addEventListener('keydown', e => { if (e.key === 'Escape') close(); });
      </script>""")
    assert not page.locator("#blk").evaluate(generic._FILLED_JS)
    ok, picked, why = dom._choose_from_listbox(page.main_frame, page.locator("#msi"), "Opportunity for career advancement")
    assert ok and picked == "Opportunity for career advancement", why
    assert page.locator(".p-multiselect-panel").count() == 0  # the list closed, so it covers nothing below
    assert page.locator("#blk").evaluate(generic._FILLED_JS)
    page.close()


def test_a_search_list_that_redraws_late_is_read_again_after_typing(browser: Any) -> None:
    # Oracle's Postal Code, City and County (INL, Coherent, 2026-12-22): the list keeps its first options for a moment
    # after typing, and helper read those and found no match
    from helper.adapters import dom

    page = browser.new_page()
    page.set_content("""<label for="c1">County</label>
      <input id="c1" role="combobox" aria-autocomplete="list" aria-haspopup="grid" aria-controls="c1-listbox">
      <div id="c1-listbox" role="grid"></div>
      <script>
        const box = document.getElementById('c1'), list = document.getElementById('c1-listbox');
        const all = ['Abbeville, SC', 'Acadia, LA', 'Accomack, VA', 'Ada, ID', 'Kent, DE', 'Kern, CA', 'King, TX',
                     'King, WA', 'Kings, NY'];
        const show = items => {
          list.innerHTML = items.map(t => `<div role="row"><div role="gridcell">${t}</div></div>`).join('');
          list.querySelectorAll('[role=gridcell]').forEach(c => c.addEventListener('click', () => {
            box.value = c.textContent; list.innerHTML = ''; }));
        };
        box.addEventListener('click', () => show(all.slice(0, 4)));
        let timer;
        box.addEventListener('input', () => { clearTimeout(timer);
          timer = setTimeout(() => show(all.filter(t => t.toLowerCase().startsWith(box.value.toLowerCase()))), 900); });
      </script>""")
    ok, picked, why = dom._choose_from_listbox(page.main_frame, page.locator("#c1"), "King, WA")
    assert ok and picked == "King, WA", why
    assert page.locator("#c1").input_value() == "King, WA"
    page.close()


def test_an_address_box_that_shows_the_street_is_left_alone_and_an_empty_one_gets_a_suggestion(browser: Any) -> None:
    # WM (Oracle, 2026-12-01): retyping the restored street emptied Address Line 1; typing without a pick was dropped
    from helper.adapters import generic
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<div data-helper-key="generic:addressLine1"><label for="a1">Address Line 1</label>
      <input id="a1" name="addressLine1" role="combobox" aria-autocomplete="list" aria-haspopup="listbox"
             aria-controls="lb"></div><ul id="lb" role="listbox"></ul>
      <script>
        const box = document.getElementById('a1'), list = document.getElementById('lb');
        window.picks = 0;
        box.addEventListener('input', () => {
          list.innerHTML = box.value.length < 3 ? '' : ['1200 Example Ave. NE, Springfield, ST 00000, United States']
            .map(t => `<li role="option">${t}</li>`).join('');
          list.querySelectorAll('li').forEach(li => li.addEventListener('click', () => {
            box.value = li.textContent; list.innerHTML = ''; window.picks += 1; }));
        });
      </script>""")
    answer = PlannedAnswer(field="generic:addressLine1", label="Address Line 1", type="text", required=True,
                           kind="auto", key="address_street", value="1200 Example Ave NE", confidence=1.0,
                           source="profile address")
    fill = lambda: generic.fill_form(page.main_frame, [answer], Path("r.pdf"), country=None, city=None,  # noqa: E731
                                     pause=lambda: None)
    results = fill()
    assert results[0].ok and page.evaluate("() => window.picks") == 1
    assert page.input_value("#a1").startswith("1200 Example Ave. NE, Springfield")
    fill()  # already showing the street: not typed over
    assert page.evaluate("() => window.picks") == 1
    page.close()


def test_an_address_search_picks_his_city_and_zip_among_the_same_street_in_other_states(browser: Any) -> None:
    # Vatsal (2026-12-02): Oracle's Address Line 1 lists the street all over the U.S.; the one in his own city and ZIP is right,
    # and picking it fills City, State and ZIP
    from helper.adapters import generic
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<div data-helper-key="generic:addressLine1"><label for="a1">Address Line 1</label>
      <input id="a1" name="addressLine1" role="combobox" aria-autocomplete="list" aria-haspopup="listbox"></div>
      <ul id="lb" role="listbox"></ul>
      <script>
        const box = document.getElementById('a1'), list = document.getElementById('lb');
        window.typed = [];
        box.addEventListener('input', () => {
          if (box.value.length < 3) { list.innerHTML = ''; return; }
          const all = ['1200 Example Ave NE, Cedar Rapids, IA 52402, United States',
                       '1200 Example Ave NE, Minneapolis, MN 55418, United States',
                       '1200 Example Ave NE, Springfield, ST 00000, United States'];
          // the right one shows only once the city is in the search, as a long list would push it out of view
          const shown = /springfield/i.test(box.value) ? all : all.slice(0, 2);
          list.innerHTML = shown.map(t => `<li role="option">${t}</li>`).join('');
          list.querySelectorAll('li').forEach(li => li.addEventListener('click', () => {
            box.value = li.textContent; list.innerHTML = ''; }));
        });
        box.addEventListener('change', () => window.typed.push(box.value));
      </script>""")
    answer = PlannedAnswer(field="generic:addressLine1", label="Address Line 1", type="text", required=True,
                           kind="auto", key="address_street", value="1200 Example Ave NE", confidence=1.0,
                           source="profile address", match_hint="Springfield 00000")
    results = generic.fill_form(page.main_frame, [answer], Path("r.pdf"), country=None, city=None, pause=lambda: None)
    assert results[0].ok, results[0].detail
    assert page.input_value("#a1") == "1200 Example Ave NE, Springfield, ST 00000, United States"
    # no suggestion in his city and ZIP at all: nothing is picked, and the box is his
    page.evaluate("() => { document.getElementById('a1').value = ''; }")
    other = answer.model_copy(update={"match_hint": "Ogdenville 00002"})
    results = generic.fill_form(page.main_frame, [other], Path("r.pdf"), country=None, city=None, pause=lambda: None)
    assert not results[0].ok and "Ogdenville 00002" in results[0].detail
    assert "Cedar Rapids" not in page.input_value("#a1") and "Minneapolis" not in page.input_value("#a1")
    page.close()


def test_an_address_list_without_zips_still_takes_his_city_and_a_plain_box_keeps_the_street(browser: Any) -> None:
    # Disney (2026-12-02): a place list shows "Seattle, WA, USA" with no ZIP; and a box that offers nothing keeps the
    # street, never the search words
    from helper.adapters import generic
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<div data-helper-key="generic:a1"><label for="a1">Address Line 1</label>
      <input id="a1" role="combobox" aria-autocomplete="list"></div><ul id="lb" role="listbox"></ul>
      <div data-helper-key="generic:a2"><label for="a2">Street</label><input id="a2" role="combobox"
        aria-autocomplete="list"></div>
      <script>
        const box = document.getElementById('a1'), list = document.getElementById('lb');
        box.addEventListener('input', () => {
          list.innerHTML = box.value.length < 3 ? '' : ['1200 Example Ave NE, Shelbyville, ST, USA',
            '1200 Example Ave NE, Springfield, ST, USA'].map(t => `<li role="option">${t}</li>`).join('');
          list.querySelectorAll('li').forEach(li => li.addEventListener('click', () => {
            box.value = li.textContent; list.innerHTML = ''; }));
        });
      </script>""")
    base = dict(label="Address Line 1", type="text", required=True, kind="auto", key="address_street",
                value="1200 Example Ave NE", confidence=1.0, source="profile address", match_hint="Springfield 00000")
    fill = lambda a: generic.fill_form(page.main_frame, [a], Path("r.pdf"), country=None, city=None,  # noqa: E731
                                       pause=lambda: None)
    assert fill(PlannedAnswer(field="generic:a1", **base))[0].ok
    assert page.input_value("#a1") == "1200 Example Ave NE, Springfield, ST, USA"
    plain = fill(PlannedAnswer(field="generic:a2", **base))[0]
    assert plain.ok and page.input_value("#a2") == "1200 Example Ave NE"
    page.close()


def test_an_upload_the_site_takes_its_time_with_is_waited_for(browser: Any, tmp_path: Path) -> None:
    """McKinstry's Jobvite form (2026-12-04): the resume uploads and parses in the background, and Next clicked before
    it finished answered "The above information is required"."""
    from helper.adapters import dom
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form><div><label for="cv">Resume*</label><input id="cv" type="file"></div><p id="shown"></p>
      <script>document.getElementById('cv').addEventListener('change', e => setTimeout(() => {
        document.getElementById('shown').textContent = e.target.files[0].name + ' remove'; }, 1500));</script></form>""")
    upload = next(q for q in generic.discover(page) if q.type == "file")
    pdf = tmp_path / "VatsalPatel_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    results = generic.fill_form(page, [PlannedAnswer(field=upload.field_name, label=upload.label, type="file",
                                                     required=True, kind="auto", value=str(pdf), confidence=1.0,
                                                     source="resume")],
                                pdf, country=None, city=None, pause=lambda: None)
    assert [r.ok for r in results] == [True], [r.detail for r in results]
    assert page.inner_text("#shown") == "VatsalPatel_Resume.pdf remove"  # the site had it before fill_form returned
    assert not dom.wait_for_upload(page, "Never_Shown.pdf", timeout_ms=300)  # a name that never shows: no hang
    page.close()


def test_an_upload_still_spinning_is_waited_for(browser: Any, tmp_path: Path) -> None:
    """Ashby (CodeRabbit and Austin Sensing, 2026-12-07): the file's name shows at once beside a spinner and a disabled
    Replace button; Submit clicked before the spinner went away sent nothing."""
    from helper.adapters import dom
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form><div><label for="cv">Resume*</label><input id="cv" type="file"><div id="item"></div>
      <button id="replace" type="button">Upload File</button></div>
      <script>document.getElementById('cv').addEventListener('change', e => {
        const name = e.target.files[0].name, replace = document.getElementById('replace');
        document.getElementById('item').innerHTML = '<p><svg class="loadingSvg"></svg><span>' + name + '</span></p>';
        replace.textContent = 'Replace'; replace.disabled = true;
        setTimeout(() => { document.getElementById('item').innerHTML = '<p><span>' + name + '</span></p>'
          + '<button type="button" title="Delete file" id="done">x</button>'; replace.disabled = false; }, 1500); });
      </script></form>""")
    upload = next(q for q in generic.discover(page) if q.type == "file")
    pdf = tmp_path / "VatsalPatel_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    answer = PlannedAnswer(field=upload.field_name, label=upload.label, type="file", required=True, kind="auto",
                           value=str(pdf), confidence=1.0, source="resume")
    results = generic.fill_form(page, [answer], pdf, country=None, city=None, pause=lambda: None)
    assert [r.ok for r in results] == [True], [r.detail for r in results]
    assert page.locator("#done").count() == 1  # the upload was done before fill_form returned
    # a spinner that never goes away: the field is reported, so auto-submit holds
    page.evaluate("""document.getElementById('item').innerHTML = '<svg class="loadingSvg"></svg>'""")
    assert not dom.upload_finished(page, timeout_ms=300)
    page.close()


def test_a_date_box_is_filled_without_sending_its_form(browser: Any, tmp_path: Path) -> None:
    """McKinstry's Jobvite form (2026-12-04): Enter after typing "Today's Date" (a type=date box on the last page)
    sent the form, so two review-mode fills submitted the applications themselves. Enter stays only where no form can
    be sent (Ashby's date picker sits in no <form>)."""
    from helper.adapters import dom
    from helper.answers import PlannedAnswer

    pdf = tmp_path / "VatsalPatel_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    page = browser.new_page()
    page.set_content("""<form onsubmit="event.preventDefault(); window.sent = true">
      <div><label for="d">Today's Date</label><input id="d" type="date" required></div>
      <button type="submit">Send Application</button></form>""")
    q = next(q for q in generic.discover(page) if q.type == "date")
    results = generic.fill_form(page, [PlannedAnswer(field=q.field_name, label=q.label, type="date", required=True,
                                                     kind="auto", value="12/04/2026", confidence=1.0, source="rule")],
                                pdf, country=None, city=None, pause=lambda: None)
    assert [r.ok for r in results] == [True], [r.detail for r in results]
    assert page.input_value("#d") == "2026-12-04"
    assert not page.evaluate("window.sent === true")

    def keys_after_filling(html: str) -> list[str]:
        page.set_content(html + """<script>window.keys = [];
          document.addEventListener('keydown', e => window.keys.push(e.key), true);</script>""")
        a = PlannedAnswer(field="x", label="Start date", type="date", required=True, kind="auto", value="06/01/2027",
                          confidence=1.0, source="rule")
        ok, _, detail = dom._fill_one(page, page.locator("#wrap"), a, pdf, None, lambda v: v)
        assert ok, detail
        assert page.input_value("#wrap input") == "06/01/2027"
        return page.evaluate("window.keys")

    picker = '<div id="wrap"><input type="text" placeholder="Pick date..." class="ashby-application-form-input-date">'
    assert keys_after_filling(picker + "</div>") == ["Enter"]  # no form to send: Enter commits the picked date
    in_form = keys_after_filling('<form onsubmit="event.preventDefault(); window.sent = true">' + picker
                                 + '</div><button type="submit">Submit</button></form>')
    assert in_form == ["Tab"] and not page.evaluate("window.sent === true")
    page.close()


def test_jobvites_application_sent_page_is_a_confirmation(browser: Any) -> None:  # McKinstry, 2026-12-04
    """Jobvite ends on "Application Sent! We will review your application and will contact you if it's a good match.",
    which helper didn't know, so it waited on after the application had gone."""
    page = browser.new_page()
    page.set_content("<body><h1>McKinstry Careers</h1><div class='jv-alert'><h3>Application Sent!</h3><p>We will "
                     "review your application and will contact you if it's a good match.</p></div></body>")
    assert generic.is_confirmation(page) is True
    page.set_content("<body><h1>AI Intern</h1><p>Before your application is sent, review each step.</p>"
                     "<button type='submit'>Send Application</button></body>")
    assert generic.is_confirmation(page) is False
    page.close()


def test_rippling_radios_are_named_by_their_options_and_picked(browser: Any, tmp_path: Path) -> None:
    """Rippling hides each radio input inside a role=radio option named by aria-labelledby, with the value "true" or
    "false": helper read the text-message consent choices as "true" and "false", left them, and Apply stayed off
    (FieldPulse, 2026-12-08)."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form><div><p>Check <strong>Yes</strong> or <strong>No</strong> to indicate your agreement to
      receive text message updates from FieldPulse regarding your job application.</p>
      <div data-testid="field"><div data-testid="sms_opt_in" id="field-124" role="radiogroup">
        <div data-value="true" role="radio" tabindex="0" aria-labelledby="label-127" aria-checked="false">
          <input aria-hidden="true" tabindex="-1" type="radio" value="true" name="sms_opt_in" style="opacity:0">
          <div id="label-127"><p>Yes - I consent to receiving text messages</p></div></div>
        <div data-value="false" role="radio" tabindex="-1" aria-labelledby="label-128" aria-checked="false">
          <input aria-hidden="true" tabindex="-1" type="radio" value="false" name="sms_opt_in" style="opacity:0">
          <div id="label-128"><p>No - I do not consent to receiving text messages</p></div></div>
      </div></div></div></form>
    <script>
      document.querySelectorAll('[role=radio]').forEach(r => r.addEventListener('click', () => {
        document.querySelectorAll('[role=radio]').forEach(o => o.setAttribute('aria-checked', String(o === r)));
        r.querySelector('input').checked = true; }));
    </script>""")
    (question,) = generic.discover(page)
    assert question.type == "radio" and "text message updates" in question.label
    assert question.options == ["Yes - I consent to receiving text messages",
                                "No - I do not consent to receiving text messages"]
    sms = PlannedAnswer(field=question.field_name, label=question.label, type="radio", required=False, kind="auto",
                        value="Yes - I consent to receiving text messages", confidence=0.9, source="rule")
    (result,) = generic.fill_form(page, [sms], tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert result.ok, result.detail
    assert page.evaluate("() => document.querySelector('[data-value=true]').getAttribute('aria-checked')") == "true"
    page.close()


def test_gusto_radio_questions_are_named_by_the_label_whose_for_prefixes_their_ids(browser: Any, tmp_path: Path) -> None:
    """Gusto's custom questions (Rails collection radios): the question's <label for="..._selected_option_uuids">
    names no element, and each radio's id adds "_<uuid>". Both questions read as "Yes", their first option, and "No"
    couldn't be picked on the sponsorship one (Anyware Robotics, 2026-12-24)."""
    from helper.answers import PlannedAnswer

    def question(n: int, words: str) -> str:
        base = f"ja_answers_{n}_selected_option_uuids"
        name = f"job_applicant[answers][{n}][selected_option_uuids][]"
        return (f'<div><input type="hidden" name="job_applicant[answers][{n}][question_type]" value="single_choice">'
                f'<label for="{base}">{words}</label><div class="mt-1"><input type="hidden" name="{name}" value="">'
                f'<label for="{base}_a1"><input name="{name}" required type="radio" value="a1" id="{base}_a1"> '
                f'<span>Yes</span></label>'
                f'<label for="{base}_b2"><input name="{name}" required type="radio" value="b2" id="{base}_b2"> '
                f'<span>No</span></label>'
                f'<input placeholder="Add note (optional)" type="text" name="job_applicant[answers][{n}][text]" '
                f'id="ja_answers_{n}_text"></div></div>')

    page = browser.new_page()
    page.set_content("<form>" + question(0, "Do you now or will you in the future require visa sponsorship to work in "
                                            "the United States?")
                     + question(1, "Are you currently authorized to work in the United States?") + "</form>")
    radios = [q for q in generic.discover(page) if q.type == "radio"]
    assert [q.label for q in radios] == ["Do you now or will you in the future require visa sponsorship to work in the "
                                         "United States?", "Are you currently authorized to work in the United States?"]
    assert all(q.options == ["Yes", "No"] for q in radios)
    sponsor = PlannedAnswer(field=radios[0].field_name, label=radios[0].label, type="radio", required=True,
                            kind="auto", value="No", confidence=1.0, source="rule")
    (result,) = generic.fill_form(page, [sponsor], tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert result.ok, result.detail
    assert page.evaluate("() => document.getElementById('ja_answers_0_selected_option_uuids_b2').checked")
    assert not page.evaluate("() => document.getElementById('ja_answers_1_selected_option_uuids_b2').checked")
    page.close()


def test_an_eightfold_country_code_combobox_is_a_dropdown(browser: Any) -> None:
    """Eightfold's "Country code" is an input role=combobox that names only the list it controls (no aria-haspopup),
    and the list is drawn on a click: helper typed the country into it as text and the phone number was rejected
    (Boston Scientific, 2026-12-08)."""
    page = browser.new_page()
    page.set_content("""<form>
      <div><input aria-controls="list-6" aria-expanded="false" aria-required="true" role="combobox"
                  aria-label="Country code" id="input-8" placeholder="Select country code" type="text" value=""></div>
      <div><label for="Contact_Information_phone">Phone Number</label>
        <input id="Contact_Information_phone" placeholder="Phone Number" type="text" aria-required="true"></div>
    </form>
    <script>
      const box = document.getElementById('input-8');
      box.addEventListener('click', () => {
        if (document.getElementById('list-6')) return;
        const ul = document.createElement('ul'); ul.id = 'list-6'; ul.setAttribute('role', 'listbox');
        for (const name of ['United States (+1)', 'Canada (+1)', 'India (+91)']) {
          const li = document.createElement('li'); li.setAttribute('role', 'option'); li.textContent = name;
          li.addEventListener('click', () => { box.value = name; ul.remove(); });
          ul.appendChild(li);
        }
        box.after(ul); box.setAttribute('aria-expanded', 'true');
      });
      document.addEventListener('keydown', e => { if (e.key === 'Escape') { const ul = document.getElementById('list-6'); if (ul) ul.remove(); } });
    </script>""")
    got = {q.label: q for q in generic.discover(page)}
    code = got["Country code"]
    assert code.type == "select" and code.required
    assert "United States (+1)" in code.options
    assert got["Phone Number"].type == "text"
    page.close()


def test_a_dropdown_under_a_chat_backdrop_is_still_picked(browser: Any, tmp_path: Path) -> None:
    """Eightfold's "Olivia" chat assistant opened with a backdrop over the form, and every dropdown's click timed out
    (Boston Scientific, 2026-12-08): the click goes to the box and its option directly."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form>
      <div><span id="src_label">Source</span>
        <input aria-controls="list-15" aria-expanded="false" aria-labelledby="src_label" role="combobox"
               id="input-17" placeholder="Select" type="text" value=""></div>
    </form>
    <div id="backdrop" style="position:fixed;inset:0;background:rgba(0,0,0,.4);z-index:10"></div>
    <script>
      const box = document.getElementById('input-17');
      box.addEventListener('click', () => {
        if (document.getElementById('list-15')) return;
        const ul = document.createElement('ul'); ul.id = 'list-15'; ul.setAttribute('role', 'listbox');
        for (const name of ['Agency', 'Career site', 'College/University']) {
          const li = document.createElement('li'); li.setAttribute('role', 'option'); li.textContent = name;
          li.addEventListener('click', () => { box.value = name; ul.remove(); box.setAttribute('aria-expanded', 'false'); });
          ul.appendChild(li);
        }
        box.after(ul); box.setAttribute('aria-expanded', 'true');
      });
    </script>""")
    (question,) = generic.discover(page)
    assert question.type == "select" and question.options == ["Agency", "Career site", "College/University"]
    source = PlannedAnswer(field=question.field_name, label="Source", type="select", required=True, kind="auto",
                           value="Career site", confidence=1.0, source="profile")
    (result,) = generic.fill_form(page, [source], tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert (result.ok, result.value) == (True, "Career site"), result.detail
    assert page.evaluate("() => document.getElementById('input-17').value") == "Career site"
    page.close()


_JOBVITE_CONSENT = """<body><h3>Data Consent</h3>
<form name="consentForm" class="jv-form" method="POST" action="#" onsubmit="event.preventDefault();
  document.body.setAttribute('data-accepted', document.getElementById('jv-country-select').value)">
<label for="jv-country-select">Location of Residence and Language:</label>
<select id="jv-country-select"><option value="">Select your location of residence and language</option></select>
<div id="details" style="display:none"><p>We process your data...</p>
<button type="submit" class="jv-button jv-button-primary">Accept</button><a href="#no">Decline</a></div>
</form>
<script>
  setTimeout(() => {  // Jobvite's script fills the list after the page loads
    const s = document.getElementById('jv-country-select');
    for (const [v, t] of __OPTIONS__) { const o = document.createElement('option'); o.value = v; o.textContent = t;
      s.appendChild(o); }
    s.addEventListener('change', () => { document.getElementById('details').style.display = 'block'; });
  }, 300);
</script></body>"""


def test_jobvite_data_consent_picks_the_us_and_accepts(browser: Any) -> None:
    """BioMarin's Jobvite (2026-12-10) asks for the location of residence and a data consent before the form."""
    page = browser.new_page()
    page.set_content(_JOBVITE_CONSENT.replace("__OPTIONS__", json.dumps(
        [["7", "European Economic Area - English"], ["9", "United States - English"], ["10", "United States - Spanish"]])))
    assert generic.jobvite_consent(page, wait_ms=3000)
    assert page.evaluate("() => document.body.getAttribute('data-accepted')") == "9"
    # no U.S. choice: nothing is picked or accepted
    page.set_content(_JOBVITE_CONSENT.replace("__OPTIONS__", json.dumps([["7", "European Economic Area - English"]])))
    assert not generic.jobvite_consent(page, wait_ms=1500)
    assert page.evaluate("() => document.body.getAttribute('data-accepted')") is None
    page.set_content("<body><form><label>First name<input></label></form></body>")
    assert not generic.jobvite_consent(page, wait_ms=500)  # no consent step at all


def test_jobvite_residence_by_region_picks_the_one_for_his_state(browser: Any, monkeypatch: Any) -> None:
    """Barracuda's Jobvite (2026-12-16) lists regions, not countries: "Europe", "California" and "All locations except
    California & Europe". With no U.S. choice helper picked nothing, and the form never came."""
    regions = ["Select your location of residence and language", "Europe", "California",
               "All locations except California & Europe"]
    assert generic.residence_choice(regions, "WA", "United States") == "All locations except California & Europe"
    assert generic.residence_choice(regions, "Washington", None) == "All locations except California & Europe"
    assert generic.residence_choice(regions, "CA", "United States") == "California"
    assert generic.residence_choice(regions, None, "United States") is None  # no state to check the exception against
    assert generic.residence_choice(regions, "WA", "Canada") is None
    assert generic.residence_choice(["All locations except United States", "United States - English"], "WA") == \
        "United States - English"
    assert generic.residence_choice(["All locations except United States"], "WA") is None
    assert generic.residence_choice(["United States (except California)", "California"], "WA") == \
        "United States (except California)"
    assert generic.residence_choice(["United States (except California)", "California"], "CA") == "California"
    # languages alone, no places (INNIO, 2026-12-23): English
    assert generic.residence_choice(["Select your location of residence and language", "Deutsch", "English"],
                                    "WA", "United States") == "English"
    assert generic.residence_choice(["Deutsch", "English"], "WA", "Canada") is None  # still only for a U.S. address
    monkeypatch.setitem(generic.RESIDENCE, "state", "WA")
    monkeypatch.setitem(generic.RESIDENCE, "country", "United States")
    page = browser.new_page()
    page.set_content(_JOBVITE_CONSENT.replace("__OPTIONS__", json.dumps(
        [["1", "Europe"], ["2", "California"], ["3", "All locations except California & Europe"]])))
    assert generic.jobvite_consent(page, wait_ms=3000)
    assert page.evaluate("() => document.body.getAttribute('data-accepted')") == "3"
    page.close()


# Avature's resume step as University of Phoenix draws it (2026-12-17): the file box is hidden, "From Device" opens the
# file chooser, and choosing the file uploads it and sends the step (the next page replaces this one)
_AVATURE_METHODS = """<body><h1>Data Engineer Summer 2027 Internship</h1><p>Login if you are already registered.</p>
<a id='methodButton--file' class='uploadResumeTriggerFile methodButton' role='button' data-registermethod='file'
   onclick="document.getElementById('resumeFile').click()">From Device</a>
<form id='manualRegisterMethodsForm'><label class='requiredField' for='resumeFile'>From Device *</label>
<input id='resumeFile' type='file' name='resumeFile' aria-required='true' style='display: none;'>
<span id='fileNameContainer'>No file selected</span></form>
<script>document.getElementById('resumeFile').onchange = e => { const name = e.target.files[0].name;
  setTimeout(() => { document.body.innerHTML = "<h2>Personal Info</h2><p id='up'>Uploaded " + name + "</p>"
    + "<label for='fn'>First Name</label><input id='fn' name='firstName'>"; }, 300); };</script></body>"""


def test_a_hidden_resume_box_is_filled_through_its_from_device_button(browser: Any, tmp_path: Path) -> None:
    """University of Phoenix's Avature (2026-12-17): helper set the hidden box and the page never moved; the file has
    to go through the button's file chooser, which uploads it and goes on to Personal Info."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content(_AVATURE_METHODS)
    upload = next(q for q in generic.discover(page) if q.type == "file")
    assert upload.label.startswith("From Device") and upload.required
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    results = generic.fill_form(page, [PlannedAnswer(field=upload.field_name, label=upload.label, type="file",
                                                     required=True, kind="auto", value=str(pdf), confidence=1.0,
                                                     source="resume")],
                                pdf, country=None, city=None, pause=lambda: None)
    assert [r.ok for r in results] == [True], [r.detail for r in results]
    assert page.locator("#up").inner_text() == "Uploaded AlexExample_Resume.pdf"  # the step went on by itself
    assert [q.label for q in generic.discover(page)] == ["First Name"]  # the next page is the one read now
    page.close()


# Eightfold's apply page as STMicroelectronics draws it (2026-12-26): each file box is hidden in its dropzone behind a
# "Select file" button; its own chooser takes the file, a "Data Privacy Agreement" asks for "I Agree", and only then does
# the page show the file's name. Setting the box did nothing
_EIGHTFOLD_UPLOADS = """<body><h3>Resume</h3><label for='res'>Upload your resume for an easier application *</label>
<div class='upload-resume-dropzone'><span class='upload-resume-dropzone'><input id='res' type='file' accept='.pdf'
 aria-required='true' style='display: none;'><button type='button' aria-label='Select file - Upload resume'
 onclick="document.getElementById('res').click()">Select file</button></span><p id='resname'></p></div>
<h3>Additional attachments</h3><div class='upload-attachments'><input id='att' type='file' style='display: none;'>
<button type='button' aria-label='Select file - Additional attachments' onclick="document.getElementById('att').click()">
Select file</button><p id='attname'></p></div>
<div id='consent' role='dialog' hidden><p>As you have already agreed to our Privacy Policy, please click "I Agree" to
continue.</p><button type='button' id='agree'>I Agree</button></div>
<script>for (const [box, out] of [['res', 'resname'], ['att', 'attname']]) document.getElementById(box).onchange = e => {
  const n = e.target.files[0].name; const d = document.getElementById('consent'); d.hidden = false;
  document.getElementById('agree').onclick = () => { d.hidden = true;
    setTimeout(() => { document.getElementById(out).textContent = n; }, 300); }; };</script>
</body>"""


def test_an_eightfold_resume_goes_through_its_own_select_file_button(browser: Any, tmp_path: Path) -> None:
    from helper.adapters import dom

    page = browser.new_page()
    page.set_content(_EIGHTFOLD_UPLOADS)
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    assert dom._choose_through_trigger(page.main_frame, page.locator("#res"), pdf)
    assert page.locator("#resname").inner_text() == "AlexExample_Resume.pdf"
    assert page.locator("#attname").inner_text() == ""  # the button beside the resume box, not the attachments one
    page.close()


_BREEZY_POSTING = """<html><head><title>Data Engineer I at Mockbenefits, LLC</title></head><body>
  <h1>Data Engineer I</h1><ul><li>Plantation, FL</li><li>Full-Time</li></ul>
  <a class="button apply" href="/p/abc123def456-data-engineer-i/apply"><span>Apply To Position</span></a>
  <a href="https://app.breezy.hr/api/apply/linkedin?position_id=abc123def456"><span>Apply Using LinkedIn</span></a>
  <div class="description">""" + "<p>Build and maintain ETL pipelines in Python and SQL on AWS.</p>" * 8 + """</div>
</body></html>"""
_BREEZY_FORM = """<html><head><title>Data Engineer I</title></head><body>
  <div style="display:none"><h1>Application Submitted</h1><p>Thanks for applying.</p></div>
  <h1>Data Engineer I</h1>
  <form>
    <div><label for="resume">Resume*</label><input type="file" id="resume" required></div>
    <div><label for="name">Full Name*</label><input id="name" name="name" required></div>
    <div><label for="email">Email Address*</label><input id="email" name="email" type="email" required></div>
    <div class="apply-field-extra" aria-hidden="true"
         style="position:absolute;left:-9999px;height:0;overflow:hidden;opacity:0">
      <label for="hp_7f2b"></label><input id="hp_7f2b" tabindex="-1" autocomplete="hp-4f3c9a" type="text"
                                          name="hp_7f2b"></div>
    <div style="position:absolute;left:-9999px"><label for="trap2">Website</label>
      <input id="trap2" name="url_extra" tabindex="-1"></div>
    <button type="submit">Submit Application</button>
  </form>
</body></html>"""


def test_a_breezy_link_to_its_form_reads_the_posting_and_skips_the_honeypot(browser: Any) -> None:
    # NationsBenefits (2026-12-17): the SimplifyJobs link went straight to Breezy's form, so helper read only the form,
    # took its hidden "Application Submitted" heading as the title, and listed the hidden honeypot box as a question
    link = "https://mockbenefits.breezy.hr/p/abc123def456/apply?utm_source=Simplify&ref=Simplify"
    assert generic.posting_page(link) == "https://mockbenefits.breezy.hr/p/abc123def456"
    assert generic.posting_page("https://mockco.com/careers/123/apply") == "https://mockco.com/careers/123/apply"
    # Avature's application step shows only its sign-in; the description is on JobDetail (Siemens, 2026-12-23)
    assert generic.posting_page("https://jobs.mockco.com/en_US/externaljobs/ApplicationMethods?folderId=531926") == \
        "https://jobs.mockco.com/en_US/externaljobs/JobDetail/531926"
    assert generic.posting_page("https://mockco.avature.net/careers/ApplicationMethods?jobId=26122") == \
        "https://mockco.avature.net/careers/JobDetail/26122"  # University of Phoenix, 2026-12-23
    assert generic.posting_page("https://jobs.jobvite.com/mockco/job/o5gdBfwT/apply") == \
        "https://jobs.jobvite.com/mockco/job/o5gdBfwT"  # Jobvite's form alone (Port Authority, 2026-12-23)
    # Cornerstone's /application is its form, and the posting is under /home/ (Farm Bureau, 2026-12-26)
    assert generic.posting_page("https://mockco.csod.com/ux/ats/careersite/1/requisition/6816/application?c=mockco") == \
        "https://mockco.csod.com/ux/ats/careersite/1/home/requisition/6816?c=mockco"
    # ClearCompany's /apply is its wizard's first page; the posting is the link without it (ETC, 2026-12-26)
    assert generic.posting_page("https://mockco.clearcompany.com/careers/jobs/536234b0-0ab5-1521-21b7-1836e5ae3bd0/apply"
                                "?source=CJB-0") == \
        "https://mockco.clearcompany.com/careers/jobs/536234b0-0ab5-1521-21b7-1836e5ae3bd0"

    def serve(route: Any) -> None:
        body = _BREEZY_FORM if route.request.url.split("?")[0].endswith("/apply") else _BREEZY_POSTING
        route.fulfill(status=200, content_type="text/html", body=body)

    page = browser.new_page()
    page.route("https://mockbenefits.breezy.hr/**", serve)
    page.goto(generic.posting_page(link))
    scan = generic.scan_page(page)
    assert scan.title == "Data Engineer I" and "ETL pipelines in Python and SQL" in scan.description
    assert scan.apply_url == "https://mockbenefits.breezy.hr/p/abc123def456-data-engineer-i/apply"
    assert [q.label for q in scan.questions] == ["Resume", "Full Name", "Email Address"]
    page.goto(link)  # the form page itself: its visible heading is the title, and the traps are still left out
    title, _, _ = generic.read_posting(page)
    assert title == "Data Engineer I"
    assert all("hp_7f2b" not in q.field_name and "trap2" not in q.field_name for q in generic.discover(page))
    page.close()


def test_an_apply_button_that_names_the_posting_s_own_title_is_followed(browser: Any) -> None:
    # Anyware Robotics on jobs.gusto.com (2026-12-24): the button said "Apply for Robotics Infrastructure Software
    # Intern", wasn't taken for Apply, and the fill found no form. "Apply for <something else>" stays unclicked.
    posting = ('<html><head><title>Careers</title></head><body><h1><div>MOCK ROBOTICS</div>'
               '<div>Robotics Infrastructure Software  Intern</div><div>Fremont, CA · Intern</div>'
               '<a href="https://mock.example">Company website</a></h1>'
               '<a href="/alerts">Apply for job alerts</a>'
               '<a href="/postings/mock-intern/apply">Apply for Robotics Infrastructure Software Intern</a>'
               + "<p>Own one scoped infrastructure project for the robot fleet in Python and C++.</p>" * 8
               + '</body></html>')
    form = ('<html><body><h1>Robotics Infrastructure Software Intern</h1><form>'
            '<div><label for="fn">First name</label><input id="fn" name="first_name"></div>'
            '<div><label for="em">Email</label><input id="em" name="email" type="email"></div>'
            '<div><label for="cv">Resume</label><input id="cv" type="file"></div>'
            '<button type="submit">Submit application</button></form></body></html>')
    alerts = '<html><body><form><label for="a">Email for alerts</label><input id="a" type="email"></form></body></html>'

    def serve(route: Any) -> None:
        url = route.request.url
        body = form if url.endswith("/apply") else alerts if url.endswith("/alerts") else posting
        route.fulfill(status=200, content_type="text/html", body=body)

    page = browser.new_page()
    page.route("https://jobs.mockgusto.com/**", serve)
    page.goto("https://jobs.mockgusto.com/postings/mock-intern")
    assert generic.find_form(page, timeout_ms=1000) is not None
    assert page.url == "https://jobs.mockgusto.com/postings/mock-intern/apply"
    assert generic._is_apply("Apply for Robotics Infrastructure Software Intern", ["Robotics Infrastructure Software Intern"])
    assert not generic._is_apply("Apply for job alerts", ["Robotics Infrastructure Software Intern"])
    assert not generic._is_apply("Apply for Robotics Infrastructure Software Intern", [])
    assert generic._is_apply("Apply for Data Analyst Intern", ["Data Analyst Intern at Mock Credit Union"])  # page title
    assert not generic._is_apply("Apply for Mock Credit Union", ["Data Analyst Intern at Mock Credit Union"])
    page.close()


def test_an_apply_link_that_opens_a_popup_is_followed_in_this_tab(browser: Any) -> None:  # Advantive, 2027-01-01
    # Hirebridge: javascript:popUp('<address>') opened a window helper doesn't watch; its first page asks only an email
    site = "https://recruit.hirebridge.com/v3"
    posting = ("<html><body><h1>Software Engineer, AI Applications</h1>"
               + "<p>Key Responsibilities: build agents for each stage of delivery with our engineers.</p>" * 8
               + f"<a href=\"javascript:popUp('{site}/applicationv2/JobApplylogin.aspx?cid=1&jid=2')\">Apply</a>"
               + "<script>function popUp(u) { window.open(u, 'popWin'); }</script></body></html>")
    first = ("<html><body><form><label for='e'>Email Address</label><input type='email' id='e' name='e'>"
             "<input type='submit' value='Next'></form></body></html>")
    page = browser.new_page()
    page.route("**/jobdetails.aspx*", lambda r: r.fulfill(status=200, content_type="text/html", body=posting))
    page.route("**/JobApplylogin.aspx*", lambda r: r.fulfill(status=200, content_type="text/html", body=first))
    page.goto(f"{site}/jobs/jobdetails.aspx?cid=1&jid=2")
    form = generic.find_form(page, timeout_ms=1000)
    assert form is not None and page.url.endswith("/applicationv2/JobApplylogin.aspx?cid=1&jid=2")
    assert len(page.context.pages) == 1  # no window of its own
    assert [q.label for q in generic.discover(form)] == ["Email Address"]
    assert generic.next_button(form) is not None and generic.submit_buttons(form) == []
    page.close()


def _opened_by_apply(browser: Any, first: str, posting_extra: str = "", apply_to: str = "/apply") -> Any:
    """The scan of a posting whose Apply link leads to a page with this markup."""
    posting = ("<html><body><h1>Software Engineer, AI Applications</h1>"
               + "<p>Key Responsibilities: build agents for each stage of delivery with our engineers.</p>" * 8
               + f"<a href='{apply_to}'>Apply</a>{posting_extra}</body></html>")
    page = browser.new_page()
    page.route("https://jobs.example.test/**", lambda r: r.fulfill(
        status=200, content_type="text/html",
        body=posting if r.request.url.endswith("/posting") else f"<html><body>{first}</body></html>"))
    page.goto("https://jobs.example.test/posting")
    scan = generic.scan_page(page)
    page.close()
    return scan


def test_an_application_that_opens_with_only_an_email_box_is_read(browser: Any) -> None:  # Advantive, 2027-01-01
    """Hirebridge's first page asks an email address, then Next: no form was found, so a second reading failed and the
    questions had to be read in the window."""
    email = "<label for='e'>Email Address</label><input type='email' id='e' name='e'>"
    scan = _opened_by_apply(browser, f"<form>{email}<input type='submit' value='Next'></form>")
    assert scan.apply_url == "https://jobs.example.test/apply" and not scan.login_wall
    assert [(q.label, q.field_name) for q in scan.questions] == [("Email Address", "generic:e")]
    twice = "<label for='v'>Verify Email Address</label><input type='text' id='v' name='txtEmail2'>"
    scan = _opened_by_apply(browser, f"<form>{email}{twice}<button>Continue</button></form>")
    assert [q.label for q in scan.questions] == ["Email Address", "Verify Email Address"]


@pytest.mark.parametrize("first", [
    "<p>Get our news.</p><form><input type='email' name='e' aria-label='Email'><button>Subscribe</button></form>",
    "<p>Get our news.</p><form><input type='email' name='e' aria-label='Email'><button>Submit</button></form>",
    "<h2>Sign in</h2><form><input type='email' name='e' aria-label='Email'><button>Continue</button></form>",
    "<form><input type='email' name='e' aria-label='Email'><input type='password' name='p'><button>Next</button></form>",
    "<form><input type='text' name='zip' aria-label='ZIP code'><button>Next</button></form>",
    "<form><input type='text' name='q' aria-label='Search jobs'><button>Continue</button></form>",
])
def test_a_page_with_an_email_box_that_is_no_application_step_is_not_read(browser: Any, first: str) -> None:
    scan = _opened_by_apply(browser, first)
    assert scan.questions == [] and scan.apply_url is None
    assert scan.login_wall == ("Sign in" in first or "password" in first)


def test_the_posting_s_own_email_box_is_never_the_application(browser: Any) -> None:
    signup = "<form><input type='email' name='e' aria-label='Email'><button>Continue</button></form>"
    scan = _opened_by_apply(browser, "", posting_extra=signup, apply_to="#")  # Apply leads nowhere
    assert scan.questions == [] and scan.apply_url is None


def test_a_cookie_notice_s_continue_is_not_the_form_s_next(browser: Any) -> None:  # Advantive, 2027-01-01
    # Hirebridge's notice says "Continue" beside the form's "Next": two step buttons, so helper chose neither
    notice = ("<div role='dialog' aria-label='cookieconsent' class='cc-window'><span>We use cookies to provide the best "
              "possible experience on our site.</span><a role='button' tabindex='0' class='cc-btn'>Continue</a></div>")
    form = ("<form><label for='e'>Email Address</label><input type='email' id='e' name='e'>"
            "<input type='submit' value='Next'></form>")
    page = browser.new_page()
    page.set_content(f"<html><body>{notice}{form}</body></html>")
    assert generic.next_button(page).get_attribute("value") == "Next"
    page.set_content(f"<html><body>{notice}</body></html>")
    assert generic.next_button(page) is None
    # an application that opens in a dialog and mentions cookies is no notice: it has fields to fill
    page.set_content("<html><body><div role='dialog'><p>We use cookies to keep your draft.</p><label for='n'>First Name"
                     "</label><input id='n' name='n'><button type='button'>Continue</button></div></body></html>")
    assert generic.next_button(page).inner_text() == "Continue"
    page.close()


def _planned(field: str, label: str, type_: str, value: Any, key: Any = None, required: bool = True) -> Any:
    from helper.answers import PlannedAnswer

    return PlannedAnswer(field=f"generic:{field}", label=label, type=type_, required=required,
                         kind="file" if type_ == "file" else "auto", value=value, key=key, confidence=1.0, source="test")


def test_a_validator_s_required_is_not_the_question(browser: Any) -> None:  # Advantive's Hirebridge form, 2027-01-01
    """Its veteran choices read as an optional question named "Required", and stayed empty. The email from its first page
    stands in a box that's turned off."""
    page = browser.new_page()
    page.set_content("""<html><body><form><label for="m">Email</label><input id="m" name="Email" value="a@x.test" disabled>
      <label for="n">First Name</label><input id="n" name="first">
      <label for="o">Site code</label><input id="o" name="code" disabled>
      <div class="hbsection"><h4>Veteran Status</h4><div class="row"><div class="col"><small>
        <span style="color:Red">Required</span><table><tbody>
        <tr><td><input id="v0" type="radio" name="vet" value="y"><label for="v0">YES I am a veteran</label></td></tr>
        <tr><td><input id="v1" type="radio" name="vet" value="n"><label for="v1">NO I am not a veteran</label></td></tr>
        <tr><td><input id="v2" type="radio" name="vet" value="d"><label for="v2">I choose to not disclose</label></td></tr>
      </tbody></table></small></div></div></div><input type="submit" value="Submit"></form></body></html>""")
    questions = {q.field_name: q for q in generic.discover(page)}
    vet = questions["generic:vet"]
    assert (vet.label, vet.type, vet.required, vet.options) == (
        "Veteran Status", "radio", True, ["YES I am a veteran", "NO I am not a veteran", "I choose to not disclose"])
    assert "generic:Email" not in questions  # given already, and turned off
    assert set(questions) == {"generic:first", "generic:code", "generic:vet"}  # an empty one may open later
    assert generic.empty_required(page) == ["Veteran Status"]
    (result,) = generic.fill_form(page, [_planned("vet", "Veteran Status", "radio", "NO I am not a veteran")], None,
                                  country=None, city=None, pause=lambda: None)
    assert result.ok and page.evaluate("() => document.querySelector('input[name=vet]:checked').value") == "n"
    page.close()


def test_a_dropdown_that_sends_the_page_back_is_filled_and_the_rest_after_it(browser: Any) -> None:
    """ASP.NET draws the page again with each country pick, without helper's marks: looking for the old box took a minute
    and read as a failure, and "WA" matched nothing in the list of names drawn then (Advantive, 2027-01-01)."""
    import time
    from urllib.parse import parse_qs

    def draw(route: Any) -> None:
        sent = parse_qs(route.request.post_data or "")
        country, first = sent.get("country", [""])[0], sent.get("first", [""])[0]
        named = "<option value='OR'>Oregon</option><option value='WA'>Washington</option>" if country == "US" else ""
        chosen = "selected" if country == "US" else ""
        route.fulfill(status=200, content_type="text/html", body=f"""<html><body><form id="f" method="post" action="">
          <label for="a">First Name</label><input id="a" name="first" value="{first}">
          <label for="c">Country</label><select id="c" name="country"
            onchange="javascript:setTimeout('__doPostBack()', 0)"><option value="">Select...</option>
            <option value="CA">Canada</option><option value="US" {chosen}>United States</option></select>
          <label for="s">State/Province</label><select id="s" name="state"><option value="">Select...</option>{named}</select>
          <input type="submit" value="Submit"></form>
          <script>function __doPostBack() {{ document.getElementById('f').submit(); }}</script></body></html>""")

    page = browser.new_page()
    page.route("**/apply.aspx", draw)
    page.goto("https://ats.test/apply.aspx")
    began = time.monotonic()
    results = generic.fill_form(page, [_planned("first", "First Name", "text", "Ada"),
                                       _planned("country", "Country", "select", "United States", "address_country"),
                                       _planned("state", "State/Province", "select", "WA", "address_state")], None,
                                country="United States", city=None, pause=lambda: None)
    assert [(r.label, r.ok, r.value) for r in results] == [
        ("Country", True, "United States"), ("State/Province", True, "Washington"), ("First Name", True, "Ada")]
    assert time.monotonic() - began < 20
    assert page.evaluate("() => ['c', 's', 'a'].map(i => document.getElementById(i).value)") == ["US", "WA", "Ada"]
    page.close()


def test_a_date_box_that_drops_typed_text_gets_a_date(browser: Any) -> None:  # SetPoint's Paylocity form, 2027-01-01
    """"Available to Start" turns into a date box once it has focus and drops anything else. helper counted the date as
    filled, and the form refused Next. A box that keeps nothing is reported, not counted."""
    page = browser.new_page()
    page.set_content(r"""<html><body><form><label for="d">Available to Start</label>
      <input id="d" name="start" type="text" placeholder="MM/DD/YYYY">
      <label for="k">Keys only</label><input id="k" name="keys"><label for="x">Never keeps</label><input id="x" name="never">
      </form><script>
      const d = document.getElementById('d'), k = document.getElementById('k'), x = document.getElementById('x');
      d.addEventListener('focus', () => { d.type = 'date'; });
      d.addEventListener('input', () => { if (!/^\d{4}-\d{2}-\d{2}$/.test(d.value)) d.value = ''; });
      let keyed = false;
      k.addEventListener('keydown', () => { keyed = true; });
      k.addEventListener('input', () => { if (!keyed) k.value = ''; });
      x.addEventListener('input', () => { x.value = ''; });
      </script></body></html>""")
    start, keys, never = generic.fill_form(page, [_planned("start", "Available to Start", "text", "05/01/2027"),
                                                  _planned("keys", "Keys only", "text", "abc"),
                                                  _planned("never", "Never keeps", "text", "abc")], None, country=None,
                                           city=None, pause=lambda: None)
    assert (start.ok, start.value, page.locator("#d").input_value()) == (True, "2027-05-01", "2027-05-01")
    assert (keys.ok, page.locator("#k").input_value()) == (True, "abc")
    assert not never.ok and "didn't keep" in never.detail
    page.close()


def test_a_second_resume_box_that_the_first_upload_replaced_counts_as_filled(browser: Any, tmp_path: Path) -> None:
    """Paylocity's "Apply with resume" takes the file, and its name and Remove stand where "Select Resume to Upload" was:
    helper looked for that box for half a minute and reported the resume as missing (SetPoint, 2027-01-01)."""
    resume = tmp_path / "VatsalPatel_Resume.pdf"
    resume.write_bytes(b"%PDF-1.4 test")
    page = browser.new_page()
    page.set_content("""<html><body><div><label for="a">Apply with resume</label><input id="a" name="force" type="file"></div>
      <div id="two"><label for="b">Select Resume to Upload</label><input id="b" name="resume" type="file"></div>
      <script>document.getElementById('a').addEventListener('change', e => {
        document.getElementById('b').remove();
        document.getElementById('two').insertAdjacentHTML('beforeend', '<span>' + e.target.files[0].name
                                                          + '</span><button type="button">Remove</button>'); });
      </script></body></html>""")
    results = generic.fill_form(page, [_planned("force", "Apply with resume", "file", None, "resume"),
                                       _planned("resume", "Select Resume to Upload", "file", None, "resume")], resume,
                                country=None, city=None, pause=lambda: None)
    assert [(r.ok, r.value) for r in results] == [(True, resume.name), (True, resume.name)]
    page.close()


_PAYLOCITY_ROWS = r"""<html><body><div id="rows"></div><script>
const at = 'public-candidate-work-history-address-';
const names = [...Array(60).keys()].map(n => 'Country ' + n)
  .concat(['India', 'Iran', 'Iraq'], [...Array(40).keys()].map(n => 'Place ' + n));
[['Kalini Industries', 'Mumbai'], ['Khoury College, Northeastern University', 'Seattle'], ['Someone Else', 'Oslo']]
  .forEach(([company, city], i) => document.getElementById('rows').insertAdjacentHTML('beforeend',
    `<input id="workHistory.companyName.${i}" value="${company}"><div id="${at}${i}-country-select-wrapper"
      onclick="openList(${i})">United States</div><div id="place${i}"><input id="${at}${i}-city" value="${city}"></div>`));
let typed = !!window.typedLast;  // the first click after another box was typed in only leaves that box
function openList(i) {
  if (typed) { typed = false; return; }
  if (window.stuck) return;
  const id = at + i, box = document.createElement('div');
  box.id = id + '-country-dropdown-list-container';
  box.innerHTML = `<div class="pcty-input-select__menu-list" style="height:100px;overflow:auto;position:relative">
    <div style="height:${names.length * 20}px"></div></div>`;
  document.body.append(box);
  const menu = box.firstChild, pane = menu.firstElementChild;
  const draw = () => {  // only the rows in view
    const top = Math.floor(menu.scrollTop / 20);
    pane.innerHTML = names.slice(top, top + 6).map((n, k) =>
      `<div role="listitem" title="${n}" style="position:absolute;height:20px;top:${(top + k) * 20}px">${n}</div>`).join('');
    pane.querySelectorAll('[role=listitem]').forEach(r => { r.onclick = () => {
      document.getElementById(id + '-country-select-wrapper').innerText = r.title;
      document.getElementById('place' + i).innerHTML = `<input id="${id}-locality">`;
      box.remove(); }; });
  };
  menu.onscroll = draw;
  draw();
}
</script></body></html>"""


def test_a_job_abroad_gets_its_own_country_on_paylocity(browser: Any) -> None:  # SetPoint, 2027-01-01
    """Paylocity's resume reader says United States for every past job, his in Mumbai too. Its country list draws only the
    rows in view."""
    row = "public-candidate-work-history-address-"
    page = browser.new_page()
    page.set_content(_PAYLOCITY_ROWS)
    jobs = [{"company": "Kalini Industries", "location": "Mumbai, India"},
            {"company": "Khoury College, Northeastern University", "location": "Seattle, WA"}]
    assert generic.job_places(page, lambda: jobs) == (["Kalini Industries: India"], [])
    shown = [page.locator(f"[id='{row}{i}-country-select-wrapper']").inner_text() for i in range(3)]
    assert shown == ["India", "United States", "United States"]
    assert page.locator(f"[id='{row}0-locality']").input_value() == "Mumbai"
    assert generic.job_places(page, lambda: jobs) == ([], [])  # right already
    page.set_content("<html><body><input name='first'></body></html>")
    assert generic.job_places(page, lambda: pytest.fail("no job rows here")) == ([], [])
    page.close()


@pytest.mark.parametrize("before, set_, kept", [
    ("typedLast", ["Kalini Industries: India"], []),  # the list opens on the second click: set all the same
    ("stuck", [], ["Kalini Industries: Mumbai, India"]),  # it never opens: named, so nobody takes the row for right
])
def test_a_country_list_that_ignores_the_first_click_is_clicked_again(browser: Any, before: str, set_: list[str],
                                                                      kept: list[str]) -> None:
    """SetPoint, 2027-01-01: the first click after another box was typed in only left that box, so his job in Mumbai stayed
    in the United States and helper said nothing."""
    page = browser.new_page()
    page.set_content(_PAYLOCITY_ROWS.replace("<script>", f"<script>window.{before} = true;", 1))
    jobs = [{"company": "Kalini Industries", "location": "Mumbai, India"}]
    assert generic.job_places(page, lambda: jobs) == (set_, kept)
    page.close()


def _job_row(n: int, company: str, title: str, required: bool = True, duties: str = "", left: str = "") -> str:
    def group(column: str, label: str, tag: str, needed: bool) -> str:
        mark = "<span><em> (required)</em></span>" if needed else ""
        return (f'<div class="form-group{" form-required" if needed else ""}"><label>{label}{mark}</label>'
                + tag.format(f'id="workHistory.{column}.{n}"') + "</div>")
    return (group("companyName", "Company Name", f'<input type="text" {{}} value="{company}">', True)
            + group("position", "Position", f'<input type="text" {{}} value="{title}">', required)
            + group("responsibilities", "Responsibilities", f"<textarea {{}}>{duties}</textarea>", required)
            + group("reasonForLeaving", "Reason for Leaving", f'<input type="text" {{}} value="{left}">', required))


def test_paylocity_s_past_jobs_say_why_they_ended_when_the_form_requires_it(browser: Any) -> None:  # PURIS, 2027-01-01
    """The resume reader fills the rest of each row. Helper had asked about the first row only."""
    jobs = [{"company": "Kalini Industries", "title": "Machine Learning Intern", "responsibilities": "Built models.",
             "reasonForLeaving": "The internship ended as scheduled."},
            {"company": "Kalini Industries", "title": "Software Development Intern", "responsibilities": "Built a dashboard.",
             "reasonForLeaving": "Another one ended."},
            {"company": "Khoury College, Northeastern University", "title": "Graduate Teaching Assistant, Data Structures",
             "responsibilities": "Taught.", "reasonForLeaving": None}]
    page = browser.new_page()

    def box(column: str, n: int) -> str:
        return page.locator(f"[id='workHistory.{column}.{n}']").input_value()

    page.set_content("<html><body>" + _job_row(0, "Kalini Industries", "Software Development Intern", duties="Read from it.")
                     + _job_row(1, "Kalini Industries", "Machine Learning Intern")
                     + _job_row(2, "Khoury College", "Graduate Teaching Assistant")
                     + _job_row(3, "Trading Team", "Technical Lead") + _job_row(4, "", "") + "</body></html>")
    results = generic.job_details(page, lambda: jobs)
    assert [(r.field, r.ok) for r in results] == [
        ("employment-row-0-reasonForLeaving", True), ("employment-row-1-responsibilities", True),
        ("employment-row-1-reasonForLeaving", True), ("employment-row-2-responsibilities", True),
        ("employment-row-2-reasonForLeaving", False), ("employment-row-3", False)]  # his to say, and not on the resume
    assert [box("reasonForLeaving", n) for n in range(5)] == ["Another one ended.", "The internship ended as scheduled.",
                                                              "", "", ""]
    assert [box("responsibilities", n) for n in range(5)] == ["Read from it.", "Built models.", "Taught.", "", ""]
    # boxes the form doesn't require stay empty (SetPoint), and an answer already there stays
    page.set_content("<html><body>" + _job_row(0, "Kalini Industries", "Machine Learning Intern", required=False)
                     + _job_row(1, "Kalini Industries", "Machine Learning Intern", duties="Mine", left="Mine")
                     + "</body></html>")
    assert generic.job_details(page, lambda: jobs) == []
    assert (box("reasonForLeaving", 0), box("responsibilities", 0), box("reasonForLeaving", 1)) == ("", "", "Mine")
    page.set_content("<html><body><input name='first'></body></html>")
    assert generic.job_details(page, lambda: pytest.fail("no job rows here")) == []
    page.close()


def test_only_a_web_address_in_a_popup_link_is_followed() -> None:
    read = lambda href: generic._popup_address(href, "https://x.test/jobs/1")  # noqa: E731
    assert read("javascript:popUp('https://x.test/apply?jid=2')") == "https://x.test/apply?jid=2"
    assert read('javascript:void(0);window.open("/apply/2", "_blank")') == "https://x.test/apply/2"
    for href in ("javascript:void(0)", "javascript:openApply()", "javascript:popUp('mailto:a@x.test')", "#apply",
                 "/apply/2", None, "javascript:closeWindow('https://x.test')"):
        assert read(href) == "", href


def test_a_talentlink_posting_follows_apply_for_requisition_to_its_form(browser: Any) -> None:  # Spectrum Brands
    # 2026-12-20: the posting's only way on is "Apply for requisition", a link to apply5.lumessetalentlink.com's
    # form; it wasn't taken for an Apply link, so the fill found no form and filled nothing
    posting = ('<html><head><title>Jobs</title></head><body><div><div>US20269</div>'
               + "<p>We are seeking an AI and automation intern to build prototypes in Python.</p>" * 8
               + '<a href="https://apply5.lumessetalentlink.com/apply-app/pages/application-form?jobId=Q7-1" '
                 'target="_blank">Apply for requisition</a></div></body></html>')
    form = ('<html><body><form><div><label for="fn">Legal First Name (Required)</label><input id="fn" name="first_name">'
            '</div><div><label for="ln">Legal Last Name (Required)</label><input id="ln" name="last_name"></div>'
            '<div><label for="em">Email (Required)</label><input id="em" name="email" type="email"></div>'
            '</form><input type="submit" value="Submit"></body></html>')
    page = browser.new_page()
    page.context.route("https://emea5-foc.lumessetalentlink.com/**", lambda route: route.fulfill(  # the new tab too
        status=200, content_type="text/html", body=posting))
    page.context.route("https://apply5.lumessetalentlink.com/**", lambda route: route.fulfill(
        status=200, content_type="text/html", body=form))
    page.goto("https://emea5-foc.lumessetalentlink.com/syndicated/lay/jsoutputinitrapido.cfm?ID=Q7&nPostingTargetID=1")
    scan = generic.scan_page(page)
    assert scan.apply_url == "https://apply5.lumessetalentlink.com/apply-app/pages/application-form?jobId=Q7-1"
    assert [q.label for q in scan.questions] == ["Legal First Name", "Legal Last Name", "Email"]
    page.goto("https://emea5-foc.lumessetalentlink.com/syndicated/lay/jsoutputinitrapido.cfm?ID=Q7&nPostingTargetID=1")
    assert generic.find_form(page, timeout_ms=1000) is not None and "apply5." in page.url
    page.close()


def test_fetching_a_breezy_form_link_reads_its_posting_page() -> None:
    asked: list[str] = []

    def scan(url: str) -> generic.Scan:
        asked.append(url)
        return generic.Scan(title="Data Engineer I", company="Mockbenefits",
                            description="Build and maintain ETL pipelines in Python and SQL on AWS. " * 10,
                            apply_url="https://mockbenefits.breezy.hr/p/abc123def456-data-engineer-i/apply")

    link = "https://mockbenefits.breezy.hr/p/abc123def456/apply"
    job = generic.fetch_job(link, scan=scan)
    assert asked == ["https://mockbenefits.breezy.hr/p/abc123def456"]
    assert job.url == link and job.role_title == "Data Engineer I" and job.apply_url.endswith("-data-engineer-i/apply")


def test_a_clearcompany_posting_is_read_without_apply_and_its_button_is_no_company() -> None:
    # ETC (2026-12-26): /apply showed only the wizard ("couldn't read a job description"), and the posting page's
    # APPLY button was read as the company
    asked: list[str] = []

    def scan(url: str) -> generic.Scan:
        asked.append(url)
        return generic.Scan(title="Software Engineer Intern", company="APPLY",
                            description="Designs and develops software as directed, in C++ and Python. " * 10)

    link = "https://mockco.clearcompany.com/careers/jobs/536234b0-0ab5-1521-21b7-1836e5ae3bd0/apply"
    job = generic.fetch_job(link, scan=scan)
    assert asked == [link.removesuffix("/apply")]
    assert job.company == "Unknown" and job.role_title == "Software Engineer Intern" and job.apply_url == link


def test_an_address_search_gets_the_street_then_his_city_without_the_unit(browser: Any) -> None:
    # Vatsal (2026-12-19): some Oracle boards list nothing for "<street> Apt B406", and list his city and ZIP only once
    # ", <city>" follows the street: "<street>, Seattle" shows "<street>, Seattle, Washington, 98105"
    from helper.adapters import generic
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<div data-helper-key="generic:addressLine1"><label for="a1">Address Line 1</label>
      <input id="a1" role="combobox" aria-autocomplete="list"></div><ul id="lb" role="listbox"></ul>
      <script>
        const box = document.getElementById('a1'), list = document.getElementById('lb');
        box.addEventListener('input', () => {
          const v = box.value;
          let shown = [];
          if (/apt/i.test(v)) shown = [];  // a unit stops the search
          else if (/,\\s*springfield/i.test(v)) shown = ['1200 Example Ave NE, Springfield, Washington, 00000'];
          else if (v.length >= 3) shown = ['1200 Example Ave NE, Cedar Rapids, Iowa, 52402'];
          list.innerHTML = shown.map(t => `<li role="option">${t}</li>`).join('');
          list.querySelectorAll('li').forEach(li => li.addEventListener('click', () => {
            box.value = li.textContent; list.innerHTML = ''; }));
        });
      </script>""")
    answer = PlannedAnswer(field="generic:addressLine1", label="Address Line 1", type="text", required=True,
                           kind="auto", key="address_street", value="1200 Example Ave NE Apt B406", confidence=1.0,
                           source="profile address", match_hint="Springfield 00000")
    results = generic.fill_form(page.main_frame, [answer], Path("r.pdf"), country=None, city=None, pause=lambda: None)
    assert results[0].ok, results[0].detail
    assert page.input_value("#a1") == "1200 Example Ave NE, Springfield, Washington, 00000"
    page.close()


def test_a_classic_successfactors_posting_names_its_company_and_role() -> None:  # Teleflex and Corbion, 2026-12-19
    from helper.adapters.generic import paycor_employer, paycor_frame, paycor_role_line, sf_classic_title

    url = "https://career8.successfactors.com/career?career_ns=job_listing&company=teleflex&career_job_req_id=14912"
    title, company = sf_classic_title(url, "Career Opportunities: Software Engineering Intern (Summer 2027) (14912)",
                                      "Career8", "Teleflex is a global provider ... At Teleflex, we ...")
    assert (title, company) == ("Software Engineering Intern (Summer 2027)", "Teleflex")
    url = "https://career2.successfactors.eu/career?career_ns=job_listing&company=corbion&career_job_req_id=6505"
    assert sf_classic_title(url, "Career Opportunities: Data Lab Intern (6505)", "Career2", "About Corbion")[1] == "Corbion"
    # a code in the link isn't a name, and a real name stays
    assert sf_classic_title(url.replace("corbion", "C0001P"), "Data Lab Intern", "Career2", "")[1] == "Career2"
    assert sf_classic_title(url, "Data Lab Intern", "Corbion N.V.", "")[1] == "Corbion N.V."
    # a production site's "P1" after the name (Freeman, 2026-12-23: read as "Career8")
    url = "https://career8.successfactors.com/career?career_ns=job_listing&company=freemanP1&career_job_req_id=94685"
    assert sf_classic_title(url, "Strategic Analytics", "Career8", "The Freeman Company is a global leader")[1] == "Freeman"
    # Moody's and BMW (2027-01-01): a production site's "Prod", the apostrophe a link can't have, the German "ag", and
    # the site's own words before the role
    url = "https://career8.successfactors.com/career?career_job_req_id=14597&career_ns=job_listing&company=MoodysProd"
    assert sf_classic_title(url, "Let's begin! Software Engineering Summer Intern (14597)", "Career8", "At Moody\u2019s, we "
                            "unite the brightest minds. Email accommodations@moodys.com or see www.moodys.com/careers.") == (
                                "Software Engineering Summer Intern", "Moody's")
    url = "https://career5.successfactors.eu/career?career_job_req_id=199510&career_ns=job_listing&company=bmwag"
    assert sf_classic_title(url, "Career Opportunities: Digitalization Intern (199510)", "Career5", "Battery specialists at "
                            "the BMW Group are in their element. BMW Manufacturing Company ...")[1] == "BMW"
    assert sf_classic_title(url.replace("bmwag", "bmwag1"), "Intern", "Career5", "")[1] == "Career5"
    # OpenBots (2026-12-26): the page title and the list say "Careers | OpenBots Inc."; the role is the posting's line
    assert paycor_role_line("Home\nJob Description: Junior AI Engineer – Voice AI & Generative AI\nJob Location: "
                            "Sunrise, FL") == "Junior AI Engineer – Voice AI & Generative AI"
    assert paycor_role_line("Job Description: Careers | OpenBots Inc.") == ""
    # Fishbeck (2026-12-26): the application is Paycor's frame on the company page, never the page's contact form
    frame = ("https://recruitingbypaycor.com/career/SubmitResume.action?clientId=8a78826758&parentUrl=https%3A%2F%2F"
             "fishbeck.example%2Fcareers%2F%3Fgnk%3Dapply%26gni%3D8a7887a8&id=8a7887a8&source=")
    assert paycor_frame(["https://fishbeck.example/careers/?gnk=apply&gni=8a7887a8", "about:blank", frame]) == (
        "https://recruitingbypaycor.com/career/SubmitResume.action?clientId=8a78826758&id=8a7887a8&source=")
    assert paycor_frame(["https://www.google.com/recaptcha/api2/anchor?ar=1"]) == ""
    assert paycor_role_line("Data Science and AI/Machine Learning Intern\nLocation: Grand Rapids, MI") == ""
    pseg = "https://career-hcm20.ns2cloud.com/career?career_ns=job_listing&company=PSEGHCM20&career_job_req_id=84718"
    assert sf_classic_title(pseg, "Career Opportunities: Summer 2027 IT Intern - EAPS Integration (84718)", "Hcm20",
                            "PSEG is looking for a Summer 2027 IT Intern") == ("Summer 2027 IT Intern - EAPS Integration",
                                                                             "PSEG")
    assert paycor_employer("Careers | Atlas Oil") == "Atlas Oil"
    assert paycor_employer("AI Projects Intern") == ""
    auria = "Remote Status: Hybrid\n\n\nAuria\xa0is looking to hire a Junior Software Developer to join the team!"
    assert paycor_employer("", auria) == "Auria"  # no page title (2026-12-26)
    assert paycor_employer("", "We are looking to hire an intern.") == ""
    assert paycor_employer("Elmington") == "Elmington"  # a bare page title (2026-12-26)
    assert paycor_employer("", "Position summary:\nDRC is looking for a candidate that is excited about software.") == "DRC"
    assert paycor_employer("", "We are looking for a detail oriented Data Analytics Intern.") == ""


def test_a_talentlink_page_names_no_employer_or_role(browser: Any) -> None:  # Spectrum Brands, 2026-12-20
    # its title is "Jobs" and its host "emea5-foc": read as company "Emea5 Foc", role "Jobs"; the list's names stand
    from helper.find import real_title

    body = ('<html><head><title>Jobs</title></head><body><main><div>Jobs</div><div>US20269</div>'
            + "<p>Acme's Enabling Functions help power the business. We are seeking an AI intern.</p>" * 8
            + "</main></body></html>")
    page = browser.new_page()
    page.route("https://emea5-foc.lumessetalentlink.com/**", lambda route: route.fulfill(
        status=200, content_type="text/html", body=body))
    page.goto("https://emea5-foc.lumessetalentlink.com/syndicated/lay/jsoutputinitrapido.cfm?ID=Q7BF&nPostingTargetID=1")
    title, company, _ = generic.read_posting(page)
    assert (title, company) == ("", "")
    page.close()
    assert real_title("Unknown role", "AI & Automation Development Intern") == "AI & Automation Development Intern"
    assert real_title("Jobs", "Data Intern") == "Data Intern"
    assert real_title("Software Engineer Intern", "SWE Intern") == "Software Engineer Intern"


def test_a_hiring_site_s_address_is_not_the_employer(browser: Any) -> None:  # Advantive on Hirebridge, 2027-01-01
    # the host's "recruit" became the company "Recruit" and replaced the list's right name; BrassRing's was "Sjobs"
    from helper.find import real_company

    body = ("<html><head><title>Software Engineer, AI Applications #355338 Springfield</title></head><body><main>"
            "<h1>Software Engineer, AI Applications</h1>"
            + "<p>Key Responsibilities: build agents for each stage of delivery with our engineers.</p>" * 8
            + "</main></body></html>")
    page = browser.new_page()
    for link in ("https://recruit.hirebridge.com/v3/jobs/jobdetails.aspx?cid=1&jid=355338",
                 "https://sjobs.brassring.com/TGnewUI/Search/home/HomeWithPreLoad?partnerid=1&jobid=2"):
        page.route(link.split("?")[0] + "**", lambda route: route.fulfill(
            status=200, content_type="text/html", body=body))
        page.goto(link)
        title, company, _ = generic.read_posting(page)
        assert (title, company) == ("Software Engineer, AI Applications", ""), link
    page.close()
    assert real_company("Unknown", "Advantive") == "Advantive"


def test_an_adp_posting_reads_its_role_from_the_job_header() -> None:  # Milwaukee Bucks, 2026-12-19
    from helper.adapters.generic import adp_title

    text = ("Join Our Talent Community\nIf you are unable to complete this application due to a disability, contact "
            "this employer to ask for an accommodation or an alternative application process.\nPlatform Developer "
            "Intern\nIntern\nService Worker\nSpringfield, WI, US\n2 days ago\nRequisition ID: 1798\nApply\n"
            "Job Title: Platform Developer Intern (Summer)\nSummary: build the team's web apps.")
    assert adp_title("Career Center | Recruitment", text) == "Platform Developer Intern"
    # no header: the description's own "Job Title:" line; a real page title stays
    assert adp_title("Career Center | Recruitment", text.replace("Requisition ID", "Req")) == \
        "Platform Developer Intern (Summer)"
    assert adp_title("Data Analyst Intern", text) == "Data Analyst Intern"


def test_an_adp_myjobs_posting_reads_the_shown_job_not_its_hidden_privacy_statement(browser: Any) -> None:
    # Brady (2026-12-25): a hidden #content held the privacy statement, and innerText of a hidden element is all its
    # text, so the posting read as 15,000 characters of privacy policy and the employer as "Myjobs"
    privacy = "<p>Brady Corporation values your trust and is committed to protecting personal information.</p>" * 80
    html = ('<html><body><div id="content" style="display:none">' + privacy + '</div><div class="cx-page">'
            '<h1>Software Development Intern</h1><div>#5071 Milwaukee, Wisconsin, United States</div>'
            '<div class="job">What We Need: Brady Corp is seeking a Software Development Intern who loves technical '
            'challenges across the software development lifecycle. You will build web applications in C# and React.'
            '</div></div></body></html>')
    page = browser.new_page()
    page.route("https://myjobs.adp.com/**", lambda route: route.fulfill(status=200, content_type="text/html", body=html))
    page.goto("https://myjobs.adp.com/bradycorp/cx/job-details?reqId=5001242071800")
    title, company, text = generic.read_posting(page)
    assert (title, company) == ("Software Development Intern", "")
    assert "What We Need" in text and "privacy" not in text.lower(), text[:200]
    page.close()


AVATURE_LOGIN = """<html><body><h2>Login / Registration</h2>
<form id="login" method="post" action="/login"><h3>Already registered?</h3>
  <label for="em">Email</label><input id="em" name="username" type="text">
  <label for="pw">Password</label><input id="pw" name="password" type="password">
  <button type="submit">Log in</button></form>
<div><h3>Create an account using any of the following options:</h3>
  <button data-registermethod="file">Upload file</button><button>Self-complete</button>
  <input type="file" style="display:none"></div></body></html>"""
AVATURE_APPLICATION = """<html><body><h2>Personal information</h2><form>
  <label for="fn">First name</label><input id="fn" name="first"><label for="e2">Email</label>
  <input id="e2" type="email" name="email"><label for="ph">Phone</label><input id="ph" name="phone">
</form></body></html>"""


def test_an_avature_site_with_his_account_is_signed_in_once_not_registered(
        browser: Any, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    import helper.apply as apply_mod
    from helper.config import Paths

    # Siemens' Avature, 2026-12-20: "login with my account" (the long application password), not a new account
    paths = Paths(repo)
    (repo / "data" / "accounts.yaml").write_text("avature:\n- avature:jobs.mockco.test\n", encoding="utf-8")
    monkeypatch.setenv("WORKDAY_EMAIL", "candidate@example.com")
    monkeypatch.setenv("APPLICATION_PASSWORD_LONG", "a-long-test-password")
    monkeypatch.setattr(apply_mod, "save_state", lambda *a, **k: None)
    posted: list[str] = []

    def serve(route: Any) -> None:
        if route.request.method == "POST":
            posted.append(route.request.post_data or "")
            route.fulfill(status=200, content_type="text/html", body=AVATURE_APPLICATION)
        else:
            route.fulfill(status=200, content_type="text/html", body=AVATURE_LOGIN)

    page = browser.new_page()
    page.route("https://jobs.mockco.test/**", serve)
    page.goto("https://jobs.mockco.test/en_US/externaljobs/Apply/1")
    state = SimpleNamespace(options={})
    assert apply_mod._avature_sign_in(paths, state, page) is True
    assert len(posted) == 1 and "candidate%40example.com" in posted[0] and "a-long-test-password" in posted[0]
    assert state.options["avature_sign_in_tried"] and page.get_by_text("Personal information").count()

    page.goto("https://jobs.mockco.test/en_US/externaljobs/Apply/1")  # never a second try in the same fill (rule 8)
    assert apply_mod._avature_sign_in(paths, state, page) is False and len(posted) == 1
    # a refill's fresh window (another fill process) signs in again after a sign-in that went through (Siemens LCS,
    # 2026-12-25), but not after one that never completed
    refill = SimpleNamespace(options={"avature_sign_in_tried": -1, "avature_signed_in": True})
    assert apply_mod._avature_sign_in(paths, refill, page) is True and len(posted) == 2
    page.goto("https://jobs.mockco.test/en_US/externaljobs/Apply/1")
    unsure = SimpleNamespace(options={"avature_sign_in_tried": True})
    assert apply_mod._avature_sign_in(paths, unsure, page) is False and len(posted) == 2

    other = browser.new_page()  # a site with no account of his: left to the usual flow, nothing typed
    other.route("https://jobs.other.test/**", serve)
    other.goto("https://jobs.other.test/en_US/externaljobs/Apply/1")
    assert apply_mod._avature_sign_in(paths, SimpleNamespace(options={}), other) is None
    assert other.locator("#pw").input_value() == "" and len(posted) == 2


AVATURE_LATE_COOKIES = AVATURE_LOGIN.replace("</body>", """
<div id="cookie" style="display:none;position:fixed;inset:0;background:#000c;z-index:9">
  <div role="dialog"><h3>We value your privacy</h3><p>By clicking Accept All Cookies, you agree to the storing of
  cookies on your device.</p><button onclick="document.getElementById('cookie').remove()">Reject Cookies</button>
  <button>Accept All Cookies</button></div></div>
<script>document.getElementById('pw').addEventListener('input', () => {
  document.getElementById('cookie').style.display = 'block'; });</script></body>""")


AVATURE_SHADOW_COOKIES = AVATURE_LOGIN.replace("</body>", """
<div id="host" style="position:fixed;inset:0;z-index:9;display:none"></div>
<script>
  const root = document.getElementById('host').attachShadow({mode: 'open'});
  root.innerHTML = '<div style="position:fixed;inset:0;background:#000c"><h3>We value your privacy</h3>' +
    '<p>By clicking Accept All Cookies, you agree to the storing of cookies.</p>' +
    '<button id="no">Reject Cookies</button><button>Accept All Cookies</button></div>';
  root.getElementById('no').onclick = () => document.getElementById('host').remove();
  document.getElementById('pw').addEventListener('input', () => {
    document.getElementById('host').style.display = 'block'; });
</script></body>""")


@pytest.mark.parametrize("login_page", [AVATURE_LATE_COOKIES, AVATURE_SHADOW_COOKIES], ids=["page", "shadow-root"])
def test_a_cookie_notice_that_comes_up_late_doesn_t_stop_the_avature_sign_in(
        browser: Any, repo: Path, monkeypatch: pytest.MonkeyPatch, login_page: str) -> None:  # Siemens, 2026-12-23
    from types import SimpleNamespace

    import helper.apply as apply_mod
    from helper.config import Paths

    paths = Paths(repo)
    (repo / "data" / "accounts.yaml").write_text("avature:\n- avature:jobs.mockco.test\n", encoding="utf-8")
    monkeypatch.setenv("WORKDAY_EMAIL", "candidate@example.com")
    monkeypatch.setenv("APPLICATION_PASSWORD_LONG", "a-long-test-password")
    monkeypatch.setattr(apply_mod, "save_state", lambda *a, **k: None)
    posted: list[str] = []

    def serve(route: Any) -> None:
        if route.request.method == "POST":
            posted.append(route.request.post_data or "")
            route.fulfill(status=200, content_type="text/html", body=AVATURE_APPLICATION)
        else:
            route.fulfill(status=200, content_type="text/html", body=login_page)

    page = browser.new_page()
    page.route("https://jobs.mockco.test/**", serve)
    page.goto("https://jobs.mockco.test/en_US/externaljobs/Apply/1")
    assert apply_mod._avature_sign_in(paths, SimpleNamespace(options={}), page) is True
    assert len(posted) == 1  # one sign-in sent: the click the notice took never went out


def test_a_failed_avature_sign_in_stops_every_window_of_that_site(
        browser: Any, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    import helper.apply as apply_mod
    from helper.config import Paths

    paths = Paths(repo)
    (repo / "data" / "accounts.yaml").write_text("avature:\n- avature:jobs.mockco.test\n", encoding="utf-8")
    monkeypatch.setenv("WORKDAY_EMAIL", "candidate@example.com")
    monkeypatch.setenv("APPLICATION_PASSWORD_LONG", "a-wrong-test-password")
    monkeypatch.setattr(apply_mod, "save_state", lambda *a, **k: None)
    posted: list[str] = []

    def refuse(route: Any) -> None:  # the site says no and shows its sign-in again
        if route.request.method == "POST":
            posted.append(route.request.post_data or "")
        route.fulfill(status=200, content_type="text/html", body=AVATURE_LOGIN)

    page = browser.new_page()
    page.route("https://jobs.mockco.test/**", refuse)
    page.goto("https://jobs.mockco.test/en_US/externaljobs/Apply/1")
    assert apply_mod._avature_sign_in(paths, SimpleNamespace(options={}), page) is False
    second = browser.new_page()  # another run's window at the same site: no second attempt
    second.route("https://jobs.mockco.test/**", refuse)
    second.goto("https://jobs.mockco.test/en_US/externaljobs/Apply/2")
    assert apply_mod._avature_sign_in(paths, SimpleNamespace(options={}), second) is False
    assert len(posted) == 1 and second.locator("#pw").input_value() == ""


def test_an_avature_sign_in_closes_a_cookie_notice_lying_over_log_in_first(
        browser: Any, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    import helper.apply as apply_mod
    from helper.config import Paths

    # Siemens, 2026-12-20: "We value your privacy" covered the page, and the click on Log in never landed
    paths = Paths(repo)
    (repo / "data" / "accounts.yaml").write_text("avature:\n- avature:jobs.mockco.test\n", encoding="utf-8")
    monkeypatch.setenv("WORKDAY_EMAIL", "candidate@example.com")
    monkeypatch.setenv("APPLICATION_PASSWORD_LONG", "a-long-test-password")
    monkeypatch.setattr(apply_mod, "save_state", lambda *a, **k: None)
    banner = ('<div role="dialog" aria-label="Cookie consent" id="cookies" style="position:fixed;inset:0;'
              'background:rgba(0,0,0,.6);z-index:9"><p>We value your privacy. Cookies help us.</p>'
              '<button onclick="document.getElementById(\'cookies\').remove()">Reject Cookies</button>'
              '<button>Accept All Cookies</button></div>')
    posted: list[str] = []

    def serve(route: Any) -> None:
        if route.request.method == "POST":
            posted.append(route.request.post_data or "")
            route.fulfill(status=200, content_type="text/html", body=AVATURE_APPLICATION)
        else:
            route.fulfill(status=200, content_type="text/html", body=AVATURE_LOGIN.replace("<body>", "<body>" + banner))

    page = browser.new_page()
    page.route("https://jobs.mockco.test/**", serve)
    page.goto("https://jobs.mockco.test/en_US/externaljobs/Apply/1")
    assert apply_mod._avature_sign_in(paths, SimpleNamespace(options={}), page) is True and len(posted) == 1
def test_an_eightfold_page_hands_over_to_the_workday_posting_it_applies_through(monkeypatch):
    """NVIDIA (2026-12-22): jobs.nvidia.com/careers/job/893399494207 was the Workday posting JR2031573 he had applied
    to the day before; its Apply button opens Workday by script, so the page itself has no link to it."""
    from helper.adapters.generic import eightfold_apply_link, fetch_job
    from helper.models import Job

    workday = ("https://mockco.wd5.myworkdayjobs.com/MockcoExternal/job/US-CA-Santa-Clara/"
               "System-Software-Engineer_JR2031573")

    class Resp:
        def __init__(self, data: Any, status: int = 200) -> None:
            self.status_code, self._data = status, data

        def json(self) -> Any:
            return self._data

    class Session:
        def __init__(self) -> None:
            self.asked: list[tuple[str, dict]] = []

        def get(self, url: str, params: Any = None, timeout: int = 0) -> Resp:
            self.asked.append((url, dict(params or {})))
            known = {("jobs.mockco.com", "893399494207"): workday + "/apply?source=Eightfold",
                     ("mockco.eightfold.ai", "77"): None, ("mockco.eightfold.ai", "78"): workday + "/apply"}
            key = (urlparse(url).hostname, (params or {}).get("position_id"))
            if key not in known:
                return Resp({"status": 404, "data": {}}, 404)
            action = {"status": "link_off"} if known[key] is None else {"applyUrl": known[key]}
            return Resp({"status": 200, "data": {"atsJobId": "JR2031573", "positionUserActions": {"applyAction": action}}})

    from urllib.parse import urlparse

    session = Session()
    assert eightfold_apply_link("https://jobs.mockco.com/careers/job/893399494207", session) == workday
    assert session.asked[-1] == ("https://jobs.mockco.com/api/pcsx/position_details",
                                 {"position_id": "893399494207", "domain": "mockco.com", "hl": "en"})
    # Eightfold's own host says which company in the link; a position applied to on Eightfold's own form has no link
    assert eightfold_apply_link("https://mockco.eightfold.ai/careers?pid=77&domain=mockco.com", session) is None
    assert session.asked[-1][1]["domain"] == "mockco.com"
    assert eightfold_apply_link("https://mockco.eightfold.ai/careers?pid=77", session) is None
    assert session.asked[-1][1]["domain"] == "mockco.com"  # no domain in the link: the company's own .com
    session.asked.clear()
    assert eightfold_apply_link("https://mockco.eightfold.ai/careers/job/78", session) == workday
    assert eightfold_apply_link("https://jobs.mockco.com/careers/job/1", session) is None  # not a position
    assert eightfold_apply_link("https://example.com/jobs/893399494207", session) is None  # not Eightfold's shape

    handed: list[str] = []

    def workday_job(link: str) -> Job:
        handed.append(link)
        return Job(url=link, ats="workday", company="Mockco", role_title="System Software Engineer",
                   job_id="JR2031573", description_text="Build CI systems.", source="workday_api", fetched_at="now")

    monkeypatch.setattr(generic, "_handed_over", workday_job)

    def no_scan(url: str) -> Any:
        raise AssertionError("the Eightfold page itself isn't read once its Workday posting is known")

    job = fetch_job("https://jobs.mockco.com/careers/job/893399494207", session=session, scan=no_scan)
    assert handed == [workday] and (job.ats, job.job_id) == ("workday", "JR2031573")


IBMID_PAGE = """<html><body><h1>Log in to IBM</h1>
<div id=step1><label for=u>IBMid</label><input id=u name=username type=text>
  <label><input type=checkbox> Remember me</label><button id=cont onclick="go()">Continue</button></div>
<div id=step2 hidden><label for=p>Password</label><input id=p name=password type=password>
  <button id=login onclick="login()">Log in</button><p id=err hidden>Incorrect IBMid or password. Try again.</p></div>
<script>
function go() { document.getElementById('step1').hidden = true; document.getElementById('step2').hidden = false; }
function login() {
  const v = document.getElementById('p').value;
  window.tries = (window.tries || 0) + 1;
  if (v === 'ibm-test-password') { location.href = 'https://careers.mockibm.test/apply'; return; }
  document.getElementById('err').hidden = false; document.getElementById('p').value = '';
}
</script></body></html>"""


def test_ibmid_signs_in_with_the_second_password_once_the_first_is_refused(
        browser: Any, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # IBM (2026-12-25): Apply opens IBMid; Vatsal: "same login as Siemens", and his IBM password if that's refused
    from types import SimpleNamespace

    import helper.apply as apply_mod
    from helper.config import Paths

    paths = Paths(repo)
    (repo / "data" / "accounts.yaml").write_text("ibmid:\n- ibmid:login.ibm.com\n", encoding="utf-8")
    monkeypatch.setenv("WORKDAY_EMAIL", "candidate@example.com")
    monkeypatch.setenv("APPLICATION_PASSWORD_LONG", "a-long-test-password")
    monkeypatch.setenv("IBM_PASSWORD", "ibm-test-password")
    monkeypatch.setattr(apply_mod, "save_state", lambda *a, **k: None)
    page = browser.new_page()
    page.route("https://login.ibm.com/**", lambda r: r.fulfill(status=200, content_type="text/html", body=IBMID_PAGE))
    page.route("https://careers.mockibm.test/**",
               lambda r: r.fulfill(status=200, content_type="text/html", body=AVATURE_APPLICATION))
    page.goto("https://login.ibm.com/authsvc/mtfim/sps/authsvc?PolicyId=x")
    state = SimpleNamespace(options={})
    assert apply_mod._ibmid_sign_in(paths, state, page) is True
    assert page.url.startswith("https://careers.mockibm.test/") and state.options["ibmid_signed_in"]
    # a second try in the same fill never types again
    page.goto("https://login.ibm.com/authsvc/mtfim/sps/authsvc?PolicyId=x")
    assert apply_mod._ibmid_sign_in(paths, state, page) is False and page.locator("#u").input_value() == ""
    # no listed account: nothing is typed
    (repo / "data" / "accounts.yaml").write_text("avature:\n- avature:jobs.siemens.com\n", encoding="utf-8")
    assert apply_mod._ibmid_sign_in(paths, SimpleNamespace(options={}), page) is None
    assert page.locator("#u").input_value() == ""
    page.close()


def test_ibmid_refusing_both_passwords_stops_every_window(browser: Any, repo: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    import helper.apply as apply_mod
    from helper.config import Paths

    paths = Paths(repo)
    (repo / "data" / "accounts.yaml").write_text("ibmid:\n- ibmid:login.ibm.com\n", encoding="utf-8")
    monkeypatch.setenv("WORKDAY_EMAIL", "candidate@example.com")
    monkeypatch.setenv("APPLICATION_PASSWORD_LONG", "wrong-one")
    monkeypatch.setenv("IBM_PASSWORD", "wrong-two")
    monkeypatch.setattr(apply_mod, "save_state", lambda *a, **k: None)
    page = browser.new_page()
    page.route("https://login.ibm.com/**", lambda r: r.fulfill(status=200, content_type="text/html", body=IBMID_PAGE))
    page.goto("https://login.ibm.com/authsvc/mtfim/sps/authsvc?PolicyId=x")
    assert apply_mod._ibmid_sign_in(paths, SimpleNamespace(options={}), page) is False
    assert page.evaluate("() => window.tries") == 2
    page.goto("https://login.ibm.com/authsvc/mtfim/sps/authsvc?PolicyId=x")
    assert apply_mod._ibmid_sign_in(paths, SimpleNamespace(options={}), page) is False  # another window: no try
    assert page.locator("#u").input_value() == ""
    page.close()


IBMID_CODE_PAGE = """<html><head><title>One-time Password Login</title></head><body><h1>Enter the code sent to your email</h1>
<p>For added security, we sent a 6-digit code to can********@example.com.</p>
<label for=c>Enter email code</label><div><span>V3280-</span><input id=c name=otp type=password maxlength=6></div>
<button onclick="if (document.getElementById('c').value === '482913') location.href='https://careers.mockibm.test/apply'">
Verify</button></body></html>"""


def test_ibmid_reads_its_emailed_code_after_the_password(browser: Any, repo: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    # IBM (2026-12-25): the password went through and IBMid asked for "the code sent to your email" (V3280-......)
    from types import SimpleNamespace

    import helper.apply as apply_mod
    import helper.inbox as inbox_mod
    from helper import mailcodes
    from helper.config import Paths

    paths = Paths(repo)
    (repo / "data" / "accounts.yaml").write_text("ibmid:\n- ibmid:login.ibm.com\n", encoding="utf-8")
    for k, v in {"WORKDAY_EMAIL": "candidate@example.com", "APPLICATION_PASSWORD_LONG": "ibm-test-password",
                 "GMAIL_ADDRESS": "candidate@example.com", "GMAIL_APP_PASSWORD": "x"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(apply_mod, "save_state", lambda *a, **k: None)
    monkeypatch.setattr(apply_mod, "_say", lambda s: None)
    monkeypatch.setattr(inbox_mod, "gmail_from_env", lambda paths: (SimpleNamespace(close=lambda: None), None))
    asked: list[Any] = []
    monkeypatch.setattr(mailcodes, "wait_for", lambda req, source, **k: (asked.append(req), "482913")[1])
    page = browser.new_page()
    code_page = IBMID_PAGE.replace("location.href = 'https://careers.mockibm.test/apply'",
                                   "document.documentElement.innerHTML = " + json.dumps(IBMID_CODE_PAGE))

    def serve(route: Any) -> None:
        route.fulfill(status=200, content_type="text/html", body=code_page)

    page.route("https://login.ibm.com/**", serve)
    page.route("https://careers.mockibm.test/**",
               lambda r: r.fulfill(status=200, content_type="text/html", body=AVATURE_APPLICATION))
    page.goto("https://login.ibm.com/authsvc/mtfim/sps/authsvc?PolicyId=x")
    state = SimpleNamespace(options={})
    assert apply_mod._ibmid_sign_in(paths, state, page) is True
    assert asked and asked[0].kind == "ibmid" and asked[0].hint == "V3280"
    page.close()


def test_ibmids_code_email_is_matched_by_the_prefix_the_page_shows() -> None:
    import time
    from email.message import EmailMessage
    from email.utils import formatdate

    from helper import mailcodes

    def mail(sender: str, body: str) -> bytes:
        msg = EmailMessage()
        msg["From"], msg["Subject"], msg["Date"] = sender, "Your IBM verification code", formatdate(time.time())
        msg.set_content(body)
        return bytes(msg)

    req = mailcodes.Request(kind="ibmid", since=time.time() - 60, host="login.ibm.com", company="IBM", hint="V3280")
    assert mailcodes.match(mail("IBM <ibmacct@iam.ibm.com>", "Your one-time code is V3280-482913."), req) == "482913"
    assert mailcodes.match(mail("IBM <ibmacct@iam.ibm.com>", "Your one-time code is K1111-555555."), req) is None
    assert mailcodes.match(mail("Someone <x@example.com>", "Your code is V3280-482913."), req) is None


_ORACLE_GRID_ADDRESS = """<div data-helper-key="generic:addressLine1"><label for="a1">Address Line 1 *</label>
  <input id="a1" name="addressLine1" type="text" role="combobox" aria-autocomplete="list" aria-haspopup="grid"
    aria-controls="a1-grid" aria-invalid="false" aria-describedby="oracle-maps-search-hint a1-error"
    class="cx-select-input cx-select-input--auto-suggest"></div>
  <div id="a1-grid" role="grid"></div>
  <script>
    const box = document.getElementById('a1'), grid = document.getElementById('a1-grid');
    window.refuse = window.refuse || [];  // suggestions the page won't take (it keeps the box invalid)
    window.listing = window.listing === undefined ? true : window.listing;
    const draw = rows => {
      grid.innerHTML = rows.map(t => `<div role="row"><div role="gridcell">${t}</div></div>`).join('');
      grid.querySelectorAll('[role=gridcell]').forEach(c => c.addEventListener('click', () => {
        box.value = c.textContent.split(',')[0];
        grid.innerHTML = '';
        box.setAttribute('aria-invalid', /\\b00000\\b/.test(c.textContent) && !window.refuse.includes(c.textContent)
                                         ? 'false' : 'true');
      }));
    };
    box.addEventListener('input', () => {
      box.setAttribute('aria-invalid', 'true');
      if (!window.listing || box.value.length < 3) { grid.innerHTML = ''; return; }
      // the first matches come at once, from other states; his city's list a moment later, once ", springfield" is in
      draw(['1200 EXAMPLE AVE NE, CEDAR RAPIDS, IOWA, 52402', '1200 EXAMPLE AVE NE, MINNEAPOLIS, MINNESOTA, 55418']);
      const typed = box.value;
      setTimeout(() => {
        if (box.value !== typed || !/,\\s*springfield/i.test(typed)) return;
        draw(['1200 EXAMPLE AVE NE, SPRINGFIELD, STATE', '1200 EXAMPLE AVE NE, SPRINGFIELD METRO AREA, STATE, 00000',
              '1200 EXAMPLE AVE NE, SPRINGFIELD METRO AREA, STATE', '1200 EXAMPLE AVE NE, SPRINGFIELD, STATE, 00000']);
      }, 600);
    });
  </script>"""


def _street_answer(type_: str = "text") -> Any:
    from helper.answers import PlannedAnswer

    return PlannedAnswer(field="generic:addressLine1", label="Address Line 1", type=type_, required=True, kind="auto",
                         key="address_street", value="1200 Example Ave NE", confidence=1.0, source="profile address",
                         match_hint="Springfield 00000")


def test_oracles_grid_address_search_picks_the_metro_area_zip_suggestion(browser: Any) -> None:
    """First Solar's Oracle Address Line 1 lists its suggestions in a grid, and the right one shows only a moment after
    ", <city>" is typed; helper saw no "option", counted the typed street as filled, and Oracle refused SUBMIT with "1
    issue" (2026-12-25). Vatsal (2026-12-26): pick the one with his ZIP, as "<CITY> METRO AREA, <STATE>, <ZIP>"."""
    page = browser.new_page()
    page.set_content(_ORACLE_GRID_ADDRESS)
    (result,) = generic.fill_form(page.main_frame, [_street_answer()], Path("r.pdf"), country=None, city=None,
                                  pause=lambda: None)
    assert result.ok and result.value == "1200 EXAMPLE AVE NE, SPRINGFIELD METRO AREA, STATE, 00000", result
    assert page.get_attribute("#a1", "aria-invalid") == "false"
    page.close()


def test_a_zip_suggestion_the_page_refuses_gives_way_to_the_other_one(browser: Any) -> None:
    page = browser.new_page()
    page.add_init_script("window.refuse = ['1200 EXAMPLE AVE NE, SPRINGFIELD METRO AREA, STATE, 00000'];")
    page.set_content(_ORACLE_GRID_ADDRESS)
    page.evaluate("() => { window.refuse = ['1200 EXAMPLE AVE NE, SPRINGFIELD METRO AREA, STATE, 00000']; }")
    (result,) = generic.fill_form(page.main_frame, [_street_answer()], Path("r.pdf"), country=None, city=None,
                                  pause=lambda: None)
    assert result.ok and result.value == "1200 EXAMPLE AVE NE, SPRINGFIELD, STATE, 00000", result
    assert page.get_attribute("#a1", "aria-invalid") == "false"
    page.close()


def test_oracles_address_box_never_counts_a_typed_street_as_filled(browser: Any) -> None:
    page = browser.new_page()
    page.set_content(_ORACLE_GRID_ADDRESS)
    page.evaluate("() => { window.listing = false; }")  # it lists nothing at all
    (result,) = generic.fill_form(page.main_frame, [_street_answer()], Path("r.pdf"), country=None, city=None,
                                  pause=lambda: None)
    assert not result.ok and "no suggestion showed" in result.detail, result
    assert page.input_value("#a1") == "1200 Example Ave NE"  # the street, never the search words
    page.close()


def test_a_street_planned_as_a_dropdown_is_still_searched(browser: Any) -> None:
    """First Solar's refill read Address Line 1 as a dropdown (its suggestion grid) and left it to Vatsal."""
    page = browser.new_page()
    page.set_content(_ORACLE_GRID_ADDRESS)
    (result,) = generic.fill_form(page.main_frame, [_street_answer("select")], Path("r.pdf"), country=None,
                                  city=None, pause=lambda: None)
    assert result.ok and "00000" in result.value, result
    page.close()


def test_an_oracle_multi_select_pick_shows_as_a_pill_and_counts(browser: Any, tmp_path: Path) -> None:
    """MAPEI's Oracle questions ("What year are you currently at in your studies:", programs, locations) are
    cx-multi-select boxes: a pick becomes a pill below the search box, which stays empty. helper read every pick as
    missed, and Oracle refused SUBMIT with "This info is required." (2026-12-25)."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form><div class="input-row"><label for="y">What year are you currently at in your studies:</label>
      <div class="input-row__control-container input-row--multiselect cx-multi-select"><div class="cx-multi-select-container">
        <input id="y" name="300000069398525" type="text" role="combobox" aria-autocomplete="list" aria-haspopup="listbox"
          aria-controls="y-listbox" aria-expanded="false" aria-required="true" class="cx-multi-select-input">
        <ul id="y-listbox" role="listbox" aria-multiselectable="true" hidden></ul></div>
        <ul class="cx-multi-select-pill__values"></ul></div></div></form>
    <script>
      const box = document.getElementById('y'), list = document.getElementById('y-listbox');
      const pills = document.querySelector('.cx-multi-select-pill__values');
      const all = ['(1) Freshman', '(4) Senior', '(5) Masters Program', '(6) PhD or higher'];
      const open = () => {
        const shown = all.filter(o => o.toLowerCase().includes(box.value.toLowerCase()));
        list.innerHTML = shown.map(o => `<li role="option">${o}</li>`).join('');
        list.hidden = false; box.setAttribute('aria-expanded', 'true');
        list.querySelectorAll('li').forEach(li => li.addEventListener('click', () => {
          pills.insertAdjacentHTML('beforeend', `<li class="cx-multi-select-pill">${li.textContent}</li>`);
          box.value = '';
        }));
      };
      box.addEventListener('click', open);
      box.addEventListener('input', open);
      document.addEventListener('keydown', e => { if (e.key === 'Escape') list.hidden = true; });
    </script>""")
    (question,) = generic.discover(page)
    answer = PlannedAnswer(field=question.field_name, label=question.label, type="select", required=True, kind="auto",
                           value="(5) Masters Program", confidence=1.0, source="data/answers.yaml (remembered)")
    (result,) = generic.fill_form(page, [answer], tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert result.ok, result
    assert page.evaluate("() => [...document.querySelectorAll('.cx-multi-select-pill')].map(p => p.textContent)") == [
        "(5) Masters Program"]
    page.close()


def test_a_written_answers_limit_is_read_from_the_box_or_its_words(browser: Any) -> None:
    page = browser.new_page()
    page.set_content("""<form><div><label for="a">Why this role?</label><textarea id="a" maxlength="300"></textarea></div>
      <div><label for="b">Tell us about a project (200 characters max)</label><textarea id="b"></textarea></div>
      <div class="input-row"><label for="c">Career aspirations</label><textarea id="c"></textarea>
        <p>Enter a maximum of 150 characters.</p></div>
      <div><label for="d">Anything else?</label><textarea id="d"></textarea></div></form>""")
    got = {q.label: q.max_length for q in generic.discover(page)}
    assert got == {"Why this role?": 300, "Tell us about a project (200 characters max)": 200,
                   "Career aspirations": 150, "Anything else?": None}
    page.close()


def test_oracles_address_box_showing_a_typed_street_still_gets_a_suggestion_picked(browser: Any) -> None:
    """MAPEI's saved draft kept the street an earlier fill typed; helper left the box alone as filled, and Oracle
    refused SUBMIT three times with "The Address Line 1 field is required." (2026-12-26)."""
    page = browser.new_page()
    page.set_content(_ORACLE_GRID_ADDRESS)
    page.evaluate("() => { document.getElementById('a1').value = '1200 Example Ave NE'; }")  # typed, never picked
    (result,) = generic.fill_form(page.main_frame, [_street_answer()], Path("r.pdf"), country=None, city=None,
                                  pause=lambda: None)
    assert result.ok and "00000" in result.value, result
    assert page.get_attribute("#a1", "aria-invalid") == "false"
    page.close()


def test_a_dropdown_that_loads_its_choices_after_opening_is_waited_for(browser: Any, tmp_path: Path) -> None:
    """Every Select2 list on IBM's Avature questions page showed "Searching…" for a moment after opening while it
    loaded its choices; helper read it at once and gave up on all of them (2026-12-26)."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form><div class="fieldSpec"><label id="h-label">How did you hear about this opportunity? *</label>
      <span class="select2 select2-container"><span class="select2-selection" role="combobox" aria-labelledby="h-label"
        aria-haspopup="true" aria-expanded="false" aria-required="true" tabindex="0">
        <span class="select2-selection__rendered">Select an option</span></span></span></div></form>
    <script>
      const combo = document.querySelector('[role=combobox]');
      combo.addEventListener('click', () => {
        if (document.querySelector('.select2-container--open')) return;
        document.body.insertAdjacentHTML('beforeend', `<span class="select2-container select2-container--open">
          <span class="select2-dropdown"><ul id="h-results" role="listbox">
          <li role="option" class="select2-results__option loading-results">Searching…</li></ul></span></span>`);
        combo.setAttribute('aria-expanded', 'true');
        combo.setAttribute('aria-owns', 'h-results');
        setTimeout(() => {
          const list = document.getElementById('h-results');
          list.innerHTML = ['Career Fair', 'IBM Careers website', 'Social Media']
            .map(o => `<li role="option" class="select2-results__option">${o}</li>`).join('');
          list.querySelectorAll('li').forEach(li => li.addEventListener('mouseup', () => {
            document.querySelector('.select2-selection__rendered').innerText = li.innerText;
            document.querySelector('.select2-container--open').remove();
            combo.setAttribute('aria-expanded', 'false');
          }));
        }, 1500);
      });
    </script>""")
    (question,) = generic.discover(page)
    answer = PlannedAnswer(field=question.field_name, label=question.label, type="select", required=True, kind="auto",
                           value="Social Media", confidence=1.0, source="profile")
    (result,) = generic.fill_form(page, [answer], tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert (result.ok, result.value) == (True, "Social Media"), result
    page.close()


# Paycor's minimum-qualification step as DRC draws it (2026-12-26): Yes and No are divs, and Continue stays disabled until
# every question has an answer
_PAYCOR_PRESCREEN = """<body><table><tr><td class='gnewtonQuestions'>
<div class='gnewtonQuestionWrapper'><div class='gnewtonQuestion'>Are you 18 years of age or older?</div>
 <div class='gnewtonQuestionYes'><div id='y_q1' class='gnewtonYes' onclick='choose(this)'>Yes</div></div>
 <div class='gnewtonQuestionNo'><div id='n_q1' class='gnewtonNo' onclick='choose(this)'>No</div></div></div>
<div class='gnewtonQuestionWrapper'><div class='gnewtonQuestion'>Do you have at least 3 years of experience?</div>
 <div class='gnewtonQuestionYes'><div id='y_q2' class='gnewtonYes' onclick='choose(this)'>Yes</div></div>
 <div class='gnewtonQuestionNo'><div id='n_q2' class='gnewtonNo' onclick='choose(this)'>No</div></div></div>
</td></tr></table><div id='saveBtn' class='gnewtonContinueBtn disabled' onclick='go()'>Continue</div>
<script>const picked = {};
function choose(e) { picked[e.id.slice(2)] = e.id[0]; e.classList.add('chosen');
  if (Object.keys(picked).length === 2) document.getElementById('saveBtn').classList.remove('disabled'); }
function go() { if (document.getElementById('saveBtn').classList.contains('disabled')) return;
  location.href = 'https://recruitingbypaycor.com/career/form?a=' + picked.q1 + picked.q2; }</script></body>"""


def test_a_paycor_prescreen_is_read_answered_and_continued(browser: Any) -> None:
    page = browser.new_page()
    page.route("https://recruitingbypaycor.com/**", lambda route: route.fulfill(
        status=200, content_type="text/html",
        body=_PAYCOR_PRESCREEN if "SubmitResume" in route.request.url else "<body><form><input name='x'></form></body>"))
    page.goto("https://recruitingbypaycor.com/career/SubmitResume.action?clientId=c&id=j")
    questions = generic.paycor_prescreen(page)
    assert [q["text"] for q in questions] == ["Are you 18 years of age or older?",
                                              "Do you have at least 3 years of experience?"]
    assert generic.answer_paycor_prescreen(page, questions, ["Yes", "No"])
    assert page.url.endswith("form?a=yn")  # Yes, then No, then Continue
    page.goto("about:blank")  # not Paycor: no such step
    page.set_content(_PAYCOR_PRESCREEN)
    assert generic.paycor_prescreen(page) == []
    page.close()


# Paycor's application inside a company page for an employer with government contracts (Fishbeck, 2026-12-31): a page that
# only explains the voluntary forms, a page of them, then the application. The page around it has its own contact form.
_PAYCOR_COMPANY_PAGE = """<body><form><label>NAME <input name='name'></label><label>EMAIL <input type='email' name='email'>
</label><label>PHONE <input name='phone'></label><label>COMPANY <input name='company'></label>
<label>MESSAGE <textarea name='message'></textarea></label><button>Send</button></form>
<iframe width=800 height=600 src='https://recruitingbypaycor.com/career/%s.action?clientId=c&parentUrl=x&id=j'></iframe>
</body>"""
_PAYCOR_STEP = """<body><form id='gnewton-vevraa-form' action='https://recruitingbypaycor.com/career/ShowVevraaForm.action'>
<input type='hidden' name='step' value='%s'>%s<button id='gnewton-submit' type='submit'>Continue</button></form></body>"""
_PAYCOR_GENDER = """<div><div class='sub_section'>
 Gender:
 <label for='g1'><input type='radio' name='gender' id='g1' value='1'><span></span><span>Female</span></label>
 <label for='none'><input type='radio' name='gender' id='none' value='3'><span></span><span>I decline to identify</span>
 </label></div><div class='sub_section'>
 Ethnicity/Race:
 <label for='r1'><input type='radio' name='race' id='r1' value='1'><span>White (Not Hispanic or Latino) </span><br>
  <span>A person having origins in any of the original peoples of Europe.</span></label>
 <label for='r2'><input type='radio' name='race' id='r2' value='2'><span>I decline to identify</span></label></div></div>"""
_PAYCOR_FORM = """<body><form><label for='f'>First Name</label><input id='f' name='firstName'>
<label for='e'>Email Address</label><input id='e' name='email' type='email'>
<label for='r'>Resume</label><input id='r' name='resume' type='file'>
<button id='gnewton-submit' type='submit'>Submit Application</button></form></body>"""


def test_paycor_s_self_identification_steps_come_before_its_form(browser: Any) -> None:
    page = browser.new_page()

    def paycor(route: Any) -> None:
        url = route.request.url
        body = _PAYCOR_FORM if "step=gender" in url else _PAYCOR_STEP % ("gender", _PAYCOR_GENDER) if "step=intro" in url \
            else _PAYCOR_STEP % ("intro", "<p>Because we do business with the US Government, ...</p>")
        route.fulfill(status=200, content_type="text/html", body=body)

    page.route("https://recruitingbypaycor.com/**", paycor)
    page.route("https://fishbeck.example/**", lambda route: route.fulfill(
        status=200, content_type="text/html",
        body=_PAYCOR_COMPANY_PAGE % ("SubmitResume" if "gnk=apply" in route.request.url else "JobIntroduction")))
    page.goto("https://fishbeck.example/careers/?gnk=apply&gni=j")
    scan = generic.Scan()
    assert generic._embedded_paycor(page, scan) and scan.steps_first and scan.questions == []  # read at the fill
    form = generic.find_form(page)  # past the page that only explains, never the company's contact form
    assert [q.label for q in generic.discover(form)] == ["Gender:", "Ethnicity/Race:"]
    form.locator("#none").check()
    before = generic.form_signature(page)
    generic.next_button(form).click()
    page.wait_for_timeout(500)
    assert generic.form_signature(page) != before
    form = generic.step_form(page)
    assert [q.label for q in generic.discover(form)] == ["First Name", "Email Address", "Resume"]
    assert generic.next_button(form) is None and len(generic.submit_buttons(form)) == 1
    page.goto("https://fishbeck.example/careers/?gnk=job&gni=j")  # the posting, not an application
    assert generic.paycor_application(page) is None
    page.close()


# Paycor's own question markup (Fishbeck, 2026-12-31): rows are titled sections, labels aren't tied to their boxes, the
# resume section's only words by its box are "Upload a text, word or pdf file...", and pay is a currency list with an
# amount and a frequency named only by their tooltips
_PAYCOR_SECTIONS = """<form>
<div class="gnewtonSectionClass"><dl><dt class="gnewtonSectionTitleClass">Apply with a Resume</dt><dd><div>
 <div class="gnewtonFieldLabelClass"></div><div class="gnewtonFieldInputClass"><div id="resumeDrop">
 <p class="message">Upload a text, word or pdf file by clicking a link below, or drag and drop into this box.</p>
 <label for="up">Choose a File</label><input type="file" id="up" name="uploadResume"></div></div></div></dd></dl></div>
<div id="gnewton_section_210" class="gnewtonSectionClass"><dl><dt class="gnewtonSectionTitleClass">Availability</dt><dd>
 <div><div class="gnewtonQuestionLabelClass"><label>Desired Compensation</label></div><div class="gnewtonQuestionInputClass">
  <select name="gnewton_section_210_question_40_answer" title="Desired Compensation - Currency" required>
   <option value="usd">USD - $</option><option value="eur">EUR - \u20ac</option></select></div></div>
 <div><div class="gnewtonQuestionLabelClass"></div><div class="gnewtonQuestionInputClass">
  <input type="number" name="gnewton_section_210_question_50_answer" title="Amount" placeholder="0.00" required></div></div>
 <div><div class="gnewtonQuestionLabelClass"></div><div class="gnewtonQuestionInputClass">
  <select name="gnewton_section_210_question_60_answer" title="Frequency" required>
   <option value="">Select</option><option value="y">Yearly</option><option value="h">Hourly</option></select></div></div>
</dd></dl></div>
%s
<div id="gnewton_section_900" class="gnewtonSectionClass"><dl><dt class="gnewtonSectionTitleClass">Agreement</dt><dd>
 <div><div class="gnewtonQuestionLabelClass"><label>Signature</label></div><div class="gnewtonQuestionInputClass">
  <input type="text" name="gnewton_section_900_question_10_answer" title="Signature"></div></div></dd></dl></div>
</form>"""


def _paycor_row(section: int, title: str, *boxes: str) -> str:
    return (f'<div id="gnewton_section_{section}" class="gnewtonSectionClass"><dl><dt class="gnewtonSectionTitleClass">'
            f'{title}<input type="hidden" name="gnewton_section_{section}"></dt><dd>') + "".join(
        f'<div><div class="gnewtonQuestionLabelClass"><label>{b}</label></div><div class="gnewtonQuestionInputClass">'
        f'<input type="text" name="gnewton_section_{section}_question_{n}0_answer" title="{b}"></div></div>'
        for n, b in enumerate(boxes, 1)) + "</dd></dl></div>"


def test_paycor_s_rows_resume_box_and_pay_boxes_are_named_by_their_sections(browser: Any) -> None:
    page = browser.new_page()
    page.set_content(_PAYCOR_SECTIONS % (_paycor_row(330, "Current or Most Recent Employer", "Job Title", "City")
                                         + _paycor_row(340, "2nd Previous Employer", "Job Title", "City")
                                         + _paycor_row(600, "High School", "Name of School")
                                         + _paycor_row(780, "1st Reference", "First Name", "Email")))
    found = generic.discover(page)
    labels = [q.label for q in found]
    assert labels[0].startswith("Apply with a Resume") and found[0].type == "file"
    assert labels[1:4] == ["Desired Compensation", "Desired Compensation: Amount", "Desired Compensation: Frequency"]
    assert labels[4:] == ["Current or Most Recent Employer: Job Title", "Current or Most Recent Employer: City",
                          "2nd Previous Employer: Job Title", "2nd Previous Employer: City", "High School: Name of School",
                          "1st Reference: First Name", "1st Reference: Email", "Signature"]
    page.close()


def test_a_radio_under_a_fixed_header_is_ticked(browser: Any) -> None:
    """A company page's fixed header lay over Paycor's embedded form, and every click meant for a radio went to the
    header (Fishbeck, 2026-12-31)."""
    from helper.adapters.common import tick

    page = browser.new_page()
    page.set_content("""<div style="position:fixed; inset:0; z-index:9; background:#fff">Menu</div>
      <form><p>Graduate?</p><input type="radio" name="g" id="y" value="1"> Yes
      <input type="radio" name="g" id="n" value="2"> No</form>""")
    assert tick(page.locator("#n"))
    assert page.locator("#n").is_checked() and not page.locator("#y").is_checked()
    page.close()


def test_bamboohr_s_date_box_and_moving_field_ids(browser: Any, tmp_path: Path) -> None:
    """BambooHR names its boxes anew on each load: "Date Available" was FabricTextField-76 when planned, and another box
    could hold that number in the window. Its text box wants mm/dd/yyyy (Overwatch Imaging, 2026-12-31)."""
    from helper.answers import PlannedAnswer

    page = browser.new_page()
    page.set_content("""<form><label for="FabricTextField-76">Link to This Job</label>
      <input id="FabricTextField-76" type="text">
      <label for="FabricTextField-86">Date Available</label>
      <input id="FabricTextField-86" type="text" placeholder="mm/dd/yyyy"></form>""")
    answer = PlannedAnswer(field="generic:FabricTextField-76", label="Date Available", type="text", required=True,
                           kind="auto", key="start_date", value="January 1, 2027", confidence=1.0, source="profile")
    (result,) = generic.fill_form(page, [answer], tmp_path / "r.pdf", country=None, city=None, pause=lambda: None)
    assert (result.ok, result.value) == (True, "01/01/2027"), result
    assert page.locator("#FabricTextField-86").input_value() == "01/01/2027"
    assert page.locator("#FabricTextField-76").input_value() == ""
    page.close()


@pytest.mark.parametrize("placeholder,value,typed", [
    ("mm/dd/yyyy", "May 17, 2027", "05/17/2027"), ("MM/DD/YYYY", "January 1, 2027", "01/01/2027"),
    ("DD-MM-YYYY", "May 17, 2027", "17-05-2027"), ("yyyy-mm-dd", "May 17, 2027", "2027-05-17"),
    ("mm/dd/yyyy", "05/01/2027", "05/01/2027"), ("mm/dd/yyyy", "As soon as possible", "As soon as possible"),
    ("Your answer", "May 17, 2027", "May 17, 2027"), ("", "May 17, 2027", "May 17, 2027")])
def test_a_text_box_gets_a_date_in_its_own_format(placeholder: str, value: str, typed: str) -> None:
    from helper.adapters.dom import _masked_date

    assert _masked_date(placeholder, value) == typed


def test_two_upload_boxes_with_one_name_are_two_questions(browser: Any) -> None:
    """Oracle calls its resume box and its letter box both "attachment-upload": the letter's was dropped, and forms filled
    in one pass went out without it (Cummins, EXL and others, seen 2027-01-01). Radios sharing a name stay one question."""
    page = browser.new_page()
    page.set_content("""<form><div><label for="attachment-upload-4">Resume</label>
        <input type="file" id="attachment-upload-4" name="attachment-upload"></div>
      <div><label for="attachment-upload-5">Cover Letter</label>
        <input type="file" id="attachment-upload-5" name="attachment-upload"></div>
      <fieldset><legend>Can you start in May?</legend><label><input type="radio" name="start" value="1"> Yes</label>
        <label><input type="radio" name="start" value="2"> No</label></fieldset></form>""")
    found = {q.field_name: q.label for q in generic.discover(page.main_frame)}
    assert found["generic:attachment-upload"] == "Resume"
    assert found["generic:attachment-upload-5"] == "Cover Letter"
    assert len(found) == 3
    page.close()
