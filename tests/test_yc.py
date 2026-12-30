"""YC and Wellfound (Vatsal, 2026-12-29: "do steps 1 and 2 for now, skip the platform filling").

`helper find` reads YC's hiring companies, their own boards and YC's own job pages; YC and Wellfound runs are resume
runs that end with a founder note and `helper assist`. Every company, slug and posting here is made up, and nothing is
fetched: the network is a fake `fetch` or session.
"""

from __future__ import annotations

import html
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import pytest
from typer.testing import CliRunner

from helper import find_yc
from helper.adapters import yc as yc_adapter
from helper.adapters import wellfound
from helper.cli import app
from helper.config import Paths, load_config
from helper.convert import run_convert
from helper.errors import EXIT_NEEDS_USER, EXIT_WAITING_FOR_CLAUDE, HelperError, NeedsUser, WaitingForClaude
from helper.find import Found, Sources, dedupe, real_company

NOW = datetime(2026, 12, 29, 20, 0, tzinfo=timezone.utc)
runner = CliRunner()


def company(slug: str, name: str, regions: list[str], status: str = "Active", hiring: bool = True) -> dict[str, Any]:
    return {"slug": slug, "name": name, "regions": regions, "status": status, "isHiring": hiring,
            "website": f"https://{slug}.example"}


# --------------------------------------------------------------------------- the company list


def test_the_hiring_list_keeps_active_companies_in_the_us_or_remote() -> None:
    raw = [company("quillo", "Quillo", ["United States of America", "America / Canada"]),
           company("fernwick", "Fernwick Labs", ["Europe", "Fully Remote"]),
           company("tamberly", "Tamberly", ["Canada", "America / Canada"]),
           company("ostrava-ai", "Ostrava AI", ["Europe", "Germany"]),  # not in the U.S., not remote
           company("brindle", "Brindle", ["United States of America"], status="Inactive"),
           company("corvane", "Corvane", ["Remote"], hiring=False),
           "not a company", {"slug": "", "name": "No Slug", "status": "Active", "regions": ["Remote"]}]
    kept = find_yc.us_hiring(raw)
    assert [c["slug"] for c in kept] == ["quillo", "fernwick", "tamberly"]
    assert kept[1] == {"slug": "fernwick", "name": "Fernwick Labs"}


def test_the_hiring_list_is_fetched_at_most_once_a_day() -> None:
    asked: list[str] = []

    def fetch(url: str) -> tuple[int, Any]:
        asked.append(url)
        return 200, [company("quillo", "Quillo", ["Remote"])]

    cache: dict[str, Any] = {}
    assert find_yc.company_list(cache, fetch, NOW) == [{"slug": "quillo", "name": "Quillo"}]
    assert find_yc.company_list(cache, fetch, NOW + timedelta(hours=20)) and len(asked) == 1
    find_yc.company_list(cache, fetch, NOW + timedelta(hours=25))
    assert len(asked) == 2 and asked[0] == find_yc.HIRING_URL
    # the mirror down: yesterday's list is kept
    assert find_yc.company_list(cache, lambda url: (503, None), NOW + timedelta(days=3)) == [
        {"slug": "quillo", "name": "Quillo"}]


# --------------------------------------------------------------------------- the company's own board


class FakeBoards:
    """Fake public feeds: {url: (status, body)}; anything else is a 404."""

    def __init__(self, answers: dict[str, tuple[int, Any]]) -> None:
        self.answers, self.asked = answers, []

    def __call__(self, url: str) -> tuple[int, Any]:
        self.asked.append(url)
        return self.answers.get(url, (404, None))


GH = "https://boards-api.greenhouse.io/v1/boards/{}/jobs"
ASHBY = "https://api.ashbyhq.com/posting-api/job-board/{}"
LEVER = "https://api.lever.co/v0/postings/{}?mode=json"


def test_candidate_slugs_come_in_order() -> None:
    assert find_yc.candidate_slugs({"slug": "fernwick", "name": "Fernwick Labs"}) == [
        "fernwick", "fernwicklabs", "fernwick-labs"]
    assert find_yc.candidate_slugs({"slug": "quillo", "name": "Quillo"}) == ["quillo"]
    assert find_yc.candidate_slugs({"slug": "orbit-and-co", "name": "Orbit & Co."}) == [
        "orbit-and-co", "orbitco", "orbit-co"]


