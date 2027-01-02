"""Handshake (Vatsal, 2026-12-15: "helper fills, I click Submit"; built 2027-01-02): reading a posting from the data its own
page asks for, the employer's own site when that's where it's applied to, and the Apply window filled up to Submit
Application, which helper never clicks. Every page and posting here is a hand-written mock: nothing reaches the real site."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Optional

import pytest
import yaml

from helper import university as uni
from helper.adapters import adapter_for, greenhouse, handshake as hs
from helper.answers import AnswerContext, plan_answers
from helper.ats import clean_url, detect_ats, job_id_from_url, normalize_url
from helper.autosubmit import REVIEW_ONLY, Gate, after_vatsal_said_submit, blockers, site_kind
from helper.config import Paths, load_config
from helper.errors import HelperError, NeedsUser
from helper.find import YOU_APPLY
from helper.models import Config, Job, Profile

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SAMPLE = (FIXTURES / "profile_sample.yaml").read_text(encoding="utf-8")
PROFILE = Profile.model_validate(yaml.safe_load(SAMPLE))
POSTING = "https://app.joinhandshake.com/jobs/12345678"
REF = hs.HandshakeRef("12345678")


def posting(number: str = "12345678", **over: Any) -> dict[str, Any]:
    """A posting as Handshake's own data names it."""
    setting = {"applyType": over.pop("apply_type", "HANDSHAKE"), "externalUrl": over.pop("external", None)}
    return {"__typename": "Job", "id": number, "title": "Software Engineer Intern", "employer": {"id": "9", "name": "Mockco"},
            "locations": [{"city": "Seattle", "state": "Washington", "country": "United States"}],
            "remote": False, "onSite": True, "hybrid": False, "employmentType": {"name": "Full-Time"},
            "salaryRange": {"min": 3000, "max": 4250, "currency": "USD",
                            "paySchedule": {"behaviorIdentifier": "HOURLY_WAGE"}},
            "jobType": {"behaviorIdentifier": "INTERNSHIP", "name": "Internship"}, "createdAt": "2027-01-01T15:00:00-08:00",
            "description": "<p>Build Python services with our platform team.</p><ul><li>PostgreSQL</li></ul>",
            "studentScreen": {"workAuthRequired": True, "acceptsOptCptCandidates": True, "willingToSponsorCandidate": False},
            "jobApplySetting": setting, "screeningQuestions": [], "requiredDocumentTypes": [],
            "user": {"name": "Robin Recruiter", "email": "robin@mockco.test"}, **over}


@dataclass
class Site:
    """The mock's server: what it holds, and every data request that reached it."""

    jobs: dict[str, dict[str, Any]] = field(default_factory=lambda: {"12345678": posting()})
    mock: dict[str, Any] = field(default_factory=dict)  # window.MOCK: what the Apply window looks like
    asks: dict[str, Any] = field(default_factory=dict)  # jobApplicationQualifications
    applied: list[dict[str, str]] = field(default_factory=list)
    signed_in: bool = True
    limited: bool = False
    refuses: str = ""
    asked: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    searches: dict[tuple[str, int], list[dict[str, Any]]] = field(default_factory=dict)

    @property
    def sent(self) -> list[dict[str, Any]]:
        return [v for name, v in self.asked if name == "CreateJobApplication"]

    def answer(self, name: str, variables: dict[str, Any]) -> dict[str, Any]:
        if name == "GetExtendedJobDetails":
            return {"data": {"job": self.jobs.get(variables["id"])}}
        if name == "GetJobDetailsUserData":
            return {"data": {"jobApplicationQualifications": self.asks,
                             "currentUser": {"id": "1", "email": "alex@mockmail.test",
                                             "jobDetailsJobApplications": {"nodes": self.applied}}}}
        if name == "JobSearchQuery":
            found = self.searches.get((variables["query"], variables["page"]), [])
            return {"data": {"jobSearch": {"totalCount": 999, "edges": [{"node": {"id": f"r{j['id']}", "job": j}} for j in found]}}}
        if name == "CreateJobApplication":
            if self.refuses:
                return {"errors": [{"message": self.refuses}], "data": {"createJobApplication": None}}
            return {"data": {"createJobApplication": {"application": {"id": "55", "__typename": "Application"}}}}
        return {"data": {}}

    def serve(self, route: Any) -> None:
        request = route.request
        url = request.url
        if not url.startswith("https://app.joinhandshake.com/"):
            route.abort()
        elif "/hs/graphql" in url:
            body = json.loads(request.post_data or "{}")
            self.asked.append((body["operationName"], body.get("variables") or {}))
            if self.limited:
                route.fulfill(status=429, content_type="application/json", body="{}")
            else:
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(self.answer(body["operationName"], body.get("variables") or {})))
        elif not self.signed_in and "/access" not in url:  # in the page: a redirect of the mock's would leave the mock
            route.fulfill(status=200, content_type="text/html", body="<script>location.replace('/access')</script>")
        elif "/access" in url:
            route.fulfill(status=200, content_type="text/html", body=LOGIN)
        else:
            page = (FIXTURES / "handshake_mock.html").read_text(encoding="utf-8")
            route.fulfill(status=200, content_type="text/html",
                          body=page.replace("window.MOCK", json.dumps(self.mock), 1))


