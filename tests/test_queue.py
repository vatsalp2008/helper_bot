"""The job hunt's list (2026-11-16): postings move along as runs go, and leave once sent."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from helper import hunt
from helper.config import Paths, load_config
from helper.tracker import queue
from helper.tracker.commands import open_db
from helper.tracker.repo import insert as insert_application

URL = "https://job-boards.greenhouse.io/acme/jobs/1"


def _setup(repo: Path):  # type: ignore[no-untyped-def]
    paths = Paths(repo)
    cfg = load_config(paths)
    conn = open_db(paths, cfg)
    queue.add(conn, url=URL + "?gh_src=x", company="Acme", title="Software Engineer Intern", location="New York, NY",
              ats="greenhouse", source="greenhouse", job_id="1")
    conn.commit()
    conn.close()
    return paths, cfg


def _row(paths: Paths, cfg, key: str = URL):  # type: ignore[no-untyped-def]
    conn = open_db(paths, cfg)
    try:
        return queue.find(conn, key)
    finally:
        conn.close()


def test_a_listed_posting_moves_along_and_leaves_once_sent(repo: Path) -> None:
    paths, cfg = _setup(repo)
    assert _row(paths, cfg)["status"] == "queued"  # stored without tracking parameters
    state = SimpleNamespace(run_id="r1", application_id=11, options={"eligibility": {"flags": []}})
    hunt.on_run_started(paths, cfg, URL, state)
    assert (_row(paths, cfg)["status"], _row(paths, cfg)["run_id"]) == ("applying", "r1")
    hunt.on_fill_message(paths, cfg, "r1", "My Information: filling 14 question(s).")
    assert _row(paths, cfg)["status"] == "applying"  # progress isn't a stop
    hunt.on_fill_message(paths, cfg, "r1", "A CAPTCHA is showing: solve it in the browser window.")
    row = _row(paths, cfg)
    assert row["status"] == "needs_you" and "CAPTCHA" in row["reason"]
    # Wurl (2026-11-20): the question under the heading is what's waiting
    # an assessment step (Dollar Tree, 2027-01-01): the message's second line, the page's text, stays off the list
    hunt.on_fill_message(paths, cfg, "r1", "Mockco wants its own assessment test before the application goes on, and the "
                         "test is yours: take it in the window.\nThe page says: \"Alex Example\"")
    row = _row(paths, cfg)
    assert row["status"] == "needs_you" and "assessment test" in row["reason"] and "Alex" not in row["reason"]
    hunt.on_fill_message(paths, cfg, "r1", "Only you can answer these; fill them in the window:\n"
                                           "  How many hours per week would you be available?")
    assert _row(paths, cfg)["reason"] == ("Only you can answer these; fill them in the window: How many hours per "
                                          "week would you be available?")
    hunt.on_fill_message(paths, cfg, "r1", "A CAPTCHA is showing: solve it in the browser window.")
    text = (paths.exports / hunt.QUEUE_MD).read_text(encoding="utf-8")
    assert "Needs you" in text and "Acme" in text and "CAPTCHA" in text
    hunt.on_fill_outcome(paths, cfg, "r1", 11, "confirmed")
    assert _row(paths, cfg) is None  # sent: off the list
    assert "Nothing on the list" in (paths.exports / hunt.QUEUE_MD).read_text(encoding="utf-8")


def test_ineligible_runs_are_skipped_and_unclear_submits_wait_for_vatsal(repo: Path) -> None:
    paths, cfg = _setup(repo)
    blocked = SimpleNamespace(run_id="r2", application_id=None, options={"eligibility": {"flags": [
        {"level": "blocker", "message": "It requires U.S. citizenship."}]}})
    hunt.on_run_started(paths, cfg, URL, blocked)
    row = _row(paths, cfg)
    assert row["status"] == "skipped" and "citizenship" in row["reason"]
    hunt.on_fill_outcome(paths, cfg, "r2", 12, "unverified")
    assert _row(paths, cfg)["status"] == "needs_you" and "check it was sent" in _row(paths, cfg)["reason"]
    # HPE (2026-11-19): a posting taken down leaves the open windows for good
    hunt.on_fill_outcome(paths, cfg, "r2", 12, "posting_closed", "posting closed: the site says 'gone'")
    assert (_row(paths, cfg)["status"], _row(paths, cfg)["reason"]) == ("skipped", "posting closed: the site says 'gone'")


def test_marking_applied_and_resume_only_runs(repo: Path) -> None:
    paths, cfg = _setup(repo)
    state = SimpleNamespace(run_id="r3", application_id=13, options={})
    hunt.on_run_started(paths, cfg, URL, state)
    hunt.on_resume_ready(paths, cfg, "r3")
    row = _row(paths, cfg)
    assert row["status"] == "ready_for_you" and "helper assist r3" in row["reason"]
    conn = open_db(paths, cfg)
    try:
        hunt.on_marked(paths, conn, 13, "applied")
        assert queue.find(conn, URL) is None
        assert queue.add(conn, url="https://x.test/2", company="B", title="T") is not None
        assert queue.add(conn, url="https://x.test/2", company="B", title="T") is None  # already listed
    finally:
        conn.close()


def test_a_link_listed_without_details_takes_its_runs_details(repo: Path) -> None:  # Akuna, Disney, 2026-11-18
    paths, cfg = _setup(repo)
    link = "https://akunacapital.com/careers/job/8018853/?gh_jid=8018853"
    hunt.add(paths, cfg, [link], fetch=lambda url: {})  # its site couldn't be read
    assert (_row(paths, cfg, link)["company"], _row(paths, cfg, link)["title"]) == ("?", "?")
    (paths.runs / "r5").mkdir(parents=True)
    (paths.runs / "r5" / "job.json").write_text(json.dumps({
        "company": "Akuna Capital", "role_title": "Software Engineer Intern - Python, Summer 2027",
        "location": "Chicago, IL", "ats": "greenhouse", "job_id": "8018853"}), encoding="utf-8")
    hunt.on_run_started(paths, cfg, link, SimpleNamespace(run_id="r5", application_id=None, options={}))
    row = _row(paths, cfg, link)
    assert (row["company"], row["title"], row["location"]) == (
        "Akuna Capital", "Software Engineer Intern - Python, Summer 2027", "Chicago, IL")
    # a row the search named keeps its own details
    (paths.runs / "r6").mkdir()
    (paths.runs / "r6" / "job.json").write_text(json.dumps({"company": "Acme Corp", "role_title": "Other"}),
                                                encoding="utf-8")
    hunt.on_run_started(paths, cfg, URL, SimpleNamespace(run_id="r6", application_id=None, options={}))
    assert (_row(paths, cfg)["company"], _row(paths, cfg)["title"]) == ("Acme", "Software Engineer Intern")


def test_a_link_listed_after_its_run_started_takes_its_runs_details(repo: Path) -> None:  # Moderna, 2026-11-23
    paths, cfg = _setup(repo)
    link = "https://careers.example.com/job/abc-123/data-analyst/"
    (paths.runs / "r7").mkdir(parents=True)
    (paths.runs / "r7" / "job.json").write_text(json.dumps({
        "url": link + "?utm_source=x", "company": "Example Co", "role_title": "Data Analyst",
        "location": "New York, NY", "ats": "generic"}), encoding="utf-8")
    (paths.runs / "r7" / "state.json").write_text(json.dumps({"application_id": 42}), encoding="utf-8")
    hunt.add(paths, cfg, [link])
    row = _row(paths, cfg, link)
    assert (row["company"], row["title"], row["run_id"], row["application_id"]) == (
        "Example Co", "Data Analyst", "r7", 42)


def test_a_link_without_the_job_id_query_takes_its_runs_details(repo: Path) -> None:  # Asana, 2026-12-13
    paths, cfg = _setup(repo)
    (paths.runs / "r8").mkdir(parents=True)
    (paths.runs / "r8" / "job.json").write_text(json.dumps({
        "url": "https://asana.com/jobs/apply/8443370?gh_jid=8443370", "company": "Asana",
        "role_title": "Software Engineer Intern", "location": "Vancouver, BC", "ats": "greenhouse",
        "job_id": "8443370"}), encoding="utf-8")

    def no_fetch(url: str) -> dict:
        raise AssertionError("the run has the details")

    link = "https://asana.com/jobs/apply/8443370"
    hunt.add(paths, cfg, [link], status="skipped", reason="you skipped it", fetch=no_fetch)
    row = _row(paths, cfg, link)
    assert (row["company"], row["title"], row["location"], row["run_id"], row["status"]) == (
        "Asana", "Software Engineer Intern", "Vancouver, BC", "r8", "skipped")


def test_a_posting_listed_under_another_link_is_not_queued_twice(repo: Path) -> None:  # Toll Brothers, 2027-01-01
    paths, cfg = _setup(repo)
    built = "https://jobs-acme.icims.com/jobs/26870/job?mobile=true&needsRedirect=false"
    other = "https://jobs-acme.icims.com/jobs/26870/2027-internship-program%3a-software-engineering-intern/job"
    hunt.add(paths, cfg, [built], fetch=lambda url: {"company": "Acme Homes", "title": "SWE Intern", "ats": "icims"})

    def no_fetch(url: str) -> dict:
        raise AssertionError("it's on the list already")

    [line] = hunt.add(paths, cfg, [other], fetch=no_fetch)
    assert line.startswith("already listed: Acme Homes | SWE Intern (the same posting as #")
    assert "queued, under another link" in line and built in line
    conn = open_db(paths, cfg)
    try:
        assert queue.find(conn, other) is None
    finally:
        conn.close()
    # another job on that site, and the same number on another company's, are postings of their own
    for link in ("https://jobs-acme.icims.com/jobs/26871/job", "https://jobs-other.icims.com/jobs/26870/job"):
        assert hunt.add(paths, cfg, [link], fetch=lambda url: {})[0].startswith("added")
    # --skip still records the link it's given, and leaves the built one alone
    hunt.add(paths, cfg, [other], status="skipped", reason="the same job", fetch=lambda url: {})
    assert (_row(paths, cfg, other)["status"], _row(paths, cfg, built)["status"]) == ("skipped", "queued")


def test_same_posting_needs_the_same_id() -> None:
    same = hunt._same_posting
    assert same("https://asana.com/jobs/apply/8443370", "https://asana.com/jobs/apply/8443370?gh_jid=8443370")
    assert same("https://www.example.com/jobs/1/", "http://example.com/jobs/1?utm_source=x")
    # a careers page that lists many postings by their ids isn't any one of them
    assert not same("https://example.com/careers", "https://example.com/careers?gh_jid=8443370")
    assert not same("https://example.com/careers?gh_jid=1", "https://example.com/careers?gh_jid=2")
    assert not same("https://asana.com/jobs/apply/8443370", "https://asana.com/jobs/apply/8443371?gh_jid=8443371")


def test_a_link_with_no_run_reads_its_details_from_the_site(repo: Path) -> None:  # Genius Sports, 2026-12-13
    paths, cfg = _setup(repo)
    link = "https://job-boards.greenhouse.io/geniussports/jobs/7777777"
    asked: list[str] = []

    def fetch(url: str) -> dict:
        asked.append(url)
        return {"company": "Genius Sports", "title": "Summer Engineering Internship", "location": "London",
                "ats": "greenhouse", "source": "greenhouse", "job_id": "7777777"}

    hunt.add(paths, cfg, [link + "?gh_src=abc"], status="skipped", reason="wants 2028 graduates", fetch=fetch)
    row = _row(paths, cfg, link)
    assert asked == [link]
    assert (row["company"], row["title"], row["job_id"], row["status"]) == (
        "Genius Sports", "Summer Engineering Internship", "7777777", "skipped")
    # a link already listed with its details isn't read again
    hunt.add(paths, cfg, [URL], fetch=fetch)
    assert asked == [link]


def test_a_posting_left_out_by_its_title_is_listed_with_its_name(repo: Path) -> None:  # Handshake, 2027-01-02
    from helper.find import NEAR_FILE

    paths, cfg = _setup(repo)
    link, other = "https://app.joinhandshake.com/jobs/123", "https://job-boards.greenhouse.io/acme/jobs/9"
    folder = paths.runs / "find-20270102-071901"
    folder.mkdir(parents=True)
    (folder / "candidates.json").write_text("[]", encoding="utf-8")
    (folder / NEAR_FILE).write_text(json.dumps([
        {"why": "no field word", "company": "Mockmen Life", "title": "Product Owner Intern", "location": "Omaha, NE",
         "posted_at": "2027-01-02", "source": "handshake search", "url": link + "?utm_source=x"},
        {"why": "blocked: iii", "company": "acme", "title": "Intern III", "location": "", "url": other}]), encoding="utf-8")
    [line] = hunt.add(paths, cfg, [link], fetch=lambda url: {})  # a site not read without a browser
    row = _row(paths, cfg, link)
    assert line == "added: Mockmen Life | Product Owner Intern"
    assert (row["company"], row["title"], row["location"], row["status"]) == (
        "Mockmen Life", "Product Owner Intern", "Omaha, NE", "queued")
    # what the posting's own site says comes first
    hunt.add(paths, cfg, [other], status="skipped", reason="senior", fetch=lambda url: {
        "company": "Acme", "title": "Software Engineer III", "location": None, "ats": "greenhouse"})
    row = _row(paths, cfg, other)
    assert (row["company"], row["title"], row["ats"]) == ("Acme", "Software Engineer III", "greenhouse")


def test_only_sites_read_without_a_browser_are_fetched(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import helper.adapters as adapters
    from helper.adapters import generic, greenhouse
    from helper.errors import NeedsUser

    def browser_only(url: str, purpose: str = "apply"):  # type: ignore[no-untyped-def]
        return generic

    monkeypatch.setattr(adapters, "adapter_for", browser_only)
    monkeypatch.setattr(generic, "fetch_job", lambda url: (_ for _ in ()).throw(AssertionError("no browser")))
    assert hunt._fetched("https://careers.example.com/job/1") == {}

    def closed(url: str):  # type: ignore[no-untyped-def]
        raise NeedsUser("This posting is closed.")

    monkeypatch.setattr(adapters, "adapter_for", lambda url, purpose="apply": greenhouse)
    monkeypatch.setattr(greenhouse, "fetch_job", closed)
    assert hunt._fetched("https://job-boards.greenhouse.io/x/jobs/1") == {}


def test_marking_applied_finds_a_posting_listed_by_its_run_only(repo: Path) -> None:
    # Airbnb and apexanalytix (2026-11-18): listed before their applications existed, so the rows held only the run
    paths, cfg = _setup(repo)
    hunt.on_run_started(paths, cfg, URL, SimpleNamespace(run_id="r4", application_id=None, options={}))
    conn = open_db(paths, cfg)
    try:
        app_id = insert_application(conn, company="Acme", role_title="Software Engineer Intern", run_id="r4")
        conn.commit()
        assert queue.find(conn, URL)["application_id"] is None
        hunt.on_marked(paths, conn, app_id, "applied")
        assert queue.find(conn, URL) is None
    finally:
        conn.close()


def test_the_web_page_record_shows_postings_only_and_recent_skips(repo: Path) -> None:
    paths, cfg = _setup(repo)
    conn = open_db(paths, cfg)
    try:
        queue.add(conn, url="https://x.test/old", company="Old", title="Intern", status="skipped", reason="ineligible")
        conn.execute("UPDATE postings SET updated_at = '2026-01-01T00:00:00+00:00' WHERE url = 'https://x.test/old'")
        queue.set_note(conn, "12 found, 9 applied, 2 need you")
        doc = queue.page_doc(conn)
        assert [r["company"] for r in doc["rows"]] == ["Acme"]  # the old skip stays in the database, off the page
        assert set(doc["rows"][0]) <= {"company", "title", "location", "url", "ats", "status", "reason", "run_id",
                                       "posted_at", "updated_at"}
        assert "12 found" in doc["note"]
        urls, _ = queue.known(conn)
        assert "https://x.test/old" in urls  # so a search doesn't bring it back
    finally:
        conn.close()


def test_find_skips_a_posting_whose_full_title_fails_the_filters(repo: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from helper import find

    paths = Paths(repo)
    cfg = load_config(paths)
    feed = find.Found(url="https://jobs.smartrecruiters.com/Acme/744000000000003", company="Acme",
                      title="Forward Deployed Engineer Intern", location="Santa Clara, CA", ats="smartrecruiters",
                      source="list", how="you apply")
    monkeypatch.setattr(find, "search", lambda *a, **k: ([feed], find.Sources()))

    def check(paths, cfg, found, limit):  # type: ignore[no-untyped-def]
        found[0].title = "Associate Forward Deployed Engineer Intern (MBA Summer 2027)"
        found[0].eligibility = {"recommendation": "build", "blockers": [], "warnings": []}
    monkeypatch.setattr(find, "check_all", check)
    out = hunt.find_command(paths, cfg, 24, 10)
    assert "Ineligible (on the list as skipped): 1" in out
    conn = open_db(paths, cfg)
    try:
        assert queue.find(conn, feed.url)["status"] == "skipped"
    finally:
        conn.close()


def test_a_page_title_that_only_leaves_out_the_field_keeps_the_posting(repo: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # Aon (2026-11-23): the list said "Early Careers Health Analytics Specialist", the iCIMS page "Early Careers:
    # Health Specialist", and the search skipped a data science role as not a fit
    from helper import find

    paths = Paths(repo)
    cfg = load_config(paths)
    aon = find.Found(url="https://jobs.aon.com/jobs/113794?icims=1&lang=en-us", company="Aon",
                     title="Early Careers Health Analytics Specialist", location="Chicago, IL; Atlanta, GA",
                     ats="icims", source="list", how="helper fills")
    vague = find.Found(url="https://jobs.acme.test/jobs/2", company="Acme", title="Early Careers Specialist",
                       location="Chicago, IL", ats="icims", source="list", how="helper fills")
    monkeypatch.setattr(find, "search", lambda *a, **k: ([aon, vague], find.Sources()))

    def check(paths, cfg, found, limit):  # type: ignore[no-untyped-def]
        found[0].title = "Early Careers: Health Specialist"
        for f in found:
            f.eligibility = {"recommendation": "build", "blockers": [], "warnings": []}
    monkeypatch.setattr(find, "check_all", check)
    out = hunt.find_command(paths, cfg, 24, 10)
    assert "Ineligible (on the list as skipped): 1" in out  # only the posting neither title puts in the field
    conn = open_db(paths, cfg)
    try:
        assert queue.find(conn, aon.url) is None
        assert queue.find(conn, vague.url)["status"] == "skipped"
    finally:
        conn.close()


def test_a_page_location_that_only_leaves_out_the_state_keeps_the_posting(repo: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # TQL (2026-11-25): the list said "Cincinnati, OH", the Avature page "Cincinnati", and the search skipped its
    # Software Development Intern as not a fit. A page that names a place abroad still skips the posting.
    from helper import find

    paths = Paths(repo)
    cfg = load_config(paths)
    tql = find.Found(url="https://tql.avature.net/en_US/TQLexternalcareers/JobDetail/19763", company="TQL",
                     title="Software Development Intern (Summer 2027)", location="Cincinnati, OH", ats="avature",
                     source="list", how="helper fills")
    abroad = find.Found(url="https://acme.avature.net/en_US/careers/JobDetail/2", company="Acme",
                        title="Software Engineering Intern", location="Remote", ats="avature", source="list",
                        how="helper fills")
    monkeypatch.setattr(find, "search", lambda *a, **k: ([tql, abroad], find.Sources()))

    def check(paths, cfg, found, limit):  # type: ignore[no-untyped-def]
        found[0].location = "Cincinnati"
        found[1].location = "Toronto"
        for f in found:
            f.eligibility = {"recommendation": "build", "blockers": [], "warnings": []}
    monkeypatch.setattr(find, "check_all", check)
    out = hunt.find_command(paths, cfg, 24, 10)
    assert "Ineligible (on the list as skipped): 1" in out
    conn = open_db(paths, cfg)
    try:
        assert queue.find(conn, tql.url) is None
        assert queue.find(conn, abroad.url)["status"] == "skipped"
    finally:
        conn.close()


def test_a_network_hiccup_leaves_a_posting_unchecked_not_skipped(  # Nelnet's SSLError, 2026-11-17
        repo: Path, sample_profile_text: str, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from helper import apply as apply_mod
    from helper import find
    from helper.convert import run_convert
    from helper.errors import HelperError

    (repo / "data" / "profile.yaml").write_text(sample_profile_text, encoding="utf-8")
    paths = Paths(repo)
    cfg = load_config(paths)
    run_convert(paths, cfg)
    flaky = find.Found(url="https://nelnet.wd1.myworkdayjobs.com/x/job/Lincoln-NE/Intern---Data-Analytics_R1",
                       company="nelnet", title="Intern - Data Analytics", location="Lincoln, NE", ats="workday",
                       source="workday", how="helper fills")
    closed = find.Found(url="https://acme.wd1.myworkdayjobs.com/x/job/Remote/Data-Intern_R2", company="acme",
                        title="Data Intern", location="Remote", ats="workday", source="workday", how="helper fills")

    def fetch(url: str, purpose: str = "apply"):  # type: ignore[no-untyped-def]
        if "nelnet" in url:
            raise HelperError("Couldn't reach Workday (SSLError). Check your internet connection and try again.")
        raise HelperError("Workday says this posting no longer takes applications")
    monkeypatch.setattr(apply_mod, "fetch_job", fetch)
    monkeypatch.setattr(find, "search", lambda *a, **k: ([flaky, closed], find.Sources()))
    out = hunt.find_command(paths, cfg, 24, 10)
    assert "Ineligible (on the list as skipped): 1" in out
    assert "couldn't read it: Couldn't reach Workday (SSLError)" in out
    conn = open_db(paths, cfg)
    try:
        assert queue.find(conn, flaky.url) is None  # not on the list: the next search checks it again
        assert queue.find(conn, closed.url)["status"] == "skipped"
    finally:
        conn.close()
    # MTA and Whisker, 2026-12-15: an outage made a company page fail with Chromium's own error, not "couldn't reach"
    assert find.TRANSIENT.search("Page.goto: net::ERR_INTERNET_DISCONNECTED at https://jobs.jobvite.com/x/job/1")
    assert find.TRANSIENT.search("Page.goto: net::ERR_NAME_NOT_RESOLVED at https://example.invalid/")
    assert not find.TRANSIENT.search("Workday says this posting no longer takes applications")


def test_apply_manually_is_its_own_group(repo: Path) -> None:  # Vatsal, 2026-11-17: Boston Scientific
    paths, cfg = _setup(repo)
    conn = open_db(paths, cfg)
    try:
        assert queue.set_status(conn, URL, "apply_manually", "Submit clicked, no confirmation: apply on their site")
        conn.commit()
        text = queue.render_markdown(conn)
        assert "## Apply manually (on the company's own site) (1)" in text or "Apply manually (on the company's own site)" in text
        assert [r["status"] for r in queue.page_doc(conn)["rows"]] == ["apply_manually"]
    finally:
        conn.close()


@pytest.mark.parametrize("ats, link, name", [
    ("lever", "https://jobs.lever.co/acme/1234", "Lever"),  # Vatsal, 2026-11-17: Lever by hand for now
    ("workable", "https://apply.workable.com/acme/j/AB12CD34EF", "Workable"),  # no submit ever got through (2027-01-02)
])
def test_a_built_run_on_a_site_that_refuses_helper_goes_to_apply_manually(repo: Path, ats: str, link: str,
                                                                          name: str) -> None:
    paths, cfg = _setup(repo)
    conn = open_db(paths, cfg)
    try:
        queue.add(conn, url=link, company="Acme", title="Data Intern", ats=ats, source="list: x")
        assert queue.link_run(conn, link, "run-by-hand")
        conn.commit()
    finally:
        conn.close()
    hunt.on_resume_ready(paths, cfg, "run-by-hand")
    row = _row(paths, cfg, "run-by-hand")
    assert row["status"] == "apply_manually" and "helper assist run-by-hand" in row["reason"]
    assert row["reason"].startswith(f"{name}'s bot check")
    from helper.find import YOU_APPLY

    assert ats in YOU_APPLY


def test_sites_he_applies_on_himself() -> None:
    from helper.find import YOU_APPLY

    assert "lever" in YOU_APPLY and "ukg" in YOU_APPLY  # UKG: Apply needs an account (rule 8)
    assert "adp" in YOU_APPLY  # ADP: its page form is the talent community sign-up (2026-12-20)
    assert "clearcompany" in YOU_APPLY  # its three-page wizard isn't read yet (2026-12-26)
    assert "dayforce" in YOU_APPLY  # an account before the form (2026-12-31)


def test_a_window_closed_while_a_flow_waits_shows_on_the_list(repo: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # Constellation, Sheetz and Epsilon (2026-11-20): Vatsal closed iCIMS windows that waited for him. helper stopped
    # with "The browser window was closed" and the list still said "Paused for you" about windows that were gone
    import pytest

    pytest.importorskip("playwright.sync_api")
    from helper import apply
    from helper.adapters import oracle
    from helper.answers import AnswerPlan
    from helper.models import Job, RunState
    from helper.runs import save_state, set_step, write_json

    paths, cfg = _setup(repo)
    fixtures = Path(__file__).resolve().parent / "fixtures"
    (repo / "data" / "profile.yaml").write_text((fixtures / "profile_sample.yaml").read_text(encoding="utf-8"),
                                                encoding="utf-8")
    run_id = "20261120-010000-acme-software-engineer-intern"
    folder = paths.runs / run_id
    folder.mkdir(parents=True)
    pdf = paths.resumes / run_id / "AlexExample_Resume.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-1.4 test")
    job = Job(url=URL, ats="icims", company="Acme", role_title="Software Engineer Intern", description_text="x",
              source="page", fetched_at="now", apply_url=(fixtures / "oracle_apply.html").resolve().as_uri())
    write_json(folder / "job.json", job.model_dump(mode="json"))
    write_json(folder / "answers_plan.json", AnswerPlan(answers=[]).model_dump(mode="json"))
    conn = open_db(paths, cfg)
    app_id = insert_application(conn, company="Acme", role_title="Software Engineer Intern", job_url=URL, run_id=run_id,
                                resume_path=f"resumes/{run_id}/AlexExample_Resume.pdf")
    conn.commit()
    conn.close()
    state = RunState(run_id=run_id, created_at="now", command="apply", url=URL, application_id=app_id,
                     options={"run": {"projects_per_resume": 5, "bullets_per_item": 2, "grad_date": "May 2027"},
                              "result": {"pdf": f"resumes/{run_id}/AlexExample_Resume.pdf"}})
    set_step(state, "answers", "done")
    save_state(paths, state)
    hunt.on_run_started(paths, cfg, URL, SimpleNamespace(run_id=run_id, application_id=app_id,
                                                         options={"eligibility": {"flags": []}}))

    def run_flow(page, ctx):  # type: ignore[no-untyped-def]
        ctx.say("Paused for you: iCIMS is showing a CAPTCHA check. Solve it in the window; helper never does (rule 6).")
        page.close()  # Vatsal closes the window while helper waits
        page.wait_for_timeout(200)

    fake = SimpleNamespace(FlowContext=oracle.FlowContext, run_flow=run_flow, is_submit_request=lambda url, method: False)
    monkeypatch.setattr("helper.adapters.adapter_for", lambda url: fake)
    monkeypatch.setattr(apply, "_context", lambda *args: SimpleNamespace(approved=None))  # no master list here
    monkeypatch.setattr(apply, "_history", lambda *args: ([], []))
    outcome = apply.fill_run(paths, cfg, run_id, headless=True, wait_minutes=0.1, poll_seconds=0.2)
    assert outcome.status == "filled" and "the browser was closed" in outcome.message, outcome.message
    # Garmin (2026-11-22): closed at the CAPTCHA before anything was filled, so the row is still 'drafted'
    assert "The application stays 'drafted'." in outcome.message, outcome.message
    row = _row(paths, cfg)
    assert row["status"] == "needs_you" and "Paused" not in row["reason"], row["reason"]
    assert "the window was closed" in row["reason"] and f"helper fill {run_id} --keep-open" in row["reason"]


def test_a_placeholder_company_takes_the_name_its_run_read(repo: Path) -> None:  # UKG's CAS posting, 2026-11-20
    paths = Paths(repo)
    cfg = load_config(paths)
    conn = open_db(paths, cfg)
    queue.add(conn, url=URL, company="Unknown", title="2027 Technology Summer Intern", location="Columbus, OH",
              ats="ukg", source="list")
    assert queue.fill_details(conn, URL, company="CAS")
    assert queue.find(conn, URL)["company"] == "CAS"
    assert queue.fill_details(conn, URL, company="Someone Else")  # a real name, once there, stays
    assert queue.find(conn, URL)["company"] == "CAS"
    conn.close()


def test_a_page_that_names_no_employer_takes_the_list_company(repo: Path) -> None:
    # UKG boards without a footer link (Werner, AFL, Encore, 2026-11-20) came out "Unknown", which the letter would use
    from helper.models import Job

    paths, cfg = _setup(repo)
    url = "https://recruiting2.ultipro.com/WER1000WERE/JobBoard/9cc9/OpportunityDetail?opportunityId=48ee"
    conn = open_db(paths, cfg)
    try:
        queue.add(conn, url=url, company="Werner Electric Supply", title="AI Intern (Summer 2027)", ats="ukg",
                  source="list")
        conn.commit()
    finally:
        conn.close()
    page = Job(url=url, ats="generic", company="Unknown", role_title="AI Intern (Summer 2027)", description_text="x",
               source="browser", fetched_at="2026-11-20T17:50:00")
    assert hunt.named_job(paths, cfg, page, url).company == "Werner Electric Supply"
    assert hunt.named_job(paths, cfg, page, url, "Werner").company == "Werner"  # --company wins
    named = page.model_copy(update={"company": "Acuity"})
    assert hunt.named_job(paths, cfg, named, url).company == "Acuity"  # a page's own name stays
    assert hunt.named_job(paths, cfg, page, "https://example.com/not-listed").company == "Unknown"
    # a page whose title was only "Jobs" (TalentLink, 2026-12-20) takes the list's title; a real one stays
    untitled = page.model_copy(update={"role_title": "Unknown role"})
    assert hunt.named_job(paths, cfg, untitled, url).role_title == "AI Intern (Summer 2027)"
    retitled = page.model_copy(update={"role_title": "AI Engineering Intern"})
    assert hunt.named_job(paths, cfg, retitled, url).role_title == "AI Engineering Intern"


def test_a_site_down_for_maintenance_keeps_the_posting_for_a_later_fill(repo: Path) -> None:
    """Workday's maintenance on a Friday night (NVIDIA, 2026-12-04): nothing was filled, so the posting stays on the
    list for the next session, with what to run, instead of 'Filled 0 of 0 field(s).'"""
    paths, cfg = _setup(repo)
    hunt.on_run_started(paths, cfg, URL, SimpleNamespace(run_id="r4", application_id=14, options={}))
    hunt.on_fill_outcome(paths, cfg, "r4", 14, "site_down", "not filled yet: Workday is down for maintenance")
    row = _row(paths, cfg)
    assert (row["status"], row["reason"]) == ("applying", "not filled yet: Workday is down for maintenance")


def test_the_web_page_gets_only_the_rows_that_changed_since_the_last_upload(repo: Path) -> None:
    # Vatsal, 2026-12-11: the whole list in hunt/list grew too big for one write, so each posting is its own record
    paths, cfg = _setup(repo)
    conn = open_db(paths, cfg)
    try:
        queue.add(conn, url="https://x.test/b", company="Beta", title="Data Intern")
        state: dict = {"list_version": 241}
        first = queue.page_changes(conn, state)
        ops = [op for b in first["batches"] for op in b]
        rows = [op for op in ops if op["path"].startswith("hunt_rows/")]
        assert first["changed"] == len(rows) == 2 and all(op["op"] == "set" and "ifVersion" not in op for op in rows)
        assert set(rows[0]["data"]) == {"company", "title", "location", "url", "ats", "status", "reason", "run_id",
                                        "posted_at", "updated_at"}
        last = first["batches"][-1][-1]  # the note comes last, and clears the old whole-list rows once
        assert last["path"] == "hunt/list" and last["ifVersion"] == 241 and last["data"]["rows"] == {"__delete__": True}
        for batch in first["batches"]:
            queue.page_sent(state, batch, [1 if op["path"] != "hunt/list" else 242 for op in batch])
        assert len(state["rows"]) == 2 and state["list_version"] == 242 and state["list_rows_cleared"]

        nothing = queue.page_changes(conn, state)
        assert nothing["changed"] == 0 and nothing["batches"] == [[nothing["batches"][0][0]]]
        assert "rows" not in nothing["batches"][0][0]["data"]

        queue.set_status(conn, "https://x.test/b", "needs_you", "CAPTCHA")
        queue.remove(conn, URL)
        later = queue.page_changes(conn, state)
        ops = {op["path"]: op for op in later["batches"][0]}
        beta = next(k for k, op in ops.items() if op.get("data", {}).get("company") == "Beta")
        assert ops[beta]["op"] == "set" and ops[beta]["ifVersion"] == 1 and ops[beta]["data"]["reason"] == "CAPTCHA"
        gone = [op for op in ops.values() if op["op"] == "delete"]
        assert len(gone) == 1 and gone[0]["ifVersion"] == 1
        queue.page_sent(state, later["batches"][0], [2 if op["op"] == "set" else None for op in later["batches"][0]])
        assert len(state["rows"]) == 1
    finally:
        conn.close()


def test_the_page_batches_stay_under_one_writes_limit(repo: Path) -> None:
    paths, cfg = _setup(repo)
    conn = open_db(paths, cfg)
    try:
        for n in range(95):
            queue.add(conn, url=f"https://x.test/{n}", company=f"Co{n}", title="Intern")
        changes = queue.page_changes(conn, {})
        assert [len(b) for b in changes["batches"]] == [40, 40, 17]  # 96 rows, the hunt/list merge in the last
        assert "ifVersion" not in changes["batches"][-1][-1]  # no version known: the first write of hunt/list
        try:
            queue.page_sent({}, changes["batches"][0], [1])
        except ValueError as e:
            assert "1 version(s) for 40 op(s)" in str(e)
        else:
            raise AssertionError("a short versions list must be refused")
    finally:
        conn.close()
