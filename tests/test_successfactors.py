"""SuccessFactors (Vatsal, 2026-12-03: "yes build successfactors support"; Hyundai HATCI's pages): the career site's
Apply, the account (created with the application login, or signed in to), the emailed passcode read from Gmail, the
application page filled (documents, the resume's job and school rows, the questions) and a stop at Apply."""

from __future__ import annotations

from datetime import date, datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest
import yaml

from helper import mailcodes
from helper.adapters import adapter_for, common, generic, successfactors as sf
from helper.adapters.workday_page import SchoolEntry, WorkEntry
from helper.answers import AnswerContext, PlannedAnswer, plan_answers
from helper.ats import detect_ats
from helper.autosubmit import REVIEW_ONLY, STOPPED, site_kind
from helper.dates import MonthYear
from helper.find import YOU_APPLY
from helper.models import Config, Job, Profile

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PROFILE = Profile.model_validate(yaml.safe_load((FIXTURES / "profile_sample.yaml").read_text(encoding="utf-8")))
POSTING = "https://careers.mockco.example/site/job/Software-Intern/123/?ats=successfactors"
SF_HOME = "https://career8.successfactors.com/career?company=mockco"
LOGIN = sf.Credentials("alex@mockmail.test", "not-a-real-password-1")


# --------------------------------------------------------------------------- links, routing and lists


def test_links_and_routing() -> None:
    assert sf.parse_ref(SF_HOME) == sf.SFRef("career8.successfactors.com", "mockco")
    assert sf.parse_ref(SF_HOME).account_key == "successfactors:mockco"
    # a company career site that applies on SuccessFactors, as Simplify's lists tag it (Hyundai, 2026-12-03)
    assert sf.parse_ref(POSTING) == sf.SFRef("careers.mockco.example", "")
    assert sf.parse_ref("https://careers.mockco.example/site/job/Software-Intern/123/") is None
    assert detect_ats(POSTING) == "successfactors" and detect_ats(SF_HOME) == "successfactors"
    assert adapter_for(POSTING) is sf and adapter_for(SF_HOME) is sf
    # filled now, review-only while new; no longer a "you apply" site
    assert "successfactors" not in STOPPED and site_kind("successfactors") == "successfactors"
    assert "successfactors" in REVIEW_ONLY and "successfactors" not in YOU_APPLY
    assert sf.is_sf_host("https://career41.sapsf.com/portalcareer") and not sf.is_sf_host(POSTING)
    # SAP NS2's SuccessFactors cloud (Entergy, 2026-12-21): its account page is SuccessFactors' own, so the login may go there
    ns2 = "https://career-hcm20.ns2cloud.com/career?company=ENTHCM20&career_ns=job_listing"
    assert sf.is_sf_host(ns2) and sf.parse_ref(ns2) == sf.SFRef("career-hcm20.ns2cloud.com", "ENTHCM20")
    assert detect_ats(ns2) == "successfactors"
    assert not sf.is_sf_host("https://www.ns2cloud.com/login") and not sf.is_sf_host("https://career.ns2cloud.com.example/")


def test_small_helpers() -> None:
    assert sf._country("Seattle, WA") == "United States" and sf._country("Mumbai, India") == "India"
    assert sf._country(None) is None
    # the start-date rule's "May 1, 2027" didn't take in Westinghouse's date box (2026-12-09)
    assert sf._mmddyyyy("May 1, 2027") == "05/01/2027" and sf._mmddyyyy("12/09/2026") == "12/09/2026"
    assert sf._city("Mumbai, India") == "Mumbai" and sf._city(None) is None
    levels = ["Associates", "Bachelors", "Masters", "Others", "Ph.D / Doctorate"]
    assert sf._level("Master of Science", levels) == "Masters"
    assert sf._level("Bachelor of Engineering", levels) == "Bachelors"
    assert sf._level("Doctor of Philosophy", levels) == "Ph.D / Doctorate"
    fields = [{"section": "Formal Education", "label": label} for label in ("Graduation Year", "Education Level",
                                                                             "Graduation Year", "Education Level")]
    assert [len(r) for r in sf._rows(fields, "Formal Education")] == [2, 2]
    # a box that already shows the answer (a draft saved on an earlier pass; Westinghouse, 2026-12-10)
    assert sf._holds("select", "Yes", "yes") and sf._holds("text", "57,000.00", "57000")
    assert sf._holds("text", "$57,000", "57000") and sf._holds("date", "05/01/2027", "May 1, 2027")
    assert not sf._holds("select", "No", "Yes") and not sf._holds("text", "", "57000")
    assert not sf._holds("text", "57,000.00", "58000") and not sf._holds("date", "", "May 1, 2027")


def test_a_second_pass_leaves_answers_the_draft_already_holds() -> None:
    # Westinghouse (2026-12-10): after a second sign-in the saved draft showed Yes, No and 57,000.00, and helper set
    # them again and reported "couldn't finish" for each
    from types import SimpleNamespace

    shown = [{"key": "age", "kind": "select", "value": "Yes"}, {"key": "pay", "kind": "text", "value": "57,000.00"},
             {"key": "start", "kind": "date", "value": "05/01/2027"}]

    class Frame:
        def evaluate(self, js: str, *args: Any) -> Any:
            return {"fields": shown, "broken": []}

        def locator(self, *args: Any) -> Any:
            raise AssertionError("nothing should be set again")

    page = SimpleNamespace(main_frame=Frame(), wait_for_timeout=lambda ms: None)
    answers = [SimpleNamespace(field="sf:" + f["key"], label=f["key"], kind="auto", value=v, searchable=False,
                               options=[]) for f, v in zip(shown, ("Yes", "57000", "May 1, 2027"))]
    results = sf._fill(page, answers, {"sf:" + f["key"]: f for f in shown}, SimpleNamespace(pause=lambda: None))
    assert [r.ok for r in results] == [True, True, True]


def _mail(sender: str, subject: str, body: str, at: float) -> bytes:
    msg = EmailMessage()
    msg["From"], msg["Subject"] = sender, subject
    msg["Date"] = datetime.fromtimestamp(at, tz=timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")
    msg.set_content(body)
    return msg.as_bytes()


def test_the_passcode_email_is_matched_to_this_company_only() -> None:
    now = 1_800_000_000.0
    good = _mail("Mockco Recruiting Team <noreply@successfactors.com>",
                 "One-Time Password for Candidate Account Verification",
                 "Dear Alex, Your one-time password is 48291375. It expires in 10 minutes. Mockco Recruiting", now + 20)
    req = mailcodes.Request("successfactors", now, "career8.successfactors.com", "Mockco")
    assert mailcodes.match(good, req) == "48291375"
    assert mailcodes.match(good, mailcodes.Request("successfactors", now, "career8.successfactors.com",
                                                   "Othercorp")) is None
    # the company's own domain counts too: "Grainger Careers <noreply@grainger.com>" (2026-12-04)
    own = _mail("Mockco Careers <noreply@mockco.example>", "One-Time Password for Candidate Account Verification",
                "Your one-time password is 48291375.", now + 20)
    assert mailcodes.match(own, req) == "48291375"
    elsewhere = _mail("Othercorp <noreply@othercorp.example>", "One-Time Password",
                      "Your one-time password is 48291375.", now + 20)
    assert mailcodes.match(elsewhere, req) is None
    old = _mail("Mockco Recruiting Team <noreply@successfactors.com>", "One-Time Password",
                "Your one-time password is 48291375.", now - 3600)
    assert mailcodes.match(old, req) is None
    # SAP NS2's SuccessFactors cloud (Entergy, 2026-12-21) may send it from its own domain
    ns2 = _mail("Mockco Recruiting Team <noreply@ns2cloud.com>", "One-Time Password for Candidate Account Verification",
                "Your one-time password is 48291375. Mockco Recruiting", now + 20)
    assert mailcodes.match(ns2, mailcodes.Request("successfactors", now, "career-hcm20.ns2cloud.com", "Mockco")) \
        == "48291375"
    assert "successfactors" in mailcodes.KINDS
    # Crocs' says only "OTP", from its own domain (2026-12-14)
    crocs = _mail("Recruitment Department <noreply@mockco.example>", "Welcome to Mockco Careers - Your OTP",
                  "Hello Alex Example , Please use the below OTP to log into your account with Mockco Careers. "
                  "OTP 482913 Thank you, Global Talent Acquisition Team", now + 20)
    assert mailcodes.match(crocs, req) == "482913"
    # BMW's (2027-01-01): "BMW Group Recruiting" at bmwgroup.com, for a posting whose company reads "BMW"
    group = _mail("Mockco Group Recruiting <noreply@mockcogroup.example>",
                  "Mockco Group Candidate Profile – Please verify your account",
                  "Hi Alex Example, thank you for registering on our Mockco Group career portal. Please confirm your "
                  "registration with the following verification code: 482913 The verification code is valid for 5 "
                  "minutes.", now + 20)
    assert mailcodes.match(group, req) == "482913"
    assert mailcodes.match(group, mailcodes.Request("successfactors", now, "career5.successfactors.eu",
                                                    "Othercorp")) is None
    # "otp" inside another word isn't the code's name
    shop = _mail("Mockco Careers <noreply@mockco.example>", "Your hotpot order", "Order 482913 ships soon.", now + 20)
    assert mailcodes.match(shop, req) is None
    # NetJets' names the company only in SuccessFactors' X-SuccessFactors-Sender header (2026-12-14)
    plain = EmailMessage()
    plain["From"] = "Talent Acquisition Notification <system@successfactors.com>"
    plain["Subject"] = "One-Time Password for Candidate Account Verification"
    plain["Date"] = datetime.fromtimestamp(now + 1, tz=timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")
    plain.set_content("Hello, Your passcode for account verification is 573920 Enter this passcode on the Career "
                      "Opportunities Create Account page to verify your account.")
    assert mailcodes.match(plain.as_bytes(), req) is None  # no company named anywhere: not this window's
    plain["X-SuccessFactors-Sender"] = "mockco"
    assert mailcodes.match(plain.as_bytes(), req) == "573920"
    assert mailcodes.match(plain.as_bytes(), mailcodes.Request("successfactors", now, "career4.successfactors.com",
                                                               "Othercorp")) is None
    del plain["X-SuccessFactors-Sender"]
    plain["X-SuccessFactors-Sender"] = "mockcoinc"
    assert mailcodes.match(plain.as_bytes(), req) == "573920"


# --------------------------------------------------------------------------- the flow in a browser


@pytest.fixture
def page() -> Iterator[Any]:
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        context = browser.new_context()
        body = (FIXTURES / "sf_mock.html").read_text(encoding="utf-8")
        for host in ("https://career8.successfactors.com/**", "https://careers.mockco.example/**"):
            context.route(host, lambda route: route.fulfill(status=200, content_type="text/html", body=body))
        yield context.new_page()
        browser.close()


def flow(said: list[str], pdf: Path, *, has_account: bool = False, code: str = "482913", eeo: bool = False,
         salary_number: str = "") -> Any:
    job = Job(company="Mockco", role_title="Software Engineering Intern", description_text="x", source="page",
              fetched_at="now")
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.address.state = "WA"
    profile.tier1.how_did_you_hear = "Job Board"
    profile.tier2.salary_number.value, profile.tier2.salary_number.auto_answer = salary_number, True
    if eeo:
        profile.tier2.eeo.auto_answer = True
        profile.tier2.eeo.hispanic_latino, profile.tier2.eeo.race_ethnicity = "No", "Asian"
    actx = AnswerContext(profile=profile, cfg=Config(), job=job, grad_date="December 2027", employment="internship",
                         season="summer", season_year=2027)

    def ask_claude(answers: list[Any], moved_on: Any) -> None:
        for a in answers:
            if a.kind in ("free_text", "unknown", "confirm") and a.value is None:
                if "referred" in a.label:
                    assert a.max_length == 200  # the box's own limit reaches Claude (Churchill Downs, 2026-12-21)
                    a.kind, a.value = "auto", "No"
                if "acceptable" in a.label:  # Grainger's background check and drug test (Claude, 2026-12-04)
                    a.kind, a.value = "auto", "Yes"

    work = [WorkEntry(title="Software Intern", company="Example Corp", location="Springfield, ST",
                      start=MonthYear(2024, 1), end=MonthYear(2024, 4), current=False, description="- built things"),
            WorkEntry(title="Data Intern", company="Mock Labs", location="Mumbai, India", start=MonthYear(2023, 5),
                      end=MonthYear(2023, 8), current=False, description="- data")]
    schools = [SchoolEntry(school="Example University", degree="Master of Science", field_of_study="Computer Science",
                           start=MonthYear(2025, 9), end=MonthYear(2027, 12), location="Springfield, ST"),
               SchoolEntry(school="Mock Institute of Technology", degree="Bachelor of Engineering",
                           field_of_study="Computer Engineering", start=MonthYear(2021, 10), end=MonthYear(2025, 5),
                           location="Mumbai, India")]
    return sf.FlowContext(company="Mockco", plan=lambda qs: plan_answers(qs, actx).answers, ask_claude=ask_claude,
                          resume_pdf=pdf, work=work, schools=schools, say=said.append, pause=lambda: None,
                          credentials=LOGIN, has_account=has_account,
                          from_email=lambda kind, since, host: code if kind == "successfactors" else None,
                          applicant={"first": "Alex", "last": "Example", "country": "United States"},
                          wait_seconds=1, poll_seconds=0.2)


def _files(tmp_path: Path) -> Path:
    pdf = tmp_path / "AlexExample_Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    (tmp_path / "AlexExample_CoverLetter.pdf").write_bytes(b"%PDF-1.4 test")
    return pdf


def _recorded(page: Any) -> dict[str, Any]:
    return page.evaluate("() => JSON.parse(localStorage.getItem('recorded') || '{}')")


def test_a_new_account_is_made_and_the_application_filled_up_to_apply(page: Any, tmp_path: Path) -> None:
    pdf = _files(tmp_path)
    said: list[str] = []
    page.goto(POSTING)
    ctx = flow(said, pdf)
    ctx.submit = True  # auto mode (Vatsal, 2026-12-23): Apply only after a saved draft with nothing missing
    sites: list[str] = []
    ctx.note_site = lambda key, long: sites.append(key)
    result = sf.run_flow(page, ctx)
    assert sites == ["successfactors:mockco"]  # noted by the site's own id too, for any other link to it
    rec = _recorded(page)
    create = rec["create"]
    assert (create["email"], create["emailConf"], create["pwdSame"]) == ("alex@mockmail.test", "alex@mockmail.test", True)
    assert (create["first"], create["last"], create["country"]) == ("Alex", "Example", "United States")
    # the widest search preference (his keep_for_other_roles rule), no marketing email, the privacy statement accepted
    assert (create["pref"], create["campaign"], create["privacy"]) == (0, False, True)
    assert rec["passcode"] == "482913" and result.account == "created"
    assert (rec["resume"], rec["cover"]) == ("AlexExample_Resume.pdf", "AlexExample_CoverLetter.pdf")
    f = rec["form"]
    assert (f["first"], f["last"], f["email"], f["country"], f["state"]) == ("Alex", "Example", PROFILE.tier1.email,
                                                                            "United States", "Washington")
    assert f["military"] == "No" and f["before"] == "No" and f["salary"] == "Negotiable"
    assert f["hear"] == "Job Board"
    assert (f["auth"], f["sponsor"]) == ("Yes", "No")
    assert f["sig"] == PROFILE.tier1.full_name and f["date"] == date.today().strftime("%m/%d/%Y")
    assert f["referred"] == "No"
    # the parsed job row is completed and the second job gets its own row
    assert (f["job0loc"], f["job0cur"]) == ("United States", "No")
    assert (f["job1co"], f["job1title"], f["job1loc"]) == ("Mock Labs", "Data Intern", "India")
    # the job dates are UI5 date pickers whose box sits in a shadow root (Hyundai, 2026-12-04: all were missed)
    assert (f["job0from"], f["job0end"], f["job1from"], f["job1end"]) == ("01/01/2024", "04/01/2024", "05/01/2023",
                                                                         "08/01/2023")
    # schools: the long list is searched; a school it lacks is "Others" with its name
    assert (f["sch0year"], f["sch0level"], f["sch0loc"], f["sch0school"]) == ("2027", "Masters", "United States",
                                                                             "EXAMPLE UNIVERSITY")
    assert (f["sch0major"], f["sch0status"]) == ("Computer Science", "In Progress")
    assert (f["sch1year"], f["sch1level"], f["sch1loc"], f["sch1school"], f["sch1other"]) == (
        "2025", "Bachelors", "India", "Others", "Mock Institute of Technology")
    assert f["sch1status"] == "Completed"
    assert rec["saved"] is True and not rec.get("applied")  # a question with no answer options: Apply stays his
    stop = next(s for s in said if "click 'Apply' yourself" in s)
    assert "Do you have a GPA of 3.0 or higher?" in stop and "no answer options" in stop
    assert "only after a saved draft with nothing missing" in stop
    assert result.reached_review
    assert not any("482913" in s for s in said)  # the code is never shown


def test_a_known_account_signs_in_instead(page: Any, tmp_path: Path) -> None:
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('account', '1'); }")
    said: list[str] = []
    page.goto(POSTING)
    result = sf.run_flow(page, flow(said, pdf, has_account=True))
    rec = _recorded(page)
    assert rec["signin"] == {"email": "alex@mockmail.test", "pwd": True} and "create" not in rec
    assert result.account == "signed in" and rec["saved"] is True


def test_an_account_known_by_the_site_s_own_company_id_signs_in(page: Any, tmp_path: Path) -> None:
    """BMW (2027-01-01): the account was known as jobs.bmwgroup.com, and a posting's direct SuccessFactors link
    (company=bmwag) began a second one. Every SuccessFactors page names the company, so that decides it."""
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('account', '1'); }")
    said: list[str] = []
    ctx = flow(said, _files(tmp_path))  # not known by the posting's own address
    asked: list[str] = []
    noted: list[str] = []
    ctx.knows_site = lambda key: asked.append(key) or ("usual" if key == "successfactors:mockco" else "")
    ctx.note_site = lambda key, long: noted.append((key, long))
    page.goto(POSTING)
    result = sf.run_flow(page, ctx)
    rec = _recorded(page)
    assert rec["signin"] == {"email": "alex@mockmail.test", "pwd": True} and "create" not in rec
    assert result.account == "signed in" and set(asked) == {"successfactors:mockco"}
    assert noted == [("successfactors:mockco", False)]  # so any other link to this company signs in too


