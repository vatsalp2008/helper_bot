"""Emailed codes and account links read from Gmail by helper (Vatsal, 2026-11-27): only the email this page asked
for, used once on that page, never shown."""

from __future__ import annotations

from email.message import EmailMessage
from email.utils import format_datetime
from datetime import datetime, timezone
from typing import Any, Iterator

import pytest

from helper import mailcodes
from helper.mailcodes import Request

NOW = datetime(2026, 11, 27, 21, 0, tzinfo=timezone.utc).timestamp()


def _mail(sender: str, subject: str, body: str, at: float = NOW + 30, html: str = "") -> bytes:
    msg = EmailMessage()
    msg["From"], msg["Subject"] = sender, subject
    msg["Date"] = format_datetime(datetime.fromtimestamp(at, timezone.utc))
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
    return bytes(msg)


GH = _mail("Greenhouse <no-reply@us.greenhouse-mail.io>", "Security code for your application to Acme",
           "Copy and paste this code into the security code field on your application: Ab3dE9fG After you enter the "
           "code, resubmit your application.")
ORACLE = _mail("egup.fa.sender.1@workflow.email.us-phoenix-1.ocs.oraclecloud.com", "Confirm your identity",
               "Before you get started. You must confirm your identity using the one-time pass code : 188450 Note : "
               "This code will expire in 10 minutes. Regards, Vertiv Talent Acquisition Team")
JPM = _mail("JPMorgan Chase & Co. Human Resources <eino.fa.sender@workflow.mail.us2.cloud.oracle.com>",
            "Take action to confirm your identity",
            "Vatsal, Please use this code to confirm your identity on our careers site: 482913 This verification code "
            "will expire in 10 minutes.")
WM = _mail("WM Recruiting <noreply_recruiting@wm.com>", "Confirm your identity",
           "Hello Vatsal, Just one more step before you get started. You must confirm your identity using the one-time "
           "pass code : 731904 Note : This code will expire in 10 minutes.")
# Staples' Oracle site mails its code from its own careers domain (2026-12-02)
STAPLES = _mail("Staples Careers <NoReply@staples-careers.com>",
                "You’re Almost There! Please Confirm your Identity at Staples Inc.",
                "Hi Vatsal, There is just one small step before you get started! Please confirm your identity using "
                "this one-time code: 552019 Please Note: this code will expire in 10 minutes. Best Regards, Staples "
                "Inc.")
# GM Financial's Oracle code comes from an Oracle sender on its own domain (2026-12-07)
GMF = _mail("exvu.fa.sender@oracle.gmfinancial.com", "Confirm your identity",
            "Hello Vatsal, Before you get started, confirm your identity using the one-time pass code : 640213 Note : "
            "This code will expire in 10 minutes. GM Financial Talent Acquisition")
# and now from noreply on that domain, which only the company's first words name (2026-12-18)
GMF_NOREPLY = _mail("noreply@oracle.gmfinancial.com", "Confirm your identity",
                    "Hello Vatsal, Before you get started, confirm your identity using the one-time pass code : 517306 "
                    "Note : This code will expire in 10 minutes.")
# Dell's comes from its recruiting subdomain, and its first word is short (2026-12-08)
DELL = _mail("Dell Recruiting Team <dellrecruiting@recruiting.dell.com>", "Confirm your identity",
             "Hello Vatsal, Before you get started, confirm your identity using the one-time pass code : 318274 Note : "
             "This code will expire in 10 minutes.")
WD = _mail("Postman <people-support@postman.com>", "Verify your candidate account", "Click this link",
           html='<p>Click this link to confirm your email address</p><a href="https://postman.wd5.myworkdayjobs.com/'
                'careers/activate/tok123?redirect=%2Fjob&amp;x=1">Verify</a>')



def _html_only(sender: str, subject: str, html: str, at: float = NOW + 30) -> bytes:
    msg = EmailMessage()
    msg["From"], msg["Subject"] = sender, subject
    msg["Date"] = format_datetime(datetime.fromtimestamp(at, timezone.utc))
    msg.set_content(html, subtype="html")
    return bytes(msg)


