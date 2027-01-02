"""`helper find`'s Handshake part (Vatsal, 2026-12-15: "search and scrape on both websites, its not an issue"): the newest
postings for each term, read in the university browser at a person's pace, each under the link it's applied to at. Every
page here is the hand-written mock of tests/test_handshake.py."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import pytest

from helper import find, find_handshake as fh, hunt
from helper import university as uni
from helper.adapters import greenhouse, handshake as hs
from helper.config import Paths, load_config
from helper.errors import HelperError
from helper.models import Job, UniversitySearch
from helper.tracker import queue
from helper.tracker.commands import open_db

from .test_handshake import Site, context, posting, serve  # noqa: F401  (context is a fixture)

NOW = datetime.now(timezone.utc)
LINK = "https://app.joinhandshake.com/jobs/{}"


def ago(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).isoformat()


def job(number: int, title: str = "Software Engineer", hours: float = 2, **over: Any) -> dict[str, Any]:
    return posting(str(number), title=title, createdAt=ago(hours), employer={"id": "9", "name": f"Mockco {number}"}, **over)


def config(repo: Path, **search: Any) -> Any:
    cfg = load_config(Paths(repo))
    cfg.university_search = UniversitySearch(**{"sites": ["handshake"], "terms": ["software engineer"], "max_pages": 5,
                                                "max_postings": 40, "pause_seconds": (0, 0), **search})
    return cfg


@pytest.fixture
def university(context: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """helper's tab in the university browser, on the mock site."""
    def use(site: Site) -> Site:
        page = serve(context, site)

        @contextmanager
        def tab(paths: Any, cfg: Any) -> Iterator[uni.Tab]:
            mine = uni.Tab(context)
            mine.pages.append(page)
            yield mine

        monkeypatch.setattr(uni, "tab", tab)
        return site
    return use


def _asked(site: Site, name: str) -> list[tuple[Any, ...]]:
    return [(v.get("query"), v.get("page")) if name == "JobSearchQuery" else (v["id"],) for n, v in site.asked if n == name]


def test_each_terms_newest_postings_are_read_until_one_is_older_than_asked(repo: Path, university: Any) -> None:
    fits = [job(1), job(2, "Data Analyst Intern"), job(3, "Software Engineer", apply_type="EXTERNAL",
                                                     external="https://job-boards.greenhouse.io/mockco/jobs/4455667?gh_src=hs"),
            job(4, "Backend Developer", apply_type="EXTERNAL", external="https://www.mockco.test/careers")]
    doesnt = [job(10, "Registered Nurse"), job(11, "Senior Software Engineer"), job(12, "Structural Engineer Intern"),
              job(13, "Software Developer", jobType={"behaviorIdentifier": "ON_CAMPUS"}),
              job(14, "Software Engineer", locations=[{"city": "Toronto", "state": "Ontario", "country": "Canada"}]),
              job(15, "Machine Learning Engineer")]  # already on his list
    filler = [job(100 + n, "Nurse Assistant") for n in range(25 - len(fits) - len(doesnt))]
    site = university(Site(searches={("software engineer", 1): fits + doesnt + filler,
                                     ("software engineer", 2): [job(5, "AI Engineer I", hours=20), job(6, hours=30)] * 12
                                     + [job(7, hours=31)],
                                     ("software engineer", 3): [job(8)], ("data science", 1): [job(1), job(9, "Data Scientist")]},
                           jobs={str(j["id"]): j for j in [*fits, job(5, "AI Engineer I", hours=20), job(9, "Data Scientist")]}))
    cfg = config(repo, terms=["software engineer", "data science"])
    part = fh.search_part(Paths(repo), cfg, 24, {LINK.format(15)}, set())
    # page 2 holds postings older than a day, so page 3 is never asked for; a page that isn't full is the last
    assert _asked(site, "JobSearchQuery") == [("software engineer", 1), ("software engineer", 2), ("data science", 1)]
    assert {(f.url, f.ats) for f in part.found} == {
        (LINK.format(1), "handshake"), (LINK.format(2), "handshake"), (LINK.format(5), "handshake"), (LINK.format(9), "handshake"),
        # applied to on the employer's own site: under that link; a careers page that names no job keeps Handshake's
        ("https://job-boards.greenhouse.io/mockco/jobs/4455667", "greenhouse"), (LINK.format(4), "handshake")}
    theirs = next(f for f in part.found if f.ats == "greenhouse")
    assert (theirs.also, theirs.company, theirs.location, theirs.early) == (LINK.format(3), "Mockco 3", "Seattle, Washington", True)
    # only the postings that fit were opened, each once
    assert sorted(_asked(site, "GetExtendedJobDetails")) == [("1",), ("2",), ("3",), ("4",), ("5",), ("9",)]
    assert part.signed_in and "3 result page(s)" in part.said and "6 that fit" in part.said
    # the early-career title only a title rule left out is shown beside the candidates, never a nurse's
    assert [(r["title"], r["source"]) for r in part.near] == [("Structural Engineer Intern", "handshake search")]
    # a search later the same day opens none of them again
    site.asked.clear()
    again = fh.search_part(Paths(repo), cfg, 24, {LINK.format(1), LINK.format(15)}, set())
    assert not _asked(site, "GetExtendedJobDetails") and len(again.found) == 5