def test_a_site_s_account_made_with_the_long_password_is_signed_in_to_with_it(tmp_path: Path) -> None:
    # NetJets, Celestica and ENGIE have the long one, noted under their career sites: a direct link types it too
    from helper.adapters.workday import Credentials
    from helper.apply import _accounts_file, _note_sf_site, _sf_site_account

    paths = SimpleNamespace(data=tmp_path)
    assert _sf_site_account(paths, "successfactors:mockco") == ""
    _note_sf_site(paths, "successfactors:mockco", False)
    assert _sf_site_account(paths, "successfactors:mockco") == "usual"
    _note_sf_site(paths, "successfactors:longco", True)
    _note_sf_site(paths, "successfactors:longco", True)  # noted again: nothing twice
    assert _sf_site_account(paths, "successfactors:longco") == "long"
    assert _accounts_file(paths) == {"successfactors": ["successfactors:longco", "successfactors:mockco"],
                                     "long_password": ["successfactors:longco"]}
    for company, password in (("mockco", "usual-pass-1"), ("longco", "a-much-longer-pass-1"), ("newco", "usual-pass-1")):
        creds = Credentials("alex@mockmail.test", "usual-pass-1", long_password="a-much-longer-pass-1")
        ctx = SimpleNamespace(credentials=creds, has_account=False, site="",
                              knows_site=lambda key: _sf_site_account(paths, key))
        page = SimpleNamespace(url=f"https://career5.successfactors.eu/career?company={company}", evaluate=lambda js: "")
        assert sf._has_account(page, ctx) is (company != "newco")
        assert sf._password_for(creds)[0] == password


def test_the_site_in_front_is_named_by_its_own_page() -> None:
    def at(url: str, company: Any) -> Any:
        def evaluate(js: str) -> Any:
            if isinstance(company, Exception):
                raise company
            return company
        return SimpleNamespace(url=url, evaluate=evaluate)

    there = "https://career5.successfactors.eu/"
    assert sf._site_key(at(there + "career?_s.crb=abc", "bmwag")) == "successfactors:bmwag"  # only the page names it
    assert sf._site_key(at(there + "career?company=mockco", "")) == "successfactors:mockco"
    assert sf._site_key(at(there + "career?company=mockco", RuntimeError("the page moved"))) == "successfactors:mockco"
    assert sf._site_key(at(there + "career", "")) == ""
    assert sf._site_key(at("https://careers.mockco.example/job/1/", "mockco")) == ""  # never the company's own page


def test_a_sign_in_with_a_not_a_robot_box_is_typed_and_left_to_vatsal(page: Any, tmp_path: Path) -> None:
    """Grainger, 2026-12-04: the sign-in had a reCAPTCHA box; helper clicked Sign In and it failed, emptying the form.
    Now the login is typed and the box and the click are his (rule 6)."""
    page.context.route("https://www.google.com/recaptcha/**",
                       lambda route: route.fulfill(status=200, content_type="text/html", body="<p>robot box</p>"))
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('account', '1'); localStorage.setItem('robot', "
                  "'1'); }")
    said: list[str] = []
    page.goto(POSTING)
    result = sf.run_flow(page, flow(said, pdf, has_account=True))
    assert "signin" not in _recorded(page)  # Sign In was never clicked
    assert page.locator("#username").input_value() == "alex@mockmail.test"
    assert page.locator("#password").input_value()  # typed, never shown
    assert any("\"I'm not a robot\" box" in s and "click Sign In" in s for s in said)
    assert not result.reached_review


def test_grainger_s_layout_is_filled_too(page: Any, tmp_path: Path) -> None:
    """Grainger (2026-12-04): a resume box only, a Country list that shows 99 entries until typed into, the jobs under
    "Work Experience", school rows asking the highest level completed with a School box and a Major list, lists that
    ignore a click while the last one closes (every other answer didn't take), and a race question that appears after
    the ethnicity answer."""
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('account', '1'); "
                  "localStorage.setItem('grainger', '1'); }")
    said: list[str] = []
    page.goto(POSTING)
    ctx = flow(said, pdf, has_account=True, eeo=True)
    clicks: list[int] = []
    ctx.submit, ctx.on_submit_click = True, lambda: clicks.append(1)  # auto mode (Vatsal, 2026-12-23)
    result = sf.run_flow(page, ctx)
    rec = _recorded(page)
    assert rec["resume"] == "AlexExample_Resume.pdf" and "cover" not in rec
    f = rec["form"]
    assert f["country"] == "United States"  # searched for: past the entries the list shows
    assert (f["job0cur"], f["job0from"], f["job0end"]) == ("No", "01/01/2024", "04/01/2024")
    assert (f["job1co"], f["job1title"], f["job1from"], f["job1end"]) == ("Mock Labs", "Data Intern", "05/01/2023",
                                                                         "08/01/2023")
    assert (f["sch0level"], f["sch0school"], f["sch0major"], f["sch0done"]) == (
        "Master's Degree", "Example University", "Computer Science", "No")
    # Computer Engineering isn't in Grainger's list of majors: Computer Science (Vatsal, 2026-12-02)
    assert (f["sch1level"], f["sch1school"], f["sch1major"], f["sch1done"]) == (
        "Bachelor's Degree", "Mock Institute of Technology", "Computer Science", "Yes")
    assert (f["before"], f["accept"], f["eth"], f["race"]) == ("No", "Yes", "Not Hispanic/Latino", "Asian")
    assert [r.label for r in result.results if not r.ok] == []  # no cover letter to miss, nothing left undone
    # a saved draft with nothing missing: helper clicks Apply itself, once, recorded first (rule 10)
    assert any("clicks 'Apply' once" in s for s in said) and not any("click 'Apply' yourself" in s for s in said)
    assert rec["saved"] is True and rec.get("applied") is True and clicks == [1]


def test_a_school_list_whose_choice_is_other_gets_it_and_the_name(page: Any, tmp_path: Path) -> None:
    """Seagate (2026-12-21): its list ends with "Other" and the name box reads "If you selected Other, please enter
    your school name"; helper looked only for "Others" and left the school for him in five windows."""
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('account', '1'); "
                  "localStorage.setItem('armstrong', '1'); localStorage.setItem('singularOther', '1'); }")
    said: list[str] = []
    page.goto(POSTING)
    sf.run_flow(page, flow(said, pdf, has_account=True))
    f = _recorded(page)["form"]
    assert (f["sch0school"], f["sch1school"], f["sch1other"]) == ("EXAMPLE UNIVERSITY", "Other",
                                                                 "Mock Institute of Technology")


def test_seagate_s_school_rows_get_degree_country_state_and_dates(page: Any, tmp_path: Path) -> None:
    """Seagate (2026-12-21): "Degree" and "Country" (its School Name list waits for the country), School State,
    Current Student, "Did you graduate?" and the dates; helper filled only the major, so the undergraduate school was
    left in five windows."""
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('account', '1'); "
                  "localStorage.setItem('seagate', '1'); }")
    said: list[str] = []
    ctx = flow(said, pdf, has_account=True)
    ctx.schools[0].location = "Seattle, WA"
    page.goto(POSTING)
    result = sf.run_flow(page, ctx)
    f = _recorded(page)["form"]
    assert (f["sch0level"], f["sch0loc"], f["sch0school"], f["sch0state"], f["sch0student"], f["sch0grad"]) == (
        "Master's Degree", "United States", "EXAMPLE UNIVERSITY", "Washington", "Yes", "Current Student")
    assert f["sch0start"] == "09/01/2025" and "sch0end" not in f  # no future end date for the school he's at
    assert (f["sch1level"], f["sch1loc"], f["sch1school"], f["sch1other"], f["sch1state"], f["sch1student"],
            f["sch1grad"]) == ("Bachelor's Degree", "India", "Other", "Mock Institute of Technology", "Not Applicable",
                               "No", "Yes")
    assert (f["sch1start"], f["sch1end"]) == ("10/01/2021", "05/01/2025")
    assert not [r for r in result.results if not r.ok and "sch" in r.field], result.results


def test_entergy_s_school_rows_get_state_and_city(page: Any, tmp_path: Path) -> None:
    """Entergy (2026-12-22): each school row asks Country, State and City before School, and its India list names the
    school its own way with no Other; helper filled only the country, so the undergraduate school's row was left."""
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('account', '1'); "
                  "localStorage.setItem('entergy', '1'); }")
    said: list[str] = []
    ctx = flow(said, pdf, has_account=True)
    ctx.schools[0].location = "Seattle, WA"
    page.goto(POSTING)
    result = sf.run_flow(page, ctx)
    f = _recorded(page)["form"]
    assert (f["sch0loc"], f["sch0state"], f["sch0city"], f["sch0school"], f["sch0level"], f["sch0major"]) == (
        "United States", "Washington", "Seattle", "EXAMPLE UNIVERSITY", "Master's Degree", "Computer Science")
    assert (f["sch1loc"], f["sch1state"], f["sch1city"], f["sch1school"], f["sch1level"], f["sch1major"]) == (
        "India", "Outside the U.S.", "Mumbai", "MOCK INSTITUTE OF TECHNOLOGY - MUMBAI", "Bachelor's Degree",
        "Computer Engineering")  # the list's own wording of the school: it has no Other
    assert not [r for r in result.results if not r.ok and "sch" in r.field], result.results


def test_a_school_in_the_list_s_own_words_is_the_same_school() -> None:
    same = sf._school_words("University of Mumbai")
    assert sf._school_words("Mumbai University") == same == sf._school_words("UNIVERSITY OF MUMBAI - Mumbai")
    assert sf._school_words("University of Mumbai (UoM)") == same
    assert sf._school_words("SNDT Women's University, Mumbai") != same
    assert sf._school_words("Mumbai") != same and sf._school_words("University of Mumbai Law College") != same
    # Entergy's list spells it "Northeastern Univiversity" beside other Northeasterns (2026-12-22)
    ne = sf._school_words("Northeastern University")
    assert sf._school_words("Northeastern Univiversity") == ne == sf._school_words("Northeastern Univ")
    assert all(sf._school_words(o) != ne for o in ("Northeastern Illinois Univ", "Northeastern State University",
                                                   "Northeastern Technical College", "Arkansas Northeastern College"))