def test_a_board_counts_only_with_jobs_and_a_greenhouse_name_that_matches() -> None:
    fetch = FakeBoards({
        ASHBY.format("quillo"): (200, {"jobs": [{"title": "Software Engineer Intern", "isListed": True}]}),
        GH.format("fernwick"): (200, {"jobs": [{"title": "Data Analyst", "company_name": "Fernwick Bakery"}]}),
        GH.format("fernwicklabs"): (200, {"jobs": [{"title": "Data Analyst", "company_name": "Fernwick Labs, Inc."}]}),
        LEVER.format("tamberly"): (200, []),  # a board with no jobs doesn't count
        ASHBY.format("tamberly"): (200, {"jobs": [{"title": "x", "isListed": False}]}),
    })
    companies = [{"slug": "quillo", "name": "Quillo"}, {"slug": "fernwick", "name": "Fernwick Labs"},
                 {"slug": "tamberly", "name": "Tamberly"}]
    boards, stopped = find_yc.probe(companies, fetch, workers=1)
    assert boards == {"quillo": "ashby:quillo", "fernwick": "greenhouse:fernwicklabs", "tamberly": None}
    assert stopped == []


def test_a_429_stops_that_host_and_leaves_its_companies_for_the_next_search() -> None:
    fetch = FakeBoards({GH.format("quillo"): (429, None), ASHBY.format("brindle"): (200, {"jobs": [{"title": "x"}]})})
    boards, stopped = find_yc.probe([{"slug": "quillo", "name": "Quillo"}, {"slug": "brindle", "name": "Brindle"}],
                                    fetch, workers=1)
    assert stopped == ["greenhouse"]
    assert boards == {"brindle": "ashby:brindle"}  # Quillo's Greenhouse answer never came: checked again later
    assert not any("greenhouse.io/v1/boards/brindle" in u for u in fetch.asked)  # Greenhouse asked nothing more


def test_probing_is_cached_and_a_company_with_no_board_is_checked_again_after_30_days(repo: Path) -> None:
    paths = Paths(repo)
    hiring = [company("quillo", "Quillo", ["Remote"]), company("brindle", "Brindle", ["United States of America"])]
    fetch = FakeBoards({find_yc.HIRING_URL: (200, hiring),
                        ASHBY.format("quillo"): (200, {"jobs": [{"title": "Software Engineer Intern"}]})})

    def search_at(when: datetime) -> find_yc.YcPart:
        part = find_yc.prepare(paths, fetch, when)
        find_yc.search_part(paths, part, fetch, lambda url: fetch(url)[1], 24, when, Sources())
        return part

    part = search_at(NOW)
    assert part.probed == 2 and part.boards() == {"quillo": "ashby:quillo"}
    saved = json.loads((repo / "data" / "yc_companies.json").read_text(encoding="utf-8"))
    assert saved["companies"]["quillo"]["board"] == "ashby:quillo" and saved["companies"]["brindle"]["board"] is None
    sources = Sources()
    find_yc.add_boards(sources, find_yc.prepare(paths, fetch, NOW))  # the next search reads it with the feeds
    assert sources.ashby == {"quillo"}

    fetch.asked.clear()
    again = search_at(NOW + timedelta(hours=10))
    assert again.probed == 0 and not any("yc-oss" in u or "ashby" in u for u in fetch.asked)  # nothing due
    fetch.asked.clear()
    again = search_at(NOW + timedelta(days=10))
    assert again.probed == 0 and fetch.asked[0] == find_yc.HIRING_URL  # a new day's list; no company is due
    later = search_at(NOW + timedelta(days=31))
    assert later.probed == 1  # Brindle (no board) again; Quillo's board stays


def test_board_checks_wait_for_the_feed_scans_but_yc_pages_don_t(repo: Path) -> None:
    # the first YC search: Greenhouse said "slow down" while its 388 boards were being read, and a feed's 429 reads
    # as an empty board, so the checks that ask the feeds' hosts now wait for the feeds (2026-12-29)
    import threading
    import time

    paths = Paths(repo)
    hiring = [company("quillo", "Quillo", ["Remote"]), company("brindle", "Brindle", ["United States of America"])]
    fetch = FakeBoards({find_yc.HIRING_URL: (200, hiring),
                        find_yc.JOBS_PAGE.format("brindle"): (200, page({"jobPostings": []}))})
    part = find_yc.prepare(paths, fetch, NOW)
    part.known["brindle"] = {"name": "Brindle", "checked_at": (NOW - timedelta(days=1)).isoformat(), "board": None}
    fetch.asked.clear()
    feeds_done = threading.Event()
    worker = threading.Thread(target=find_yc.search_part,
                              args=(paths, part, fetch, lambda url: fetch(url)[1], 24, NOW, Sources(), feeds_done))
    worker.start()
    deadline = time.monotonic() + 5
    while find_yc.JOBS_PAGE.format("brindle") not in fetch.asked and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.2)
    feed_hosts = ("greenhouse.io", "ashbyhq.com", "lever.co")
    assert find_yc.JOBS_PAGE.format("brindle") in fetch.asked  # YC's own site is no feed's host: read meanwhile
    assert not any(host in url for url in fetch.asked for host in feed_hosts)  # Quillo's check waits
    feeds_done.set()
    worker.join(5)
    assert not worker.is_alive()
    assert GH.format("quillo") in fetch.asked and part.probed == 1
    assert part.pages_read == 2  # Brindle before the feeds; Quillo (no board found) after its check


