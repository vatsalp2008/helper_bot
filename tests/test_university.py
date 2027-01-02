"""Handshake and NUworks, step 0 (Vatsal, 2026-12-15): the university browser, sign-in detection, and the read-only
trial tools. Fictional data only."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from helper import university as uni
from helper.config import Paths


def test_sign_in_steps_are_told_apart_from_the_portals() -> None:
    assert uni.is_sso("https://login.microsoftonline.com/abc/oauth2/authorize?client_id=x")
    assert uni.is_sso("https://api-1234abcd.duosecurity.com/frame/v4/auth/prompt")
    assert uni.is_sso("https://sso.northeastern.edu/idp/profile/SAML2/Redirect/SSO")
    assert not uni.is_sso("https://app.joinhandshake.com/stu/postings")
    assert not uni.is_sso("https://northeastern-csm.symplicity.com/students/app/jobs")
    assert uni.portal_of("https://app.joinhandshake.com/jobs/123") == "handshake"
    assert uni.portal_of("https://northeastern-csm.symplicity.com/students/") == "nuworks"
    assert uni.portal_of("https://boards.greenhouse.io/x/jobs/1") is None
    # signed in: the portal itself, not its login page or an SSO step
    assert uni.signed_in("https://app.joinhandshake.com/stu/postings", "handshake")
    assert not uni.signed_in("https://app.joinhandshake.com/login", "handshake")
    assert not uni.signed_in("https://northeastern-csm.symplicity.com/students/?signin_tab=0", "nuworks")
    assert uni.signed_in("https://northeastern-csm.symplicity.com/students/app/jobs", "nuworks")
    assert not uni.signed_in("https://sso.northeastern.edu/idp/x", "handshake")
    # Handshake sends a visitor who isn't signed in to /access, or to a posting's public copy (2027-01-02)
    assert not uni.signed_in("https://app.joinhandshake.com/access", "handshake")
    assert not uni.signed_in("https://app.joinhandshake.com/public/jobs/123?searchId=1", "handshake")
    assert uni.signed_in("https://app.joinhandshake.com/jobs/123", "handshake")
    assert uni.signed_in("https://app.joinhandshake.com/job-search/123?query=data", "handshake")


@pytest.mark.parametrize("lands, expected", [("https://app.joinhandshake.com/access", False),
                                             ("https://login.microsoftonline.com/x/oauth2/authorize", False),
                                             ("https://app.joinhandshake.com/explore", True)])
def test_the_sign_in_check_looks_in_a_tab_of_its_own(repo: Path, monkeypatch: Any, lands: str, expected: bool) -> None:
    """A tab Vatsal left open keeps its address after the sign-in ran out, so it can't tell. helper opens its own, sees
    where the site sends it, and closes only that one."""
    from helper.config import load_config

    class Page:
        def __init__(self, url: str) -> None:
            self.url, self.closed = url, False

        def goto(self, url: str, **_: Any) -> None:
            self.url, self.next = url, lands

        def wait_for_timeout(self, ms: float) -> None:
            self.url = self.next  # the site moves on a moment after the page loads

        def evaluate(self, script: str) -> bool:
            return False  # no password box

        def close(self) -> None:
            self.closed = True

    his = Page("https://app.joinhandshake.com/jobs/5")
    context = SimpleNamespace(pages=[his])
    context.new_page = lambda: context.pages.append(Page("about:blank")) or context.pages[-1]

    @contextmanager
    def attached(paths: Paths, cfg: Any, url: Any = None) -> Iterator[Any]:
        yield context

    monkeypatch.setattr(uni, "attached", attached)
    said: list[str] = []
    assert uni.login(Paths(repo), load_config(Paths(repo)), "handshake", check=True, say=said.append) is expected
    assert said == [f"Handshake: {'signed in' if expected else 'not signed in'} ({uni.urlparse(lands).hostname})."]
    assert context.pages[1].closed and not his.closed and his.url.endswith("/jobs/5")


def test_the_university_browser_is_never_disguised(tmp_path: Path) -> None:
    args = uni.launch_args("/fake/chromium", tmp_path / "profile", 9333, "https://app.joinhandshake.com/")
    assert "--enable-automation" in args  # navigator.webdriver stays true, as with any helper window
    assert "--remote-debugging-address=127.0.0.1" in args and "--remote-debugging-port=9333" in args
    assert not any("user-agent" in a.lower() or "automationcontrolled" in a.lower() for a in args)
    assert args[-1] == "https://app.joinhandshake.com/"


def test_handshake_job_links_and_tracking_redirects() -> None:
    assert uni.job_link("https://app.joinhandshake.com/jobs/10987654?utm_source=email") == \
        "https://app.joinhandshake.com/jobs/10987654"
    assert uni.job_link("https://northeastern.joinhandshake.com/stu/jobs/555?ref=x") == \
        "https://app.joinhandshake.com/jobs/555"
    assert uni.job_link("https://app.joinhandshake.com/stu/events/9") is None
    assert uni.job_link("https://example.com/jobs/1") is None

    hops = {"https://click.mail.example/ls/1": "https://links.joinhandshake.com/a/click?x=1",
            "https://links.joinhandshake.com/a/click?x=1": "/jobs/42?utm=y"}
    requested: list[str] = []

    def get(url: str) -> Any:
        requested.append(url)
        loc = hops.get(url)
        return SimpleNamespace(status_code=302 if loc else 200, headers={"Location": loc} if loc else {})

    chain = uni.resolve("https://click.mail.example/ls/1", get)
    assert uni.job_link(chain[-1]) == "https://app.joinhandshake.com/jobs/42"
    assert requested == ["https://click.mail.example/ls/1", "https://links.joinhandshake.com/a/click?x=1"]
    assert uni.resolve("https://example.com/plain", get) == ["https://example.com/plain"]  # not a tracker: not opened
    assert len(requested) == 2
    assert uni._shown("https://app.joinhandshake.com/jobs/42?token=secret") == "app.joinhandshake.com/jobs/42"



def test_unsubscribe_settings_and_destination_links_are_never_opened() -> None:
    """The first `helper capture --mail` (2026-12-15) opened Handshake's /e/encryptedUnsubscribe in four marketing
    emails, which may have unsubscribed Vatsal from them. Links are now chosen by what they say, and only
    click-tracking hops are requested: the address a tracker points to is recorded, never opened."""
    markup = ('<a href="https://email.g.joinhandshake.com/c/AAA"><b>Platform Engineer</b> at Mockco</a>'
              '<a href="https://email.g.joinhandshake.com/c/BBB">Unsubscribe</a>'
              '<a href="https://links.joinhandshake.com/e/CCC">here</a>'
              '<a href="https://email.g.joinhandshake.com/c/DDD">Manage notifications</a>'
              '<a href="https://links.joinhandshake.com/u/click?x=1">Instagram</a>')
    assert uni.email_links("", markup) == ["https://email.g.joinhandshake.com/c/AAA"]
    assert uni.email_links("Job: https://app.joinhandshake.com/jobs/5 Stop: https://mail.example/unsubscribe", "") \
        == ["https://app.joinhandshake.com/jobs/5"]

    requested: list[str] = []

    def get_to(location: str) -> Any:
        def get(url: str) -> Any:
            requested.append(url)
            return SimpleNamespace(status_code=302, headers={"Location": location})
        return get

    chain = uni.resolve("https://email.g.joinhandshake.com/c/ZZZ",
                        get_to("https://links.joinhandshake.com/e/encryptedUnsubscribe?p=1"))
    assert requested == ["https://email.g.joinhandshake.com/c/ZZZ"] and "encryptedUnsubscribe" in chain[-1]
    requested.clear()
    uni.resolve("https://email.g.joinhandshake.com/c/YYY", get_to("https://app.joinhandshake.com/notification-preferences"))
    assert requested == ["https://email.g.joinhandshake.com/c/YYY"]  # the settings page is never opened
    requested.clear()
    assert uni.resolve("https://links.joinhandshake.com/e/CCC", get_to("https://x.example")) == \
        ["https://links.joinhandshake.com/e/CCC"] and requested == []  # an unsubscribe tracker isn't even requested

class FakeImap:
    def __init__(self, raws: list[bytes]) -> None:
        self.raws = raws
        self.calls: list[tuple[Any, ...]] = []

    def uid(self, command: str, *args: Any) -> tuple[str, list[Any]]:
        self.calls.append((command, *args))
        if command == "SEARCH":
            return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.raws)))]
        if command == "FETCH":
            raw = self.raws[int(args[0]) - 1]
            return "OK", [(b"1 (BODY[] {%d}" % len(raw), raw), b")"]
        raise AssertionError(f"read-only: {command} is never sent")


def _alert(link: str) -> bytes:
    msg = EmailMessage()
    msg["From"] = "Handshake <hello@mail.joinhandshake.com>"
    msg["To"] = "student@example.com"
    msg["Subject"] = '"Software Engineer + 3 more interests": Mockco - Platform Engineer'
    msg["Date"] = "Mon, 14 Dec 2026 09:00:00 -0800"
    msg.set_content(f"Platform Engineer at Mockco\n{link}\nUnsubscribe: https://app.joinhandshake.com/unsubscribe?t=1")
    msg.add_alternative(f'<p><a href="{link}">Platform Engineer</a></p>', subtype="html")
    return bytes(msg)


def test_mail_capture_reads_handshake_alerts_and_finds_their_job_pages(repo: Path) -> None:
    paths = Paths(repo)
    link = "https://click.mail.example/ls/abc?upn=token123"
    imap = FakeImap([_alert(link)])

    def get(url: str) -> Any:
        if url == link:
            return SimpleNamespace(status_code=302, headers={"Location": "https://app.joinhandshake.com/jobs/777?u=1"})
        raise AssertionError(f"only the job link is followed, not {url}")

    said: list[str] = []
    out = uni.capture_mail(paths, days=30, say=said.append, source=SimpleNamespace(imap=imap), get=get)
    assert (out / "mail" / "001.eml").is_file()
    assert imap.calls[0][:2] == ("SEARCH", "X-GM-RAW") and "joinhandshake.com" in imap.calls[0][2]
    text = "\n".join(said)
    assert "app.joinhandshake.com/jobs/777" in text
    assert "token123" not in text and "u=1" not in text  # query strings never reach the screen
    summary = (out / "summary.json").read_text(encoding="utf-8")
    assert "https://app.joinhandshake.com/jobs/777" in summary


def test_a_closed_window_is_reopened_before_connecting(repo: Path, monkeypatch: Any) -> None:
    """Vatsal closed the university window after `helper login` (2026-12-15). Chrome kept running on the Mac but
    unloaded the profile, and every later command failed with "Browser context management is not supported"."""
    from helper.config import load_config

    cfg = load_config(Paths(repo))
    opened: list[Any] = []
    monkeypatch.setattr(uni, "_endpoint", lambda port: "ws://127.0.0.1/devtools/browser/x")
    monkeypatch.setattr(uni, "_windows", lambda port: 0)
    monkeypatch.setattr(uni, "_open_window", lambda port, url=None: opened.append(url) or True)
    monkeypatch.setattr(uni.time, "sleep", lambda s: None)
    assert uni.ensure_browser(Paths(repo), cfg) == cfg.university_debug_port
    assert opened == [None]  # a blank tab loads the profile again; nothing else is touched

    # and if Chrome still refuses the first connection, helper opens a tab and tries once more
    calls = {"connect": 0}

    class Chromium:
        def connect_over_cdp(self, endpoint: str) -> Any:
            calls["connect"] += 1
            if calls["connect"] == 1:
                raise RuntimeError("Protocol error (Browser.setDownloadBehavior): Browser context management is not "
                                   "supported.")
            return SimpleNamespace(contexts=["the-context"])

    class PW:
        chromium = Chromium()

        def stop(self) -> None:
            calls["stopped"] = True

    import playwright.sync_api as sync_api

    monkeypatch.setattr(sync_api, "sync_playwright", lambda: SimpleNamespace(start=lambda: PW()))
    monkeypatch.setattr(uni, "_windows", lambda port: 1)
    opened.clear()
    with uni.attached(Paths(repo), cfg) as context:
        assert context == "the-context"
    assert calls["connect"] == 2 and opened == [None] and calls.get("stopped")


def test_a_stopped_helper_closes_its_own_tab_only(tmp_path: Path) -> None:  # Solvely's Apply window, 2027-01-02
    """The university browser outlives every helper command, so a fill that's stopped with `kill` closes its tab itself."""
    def until(ready: Any) -> Any:
        for _ in range(150):
            if got := ready():
                return got
            time.sleep(0.1)
        raise AssertionError("waited 15 seconds")

    with pytest.importorskip("playwright.sync_api").sync_playwright() as pw:
        chromium = pw.chromium.executable_path
    profile = tmp_path / "profile"  # a browser of the test's own, on a port of its own
    browser = subprocess.Popen([chromium, "--headless=new", f"--user-data-dir={profile}", "--remote-debugging-port=0",
                                "--no-first-run", "--host-resolver-rules=MAP * ~NOTFOUND", "about:blank"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    helper = None
    try:
        active = profile / "DevToolsActivePort"
        port = until(lambda: active.exists() and active.read_text().strip() and int(active.read_text().split()[0]))
        until(lambda: uni._windows(port) == 1)  # his own tab
        fill = ("from types import SimpleNamespace\n"
                "from helper import university as uni\n"
                f"with uni.tab(None, SimpleNamespace(university_debug_port={port})) as mine:\n"
                "    print('open', flush=True)\n"
                "    mine.pages[0].wait_for_timeout(60_000)\n")
        helper = subprocess.Popen([sys.executable, "-c", fill], stdout=subprocess.PIPE, text=True,
                                  env={**os.environ, "PYTHONPATH": str(Path(uni.__file__).parents[1])})
        assert helper.stdout is not None and helper.stdout.readline().strip() == "open"
        assert uni._windows(port) == 2
        helper.send_signal(signal.SIGTERM)
        assert helper.wait(timeout=20) == -signal.SIGTERM
        until(lambda: uni._windows(port) == 1)
    finally:
        for process in (helper, browser):
            if process is not None and process.poll() is None:
                process.kill()
                process.wait(timeout=10)