# otp.workday.com's HTML-only email writes the link out as text, with no href (TruStage, 2026-11-30)
WD_TEXT = _html_only("trustage@otp.workday.com", "Verify your candidate account",
                     "<p>Thank you for your interest in careers at TruStage! Click this link to confirm your email address "
                     "and complete setup for your candidate account https://trustage.wd1.myworkdayjobs.com/TruStage/"
                     "activate/tok456/?redirect=%2FTruStage%2Fjob The link will expire after 24 hours.</p>")


@pytest.mark.parametrize("raw, req, expected", [
    (GH, Request("greenhouse", NOW, "job-boards.greenhouse.io", "Acme Inc."), "Ab3dE9fG"),
    (GH, Request("greenhouse", NOW, "job-boards.greenhouse.io", "Globex"), None),  # another company's code
    (ORACLE, Request("oracle", NOW, "egup.fa.us6.oraclecloud.com", "Vertiv"), "188450"),  # by its tenant
    (ORACLE, Request("oracle", NOW, "ibwujb.fa.us2.oraclecloud.com", "Ralliant"), None),  # another tenant
    (JPM, Request("oracle", NOW, "jpmc.fa.oraclecloud.com", "JPMorgan Chase"), "482913"),  # by the company's name
    (JPM, Request("oracle", NOW, "jpmc.fa.oraclecloud.com", "JPMC"), "482913"),  # the sender's capitals spell it
    (JPM, Request("oracle", NOW, "egup.fa.us6.oraclecloud.com", "TSMC"), None),  # other capitals don't
    (WM, Request("oracle", NOW, "emcm.fa.us2.oraclecloud.com", "WM"), "731904"),  # from the company's own domain
    (WM, Request("oracle", NOW, "egup.fa.us6.oraclecloud.com", "Vertiv"), None),  # another company's domain
    (STAPLES, Request("oracle", NOW, "fa-exhh-saasfaprod1.fa.ocs.oraclecloud.com", "Staples"), "552019"),  # careers
    (STAPLES, Request("oracle", NOW, "fa-exhh-saasfaprod1.fa.ocs.oraclecloud.com", "Vertiv"), None),  # domain
    (GMF, Request("oracle", NOW, "fa-exvu-saasfaprod1.fa.ocs.oraclecloud.com", "GM Financial United States"),
     "640213"),  # its tenant's sender, on an oracle. subdomain of its own domain
    (GMF, Request("oracle", NOW, "fa-exhh-saasfaprod1.fa.ocs.oraclecloud.com", "Staples"), None),  # another tenant
    (GMF_NOREPLY, Request("oracle", NOW, "fa-exvu-saasfaprod1.fa.ocs.oraclecloud.com", "GM Financial United States"),
     "517306"),  # its own domain, named by its first two words
    (GMF_NOREPLY, Request("oracle", NOW, "fa-exhh-saasfaprod1.fa.ocs.oraclecloud.com", "Staples"), None),
    (DELL, Request("oracle", NOW, "iawmqy.fa.ocs.oraclecloud.com", "Dell Technologies"), "318274"),
    (DELL, Request("oracle", NOW, "iawmqy.fa.ocs.oraclecloud.com", "Delta Air Lines"), None),  # not its domain
    (WD, Request("workday", NOW, "postman.wd5.myworkdayjobs.com", "Postman"),
     "https://postman.wd5.myworkdayjobs.com/careers/activate/tok123?redirect=%2Fjob&x=1"),
    (WD, Request("workday", NOW, "evil.wd5.myworkdayjobs.com", "Postman"), None),  # only this window's own site
    (WD_TEXT, Request("workday", NOW, "trustage.wd1.myworkdayjobs.com", "TruStage"),
     "https://trustage.wd1.myworkdayjobs.com/TruStage/activate/tok456/?redirect=%2FTruStage%2Fjob"),
    (GH, Request("greenhouse", NOW + 600, "job-boards.greenhouse.io", "Acme"), None),  # older than the page's ask
    (GH, Request("oracle", NOW, "egup.fa.us6.oraclecloud.com", "Acme"), None),  # the wrong kind of email
])
def test_only_the_email_this_page_asked_for_counts(raw: bytes, req: Request, expected: Any) -> None:
    assert mailcodes.match(raw, req) == expected