def test_armstrong_s_sections_get_their_rows_added(page: Any, tmp_path: Path) -> None:
    """Armstrong (2026-12-09): the sections read "Please provide the 3 most recent employers" and "Please provide your
    formal education", the resume upload added no rows, and helper found neither section: both schools were left
    as "no row for it" and the jobs were skipped without a word."""
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('account', '1'); "
                  "localStorage.setItem('armstrong', '1'); }")
    said: list[str] = []
    page.goto(POSTING)
    result = sf.run_flow(page, flow(said, pdf, has_account=True))
    f = _recorded(page)["form"]
    assert (f["job0co"], f["job0title"], f["job0loc"], f["job0from"]) == ("Example Corp", "Software Intern",
                                                                         "United States", "01/01/2024")
    assert (f["job1co"], f["job1title"], f["job1loc"]) == ("Mock Labs", "Data Intern", "India")
    assert (f["sch0level"], f["sch0school"], f["sch0status"]) == ("Masters", "EXAMPLE UNIVERSITY", "In Progress")
    assert (f["sch1level"], f["sch1school"], f["sch1other"]) == ("Bachelors", "Others", "Mock Institute of Technology")
    assert "no row for it" not in [r.detail for r in result.results]
    assert sf._row_section("Please provide your formal education") and sf._row_section("Work History")
    assert sf._row_section("What is your professional experience?")  # Amtrak, found in its saved page 2026-12-31
    assert not any(sf._row_section(s) for s in ("Functional Experience", "Management Experience",
                                                "Do you have any professional/work references?"))
    assert not any(sf._row_section(s) for s in ("Please indicate your current career interest", "Certifications/Licenses",
                                                "Please provide your geographic mobility", "Job-Specific Information"))


def test_teradyne_s_present_employer_and_country_in_job_rows(page: Any, tmp_path: Path) -> None:
    # Teradyne (2026-12-26): its rows say "Present Employer" (Current or Prior) and "Country"; helper left both empty
    # in the row it added, and SuccessFactors refused Apply
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('account', '1'); "
                  "localStorage.setItem('teradyne', '1'); }")
    said: list[str] = []
    page.goto(POSTING)
    sf.run_flow(page, flow(said, pdf, has_account=True))
    f = _recorded(page)["form"]
    assert (f["job0co"], f["job0cur"], f["job0loc"]) == ("Example Corp", "Prior", "United States")
    assert (f["job1co"], f["job1cur"], f["job1loc"]) == ("Mock Labs", "Prior", "India")


def test_fiery_s_academic_qualification_rows_and_their_confirmations(page: Any, tmp_path: Path) -> None:
    # Fiery (2026-12-31): "Academic qualification" wasn't known, so both schools were "no row for it", and each row's
    # required "I confirm that the details updated by me are accurate..." was left for him
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('account', '1'); localStorage.setItem('fiery', '1'); }")
    said: list[str] = []
    page.goto(POSTING)
    result = sf.run_flow(page, flow(said, pdf, has_account=True))
    f = _recorded(page)["form"]
    assert (f["job0co"], f["job0sure"], f["job0cur"], f["job1co"], f["job1sure"]) == ("Example Corp", "Yes", "No",
                                                                                      "Mock Labs", "Yes")
    assert (f["sch0school"], f["sch0level"], f["sch0sure"]) == ("Example University", "Master's Degree", "Yes")
    assert (f["sch1school"], f["sch1level"], f["sch1sure"]) == ("Mock Institute of Technology", "Bachelor's Degree", "Yes")
    assert "no row for it" not in [r.detail for r in result.results]


def test_a_form_without_a_school_section_leaves_no_school_unfinished(page: Any) -> None:
    # Quality AI (2026-12-30): its sections are My Documents, Profile Information and Job-Specific Information, and both
    # schools were reported as "couldn't finish", so helper left a finished draft at Apply
    from types import SimpleNamespace

    page.set_content("""<html><body><div id="d_topBar">My Documents</div><div id="p_topBar">Profile Information</div>
      <label for="1:_txtFld">* City</label><input id="1:_txtFld" value="Seattle">
      <div id="q_topBar">Job-Specific Information</div></body></html>""")
    school = SimpleNamespace(school="Example University", degree="Master of Science", field_of_study="Computer Science",
                             start=None, end=None, location="Seattle, WA")
    assert sf._fill_schools(page, SimpleNamespace(schools=[school])) == []


def test_westinghouse_s_previous_employment_and_education_rows(page: Any, tmp_path: Path) -> None:
    """Westinghouse (2026-12-09): "Previous Employment - List a minimum of 5 years beginning with the most recent." and
    "Education" weren't known as row sections, so the job rows' Start Date got his start date (May 2027), both school
    boxes got the master's school, and "Please sign with your full name (first name and last name...)" got his first
    name alone."""
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('account', '1'); "
                  "localStorage.setItem('westinghouse', '1'); }")
    said: list[str] = []
    page.goto(POSTING)
    ctx = flow(said, pdf, has_account=True)
    ctx.work.reverse()  # the resume's order: the most recent job goes in the first row all the same
    sf.run_flow(page, ctx)
    f = _recorded(page)["form"]
    assert (f["job0co"], f["job0title"], f["job0city"], f["job0from"], f["job0end"]) == (
        "Example Corp", "Software Intern", "Springfield", "01/01/2024", "04/01/2024")
    assert (f["job1co"], f["job1title"], f["job1city"], f["job1from"]) == ("Mock Labs", "Data Intern", "Mumbai",
                                                                          "05/01/2023")
    assert (f["sch0school"], f["sch1school"]) == ("Example University", "Mock Institute of Technology")
    assert f["sig"] == PROFILE.tier1.full_name
    assert sf._row_section("Previous Employment - List a minimum of 5 years beginning with the most recent.")
    assert sf._row_section("Education") and not sf._row_section("Education Level")


def test_an_account_he_creates_by_hand_is_noted(page: Any, tmp_path: Path) -> None:
    """Westinghouse (2026-12-09): helper's click on Create Account never landed, Vatsal clicked it, and the account
    wasn't noted, so the next window tried to create it again."""
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('stuck', '1'); }")
    said: list[str] = []
    noted: list[str] = []
    ctx = flow(said, pdf)
    ctx.wait_seconds = 5

    def say(message: str) -> None:
        said.append(message)
        if "Create Account button didn't respond" in message:  # Vatsal clicks it
            page.evaluate("() => { document.getElementById('cover').remove(); "
                          "document.getElementById('fbclc_createAccountButton').click(); }")

    ctx.say, ctx.on_account = say, noted.append
    page.goto(POSTING)
    result = sf.run_flow(page, ctx)
    assert noted == ["created"] and result.account == "created"
    assert _recorded(page)["passcode"] == "482913" and _recorded(page)["saved"] is True


def test_a_page_that_moves_but_still_shows_the_account_form_notes_no_account(page: Any, tmp_path: Path,
                                                                             monkeypatch: Any) -> None:
    """RWE (2026-12-28): its cookie box closing over the Quick Apply page counted as "the page moved" after helper
    asked him to create the account; an account that was never made got noted, and the next window's sign-in failed."""
    pdf = _files(tmp_path)
    said: list[str] = []
    noted: list[str] = []
    ctx = flow(said, pdf)
    ctx.on_account = noted.append
    monkeypatch.setattr(sf, "_hand_over", lambda page, ctx, message: "moved")
    page.set_content("<input id='fbclc_userName'><button id='fbqa_apply'>Apply</button>")
    out = sf.FlowResult(start_url="x")
    assert sf._his_create(page, ctx, out, "click Create Account in the window.")
    assert noted == [] and out.account != "created"
    # he created it: the application page shows instead of the form
    page.set_content("<h2>My Documents</h2><p>Upload a Resume</p>")
    out = sf.FlowResult(start_url="x")
    assert sf._his_create(page, ctx, out, "click Create Account in the window.")
    assert noted == ["created"] and out.account == "created"


def test_an_account_that_already_exists_is_signed_in_to(page: Any, tmp_path: Path) -> None:
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('exists', '1'); }")
    said: list[str] = []
    page.goto(POSTING)
    result = sf.run_flow(page, flow(said, pdf))
    rec = _recorded(page)
    assert "create" in rec and rec["signin"]["email"] == "alex@mockmail.test"
    assert result.account == "signed in"


def test_an_already_exists_page_after_create_account_is_signed_in_to(page: Any, tmp_path: Path) -> None:
    # Seagate (2026-12-21): Create Account led to its own "Account Already Exists" page with a Sign In button; helper
    # noted an account it hadn't made and stopped there
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('existsPage', '1'); }")
    said: list[str] = []
    noted: list[str] = []
    ctx = flow(said, pdf)
    ctx.on_account = noted.append
    page.goto(POSTING)
    result = sf.run_flow(page, ctx)
    rec = _recorded(page)
    assert "create" in rec and rec["signin"]["email"] == "alex@mockmail.test"
    assert "reset" not in rec
    assert result.account == "signed in" and "created" not in noted
    assert not any("doesn't recognise" in s for s in said), said


def test_a_sign_in_that_lands_on_the_profile_goes_back_to_the_posting(page: Any, tmp_path: Path) -> None:
    # Teradyne (2026-12-26): after Vatsal signed in, SuccessFactors showed "Career Opportunities: My Profile" and helper
    # waited there ("doesn't recognise this SuccessFactors page") instead of opening the posting's Apply again
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('account', '1'); "
                  "localStorage.setItem('profileAfter', '1'); }")
    said: list[str] = []
    page.goto(POSTING)
    sf.run_flow(page, flow(said, pdf, has_account=True))
    rec = _recorded(page)
    assert rec["signin"]["email"] == "alex@mockmail.test"
    assert any("candidate profile" in s for s in said), said
    assert not any("doesn't recognise" in s for s in said), said
    assert rec["resume"] == "AlexExample_Resume.pdf" and rec["saved"] is True


def _at_a_saved_draft(page: Any, tmp_path: Path, how: str) -> tuple[dict[str, Any], list[str]]:
    page.goto(SF_HOME)
    page.evaluate("how => { localStorage.clear(); localStorage.setItem('account', '1'); "
                  "localStorage.setItem('savedDraft', how); }", how)
    said: list[str] = []
    page.goto(POSTING)
    sf.run_flow(page, flow(said, _files(tmp_path), has_account=True))
    return _recorded(page), said


@pytest.mark.parametrize("how", ["open", "apply"])
def test_the_draft_an_earlier_window_saved_is_gone_on_with(page: Any, tmp_path: Path, how: str) -> None:
    # BMW (2027-01-01): after his sign-in a "Saved Applications" box covered the posting's Apply, and helper left it to
    # him. Its Start Over deletes the draft, so only Continue is ever clicked; it can also come up after Apply
    rec, said = _at_a_saved_draft(page, tmp_path, how)
    assert rec["savedDraft"] == ["Continue"], said
    assert not any("covers its Apply button" in s or "asks what to do" in s for s in said), said
    assert rec["resume"] == "AlexExample_Resume.pdf" and rec["saved"] is True


def test_a_saved_draft_box_that_leads_nowhere_is_left_to_vatsal(page: Any, tmp_path: Path, monkeypatch: Any) -> None:
    moved = sf._moved
    monkeypatch.setattr(sf, "_moved", lambda page, before: moved(page, before, 2))
    rec, said = _at_a_saved_draft(page, tmp_path, "stuck")
    assert rec["savedDraft"] == ["Continue"] and "saved" not in rec  # clicked once, never Start Over
    assert any("Click Continue" in s and "Start Over would delete the draft" in s for s in said), said


def test_a_wrong_passcode_is_left_to_vatsal(page: Any, tmp_path: Path) -> None:
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => localStorage.clear()")
    said: list[str] = []
    page.goto(POSTING)
    sf.run_flow(page, flow(said, pdf, code="111111"))
    assert _recorded(page)["passcode"] == "111111"
    assert any(s.startswith("Paused for you") and "passcode" in s for s in said), said


def test_the_login_goes_only_into_successfactors_own_pages(page: Any) -> None:
    page.goto(POSTING)
    page.evaluate("() => { const i = document.createElement('input'); i.id = 'username'; document.body.append(i); }")
    assert sf._type_secret(page, "#username", "secret") is False
    assert page.input_value("#username") == ""


def test_a_company_page_that_applies_on_successfactors_becomes_a_successfactors_run(monkeypatch: Any) -> None:
    from helper import apply
    from helper.adapters import generic

    page = "https://careers.mockco.example/site/job/Software-Intern/123/"  # no Simplify tag: read by the generic adapter
    monkeypatch.setattr(generic, "fetch_job", lambda url, session=None: Job(
        company="Mockco", role_title="Software Engineering Intern", description_text="x", source="page",
        fetched_at="now", url=url, ats="generic", apply_url="https://career8.successfactors.com/career?company=mockco"))
    job = apply.fetch_job(page)
    assert job.ats == "successfactors" and job.url == page
    assert generic._applies_elsewhere("https://career8.successfactors.com/career?company=mockco")


def test_the_career_site_builders_own_apply_link_is_successfactors(monkeypatch: Any) -> None:
    # Corning (2026-12-18): an untagged link whose Apply is /talentcommunity/apply/<id>/ on the company's own host, the
    # account page whose "how often to receive an alert" box was read as the application form
    from helper import apply
    from helper.adapters import generic

    page = "https://jobs.rmkmock.example/job/Fairport-Software-Engineering-Intern-NY-14450/1459988900"
    rmk = "https://jobs.rmkmock.example/talentcommunity/apply/1459988900/?locale=en_US"
    assert sf.is_rmk_apply(rmk) and not sf.is_rmk_apply(page) and not sf.is_rmk_apply("")
    assert sf.parse_ref(rmk) == sf.SFRef("jobs.rmkmock.example", "") and sf.parse_ref(page) is None
    assert sf.parse_ref(rmk).account_key == "successfactors:jobs.rmkmock.example"
    assert adapter_for(rmk) is sf and generic._applies_elsewhere(rmk) and not generic._applies_elsewhere(page)
    monkeypatch.setattr(generic, "fetch_job", lambda url, session=None: Job(
        company="Rmkmock", role_title="Software Engineering Intern", description_text="x", source="page",
        fetched_at="now", url=url, ats="generic", apply_url=rmk))
    job = apply.fetch_job(page)
    assert job.ats == "successfactors" and job.url == page and apply._sf_account_key(job) == sf.parse_ref(rmk).account_key