def test_new_companies_are_checked_first_and_at_most_the_cap_per_search() -> None:
    companies = [{"slug": f"co{i}", "name": f"Co {i}"} for i in range(5)]
    known = {"co0": {"checked_at": (NOW - timedelta(days=40)).isoformat(), "board": None},
             "co1": {"checked_at": (NOW - timedelta(days=40)).isoformat(), "board": "ashby:co1"},
             "co2": {"checked_at": (NOW - timedelta(days=2)).isoformat(), "board": None}}
    assert [c["slug"] for c in find_yc.due_for_probe(companies, known, NOW, cap=10)] == ["co3", "co4", "co0"]
    assert [c["slug"] for c in find_yc.due_for_probe(companies, known, NOW, cap=2)] == ["co3", "co4"]


# --------------------------------------------------------------------------- YC's own job pages


def test_relative_ages_read_as_hours() -> None:
    assert find_yc.age_hours("less than a minute") == 0
    assert find_yc.age_hours("5 minutes") == pytest.approx(5 / 60)
    assert find_yc.age_hours("about 1 hour") == 1
    assert find_yc.age_hours("about 5 hours") == 5
    assert find_yc.age_hours("1 day") == 24
    assert find_yc.age_hours("15 days") == 360
    assert find_yc.age_hours("about 1 month") == 720
    assert find_yc.age_hours("over 2 years") == 2 * 8760
    assert find_yc.age_hours("almost 3 years") == 3 * 8760
    assert find_yc.age_hours("") is None and find_yc.age_hours(None) is None and find_yc.age_hours("soon") is None
    assert find_yc.in_window("about 23 hours", 24) and find_yc.in_window("1 day", 24)
    assert not find_yc.in_window("1 day", 12) and not find_yc.in_window("2 days", 24)
    assert not find_yc.in_window("over 2 years", 24) and not find_yc.in_window(None, 24)


def posting(code: str, title: str, *, type_: str = "Internship", experience: Optional[str] = "Any (new grads ok)",
            created: str = "about 3 hours", location: str = "San Francisco, CA, US", visa: str = "Will sponsor",
            name: str = "Quillo") -> dict[str, Any]:
    return {"id": abs(hash(code)) % 100000, "title": title, "url": f"/companies/quillo/jobs/{code}?ref=list",
            "location": location, "type": type_, "minExperience": experience, "minSchoolYear": None,
            "role": "eng", "visa": visa, "createdAt": created, "companyName": name}


def page(props: dict[str, Any]) -> str:
    data = {"component": "WaasShowJobsPage", "props": props, "url": "/companies/quillo/jobs"}
    return f'<html><body><div id="app" data-page="{html.escape(json.dumps(data), quote=True)}"></div></body></html>'


def test_a_yc_jobs_page_gives_its_fresh_early_career_postings() -> None:
    text = page({"company": {"name": "Quillo"}, "jobPostings": [
        posting("Ab1-software-engineer-intern", "Software Engineer Intern"),
        posting("Ab2-new-grad-software-engineer", "New Grad Software Engineer", type_="Full-time", experience=None),
        posting("Ab3-junior-data-engineer", "Junior Data Engineer", type_="Full-time", experience="2+ years"),
        posting("Ab4-junior-ml-engineer", "Junior ML Engineer", type_="Full-time", experience="3+ years"),
        posting("Ab5-data-science-intern", "Data Science Intern", type_="Contract"),
        posting("Ab6-ml-intern", "Machine Learning Intern", created="15 days"),
        posting("Ab7-software-engineer-intern-ii", "Software Engineer Intern", created="1 day"),
        posting("Ab8-senior-software-engineer", "Senior Software Engineer", type_="Full-time"),
        posting("Ab9-software-engineer-intern-london", "Software Engineer Intern", location="London, UK"),
        "not a posting",
    ]})
    found = find_yc.postings_from_page(text, "Quillo", 24, NOW)
    urls = [f.url for f in found]
    assert urls == ["https://www.ycombinator.com/companies/quillo/jobs/Ab1-software-engineer-intern",
                    "https://www.ycombinator.com/companies/quillo/jobs/Ab2-new-grad-software-engineer",
                    "https://www.ycombinator.com/companies/quillo/jobs/Ab3-junior-data-engineer",
                    "https://www.ycombinator.com/companies/quillo/jobs/Ab7-software-engineer-intern-ii"]
    first = found[0]
    assert (first.company, first.ats, first.source, first.how) == ("Quillo", "yc", "yc", "you apply")
    assert first.posted_at == (NOW - timedelta(hours=3)).isoformat() and first.job_id
    assert len(find_yc.postings_from_page(text, "Quillo", 12, NOW)) == 3  # "1 day" is outside a 12-hour window
    assert find_yc.postings_from_page("<html>no data</html>", "Quillo", 24, NOW) == []