class Source:
    def __init__(self, batches: list[list[bytes]]) -> None:
        self.batches, self.closed = batches, False

    def recent(self) -> list[bytes]:
        return self.batches.pop(0) if len(self.batches) > 1 else self.batches[0]

    def close(self) -> None:
        self.closed = True


def test_helper_waits_for_the_email_and_takes_the_newest_code() -> None:
    resent = _mail("egup.fa.sender.1@x.oraclecloud.com", "Confirm your identity",
                   "confirm your identity using the one-time pass code : 777111", at=NOW + 90)
    source = Source([[], [ORACLE, resent]])
    clock = {"t": NOW}
    got = mailcodes.wait_for(Request("oracle", NOW, "egup.fa.us6.oraclecloud.com", "Vertiv"), source,
                             sleep=lambda s: clock.update(t=clock["t"] + s), now=lambda: clock["t"])
    assert got == "777111" and source.closed
    none = Source([[]])
    assert mailcodes.wait_for(Request("oracle", NOW, "egup.fa.us6.oraclecloud.com"), none, timeout=12,
                              sleep=lambda s: clock.update(t=clock["t"] + s), now=lambda: clock["t"]) is None


def test_a_code_one_window_used_is_never_typed_in_the_next(tmp_path: Any) -> None:  # WM, 2026-12-01
    # two windows four minutes apart: the second took the first window's spent code from the same tenant
    used = tmp_path / "used.txt"
    first = _mail("WM <noreply_recruiting@wm.com>", "Confirm your identity",
                  "confirm your identity using the one-time pass code : 111222", at=NOW)
    second = _mail("WM <noreply_recruiting@wm.com>", "Confirm your identity",
                   "confirm your identity using the one-time pass code : 333444", at=NOW + 240)
    clock = {"t": NOW}
    wait = lambda src, since: mailcodes.wait_for(  # noqa: E731
        Request("oracle", since, "emcm.fa.us2.oraclecloud.com", "WM"), src, timeout=60, used_file=used,
        sleep=lambda s: clock.update(t=clock["t"] + s), now=lambda: clock["t"])
    assert wait(Source([[first]]), NOW) == "111222"
    # the next window asks 4 minutes later: the spent email is skipped until the new one comes
    assert wait(Source([[first], [first], [first, second]]), NOW + 180) == "333444"
    assert "111222" not in used.read_text() and "333444" not in used.read_text()  # only hashes are kept
    assert wait(Source([[first, second]]), NOW + 180) is None  # both spent


def test_a_leftover_code_waits_while_the_pages_own_email_comes(tmp_path: Any) -> None:  # DC Water, 2026-12-30
    # the window before left an unused code (its first try took an older one); this page's own email lands a poll later
    leftover = _mail("elxb.fa.sender@x.oraclecloud.com", "Confirm your identity",
                     "confirm your identity using the one-time pass code : 555000", at=NOW - 60)
    own = _mail("elxb.fa.sender@x.oraclecloud.com", "Confirm your identity",
                "confirm your identity using the one-time pass code : 999123", at=NOW + 3)
    clock = {"t": NOW}
    tick = dict(sleep=lambda s: clock.update(t=clock["t"] + s), now=lambda: clock["t"])
    req = Request("oracle", NOW - 180, "elxb.fa.us2.oraclecloud.com", "DC Water")
    assert mailcodes.wait_for(req, Source([[leftover], [leftover, own]]), used_file=tmp_path / "u.txt", **tick) == "999123"
    # with nothing newer, the leftover is still taken once the settle time is up (a resent code, say)
    clock["t"] = NOW
    assert mailcodes.wait_for(req, Source([[leftover]]), used_file=tmp_path / "v.txt", **tick) == "555000"
    assert clock["t"] - NOW >= mailcodes.SETTLE