def test_the_application_page_is_never_a_confirmation(page: Any) -> None:
    # Hyundai (2026-12-04): the page's intro says "if you have applied to a specific opening", and the unsent form was
    # logged as applied
    page.goto("https://career8.successfactors.com/portalcareer?_s.crb=abc")
    page.wait_for_timeout(300)
    assert "if you have applied" in page.inner_text("body")
    assert sf.is_confirmation(page) is False
    page.goto("https://career8.successfactors.com/portalcareer?applied=1")
    assert sf.is_confirmation(page) is True


def test_the_postings_own_apply_button_beats_a_menu_link_to_the_job_search(page: Any) -> None:  # SPX, 2026-12-26
    page.set_content("<header><a href='https://careers.example.test/search/?createNewAlert=false&q=' title='Apply Now' "
                     "target='_blank'>Apply Now</a></header><h1>Software Engineering Intern</h1>"
                     "<a class='btn apply dialogApplyBtn' href='/talentcommunity/apply/1448606800/?locale=en_US'>"
                     "Apply now &raquo;</a>")
    assert "talentcommunity/apply" in sf._apply_link(page).get_attribute("href")
    page.set_content("<header><a href='/search/'>Apply Now</a></header><button>Apply</button>")
    assert sf._apply_link(page).inner_text() == "Apply"  # a menu link to the search is never the Apply button


def test_a_cookiebot_dialog_over_the_posting_s_apply_is_declined(page: Any) -> None:  # ENGIE, 2026-12-27
    """Cookiebot's consent dialog lay over the posting's Apply with "Necessary only", "Allow selection" and "Allow all
    cookies"; helper knew none of them and handed the window over ("something on the page covers its Apply")."""
    page.set_content("""<h1>Data Intern</h1><a class='btn apply dialogApplyBtn' href='#applied'
      onclick="window.applied = true; return false">Apply now</a>
      <div id="CybotCookiebotDialog" role="dialog" aria-modal="true" style="position:fixed;inset:0;background:#fff;z-index:9">
        <h2>This website uses cookies</h2><p>We use cookies to personalise content and ads.</p>
        <button id="CybotCookiebotDialogBodyButtonDecline" onclick="window.cookies='necessary'; this.parentNode.remove()">Necessary only</button>
        <button onclick="window.cookies='selection'; this.parentNode.remove()">Allow selection</button>
        <button onclick="window.cookies='all'; this.parentNode.remove()">Allow all cookies</button></div>""")
    sf._close_popups(page)
    assert page.evaluate("() => window.cookies") == "necessary"
    sf._apply_link(page).click(timeout=3000)
    assert page.evaluate("() => window.applied") is True


def test_a_usercentrics_banner_in_a_shadow_root_is_denied(page: Any) -> None:  # RWE, 2026-12-28
    """Usercentrics draws "Welcome to RWE" with "Save Settings", "Deny" and "Accept All" inside a shadow root; the page
    script couldn't see it, and it lay over the documents, the privacy box and the EEO dropdowns of RWE's Quick Apply."""
    page.set_content("""<h1>AI Engineer Intern</h1><div id="usercentrics-root"></div><script>
      const root = document.getElementById('usercentrics-root').attachShadow({mode: 'open'});
      root.innerHTML = '<div role="dialog" style="position:fixed;inset:0;background:#123;z-index:9"><h2>Welcome to RWE</h2>' +
        '<p>Select which cookies and pixels we are allowed to use.</p>' +
        '<button onclick="window.cookies=\\'settings\\'">Save Settings</button>' +
        '<button data-testid="uc-deny-all-button" onclick="window.cookies=\\'denied\\'; this.parentNode.remove()">Deny</button>' +
        '<button onclick="window.cookies=\\'all\\'">Accept All</button></div>';
    </script>""")
    sf._close_popups(page)
    assert page.evaluate("() => window.cookies") == "denied"


def test_a_usercentrics_banner_that_loads_late_is_waited_for(page: Any) -> None:  # RWE, 2026-12-28
    """On RWE's Quick Apply page the box was still empty when helper looked, then covered the documents."""
    page.set_content("""<div id="usercentrics-root"></div><script>
      const root = document.getElementById('usercentrics-root').attachShadow({mode: 'open'});
      setTimeout(() => { root.innerHTML = '<div role="dialog" style="position:fixed;inset:0;z-index:9">' +
        '<button data-testid="uc-deny-all-button" onclick="window.cookies=\\'denied\\'; this.parentNode.remove()">Deny</button>' +
        '<button onclick="window.cookies=\\'all\\'">Accept All</button></div>'; }, 1200);
    </script>""")
    assert generic.decline_cookies(page)
    assert page.evaluate("() => window.cookies") == "denied"


def test_usercentrics_is_denied_through_its_own_api(page: Any) -> None:  # RWE, 2026-12-28
    """helper's clicks couldn't close the box on RWE's Quick Apply page; Usercentrics' UC_UI.denyAllConsents is its
    Deny. Only while it still asks for consent: an answered one is left alone."""
    page.set_content("""<script>
      window.calls = [];
      window.UC_UI = {required: true, isConsentRequired() { return this.required; },
                      denyAllConsents() { calls.push('deny'); this.required = false; return Promise.resolve(); },
                      closeCMP() { calls.push('close'); return Promise.resolve(); }};
    </script>""")
    assert generic.decline_cookies(page)
    assert page.evaluate("() => window.calls") == ["deny", "close"]
    assert not generic.decline_cookies(page)  # answered: nothing more to decline
    assert page.evaluate("() => window.calls") == ["deny", "close"]


def test_uk_english_cv_box_and_take_note_of_privacy(page: Any, tmp_path: Path) -> None:  # RWE, 2026-12-28
    """RWE's Quick Apply is in UK English: "Upload a CV" for the resume and a data protection statement whose button
    says "Take note of"; helper looked for "Upload a Resume" and "Accept", and left both undone three times."""
    pdf = _files(tmp_path)
    page.set_content("""<div class="attachWrapper"><div><span id="70:_ariaAttachLabel">Upload a CV Required</span>
        <div id="70:_attachLabel"><span id="cvname">Upload a CV</span></div>
        <div class="attachActions"><span role="button" id="70:_attachIcon" class="addAttachments"
          onclick="const i = document.createElement('input'); i.type = 'file';
                   i.onchange = () => { document.getElementById('cvname').textContent = i.files[0].name; };
                   document.body.appendChild(i);">+</span></div></div></div>
      <a id="dataPrivacyId" role="button" onclick="document.getElementById('dlg').style.display = 'block'">Take note of</a>
      <div id="dlg" style="display:none"><p>Data protection information</p>
        <button onclick="document.getElementById('dataPrivacyId').textContent = 'Taken note of';
                         this.parentNode.style.display = 'none'">Take note of</button></div>""")
    assert sf._upload(page, "Resume/CV", pdf) is True
    assert sf._accept_privacy(page) is True
    assert page.inner_text("#dataPrivacyId") == "Taken note of"
    assert sf._accept_privacy(page) is True  # already taken note of: nothing to click


def test_the_letter_is_attached_once_a_layer_over_it_clears(page: Any, tmp_path: Path) -> None:  # 2026-12-28
    """Wagner, Knights of Columbus, Gallo and Ingersoll Rand: the letter's attach click timed out right after the resume
    went up, and the letter stayed off; a refill attached it. helper now waits and clicks once more."""
    pdf = _files(tmp_path)
    letter = pdf.with_name(pdf.name.replace("_Resume", "_CoverLetter"))
    page.set_content("""<div><span id="72:_ariaAttachLabel">Attach a Cover Letter</span>
        <div id="72:_attachLabel"><span id="clname">Attach a Cover Letter</span></div>
        <div class="attachActions"><span role="button" id="72:_attachIcon"
          onclick="const i = document.createElement('input'); i.type = 'file';
                   i.onchange = () => { document.getElementById('clname').textContent = i.files[0].name; };
                   document.body.appendChild(i);">+</span></div></div>
      <div id="layer" style="position:fixed;inset:0;background:rgba(0,0,0,.3);z-index:9"></div>
      <script>setTimeout(() => document.getElementById('layer').remove(), 6000)</script>""")
    assert sf._upload(page, "Cover Letter", letter) is True


def test_the_letter_is_attached_after_the_form_redraws_its_button(page: Any, tmp_path: Path) -> None:  # Fiery, 2026-12-31
    """The form redraws while SuccessFactors reads the resume, so the button helper marked for its click is gone, and the
    second click waited for it in vain. It's found again before every try."""
    pdf = _files(tmp_path)
    letter = pdf.with_name(pdf.name.replace("_Resume", "_CoverLetter"))
    page.set_content("""<div id="area"><div><span id="72:_ariaAttachLabel">Attach a Cover Letter</span>
        <div id="72:_attachLabel"><span id="clname">Attach a Cover Letter</span></div>
        <div class="attachActions"><span role="button" id="72:_attachIcon"
          onclick="const i = document.createElement('input'); i.type = 'file';
                   i.onchange = () => { document.getElementById('clname').textContent = i.files[0].name; };
                   document.body.appendChild(i);">+</span></div></div></div>
      <div id="layer" style="position:fixed;inset:0;background:rgba(0,0,0,.3);z-index:9"></div>
      <script>const drawn = document.getElementById('area').innerHTML;
        setTimeout(() => { document.getElementById('area').innerHTML = drawn; document.getElementById('layer').remove(); }, 6000)</script>""")
    assert sf._upload(page, "Cover Letter", letter) is True


def test_deny_in_a_cookie_box_counts_as_declining(page: Any) -> None:  # RWE, 2026-12-28
    page.set_content("""<div class="cookie-consent" style="position:fixed;bottom:0">We use cookies on this site.
      <button onclick="window.cookies='all'">Accept All</button>
      <button onclick="window.cookies='denied'; this.parentNode.remove()">Deny</button></div>
      <button onclick="window.other=true">Deny</button>""")
    assert generic.decline_cookies(page)
    assert page.evaluate("() => window.cookies") == "denied"
    assert page.evaluate("() => window.other") is None  # a Deny outside a box about cookies is left alone


def test_the_answer_size_written_beside_a_question_is_its_limit(page: Any) -> None:  # ENGIE, 2026-12-27
    """SuccessFactors writes a written answer's size beside the question, with no maxlength on the box, and refuses
    Apply over it: "No" in a box that takes 1 character came back as 'Please enter an answer that is "1" characters or
    less', the uploads cleared and nothing sent."""
    def question(n: int, label: str, size: int) -> str:
        return (f"<li class='clear_all' id='li_{n}'><div style='width:95%'><span id='fieldLabel_{n}' "
                f"class='questionFieldLabel'><span class='required'>*</span>{label}</span>"
                f"<div class='checkbox_column_wrapper'><span id='questionAnswerSize' class='questionAnswerMsg'>"
                f"Answer size should be {size} characters or less.</span>"
                f"<span role='alert' class='questionAnswerNoneErrMsg' style='display:none'>You have exceeded the "
                f"maximum characters allowed for this answer text.</span>"
                f"<textarea name='fbjq_question_{n}' aria-labelledby='fieldLabel_{n}'></textarea></div></div></li>")
    page.set_content("<ol>" + question(0, "Will you now or in the future require employer sponsorship?", 1)
                     + question(1, "What are your compensation expectations for this opportunity?", 200) + "</ol>")
    questions, _, _ = sf._questions(page)
    assert [(q.type, q.max_length) for q in questions] == [("textarea", 1), ("textarea", 200)]


def test_plain_radio_inputs_in_a_radiogroup_are_read_and_chosen(page: Any) -> None:  # ENGIE, 2026-12-27
    """ENGIE's Quick Apply draws its Yes/No questions as plain radio inputs in a <fieldset role=radiogroup> with an
    sr-only legend; helper looked only for role=radio, so both stayed empty and Apply was refused."""
    def question(n: int, label: str) -> str:
        radios = "".join(f"<div class='checkbox_column'><input type='radio' data-sf-fd-name='radio' "
                         f"id='fbjq_question_{n}_{o}' name='fbjq_question_{n}' value='{i}'><label "
                         f"id='fbjq_question_{n}_{i}_label' for='fbjq_question_{n}_{o}'> {o} </label></div>"
                         for i, o in enumerate(("Yes", "No")))
        return (f"<li class='clear_all' id='li_{n}'><div><span id='fieldLabel_{n}' class='questionFieldLabel'>"
                f"<span class='required'>*</span>{label}</span><div class='checkbox_column_wrapper'>"
                f"<fieldset role='radiogroup' aria-required='true'><legend class='sr-only' style='position:absolute;"
                f"width:1px;height:1px;overflow:hidden'>{label}</legend>{radios}</fieldset></div></div></li>")
    page.set_content("<ol>" + question(0, "Are you willing to work at the required location?")
                     + question(1, "Will you now or in the future require sponsorship for employment visa status?")
                     + "</ol>")
    questions, fields, _ = sf._questions(page)
    assert [(q.label, q.type, q.options, q.required) for q in questions] == [
        ("Are you willing to work at the required location?", "radio", ["Yes", "No"], True),
        ("Will you now or in the future require sponsorship for employment visa status?", "radio", ["Yes", "No"], True)]
    assert sf._choose_radio(page, questions[1].field_name[3:], "No")
    assert page.evaluate("() => document.getElementById('fbjq_question_1_No').checked") is True


def _grainger_at_apply(page: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str) -> tuple[list[str], list[int]]:
    """Grainger's layout has nothing missing, so only the save decides whether helper clicks Apply."""
    monkeypatch.setattr(sf, "_SAVE_SECONDS", 2.0)
    monkeypatch.setattr(sf, "DEBUG_DIR", tmp_path)
    page.goto(SF_HOME)
    page.evaluate("flag => { localStorage.clear(); for (const k of ['account', 'grainger', flag]) "
                  "localStorage.setItem(k, '1'); }", flag)
    said: list[str] = []
    page.goto(POSTING)
    ctx = flow(said, _files(tmp_path), has_account=True, eeo=True)
    clicks: list[int] = []
    ctx.submit, ctx.on_submit_click = True, lambda: clicks.append(1)
    sf.run_flow(page, ctx)
    return said, clicks