def test_a_plain_title_yc_marks_new_grads_ok_is_early_career() -> None:
    # most of YC's "Any (new grads ok)" postings are titled "Software Engineer" or "Founding Engineer" (2026-12-29)
    text = page({"jobPostings": [
        posting("Ac1-software-engineer", "Software Engineer", type_="Full-time"),
        posting("Ac2-founding-engineer", "Founding Engineer", type_="Full-time"),
        posting("Ac3-backend-engineer", "Backend Engineer", type_="Full-time", experience="1+ years"),
        posting("Ac4-senior-software-engineer", "Senior Software Engineer", type_="Full-time"),
        posting("Ac5-account-executive", "Account Executive", type_="Full-time"),
    ]})
    found = find_yc.postings_from_page(text, "Quillo", 24, NOW)
    assert [f.title for f in found] == ["Software Engineer", "Founding Engineer"]
    assert all(f.early for f in found)
    # and the search's own title check keeps them: the flag goes with the posting
    from helper.find import wanted
    assert wanted("Software Engineer", "San Francisco, CA", found[0].url, early=True)
    assert not wanted("Software Engineer", "San Francisco, CA", found[0].url)


def known_without_board(*slugs: str, read: Optional[datetime] = None) -> dict[str, dict[str, Any]]:
    return {s: {"checked_at": NOW.isoformat(), "board": None, **({"page_read_at": read.isoformat()} if read else {})}
            for s in slugs}


def test_companies_with_their_own_board_or_not_yet_checked_aren_t_read_on_yc() -> None:
    companies = [{"slug": "quillo", "name": "Quillo"}, {"slug": "brindle", "name": "Brindle"},
                 {"slug": "corvane", "name": "Corvane"}]
    known = {**known_without_board("quillo"), "brindle": {"checked_at": NOW.isoformat(), "board": "lever:brindle"}}
    asked: list[str] = []

    def fetch(url: str) -> tuple[int, Any]:
        asked.append(url)
        return 200, page({"jobPostings": [posting("Ab1-software-engineer-intern", "Software Engineer Intern")]})

    found, read, why = find_yc.read_pages(companies, known, fetch, 24, NOW, workers=1)
    assert asked == ["https://www.ycombinator.com/companies/quillo/jobs"] and read == 1 and why == ""
    assert [f.title for f in found] == ["Software Engineer Intern"]


def test_a_yc_page_is_read_at_most_once_every_20_hours() -> None:
    companies = [{"slug": "quillo", "name": "Quillo"}, {"slug": "fernwick", "name": "Fernwick"}]
    known = {**known_without_board("quillo", read=NOW - timedelta(hours=5)),
             **known_without_board("fernwick", read=NOW - timedelta(hours=21))}
    asked: list[str] = []

    def fetch(url: str) -> tuple[int, Any]:
        asked.append(url)
        return 200, page({"jobPostings": []})

    find_yc.read_pages(companies, known, fetch, 24, NOW, workers=1)
    assert asked == ["https://www.ycombinator.com/companies/fernwick/jobs"]
    assert known["fernwick"]["page_read_at"] == NOW.isoformat()
    asked.clear()
    find_yc.read_pages(companies, known, fetch, 24, NOW + timedelta(hours=6))
    assert asked == []  # five searches a day don't read it five times


@pytest.mark.parametrize("status", [429, 403])
def test_a_429_or_403_stops_every_yc_page_read_for_the_search(status: int) -> None:
    companies = [{"slug": f"co{i}", "name": f"Co {i}"} for i in range(4)]
    known = known_without_board(*(c["slug"] for c in companies))
    asked: list[str] = []

    def fetch(url: str) -> tuple[int, Any]:
        asked.append(url)
        return (status, None) if len(asked) == 2 else (200, page({"jobPostings": []}))

    found, read, why = find_yc.read_pages(companies, known, fetch, 24, NOW, workers=1)
    assert len(asked) == 2 and read == 1 and why == f"HTTP {status}"
    assert "page_read_at" not in known["co1"] and "page_read_at" not in known["co2"]  # read by the next search


def test_the_summary_line_mentions_the_yc_part_briefly() -> None:
    part = find_yc.YcPart(companies=[{"slug": "quillo", "name": "Quillo"}, {"slug": "brindle", "name": "Brindle"}],
                          cache={"companies": {"quillo": {"checked_at": NOW.isoformat(), "board": "ashby:quillo"}}},
                          pages_read=1)
    sources = Sources(yc=part.counts())
    assert "2 YC companies (1 own boards, 1 read on YC)" in sources.counts()
    part.pages_stopped = "HTTP 429"
    assert "YC turned its page reads away (HTTP 429)" in part.counts()