def test_without_gmail_settings_there_is_no_fetcher(repo: Any) -> None:
    from helper.config import Paths

    assert mailcodes.fetcher(Paths(repo), "Acme") is None


@pytest.fixture
def page() -> Iterator[Any]:
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        yield browser.new_context().new_page()
        browser.close()


def test_a_code_goes_into_one_box_or_one_character_per_box(page: Any) -> None:
    page.set_content('<p>Enter the security code</p><input id="name"><input id="security-code">')
    assert mailcodes.enter_code(page.main_frame, "Ab3dE9fG")
    assert (page.input_value("#security-code"), page.input_value("#name")) == ("Ab3dE9fG", "")
    page.set_content("".join(f'<input class="pin-code-input__input" maxlength="1" id="b{i}">' for i in range(6)))
    assert mailcodes.enter_code(page.main_frame, "188450")
    assert "".join(page.input_value(f"#b{i}") for i in range(6)) == "188450"
    page.set_content('<input id="first_name"><input id="email">')
    assert not mailcodes.enter_code(page.main_frame, "188450")  # no code box: nothing is typed anywhere


def test_only_the_code_box_takes_the_code(page: Any) -> None:  # GoFundMe, 2026-12-02
    # a question's long label ("typing" holds "pin", "verify") and a box that holds an answer aren't code boxes
    page.set_content(
        '<label for="q1">By typing my name below, I confirm that the facts set forth in this application are true '
        'and complete. I authorize GoFundMe to verify all information I have provided.</label><input id="q1">'
        '<label for="q2">Verify your email</label><input id="q2" value="alex@example.com">'
        '<p>Enter the security code we sent to your email</p><input id="security-input">')
    assert mailcodes.enter_code(page.main_frame, "Ab3dE9fG")
    assert [page.input_value(f"#{i}") for i in ("q1", "q2", "security-input")] == \
        ["", "alex@example.com", "Ab3dE9fG"]
    # a postal or phone "code" and a shipping box aren't either; the code's own boxes still are
    page.set_content('<input id="postal-code" autocomplete="postal-code"><input class="shipping-address">'
                     '<input aria-label="Country code"><input id="otpCode">')
    assert mailcodes.enter_code(page.main_frame, "188450")
    assert page.input_value("#otpCode") == "188450" and page.input_value("#postal-code") == ""


def test_greenhouse_s_code_at_submit_is_typed_in_and_the_held_submit_is_not_logged_as_sent(page: Any) -> None:
    from helper import apply as ap
    from helper.adapters import generic, greenhouse

    page.set_content("<h2>Enter the verification code we sent to your email</h2><input id='security-input'>")
    asked: list[str] = []
    fetch = lambda kind, since, host: asked.append(kind) or "Ab3dE9fG"  # noqa: E731
    assert not ap._enter_emailed_code(page, None, generic, fetch)  # only Greenhouse's code email is known
    assert ap._enter_emailed_code(page, None, greenhouse, fetch)
    assert asked == ["greenhouse"] and page.input_value("#security-input") == "Ab3dE9fG"
    # helper clicked Submit, and the site still asks for the code: nothing was sent, so it's a timeout, not
    # submitted_unverified (rule 10's unclear submit)
    outcome = ap._wait_for_submit(page, greenhouse, {"value": True}, 0.05, 0.3, None, from_email=None)
    assert outcome == "timeout"