def test_a_refused_save_stops_at_apply_with_the_page_s_words(page: Any, tmp_path: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """BMW, 2027-01-01: everything was filled, the save wasn't confirmed, and the stop message gave no reason."""
    said, clicks = _grainger_at_apply(page, tmp_path, monkeypatch, "saveRefused")
    stop = next(s for s in said if "click 'Apply' yourself" in s)
    assert "couldn't confirm that the draft was saved; the page shows: Expected Salary: enter a number." in stop
    rec = _recorded(page)
    assert clicks == [] and not rec.get("applied") and rec["saveClicks"] == 1
    assert (tmp_path / "sf_page_not_saved.html").is_file()


def test_a_save_click_the_page_lost_is_made_once_more(page: Any, tmp_path: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    said, clicks = _grainger_at_apply(page, tmp_path, monkeypatch, "saveLost")
    rec = _recorded(page)
    assert rec["saveClicks"] == 2 and rec["saved"] is True
    assert clicks == [1] and rec.get("applied") is True  # one Apply, as ever (rule 10)
    assert any("The draft is saved and nothing is missing" in s for s in said)


@pytest.mark.parametrize("number, holds, saved", [("80000", "80000", True), ("", "Negotiable", False)])
def test_a_salary_box_that_takes_only_a_number_gets_his_number(page: Any, tmp_path: Path, number: str, holds: str,
                                                               saved: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """BMW, 2027-01-01: "Expected Salary (Gross)" refused "Negotiable" with "Invalid number." once the draft was saved, so the
    save failed and he had to mend it. With no number in the profile the required box stays his, and the stop says why."""
    monkeypatch.setattr(sf, "_SAVE_SECONDS", 2.0)
    monkeypatch.setattr(sf, "DEBUG_DIR", tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); for (const k of ['account', 'numbersOnly']) localStorage.setItem(k, '1'); }")
    said: list[str] = []
    page.goto(POSTING)
    result = sf.run_flow(page, flow(said, _files(tmp_path), has_account=True, salary_number=number))
    typed = page.evaluate("() => JSON.parse(localStorage.getItem('form') || '{}').salary")
    assert typed == holds and bool(_recorded(page).get("saved")) is saved
    assert [a.value for a in result.answers if "base salary" in a.label] == [holds]
    stop = next(s for s in said if "click 'Apply' yourself" in s)
    assert ("The draft is saved." in stop) is saved and ("Invalid number." in stop) is not saved


def test_an_optional_box_that_takes_only_a_number_is_emptied_without_one(page: Any) -> None:
    def box(name: str, says: str) -> str:
        return (f"<div class='RCMFormField'><label for='{name}_txtFld'>{name}</label><input type='text' id='{name}_txtFld' "
                f"name='{name}' value='Negotiable'><div role='alert' class='rcmValidationMsgArea'>{says}</div></div>")
    page.set_content(f"<div>{box('pay', 'Invalid number.')}{box('city', 'Enter a city.')}</div>")
    questions, fields, _ = sf._questions(page)
    answers = [PlannedAnswer(field=q.field_name, label=q.label, type="text", required=False, value="Negotiable",
                             kind="auto", source="profile") for q in questions]
    asked: list[Any] = []
    ctx = SimpleNamespace(plan=lambda qs: asked.extend(qs) or [])  # the rules have no number for it
    done = sf._retype_numbers(page, answers, fields, ctx)
    assert [(r.label, r.ok, r.value) for r in done] == [("pay", True, None)]
    assert [(q.label, q.type) for q in asked] == [("pay", "number")]  # only the box whose message asks for a number
    assert [page.locator(f"#{n}_txtFld").input_value() for n in ("pay", "city")] == ["", "Negotiable"]
    assert [a.value for a in answers] == [None, "Negotiable"]


def test_his_own_answers_in_the_window_are_remembered_once_it_s_sent(page: Any, tmp_path: Path, monkeypatch: Any) -> None:
    """BMW's four co-op forms asked the same two questions (2027-01-01): helper left them to him in every window."""
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('account', '1'); }")
    said: list[str] = []
    ctx = flow(said, _files(tmp_path), has_account=True)
    ctx.wait_seconds = 20
    plan, kept = ctx.plan, []

    def left_to_him(questions: list[Any]) -> list[Any]:
        answers = plan(questions)
        for a in answers:
            if "sponsorship" in a.label:
                assert a.options == ["Yes", "No"]
                a.kind, a.value, a.note = "unknown", None, "his"
        return answers

    def he_answers_and_applies(page: Any, ctx: Any, look: Any) -> str:
        page.evaluate("""() => { const pick = (word, after) => setTimeout(() => {
            const group = [...document.querySelectorAll('[role=radiogroup]')].find(g => /sponsorship/.test(g.parentElement.innerText));
            [...group.querySelectorAll('label')].find(l => l.textContent === word).parentElement.click(); }, after);
          pick('Yes', 200); pick('No', 2500);  // he changes his mind
          setTimeout(() => document.querySelector('[id$="_submitBtn"]').click(), 5000); }""")
        return wait(page, ctx, look)

    wait = sf._wait_at_apply
    monkeypatch.setattr(sf, "_wait_at_apply", he_answers_and_applies)
    ctx.plan, ctx.his_answers = left_to_him, kept.extend
    page.goto("https://career8.successfactors.com/portalcareer?company=mockco")
    sf.run_flow(page, ctx)
    assert _recorded(page)["applied"] is True
    assert page.evaluate("() => JSON.parse(localStorage.getItem('form')).sponsor") == "No"
    assert [(a.value, a.source, a.status) for a in kept] == [("No", "Vatsal, in the window", "approved")]


def test_a_form_s_own_default_isn_t_his_answer(monkeypatch: Any) -> None:
    his = [PlannedAnswer(field=f"sf:{k}", label=k, type="select", options=["USD", "EUR"], required=False, kind="skip")
           for k in ("lbl:currency", "lbl:paid in")]
    shown = {"lbl:currency": {"value": "USD"}, "lbl:paid in": {"value": ""}}
    monkeypatch.setattr(sf, "_current_fields", lambda page: shown)
    held = {"sf:lbl:currency": "USD", "sf:lbl:paid in": ""}
    sf._his_picks(None, his, held)
    assert [a.value for a in his] == [None, None]
    shown["lbl:currency"], shown["lbl:paid in"] = {"value": "EUR"}, {"value": "EUR"}
    sf._his_picks(None, his, held)
    assert [a.value for a in his] == ["EUR", "EUR"]
    shown["lbl:currency"] = {"value": "USD"}  # back to what the form had
    sf._his_picks(None, his, held)
    shown.clear()  # the thank-you page has no boxes
    sf._his_picks(None, his, held)
    assert [a.value for a in his] == [None, "EUR"]


def test_a_refused_apply_is_reported_with_the_page_s_words(page: Any) -> None:  # ENGIE, 2026-12-27
    page.set_content("<div class='globalMessage error' role='alert'>Please enter an answer that is 1 characters or "
                     "less.</div><button id='fbqa_apply'>Apply</button>")
    assert sf._refusal(page, seconds=2) == ["Please enter an answer that is 1 characters or less."]
    page.set_content("<h1>Thank you for applying!</h1>")
    assert sf._refusal(page, seconds=2) == []


def test_status_lines_after_apply_are_no_refusal(page: Any) -> None:  # L3Harris, 2026-12-29
    page.set_content("<div class='globalMessage' role='alert'>The draft application was saved successfully.</div>"
                     "<div role='alert'>Loading...</div><button id='fbqa_apply'>Apply</button>")
    assert sf._refusal(page, seconds=2) == []
    # still loading: an error under it isn't the page's answer yet
    page.set_content("<div role='alert'>Loading...</div><div class='globalMessage error' role='alert'>Please answer "
                     "all required questions.</div><button id='fbqa_apply'>Apply</button>")
    assert sf._refusal(page, seconds=2) == []
    page.set_content("<div class='globalMessage' role='alert'>The draft application was saved successfully.</div>"
                     "<div class='globalMessage error' role='alert'>Please answer all required questions.</div>"
                     "<button id='fbqa_apply'>Apply</button>")
    assert sf._refusal(page, seconds=2) == ["Please answer all required questions."]


def test_a_generic_label_takes_the_question_in_the_heading_row_above(page: Any) -> None:  # Hubbell, 2026-12-26
    def row(qid: str, question: str) -> str:
        return (f"<tr><th>&nbsp;</th><td><div role='heading' aria-level='2'>{question}</div></td></tr>"
                f"<tr><th><label for='tor__{qid}'>Please select one of the options<span class='required'>*</span>"
                f"</label></th><td><input aria-label='Please select one of the options' role='combobox' "
                f"aria-required='true' id='{qid}_input'><button id='{qid}_selectButton'>v</button></td></tr>")
    page.set_content("<table>" + row("q1", "Are you legally authorized to work in United States?")
                     + "<tr><th><label for='sal'>What are your salary requirements?</label></th><td><input id='sal_input'>"
                     "<button id='sal_selectButton'>v</button></td></tr>"
                     "<tr><th><label for='tor__q2'>Please select one of the options</label></th><td>"
                     "<input aria-label='Please select one of the options' id='q2_input'><button id='q2_selectButton'>v"
                     "</button></td></tr>" + row("q3", "Are you related to anyone that works for Hubbell?") + "</table>")
    labels = [f["label"] for f in sf._read(page)["fields"]]
    assert labels[0] == "Are you legally authorized to work in United States?"
    assert labels[2] == "Please select one of the options"  # the row above is another question's box: no guess
    assert labels[3] == "Are you related to anyone that works for Hubbell?"


def test_documents_already_attached_are_not_uploaded_again(page: Any) -> None:
    # Armstrong (2026-12-07): its boxes say "Resume" and "Cover letter", and the attached resume read as missing
    def docs(resume: str, letter: str) -> dict[str, bool]:
        page.set_content(
            "<h2>My Documents</h2><div>Accepted file types: DOCX, PDF (not accepted for resume or cover letters)</div>"
            f"<label>* Resume</label><div>{resume}</div><label>Cover letter</label><div>{letter}</div>"
            "<div>Please attach any past performance appraisals</div><h2>Profile Information</h2>")
        return dict(page.evaluate(sf._UPLOADED_JS))

    attached = docs("Download document Example_Resume.pdf (12/08/2026) Edit document Example_Resume.pdf",
                    "Download document Example_CoverLetter.pdf Delete document Example_CoverLetter.pdf")
    assert attached == {"resume": True, "cover": True}
    assert docs("Upload a Resume", "Attach a Cover Letter") == {"resume": False, "cover": False}
    assert docs("Example_Resume.pdf (12/08/2026)", "Attach a Cover Letter") == {"resume": True, "cover": False}


def test_a_password_rule_asking_for_more_characters_takes_the_long_password() -> None:  # NetJets, 2026-12-14
    from helper.adapters.workday import Credentials as LongCredentials

    noted: list[bool] = []
    creds = LongCredentials("alex@mockmail.test", "short-pw-11", long_password="a-longer-password-16",
                            note_long=lambda: noted.append(True))
    rules = ("Password must be at least 13 characters long. Password must not be longer than 25 characters. "
             "Password must contain at least one upper case and one lower case letter.")
    assert sf._password_for(creds, rules) == ("a-longer-password-16", True)
    assert sf._password_for(creds, "Password must be at least 8 characters long.") == ("short-pw-11", False)
    assert sf._password_for(creds, "Password must not be longer than 10 characters.") == ("short-pw-11", False)
    assert sf._password_for(creds, "Password must be at least 13 characters. Password must not be longer than 15 "
                                   "characters.") == ("short-pw-11", False)  # the long one doesn't fit either
    creds.uses_long = True  # an account made with the long one signs in with it
    assert sf._password_for(creds) == ("a-longer-password-16", True)
    assert sf._password_for(LOGIN, rules) == (LOGIN.password, False)  # no long password to offer


def test_a_create_form_that_requires_a_phone_gets_the_us_code_and_number(page: Any) -> None:  # NetJets, 2026-12-14
    page.set_content("<form><label>Country/Region Code: *</label><select id='fbclc_ituCode'><option>- Select -</option>"
                     "<option>United Kingdom (+44)</option><option>United States (+1)</option>"
                     "<option>Uruguay (+598)</option></select><label>Phone Number: *</label>"
                     "<input id='fbclc_phoneNumber'></form>")
    sf._fill_phone(page, "+1 206-555-0100")
    assert page.eval_on_selector("#fbclc_ituCode", "s => s.options[s.selectedIndex].text") == "United States (+1)"
    assert page.input_value("#fbclc_phoneNumber") == "2065550100"
    page.set_content("<select id='fbclc_ituCode'><option>- Select -</option><option>United States (+1)</option>"
                     "</select><input id='fbclc_phoneNumber'>")
    sf._fill_phone(page, "+44 20 7946 0000")  # not a US number: left for him
    assert page.input_value("#fbclc_phoneNumber") == ""


def test_an_apply_button_that_opens_a_menu_takes_its_apply_now_option(page: Any, tmp_path: Path) -> None:
    # Capgemini's "Apply now" opens a menu: "Apply Now", or "Start applying with LinkedIn" (2026-12-14)
    body = ("<body><h1>Junior Engineer</h1><div class='btn-group'><button class='dropdown-toggle' onclick=\""
            "document.getElementById('m').style.display='block'\">Apply now</button><ul id='m' style='display:none'>"
            "<li><a role='menuitem' href='#' id='applyOption-top-manual' onclick=\"location.href="
            "'https://career8.successfactors.com/career?company=capmock'; return false;\">Apply Now</a></li>"
            "<li><a role='menuitem' href='#' id='applyOption-top-linkedin' onclick=\"document.title='linkedin'; "
            "return false;\">Start applying with LinkedIn</a></li></ul></div></body>")
    page.route("https://careers.capmock.example/**", lambda route: route.fulfill(status=200, content_type="text/html",
                                                                                body=body))
    page.goto("https://careers.capmock.example/job/New-York-Junior-Engineer/1466/?ats=successfactors")
    said: list[str] = []
    assert sf._posting(page, flow(said, _files(tmp_path))) is True
    assert page.url.startswith("https://career8.successfactors.com/career?company=capmock")
    assert not said


def test_the_career_sites_own_apply_button_is_clicked_whatever_it_says(page: Any, tmp_path: Path) -> None:
    # Arthrex's Apply button reads "I'm Interested" and helper didn't recognise the posting page (2026-12-16)
    body = ("<body><h1>3D Application Developer Intern</h1><a class='btn btn-primary apply dialogApplyBtn' "
            "id='apply-button-1' href='https://career4.successfactors.com/career?company=arthmock'>I'm Interested"
            "</a></body>")
    page.route("https://careers.arthmock.example/**", lambda route: route.fulfill(status=200, content_type="text/html",
                                                                                 body=body))
    page.goto("https://careers.arthmock.example/NorthAmerica/job/Naples-Intern-FL-34108/1373/?ats=successfactors")
    assert sf._stage(page) == "posting"
    said: list[str] = []
    assert sf._posting(page, flow(said, _files(tmp_path))) is True
    assert page.url.startswith("https://career4.successfactors.com/career?company=arthmock")


def test_a_site_survey_over_the_posting_is_dismissed_before_apply(page: Any, tmp_path: Path) -> None:
    # Skyworks (2026-12-17): a Bowen Craggs survey pops up at random after the page loads; its #JSOverlay took the
    # Apply click and the refill stopped with a timeout. helper says "No" to the survey and clicks Apply again.
    body = ("<body><h1>AI Engineering Summer/Fall Co-Op</h1><a class='btn apply dialogApplyBtn' id='apply' "
            "href='https://career4.successfactors.com/career?company=skymock'>Apply now</a><script>"
            "setTimeout(() => { const o = document.createElement('div'); o.id = 'JSOverlay';"
            " o.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;z-index:999';"
            " const q = document.createElement('div'); q.id = 'JSQuestion';"
            " q.style.cssText = 'position:fixed;top:40%;left:40%;z-index:1000;background:#fff';"
            " q.innerHTML = '<p>Would you take a short survey?</p><a class=\"survey-no\" href=\"#\">No thanks</a>"
            "<a class=\"survey-yes\" href=\"#\">Yes</a>';"
            " q.querySelector('.survey-no').onclick = e => { e.preventDefault(); o.remove(); q.remove(); };"
            " document.body.append(o, q); }, 300);</script></body>")
    page.route("https://careers.skymock.example/**", lambda route: route.fulfill(status=200, content_type="text/html",
                                                                                body=body))
    page.goto("https://careers.skymock.example/job/Woburn-AI-Engineering-Co-Op-MA-01801/1459/?ats=successfactors")
    page.wait_for_selector("#JSOverlay", state="attached")
    said: list[str] = []
    assert sf._posting(page, flow(said, _files(tmp_path))) is True
    assert page.url.startswith("https://career4.successfactors.com/career?company=skymock")


def test_an_apply_click_that_leaves_the_posting_opens_its_own_link(page: Any, tmp_path: Path) -> None:
    # Sephora (2026-12-26): its floating Apply menu took the click and the posting stayed as it was
    posting = ("<body><h1>Intern, Applied AI</h1><a class='btn apply dialogApplyBtn' "
               "href='/talentcommunity/apply/1371172855/?locale=en_US' onclick='return false'>Apply now</a></body>")
    applied = "<body><h2>Create an Account</h2><input id='fbclc_userName'></body>"
    page.route("https://jobs.sephmock.example/**", lambda route: route.fulfill(
        status=200, content_type="text/html", body=applied if "/talentcommunity/apply/" in route.request.url else posting))
    page.goto("https://jobs.sephmock.example/USA/job/San-Francisco-Intern-Applied-AI/1371172855/?ats=successfactors")
    said: list[str] = []
    assert sf._posting(page, flow(said, _files(tmp_path))) is True
    assert "/talentcommunity/apply/1371172855/" in page.url and not said


def test_a_form_asking_one_school_in_its_own_questions_adds_no_rows(page: Any, tmp_path: Path) -> None:
    # NYPA (2026-12-26): "Education Background" is part of Job-Specific Information, with no rows to add
    page.set_content("<div id='p_topBar'>Profile Information</div><div id='q_topBar'>Job-Specific Information</div>"
                     "<div class='RCMFormField'><label for='n_txtFld'>* School Name</label><input id='n_txtFld'></div>"
                     "<div class='RCMFormField'><label for='m_txtFld'>* School - Major</label><input id='m_txtFld'></div>")
    said: list[str] = []
    assert sf._fill_schools(page, flow(said, _files(tmp_path))) == []


# Quick Apply as McDonald's draws it (2026-12-17): the account fields, then plain tor__f... boxes labelled by <label for>
# with the star last, SuccessFactors' dropdowns, a radio group of plain radios, the documents, and one Apply for all.
# The radios are SAP's fd-radio inputs, hidden behind their labels (PACCAR and Skyworks, 2026-12-17: clicking the input
# itself timed out, so Gender stayed unanswered)
_QUICK_APPLY = """<style>.fd-radio{position:absolute;opacity:0;width:0;height:0;margin:0;border:0}</style>
<body><h2>Create an Account</h2><input id='fbclc_userName'><input id='fbclc_emailConf'>
<input id='fbclc_pwd' type='password'><input id='fbclc_pwdConf' type='password'><input id='fbclc_fName'>
<input id='fbclc_lName'>
<label id='vis'>Make My Profile Visible to:*</label><div role='radiogroup' aria-labelledby='vis'>
 <input type='radio' role='radio' name='fbclc_searPref' aria-label='Any company recruiter worldwide'>
 <input type='radio' role='radio' name='fbclc_searPref' aria-label='Only recruiters managing jobs I apply to'></div>
<p>Accepted file types: DOCX, PDF, Image and Text</p>
<div><span>Resume/CV:</span><div><span>Upload a Resume</span><div class='attachActions'>
 <span id='97:_attachIcon' role='button' onclick="attach('97:')">+</span></div><span id='97:_name'></span></div></div>
<div><span>Cover Letter:</span><div><span>Attach a Cover Letter</span><div class='attachActions'>
 <span id='99:_attachIcon' role='button' onclick="attach('99:')">+</span></div><span id='99:_name'></span></div></div>
<table>
<tr><th><label for='tor__fcellPhone'>Mobile Phone:<span class='required'>*</span></label></th>
 <td><input type='text' name='tor__fcellPhone' id='tor__fcellPhone' aria-required='true'></td></tr>
<tr><th><label for='tor__fcity'>City:<span class='required'>*</span></label></th>
 <td><input type='text' name='tor__fcity' id='tor__fcity' aria-required='true'>
 <input type='hidden' name='tor__fcountry' id='tor__fcountry'></td></tr>
<tr><th>Authorization</th><td><input type='text' id='17:_input' role='combobox' aria-required='true'
 aria-label='Are you legally authorized to work in the United States?' placeholder='No Selection'>
 <button type='button' id='17:_selectButton' onclick="openList('17:')">v</button>
 <ul id='17:_list' role='listbox' hidden><li onclick="pick('17:', this)">Yes</li><li onclick="pick('17:', this)">No</li>
 </ul></td></tr>
<tr><th>Sponsorship</th><td><input type='text' id='21:_input' role='combobox' aria-required='true'
 aria-label='Will you now or in the future require Mockco to commence ("sponsor") an immigration case in order to employ you (for example, H-1B)?' placeholder='No Selection'>
 <button type='button' id='21:_selectButton' onclick="openList('21:')">v</button>
 <ul id='21:_list' role='listbox' hidden><li onclick="pick('21:', this)">Yes</li><li onclick="pick('21:', this)">No</li>
 </ul></td></tr>
<tr><th><label for='tor__fUSsalary'>What is your salary expectation?<span class='required'>*</span></label></th>
 <td><input type='text' name='tor__fUSsalary' id='tor__fUSsalary' aria-required='true'></td></tr>
<tr><th><label for='tor__fgender'>Gender</label></th><td><div id='48:_groupLabel'>Gender</div>
 <ul role='radiogroup' aria-labelledby='48:_groupLabel'>
 <li><input type='radio' role='radio' class='fd-radio' id='48:_item_0' name='tor__fgender' checked><label for='48:_item_0'>No Selection</label></li>
 <li><input type='radio' role='radio' class='fd-radio' id='48:_item_1' name='tor__fgender'><label for='48:_item_1'>Female</label></li>
 <li><input type='radio' role='radio' class='fd-radio' id='48:_item_2' name='tor__fgender'><label for='48:_item_2'>Male</label></li>
 </ul></td></tr>
</table>
<button type='submit' id='fbqa_apply' onclick="document.title='applied'; return false;">Apply</button>
<script>
function openList(base) { document.getElementById(base + '_list').hidden = false; }
function pick(base, li) { document.getElementById(base + '_input').value = li.innerText; document.getElementById(base + '_list').hidden = true; }
function attach(base) { const f = document.createElement('input'); f.type = 'file';
  f.onchange = () => { document.getElementById(base + '_name').textContent = f.files[0].name; f.remove(); };
  document.body.append(f); }
document.addEventListener('keydown', e => { if (e.key === 'Escape') document.querySelectorAll('[role=listbox]').forEach(l => l.hidden = true); });
</script></body>"""


def test_a_quick_apply_page_is_filled_below_its_account_fields_and_left_at_apply(page: Any, tmp_path: Path) -> None:
    # Capgemini's Quick Apply (2026-12-14) was left to Vatsal; McDonald's (2026-12-17, "why can u not fill this
    # usrself?"): helper fills the documents and questions too, and Apply stays his
    page.goto(SF_HOME)
    page.set_content(_QUICK_APPLY)
    said: list[str] = []
    out = sf.FlowResult()
    profile_gender = "Male"
    ctx = flow(said, _files(tmp_path), eeo=True)
    real_plan = ctx.plan

    def plan(qs: list[Any]) -> list[Any]:
        answers = real_plan(qs)
        for a in answers:
            if a.label == "Gender":  # the sample profile leaves gender empty
                a.kind, a.value = "auto", profile_gender
        return answers

    ctx.plan = plan
    assert sf._create(page, ctx, out) is False  # the flow is over: Vatsal reviews and applies
    assert page.locator("#fbclc_userName").input_value() == "alex@mockmail.test"
    assert page.locator("#fbclc_fName").input_value() == "Alex"
    assert page.locator("[id='97:_name']").inner_text() == "AlexExample_Resume.pdf"
    assert page.locator("[id='99:_name']").inner_text() == "AlexExample_CoverLetter.pdf"
    digits = lambda s: "".join(ch for ch in s if ch.isdigit())[-10:]  # noqa: E731
    assert digits(page.locator("#tor__fcellPhone").input_value()) == digits(PROFILE.tier1.phone)
    assert page.locator("#tor__fcity").input_value() == PROFILE.tier1.address.city
    assert page.locator("[id='17:_input']").input_value() == "Yes"
    assert page.locator("[id='21:_input']").input_value() == "No"
    assert page.locator("#tor__fUSsalary").input_value() == "Negotiable"
    assert page.locator("[id='48:_item_2']").is_checked()
    # the account's own visibility choice is the account step's (the first, widest), never asked as a question
    assert not any(a.label.startswith("Make My Profile") for a in out.answers)
    labels = [a.label for a in out.answers]
    assert "Mobile Phone:" in labels and "City:" in labels  # the star Quick Apply puts last is dropped
    assert page.title() != "applied"  # helper never clicks Quick Apply's Apply
    assert any("Quick Apply" in s for s in said)
    stop = next(s for s in said if "click 'Apply' yourself" in s)
    assert "couldn't finish" not in stop  # no school section here, so no school is reported unfinished
    assert not any(r.detail == "no row for it" for r in out.results)
    assert out.account != "created"  # nothing was made: the next run doesn't sign in to an account that isn't there


def _quick_ctx(said: list[str], tmp_path: Path, clicks: list[int], **applicant: str) -> Any:
    ctx = flow(said, _files(tmp_path), eeo=True)
    real_plan = ctx.plan

    def plan(qs: list[Any]) -> list[Any]:
        answers = real_plan(qs)
        for a in answers:
            if a.label == "Gender":  # the sample profile leaves gender empty
                a.kind, a.value = "auto", "Male"
        return answers

    ctx.plan = plan
    ctx.submit, ctx.on_submit_click = True, lambda: clicks.append(1)  # auto mode
    ctx.applicant = {**ctx.applicant, **applicant}
    return ctx


def test_auto_mode_clicks_a_clean_quick_apply_once(page: Any, tmp_path: Path) -> None:
    # Vatsal, 2026-12-26 ("yes"): Quick Apply saves no draft, so helper clicks its Apply once nothing is missing
    page.goto(SF_HOME)
    page.set_content(_QUICK_APPLY)
    said: list[str] = []
    clicks: list[int] = []
    ctx = _quick_ctx(said, tmp_path, clicks)
    sf._create(page, ctx, sf.FlowResult())
    assert page.title() == "applied" and clicks == [1]
    assert ctx.submit is False  # used up: never a second click (rule 10)
    assert any("Quick Apply is filled and nothing is missing" in s for s in said)


def test_a_quick_apply_with_an_empty_account_box_is_left_at_apply(page: Any, tmp_path: Path) -> None:
    page.goto(SF_HOME)
    page.set_content(_QUICK_APPLY)
    said: list[str] = []
    clicks: list[int] = []
    sf._create(page, _quick_ctx(said, tmp_path, clicks, last=""), sf.FlowResult())
    assert page.title() != "applied" and clicks == []
    stop = next(s for s in said if "click 'Apply' yourself" in s)
    assert "Fill in: Last Name." in stop and "only when nothing is missing" in stop


_SIGN_IN_BOX = """<a href='javascript:void(0)' onclick="openSignInModal()">Please sign in</a>
<script>function openSignInModal() { document.getElementById('box').hidden = false; }</script>
<div id='box' role='dialog' hidden><input type='text' id='m_user'><input type='password' id='m_pw'>
<button onclick="document.body.innerHTML='<h1>Signed in</h1>'">Sign In</button></div>"""


def test_a_quick_apply_for_a_known_account_signs_in_first(page: Any, tmp_path: Path) -> None:
    # Hubbell (2026-12-26): six windows filled the account boxes for an account the first one had made, and Quick
    # Apply's Apply came back "Account Already Exists" with nothing sent
    page.goto(SF_HOME)
    # CRH's link says "EXISTING USER LOGIN"; it opens the same box
    page.set_content(_QUICK_APPLY.replace("<body>", "<body>" + _SIGN_IN_BOX.replace("Please sign in",
                                                                                     "EXISTING USER LOGIN")))
    said: list[str] = []
    out = sf.FlowResult()
    clicks: list[int] = []
    ctx = _quick_ctx(said, tmp_path, clicks)
    ctx.has_account = True
    assert sf._create(page, ctx, out) is True
    assert page.inner_text("h1") == "Signed in" and out.account == "signed in" and clicks == []


def test_a_quick_apply_refused_as_an_existing_account_signs_in_and_leaves_apply_to_him(page: Any,
                                                                                     tmp_path: Path) -> None:
    page.goto(SF_HOME)
    refused = ("<body>" + _SIGN_IN_BOX).replace("<a href", "<div id='banner'></div><a href")
    page.set_content(_QUICK_APPLY.replace("<body>", refused).replace(
        "onclick=\"document.title='applied'; return false;\"",
        "onclick=\"document.getElementById('banner').innerText='Account Already Exists'; return false;\""))
    said: list[str] = []
    out = sf.FlowResult()
    clicks: list[int] = []
    ctx = _quick_ctx(said, tmp_path, clicks)
    assert sf._create(page, ctx, out) is True  # the flow goes on: nothing was sent
    assert clicks == [1] and ctx.submit is False and "exists" in out.done
    assert any("Account Already Exists" in s and "nothing was sent" in s for s in said)
    assert sf._create(page, ctx, out) is True  # the next pass signs in through "Please sign in"
    assert page.inner_text("h1") == "Signed in"


def test_a_terms_checkbox_hidden_behind_its_label_is_read_and_ticked(page: Any, tmp_path: Path) -> None:
    # SPX's Quick Apply (2026-12-26): "Do you agree to these terms?" is SAP's fd checkbox; helper never read it, and
    # the page said "is required"
    page.goto(SF_HOME)
    page.set_content("""<style>[data-sf-fd-name=checkbox]{position:absolute;opacity:0;width:0;height:0;margin:0}</style>
<table><tr><th><label id='label_ack' for='tor__fCandidateAcknowledgement'>Do you agree to these terms?
<span class='required'>*</span></label></th><td><input type='hidden' name='tor__fCandidateAcknowledgement_boxpost'>
<input data-sf-fd-name='checkbox' type='checkbox' name='tor__fCandidateAcknowledgement' id='tor__fCandidateAcknowledgement'
 aria-label='Do you agree to these terms?' aria-required='true'>
<label for='tor__fCandidateAcknowledgement' data-sf-fd-name='checkbox__label'><span>&#10003;</span></label></td></tr>
</table>""")
    questions, fields, _ = sf._questions(page)
    ack = next(q for q in questions if "agree to these terms" in q.label)
    assert ack.type == "boolean" and ack.required
    said: list[str] = []
    ctx = flow(said, _files(tmp_path))
    answers = ctx.plan([ack])
    assert answers[0].kind == "auto"  # his acknowledgments are helper's to tick (Vatsal, 2026-11-28)
    results = sf._fill(page, answers, fields, ctx)
    assert results[0].ok and page.locator("#tor__fCandidateAcknowledgement").is_checked()


def test_required_checkboxes_on_the_ordinary_form_are_read_and_ticked(page: Any, tmp_path: Path) -> None:
    # Acuity (2026-12-31): two required statements at the bottom of its application page, drawn unlike Quick Apply's,
    # were never read, so helper said nothing was missing and SuccessFactors refused Apply. BMW's veteran categories
    # and Apex Tool Group's shifts are optional boxes in the same markup: they aren't questions and stay as they are
    def box(n: int, name: str, text: str, required: bool) -> str:
        star = "<span class='requiredField' aria-hidden='true'>*</span>&nbsp;" if required else ""
        return (f"<div class='RCMFormField rcmFormElement checkBoxField'><label id='{n}3:' for='' class='rcmFormFieldLabel'>"
                f"{star}{text}</label><div class='fieldComponentInput'><input type='CHECKBOX' name='{name}' id='{n}0:'"
                f"{' aria-required=true' if required else ''}><label id='{n}1:' for='{n}0:'>{star}{text}</label></div></div>")

    page.goto(SF_HOME)
    page.set_content(
        box(1, "custHiringProcess", "The hiring process may consist of phone interview(s), virtual and/or in-person "
            "interview(s), drug screen, background check, reference checks and potential employment assessment. By "
            "submitting your application, you agree to this process.", True)
        + box(2, "custHiringDeclaration", "I certify that all information I have provided to Mockco or its affiliates in "
              "support of my application for employment is true and accurate.", True)
        + box(3, "applicantConfirmation", "I agree with the statements above", True)
        + box(4, "cust_disabledVeteran", "Disabled Veteran", False) + box(5, "cust2ndShift", "2nd shift", False))
    questions, fields, _ = sf._questions(page)
    assert [(q.type, q.required) for q in questions] == [("boolean", True)] * 3
    said: list[str] = []
    ctx = flow(said, _files(tmp_path))
    answers = ctx.plan(questions)
    assert [(a.kind, a.value) for a in answers] == [("auto", "Yes")] * 3
    assert all(r.ok for r in sf._fill(page, answers, fields, ctx))
    assert [b.is_checked() for b in page.locator("input[type=checkbox]").all()] == [True, True, True, False, False]


def test_an_account_made_with_the_long_password_signs_in_with_it_in_the_same_run(page: Any) -> None:
    # 2026-12-26: the account step typed the long password (its rules asked for 13+), and a sign-in that follows in
    # the same window would have typed the usual one
    from helper.adapters.workday import Credentials as LongCredentials

    noted: list[bool] = []
    creds = LongCredentials("alex@mockmail.test", "short-pw-11", long_password="a-longer-password-16",
                            note_long=lambda: noted.append(True))
    page.goto(SF_HOME)
    page.set_content("<h2>Create an Account</h2><p>Password must be at least 13 characters long.</p>"
                     "<input id='fbclc_userName'><input id='fbclc_pwd' type='password'>"
                     "<input id='fbclc_pwdConf' type='password'>")
    ctx = flow([], Path("unused.pdf"))
    ctx.credentials = creds
    sf._create(page, ctx, sf.FlowResult())
    assert noted == [True] and creds.uses_long
    assert sf._password_for(creds) == ("a-longer-password-16", True)


def test_a_sign_in_button_under_its_styled_spans_still_signs_in(page: Any) -> None:
    # Sephora (2026-12-26): the spans around Sign In took helper's click; the timeout once ended the fill and closed the
    # window. The click never landed, so the button gets its own click event
    page.goto(SF_HOME)
    page.set_content("<h2>Sign In</h2><input id='username'><input id='password' type='password'>"
                     "<span class='aquabtn'><span><button onclick=\"document.body.innerHTML='<h1>Welcome</h1>'\">"
                     "Sign In</button></span></span><span style='position:fixed;inset:0;z-index:9'></span>")
    said: list[str] = []
    out = sf.FlowResult()
    assert sf._sign_in(page, flow(said, Path("unused.pdf"), has_account=True), out) is True
    assert page.inner_text("h1") == "Welcome" and out.account == "signed in"


def test_a_new_account_whose_passcode_never_came_is_not_noted(page: Any, tmp_path: Path) -> None:
    # Crocs (2026-12-14): noted at Create, its code never came, and the next window's sign-in was refused
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => localStorage.clear()")
    said: list[str] = []
    noted: list[str] = []
    ctx = flow(said, pdf, code=None)  # type: ignore[arg-type]
    ctx.on_account = noted.append
    page.goto(POSTING)
    result = sf.run_flow(page, ctx)
    assert "create" in _recorded(page)
    assert any("No passcode email came" in s for s in said)
    assert result.account != "created" and noted == []


def test_a_classic_posting_on_successfactors_own_host_is_a_posting(page: Any) -> None:
    # Corbion (2026-12-19): career2.successfactors.eu/career?career_ns=job_listing&... with applyButton_top/_bottom
    body = ("<body><h1>Career Opportunities: Data Lab Intern (6505)</h1><button id='applyButton_top' "
            "onclick='return false;'>Apply</button><p>At Corbion ...</p></body>")
    page.route("https://career2.sfmock.example/**", lambda route: route.fulfill(status=200, content_type="text/html",
                                                                               body=body))
    url = "https://career2.sfmock.example/career?career_ns=job_listing&company=corbion&career_job_req_id=6505"
    page.goto(url)
    original = sf.is_sf_host
    sf.is_sf_host = lambda u: True  # type: ignore[assignment]  # the mock host stands for successfactors.eu
    try:
        assert sf._stage(page) == "posting"
        page.goto(url.replace("career_ns=job_listing", "career_ns=job_application"))
        assert sf._stage(page) == "unknown"
        # BMW (2027-01-01): signed in, the posting came back at an address that doesn't say so; its own form does
        signed_in = "https://career2.sfmock.example/portalcareer?_s.crb=abc"
        for name, stage in (("job_listing", "posting"), ("job_application", "unknown")):
            page.goto(signed_in)
            page.evaluate("v => document.body.insertAdjacentHTML('beforeend', `<input type=hidden name=career_ns "
                          "value=${v}><input type=hidden name=career_ns value=job_save>`)", name)
            assert sf._stage(page) == stage, name
    finally:
        sf.is_sf_host = original  # type: ignore[assignment]


def test_a_privacy_statement_that_opens_slowly_is_still_accepted(page: Any, tmp_path: Path) -> None:
    # Churchill Downs (2026-12-21): its long notice opened after helper's old 1.5-second pause, so Accept was never clicked
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('slowPrivacy', '1'); }")
    said: list[str] = []
    page.goto(POSTING)
    result = sf.run_flow(page, flow(said, pdf))
    assert _recorded(page)["create"]["privacy"] is True and result.account == "created"