def test_a_feed_or_list_link_wins_over_yc_s_page_for_one_posting() -> None:
    feed = Found(url="https://jobs.ashbyhq.com/quillo/1b2c3d4e-0000-0000-0000-000000000001", company="Quillo",
                 title="Software Engineer Intern", location="San Francisco, CA, US", ats="ashby", source="ashby")
    yc = Found(url="https://www.ycombinator.com/companies/quillo/jobs/Ab1-software-engineer-intern", company="Quillo",
               title="Software Engineer Intern", location="San Francisco, CA, US", ats="yc", source="yc")
    (kept,) = dedupe([yc, feed], set(), set())
    assert kept.ats == "ashby" and kept.how == "helper fills"
    (alone,) = dedupe([yc], set(), set())
    assert alone.how == "you apply"


def test_the_employer_is_the_company_named_on_yc_not_y_combinator() -> None:
    assert real_company("Y Combinator", "Quillo") == "Quillo"
    assert real_company("Work at a Startup", "Quillo") == "Quillo"
    assert real_company("Quillo", "quillo") == "Quillo"


def test_search_adds_yc_boards_and_reads_yc_pages(repo: Path) -> None:
    from helper.find import search

    (repo / "data" / "sources.yaml").write_text("lists: []\ngreenhouse: []\n", encoding="utf-8")
    hiring = [company("quillo", "Quillo", ["Remote"]), company("brindle", "Brindle", ["United States of America"])]
    fresh = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()

    class Http:
        def __init__(self) -> None:
            self.asked: list[str] = []

        def text(self, url: str) -> Optional[str]:
            return None

        def post(self, url: str, payload: dict[str, Any]) -> Any:
            return None

        def get(self, url: str) -> Any:
            return self.fetch(url)[1]

        def fetch(self, url: str) -> tuple[int, Any]:
            self.asked.append(url)
            if url == find_yc.HIRING_URL:
                return 200, hiring
            if url == ASHBY.format("quillo"):
                return 200, {"jobs": [{"id": "1b2c3d4e-0000-0000-0000-000000000009", "title": "Data Analyst Intern",
                                       "publishedAt": fresh, "location": "Remote (US)",
                                       "jobUrl": "https://jobs.ashbyhq.com/quillo/1b2c3d4e-0000-0000-0000-000000000009"}]}
            if url == find_yc.JOBS_PAGE.format("brindle"):
                return 200, page({"jobPostings": [posting("Zz9-software-engineer-intern", "Software Engineer Intern",
                                                          name="Brindle")]})
            return 404, None

    http = Http()
    found, sources = search(Paths(repo), 24, set(), set(), [], http=http)  # type: ignore[arg-type]
    by_ats = {f.ats: f for f in found}
    assert set(by_ats) == {"ashby", "yc"}
    assert by_ats["ashby"].how == "helper fills" and by_ats["yc"].how == "you apply"
    assert by_ats["yc"].company == "Brindle"
    assert "2 YC companies (1 own boards, 1 read on YC, 2 checked for a board today)" in sources.counts()
    assert find_yc.JOBS_PAGE.format("quillo") not in http.asked  # its own board is read instead
    saved = json.loads((repo / "data" / "yc_companies.json").read_text(encoding="utf-8"))
    assert saved["companies"]["brindle"]["page_read_at"] and saved["companies"]["quillo"]["board"] == "ashby:quillo"
    http.asked.clear()
    found, sources = search(Paths(repo), 24, set(), set(), [], http=http)  # type: ignore[arg-type]
    assert "quillo" in sources.ashby and [f.ats for f in found] == ["ashby"]  # Brindle's page waits 20 hours
    assert http.asked.count(ASHBY.format("quillo")) == 1 and find_yc.JOBS_PAGE.format("brindle") not in http.asked


# --------------------------------------------------------------------------- reading a YC posting


JOB_LD = {"@context": "https://schema.org/", "@type": "JobPosting", "title": "Software Engineer Intern",
          "url": "https://www.ycombinator.com/companies/quillo/jobs/Ab1-software-engineer-intern",
          "description": "<p>Quillo builds scheduling tools for clinics.</p><h3>What you'll do</h3>"
                         "<ul><li>Ship Python services</li><li>Write SQL</li></ul>" + "<p>More detail.</p>" * 20,
          "datePosted": "2026-12-28T17:00:00Z", "employmentType": "INTERN",
          "hiringOrganization": {"@type": "Organization", "name": "Quillo"},
          "jobLocation": [{"@type": "Place", "address": {"addressLocality": "San Francisco",
                                                          "addressRegion": "California", "addressCountry": "US"}}]}


def posting_page(job: dict[str, Any], questions: Any = None, ld: Optional[dict[str, Any]] = None) -> str:
    props = {"company": {"name": "Quillo"}, "job": job, "customQuestions": questions if questions is not None else []}
    data = {"component": "WaasShowJobPage", "props": props}
    return (f'<html><head><script type="application/ld+json">{json.dumps(ld or JOB_LD)}</script></head>'
            f'<body><div data-page="{html.escape(json.dumps(data), quote=True)}"></div></body></html>')