HELD_FORM = """<form id="application-form"><input id="first_name" value="Alex">
<div id="code-box"></div><button type="submit" id="submit">Submit application</button></form>
<script>
  window.clicks = 0;
  document.getElementById('application-form').addEventListener('submit', e => {
    e.preventDefault();
    window.clicks += 1;
    const box = document.getElementById('security-input');
    if (!box) {  // Greenhouse holds the first submit for the code it emails
      document.getElementById('code-box').innerHTML =
        '<p>Enter the security code we sent to your email, then resubmit.</p><input id="security-input">';
    } else if (box.value === 'Ab3dE9fG') {
      document.body.innerHTML = '<h1>Thank you for applying.</h1><p>Your application has been submitted.</p>';
    }
  });
</script>"""


class _State:
    def __init__(self) -> None:
        self.options: dict[str, Any] = {}


def test_greenhouse_gets_one_more_submit_after_its_code_and_only_once(page: Any, monkeypatch: Any) -> None:
    from helper import apply as ap
    from helper.adapters import generic, greenhouse

    saved: list[dict[str, Any]] = []
    monkeypatch.setattr(ap, "save_state", lambda paths, state: saved.append(dict(state.options)))
    page.set_content(HELD_FORM)
    form = page.main_frame
    page.click("#submit")  # the first click (helper's in auto mode, or Vatsal's)
    state = _State()
    resubmit = ap._resubmitter(None, state, greenhouse, form)  # type: ignore[arg-type]
    assert ap._resubmitter(None, state, generic, form) is None  # only Greenhouse's code (Vatsal, 2026-11-27)
    outcome = ap._wait_for_submit(page, greenhouse, {"value": True}, 0.2, 0.3, form,
                                  from_email=lambda kind, since, host: "Ab3dE9fG", resubmit=resubmit)
    assert outcome == "confirmed"
    assert "Thank you for applying" in page.inner_text("body")  # the second click, with the code, went through
    assert "helper_resubmitted_after_code" in state.options and saved
    assert resubmit is not None and resubmit() is False  # never a third click


def test_the_second_submit_comes_when_the_held_click_sent_no_request(page: Any, monkeypatch: Any) -> None:
    # SPLC (2026-11-30): Greenhouse held helper's click for the code, no submit request was seen, and helper asked
    # Vatsal to click instead of clicking once more
    from helper import apply as ap
    from helper.adapters import greenhouse

    monkeypatch.setattr(ap, "save_state", lambda paths, state: None)
    page.set_content(HELD_FORM)
    form = page.main_frame
    page.click("#submit")
    state = _State()
    outcome = ap._wait_for_submit(page, greenhouse, {"value": False}, 0.2, 0.3, form,
                                  from_email=lambda kind, since, host: "Ab3dE9fG",
                                  resubmit=ap._resubmitter(None, state, greenhouse, form))  # type: ignore[arg-type]
    assert outcome == "confirmed" and "helper_resubmitted_after_code" in state.options


def test_no_code_email_means_no_second_submit(page: Any, monkeypatch: Any) -> None:
    from helper import apply as ap
    from helper.adapters import greenhouse

    monkeypatch.setattr(ap, "save_state", lambda paths, state: None)
    page.set_content(HELD_FORM)
    page.click("#submit")
    state = _State()
    outcome = ap._wait_for_submit(page, greenhouse, {"value": True}, 0.05, 0.3, page.main_frame,
                                  from_email=lambda kind, since, host: None,
                                  resubmit=ap._resubmitter(None, state, greenhouse, page.main_frame))  # type: ignore[arg-type]
    assert outcome == "timeout" and page.evaluate("() => window.clicks") == 1 and not state.options