# a mock page that leaves the mock finds nothing: no test can reach the real site
OFFLINE = ["--host-resolver-rules=MAP * ~NOTFOUND"]
LOGIN = """<h1>Sign in to Handshake</h1><label>Email <input type="email" id="email"></label>
<label>Password <input type="password" id="password"></label><button>Next</button>"""


@pytest.fixture
def context() -> Iterator[Any]:
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True, args=OFFLINE)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        yield browser.new_context()
        browser.close()


def serve(context: Any, site: Site) -> Any:
    context.route("**/*", site.serve)
    return context.new_page()


@pytest.fixture
def no_browser(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every try to open the university browser, which fails the test when it isn't expected."""
    tried: list[str] = []

    @contextmanager
    def refuse(paths: Any, cfg: Any) -> Iterator[Any]:
        tried.append("opened")
        raise AssertionError("the posting was read there before: nothing to open")
        yield

    monkeypatch.setattr(uni, "tab", refuse)
    return tried


# --------------------------------------------------------------------------- links, routing and lists


def test_links_and_routing() -> None:
    for link in (POSTING, f"{POSTING}?searchId=abc&ref=email", "https://app.joinhandshake.com/job-search/12345678?query=x&page=1",
                 "https://northeastern.joinhandshake.com/stu/jobs/12345678", "https://app.joinhandshake.com/stu/postings/12345678",
                 "https://app.joinhandshake.com/public/jobs/12345678"):  # where a visitor who isn't signed in is sent
        assert hs.parse_ref(link) == REF and adapter_for(link) is hs and adapter_for(link, "resume") is hs
        assert clean_url(link) == POSTING and job_id_from_url(link) == "12345678"  # one posting, one link
        assert normalize_url(clean_url(link)) == "app.joinhandshake.com/jobs/12345678"
    assert clean_url("https://app.joinhandshake.com/stu/events/9?ref=x") == "https://app.joinhandshake.com/stu/events/9"
    with pytest.raises(NeedsUser, match="isn't a job posting"):
        adapter_for("https://app.joinhandshake.com/job-search?query=software")
    with pytest.raises(NeedsUser, match="never automates LinkedIn Easy Apply"):  # rule 7 still holds for LinkedIn
        adapter_for("https://www.linkedin.com/jobs/view/123")
    assert detect_ats(POSTING) == "handshake" == site_kind("handshake") and "handshake" not in YOU_APPLY


def test_no_mode_and_no_word_makes_helper_send_there() -> None:
    gate = Gate(ats="handshake", clean_runs=99, min_clean_runs=5, answers=[], results=[])
    assert blockers(gate) == [REVIEW_ONLY["handshake"]] and after_vatsal_said_submit(blockers(gate))
    assert not hasattr(hs, "submit") and not hasattr(hs, "submit_review")


# --------------------------------------------------------------------------- reading a posting


def test_a_posting_is_read_from_its_pages_own_data(context: Any, no_browser: list[str]) -> None:
    site = Site(asks={"gradDateRequired": "2027-06-01", "schoolYearsRequired": [{"name": "Junior"}, {"name": "Masters"}]})
    data = hs.read_posting(serve(context, site), "12345678")
    # helper sent no request of its own: only the page's two
    assert sorted(name for name, _ in site.asked) == ["GetExtendedJobDetails", "GetJobDetailsUserData"]
    job = hs.to_job(data, "12345678")
    assert (job.url, job.ats, job.company, job.role_title) == (POSTING, "handshake", "Mockco", "Software Engineer Intern")
    assert (job.location, job.job_id, job.apply_url) == ("Seattle, Washington", "12345678", None)
    assert "Build Python services" in job.description_text and "<p>" not in job.description_text
    for line in ("Type: full-time internship", "Work arrangement: on site", "Pay: $30 to $42.50 per hour",
                 "US work authorization required", "Candidates on OPT or CPT are welcome", "Graduates by June 2027",
                 "School years the employer prefers: Junior, Masters"):
        assert line in job.description_text.splitlines()
    # kept for the next command, without anything about him or the people who post there
    kept = (uni.CAPTURES / "handshake" / "12345678.json").read_text(encoding="utf-8")
    assert "mockmail" not in kept and "Recruiter" not in kept and "robin" not in kept
    assert hs.fetch_job(POSTING).role_title == "Software Engineer Intern" and hs.stored_job(POSTING) == job.model_copy(
        update={"fetched_at": hs.stored_job(POSTING).fetched_at})
    assert not no_browser


def test_a_posting_is_read_in_a_tab_of_helpers_own_in_the_university_browser(context: Any, repo: Path,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    site = Site()
    theirs = serve(context, site)  # his own tab, open beside helper's
    theirs.goto("https://app.joinhandshake.com/")

    @contextmanager
    def attached(paths: Any, cfg: Any, url: Optional[str] = None) -> Iterator[Any]:
        yield context

    monkeypatch.setattr(uni, "attached", attached)
    assert hs.fetch_job(POSTING).company == "Mockco"
    assert context.pages == [theirs]  # helper's tab is closed, his is as he left it
    assert theirs.url == "https://app.joinhandshake.com/"


def test_helper_stops_where_only_vatsal_can_go_on(context: Any) -> None:
    site = Site(signed_in=False)
    page = serve(context, site)
    with pytest.raises(uni.SignInNeeded, match="helper login handshake") as caught:
        hs.read_posting(page, "12345678")
    assert isinstance(caught.value, NeedsUser) and page.input_value("#email") == "" == page.input_value("#password")
    site.signed_in, site.limited = True, True
    with pytest.raises(uni.Blocked, match="too many requests"):
        hs.read_posting(page, "12345678")
    assert not (uni.CAPTURES / "handshake").exists()  # nothing kept of what wasn't read


def test_closed_and_already_applied_postings(context: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    site = Site(jobs={})
    page = serve(context, site)
    with pytest.raises(HelperError, match="no longer available"):
        hs.read_posting(page, "12345678", seconds=5)
    site.jobs, site.applied = {"12345678": posting()}, [{"id": "55", "createdAt": "2026-12-15T10:00:00-05:00"}]
    monkeypatch.setattr(hs, "posting", lambda number: hs.read_posting(page, number))
    with pytest.raises(NeedsUser, match="already applied to this posting on 2026-12-15"):
        hs.fetch_job(POSTING)
    with pytest.raises(NeedsUser, match="isn't a job posting"):
        hs.fetch_job("https://app.joinhandshake.com/job-search?query=x")


def _store(**over: Any) -> dict[str, Any]:
    return uni.store("handshake", "12345678", {"job": posting(**over), "asks": {}, "applied_on": None})


def test_where_and_what_a_posting_is() -> None:
    def job(**over: Any) -> dict[str, Any]:
        return posting(**over)

    at = lambda *places: [{"city": c, "state": s, "country": n} for c, s, n in places]  # noqa: E731
    assert hs.location(job(locations=at(("New York", "New York", "United States"), ("Toronto", "Ontario", "Canada")))) \
        == "New York; Toronto, Ontario, Canada"
    assert hs.location(job(remote=True, onSite=False, locations=at(("Austin", "Texas", "United States")))) \
        == "Remote, Austin, Texas"
    assert hs.location(job(remote=True, onSite=False, locations=[])) == "Remote" and hs.location(job(locations=[])) is None
    lines = hs.details({"job": job(salaryRange={"min": 9000000, "max": 9000000, "currency": "USD",
                                                "paySchedule": {"behaviorIdentifier": "ANNUAL_SALARY"}},
                                   jobType={"behaviorIdentifier": "JOB"}, hybrid=True, studentScreen={})})
    assert lines == ["Type: full-time job", "Work arrangement: hybrid or on site", "Pay: $90,000 per year"]
    unpaid = hs.details({"job": job(salaryRange=None, salaryType={"behaviorIdentifier": "UNPAID"}, studentScreen=None)})
    assert "Pay: unpaid" in unpaid


def test_a_posting_applied_to_on_the_employers_own_site(monkeypatch: pytest.MonkeyPatch, no_browser: list[str]) -> None:
    """Handshake counts a click on its "Apply externally" as an application, so helper goes to the employer's posting."""
    from helper.apply import fetch_job

    link = "https://job-boards.greenhouse.io/mockco/jobs/4455667?utm_source=handshake&gh_src=abc"
    _store(apply_type="EXTERNAL", external=link)
    theirs = Job(url="https://job-boards.greenhouse.io/mockco/jobs/4455667", ats="greenhouse", company="Mockco",
                 role_title="Software Engineer Intern", description_text="x", source="greenhouse_api", fetched_at="now")
    asked: list[str] = []
    monkeypatch.setattr(greenhouse, "fetch_job", lambda url, session=None: asked.append(url) or theirs)
    assert fetch_job(POSTING) == theirs and asked == ["https://job-boards.greenhouse.io/mockco/jobs/4455667"]  # no tracking

    def unreadable(url: str, session: Any = None) -> Job:
        raise HelperError("no posting there")

    monkeypatch.setattr(greenhouse, "fetch_job", unreadable)
    with pytest.raises(NeedsUser, match="employer's own site.*helper resume https://app.joinhandshake.com/jobs/12345678"):
        fetch_job(POSTING)
    own = fetch_job(POSTING, purpose="resume")  # the resume is built from Handshake's text, and he applies there
    assert (own.ats, own.apply_url) == ("handshake", "https://job-boards.greenhouse.io/mockco/jobs/4455667")
    assert "Build Python services" in own.description_text

    _store(apply_type="EXTERNAL", external="https://mockco.taleo.net/careersection/2/jobdetail.ftl?job=1234")
    monkeypatch.setattr(hs, "employers_posting", lambda link: theirs.model_copy(update={"url": link, "ats": "taleo"}))
    with pytest.raises(NeedsUser, match="doesn't fill Taleo"):
        fetch_job(POSTING)
    assert fetch_job(POSTING, purpose="resume").ats == "taleo"


# --------------------------------------------------------------------------- the Apply window


JOB = Job(url=POSTING, ats="handshake", company="Mockco", role_title="Software Engineer Intern", description_text="x",
          source="handshake", fetched_at="now", job_id="12345678")


def _answers(pdf: Path) -> AnswerContext:
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.willing_to_relocate = "Yes"
    return AnswerContext(profile=profile, cfg=Config(), job=JOB, grad_date="December 2027", employment="internship",
                         season="summer", season_year=2027,
                         documents={"cover_letter": str(pdf.with_name("AlexExample_CoverLetter.pdf")),
                                    "transcript": str(pdf.with_name("AlexExample_Transcript.pdf"))})


def flow(said: list[str], pdf: Path, *, answers: Optional[dict[str, str]] = None, wait: float = 1) -> Any:
    actx = _answers(pdf)

    def ask_claude(planned: list[Any], moved_on: Any) -> None:
        for a in planned:
            value = next((v for words, v in (answers or {}).items() if words in a.label), None)
            if a.value is None and value:
                a.kind, a.value = "auto", value

    return hs.FlowContext(company="Mockco", plan=lambda qs: plan_answers(qs, actx).answers, ask_claude=ask_claude,
                          resume_pdf=pdf, work=[], schools=[], say=said.append, pause=lambda: None, wait_seconds=wait,
                          poll_seconds=0.1, posting=POSTING)


@pytest.fixture
def pdf(tmp_path: Path) -> Path:
    folder = tmp_path / "resumes" / "20270102-000000-mockco"
    folder.mkdir(parents=True)
    for name in ("AlexExample_Resume.pdf", "AlexExample_CoverLetter.pdf", "AlexExample_Transcript.pdf"):
        (folder / name).write_bytes(b"%PDF-1.4 test")
    return folder / "AlexExample_Resume.pdf"


def _cards(page: Any) -> list[tuple[str, str]]:
    return [tuple(x) for x in page.evaluate("() => [...document.querySelectorAll('[role=dialog] [role=status]')].map(c => "
                                            "[c.querySelector('h5').innerText, c.querySelector('a').getAttribute('href')])")]


def test_the_window_is_filled_and_left_at_submit(context: Any, pdf: Path) -> None:
    site = Site(mock={"documents": [1, 2], "earlier": {"1": "AlexExample_Resume.pdf"}, "button": "Quick apply",
                      "mismatch": "Your school year does not match what is requested for this job.",
                      "questions": ["Are you authorized to work in the United States?",
                                    "Are you located in or willing to relocate to Foster City, CA?",
                                    "Have you shipped a mobile app?"]})
    page = serve(context, site)
    page.goto(POSTING)
    said: list[str] = []
    ctx = flow(said, pdf, answers={"mobile app": "No"})
    ctx.submit = True  # even in auto mode, or at his word: Submit there is his
    out = hs.run_flow(page, ctx)
    assert all(r.ok for r in out.results), [(r.label, r.detail) for r in out.results if not r.ok]
    # the resume Handshake had in the box was another posting's with the same name: taken out, and this run's put there
    assert _cards(page) == [("AlexExample_Resume.pdf", "/docs/800001"), ("AlexExample_CoverLetter.pdf", "/docs/800002")]
    assert [a.value for a in out.answers if a.type != "file"] == ["Yes", "Yes", "No"]
    assert page.evaluate("() => [...document.querySelectorAll('input[type=radio]:checked')].map(i => i.value)") \
        == ["yes", "yes", "no"]
    assert not page.evaluate("() => document.querySelector('[name=makeNewResumePublic]').checked")
    assert page.input_value("#site-search input") == ""  # a box outside the window is none of helper's
    assert not site.sent and not hs.is_confirmation(page)
    assert out.reached_review and "click 'Submit Application' yourself" in said[-1]
    assert "Your school year does not match" in said[-1] and "First finish these" not in said[-1]
    # then Vatsal clicks it: the request goes through, and Handshake's answer is the confirmation
    counted: list[bool] = []
    page.on("request", lambda r: counted.append(hs.submits(r)))
    page.get_by_role("button", name="Submit Application").click()
    page.wait_for_timeout(500)
    assert len(site.sent) == 1 and any(counted) and hs.is_confirmation(page)
    assert site.sent[0]["input"]["files"] == [["AlexExample_Resume.pdf", "/docs/800001"],
                                              ["AlexExample_CoverLetter.pdf", "/docs/800002"]]


@pytest.mark.parametrize("note", ["Your major does not match what is requested for this job.",
                                  "Your school year and major do not match what are requested for this job."])
def test_handshakes_own_note_that_he_isnt_who_was_asked_for_reaches_him(context: Any, pdf: Path, note: str) -> None:
    page = serve(context, Site(mock={"documents": [1], "mismatch": note}))
    page.goto(POSTING)
    said: list[str] = []
    assert hs.run_flow(page, flow(said, pdf)).reached_review
    assert f"Handshake notes: '{note}'" in said[-1]


def test_a_button_that_sends_at_once_is_held_back(context: Any, pdf: Path) -> None:
    site = Site(mock={"direct": True, "button": "Quick apply"})
    page = serve(context, site)
    page.goto(POSTING)
    said: list[str] = []
    out = hs.run_flow(page, flow(said, pdf))
    assert not site.sent and not out.results and not hs.is_confirmation(page)  # helper's own click never left the tab
    assert "sends the application at once" in said[0] and "nothing was sent" in said[0]
    page.get_by_role("button", name="Quick apply").first.click()  # his own click does
    page.wait_for_timeout(400)
    assert len(site.sent) == 1 and hs.is_confirmation(page)


def test_a_document_that_isnt_this_runs_is_named(context: Any, pdf: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    site = Site(mock={"documents": [1, 4], "earlier": {"1": "AlexExample_Resume.pdf"}, "stuck": True},
                jobs={"12345678": posting(otherDocumentNotes="A short writing sample")})
    page = serve(context, site)
    page.goto(POSTING)
    monkeypatch.setattr(hs, "_until", lambda page, done, seconds: done())
    said: list[str] = []
    out = hs.run_flow(page, flow(said, pdf))
    assert [(r.label, r.ok) for r in out.results] == [("Attach your resume", False), ("Attach your other document", False)]
    assert "earlier application" in (out.results[0].detail or "") and "resumes/" not in (out.results[0].value or "")
    assert "20270102-000000-mockco" in said[-1] and "A short writing sample" in said[-1] and not site.sent
    site.mock = {"documents": [1], "broken": True}
    page.goto(POSTING)
    said.clear()
    out = hs.run_flow(page, flow(said, pdf))
    assert not out.results[0].ok and "didn't show in the box" in (out.results[0].detail or "")
    pdf.write_bytes(b"x" * (hs.MAX_FILE + 1))
    page.goto(POSTING)
    assert "up to 1 MB" in (hs.run_flow(page, flow(said, pdf)).results[0].detail or "")


def test_a_second_window_of_the_run_puts_its_file_there_again(context: Any, pdf: Path) -> None:
    """A box never keeps what it shows: only a file this very window uploaded counts as this run's."""
    site = Site(mock={"documents": [1], "ticked": True})
    page = serve(context, site)
    page.goto(POSTING)
    ctx = flow([], pdf)
    hs.run_flow(page, ctx)
    assert _cards(page) == [("AlexExample_Resume.pdf", "/docs/800001")]
    assert not page.evaluate("() => document.querySelector('[name=makeNewResumePublic]').checked")  # unticked: uploads stay his
    again = hs.run_flow(page, ctx)  # the same window, still open
    assert again.results[0].detail == "already attached" and _cards(page) == [("AlexExample_Resume.pdf", "/docs/800001")]
    fresh = hs.run_flow(page, flow([], pdf))  # another fill finding that window
    assert fresh.results[0].ok and _cards(page) == [("AlexExample_Resume.pdf", "/docs/800002")]


def test_the_sign_in_is_left_to_him_and_helper_goes_on_after_it(context: Any, pdf: Path) -> None:
    site = Site(signed_in=False, mock={"documents": [1]})
    page = serve(context, site)
    page.goto(POSTING)
    said: list[str] = []
    typed: list[str] = []
    ctx = flow(said, pdf, wait=10)

    def he_signs_in() -> bool:
        if not site.signed_in:
            typed.extend([page.input_value("#email"), page.input_value("#password")])
            site.signed_in = True
            page.goto("https://app.joinhandshake.com/")  # a sign-in ends on the home page
        return False

    ctx.go_on = he_signs_in
    out = hs.run_flow(page, ctx)
    assert typed == ["", ""]  # helper typed nothing there
    assert "never types your university login" in said[0] and out.account == "by Vatsal"
    assert page.url == POSTING and out.results[0].ok and not site.sent


def test_postings_with_nothing_to_fill(context: Any, pdf: Path) -> None:
    site = Site(jobs={"12345678": posting(applied="December 15, 2026")})
    page = serve(context, site)
    page.goto(POSTING)
    out = hs.run_flow(page, flow([], pdf))
    assert out.applied == "December 15, 2026" and not out.results and not hs.is_confirmation(page)  # not one just sent
    site.jobs = {}
    page.goto(POSTING)
    assert "no longer available" in (hs.run_flow(page, flow([], pdf)).closed or "")
    site.jobs = {"12345678": posting(apply_type="EXTERNAL", external="https://careers.mockco.test/jobs/77")}
    page.goto(POSTING)
    with pytest.raises(NeedsUser, match="helper apply https://careers.mockco.test/jobs/77"):
        hs.run_flow(page, flow([], pdf))
    assert not site.sent  # "Apply externally" counts as an application there: never clicked


def test_documents_on_handshake_first_and_the_employers_site_after(context: Any, pdf: Path) -> None:
    site = Site(mock={"documents": [1]},
                jobs={"12345678": posting(apply_type="HANDSHAKE_AND_EXTERNAL", external="https://careers.mockco.test/jobs/77")})
    page = serve(context, site)
    hs.read_posting(page, "12345678")  # the page's data has passed by when the fill starts to listen: what was kept tells
    said: list[str] = []
    out = hs.run_flow(page, flow(said, pdf))
    assert out.results[0].ok and not site.sent
    assert "'Step 2: External Application' yourself" in said[-1] and "https://careers.mockco.test/jobs/77" in said[-1]


def test_a_refused_application_isnt_a_sent_one(context: Any, pdf: Path) -> None:
    site = Site(mock={"documents": [1]}, refuses="This job has reached its application limit")
    page = serve(context, site)
    page.goto(POSTING)
    hs.run_flow(page, flow([], pdf))
    page.get_by_role("button", name="Submit Application").click()
    page.wait_for_timeout(400)
    assert not hs.is_confirmation(page) and hs.refused(page) == "This job has reached its application limit"
    assert hs.refused(page) == ""  # said once per try
    site.refuses = ""
    page.get_by_role("button", name="Submit Application").click()
    page.wait_for_timeout(400)
    assert hs.is_confirmation(page) and hs.refused(page) == ""


# --------------------------------------------------------------------------- a whole fill (apply.py)


def _run(repo: Path, monkeypatch: pytest.MonkeyPatch, run_id: str = "20270102-000000-mockco", mode: str = "auto") -> Any:
    from helper import apply
    from helper.models import RunState
    from helper.runs import save_state, set_step, write_json
    from helper.tracker import repo as tracker_repo
    from helper.tracker.commands import open_db

    (repo / "data" / "profile.yaml").write_text(SAMPLE, encoding="utf-8")
    paths = Paths(repo)
    cfg = load_config(paths)
    folder, resume = paths.runs / run_id, paths.resumes / run_id / "AlexExample_Resume.pdf"
    folder.mkdir(parents=True)
    resume.parent.mkdir(parents=True)
    resume.write_bytes(b"%PDF-1.4 test")
    write_json(folder / "job.json", JOB.model_dump(mode="json"))
    write_json(folder / "answers_plan.json", {"answers": []})
    conn = open_db(paths, cfg)
    app_id = tracker_repo.insert(conn, company="Mockco", role_title="Software Engineer Intern", job_url=POSTING, run_id=run_id,
                                 resume_path=f"resumes/{run_id}/AlexExample_Resume.pdf")
    conn.commit()
    conn.close()
    state = RunState(run_id=run_id, created_at="now", command="apply", url=POSTING, application_id=app_id,
                     options={"run": {"projects_per_resume": 5, "bullets_per_item": 2, "grad_date": "May 2027"},
                              "submit_mode": mode, "result": {"pdf": f"resumes/{run_id}/AlexExample_Resume.pdf"}})
    set_step(state, "answers", "done")
    save_state(paths, state)
    monkeypatch.setattr(apply, "_context", lambda *args: _answers(resume))  # no master list here
    monkeypatch.setattr(apply, "_history", lambda *args: ([], []))
    return paths, cfg, run_id, app_id


def _university(monkeypatch: pytest.MonkeyPatch, site: Site) -> dict[str, Any]:
    """The university browser as apply.py meets it: a real Chromium on the mock site, with a tab of his own open."""
    seen: dict[str, Any] = {"opened": 0}

    @contextmanager
    def attached(paths: Any, cfg: Any, url: Optional[str] = None) -> Iterator[Any]:
        playwright_api = pytest.importorskip("playwright.sync_api")
        with playwright_api.sync_playwright() as pw:
            try:
                browser = pw.chromium.launch(headless=True, args=OFFLINE)
            except Exception as exc:
                pytest.skip(f"Chromium isn't installed: {exc}")
            context = browser.new_context()
            theirs = serve(context, site)
            seen["opened"] += 1
            yield context
            seen["left"] = [p is theirs for p in context.pages]
            browser.close()

    monkeypatch.setattr(uni, "attached", attached)
    return seen


def test_a_fill_works_in_the_university_browser_and_waits_for_his_click(repo: Path, monkeypatch: pytest.MonkeyPatch,
                                                                       capsys: pytest.CaptureFixture[str]) -> None:
    from helper import apply
    from helper.tracker import repo as tracker_repo
    from helper.tracker.commands import open_db

    paths, cfg, run_id, app_id = _run(repo, monkeypatch)
    site = Site(mock={"documents": [1]})
    seen = _university(monkeypatch, site)
    monkeypatch.setenv("WORKDAY_EMAIL", "alex@mockmail.test")
    monkeypatch.setenv("WORKDAY_PASSWORD", "not-a-real-password-1")
    contexts: list[Any] = []
    flow_of = hs.run_flow

    def run_flow(page: Any, ctx: Any) -> Any:
        contexts.append(ctx)
        out = flow_of(page, ctx)
        assert not site.sent  # helper's part is over, in auto mode too
        page.evaluate("() => setTimeout(() => document.querySelector('.send').click(), 900)")  # he clicks Submit
        return out

    monkeypatch.setattr(hs, "run_flow", run_flow)
    outcome = apply.fill_run(paths, cfg, run_id, wait_minutes=0.4, poll_seconds=0.2)
    assert outcome.status == "applied" and len(site.sent) == 1, outcome.message
    assert contexts[0].credentials is None and contexts[0].from_email is None and not contexts[0].submit
    assert seen["left"] == [True]  # only helper's own tab is closed
    said = capsys.readouterr().out
    assert "Submit button, which is always yours on Handshake" in said and "Auto-submit" not in said
    conn = open_db(paths, cfg)
    row = tracker_repo.get(conn, app_id)
    today = json.loads(tracker_repo.get_state(conn, "filled_today:handshake") or "{}")
    conn.close()
    assert row["status"] == "applied" and today["runs"] == [run_id]
    assert (paths.runs / run_id / "hs_page_1.html").is_file() and (paths.runs / run_id / "filled.png").is_file()


def test_his_word_to_submit_doesnt_reach_handshake(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from helper import apply

    paths, cfg, run_id, _ = _run(repo, monkeypatch)
    seen = _university(monkeypatch, Site())
    with pytest.raises(NeedsUser, match="never clicks Submit on Handshake"):
        apply.fill_run(paths, cfg, run_id, vatsal_submit=True)
    assert seen["opened"] == 0
    assert "you click Submit Application" in apply.fill_run(paths, cfg, run_id, dry_run=True).message


def test_the_days_limit_counts_each_run_once(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from helper import apply

    paths, cfg, run_id, _ = _run(repo, monkeypatch)
    cfg.university_daily_limit = {"handshake": 2}
    seen = _university(monkeypatch, Site(jobs={}))  # its posting is closed
    assert "posting is closed" in apply.fill_run(paths, cfg, run_id, wait_minutes=0.05, poll_seconds=0.2).message
    apply._take_a_turn(paths, cfg, "run-a", "handshake")  # nothing was filled above, so that one didn't count
    apply._take_a_turn(paths, cfg, "run-a", "handshake")  # a second window of one run isn't a second application
    give_back = apply._take_a_turn(paths, cfg, "run-b", "handshake")
    with pytest.raises(NeedsUser, match="filled 2 Handshake application"):
        apply.fill_run(paths, cfg, run_id)
    assert seen["opened"] == 1
    give_back()
    apply._take_a_turn(paths, cfg, run_id, "handshake")
    cfg.university_daily_limit = {}
    apply._take_a_turn(paths, cfg, "run-c", "handshake")  # no limit


@pytest.mark.parametrize("known", [False, True], ids=["not in the tracker", "in the tracker already"])
def test_a_posting_he_applied_to_there_himself_is_logged(repo: Path, monkeypatch: pytest.MonkeyPatch, known: bool) -> None:
    from helper import apply
    from helper.tracker import repo as tracker_repo
    from helper.tracker.commands import open_db

    paths, cfg, run_id, app_id = _run(repo, monkeypatch)
    conn = open_db(paths, cfg)
    if known:
        tracker_repo.insert(conn, company="Mockco", role_title="Software Engineer Intern", status="applied",
                            job_url=f"{POSTING}?ref=mail", date_applied="2026-12-15")
    conn.commit()
    conn.close()
    _university(monkeypatch, Site(jobs={"12345678": posting(applied="December 15, 2026")}))
    outcome = apply.fill_run(paths, cfg, run_id, wait_minutes=0.05, poll_seconds=0.2)
    assert "already applied to this posting on 2026-12-15" in outcome.message
    conn = open_db(paths, cfg)
    row = tracker_repo.get(conn, app_id)
    conn.close()
    assert row["status"] == ("skipped" if known else "applied")
    assert known or row["date_applied"] == "2026-12-15"


def test_the_sends_pattern_reads_both_ways_a_request_names_itself() -> None:
    for body in ('{"operationName":"CreateJobApplication","variables":{}}', '{"operationName": "ConfirmExternalApply"}',
                 '{"query":"mutation WithdrawApplication($id: ID!) { x }"}'):
        assert hs._SENDS_RE.search(body)
    for body in ('{"operationName":"GetJobDetailsUserData","query":"query GetJobDetailsUserData { jobApplications }"}',
                 '{"operationName":"UploadDocument","query":"mutation UploadDocument { x }"}'):
        assert not hs._SENDS_RE.search(body)
    assert re.match(r"\w", hs.SITE)