JOB_PROPS = {"id": 48213, "title": "Software Engineer Intern", "url": "/companies/quillo/jobs/Ab1-software-engineer-intern",
             "location": "San Francisco, CA, US", "type": "Internship", "minExperience": "Any (new grads ok)",
             "visa": "US citizen/visa only", "companyName": "Quillo"}


class Response:
    def __init__(self, status: int, text: str = "", url: str = "") -> None:
        self.status_code, self.text, self.url = status, text, url


class Session:
    def __init__(self, response: Response) -> None:
        self.response, self.asked = response, []

    def get(self, url: str, timeout: float = 0) -> Response:
        self.asked.append(url)
        return self.response


def test_the_yc_reader_builds_the_job_with_visa_experience_and_type_lines() -> None:
    questions = [{"question": "Why Quillo?", "required": True}, "What's a tool you built?", {"weird": 1}, 7,
                 {"label": "Can you start in May?", "options": [{"label": "Yes"}, "No"]}]
    link = "https://www.workatastartup.com/jobs/48213?utm_source=feed"
    session = Session(Response(200, posting_page(JOB_PROPS, questions), url=JOB_LD["url"]))
    job = yc_adapter.fetch_job(link, session=session)
    assert session.asked == ["https://www.workatastartup.com/jobs/48213"]  # cleaned, one plain GET
    assert (job.company, job.role_title, job.ats, job.job_id) == ("Quillo", "Software Engineer Intern", "yc", "48213")
    assert job.url == job.apply_url == "https://www.ycombinator.com/companies/quillo/jobs/Ab1-software-engineer-intern"
    assert job.location == "San Francisco, CA, US"
    assert "- Ship Python services" in job.description_text
    assert job.description_text.rstrip().endswith(
        "Visa: US citizen/visa only\nExperience: Any (new grads ok)\nJob type: Internship")
    assert [(q.label, q.type, q.required, q.options) for q in job.questions] == [
        ("Why Quillo?", "textarea", True, []), ("What's a tool you built?", "textarea", False, []),
        ("Can you start in May?", "select", False, ["Yes", "No"])]
    parsed = yc_adapter.read_posting(posting_page(JOB_PROPS), JOB_LD["url"])
    assert parsed.posted == "2026-12-28T17:00:00Z" and parsed.visa == "US citizen/visa only"


def test_the_yc_reader_names_the_company_on_yc_and_handles_missing_parts() -> None:
    ld = {**JOB_LD, "hiringOrganization": {"name": "Y Combinator"}}
    job = yc_adapter.fetch_job(JOB_LD["url"], session=Session(Response(200, posting_page(JOB_PROPS, None, ld))))
    assert job.company == "Quillo" and job.questions == []
    no_name = {k: v for k, v in JOB_PROPS.items() if k != "companyName"}
    job = yc_adapter.fetch_job(JOB_LD["url"], session=Session(Response(200, posting_page(no_name, None, ld))))
    assert job.company == "Quillo"  # the page's company props, not the site's name
    with pytest.raises(HelperError, match="may be closed"):
        yc_adapter.fetch_job(JOB_LD["url"], session=Session(Response(404)))
    with pytest.raises(HelperError, match="turned helper's request away"):
        yc_adapter.fetch_job(JOB_LD["url"], session=Session(Response(429)))
    with pytest.raises(HelperError, match="couldn't read a job posting"):
        yc_adapter.fetch_job(JOB_LD["url"], session=Session(Response(200, "<html>signed out</html>")))
    with pytest.raises(HelperError, match="isn't a YC job posting link"):
        yc_adapter.fetch_job("https://www.ycombinator.com/companies/quillo", session=Session(Response(200)))


def test_us_citizen_visa_only_is_a_no_sponsorship_note_never_a_citizenship_blocker(sample_profile_text: str) -> None:
    import yaml

    from helper.eligibility import check_eligibility
    from helper.models import CapsFile, Config, Profile

    job = yc_adapter.fetch_job(JOB_LD["url"], session=Session(Response(200, posting_page(JOB_PROPS))))
    profile = Profile.model_validate(yaml.safe_load(sample_profile_text))
    assert (profile.tier2.us_citizen_or_permanent_resident.value or "").lower() != "yes"
    e = check_eligibility(job, Config(), caps=CapsFile(caps=[]), applications=[], profile=profile)
    ids = {f.id: f.level for f in e.flags}
    assert "citizenship_required" not in ids and "us_person_required" not in ids
    assert ids.get("no_sponsorship") in ("note", "warning") and not e.blocked
    for visa in ("Will sponsor", "US citizenship/visa not required"):
        other = yc_adapter.fetch_job(JOB_LD["url"], session=Session(Response(200, posting_page({**JOB_PROPS,
                                                                                               "visa": visa}))))
        flags = check_eligibility(other, Config(), caps=CapsFile(caps=[]), applications=[], profile=profile).flags
        assert not [f for f in flags if f.level == "blocker"]