def test_a_privacy_statement_that_never_opens_leaves_create_account_to_him(page: Any, tmp_path: Path) -> None:
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('deadPrivacy', '1'); }")
    said: list[str] = []
    noted: list[str] = []
    ctx = flow(said, pdf)
    ctx.on_account = noted.append
    page.goto(POSTING)
    result = sf.run_flow(page, ctx)
    assert "create" not in _recorded(page)  # Create Account isn't clicked into "Terms of Use (required)"
    assert any("data privacy statement didn't open" in s for s in said), said
    assert noted == [] and result.account != "created"


def test_a_create_click_that_stays_on_the_form_is_no_account(page: Any, tmp_path: Path) -> None:
    # Churchill Downs (2026-12-21): Create Account opened the privacy statement over the form, and helper noted an
    # account that didn't exist (the next window would have signed in to nothing)
    pdf = _files(tmp_path)
    page.goto(SF_HOME)
    page.evaluate("() => { localStorage.clear(); localStorage.setItem('noPrivacyLink', '1'); }")
    said: list[str] = []
    noted: list[str] = []
    ctx = flow(said, pdf)
    ctx.on_account = noted.append
    page.goto(POSTING)
    result = sf.run_flow(page, ctx)
    rec = _recorded(page)
    assert rec["create"]["privacy"] is False  # one click, into the statement
    assert page.evaluate("() => localStorage.getItem('privacy')") == "1"  # helper accepted it (his rule, 2026-11-28)
    assert any("didn't make the account on Create Account" in s for s in said), said
    assert noted == [] and result.account != "created" and "passcode" not in rec