def test_the_search_stops_for_good_when_handshake_asks_it_to(repo: Path, university: Any) -> None:
    site = university(Site(searches={("software engineer", 1): [job(1)] + [job(100 + n, "Nurse") for n in range(24)]}))
    answer = site.answer

    def then_limited(name: str, variables: dict[str, Any]) -> dict[str, Any]:
        site.limited = True  # every request after the first page
        return answer(name, variables)

    site.answer = then_limited  # type: ignore[method-assign]
    part = fh.search_part(Paths(repo), config(repo, terms=["software engineer", "data science"]), 24, set(), set())
    assert [f.url for f in part.found] == [LINK.format(1)]  # what the first page held stays on the list, unread
    assert "too many requests" in part.said and len([n for n, _ in site.asked if n == "JobSearchQuery"]) == 2
    with pytest.raises(HelperError, match="try again") as unread:  # unchecked, so the next search finds it again
        fh.read(part.found[0])
    assert find.TRANSIENT.search(str(unread.value))


def test_at_most_so_many_postings_are_opened(repo: Path, university: Any) -> None:
    jobs = [job(n) for n in range(1, 6)]
    site = university(Site(searches={("software engineer", 1): jobs}, jobs={str(j["id"]): j for j in jobs}))
    part = fh.search_part(Paths(repo), config(repo, max_postings=2), 24, set(), set())
    assert len(_asked(site, "GetExtendedJobDetails")) == 2 and len(part.found) == 5


def test_nobody_signed_in(repo: Path, university: Any) -> None:
    site = university(Site(signed_in=False))
    part = fh.search_part(Paths(repo), config(repo), 24, set(), set())
    assert part.signed_in is False and not part.found and "helper login handshake" in part.said and not site.asked