# --------------------------------------------------------------------------- Wellfound


def test_wellfound_turns_helper_away_and_the_message_says_to_paste_the_description() -> None:
    link = "https://wellfound.com/company/quillo/jobs/3141592-software-engineer-intern?utm_campaign=x"
    session = Session(Response(403, "Please enable JS"))
    with pytest.raises(NeedsUser) as stop:
        wellfound.fetch_job(link, session=session)
    message = str(stop.value)
    assert "Wellfound turns helper away" in message
    assert ("`helper resume https://wellfound.com/jobs/3141592-software-engineer-intern --jd-file <file> --company <C> "
            "--role <R>`") in message
    assert session.asked == ["https://wellfound.com/jobs/3141592-software-engineer-intern"]  # one plain GET


def test_helper_resume_on_a_wellfound_link_stops_plainly_and_goes_ahead_with_a_pasted_description(
        repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(wellfound, "fetch_job", lambda url, session=None: (_ for _ in ()).throw(wellfound.refusal(url)))
    link = "https://wellfound.com/jobs/3141592-software-engineer-intern"
    stopped = runner.invoke(app, ["resume", link])
    assert stopped.exit_code == EXIT_NEEDS_USER and "Wellfound turns helper away" in stopped.output
    assert "unexpected" not in stopped.output
    applied = runner.invoke(app, ["apply", link])
    assert applied.exit_code == EXIT_NEEDS_USER and "--jd-file" in applied.output  # never opens Wellfound's Apply

    run_convert(Paths(repo), load_config(Paths(repo)))
    jd = tmp_path / "jd.txt"
    jd.write_text((Path(__file__).parent / "fixtures" / "jd_backend_intern.txt").read_text(encoding="utf-8"), "utf-8")
    built = runner.invoke(app, ["resume", link, "--jd-file", str(jd), "--company", "Quillo", "--role", "Backend Intern"])
    assert built.exit_code in (EXIT_WAITING_FOR_CLAUDE, EXIT_NEEDS_USER), built.output
    (run_id,) = [p.name for p in (repo / "runs").iterdir()]
    job = json.loads((repo / "runs" / run_id / "job.json").read_text(encoding="utf-8"))
    assert job["url"] == link and job["ats"] == "wellfound"


# --------------------------------------------------------------------------- the founder note


def hand_built_run(repo: Path, run_id: str, url: str, ats: str, questions: Optional[list[dict[str, Any]]] = None) -> Path:
    """A resume run whose resume and cover letter are built (what `helper continue` leaves before the note)."""
    folder = repo / "runs" / run_id
    folder.mkdir(parents=True)
    done = {"status": "done", "updated_at": "now"}
    (folder / "state.json").write_text(json.dumps({
        "run_id": run_id, "created_at": "now", "command": "resume", "url": url, "application_id": None,
        "options": {"run": {"projects_per_resume": 3, "bullets_per_item": 3, "grad_date": "May 2027"},
                    "result": {"pdf": f"resumes/{run_id}/AlexExample_Resume.pdf"}},
        "steps": {"render": done, "cover_letter": done}}), encoding="utf-8")
    (folder / "job.json").write_text(json.dumps({
        "url": url, "ats": ats, "company": "Quillo", "role_title": "Software Engineer Intern",
        "description_text": "Quillo builds scheduling tools for clinics. You will ship Python services.",
        "questions": questions or [], "source": "test", "fetched_at": "now"}), encoding="utf-8")
    (folder / "eligibility.json").write_text(json.dumps({"employment": "internship", "season": "summer",
                                                         "season_year": 2027}), encoding="utf-8")
    return folder


NOTE = ("Hi,\n\nLast spring I traced a crash in an open-source tool to a second error hiding the first, and the fix "
        "was merged after review. That habit of following a bug to its real cause is what I would bring to Quillo's "
        "scheduling services.\n\nI have not worked on clinic software yet, and I would like to learn it with your "
        "team.\n\nThank you,\nVatsal Patel")


@pytest.fixture
def noted_repo(repo: Path, sample_profile_text: str) -> Path:
    (repo / "data" / "profile.yaml").write_text(sample_profile_text, encoding="utf-8")
    run_convert(Paths(repo), load_config(Paths(repo)))
    return repo


def test_yc_runs_hand_claude_the_founder_note_and_the_paste_sheet_shows_it_in_full(noted_repo: Path) -> None:
    from helper.assist import assist

    run_id = "20261229-130000-quillo-software-engineer-intern"
    url = "https://www.ycombinator.com/companies/quillo/jobs/Ab1-software-engineer-intern"
    folder = hand_built_run(noted_repo, run_id, url, "yc", questions=[
        {"label": "Why Quillo?", "field_name": "yc_question_1", "type": "textarea", "required": True}])
    first = runner.invoke(app, ["continue", run_id])
    assert first.exit_code == EXIT_WAITING_FOR_CLAUDE, first.output
    assert f"read runs/{run_id}/questions_needed.json" in first.output and "Message to the founders" in first.output
    needed = json.loads((folder / "questions_needed.json").read_text(encoding="utf-8"))
    by_field = {q["field"]: q for q in needed["questions"]}
    assert by_field["founder_note"]["label"] == "Message to the founders (Work at a Startup)"
    assert by_field["founder_note"]["type"] == "textarea" and "60 to 90 words" in by_field["founder_note"]["style"]
    assert "yc_question_1" in by_field  # the company's own question rides along

    (folder / "answers_provided.json").write_text(json.dumps({"answers": [
        {"field": "founder_note", "answer": "Hi, too short.\n\nThank you,\nVatsal Patel"}]}), encoding="utf-8")
    short = runner.invoke(app, ["continue", run_id])
    assert short.exit_code == EXIT_WAITING_FOR_CLAUDE and "hiring-manager note" in short.output

    (folder / "answers_provided.json").write_text(json.dumps({"answers": [
        {"field": "founder_note", "answer": NOTE},
        {"field": "yc_question_1", "answer": "Quillo's scheduling work is close to what I built in NutriTrack."}]}),
        encoding="utf-8")
    done = runner.invoke(app, ["continue", run_id])
    assert done.exit_code == 0, done.output
    assert "Drafted for the paste sheet" in done.output and "Vatsal Patel" in done.output
    assert done.output.rstrip().endswith(f"`helper assist {run_id}` opens the posting in your browser with a paste "
                                         "sheet.")
    plan = json.loads((folder / "answers_plan.json").read_text(encoding="utf-8"))
    assert next(a for a in plan["answers"] if a["field"] == "founder_note")["value"] == NOTE

    pdf = noted_repo / "resumes" / run_id / "AlexExample_Resume.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-1.4")
    sheet = assist(Paths(noted_repo), run_id, open_browser=False)
    assert "  Message to the founders (Work at a Startup):\n    Hi,\n\n    Last spring I traced" in sheet
    assert "    Thank you,\n    Vatsal Patel" in sheet
    again = runner.invoke(app, ["continue", run_id])
    assert again.exit_code == 0 and "is finished" in again.output