def test_a_box_whose_label_has_curly_quotes_is_found_and_typed_into(page: Any) -> None:
    """BMW (2026-12-22): 'If you have answered the question above with "Yes”, please explain shortly:' has no name, so
    its key is its label, and the curly quote went into the selector as JSON's \\u201d, which CSS doesn't read: the
    box was never found and "N/A" was never typed."""
    label = 'If you have answered the question above with "Yes”, please explain shortly:'
    page.set_content(f"""<html><body><div id="q_topBar">Job-Specific Information</div>
      <label for="135:_txtArea">* {label}</label><textarea id="135:_txtArea" maxlength="2000"></textarea>
      </body></html>""")
    fields = {f["label"]: f for f in sf._read(page)["fields"]}
    box = fields[label]
    assert box["key"].startswith("lbl:") and "”" in box["key"]
    assert sf._type(page, box["key"], "N/A") and page.locator("textarea").input_value() == "N/A"


def test_school_sections_by_their_titles() -> None:
    # Yazaki (2026-12-23): "What is your educational background?" had no rows and both schools were "no row for it"
    for title in ("Formal Education", "Education", "What is your educational background?",
                  "Please provide your formal education",
                  "What is your education background? (Starting with your highest level of education)",  # Ventura
                  # from the saved pages, 2026-12-31: Amtrak, Wagner, Fiery and two others
                  "What is your educational history?", "Education (optional)", "Academic qualification",
                  "Please tell us about your Education", "Please list your education history"):
        assert sf._SCHOOL_SECTION_RE.search(title), title
    for title in ("What professional development courses have you taken?", "High School/GED", "Continuing Education",
                  "Technical Degree/Certification", "Other Qualifications/Certificates", "Job-Specific Information"):
        assert not sf._SCHOOL_SECTION_RE.search(title), title


def test_a_question_whose_key_changed_while_claude_answered_is_found_by_its_label(page: Any) -> None:
    """Yazaki's Ford posting (2026-12-23): the page redrew while the window waited for Claude, and every Job-Specific
    question read as "not found" though the page showed them. The one box with the same label is filled; a label
    two boxes share outside their own section is left alone."""
    from types import SimpleNamespace

    page.set_content("""<html><body><div id="p_topBar">Profile Information</div>
      <label for="1:_txtFld">* Country</label><input id="1:_txtFld" value="United States">
      <div id="q_topBar">Job-Specific Information</div>
      <label for="2:_txtFld">* Country</label><input id="2:_txtFld">
      <label for="3:_txtFld">* Availability to start at Yazaki?</label><input id="3:_txtFld">
      </body></html>""")
    fields = {"sf:" + f["key"]: f for f in sf._read(page)["fields"]}
    page.evaluate("document.getElementById('q_topBar').innerText = 'Job-Specific Information (2)'")
    answers = [SimpleNamespace(field=k, label=f["label"], kind="auto", searchable=False, options=[],
                               value="United States" if f["label"] == "Country" else "May 1, 2027")
               for k, f in fields.items()]
    results = sf._fill(page, answers, fields, SimpleNamespace(pause=lambda: None))
    assert [r.ok for r in results] == [True, True, True]
    assert page.locator("[id='2:_txtFld']").input_value() == "United States"
    assert page.locator("[id='3:_txtFld']").input_value() == "May 1, 2027"