def test_a_broken_part_never_fails_a_search(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(paths: Any, cfg: Any) -> Any:
        raise HelperError("The university browser didn't start answering")

    monkeypatch.setattr(uni, "tab", broken)
    part = fh.search_part(Paths(repo), config(repo), 24, set(), set())
    assert part.signed_in is None and "didn't start answering" in part.said and not part.found


def _found(url: str, **over: Any) -> find.Found:
    return find.Found(**{"url": url, "company": "Mockco", "title": "Software Engineer", "location": "Seattle, Washington",
                         "ats": "handshake", "source": find.HANDSHAKE, "early": True, "how": "helper fills", **over})


def test_what_the_checks_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """From the employer's site when it's applied to there, else from what the search just read: Handshake is asked for
    nothing more."""
    def refuse(paths: Any, cfg: Any) -> Any:
        raise AssertionError("the checks never open the university browser")

    monkeypatch.setattr(uni, "tab", refuse)
    board = "https://job-boards.greenhouse.io/mockco/jobs/4455667"
    for n, over in ((1, {}), (3, {"apply_type": "EXTERNAL", "external": board}),
                    (4, {"apply_type": "EXTERNAL", "external": "https://www.mockco.test/careers"})):
        uni.store("handshake", str(n), {"job": job(n, **over), "asks": {}, "applied_on": None})
    there = _found(LINK.format(1))
    assert fh.read(there).ats == "handshake" and (there.url, there.how) == (LINK.format(1), "helper fills")

    theirs = Job(url=board, ats="greenhouse", company="Mockco", role_title="Software Engineer", description_text="x",
                 source="greenhouse_api", fetched_at="now")
    monkeypatch.setattr(greenhouse, "fetch_job", lambda url, session=None: theirs)
    external = _found(board, ats="greenhouse", also=LINK.format(3))
    assert fh.read(external) == theirs and external.url == board

    def closed(url: str, session: Any = None) -> Job:
        raise HelperError("no open job there")

    monkeypatch.setattr(greenhouse, "fetch_job", closed)
    own = fh.read(external)  # the employer's page shows nothing: the resume comes from Handshake's text, and he applies
    assert (external.url, external.ats, external.how, external.job_id) == (LINK.format(3), "handshake", "you apply", "3")
    assert own.apply_url == board

    monkeypatch.setattr(hs, "employers_posting", lambda link: None)
    careers = _found(LINK.format(4))
    assert fh.read(careers).apply_url == "https://www.mockco.test/careers" and careers.how == "you apply"
    monkeypatch.setattr(hs, "employers_posting", lambda link: theirs.model_copy(update={"ats": "taleo"}))
    assert fh.read(careers).ats == "taleo" and careers.how == "you apply"
    monkeypatch.setattr(hs, "employers_posting", lambda link: theirs)
    assert fh.read(careers) == theirs and careers.how == "helper fills"

    def offline(url: str, session: Any = None) -> Job:
        raise HelperError("couldn't reach job-boards.greenhouse.io")

    monkeypatch.setattr(greenhouse, "fetch_job", offline)
    with pytest.raises(HelperError, match="couldn't reach"):  # a hiccup says nothing about the posting
        fh.read(_found(board, ats="greenhouse", also=LINK.format(3)))


def test_a_relayed_posting_names_the_real_employer(monkeypatch: pytest.MonkeyPatch) -> None:  # SpaceJobs.Now, 2027-01-02
    board = "https://spacejobs.now/jobs/mock-systems/image-software-intern"
    uni.store("handshake", "5", {"job": job(5, apply_type="EXTERNAL", external=board), "asks": {}, "applied_on": None})
    page = Job(url=board, ats="generic", company="SpaceJobs.Now", role_title="Image Software Intern", description_text="x",
               source="page", fetched_at="now", apply_url=board)
    monkeypatch.setattr(hs, "employers_posting", lambda link: page)
    listed = _found(LINK.format(5), company="SpaceJobs.Now")
    assert fh.read(listed).company == "Mock Systems (through SpaceJobs.Now)" and listed.how == "you apply"
    # the same when the search lists it under the board's own link
    monkeypatch.setattr("helper.apply.fetch_job", lambda url, purpose="apply": page)
    under = _found(board.replace("mock-systems", "kbr"), company="SpaceJobs.Now", ats="unknown", also=LINK.format(5))
    page.apply_url = None
    assert fh.read(under).company == "KBR (through SpaceJobs.Now)" and under.how == "you apply"
    assert fh._relayed("https://spacejobs.now/employers/mock-systems") is None and fh._relayed(None) is None


def test_which_links_name_one_job() -> None:
    for link in ("https://job-boards.greenhouse.io/mockco/jobs/4455667", "https://www.mockco.test/careers?gh_jid=4455667",
                 "https://mockco.wd1.myworkdayjobs.com/Campus/job/Boston-MA/Engineer_JR14784", "https://careers.mockco.test/jobs/88123",
                 "https://jobs.ashbyhq.com/mockco/0f0e0d0c-1111-2222-3333-444455556666"):
        assert fh._names_a_job(link), link
    for link in ("https://www.mockco.test/careers", "https://mockco.test/careers/", "https://www.mockco.test"):
        assert not fh._names_a_job(link), link


def test_handshake_joins_the_search_and_its_sign_in_is_one_row(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths, cfg = Paths(repo), config(repo)
    board = "https://job-boards.greenhouse.io/mockco/jobs/4455667"
    feed = find.Found(url=board, company="Mockco", title="Software Engineer I", location="Seattle, WA", ats="greenhouse",
                      source="greenhouse", how="helper fills")
    monkeypatch.setattr(find, "search", lambda *args: ([feed], find.Sources()))
    parts = [fh.HandshakePart(found=[_found(board, ats="greenhouse", also=LINK.format(3)), _found(LINK.format(1))],
                              near=[{"why": "blocked: x", "company": "A", "title": "B", "location": "", "posted_at": "",
                                     "source": find.HANDSHAKE, "url": LINK.format(2)}], signed_in=True, said="Handshake: 2 pages"),
             fh.HandshakePart(signed_in=False, said="Handshake not searched: sign in"),
             fh.HandshakePart(signed_in=False, said="Handshake not searched: sign in"), fh.HandshakePart(said="Handshake stopped"),
             fh.HandshakePart(signed_in=True, said="Handshake: 1 page")]
    monkeypatch.setattr(fh, "search_part", lambda *args: parts.pop(0))

    def listed() -> list[tuple[str, str, str]]:
        conn = open_db(paths, cfg)
        try:
            return [(r["url"], r["status"], r["reason"]) for r in queue.rows(conn)]
        finally:
            conn.close()

    text = hunt.find_command(paths, cfg, 24, 100, check=False)
    assert "2 new postings" in text and "Handshake: 2 pages" in text and "Left out by their titles only: 1" in text
    assert text.count(board) == 1 and LINK.format(1) in text and not listed()  # the feed's own copy of a posting wins
    hunt.find_command(paths, cfg, 24, 100, check=False)
    assert listed() == [(fh.SIGN_IN_URL, "needs_you", fh.SIGN_IN_REASON)] and "helper login handshake" in fh.SIGN_IN_REASON
    hunt.find_command(paths, cfg, 24, 100, check=False)  # still signed out: still one row
    hunt.find_command(paths, cfg, 24, 100, check=False)  # couldn't tell: the row stays
    assert len(listed()) == 1
    hunt.find_command(paths, cfg, 24, 100, check=False)
    assert not listed()
    cfg.university_search.sites = []  # turned off: not even asked
    assert "Handshake" not in hunt.find_command(paths, cfg, 24, 100, check=False)