def test_wellfound_runs_get_the_hiring_manager_note_label(noted_repo: Path) -> None:
    from helper.apply import note_step

    run_id = "20261229-130500-quillo-backend-intern"
    folder = hand_built_run(noted_repo, run_id, "https://wellfound.com/jobs/3141592-backend-intern", "jd_file")
    with pytest.raises(WaitingForClaude):
        note_step(Paths(noted_repo), load_config(Paths(noted_repo)), run_id)
    needed = json.loads((folder / "questions_needed.json").read_text(encoding="utf-8"))
    assert [q["label"] for q in needed["questions"]] == ["Note to the hiring manager (Wellfound)"]


def test_other_resume_only_runs_end_exactly_as_before(noted_repo: Path) -> None:
    run_id = "20261229-131000-acme-data-intern"
    folder = hand_built_run(noted_repo, run_id, "https://jobs.smartrecruiters.com/Acme/744000000000001",
                            "smartrecruiters")
    out = runner.invoke(app, ["continue", run_id])
    assert out.exit_code == 0 and out.output.strip() == f"Run {run_id} is finished: its resume and cover letter are built."
    assert not (folder / "questions_needed.json").exists() and not (folder / "answers_plan.json").exists()


def test_helper_apply_on_a_yc_link_builds_the_resume_only(noted_repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = yc_adapter.fetch_job

    def fetch(url: str, session: Any = None) -> Any:
        return real(url, session=Session(Response(200, posting_page(JOB_PROPS))))

    monkeypatch.setattr(yc_adapter, "fetch_job", fetch)
    out = runner.invoke(app, ["apply", JOB_LD["url"]])
    assert out.exit_code in (EXIT_WAITING_FOR_CLAUDE, EXIT_NEEDS_USER), out.output
    assert "never signs in to or fills Work at a Startup" in out.output and "helper assist" in out.output
    (run_id,) = [p.name for p in (noted_repo / "runs").iterdir()]
    state = json.loads((noted_repo / "runs" / run_id / "state.json").read_text(encoding="utf-8"))
    assert state["command"] == "resume"
    fill = runner.invoke(app, ["fill", run_id, "--dry-run"])
    assert fill.exit_code != 0 and "helper resume" in fill.output  # no form is ever filled there