def test_a_filled_position_ends_the_run_as_closed(page: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Churchill Downs (2026-12-22): a refill opened "Sorry, this position has been filled." and waited for Vatsal as an
    unknown page; nothing can be sent, so the run ends as closed (marked skipped, off the list)."""
    monkeypatch.setattr(sf, "_settle", lambda page, seconds=20: None)
    monkeypatch.setattr(sf, "_dump", lambda page, n: None)
    page.set_content("<html><body><h1>Junior Data Analyst</h1><p>Sorry, this position has been filled.</p>"
                     "<a href='#'>Join Talent Community</a></body></html>")
    said: list[str] = []

    class Ctx:
        def say(self, text: str) -> None:
            said.append(text)

    out = sf.FlowResult()
    assert sf._one_page(page, Ctx(), out, 1) is True
    assert out.closed == "Sorry, this position has been filled" and "closed" in said[0]
    assert sf._CLOSED_RE.search("This job is no longer accepting applications.")
    assert sf._CLOSED_RE.search("The job you are looking for is no longer available.")
    assert not sf._CLOSED_RE.search("Positions filled on a rolling basis; apply early.")


def test_a_thank_you_email_confirms_an_application_whose_next_page_helper_doesn_t_know(
        page: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # L3Harris (2026-12-29): Apply led to its candidate portal, which isn't a thank-you page helper knows, and the window
    # waited on although "Thank you for applying at L3Harris!" had come four seconds after the click
    from helper.adapters import common

    monkeypatch.setattr(common, "CONFIRM_EMAIL_FIRST", 0)
    page.set_content("<div>Career Opportunities: My Applications</div><div class='portal'>Jobs Applied</div>")
    said: list[str] = []
    ctx = flow(said, _files(tmp_path))
    ctx.wait_seconds = 5
    asked: list[int] = []
    ctx.confirm_email = lambda: asked.append(1) or len(asked) >= 1
    assert sf._wait_at_apply(page, ctx) == "confirmed"
    assert sf.is_confirmation(page)  # apply.py's own wait reads it too: the email is used up
    assert any("email confirms" in s for s in said)
    other = page.context.new_page()
    other.set_content("<div>Career Opportunities: My Applications</div>")
    ctx.confirm_email = lambda: False
    ctx.wait_seconds = 1
    assert sf._wait_at_apply(other, ctx) == "timeout" and not sf.is_confirmation(other)


# BMW's My Documents (2027-01-01): the resume and letter are up, and "Additional Documents" waits for a file. Each box is
# (label, action): an action that names a file already has one
_MY_DOCUMENTS = r"""<div id='docs'><h2>My Documents</h2></div><h2>Profile Information</h2><script>{
  const docs = document.getElementById('docs'); window.put = {};
  BOXES.forEach(([label, action], n) => { const k = 50 + n * 2;
    docs.insertAdjacentHTML('beforeend', `<div class='RCMFormField'><label id='${k}:' class='rcmFormFieldLabel'>${label}</label>
      <div><div class='attachActions'><span id='${k + 1}:_attachIcon' role='button' tabindex='0' aria-labelledby='${k}: ${k + 1}:_ariaActionLabel'>+</span>
      <span id='${k + 1}:_ariaActionLabel'>${action} Opens a dialog</span></div></div></div>`);
    document.getElementById(`${k + 1}:_attachIcon`).onclick = () => { const f = document.createElement('input'); f.type = 'file';
      f.onchange = () => { window.put[label] = f.files[0].name; f.insertAdjacentText('afterend', 'Download document ' + f.files[0].name); };
      docs.append(f); }; }); }
</script>"""


def _documents_page(page: Any, tmp_path: Path, boxes: list[tuple[str, str]]) -> tuple[list[Any], dict[str, str]]:
    import json

    up = [("Resume/ CV", "Delete document AlexExample_Resume.pdf"), ("Cover Letter", "Delete document AlexExample_CoverLetter.pdf")]
    page.set_content(_MY_DOCUMENTS.replace("BOXES", json.dumps(up + boxes)))
    ctx = flow([], _files(tmp_path))
    letter = ctx.resume_pdf.with_name("AlexExample_CoverLetter.pdf")
    ctx.attached = {"resume": common.file_mark(ctx.resume_pdf), "cover": common.file_mark(letter)}  # this window put them up
    transcript = tmp_path / "Alex Transcript.pdf"
    transcript.write_bytes(b"%PDF-1.4 test")
    ctx.transcripts = [transcript]
    return sf._upload_documents(page, ctx), page.evaluate("() => window.put")


def test_a_transcript_the_posting_asks_for_goes_in_the_box_for_other_documents(page: Any, tmp_path: Path) -> None:
    results, put = _documents_page(page, tmp_path, [("Work Sample", "Add a Document"), ("Additional Documents", "Add a Document")])
    assert put == {"Additional Documents": "Alex Transcript.pdf"}
    assert [(r.field, r.ok) for r in results] == [("sf:transcript", True)]
    # a box that names transcripts comes first (Yazaki)
    named = "Other Attachments (e.g., Copies of Certifications, Transcripts)"
    _, put = _documents_page(page, tmp_path, [("Additional Documents", "Add a Document"), (named, "Add a Document")])
    assert put == {named: "Alex Transcript.pdf"}


def test_a_transcript_with_no_box_for_it_leaves_apply_to_vatsal(page: Any, tmp_path: Path) -> None:
    results, put = _documents_page(page, tmp_path, [("Work Sample", "Add a Document")])  # Celestica, 2026-12-23
    assert put == {} and [(r.ok, r.detail) for r in results] == [(False, "no box for it on the page")]
    # the saved draft of an earlier fill has it already
    results, put = _documents_page(page, tmp_path, [("Additional Documents", "Delete document Alex Transcript.pdf")])
    assert (results, put) == ([], {})


# --------------------------------------------------------------------------- an earlier application's files

def _with_earlier_files(page: Any, **flags: str) -> None:
    """An account that applied before: its next application starts with the last one's resume and letter."""
    page.goto(SF_HOME)
    page.evaluate("""flags => { localStorage.clear(); localStorage.setItem('account', '1');
      for (const [k, v] of Object.entries(flags)) localStorage.setItem(k, v);
      localStorage.setItem('form', JSON.stringify({doc_resume: 'AlexExample_Resume.pdf', docDate_resume: '12/22/2026',
        doc_cover: 'AlexExample_CoverLetter.pdf', docDate_cover: '12/22/2026'})); }""", flags)


def _this_run_s_files(tmp_path: Path) -> Path:
    pdf = _files(tmp_path)
    pdf.write_bytes(b"%PDF-1.4 this run's resume")
    (tmp_path / "AlexExample_CoverLetter.pdf").write_bytes(b"%PDF-1.4 this run's letter")
    return pdf


def test_an_earlier_application_s_files_are_replaced_with_this_run_s(page: Any, tmp_path: Path) -> None:
    """BMW (2027-01-01): two applications went out with another posting's resume and letter. The account puts its last
    files into every new application, they have the same name, and helper took them for the run's own."""
    _with_earlier_files(page)
    said: list[str] = []
    ctx = flow(said, _this_run_s_files(tmp_path), has_account=True)
    noted: list[tuple[str, str, str]] = []
    ctx.note_file = lambda account, kind, path: noted.append((account, kind, path.name))
    page.goto(POSTING)
    sf.run_flow(page, ctx)
    rec = _recorded(page)
    assert (rec["resumeText"], rec["coverText"]) == ("%PDF-1.4 this run's resume", "%PDF-1.4 this run's letter")
    assert rec["deleted"] == ["resume", "cover"]  # once each, though the flow reads the page again
    assert sum("the form had a file from an earlier application" in s for s in said) == 2
    # noted by the site's own company id, for this run's next window
    assert noted == [("successfactors:mockco", "resume", "AlexExample_Resume.pdf"),
                     ("successfactors:mockco", "cover", "AlexExample_CoverLetter.pdf")]
    assert rec["saved"] is True and rec["form"]["job1co"] == "Mock Labs"  # the rows are filled after the uploads


def test_the_letter_is_replaced_though_the_form_redraws_after_the_resume(page: Any, tmp_path: Path) -> None:
    # BMW (2027-01-01): the boxes were redrawn while SuccessFactors read the new resume, helper waited for a button that
    # was gone, and the letter of an earlier application stayed
    _with_earlier_files(page, redrawLater="1")
    ctx = flow([], _this_run_s_files(tmp_path), has_account=True)
    page.goto("https://career8.successfactors.com/portalcareer?company=mockco")
    assert [(r.field, r.ok) for r in sf._upload_documents(page, ctx)] == [("sf:resume", True), ("sf:cover", True)]
    rec = _recorded(page)
    assert (rec["resumeText"], rec["coverText"]) == ("%PDF-1.4 this run's resume", "%PDF-1.4 this run's letter")
    assert rec["deleted"] == ["resume", "cover"]
    assert ctx.replaced == {"resume": "(12/22/2026)", "cover": "(12/22/2026)"}


def test_an_earlier_file_that_comes_back_leaves_apply_to_vatsal(page: Any, tmp_path: Path, monkeypatch: Any) -> None:
    _with_earlier_files(page)
    said: list[str] = []
    ctx = flow(said, _this_run_s_files(tmp_path), has_account=True)
    ctx.submit = True
    save = sf._save_draft

    def saved_over(page: Any) -> Any:  # the save brings the old letter back
        done = save(page)
        page.evaluate("() => { const f = JSON.parse(localStorage.getItem('form')); f.docDate_cover = '12/22/2026'; "
                      "localStorage.setItem('form', JSON.stringify(f)); "
                      "document.querySelectorAll('[id$=_lastModifiedDate]')[1].textContent = '(12/22/2026)'; }")
        return done

    monkeypatch.setattr(sf, "_save_draft", saved_over)
    page.goto("https://career8.successfactors.com/portalcareer?company=mockco")
    sf.run_flow(page, ctx)
    assert "applied" not in _recorded(page) and ctx.submit is True  # helper's one click isn't used
    stop = next(s for s in said if s.startswith("helper stops here"))
    assert "Cover Letter (the box still has the file of an earlier application" in stop and "Resume/CV" not in stop


def test_a_required_file_is_replaced_through_its_edit_button(page: Any, tmp_path: Path) -> None:
    _with_earlier_files(page, resumeRequired="1")  # BMW's and Hubbell's resume: "Edit document", never "Delete"
    said: list[str] = []
    ctx = flow(said, _this_run_s_files(tmp_path), has_account=True)
    page.goto("https://career8.successfactors.com/portalcareer?company=mockco")
    assert [(r.field, r.ok) for r in sf._upload_documents(page, ctx)] == [("sf:resume", True), ("sf:cover", True)]
    rec = _recorded(page)
    assert (rec["resumeText"], rec["coverText"]) == ("%PDF-1.4 this run's resume", "%PDF-1.4 this run's letter")
    assert rec["deleted"] == ["cover"] and len(said) == 2


def test_files_this_run_put_there_stay(page: Any, tmp_path: Path) -> None:
    _with_earlier_files(page)
    ctx = flow([], _this_run_s_files(tmp_path), has_account=True)
    asked: list[tuple[str, str]] = []
    ctx.is_own_file = lambda account, kind, path: not asked.append((account, kind))  # an earlier window of this run
    page.goto("https://career8.successfactors.com/portalcareer?company=mockco")
    assert sf._upload_documents(page, ctx) == [] and "resume" not in _recorded(page)
    assert asked == [("successfactors:mockco", "resume"), ("successfactors:mockco", "cover")]
    # another run put its files on the account since: both are replaced, once in this window
    ctx.is_own_file = lambda account, kind, path: False
    assert [(r.field, r.ok) for r in sf._upload_documents(page, ctx)] == [("sf:resume", True), ("sf:cover", True)]
    assert _recorded(page)["coverText"] == "%PDF-1.4 this run's letter"
    assert sf._upload_documents(page, ctx) == [] and _recorded(page)["deleted"] == ["resume", "cover"]


def test_a_file_that_can_t_be_taken_out_leaves_apply_to_vatsal(page: Any, tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(sf, "_TAKE_OUT_SECONDS", 1)
    _with_earlier_files(page, deleteFails="1")
    ctx = flow([], _this_run_s_files(tmp_path), has_account=True)
    page.goto("https://career8.successfactors.com/portalcareer?company=mockco")
    results = sf._upload_documents(page, ctx)
    assert [(r.field, r.ok) for r in results] == [("sf:resume", False), ("sf:cover", False)]  # any one holds Apply
    assert "earlier application" in results[0].detail and "AlexExample_Resume.pdf" in results[0].detail
    assert sf._upload_documents(page, ctx) == []  # his now: a file he puts there isn't taken out again


def test_a_new_file_with_the_old_one_s_name_counts_only_once_it_shows(page: Any, tmp_path: Path) -> None:
    def box(says: str, file: str, extra: str = "") -> str:
        return (f"<div class='RCMFormField'><label id='5:'>{'*' if 'Edit' in says else ''}Resume/CV</label><div id='7:_attach'>"
                f"<span id='7:_ariaAttachLabel'>Download document {file}</span><span id='7:_attachDownloadLabelLink'>{file}</span>"
                f"<span id='7:_lastModifiedDate'>(12/22/2026)</span><div class='attachActions'><span id='7:_attachIcon' "
                f"role='button' aria-labelledby='5: 7:_ariaActionLabel'>+</span><span id='7:_ariaActionLabel'>{says} {file}"
                f"</span></div></div>{extra}</div>")

    pdf = _files(tmp_path)
    page.set_content(box("Edit document", pdf.name))
    assert sf._box(page, "resume") == {"does": "edit", "file": pdf.name, "date": "(12/22/2026)"}
    assert sf._is_up(page, "Resume/CV", pdf)
    sf._box(page, "resume", forget=True)  # the old file's name comes off the box before the new one goes up
    assert not sf._is_up(page, "Resume/CV", pdf)
    page.evaluate("name => { document.getElementById('7:_attachDownloadLabelLink').textContent = name; }", pdf.name)
    assert sf._is_up(page, "Resume/CV", pdf)
    # right after an upload only the button hides (Landis+Gyr's page); after a delete the whole box does, and the site
    # says "X deleted" about a file with the same name
    page.evaluate("() => { document.getElementById('7:_attachIcon').style.display = 'none'; }")
    assert (sf._box(page, "resume") or {}).get("file") == pdf.name
    page.set_content(box("Delete document", pdf.name) + f"<div role='alert'>{pdf.name} deleted</div>")
    page.evaluate("() => { document.getElementById('7:_attach').style.display = 'none'; }")
    assert sf._box(page, "resume") is None and not sf._is_up(page, "Resume/CV", pdf)
    # one box for both (Scotiabank's "Resume/Cover Letter") is the resume's
    page.set_content(box("Delete document", pdf.name).replace("Resume/CV", "Resume/Cover Letter"))
    assert sf._box(page, "resume") and sf._box(page, "cover") is None