def test_one_window_per_company_waits_for_its_greenhouse_code(tmp_path: Path) -> None:
    """Three Roblox windows clicked Submit in the same second (2026-12-15); Greenhouse's code emails name the company
    but not the job, so the windows took each other's codes and none of the applications went through. A company's
    windows take turns between the click and the code; another company's window isn't held up."""
    from helper.mailcodes import CodeTurn

    clock = [0.0]

    def turn(company: str, **kw: float) -> CodeTurn:
        return CodeTurn("greenhouse", company, folder=tmp_path, sleep=lambda s: clock.__setitem__(0, clock[0] + s),
                        now=lambda: clock[0], **kw)

    engine, frontend, stripe = turn("Roblox", timeout=10), turn("Roblox", timeout=10), turn("Stripe")
    assert engine.acquire() and engine.held
    assert stripe.acquire()  # another company goes at once
    assert not frontend.acquire() and not frontend.held  # waited its 10 seconds for Roblox's turn
    engine.release()
    assert frontend.acquire() and not frontend.expired()
    clock[0] += 241
    assert frontend.expired()  # no code asked for within the hold: the turn is let go
    frontend.release()
    frontend.release()  # twice is harmless
    stripe.release()


INDIANA = _mail("State of Indiana <noreply@successfactors.com>", "Thank You for Applying",
                "Dear Vatsal, Thank you for applying for the Governor's Summer Intern - IHCDA - Data Analyst position "
                "with the State of Indiana.")


def test_the_employer_s_thank_you_email_confirms_that_posting_only() -> None:  # State of Indiana, 2026-12-23
    ihcda = "Governor's Summer Intern - IHCDA - Data Analyst"
    assert mailcodes.match_applied(INDIANA, "State of Indiana", ihcda, NOW)
    # the same employer's other posting isn't confirmed by it
    assert not mailcodes.match_applied(INDIANA, "State of Indiana",
                                       "Governor's Summer Intern - IHCDA - Homeownership Marketing Analyst", NOW)
    assert not mailcodes.match_applied(INDIANA, "Bunge", ihcda, NOW)  # another company
    assert not mailcodes.match_applied(INDIANA, "State of Indiana", ihcda, NOW + 3600)  # from before this window
    rejection = _mail("State of Indiana <noreply@successfactors.com>", "Your application",
                      "Thank you for applying for the Governor's Summer Intern - IHCDA - Data Analyst position. "
                      "Unfortunately, we have decided to move forward with other candidates.")
    assert not mailcodes.match_applied(rejection, "State of Indiana", ihcda, NOW)
    bunge = _mail("Bunge <careers@bunge.com>", "Bunge – Successful Job Application",
                  "Thank you for your application for Economic Analysis Intern. We have received your application.")
    assert mailcodes.match_applied(bunge, "Bunge", "Economic Analysis Intern", NOW)


def test_a_company_s_initials_are_its_mail_domain() -> None:  # INL.GOV for Idaho National Laboratory, 2026-12-23
    inl = _mail("INL Careers <careers@INL.GOV>", "Confirm your identity",
                "You must confirm your identity using the one-time pass code : 559201")
    req = Request(kind="oracle", since=NOW, host="elhe.fa.us8.oraclecloud.com", company="Idaho National Laboratory")
    assert mailcodes.match(inl, req) == "559201"
    assert mailcodes.match(inl, Request(kind="oracle", since=NOW, host="elhe.fa.us8.oraclecloud.com",
                                        company="Acme")) is None


def test_the_window_closes_on_the_employer_s_email(page: Any, monkeypatch: Any) -> None:  # State of Indiana, 2026-12-23
    from helper import apply as ap
    from helper.adapters import successfactors

    page.set_content("<h1>Your applications</h1><p>Governor's Summer Intern - IHCDA - Data Analyst: In review</p>")
    assert ap._wait_for_submit(page, successfactors, {"value": False}, 0.05, 0.3, None,
                               confirm_email=lambda: True) == "timeout"  # the first look is 45 seconds in
    monkeypatch.setattr(ap, "CONFIRM_EMAIL_FIRST", 0)
    looks = iter([False, True])
    monkeypatch.setattr(ap, "CONFIRM_EMAIL_EVERY", 0)
    assert ap._wait_for_submit(page, successfactors, {"value": False}, 0.2, 0.3, None,
                               confirm_email=lambda: next(looks)) == "confirmed"
