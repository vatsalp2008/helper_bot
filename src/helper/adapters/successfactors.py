"""SAP SuccessFactors Recruiting (Vatsal, 2026-12-03: "yes build successfactors support"; Hyundai HATCI's form).

- A company's career site (SuccessFactors Recruiting Marketing: careers-<company>.com/<site>/job/<slug>/<id>/) has an
  "Apply now" link to SuccessFactors itself (career8.successfactors.com/career?company=<id>...), which asks the
  candidate to sign in or create an account. helper does either with the application login from .env (rule 8's
  SuccessFactors exception, 2026-12-03) and reads the one-time passcode SuccessFactors emails from Gmail (used once,
  never shown).
- The application is one long page (/portalcareer): My Documents, Profile Information, Employment History, Formal
  Education and the job's own questions. helper uploads the resume and cover letter (SuccessFactors parses the resume
  into job and school rows, which helper completes from the tailored resume and the profile), answers the rest by its
  rules and Claude's drafts, saves the draft, and stops at Apply for Vatsal (review-only while this adapter is new).
- A required question showing "No answer options are available for this question." is the employer's broken setup
  (Hyundai, 2026-12-03): helper names it and leaves the window to Vatsal.
- SuccessFactors' own widgets: a dropdown is a text box (id ...:_input) with a button (...:_selectButton) that opens its
  list; long lists (schools) filter as you type. Yes/no questions are ARIA radio groups. Field ids renumber whenever the
  page redraws (after each upload), so fields are found again by name or label.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urljoin, urlparse

from ..browser import captcha_visible, checkbox_captcha
from ..errors import HelperError
from ..answers import PlannedAnswer, match_option, us_state_name
from ..models import FormQuestion, Job
from .. import mailcodes
from . import common, generic
from .icims import Credentials, FlowContext  # noqa: F401  (the same shapes, so apply.py drives every flow alike)
from .workday import FlowResult

# SAP NS2 runs SuccessFactors for U.S. regulated companies on its own cloud: Entergy's sign-in and Create an Account
# pages are on career-hcm20.ns2cloud.com (2026-12-21: helper took it for another site and left the account to him)
HOST_RE = re.compile(r"(?i)(^|\.)(successfactors|sapsf)\.(com|eu)$|^career[\w-]*\.ns2cloud\.com$")
MAX_PAGES = 12
DEBUG_DIR: Optional[Path] = None  # set per run by apply.py: each page's markup goes there


@dataclass(frozen=True)
class SFRef:
    host: str
    company: str  # SuccessFactors' company id (career?company=hmc1), or "" on the company's own career site

    @property
    def account_key(self) -> str:
        return f"successfactors:{self.company or self.host}"


def is_sf_host(url: str) -> bool:
    return bool(HOST_RE.search(urlparse(url or "").hostname or ""))


# SuccessFactors' career-site builder keeps its Apply on the company's own host: /talentcommunity/apply/<job id>/ opens
# SuccessFactors' sign-in or new-account page there (Corning, 2026-12-18: an untagged link, so the account page's
# "how often to receive an alert" box was read as the application form)
_RMK_APPLY_RE = re.compile(r"(?i)^/talentcommunity/apply/\d+/?$")


def is_rmk_apply(url: str) -> bool:
    return bool(_RMK_APPLY_RE.match(urlparse(url or "").path or ""))


def parse_ref(url: str) -> Optional[SFRef]:
    """A SuccessFactors page, or a company career site that applies on SuccessFactors: Simplify's lists tag those
    links ?ats=successfactors (Hyundai, Grainger, Paccar), and its Apply link is /talentcommunity/apply/<id>/."""
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower()
    query = {k.lower(): v for k, v in parse_qs(parsed.query).items()}
    if HOST_RE.search(host):
        return SFRef(host, (query.get("company") or [""])[0])
    if (query.get("ats") or [""])[0].lower() == "successfactors" or is_rmk_apply(url):
        return SFRef(host, "")
    return None


def fetch_job(url: str, session: Optional[Any] = None) -> Job:
    """The posting from its page. The window starts there and clicks its Apply button (start_url)."""
    if parse_ref(url) is None:
        raise HelperError(f"{url} isn't a SuccessFactors posting link")
    job = generic.fetch_job(url, session)
    job.company = generic.site_employer(job.company) or job.company
    job.ats = "successfactors"
    # the application's questions come with the application page, after the account step
    job.questions = []
    return job


def start_url(job: Job) -> Optional[str]:
    """The posting itself: its Apply button carries the session SuccessFactors wants (a saved apply link expires)."""
    return job.url or job.apply_url


# --------------------------------------------------------------------------- the page in front of helper

_SIGNATURE_JS = r"""() => {
  const visible = el => !!(el.offsetParent || el.getClientRects().length);
  const heads = [...document.querySelectorAll('h1, h2, h3, [id$="topBar"]')].filter(visible)
    .map(e => (e.innerText || '').trim()).filter(Boolean).slice(0, 10).join('/');
  const ids = ['#username', '#fbclc_userName', '[id$="_submitBtn"]'].map(s => [...document.querySelectorAll(s)].filter(visible).length);
  return location.pathname + '|' + heads + '|' + ids.join(',');
}"""


def signature(page: Any) -> str:
    try:
        return str(page.main_frame.evaluate(_SIGNATURE_JS))
    except Exception:
        return ""


def _visible(page: Any, selector: str) -> list[Any]:
    try:
        loc = page.main_frame.locator(selector)
        return [loc.nth(i) for i in range(loc.count()) if loc.nth(i).is_visible()]
    except Exception:
        return []


def _text(page: Any, limit: int = 6000) -> str:
    try:
        return page.main_frame.locator("body").inner_text(timeout=3000)[:limit]
    except Exception:
        return ""


# never "if you have applied to a specific opening...", the application page's own intro (Hyundai, 2026-12-04: the
# unsent form was logged as applied)
_CONFIRM_RE = re.compile(r"(?i)\bthank you for (applying|your application|submitting)\b|\byour application (has been|was) "
                         r"(successfully )?(submitted|received|sent)\b|\byou have successfully applied\b|"
                         r"\bapplication (was |has been )?submitted successfully\b")
_PASSCODE_RE = re.compile(r"(?i)\bone[- ]time password\b|\bpass ?code\b")
_NO_OPTIONS = "No answer options are available for this question."


_EMAILED: set[int] = set()  # pages (id) whose application the employer's thank-you email confirmed (_wait_at_apply)


def is_confirmation(page: Any, form: Optional[Any] = None) -> bool:
    """SuccessFactors' thank-you page, or a page whose application the employer's email confirmed. The application
    page itself (its Apply button showing) never is one."""
    if id(page) in _EMAILED:
        return True
    if _visible(page, '[id$="_submitBtn"]') or _visible(page, '[id$="_attachIcon"]'):
        return False
    return bool(_CONFIRM_RE.search(_text(page, 4000)))


def is_submit_request(url: str, method: str) -> bool:
    return False  # helper never clicks Apply here yet; is_confirmation reads the page after Vatsal's click


_CLASSIC_LISTING_RE = re.compile(r"(?i)[?&]career_ns=job_listing\b")
_CLASSIC_APPLY = "button[id^='applyButton_'], a[id^='applyButton_']"


def _classic_listing(page: Any) -> bool:
    """A posting on SuccessFactors' own host: its address says so or, once he's signed in, only its form does. BMW's came
    back at /portalcareer?_s.crb=... after his sign-in, and helper didn't know the page (2027-01-01)."""
    if re.search(r"(?i)[?&]career_ns=", page.url):
        return bool(_CLASSIC_LISTING_RE.search(page.url))
    try:
        return bool(page.evaluate("() => [...document.querySelectorAll('input[name=career_ns]')]"
                                  ".some(e => e.value === 'job_listing')"))
    except Exception:
        return False


# a career site's words for a posting that's gone, asked only on a page that is none of the known stages
_CLOSED_RE = re.compile(r"(?i)\b(?:sorry, )?this (?:position|job|posting|requisition|job posting) (?:has been filled|"
                        r"is no longer (?:available|open|accepting applications)|has (?:been )?(?:closed|expired))\b"
                        r"|\bthe (?:job|position) you are (?:looking for|trying to apply for) is no longer available\b")


def _stage(page: Any) -> str:
    if _visible(page, "#fbclc_userName"):
        return "create"
    if _visible(page, "#username") and _visible(page, "input[type=password]"):
        return "sign_in"
    text = _text(page)
    if _PASSCODE_RE.search(text) and _visible(page, "input[type=text], input[type=password], input:not([type])"):
        if not _visible(page, '[id$="_submitBtn"]'):
            return "passcode"
    if _visible(page, '[id$="_submitBtn"]') or _visible(page, '[id$="_attachIcon"]'):
        return "form"
    if not is_sf_host(page.url) and _apply_link(page) is not None:
        return "posting"
    # a classic SuccessFactors posting on its own host (career2.successfactors.eu/career?career_ns=job_listing&...):
    # its Apply buttons are applyButton_top/_bottom (Corbion, 2026-12-19); the application's own Apply is _submitBtn
    if is_sf_host(page.url) and _visible(page, _CLASSIC_APPLY) and _classic_listing(page):
        return "posting"
    return "unknown"


def _settle(page: Any, seconds: float = 20) -> None:
    try:
        page.wait_for_load_state("domcontentloaded", timeout=15000)
    except Exception:
        pass
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if _stage(page) != "unknown" or is_confirmation(page):
            break
        page.wait_for_timeout(500)
    page.wait_for_timeout(600)


def _moved(page: Any, before: str, seconds: float = 15) -> str:
    """After a click: 'changed' (another page), 'captcha' (a check appeared) or 'same'."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        page.wait_for_timeout(500)
        if captcha_visible(page):
            return "captcha"
        if signature(page) != before or is_confirmation(page):
            return "changed"
    return "same"


def _wait_for_change(page: Any, before: str, ctx: FlowContext) -> str:
    """Wait while Vatsal acts in the window: 'confirmed', 'changed' (a new page) or 'timeout'."""
    deadline = time.monotonic() + ctx.wait_seconds
    while time.monotonic() < deadline:
        if is_confirmation(page):
            return "confirmed"
        if signature(page) != before or ctx.go_on():
            return "changed"
        page.wait_for_timeout(int(ctx.poll_seconds * 1000))
    return "timeout"


def _hand_over(page: Any, ctx: FlowContext, message: str) -> str:
    ctx.say(f"Paused for you: {message}")
    return _wait_for_change(page, signature(page), ctx)


def _dump(page: Any, n: int | str) -> None:
    if DEBUG_DIR is None:
        return
    try:
        (DEBUG_DIR / f"sf_page_{n}.html").write_text(page.content(), encoding="utf-8")
    except Exception:
        pass


# the career site's own Apply button, whatever it says: Arthrex's reads "I'm Interested" (2026-12-16)
_OWN_APPLY = ("a.dialogApplyBtn, a[id^='apply-button-'], button[id^='apply-button-'], "
              "a[href*='/talentcommunity/apply/']")
# a menu link that only says Apply: SPX's header "Apply Now" opens its job search (2026-12-26)
_SEARCH_HREF_RE = re.compile(r"(?i)/search/?(?:[?#]|$)")


def _apply_link(page: Any) -> Optional[Any]:
    try:  # the posting's own button first, before any link that says Apply
        loc = page.main_frame.locator(_OWN_APPLY)
        for i in range(loc.count()):
            if loc.nth(i).is_visible():
                return loc.nth(i)
    except Exception:
        pass
    for sel in ("a", "button", "[role=button]"):
        try:
            loc = page.main_frame.locator(sel, has_text=re.compile(r"^\s*apply( now)?\b", re.IGNORECASE))
            for i in range(loc.count()):
                item = loc.nth(i)
                if item.is_visible() and not _SEARCH_HREF_RE.search(item.get_attribute("href") or ""):
                    return item
        except Exception:
            continue
    return None


# --------------------------------------------------------------------------- the flow


def run_flow(page: Any, ctx: FlowContext) -> FlowResult:
    out = FlowResult(start_url=page.url)
    for n in range(1, MAX_PAGES + 1):
        if _one_page(page, ctx, out, n):
            return out
    ctx.say(f"helper stopped after {MAX_PAGES} pages; finish the application in the window.")
    return out


def _one_page(page: Any, ctx: FlowContext, out: FlowResult, n: int) -> bool:
    """Handle the page in front of helper. True when the flow is over (confirmed, or left to Vatsal for good)."""
    _settle(page)
    if is_confirmation(page):
        out.reached_review = True
        return True
    if captcha_visible(page):
        return _hand_over(page, ctx, "SuccessFactors is showing a CAPTCHA check. Solve it in the window; helper never "
                                     "does (rule 6), and carries on when the page moves.") == "timeout"
    # the cookie banner shows up on any page, not only the posting: on Corbion's and Teleflex's Create an Account page
    # it covered the Create Account button, and helper's click hit the banner (2026-12-19)
    _close_popups(page)
    stage = _stage(page)
    _dump(page, n)
    saved = _saved_draft(page)
    if saved is not None:
        return not _open_saved_draft(page, ctx, out, saved)
    if stage == "posting":
        return not _posting(page, ctx)
    if stage == "sign_in":
        return not _sign_in(page, ctx, out)
    if stage == "create":
        return not _create(page, ctx, out)
    if stage == "passcode":
        return not _passcode(page, ctx, out)
    if stage == "form":
        return _form(page, ctx, out)
    if _EXISTS_PAGE_RE.search(_text(page, 3000)) and _exists_sign_in(page, ctx, out):
        return False  # "Account Already Exists": its Sign In led on (Teradyne, 2026-12-26)
    if _profile_page(page) and _back_to_posting(page, ctx, out):
        return False
    gone = _CLOSED_RE.search(_text(page))
    if gone:  # Churchill Downs (2026-12-22): a refill found "Sorry, this position has been filled." and waited a day
        out.closed = " ".join(gone.group(0).split())
        ctx.say(f"This posting is closed: SuccessFactors says '{out.closed}'. Nothing was sent.")
        return True
    return _hand_over(page, ctx, "helper doesn't recognise this SuccessFactors page. Go on to the application in the "
                                 "window; helper carries on when the page moves.") == "timeout"


# the candidate profile a sign-in can land on instead of the application: "Career Opportunities: My Profile", at
# portalcareer?...navBarLevel=MY_PROFILE (Teradyne, 2026-12-26: helper waited there for him)
_PROFILE_HEAD_RE = re.compile(r"(?i)\bcareer opportunities\s*:\s*my profile\b")


def _profile_page(page: Any) -> bool:
    return "navBarLevel=MY_PROFILE" in page.url or bool(_PROFILE_HEAD_RE.search(_text(page, 3000)))


def _back_to_posting(page: Any, ctx: FlowContext, out: FlowResult) -> bool:
    """Signed in, on the profile: open the posting again (once), whose Apply now leads to the application."""
    if "back_to_posting" in out.done or not out.start_url or out.start_url == page.url:
        return False
    out.done.add("back_to_posting")
    ctx.say("SuccessFactors opened your candidate profile after signing in; helper opens the posting again and clicks "
            "its Apply.")
    try:
        page.goto(out.start_url, wait_until="domcontentloaded")
    except Exception:
        return False
    return True


# the career site's cookie banner, and a site survey's "No" (Skyworks' Bowen Craggs survey, 2026-12-17: it pops up at
# random over the posting, its #JSOverlay took the Apply click and the refill stopped with a timeout)
_POSTING_POPUPS = ("#cookie-accept", "button#onetrust-accept-btn-handler", "#JSQuestion a.survey-no")


def _close_popups(page: Any) -> None:
    # a consent box helper declines first: ENGIE's Cookiebot dialog ("Necessary only") lay over the posting's Apply
    # (2026-12-27); the selectors below are the older banners that only offer Accept
    generic.decline_cookies(page)
    for sel in _POSTING_POPUPS:
        for b in _visible(page, sel):
            try:
                b.click(timeout=3000)
            except Exception:
                pass


# SuccessFactors asks over the posting what to do with the draft an earlier window saved: "You have an existing job
# application for this requisition", Continue or Start Over. At BMW it came up by itself after Vatsal's sign-in and
# covered the Apply button (2027-01-01). Start Over deletes the draft, so helper only ever clicks Continue
_SAVED_DRAFT_RE = re.compile(r"(?i)\bexisting (?:job )?application for this\b")


def _saved_draft(page: Any) -> Optional[Any]:
    """The Continue button of the "Saved Applications" box, when that box is up."""
    for dialog in _visible(page, _DIALOG):
        try:
            if not _SAVED_DRAFT_RE.search(dialog.inner_text()):
                continue
            buttons = dialog.locator(":is(button, a, [role=button], input[type=button])")
            for i in range(buttons.count()):
                b = buttons.nth(i)
                if b.is_visible() and re.fullmatch(r"(?i)\s*continue\s*", b.inner_text() or b.get_attribute("value") or ""):
                    return b
        except Exception:
            continue
    return None


def _open_saved_draft(page: Any, ctx: FlowContext, out: FlowResult, button: Any) -> bool:
    """Go on with the saved draft: Continue, clicked once."""
    before = signature(page)
    if "saved draft" not in out.done:
        out.done.add("saved draft")
        ctx.say("SuccessFactors has the draft an earlier window saved; helper clicks Continue to go on with it.")
        try:
            button.click(timeout=15000)
        except Exception:
            pass
        if _moved(page, before) != "same":
            return True
    return _hand_over(page, ctx, "SuccessFactors asks what to do with the draft an earlier window saved. Click Continue "
                                 "in its box in the window; Start Over would delete the draft.") != "timeout"


def _posting(page: Any, ctx: FlowContext) -> bool:
    _close_popups(page)
    before = signature(page)
    link = _apply_link(page)
    pages = len(page.context.pages)
    if link is None:
        return _hand_over(page, ctx, "click Apply on the posting in the window.") != "timeout"
    try:
        target = urljoin(page.url, link.get_attribute("href") or "")
    except Exception:
        target = ""
    try:
        link.click(timeout=15000)
    except Exception:  # something popped up over it after the page loaded: close it and click once more
        _close_popups(page)
        if _saved_draft(page) is not None:
            return True  # the flow's next pass answers that box
        try:
            link.click(timeout=15000)
        except Exception:
            return _hand_over(page, ctx, "something on the page covers its Apply button. Close it and click Apply in "
                                         "the window.") != "timeout"
    page.wait_for_timeout(1500)
    manual = _visible(page, "a[id^='applyOption-'][id$='-manual']")
    if manual:  # Capgemini's "Apply now" opens a menu: "Apply Now", or "Start applying with LinkedIn" (never; 2026-12-14)
        manual[0].click(timeout=15000)
        page.wait_for_timeout(1500)
    if len(page.context.pages) > pages:  # opened in a new tab: helper keeps working in its own window
        new = page.context.pages[-1]
        url = new.url
        new.close()
        page.goto(url, wait_until="domcontentloaded")
    if _saved_draft(page) is not None or _moved(page, before) != "same" or _saved_draft(page) is not None:
        return True  # the application, or the box that asks about its saved draft
    # Sephora's Apply is a floating menu whose click left the posting as it was (2026-12-26): its own link,
    # /talentcommunity/apply/<job id>/, opens the application the same way
    if is_rmk_apply(target) and urlparse(target).hostname == urlparse(page.url).hostname:
        page.goto(target, wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        if _moved(page, before) != "same":
            return True
    return _hand_over(page, ctx, "the posting's Apply button didn't open SuccessFactors. Open it in the "
                                 "window.") != "timeout"


def _type_secret(page: Any, selector: str, value: str) -> bool:
    """The application login goes only into SuccessFactors' own pages."""
    if not is_sf_host(page.url):
        return False
    boxes = _visible(page, selector)
    if not boxes:
        return False
    boxes[0].fill(value)
    return True


def _site_key(page: Any) -> str:
    """The account key of the SuccessFactors site in front, whatever link led there: each of its pages carries the
    company's id in a hidden box (jobs.bmwgroup.com's Apply and a career5.successfactors.eu link both show "bmwag")."""
    if not is_sf_host(page.url):
        return ""
    try:
        company = page.evaluate("() => (document.querySelector('#career_company, input[name=career_company]') || {})"
                                ".value || ''")
    except Exception:
        company = ""
    ref = parse_ref(page.url)
    company = company or (ref.company if ref else "")
    return SFRef("", company).account_key if company else ""


def _has_account(page: Any, ctx: FlowContext) -> bool:
    """He has an account here, known by the posting's address or by this site's own company id. BMW's was known as
    jobs.bmwgroup.com only; a posting's direct SuccessFactors link began a second one and its window sat on the emailed
    code's page (2027-01-01)."""
    ctx.site = _site_key(page) or ctx.site
    found = ctx.knows_site(ctx.site) if ctx.site else ""
    if found == "long":  # made with the long password (NetJets, Celestica, ENGIE)
        try:
            ctx.credentials.uses_long = True
        except Exception:
            pass
    return ctx.has_account or bool(found)


def _noted(ctx: FlowContext, kind: str) -> None:
    """Record the account under the posting's address and under the site's company id."""
    ctx.on_account(kind)
    if ctx.site:
        ctx.note_site(ctx.site, bool(getattr(ctx.credentials, "uses_long", False)))


def _sign_in(page: Any, ctx: FlowContext, out: FlowResult) -> bool:
    creds = ctx.credentials
    if not (creds and creds.email and creds.password):
        return _hand_over(page, ctx, "sign in to SuccessFactors in the window (no application login in .env).") \
            != "timeout"
    known = _has_account(page, ctx)
    if not (known or {"created", "exists"} & out.done):
        link = _visible(page, "a:has-text('Create an account')")
        if link:  # no account known here: make one (one attempt)
            out.done.add("create")
            link[0].click(timeout=10000)
            page.wait_for_timeout(1500)
            return True
    if "sign in" in out.done:  # never retried
        return _hand_over(page, ctx, "SuccessFactors still asks you to sign in. Sign in in the window; helper "
                                     "carries on when the page moves.") != "timeout"
    out.done.add("sign in")
    before = signature(page)
    if not (_type_secret(page, "#username", creds.email) and _type_secret(page, "#password", _password_for(creds)[0])):
        return _hand_over(page, ctx, "sign in to SuccessFactors in the window.") != "timeout"
    buttons = _visible(page, "button:has-text('Sign In'), input[type=submit][value*='Sign']")
    if not buttons:
        return _hand_over(page, ctx, "click Sign In in the window.") != "timeout"
    if checkbox_captcha(page):  # Grainger's sign-in (2026-12-04): the login is typed, the box and the click are his
        return _hand_over(page, ctx, "SuccessFactors' sign-in has an \"I'm not a robot\" box. The login is typed in: "
                                     "tick the box (and solve any picture check), then click Sign In. helper never "
                                     "does (rule 6) and carries on when the page moves.") != "timeout"
    _close_popups(page)
    try:
        buttons[0].click(timeout=10000)
    except Exception:
        # Sephora (2026-12-26): Sign In sits inside styled <span class="aquabtn"><span> that take the pointer, so the
        # click timed out (once ending the fill and closing the window). That click never landed, so the button gets
        # its own click event, once
        if _moved(page, before, seconds=3) == "same":
            try:
                buttons[0].dispatch_event("click")
            except Exception:
                return _hand_over(page, ctx, "SuccessFactors' Sign In button didn't respond to helper. The login is "
                                             "typed in: click Sign In yourself; helper carries on when the page "
                                             "moves.") != "timeout"
    if _moved(page, before) == "same":
        errors = common.visible_errors(page.main_frame)
        why = f" ({'; '.join(errors[:2])})" if errors else ""
        return _hand_over(page, ctx, f"SuccessFactors didn't take the sign-in{why}. helper never retries it; sign in "
                                     "in the window and it carries on.") != "timeout"
    out.account = "signed in"
    _noted(ctx, "signed_in")
    return True


_ALREADY_RE = re.compile(r"(?i)\balready (exists|registered|in use)\b|\balready have an account\b|\bis already\b")
# on a page Create Account led to, only words that say the account exists (not any "is already")
_EXISTS_PAGE_RE = re.compile(r"(?i)\baccount already exists\b|\balready an account\b|\balready registered\b")


def _exists_sign_in(page: Any, ctx: FlowContext, out: FlowResult) -> bool:
    """"Account Already Exists ... Click Sign In": the page's own Sign In is pressed, once (Seagate, 2026-12-21; Teradyne, 2026-12-26: its button sits in styled
    <span class="aquabtn"> wrappers, and the page came back as one helper didn't recognise)."""
    out.done.add("exists")  # the sign-in that follows notes the account
    if "exists sign in" in out.done:
        return False
    buttons = _visible(page, "button:has-text('Sign In'), input[type=submit][value*='Sign'], a:has-text('Sign In'), "
                             "a:has-text('Sign in'), a:has-text('sign in')")
    if not buttons:
        return False
    out.done.add("exists sign in")
    before = signature(page)
    try:
        buttons[0].click(timeout=5000)
    except Exception:
        try:
            buttons[0].dispatch_event("click")
        except Exception:
            return False
    return _moved(page, before) != "same"


def _his_create(page: Any, ctx: FlowContext, out: FlowResult, message: str) -> bool:
    """Vatsal clicks Create Account. Once the page moves the account is his, so it's noted and the next window signs
    in (Westinghouse, 2026-12-09: the next window tried to create it again and stuck on the same button)."""
    if _hand_over(page, ctx, message) == "timeout":
        return False
    out.done.add("created")
    # only once the page has left the account form: on RWE's Quick Apply page (2026-12-28) a cookie box closing counted
    # as "the page moved", an account that was never made got noted, and the next window's sign-in was refused
    still_form = any(_visible(page, sel) for sel in ("#fbclc_userName", "#fbclc_createAccountButton", "#fbqa_apply"))
    if not still_form and not _ALREADY_RE.search(_text(page)):
        out.account = "created"
        _noted(ctx, "created")
    return True


_MIN_PASSWORD_RE = re.compile(r"(?i)password must be at least (\d+) characters")
_MAX_PASSWORD_RE = re.compile(r"(?i)password must not be longer than (\d+) characters")


def _password_for(creds: Any, rules: str = "") -> tuple[str, bool]:
    """(password, is the long one). The application password, or the long one (APPLICATION_PASSWORD_LONG) for an
    account made with it or a form whose rules ask for more characters (NetJets, 2026-12-14: "at least 13")."""
    long = getattr(creds, "long_password", None) or ""
    if long and getattr(creds, "uses_long", False):
        return long, True
    low, high = _MIN_PASSWORD_RE.search(rules), _MAX_PASSWORD_RE.search(rules)
    need, cap = int(low.group(1)) if low else 0, int(high.group(1)) if high else 10 ** 6
    if len(creds.password) < need and long and need <= len(long) <= cap:
        return long, True
    return creds.password, False


def _fill_phone(page: Any, phone: str) -> None:
    """NetJets' Create an Account form requires a phone: its Country/Region Code list ("United States (+1)") and the
    number (2026-12-14: helper left both empty and the account wasn't made). A US number only; otherwise his to fill."""
    digits = re.sub(r"\D", "", phone or "")
    if not (len(digits) == 11 and digits.startswith("1")) and len(digits) != 10:
        return
    root = page.main_frame
    try:
        if _visible(page, "#fbclc_ituCode"):
            labels = root.locator("#fbclc_ituCode option").all_inner_texts()
            us = next((t.strip() for t in labels if re.match(r"(?i)\s*United States\b.*\(\+1\)", t)), None)
            if us:
                root.locator("#fbclc_ituCode").select_option(label=us)
        if _visible(page, "#fbclc_phoneNumber") and not root.locator("#fbclc_phoneNumber").input_value():
            root.locator("#fbclc_phoneNumber").fill(digits[-10:])
    except Exception:
        pass


def _create(page: Any, ctx: FlowContext, out: FlowResult) -> bool:
    """SuccessFactors' Create an Account form with the application login (rule 8's exception, 2026-12-03)."""
    creds = ctx.credentials
    known = _has_account(page, ctx) or "exists" in out.done
    if creds and creds.email and creds.password and is_sf_host(page.url) and known and _visible(page, "#fbqa_apply"):
        # Hubbell (2026-12-26): Quick Apply's Apply makes an account, and one that exists already is refused
        # ("Account Already Exists", nothing sent). With the account known, helper signs in through "Please sign in"
        return _quick_sign_in(page, ctx, out)
    if not (creds and creds.email and creds.password) or "created" in out.done or not is_sf_host(page.url):
        return _hand_over(page, ctx, "create the SuccessFactors account in the window.") != "timeout"
    root = page.main_frame
    profile = ctx.applicant or {}
    for sel in ("#fbclc_userName", "#fbclc_emailConf"):
        _type_secret(page, sel, creds.email)
    password, is_long = _password_for(creds, _text(page))
    for sel in ("#fbclc_pwd", "#fbclc_pwdConf"):
        _type_secret(page, sel, password)
    if is_long:  # this site's account can only be the long one: sign in with it, in this run too (a sign-in after
        # Create Account, in the same window, would otherwise type the usual one; 2026-12-26)
        try:
            creds.uses_long = True
        except Exception:
            pass
        if getattr(creds, "note_long", None):
            creds.note_long()
    first, last = profile.get("first", ""), profile.get("last", "")
    if first and _visible(page, "#fbclc_fName"):
        root.locator("#fbclc_fName").fill(first)
    if last and _visible(page, "#fbclc_lName"):
        root.locator("#fbclc_lName").fill(last)
    country = profile.get("country") or "United States"
    try:
        if _visible(page, "#fbclc_country"):
            root.locator("#fbclc_country").select_option(label=country)
    except Exception:
        pass
    _fill_phone(page, profile.get("phone", ""))
    # who may see the profile: the widest choice (his keep_for_other_roles rule: yes to other roles)
    prefs = _visible(page, "input[name=fbclc_searPref]")
    if prefs:
        common.tick(prefs[0])
    # a cookie box that loaded after the page's first look covers the privacy statement and the documents: RWE's
    # Usercentrics dialog came up on its Quick Apply page a few seconds in (2026-12-28)
    _close_popups(page)
    accepted = _accept_privacy(page)
    before = signature(page)
    button = _visible(page, "#fbclc_createAccountButton")
    if not button:
        if _visible(page, "#fbqa_apply"):
            # Quick Apply: the account, the documents and the questions on one page, all sent by its Apply (Capgemini,
            # 2026-12-14). helper fills the documents and questions below the account fields like an application page
            # (Vatsal, 2026-12-17, McDonald's: "why can u not fill this usrself?") and, in auto mode, clicks Apply once
            # when nothing is missing (Vatsal, 2026-12-26: "yes"). The account is noted only once Apply went through
            # (a later run that finds it made is told "already exists" and signs in)
            out.done.add("created")
            if not accepted:
                out.done.add("privacy pending")
            ctx.say("SuccessFactors' one-page Quick Apply: the account fields are filled in; helper fills the documents "
                    "and questions below them too.")
            return not _form(page, ctx, out)
        return _his_create(page, ctx, out, "click Create Account in the window.")
    if not accepted:
        # its required data privacy statement isn't accepted: Create Account would only say "Terms of Use (required)"
        return _his_create(page, ctx, out, "SuccessFactors' Create an Account form is filled in, but its data privacy "
                                           "statement didn't open for helper. Click \"Read and accept the data privacy "
                                           "statement\", then Accept, then Create Account. helper carries on when the "
                                           "page moves.")
    out.done.add("created")  # one attempt, whatever happens
    if checkbox_captcha(page):
        return _his_create(page, ctx, out, "SuccessFactors' Create an Account form has an \"I'm not a robot\" box. The "
                                           "form is filled in: tick the box (and solve any picture check), then click "
                                           "Create Account. helper never does (rule 6) and carries on when the page moves.")
    try:
        button[0].click(timeout=10000)
    except Exception:
        # Westinghouse (2026-12-09): the button never became clickable after the Terms of Use dialog, and the timeout
        # closed the window. Nothing was sent, so the filled form is his to finish.
        return _his_create(page, ctx, out, "SuccessFactors' Create Account button didn't respond to helper. The form is "
                                           "filled in: check the Terms of Use (accept them if they're still open), then "
                                           "click Create Account yourself. helper never retries it and carries on when "
                                           "the page moves.")
    moved = _moved(page, before)
    text = _text(page)
    # Seagate (2026-12-21) answers Create Account with a page of its own, "Account Already Exists ... Click Sign In",
    # whose Sign In is a button: helper took the new page for an account it had made and stopped on it
    if (moved == "same" and _ALREADY_RE.search(text)) or (moved == "changed" and _EXISTS_PAGE_RE.search(text)):
        if _exists_sign_in(page, ctx, out):
            return True
    if moved == "same" or _stage(page) == "create":
        # still the Create an Account page, so no account was made: Churchill Downs (2026-12-21) opened its data
        # privacy statement over the form ("Terms of Use (required)"), and helper noted an account that didn't exist.
        # Accepting the statement is helper's (Vatsal, 2026-11-28); Create Account stays one click, so it's his now
        accepted = _click_accept(page, seconds=3)
        errors = [e for e in common.visible_errors(root) if not (accepted and "terms of use" in e.lower())]
        why = f" ({'; '.join(errors[:2])})" if errors else ""
        note = " helper accepted the data privacy statement it opened." if accepted else ""
        return _his_create(page, ctx, out, f"SuccessFactors didn't make the account on Create Account{why}.{note} Check "
                                           "the form, then click Create Account. helper never clicks it twice and "
                                           "carries on when the page moves.")
    if _stage(page) == "passcode":
        # the account counts once its emailed passcode is taken: Crocs' was noted at Create, its code never came, and
        # the next window's sign-in was refused, "Invalid email address or password" (2026-12-14)
        out.done.add("code pending")
        return True
    _note_created(out, ctx)
    return True


_DIALOG = ":is([role=dialog], .modal-content)"


def _quick_sign_in(page: Any, ctx: FlowContext, out: FlowResult) -> bool:
    """Quick Apply's "Please sign in" opens a Sign In box over the page (Hubbell's openSignInModal, 2026-12-26): the
    application login goes in there, once."""
    creds = ctx.credentials
    if "sign in" in out.done:  # never retried
        return _hand_over(page, ctx, "SuccessFactors still asks you to sign in: use the page's 'Please sign in' (or "
                                     "'EXISTING USER LOGIN') link. helper carries on when the page moves.") != "timeout"
    out.done.add("sign in")
    # its link says "Please sign in" (Hubbell, SPX) or "EXISTING USER LOGIN" (CRH); both open openSignInModal()
    link = _visible(page, "a[onclick*='openSignInModal'], a:has-text('Please sign in'), a:has-text('please sign in')")
    password = []
    if link:
        try:
            link[0].click(timeout=10000)
        except Exception:
            link = []
    deadline = time.monotonic() + 8
    while link and not password and time.monotonic() < deadline:
        page.wait_for_timeout(500)
        password = _visible(page, f"{_DIALOG} input[type=password]")
    email = f"{_DIALOG} input:is([type=text], [type=email], :not([type]))"
    if not (password and _type_secret(page, email, creds.email)
            and _type_secret(page, f"{_DIALOG} input[type=password]", _password_for(creds)[0])):
        return _hand_over(page, ctx, "your SuccessFactors account exists, so this Quick Apply needs a sign-in, and "
                                     "helper couldn't use its sign-in box ('Please sign in' or 'EXISTING USER LOGIN'). "
                                     "Sign in there yourself; helper carries on when the page moves.") != "timeout"
    if checkbox_captcha(page):
        return _hand_over(page, ctx, "SuccessFactors' Sign In box has an \"I'm not a robot\" box. The login is typed "
                                     "in: tick the box, then click Sign In. helper never does (rule 6) and carries on "
                                     "when the page moves.") != "timeout"
    buttons = _visible(page, f"{_DIALOG} :is(button, input[type=submit], input[type=button], a)")
    buttons = [b for b in buttons if re.search(r"(?i)^\s*sign\s*in\s*$",
                                               (b.inner_text() or b.get_attribute("value") or ""))]
    if not buttons:
        return _hand_over(page, ctx, "click Sign In in the window.") != "timeout"
    before = signature(page)
    try:
        buttons[0].click(timeout=10000)
    except Exception:
        buttons[0].dispatch_event("click")
    if _moved(page, before) == "same":
        errors = common.visible_errors(page.main_frame)
        why = f" ({'; '.join(errors[:2])})" if errors else ""
        return _hand_over(page, ctx, f"SuccessFactors didn't take the sign-in{why}. helper never retries it; sign in "
                                     "in the window and it carries on.") != "timeout"
    out.account = "signed in"
    _noted(ctx, "signed_in")
    return True


def _note_created(out: FlowResult, ctx: FlowContext) -> None:
    out.done.discard("code pending")
    out.account = "created"
    _noted(ctx, "created")


def _accept_privacy(page: Any) -> bool:
    """"Read and accept the data privacy statement": a dialog with Accept (Vatsal accepts these, 2026-11-28). False
    when the form asks for it and helper couldn't accept it."""
    # "Taken note of" once RWE's UK-English statement is acknowledged (2026-12-28)
    if re.search(r"(?i)has been accepted|\btaken note of\b", _text(page)):
        return True
    link = _visible(page, "#dataPrivacyId")
    if not link:
        return True
    link[0].click(timeout=10000)
    # the dialog can take seconds: Churchill Downs' long notice opened after the old fixed 1.5-second pause, Accept was
    # never clicked, and Create Account only said "Terms of Use (required)" (2026-12-21)
    return _click_accept(page)


# Teleflex's privacy notice says "Acknowledge" (beside Decline and Print, 2026-12-19), RWE's UK-English one "Take
# note of" (2026-12-28). Never the cookie banner's "Accept All Cookies"
_ACCEPT_RE = re.compile(r"(?i)accept|i accept|agree|i agree|acknowledge|i acknowledge|take note of( and continue)?")


def _click_accept(page: Any, seconds: float = 10) -> bool:
    """Click an open dialog's Accept once it shows (up to `seconds`). False when none appeared."""
    deadline = time.monotonic() + seconds
    while True:
        for b in _visible(page, "button, input[type=button]"):
            try:
                label = (b.inner_text() or b.get_attribute("value") or "").strip()
            except Exception:
                continue
            if _ACCEPT_RE.fullmatch(label):
                b.click(timeout=5000)
                page.wait_for_timeout(800)
                return True
        if time.monotonic() >= deadline:
            return False
        page.wait_for_timeout(500)


_CONTINUE_RE = re.compile(r"(?i)^\s*(continue|verify|submit|next)\s*$")


def _passcode(page: Any, ctx: FlowContext, out: FlowResult) -> bool:
    """The one-time passcode SuccessFactors emails for a new account, read from Gmail and typed in (once a run; a
    second code page is Vatsal's)."""
    def his(message: str) -> bool:  # he enters it; once the page moves, a new account is made
        if _hand_over(page, ctx, message) == "timeout":
            return False
        if "code pending" in out.done:
            _note_created(out, ctx)
        return True

    if ctx.from_email is None or "emailed code" in out.done:
        return his("SuccessFactors emailed you a one-time passcode. Enter it in the window; helper carries on when the "
                   "page moves.")
    out.done.add("emailed code")
    ctx.say("SuccessFactors emailed a one-time passcode; helper is reading it from Gmail (up to 4 minutes).")
    code = ctx.from_email("successfactors", time.time() - 300, urlparse(page.url).hostname or "")
    if not code:
        ctx.say("No passcode email came from this company's SuccessFactors site.")
        return his("enter the passcode SuccessFactors emailed you in the window.")
    if not mailcodes.enter_code(page.main_frame, code):
        return his("helper couldn't type the passcode into SuccessFactors' box; enter it in the window.")
    before = signature(page)
    for b in _visible(page, "button, input[type=submit], input[type=button], a[role=button]"):
        try:
            label = (b.inner_text() or b.get_attribute("value") or "").strip()
        except Exception:
            continue
        if _CONTINUE_RE.match(label):
            b.click(timeout=10000)
            break
    if _moved(page, before) == "same" and _stage(page) == "passcode":
        return his("SuccessFactors still asks for the passcode after helper typed it in; finish it in the window.")
    ctx.say("helper typed in the passcode SuccessFactors emailed (read from Gmail, never shown), and it was taken.")
    if "code pending" in out.done:
        _note_created(out, ctx)
    return True


# --------------------------------------------------------------------------- the application page

_FIELDS_JS = r"""() => {
  const vis = e => !!(e.offsetParent || e.getClientRects().length);
  const txt = s => (s || '').replace(/\s+/g, ' ').trim();
  const byIds = ids => txt((ids || '').split(/\s+/).filter(Boolean).map(i => (document.getElementById(i) || {}).innerText || '').join(' '));
  const fieldBox = e => e.closest('.RCMFormField, .rcmFormQuestionElement');
  const GENERIC = /^\W*(please\s+)?(select|choose)(\s+one(\s+of\s+the\s+(options?|following))?|\s+an\s+option)?\W*$/i;
  // the question a generic label stands under: the text of the row just above, if that row holds no field of its own
  const askedAbove = e => {
    let r = e.closest('tr'); r = r && r.previousElementSibling;
    for (let i = 0; r && i < 2; i++, r = r.previousElementSibling) {
      if (r.querySelector('input:not([type=hidden]), select, textarea, [role=combobox], [role=radiogroup]')) return '';
      const t = txt((r.querySelector('[role=heading]') || r).innerText);
      if (t) return t.length > 300 ? t.slice(-300).replace(/^\S*\s/, '') : t;
    }
    return '';
  };
  const labelOf = e => {
    let t = byIds(e.getAttribute('aria-labelledby'));
    if (!t && e.hasAttribute('ui5-date-picker')) {  // a UI5 date picker: its own name, or the label of its box
      const box = e.closest('.datePicker'); const l = box && box.id && document.querySelector(`label[for="${CSS.escape(box.id)}"]`);
      t = txt((l && l.innerText) || e.getAttribute('accessible-name') || e.title || '');
    }
    if (!t && e.id) { const l = document.querySelector(`label[for="${CSS.escape(e.id)}"]`); if (l) t = txt(l.innerText); }
    if (!t) { const b = fieldBox(e); const l = b && b.querySelector('label'); if (l) t = txt(l.innerText); }
    if (!t) t = txt(e.getAttribute('aria-label') || e.title || '');
    if (!t && e.tagName === 'FIELDSET') { const lg = e.querySelector('legend'); if (lg) t = txt(lg.textContent); }  // ENGIE's sr-only legend
    // "Please select one of the options" under a heading row that holds the question (Hubbell, 2026-12-26)
    if (GENERIC.test(t)) { const q = askedAbove(e); if (q) t = q + (/\*$/.test(t) ? ' *' : ''); }
    return t;
  };
  // a radio's own words: its aria-labelledby, else Quick Apply's <label for> (McDonald's Gender, 2026-12-17)
  const radioText = r => { const l = r.id && document.querySelector(`label[for="${CSS.escape(r.id)}"]`);
    return byIds(r.getAttribute('aria-labelledby')) || txt(l ? l.innerText : '') || txt(r.innerText) || txt(r.getAttribute('aria-label')); };
  const heads = [...document.querySelectorAll('[id$="topBar"]')].map(h => [h, txt(h.innerText)]);
  const sectionOf = e => { let s = ''; for (const [h, name] of heads) { if (h.compareDocumentPosition(e) & Node.DOCUMENT_POSITION_FOLLOWING) s = name; } return s; };
  document.querySelectorAll('[data-sf-key]').forEach(e => e.removeAttribute('data-sf-key'));
  const out = []; const seen = {}; const done = new Set();
  const add = (el, kind, extra) => {
    if (!vis(el) || done.has(el)) return;
    done.add(el);
    let label = labelOf(el);
    const box = fieldBox(el);
    const required = /^\*|\*$/.test(label) || !!(box && box.querySelector('.requiredField')) || el.getAttribute('aria-required') === 'true';
    label = label.replace(/^\*\s*/, '').replace(/\s*\*$/, '').trim();  // Quick Apply puts the star last: "City:*"
    const section = sectionOf(el);
    const name = el.getAttribute('name') || '';
    let key = (name && !/^\d/.test(name) ? name : 'lbl:' + label.toLowerCase().slice(0, 80)) + '@' + section;
    seen[key] = (seen[key] || 0) + 1;
    if (seen[key] > 1) key += '#' + seen[key];
    el.setAttribute('data-sf-key', key);
    // a box's own limit (Churchill Downs' "Why do you think you will be successful...?" takes 200 characters,
    // 2026-12-21: a 634-character draft didn't fit), else the one written beside the question with no maxlength
    // behind it, "Answer size should be 1 characters or less." (ENGIE's sponsorship box, 2026-12-27: "No" was refused)
    const sizeBox = el.closest('.checkbox_column_wrapper') || el.closest('li');
    const sizeSaid = sizeBox ? [...sizeBox.querySelectorAll('.questionAnswerMsg')].map(s => s.textContent).join(' ') : '';
    const stated = /\b(\d{1,5})\s*characters? or less\b/i.exec(sizeSaid);
    out.push(Object.assign({key, kind, label, required, section, name, id: el.id || '',
      value: kind === 'radio' ? '' : (el.value || ''), disabled: !!el.disabled,
      max: el.maxLength > 0 ? el.maxLength : (stated ? +stated[1] : null)}, extra || {}));
  };
  // one query, so the fields come in page order: a job's or a school's fields are read as one entry
  // SuccessFactors' dates are UI5 web components (<ui5-date-picker-...>, the box inside their shadow DOM; Hyundai,
  // 2026-12-04: the signature date and every job's From and End Date were missed)
  // Quick Apply's own boxes are plain inputs named tor__f... (McDonald's Mobile Phone, City, salary; 2026-12-17)
  const plain = 'input[name^="tor__f"]:not([type=hidden]):not([type=radio]):not([type=checkbox]):not([type=button]):not([type=submit])';
  // a single checkbox question, SAP's fd checkbox hidden behind its label (SPX's "Do you agree to these terms?",
  // 2026-12-26: never read, so Quick Apply showed "is required")
  const ticks = 'input[type=checkbox][name^="tor__f"]';
  // the ordinary application page's own checkboxes: only a required one is a question (Acuity's "By submitting your
  // application, you agree to this process.", 2026-12-31: never read, and SuccessFactors refused Apply). Optional ones
  // stay as they are: BMW's veteran categories, Apex Tool Group's shifts
  const agree = '.checkBoxField input[type=checkbox]';
  const needed = e => { const b = fieldBox(e); return e.getAttribute('aria-required') === 'true' || !!(b && b.querySelector('.requiredField')); };
  document.querySelectorAll(`[ui5-date-picker], input[placeholder="MM/DD/YYYY"], input[id$="_txtFld"], input[name^="VFLD"], ${plain}, ${ticks}, ${agree}, textarea, input[id$="_input"], [role=radiogroup]`).forEach(e => {
    if (e.getAttribute('role') === 'radiogroup') {
      // plain radio inputs in a <fieldset role=radiogroup> too (ENGIE's Quick Apply questions, 2026-12-27: "Are you
      // willing to work at the required location?" was never read, and Apply was refused as unanswered)
      // (only when the group has no role=radio: SAP's own groups keep a hidden input behind each role=radio)
      const aria = [...e.querySelectorAll('[role=radio]')];
      const radios = aria.length ? aria : [...e.querySelectorAll('input[type=radio]')];
      if (radios.some(r => /^fbclc_/.test(r.getAttribute('name') || ''))) return;  // the account's own (Make My Profile Visible to)
      const options = radios.map(radioText);
      const checked = radios.find(r => r.getAttribute('aria-checked') === 'true' || r.checked === true);
      add(e, 'radio', {options, value: checked ? radioText(checked) : ''});
    } else if (e.type === 'checkbox') { if (e.matches(ticks) || needed(e)) add(e, 'checkbox', {value: e.checked ? 'Yes' : ''}); }
    else if (e.hasAttribute('ui5-date-picker')) add(e, 'date', {value: e.getAttribute('value') || ''});
    else if (e.getAttribute('placeholder') === 'MM/DD/YYYY' && !e.getRootNode().host) add(e, 'date');
    else if (e.tagName === 'TEXTAREA') add(e, 'textarea');
    else if (/_input$/.test(e.id)) {
      const base = e.id.slice(0, -'_input'.length);
      if (document.getElementById(base + '_selectButton')) add(e, 'select', {base});
    } else add(e, 'text');
  });
  // a question SuccessFactors draws with no choices at all (Hyundai, 2026-12-03): the employer's broken setup
  const broken = [...document.querySelectorAll('*')].filter(e => e.childElementCount === 0 && vis(e) && txt(e.innerText) === 'No answer options are available for this question.')
    .map(e => { const b = e.closest('.RCMFormField, .rcmFormQuestionElement') || e.parentElement; const l = b && b.querySelector('label');
                return txt(l ? l.innerText : '').replace(/^\*\s*/, ''); });
  return {fields: out, broken};
}"""

# the jobs' section: Hyundai's "Employment History", Grainger's "Work Experience" (2026-12-04), Armstrong's "Please
# provide the 3 most recent employers" (2026-12-09), Westinghouse's "Previous Employment - List a minimum of 5 years
# beginning with the most recent." (2026-12-09); the schools': "Formal Education", Armstrong's "Please provide your
# formal education", Westinghouse's plain "Education"
# Amtrak's "What is your professional experience?" (its job rows were left out without a word, found 2026-12-31)
_WORK_SECTION_RE = re.compile(r"(?i)\b(employment history|(previous|prior|past) employment|work (experience|history)"
                              r"|professional experience|employers)\b")
# Yazaki asks "What is your educational background?" (2026-12-23: both schools were "no row for it"), Ventura Foods
# "What is your education background? (Starting with your highest level of education)" (2026-12-29: the same). So did
# Amtrak's "What is your educational history?", Wagner's "Education (optional)", Tractor Supply's "Please tell us about
# your Education", CGNA's "Please list your education history" and Fiery's "Academic qualification" (from the saved pages
# of all 18 runs that left the schools unfinished, 2026-12-31)
_SCHOOL_SECTION_RE = re.compile(
    r"(?i)(?<!continuing )\beducation(?:al)?\b(?=\W*(?:$|\(|(?:background|history|details?|information|qualifications?|"
    r"records?|summary)\b))|\bacademic (?:qualifications?|background|history|details?|information|records?)\b")
_SKIP_SECTIONS = ("My Documents", "Certifications/Licenses", "Language Skills")


def _row_section(name: str) -> bool:
    return bool(_WORK_SECTION_RE.search(name or "") or _SCHOOL_SECTION_RE.search(name or ""))


_EEO_RE = re.compile(r"(?i)\b(gender|race|ethnic|hispanic|latino|veteran|disabilit|sexual orientation|pronoun)")


def _read(page: Any) -> dict[str, Any]:
    try:
        return dict(page.main_frame.evaluate(_FIELDS_JS))
    except Exception:
        return {"fields": [], "broken": []}


def _expand(page: Any) -> None:
    for link in _visible(page, "a:has-text('Expand all sections')"):
        try:
            link.click(timeout=5000)
            page.wait_for_timeout(1500)
        except Exception:
            pass


def _el(page: Any, key: str) -> Any:
    return page.main_frame.locator(f"[data-sf-key={json.dumps(key, ensure_ascii=False)}]").first


def _list_options(page: Any, field: dict[str, Any]) -> list[str]:
    """A dropdown's choices: its list opens with its button (and the page's list is read through aria-controls)."""
    js = r"""(id) => { const e = document.getElementById(id); const ctl = e && e.getAttribute('aria-controls');
      let list = ctl && document.getElementById(ctl);
      const items = list ? [...list.querySelectorAll('li, [role=option]')] : [];
      return items.filter(i => i.offsetParent || i.getClientRects().length).map(i => (i.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean); }"""
    options: list[str] = []
    for attempt in range(2):  # a list still closing from the last pick can swallow the click (Grainger, 2026-12-04)
        try:
            page.main_frame.locator(f"[id={json.dumps(field['base'] + '_selectButton', ensure_ascii=False)}]").click(timeout=5000)
            page.wait_for_timeout(900)
            options = list(page.main_frame.evaluate(js, field["id"]))
            if not options:  # no aria-controls: the list that just opened
                options = list(page.main_frame.evaluate(r"""() => [...document.querySelectorAll('ul[role=listbox] li, [role=listbox] [role=option]')]
                  .filter(i => i.offsetParent).map(i => (i.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean)"""))
        except Exception:
            options = []
        finally:
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            page.wait_for_timeout(300)
        if options:
            break
        page.wait_for_timeout(700)
    return [o for o in dict.fromkeys(options) if o.lower() != "no selection"]


def _pick(page: Any, field: dict[str, Any], option: str, search: Optional[str] = None) -> bool:
    """Choose an option in a SuccessFactors dropdown (typing `search` first when its list is long)."""
    target = " ".join(option.lower().split())
    item_js = r"""([id, want]) => { const e = document.getElementById(id); const ctl = e && e.getAttribute('aria-controls');
      const scope = (ctl && document.getElementById(ctl)) || document;
      const items = [...scope.querySelectorAll('li, [role=option]')].filter(i => i.offsetParent || i.getClientRects().length);
      const hit = items.find(i => (i.innerText || '').replace(/\s+/g, ' ').trim().toLowerCase() === want);
      if (!hit) return false; hit.setAttribute('data-sf-pick', '1'); return true; }"""
    root = page.main_frame
    clear = "() => document.querySelectorAll('[data-sf-pick]').forEach(e => e.removeAttribute('data-sf-pick'))"
    # two tries: right after a pick, a list still closing swallowed the next dropdown's click, so every other answer
    # on Grainger's page didn't take (2026-12-04)
    for attempt in range(2):
        try:
            if attempt:
                field = _current_fields(page).get(field.get("key", ""), field)  # the page may have redrawn
            box = root.locator(f"[id={json.dumps(field['id'], ensure_ascii=False)}]")
            if box.is_disabled():
                return False
            if search:
                box.click(timeout=5000)
                box.fill("")
                box.press_sequentially(search, delay=60)
                page.wait_for_timeout(1200)
            else:
                root.locator(f"[id={json.dumps(field['base'] + '_selectButton', ensure_ascii=False)}]").click(timeout=5000)
                page.wait_for_timeout(500)
            deadline = time.monotonic() + 3
            found = False
            while True:
                root.evaluate(clear)
                if root.evaluate(item_js, [field["id"], target]):
                    found = True
                    break
                if time.monotonic() >= deadline:
                    break
                page.wait_for_timeout(300)
            if not found:
                page.keyboard.press("Escape")
                page.wait_for_timeout(700)
                if search:
                    # the typed search stays in the box: Seagate's "Other" after "Others" wasn't found read as already
                    # chosen, and nothing was picked (2026-12-21)
                    try:
                        box.fill("")
                    except Exception:
                        pass
                continue
            root.locator("[data-sf-pick='1']").first.click(timeout=5000)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if " ".join(box.input_value(timeout=2000).lower().split()) == target:
                    page.wait_for_timeout(300)
                    return True
                page.wait_for_timeout(300)
        except Exception:
            page.wait_for_timeout(700)
    return False


def _choose_radio(page: Any, key: str, option: str) -> bool:
    js = r"""([key, want]) => { const g = document.querySelector(`[data-sf-key="${CSS.escape(key)}"]`); if (!g) return null;
      const txt = s => (s || '').replace(/\s+/g, ' ').trim().toLowerCase();
      const aria = g.querySelectorAll('[role=radio]');  // plain inputs only in a group with no role=radio (ENGIE)
      for (const r of (aria.length ? aria : g.querySelectorAll('input[type=radio]'))) {
        const by = (r.getAttribute('aria-labelledby') || '').split(/\s+/).map(i => (document.getElementById(i) || {}).innerText || '').join(' ');
        const own = r.id && document.querySelector(`label[for="${CSS.escape(r.id)}"]`);  // Quick Apply's plain radios
        if (txt(by || (own ? own.innerText : '') || r.innerText) === want) {
          const click = document.getElementById(r.id.replace(/_anchor$/, '_radio')) || r;
          // SAP's fd-radio inputs are hidden behind their labels: the label takes the click (PACCAR, Skyworks,
          // 2026-12-17: clicking the input timed out, so Gender stayed unanswered)
          (own && click === r && r.tagName === 'INPUT' ? own : click).setAttribute('data-sf-pick', '1'); return r.id; } }
      return null; }"""
    checked = "(id) => { const r = document.getElementById(id); return !!r && (r.getAttribute('aria-checked') === 'true' || r.checked === true); }"
    root = page.main_frame
    try:
        root.evaluate("() => document.querySelectorAll('[data-sf-pick]').forEach(e => e.removeAttribute('data-sf-pick'))")
        rid = root.evaluate(js, [key, " ".join(option.lower().split())])
        if not rid:
            return False
        try:
            root.locator("[data-sf-pick='1']").first.click(timeout=5000)
        except Exception:
            pass
        page.wait_for_timeout(500)
        if not root.evaluate(checked, rid):  # a click Playwright couldn't land: the radio's own click, as a person's
            root.evaluate("(id) => { const r = document.getElementById(id); if (r) r.click(); }", rid)
            page.wait_for_timeout(500)
        return bool(root.evaluate(checked, rid))
    except Exception:
        return False


def _type(page: Any, key: str, value: str, slow: bool = False) -> bool:
    el = _el(page, key)
    try:
        inner = el.locator("input")  # a UI5 date picker's own box, inside its shadow DOM (locators reach it)
        box = inner.first if inner.count() else el
        if slow:  # SuccessFactors' date box keeps only typed keys
            box.click(timeout=5000)
            box.fill("")
            box.press_sequentially(value, delay=50)
            box.press("Tab")
        else:
            box.fill(value)
        return box.input_value() == value
    except Exception:
        return False


def _questions(page: Any) -> tuple[list[FormQuestion], dict[str, dict[str, Any]], list[str]]:
    """The application's own questions (not the job and school rows, which come from the resume and profile)."""
    seen = _read(page)
    fields: dict[str, dict[str, Any]] = {}
    questions: list[FormQuestion] = []
    for f in seen.get("fields", []):
        if f["section"] in _SKIP_SECTIONS or _row_section(f["section"]) or not f["label"] or f.get("disabled"):
            continue
        options = list(f.get("options") or [])
        if f["kind"] == "select":
            options = _list_options(page, _current_fields(page).get(f["key"], f))
            if not options:  # "No answer options are available": nothing to choose
                continue
        fields["sf:" + f["key"]] = f
        questions.append(FormQuestion(
            label=f["label"], field_name="sf:" + f["key"],
            type={"select": "select", "radio": "radio", "textarea": "textarea", "date": "date",
                  "checkbox": "boolean"}.get(f["kind"], "text"),
            required=bool(f["required"]), options=options, section="eeoc" if _EEO_RE.search(f["label"]) else "questions",
            searchable=f["kind"] == "select" and len(options) >= 90,
            max_length=f.get("max") if f["kind"] in ("text", "textarea") else None))
    return questions, fields, [b for b in seen.get("broken", []) if b]


def _fill(page: Any, answers: list[Any], fields: dict[str, dict[str, Any]], ctx: FlowContext) -> list[common.FieldResult]:
    results: list[common.FieldResult] = []
    _expand(page)  # a section closed while the window waited for Claude's answers
    _read(page)  # tag the fields again: an upload or a pick redraws the page
    for a in answers:
        if a.kind in ("skip", "unknown") or a.value is None or a.field not in fields:
            continue
        f = fields[a.field]
        key = f["key"]
        current = _current_fields(page).get(key)
        if current is None:
            others = {fields[b.field]["key"] for b in answers if b.field in fields and b.field != a.field}
            current = _found_again(page, f, others)
            if current is not None:
                f, key = dict(f, key=current["key"]), current["key"]
        if current is None:
            results.append(common.FieldResult(a.field, a.label, False, a.value, "not found"))
            continue
        if _holds(f["kind"], current.get("value") or "", a.value):
            results.append(common.FieldResult(a.field, a.label, True, a.value, ""))
            continue
        if f["kind"] == "select":
            if a.searchable and a.value not in (a.options or []):  # past the entries a long list shows: search
                ok = _pick(page, current, a.value, search=a.value[:24])
            else:
                ok = _pick(page, current, a.value) or (a.searchable and _pick(page, current, a.value,
                                                                              search=a.value[:24]))
        elif f["kind"] == "radio":
            ok = _choose_radio(page, key, a.value)
        elif f["kind"] == "checkbox":
            ok = _tick_box(page, key, a.value)
        elif f["kind"] == "date":
            ok = _type(page, key, _mmddyyyy(a.value), slow=True)
        else:
            ok = _type(page, key, a.value)
        results.append(common.FieldResult(a.field, a.label, ok, a.value, "" if ok else "not taken"))
        ctx.pause()
    return results


# BMW's optional "Expected Salary (Gross)" looked like any text box; it refused "Negotiable" with "Invalid number." beside
# it only when the draft was saved, so nothing was (2027-01-01)
_WANTS_NUMBER_RE = re.compile(r"(?i)\binvalid (?:number|amount)\b|\bnot a (?:valid )?number\b|"
                              r"\b(?:enter|must be|only|valid)\b[^.]{0,30}\b(?:numbers?|numeric|digits)\b")
_BOX_MESSAGE_JS = r"""
e => {
  for (let b = e.parentElement, i = 0; b && i < 6; b = b.parentElement, i++) {
    if (b.querySelectorAll('input:not([type=hidden]), select, textarea').length > 1) return '';  // another box's too
    const says = [...b.querySelectorAll('[role=alert], .rcmValidationMsgArea')]
      .find(x => x.getClientRects().length && x.innerText.trim());
    if (says) return says.innerText.trim();
  }
  return '';
}
"""


def _retype_numbers(page: Any, answers: list[Any], fields: dict[str, dict[str, Any]],
                    ctx: FlowContext) -> list[common.FieldResult]:
    """Text answers in boxes that turned out to take only a number: asked again as a numbers-only question, so a salary
    gets his number (Vatsal, 2026-11-30). With none to give, an optional box is emptied and a required one stays his."""
    done: list[common.FieldResult] = []
    _read(page)  # a refused save can redraw the page
    for a in list(answers):
        f = fields.get(a.field)
        if f is None or f["kind"] != "text" or a.value is None or re.fullmatch(r"[\d.,]+", a.value):
            continue
        try:
            says = _el(page, f["key"]).evaluate(_BOX_MESSAGE_JS, timeout=3000) or ""
        except Exception:
            continue
        if not _WANTS_NUMBER_RE.search(says):
            continue
        asked = FormQuestion(label=a.label, field_name=a.field, type="number", required=a.required)
        number = next((n.value for n in ctx.plan([asked])
                       if n.kind == "auto" and re.fullmatch(r"[\d.,]+", n.value or "")), None)
        if number is None and a.required:
            continue
        ok = _type(page, f["key"], number or "")
        if ok:
            a.value = number
        done.append(common.FieldResult(a.field, a.label, ok, number, "" if ok else "not taken"))
    return done


def _tick_box(page: Any, key: str, value: str) -> bool:
    """A single checkbox: ticked for a yes, left for a no. The box itself is hidden behind its label (SPX, 2026-12-26)."""
    box = _el(page, key)
    try:
        if re.fullmatch(r"(?i)\s*(no|false|unchecked)?\s*", value or ""):
            return not box.is_checked()
        return common.tick(box)
    except Exception:
        return False


def _found_again(page: Any, f: dict[str, Any], others: set[str]) -> Optional[dict[str, Any]]:
    """The same question under a new key: the page redrew while the window waited for Claude, and every Job-Specific
    question of Yazaki's Ford posting read as "not found" though the page showed them (2026-12-23). Only one field
    with the same label and kind, outside the job and school rows and not another answer's box, is taken."""
    want = " ".join((f.get("label") or "").lower().split())
    same = [c for c in _read(page).get("fields", [])
            if c["key"] not in others and c["kind"] == f["kind"] and not c.get("disabled")
            and " ".join((c.get("label") or "").lower().split()) == want
            and c["section"] not in _SKIP_SECTIONS and not _row_section(c["section"])]
    if len(same) > 1 and f.get("section"):
        same = [c for c in same if c["section"] == f["section"]] or same
    return same[0] if len(same) == 1 else None


def _holds(kind: str, current: str, wanted: str) -> bool:
    """The box already shows this answer, from a draft saved on an earlier pass. Westinghouse (2026-12-10): after a
    second sign-in, helper set its Yes/No dropdowns and the "57,000.00" salary again and reported them as not taken."""
    have, want = " ".join((current or "").lower().split()), " ".join((wanted or "").lower().split())
    if not have or not want:
        return False
    if kind == "date":
        return have == _mmddyyyy(wanted).lower()
    if have == want:
        return True
    a, b = (re.fullmatch(r"\$?\s*(\d[\d,]*(?:\.\d+)?)", s) for s in (have, want))
    if a and b:
        try:
            return float(a.group(1).replace(",", "")) == float(b.group(1).replace(",", ""))
        except ValueError:
            return False
    return False


def _mmddyyyy(value: str) -> str:
    """SuccessFactors' date boxes take MM/DD/YYYY: "May 1, 2027" (the start-date rule's wording) didn't take
    (Westinghouse, 2026-12-09)."""
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%B %Y", "%b %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime((value or "").strip(), fmt).strftime("%m/%d/%Y")
        except ValueError:
            continue
    return value


def _current_fields(page: Any) -> dict[str, dict[str, Any]]:
    return {f["key"]: f for f in _read(page).get("fields", [])}


# --------------------------------------------------------------------------- documents and the resume's rows

# Hyundai labels the boxes "Resume/CV" and "Cover Letter", Armstrong "Resume" and "Cover letter" (2026-12-07: its
# attached resume read as missing). The section's own note says "resume or cover letters" in lower case.
_UPLOADED_JS = r"""() => { const all = document.body.innerText; const s = all.indexOf('My Documents');
  const t = s >= 0 ? all.slice(s) : all;
  const find = (re, from) => { const m = re.exec(t.slice(from)); return m ? from + m.index : -1; };
  const part = (a, b) => { const i = find(a, 0); if (i < 0) return ''; const j = find(b, i + 1); return t.slice(i, j > i ? j : i + 400); };
  const up = /Download document|Delete document|Edit document|\.(pdf|docx?|txt)\b/i;
  return {resume: up.test(part(/Resume/, /Cover [Ll]etter|Additional Document|Please attach|Profile Information/)),
          cover: up.test(part(/Cover [Ll]etter/, /Additional Document|Please attach|Profile Information/))}; }"""

# One document box, found by its own label: the file in it and what its button does. An empty box offers "Upload a Resume"
# or "Attach a Cover Letter"; a filled one "Delete document X", or "Edit document X" when the file is required (that button
# takes another file in place of the old). Once a file is deleted its box stays in the page, hidden, and a new empty one
# comes after it, so only boxes that show count; the button alone hides for some seconds after an upload. The button is
# marked for the click. `forget` takes the old file's name off the box, so the same name showing again is the new upload.
# Read right on all 170 saved pages with such a box (2027-01-01).
_BOX_JS = r"""({kind, forget}) => { const txt = s => (s || '').replace(/\s+/g, ' ').trim();
  const RESUME = /\b(resume|cv|curriculum vitae)\b|r.sum.\b/i, LETTER = /\bcover(ing)? letter\b/i;
  // "Resume/Cover Letter" is one box for both (Scotiabank): the resume's
  const is = name => kind === 'resume' ? RESUME.test(name) : LETTER.test(name) && !RESUME.test(name);
  for (const icon of document.querySelectorAll('[id$="_attachIcon"]')) {
    const base = icon.id.slice(0, -'_attachIcon'.length); const part = s => document.getElementById(base + s);
    if (!(part('_attach') || icon).getClientRects().length) continue;
    const says = txt((part('_ariaActionLabel') || {}).textContent) || txt(icon.getAttribute('aria-label')) || txt(icon.innerText);
    const ids = (icon.getAttribute('aria-labelledby') || '').split(/\s+/).filter(i => i && i !== base + '_ariaActionLabel');
    const box = icon.closest('.RCMFormField'); const own = box && box.querySelector('label');
    const name = txt(ids.map(i => (document.getElementById(i) || {}).textContent || '').join(' ')) || txt(own && own.textContent);
    if (!is(name || says)) continue;
    const does = /^(delete|remove)\b/i.test(says) ? 'delete' : /^(edit|replace|change)\b/i.test(says) ? 'edit' : 'add';
    const link = part('_attachDownloadLabelLink'); const file = does === 'add' ? '' : txt((link || {}).textContent);
    document.querySelectorAll('[data-sf-attach]').forEach(e => e.removeAttribute('data-sf-attach'));
    icon.setAttribute('data-sf-attach', '1');
    if (forget && file) for (const e of [link, part('_ariaAttachLabel'), part('_ariaActionLabel')])
      if (e) e.textContent = e.textContent.split(file).join('an earlier file');
    return {does, file, date: txt((part('_lastModifiedDate') || {}).textContent)}; }
  return null; }"""


def _box(page: Any, kind: str, forget: bool = False) -> Optional[dict[str, str]]:
    try:
        return page.main_frame.evaluate(_BOX_JS, {"kind": kind, "forget": forget})
    except Exception:
        return None


_SURE_RE = re.compile(r"(?i)\b(delete|remove)\b")
_OK_RE = re.compile(r"(?i)\s*(ok|yes|delete|remove)\s*")
_TAKE_OUT_SECONDS = 40


def _sure(page: Any) -> bool:
    """Click OK in "Are you sure you want to delete this file?", when it's up."""
    for dialog in _visible(page, _DIALOG):
        try:
            if not _SURE_RE.search(dialog.inner_text()):
                continue  # another one, such as a session notice, is never answered here
            buttons = dialog.locator(":is(button, a, [role=button], input[type=button])")
            for i in range(buttons.count()):
                b = buttons.nth(i)
                if b.is_visible() and _OK_RE.fullmatch(b.inner_text() or b.get_attribute("value") or ""):
                    b.click(timeout=5000)
                    return True
        except Exception:
            continue
    return False


def _take_out(page: Any, kind: str) -> bool:
    """Take the file out of a document box: its "Delete document", then OK in "Are you sure you want to delete this
    file?". True once the box is empty. After a new resume the form redraws every box while SuccessFactors reads it, so
    the button is found again before each click: helper waited for the one it had marked, which was gone, and BMW's
    letter of an earlier application stayed (2027-01-01)."""
    deadline = time.monotonic() + _TAKE_OUT_SECONDS
    answer = again = 0.0  # when to click next: the question takes a moment to come up, and the file a moment to go
    while time.monotonic() < deadline:
        box = _box(page, kind)  # also marks the box's button
        if box and box["does"] == "add":
            return True
        if time.monotonic() >= answer and _sure(page):
            answer = again = time.monotonic() + 8
        elif box and time.monotonic() >= again:
            try:
                page.main_frame.locator("[data-sf-attach='1']").first.click(timeout=3000)
                again = time.monotonic() + 5
            except Exception:  # redrawn, or something lies over it
                _close_popups(page)
        page.wait_for_timeout(400)
    _dump(page, f"replace_{kind}")  # what stopped it, for the next fix
    return False


_KINDS = {"Resume/CV": "resume", "Cover Letter": "cover"}


def _upload_documents(page: Any, ctx: FlowContext) -> list[common.FieldResult]:
    """This run's resume and letter, in place of whatever the account's last application left in the boxes: BMW's page
    says "these documents will be automatically included in your future applications", and helper took them for the run's
    own (2027-01-01). A file this run put there itself stays."""
    results: list[common.FieldResult] = []
    _close_popups(page)  # a late cookie box over the attach buttons (RWE, 2026-12-28)
    account = _site_key(page) or ctx.site
    letter = ctx.resume_pdf.with_name(ctx.resume_pdf.name.replace("_Resume", "_CoverLetter"))
    for label, path in (("Resume/CV", ctx.resume_pdf), ("Cover Letter", letter)):
        kind = _KINDS[label]
        box = _box(page, kind)
        try:
            holds = bool(box["file"] or box["does"] != "add") if box else dict(page.main_frame.evaluate(_UPLOADED_JS)).get(kind)
        except Exception:
            holds = False
        if holds and common.own_file(ctx, account, kind, path):
            continue
        if holds and (box is None or (box["does"] == "delete" and not _take_out(page, kind))):
            results.append(common.earlier_file(ctx, f"sf:{kind}", label, kind, path))
            continue
        if not path.is_file():
            results.append(common.FieldResult(f"sf:{kind}", label, False, path.name, "file missing"))
            continue
        ok = _upload(page, label, path)
        if ok is None and kind == "cover":  # the form has no box for a letter: Grainger's asks for the resume only
            continue
        if ok:
            common.note_file(ctx, account, kind, path)
            if holds:
                ctx.say(f"{label}: the form had a file from an earlier application; this run's is in its place.")
                if box and box["date"] and (_box(page, kind) or {}).get("date") not in (None, "", box["date"]):
                    ctx.replaced[kind] = box["date"]
        results.append(common.FieldResult(f"sf:{kind}", label, bool(ok), path.name, "" if ok else
                                          ("no box for it on the page" if ok is None else "upload failed")))
    return results + _upload_transcripts(page, ctx)


def _earlier_file_back(page: Any, ctx: FlowContext) -> list[common.FieldResult]:
    """A last look before Apply: a box that shows the replaced file's date again holds that file again (the form redraws
    its boxes more than once)."""
    return [common.earlier_file(ctx, f"sf:{kind}", label, kind,
                                ctx.resume_pdf.with_name(ctx.resume_pdf.name.replace("_Resume", "_CoverLetter"))
                                if kind == "cover" else ctx.resume_pdf)
            for label, kind in _KINDS.items()
            if ctx.replaced.get(kind) and (_box(page, kind) or {}).get("date") == ctx.replaced[kind]]


def _upload_transcripts(page: Any, ctx: FlowContext) -> list[common.FieldResult]:
    """The transcripts the posting asks for ("Must attach a copy of unofficial transcript", BMW, 2027-01-01) go in the
    form's box for other documents. A form without one leaves Apply to Vatsal: he put Celestica's in the letter's box."""
    results: list[common.FieldResult] = []
    for path in ctx.transcripts:
        if path.name in _text(page, 20000):  # the saved draft has it
            continue
        ok = _upload(page, "Transcript", path)
        if ok is None and results and results[0].ok:  # "ALL transcripts" and one box: the current program's is in it
            continue
        results.append(common.FieldResult("sf:transcript", "Transcript (the posting asks for one)", bool(ok), path.name,
                                          "" if ok else "no box for it on the page" if ok is None else "upload failed"))
    return results


_ATTACH_JS = r"""(label) => { const icons = [...document.querySelectorAll('[id$="_attachIcon"]')]
    .filter(i => i.getClientRects().length);  // a deleted file's box stays in the page, hidden
  const txt = s => (s || '').replace(/\s+/g, ' ').trim();
  if (label === 'Transcript') {  // the box that names transcripts ("Other Attachments (e.g., Copies of Certifications,
    // Transcripts)", Yazaki), else the one for other documents ("Additional Documents", BMW); never one with a file in it
    let best = null, top = 0;
    for (const i of icons) { const ids = (i.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
      const said = ids.map(x => txt((document.getElementById(x) || {}).textContent)); const does = said.pop() || '';
      const box = i.closest('.RCMFormField'); const own = box && box.querySelector('label');
      const name = txt(said.join(' ')) || txt(own && own.textContent);
      if (!/^(add|attach|upload)\b/i.test(does) || /\b(resume|cv|cover letter)\b/i.test(does)) continue;
      const score = /transcript/i.test(name) ? 3 :
        /\b(additional|other|supporting|education)\b.*\b(documents?|documentation|attachments?|files?)\b/i.test(name) ? 2 :
        /^\W*(attachment|document)/i.test(name) ? 1 : 0;
      if (score > top) { best = i; top = score; } }
    if (best) best.setAttribute('data-sf-attach', '1');
    return !!best; }
  for (const i of icons) { const near = txt((i.closest('div') || i).parentElement ? (i.closest('div').parentElement || i).innerText : '');
    // UK English says "Upload a CV" (RWE, 2026-12-28)
    const want = label === 'Resume/CV' ? /Upload a (Resume|CV)\b/i : /Attach a Cover Letter/i;
    if (want.test(near) || want.test(txt(i.innerText) + ' ' + txt(i.getAttribute('aria-label')))) { i.setAttribute('data-sf-attach', '1'); return true; } }
  return false; }"""


def _is_up(page: Any, label: str, path: Path) -> bool:
    """The file's name is in its box, or on the page where helper can't read the box. SuccessFactors' own "X deleted"
    notice about the file before it, which has the same name, doesn't count."""
    box = _box(page, _KINDS[label]) if label in _KINDS else None
    if box and box["does"] != "add":
        return box["file"] == path.name
    return path.name in _text(page, 20000).replace(f"{path.name} deleted", "")


def _upload(page: Any, label: str, path: Path) -> Optional[bool]:
    """True when the file is up, False when the upload failed, None when the page has no box for it."""
    root = page.main_frame

    def mark() -> bool:  # the button to click: an empty box's, or the "Edit document" of a required file to replace
        if root.evaluate(_ATTACH_JS, label):
            return True
        box = _box(page, _KINDS[label], forget=True) if label in _KINDS else None
        return bool(box and box["does"] == "edit")

    try:
        root.evaluate("() => document.querySelectorAll('[data-sf-attach]').forEach(e => e.removeAttribute('data-sf-attach'))")
        if not mark():
            return None
        before = root.locator("input[type=file]").count()
        for tries_left in (2, 1, 0):
            try:
                root.locator("[data-sf-attach='1']").first.click(timeout=5000 if tries_left else 15000)
                break
            except Exception:
                if not tries_left:
                    raise
                # the letter's click timed out right after the resume went up, and the letter stayed off (Wagner, Knights
                # of Columbus, Gallo, Ingersoll Rand, 2026-12-28; a refill attached it): close what's over it and wait.
                # The form redraws as SuccessFactors reads the resume, which takes the mark off the button, so it's
                # marked again: until 2026-12-31 the second click waited for a button that was gone (Fiery)
                _close_popups(page)
                page.wait_for_timeout(3000)
                mark()
                before = root.locator("input[type=file]").count()
        # the letter's dialog can take longer than the resume's to add its file box (Acuity, Churchill Downs, BMW,
        # 2026-12-21): waiting 1.2 seconds left the letter unattached, or set it on the resume's old box
        inputs = root.locator("input[type=file]")
        deadline = time.monotonic() + 10
        page.wait_for_timeout(1200)
        while inputs.count() <= before and time.monotonic() < deadline:
            page.wait_for_timeout(500)
        if inputs.count() == 0:
            _dump(page, f"upload_{label.split('/')[0].replace(' ', '_').lower()}")
            return False
        inputs.nth(inputs.count() - 1).set_input_files(str(path))
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            page.wait_for_timeout(1000)
            if _is_up(page, label, path):
                return True
        _dump(page, f"upload_{label.split('/')[0].replace(' ', '_').lower()}")
        return False
    except Exception:
        _dump(page, f"upload_{label.split('/')[0].replace(' ', '_').lower()}_error")  # what stopped it, for the next fix
        return False


def _country(location: Optional[str]) -> Optional[str]:
    parts = [p.strip() for p in (location or "").split(",") if p.strip()]
    if len(parts) >= 2 and re.fullmatch(r"[A-Z]{2}", parts[-1]):
        return "United States"
    return parts[-1] if len(parts) >= 2 else None


def _rows(fields: list[dict[str, Any]], section: str) -> list[list[dict[str, Any]]]:
    """A section's entries: a field whose label is already in the current entry starts the next one."""
    rows: list[list[dict[str, Any]]] = []
    for f in fields:
        if f["section"] != section:
            continue
        if not rows or any(g["label"] == f["label"] for g in rows[-1]):
            rows.append([])
        rows[-1].append(f)
    return rows


def _field(row: list[dict[str, Any]], pattern: str) -> Optional[dict[str, Any]]:
    return next((f for f in row if re.search(pattern, f["label"], re.IGNORECASE)), None)


def _add_row(page: Any, section: str) -> bool:
    """The section's Add button (the one after its heading)."""
    js = r"""(section) => { const heads = [...document.querySelectorAll('[id$="topBar"]')];
      const h = heads.find(x => (x.innerText || '').trim() === section); if (!h) return false;
      const next = heads[heads.indexOf(h) + 1];
      const adds = [...document.querySelectorAll('[id$="_addRowBtn"]')].filter(a =>
        (h.compareDocumentPosition(a) & Node.DOCUMENT_POSITION_FOLLOWING) && (!next || (a.compareDocumentPosition(next) & Node.DOCUMENT_POSITION_FOLLOWING)));
      if (!adds.length) return false; adds[0].setAttribute('data-sf-add', '1'); return true; }"""
    try:
        page.main_frame.evaluate("() => document.querySelectorAll('[data-sf-add]').forEach(e => e.removeAttribute('data-sf-add'))")
        if not page.main_frame.evaluate(js, section):
            return False
        page.main_frame.locator("[data-sf-add='1']").first.click(timeout=5000)
        page.wait_for_timeout(1500)
        return True
    except Exception:
        return False


def _same(a: str, b: str) -> bool:
    x, y = " ".join((a or "").lower().split()), " ".join((b or "").lower().split())
    return bool(x and y and (x in y or y in x))


def _set_text(page: Any, field: Optional[dict[str, Any]], value: Optional[str], results: list[Any], label: str,
              overwrite: bool = False) -> None:
    if field is None or not value or (field.get("value") and not overwrite):
        return
    ok = _type(page, field["key"], value)
    results.append(common.FieldResult(f"sf:{field['key']}", label, ok, value, "" if ok else "not taken"))


def _set_pick(page: Any, field: Optional[dict[str, Any]], value: Optional[str], results: list[Any], label: str,
              search: Optional[str] = None) -> bool:
    if field is None or not value:
        return False
    current = _current_fields(page).get(field["key"], field)
    if " ".join((current.get("value") or "").lower().split()) == " ".join(value.lower().split()):
        return True
    ok = _pick(page, current, value) or bool(search and _pick(page, current, value, search=search))
    results.append(common.FieldResult(f"sf:{field['key']}", label, ok, value, "" if ok else "not taken"))
    return ok


# the box for a school the list doesn't have (not School's own label): "If you select 'Others' in School, ..." or
# Seagate's "If you selected Other, please enter your school name"
_OTHER_SCHOOL = r"^if you select(ed)? .?others?\b"
_SCHOOL = r"^(school|institution)"  # "School (If you select 'GED'...)", Westinghouse's "Institution/School"
_SCHOOL_WORDS = {"university", "college", "institute", "of", "the", "school", "and", "at", "state"}


def _school_words(name: str) -> frozenset[str]:
    """A school's name as a set of words, without a place after it: "University of Mumbai", "Mumbai University" and
    "University of Mumbai - Mumbai" are the same school; "SNDT Women's University, Mumbai" isn't."""
    head = re.split(r",| - | – |\(", name or "")[0]

    def word(w: str) -> str:  # lists shorten or misspell: "Northeastern Univiversity" (Entergy, 2026-12-22), "Univ"
        if w.startswith("univ"):
            return "university"
        return next((full for full in ("college", "institute", "technology") if len(w) >= 4 and full.startswith(w)), w)

    return frozenset(word(w) for w in re.findall(r"[a-z0-9']+", head.lower()) if w not in {"of", "the", "and", "at"})


def _search_options(page: Any, field: dict[str, Any], search: str) -> list[str]:
    """The choices a long list shows for typed words (then the box is emptied again)."""
    js = r"""(id) => { const e = document.getElementById(id); const ctl = e && e.getAttribute('aria-controls');
      const scope = (ctl && document.getElementById(ctl)) || document;
      return [...scope.querySelectorAll('li, [role=option]')].filter(i => i.offsetParent || i.getClientRects().length)
        .map(i => (i.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean); }"""
    root = page.main_frame
    try:
        box = root.locator(f"[id={json.dumps(field['id'], ensure_ascii=False)}]")
        if box.is_disabled():
            return []
        box.click(timeout=5000)
        box.fill("")
        box.press_sequentially(search, delay=60)
        page.wait_for_timeout(1500)
        options = list(root.evaluate(js, field["id"]))
    except Exception:
        options = []
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
        root.locator(f"[id={json.dumps(field['id'], ensure_ascii=False)}]").fill("")
    except Exception:
        pass
    return [o for o in dict.fromkeys(options) if o.lower() != "no selection"]


def _note_school_options(school: str, options: list[str]) -> None:
    """What a school list showed when nothing matched, for the next fix (runs/<id>/sf_school_options.json)."""
    if DEBUG_DIR is None:
        return
    try:
        path = DEBUG_DIR / "sf_school_options.json"
        seen = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        seen[school] = options[:60]
        path.write_text(json.dumps(seen, indent=2), encoding="utf-8")
    except Exception:
        pass


def _sections(page: Any) -> list[str]:
    try:
        return list(page.main_frame.evaluate(
            "() => [...document.querySelectorAll('[id$=\"topBar\"]')].map(h => (h.innerText || '').trim())"))
    except Exception:
        return []


def _city(location: Optional[str]) -> Optional[str]:
    """"Mumbai, India" -> "Mumbai"; "Seattle, WA" -> "Seattle"."""
    first = (location or "").split(",")[0].strip()
    return first or None


def _current_choice(page: Any, field: Optional[dict[str, Any]], current: bool) -> Optional[str]:
    """The option that says whether a job is his current one: "Yes"/"No", or "Current"/"Prior" (Teradyne)."""
    if field is None:
        return None
    options = list(field.get("options") or []) or _list_options(page, _current_fields(page).get(field["key"], field))
    want = r"^(yes|current|present)\b" if current else r"^(no|prior|previous|past|former)\b"
    return next((o for o in options if re.search(want, o.strip(), re.IGNORECASE)), "Yes" if current else "No")


def _fill_work(page: Any, ctx: FlowContext) -> list[Any]:
    results: list[Any] = []
    heads = _sections(page)
    section = next((s for s in heads if _WORK_SECTION_RE.search(s)), None)
    if section is None:  # no jobs section on this application
        return results
    # the most recent job first, as these sections ask ("beginning with the most recent", Westinghouse, 2026-12-09)
    newest = sorted(ctx.work, key=lambda e: (e.start.year, e.start.month) if e.start else (0, 0), reverse=True)
    for entry in newest:
        rows = _rows(_read(page).get("fields", []), section)
        row = next((r for r in rows if _same((_field(r, r"company") or {}).get("value", ""), entry.company)), None)
        if row is None:
            row = next((r for r in rows if not (_field(r, r"company") or {}).get("value")), None)
        if row is None and _add_row(page, section):
            rows = _rows(_read(page).get("fields", []), section)
            row = next((r for r in rows if not (_field(r, r"company") or {}).get("value")), None)
        if row is None:
            results.append(common.FieldResult("sf:work", entry.company, False, entry.title, "no row for it"))
            continue
        _set_text(page, _field(row, r"company"), entry.company, results, "Company Name")
        _set_text(page, _field(row, r"title"), entry.title, results, "Job Title")
        # Teradyne's row says "Country" and "Present Employer" (Current or Prior) where Hyundai's says "Job Location"
        # and "Is this current position?" (2026-12-26: both left empty, and SuccessFactors refused Apply)
        country = _country(entry.location)  # Teradyne's Country is the long list: searched, as in school rows
        _set_pick(page, _field(row, r"location|^country\b"), country, results, "Job Location",
                  search=country[:24] if country else None)
        _set_text(page, _field(row, r"^city\b"), _city(entry.location), results, "City")  # Westinghouse
        current = _field(row, r"current|present employer")
        _set_pick(page, current, _current_choice(page, current, entry.current), results, "Is this current position?")
        _confirm_row(page, row, results)
        for f in row:  # dates, when the company asks for them
            when = None
            if f["kind"] == "date" and re.search(r"(?i)\b(start|from|begin)", f["label"]):
                when = entry.start
            elif f["kind"] == "date" and not entry.current and re.search(r"(?i)\b(end|to)\b", f["label"]):
                when = entry.end
            if when is not None and not f.get("value"):
                text = f"{when.month:02d}/01/{when.year}"
                ok = _type(page, f["key"], text, slow=True)
                results.append(common.FieldResult(f"sf:{f['key']}", f["label"], ok, text, "" if ok else "not taken"))
    return results


def _confirm_row(page: Any, row: list[dict[str, Any]], results: list[Any]) -> None:
    """A row that ends with "I confirm that the details updated by me are accurate and true to the best of my knowledge"
    (each job and school at Fiery, 2026-12-31): its one choice is Yes."""
    _set_pick(page, _field(row, r"^i (?:hereby )?(?:confirm|certify|declare)\b"), "Yes", results, "Confirmation")


def _level(degree: str, options: list[str]) -> Optional[str]:
    for pattern, want in ((r"\bmaster", r"\bmaster"), (r"\bbachelor|\bb\.?\s?(e|s|a|tech)\b", r"\bbachelor"),
                          (r"\bph\.?\s?d|\bdoctor", r"\bph\.?\s?d|\bdoctor"), (r"\bassociate", r"\bassociate")):
        if re.search(pattern, degree or "", re.IGNORECASE):
            return next((o for o in options if re.search(want, o, re.IGNORECASE)), None)
    return None


def _fill_schools(page: Any, ctx: FlowContext) -> list[Any]:
    results: list[Any] = []
    done: set[int] = set()
    heads = _sections(page)
    section = next((s for s in heads if _SCHOOL_SECTION_RE.search(s)), None)
    if section is None and any(re.search(r"(?i)^school\s*(-\s*)?name\b", f.get("label") or "")
                               for f in _read(page).get("fields", [])):
        # one school asked in the form's own questions, which the answers fill: NYPA's Job-Specific "School Name",
        # "School - Major"... (2026-12-26) has no rows, and both schools were reported as "couldn't finish"
        return results
    if section is None:
        # no school rows on this form: McDonald's Quick Apply has no sections at all (2026-12-17), and Quality AI's,
        # Franke's and Scotiabank's have none for schools. Both schools were reported as "couldn't finish", which
        # kept helper from clicking Apply on a finished draft (2026-12-31)
        return results
    for entry in ctx.schools:
        rows = _rows(_read(page).get("fields", []), section)

        def school_of(r: list[dict[str, Any]]) -> str:
            return (_field(r, _SCHOOL) or {}).get("value", "") or (_field(r, _OTHER_SCHOOL) or {}).get("value", "")

        pick = next((i for i, r in enumerate(rows) if i not in done and _same(school_of(r), entry.school)), None)
        if pick is None:
            pick = next((i for i, r in enumerate(rows) if i not in done and not school_of(r)), None)
        if pick is None and _add_row(page, section):
            rows = _rows(_read(page).get("fields", []), section)
            pick = next((i for i, r in enumerate(rows) if i not in done and not school_of(r)), None)
        if pick is None:
            results.append(common.FieldResult("sf:school", entry.school, False, entry.degree, "no row for it"))
            continue
        done.add(pick)
        row = rows[pick]
        finished = entry.end is not None and (entry.end.year, entry.end.month) <= (date.today().year, date.today().month)
        if entry.end:
            _set_text(page, _field(row, r"graduation year"), str(entry.end.year), results, "Graduation Year", True)
        # Hyundai's "Education Level"; Grainger's "What is the highest level of education you have completed, if
        # any?" asked in each school's row, so each row gets its own degree, with Degree Completed beside it
        # Seagate's row (2026-12-21) says "Degree" and "Country" where Hyundai's says "Education Level" and "Location";
        # its School Name list stays empty until the country is picked
        level = _field(row, r"education level|highest level of education|^degree\b(?!\s*completed)")
        if level is not None:
            _set_pick(page, level, _level(entry.degree, _list_options(page, _current_fields(page).get(level["key"], level))),
                      results, "Education Level")
        country = _country(getattr(entry, "location", None))
        # a long country list shows only its first entries until typed into (Seagate's: India wasn't among them)
        _set_pick(page, _field(row, r"^(location|country)"), country, results, "Location", search=country)
        page.wait_for_timeout(800)
        # Seagate's "School State"; Entergy's (2026-12-22) "State" and "City" before its School list
        state = _field(row, r"^(school )?state\b")
        if state is not None and not state.get("value"):
            if state["kind"] != "select":
                _set_text(page, state, (getattr(entry, "location", None) or "").split(",")[-1].strip()
                          if country == "United States" else None, results, "State")
            elif country == "United States":
                code = (getattr(entry, "location", None) or "").split(",")[-1].strip()
                _set_pick(page, state, us_state_name(code) or code, results, "School State")
            elif country:  # a school abroad: the list's own "not in the U.S." choice, if it has one
                options = _list_options(page, _current_fields(page).get(state["key"], state))
                abroad = next((o for o in options if re.search(r"(?i)not applicable|outside|international|non.?u\.?s|"
                                                               r"^n/?a$|^other", o)), None)
                _set_pick(page, state, abroad, results, "School State")
        _set_text(page, _field(row, r"^city\b"), _city(getattr(entry, "location", None)), results, "City")
        school = _field(row, _SCHOOL)
        if school is not None and not school_of(row):
            if school["kind"] != "select":  # a plain box (Grainger, 2026-12-04)
                _set_text(page, school, entry.school, results, "School")
            else:
                words = [w for w in re.findall(r"[A-Za-z]+", entry.school) if w.lower() not in _SCHOOL_WORDS]
                search = max(words, key=len) if words else entry.school
                if not _set_pick(page, school, entry.school, [], "School", search=search):
                    # the same school under the list's own wording ("Mumbai University"; Entergy's India list had no
                    # "University of Mumbai" and no Other, 2026-12-22)
                    shown = _search_options(page, _current_fields(page).get(school["key"], school), search)
                    same = [o for o in shown if _school_words(o) == _school_words(entry.school)]
                    if len(same) == 1 and _set_pick(page, school, same[0], [], "School", search=search):
                        results.append(common.FieldResult(f"sf:{school['key']}", "School", True, same[0]))
                    # "Others" (Hyundai) or "Other" (Seagate, 2026-12-21), then the school's name in the box for it
                    elif _set_pick(page, school, "Others", [], "School", search="Other") \
                            or _set_pick(page, school, "Other", results, "School", search="Other"):
                        _set_text(page, _field(row, _OTHER_SCHOOL), entry.school, results, "School name")
                    else:
                        _note_school_options(entry.school, shown)
                else:
                    results.append(common.FieldResult(f"sf:{school['key']}", "School", True, entry.school))
        major = _field(row, r"major|area of study")
        if major is not None and major["kind"] == "select" and entry.field_of_study:
            # a list of majors (Grainger): one without Computer Engineering takes Computer Science (Vatsal, 2026-12-02)
            wants = [entry.field_of_study] + (["Computer Science"] if re.search(
                r"(?i)\bcomputer engineering\b", entry.field_of_study) else [])
            took = next((w for w in wants if _set_pick(page, major, w, [], "Major", search=w[:24])), None)
            results.append(common.FieldResult(f"sf:{major['key']}", "Major", took is not None, took or entry.field_of_study,
                                              "" if took else "not in the list"))
        else:
            _set_text(page, major, entry.field_of_study, results, "Major", True)
        _set_pick(page, _field(row, r"^status"), "Completed" if finished else "In Progress", results, "Status")
        _set_pick(page, _field(row, r"^degree completed"), "Yes" if finished else "No", results, "Degree Completed")
        _confirm_row(page, row, results)
        # Seagate's Current Student and "Did you graduate?" (Yes, No or Current Student), and the dates
        _set_pick(page, _field(row, r"^current student"), "No" if finished else "Yes", results, "Current Student")
        graduated = _field(row, r"^did you graduate")
        if graduated is not None:
            if finished:
                _set_pick(page, graduated, "Yes", results, "Did you graduate?")
            elif not _set_pick(page, graduated, "Current Student", [], "Did you graduate?"):
                _set_pick(page, graduated, "No", results, "Did you graduate?")
        for f in row:
            when = None
            if f["kind"] == "date" and re.search(r"(?i)\b(start|from|begin)", f["label"]):
                when = entry.start
            elif f["kind"] == "date" and finished and re.search(r"(?i)\b(end|to)\b", f["label"]):
                when = entry.end  # not a future one: Seagate didn't take December 2027 for the school he's at
            if when is not None and not f.get("value"):
                text = f"{when.month:02d}/01/{when.year}"
                ok = _type(page, f["key"], text, slow=True)
                results.append(common.FieldResult(f"sf:{f['key']}", f["label"], ok, text, "" if ok else "not taken"))
    return results


# --------------------------------------------------------------------------- the form, start to the Apply button


def _form(page: Any, ctx: FlowContext, out: FlowResult) -> bool:
    """Fill the application page and stop at Apply. True when the flow is over."""
    _expand(page)
    out.results += _upload_documents(page, ctx)
    _expand(page)
    out.results += _fill_work(page, ctx)
    out.results += _fill_schools(page, ctx)
    before = signature(page)
    questions, fields, broken = _questions(page)
    answers = ctx.plan(questions) if questions else []
    if answers:
        ctx.ask_claude(answers, lambda: signature(page) != before)
        out.results += _fill(page, answers, fields, ctx)
        out.answers += answers
    # questions that show up after the first answers (a "Yes" that opens a follow-up)
    more, more_fields, broken = _questions(page)
    new = [q for q in more if q.field_name not in fields]
    if new:
        extra = ctx.plan(new)
        if extra:
            ctx.ask_claude(extra, lambda: signature(page) != before)
            out.results += _fill(page, extra, more_fields, ctx)
            out.answers += extra
            answers += extra
    saved, unsaved = _save_draft(page)
    if not saved and (retyped := _retype_numbers(page, answers, {**fields, **more_fields}, ctx)):
        out.results += retyped
        saved, unsaved = _save_draft(page)
        unsaved = unsaved or ([] if saved else _shown_errors(page)[0])
    out.results += _earlier_file_back(page, ctx)
    _dump(page, "at_apply")  # the filled form, with the files in its boxes and their dates
    out.reached_review = True
    missing = [a.label for a in answers if a.required and (a.kind == "unknown" or a.value is None)]
    failed = [r.label + (f" ({r.detail})" if common.EARLIER in r.detail else "") for r in out.results if not r.ok]
    note = ""
    if broken:
        note += (f" {ctx.company}'s form has required question(s) with no answer options, so it can't be sent until "
                 "they fix it: " + "; ".join(dict.fromkeys(broken)) + ".")
    if missing:
        note += " Answer these first: " + "; ".join(missing[:6]) + "."
    if failed:
        note += " helper couldn't finish: " + "; ".join(dict.fromkeys(failed[:6])) + "."
    quick = _visible(page, "#fbqa_apply")
    if saved:
        note += " The draft is saved."
    elif not quick:  # Quick Apply has no draft. BMW's stop gave no reason at all (2027-01-01)
        _dump(page, "not_saved")
        note += " helper couldn't confirm that the draft was saved" + (
            f"; the page shows: {'; '.join(unsaved[:3])}." if unsaved else ".")
    apply_buttons = quick or _visible(page, '[id$="_submitBtn"]')
    if quick:
        # Quick Apply saves no draft: its account boxes are filled, its privacy statement accepted, and the page shows
        # no error and no "I'm not a robot" box instead (Vatsal, 2026-12-26: "yes", helper clicks it like a saved draft)
        empty = _empty_account_fields(page)
        errors = common.visible_errors(page.main_frame)
        robot = checkbox_captcha(page)
        if empty:
            note += " Fill in: " + "; ".join(empty) + "."
        if "privacy pending" in out.done:
            note += " Accept the data privacy statement (Terms of Use) first."
        if errors:
            note += " The page shows: " + "; ".join(errors[:2]) + "."
        if robot:  # SPX's Quick Apply (2026-12-26)
            note += " It has an \"I'm not a robot\" box: tick it (helper never does, rule 6), then click Apply."
        ready = not (empty or "privacy pending" in out.done or errors or robot)
    else:
        ready = saved
    clicked = False
    if ctx.submit and ready and not (broken or missing or failed) and len(apply_buttons) == 1 and not captcha_visible(page):
        # Vatsal, 2026-12-23: "if the draft is saved successfully, click apply automatically without waiting for me".
        # One click, never another (rule 10): recorded before the click, and used up here
        ctx.say("Quick Apply is filled and nothing is missing: helper clicks 'Apply' once." if quick else
                "The draft is saved and nothing is missing: helper clicks 'Apply' once.")
        ctx.submit = False
        ctx.on_submit_click()
        try:
            apply_buttons[0].click(timeout=10000)
            clicked = True
        except Exception:
            ctx.say("helper couldn't click 'Apply': click it yourself in the window.")
        if quick and clicked and _refused_as_existing(page):
            # Hubbell (2026-12-26): the account exists, so Quick Apply sent nothing. helper signs in and fills the
            # application; its Apply is his now (rule 10: helper's one click is used)
            out.done.add("exists")
            _noted(ctx, "created")
            ctx.say("SuccessFactors refused Quick Apply's Apply: 'Account Already Exists', so nothing was sent. helper "
                    "signs in and fills the application again; Apply is yours this time (helper clicked it once).")
            return False
        refused = _refusal(page) if clicked else []
        if refused:
            _dump(page, "refused")
            ctx.say("SuccessFactors refused Apply, so nothing was sent. The page shows: " + "; ".join(refused[:3]) + "."
                    " Apply is yours now (helper clicked it once).")
    else:
        held = ""
        if ctx.submit:
            held = (" helper clicks Quick Apply's Apply itself only when nothing is missing." if quick else
                    " helper clicks Apply itself only after a saved draft with nothing missing.")
        ctx.say("helper stops here: review the application in the window and click 'Apply' yourself."
                f"{note}{held}")
    his = [a for a in answers if a.value is None and a.options]
    held = {a.field: (fields.get(a.field) or more_fields.get(a.field) or {}).get("value") or "" for a in his}
    result = _wait_at_apply(page, ctx, (lambda: _his_picks(page, his, held)) if his else None)
    if result == "confirmed" and any(a.value for a in his):
        try:
            ctx.his_answers([a for a in his if a.value])
        except Exception:
            pass  # the application is sent: logging it matters more
    if quick and result == "confirmed":
        # Quick Apply's Apply made the account, whoever clicked it (SPX's, behind its robot box, was his): the
        # company's next window signs in (2026-12-26)
        _note_created(out, ctx)
    return result != "changed"


# SuccessFactors' own status lines sit in the same alert boxes as its errors: right after Apply, L3Harris' page showed
# "The draft application was saved successfully." and "Loading...", and helper said Apply was refused (2026-12-29)
_SF_STATUS_RE = re.compile(r"(?i)\bsaved successfully\b|\buploaded successfully\b|^\s*(?:loading|saving|submitting|"
                           r"processing|please wait)\b")
_SF_BUSY_RE = re.compile(r"(?i)^\s*(?:loading|saving|submitting|processing|please wait)\b")


def _shown_errors(page: Any) -> tuple[list[str], bool]:
    """The page's error messages without SuccessFactors' status lines, and whether it says it's still working."""
    try:
        shown = common.visible_errors(page.main_frame)
    except Exception:
        shown = []
    shown = [e for e in shown if not e.startswith("helper couldn't read")]  # mid-reload
    return [e for e in shown if not _SF_STATUS_RE.search(e)], any(_SF_BUSY_RE.search(e) for e in shown)


def _refusal(page: Any, seconds: float = 12) -> list[str]:
    """After helper's Apply click: the errors the page came back with over its Apply button (nothing sent), or []. A
    status line is no error, and while the page says it's loading, its answer hasn't come yet."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if is_confirmation(page) or _stage(page) == "passcode":
            return []
        errors, busy = _shown_errors(page)
        if errors and not busy and (_visible(page, "#fbqa_apply") or _visible(page, '[id$="_submitBtn"]')):
            return errors
        page.wait_for_timeout(1000)
    return []


def _refused_as_existing(page: Any, seconds: float = 12) -> bool:
    """After Quick Apply's Apply: the page came back with "Account Already Exists" over the same form."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        page.wait_for_timeout(1000)
        if is_confirmation(page) or _stage(page) == "passcode":
            return False
        if _EXISTS_PAGE_RE.search(_text(page, 4000)) and _visible(page, "#fbqa_apply"):
            return True
    return False


# Quick Apply's account boxes; the middle name is optional
_ACCOUNT_FIELDS = (("#fbclc_userName", "Email Address"), ("#fbclc_emailConf", "Retype Email Address"),
                   ("#fbclc_pwd", "Choose Password"), ("#fbclc_pwdConf", "Retype Password"),
                   ("#fbclc_fName", "First Name"), ("#fbclc_lName", "Last Name"),
                   ("#fbclc_country", "Country/Region of Residence"))


def _empty_account_fields(page: Any) -> list[str]:
    """The visible account boxes on a Quick Apply page that are still empty (their values are never read out)."""
    empty = []
    for sel, name in _ACCOUNT_FIELDS:
        boxes = _visible(page, sel)
        try:
            if boxes and not boxes[0].evaluate("e => !!(e.value || '').trim()"):
                empty.append(name)
        except Exception:
            empty.append(name)
    return empty


_SAVE_SECONDS = 15.0  # how long SuccessFactors has to answer one click on Save


def _save_draft(page: Any) -> tuple[bool, list[str]]:
    """Click Save: whether SuccessFactors said the draft was saved, else the errors it showed instead. A click with no
    answer gets one more: the page can redraw as the last box is left, and that click is lost. Saving sends nothing."""
    says_saved = lambda: bool(re.search(r"(?i)draft application was saved", _text(page, 3000)))  # noqa: E731
    for _ in range(2):
        save = _visible(page, '[id$="_saveBtn"]')
        if not save:
            break
        before = _shown_errors(page)[0]
        try:
            save[0].click(timeout=10000)
        except Exception:
            continue
        deadline = time.monotonic() + _SAVE_SECONDS
        while time.monotonic() < deadline:
            page.wait_for_timeout(800)
            if says_saved():
                return True, []
            errors, busy = _shown_errors(page)
            new = [e for e in errors if e not in before]
            if new and not busy:
                page.wait_for_timeout(1500)  # the message can come right behind a field's own mark
                return (True, []) if says_saved() else (False, new)
    return False, []


def _his_picks(page: Any, his: list[PlannedAnswer], held: dict[str, str]) -> None:
    """What Vatsal has chosen so far in the choice questions helper left to him. BMW's four co-op forms asked the same
    two questions, and helper left them to him on each (2027-01-01). `held` is what each box showed when helper read the
    form: the site's own default isn't his choice."""
    fields = _current_fields(page)
    for a in his:
        box = fields.get(a.field.removeprefix("sf:"))
        if box is None:
            continue  # sent: the page has moved on
        best, score = match_option(box.get("value") or "", a.options)
        if (box.get("value") or "") == held[a.field]:
            a.value = None  # as it was
        elif best and score >= 0.8:
            a.value, a.kind, a.status, a.source, a.note = best, "auto", "approved", "Vatsal, in the window", None


def _wait_at_apply(page: Any, ctx: FlowContext, look: Optional[Callable[[], None]] = None) -> str:
    """At Apply, Vatsal reviews and applies: 'confirmed', 'changed' (he left the page) or 'timeout'."""
    path, start = urlparse(page.url).path, _stage(page)
    deadline = time.monotonic() + ctx.wait_seconds
    emailed = common.email_watch(getattr(ctx, "confirm_email", None), ctx.say)
    while time.monotonic() < deadline:
        if is_confirmation(page):
            return "confirmed"
        if emailed():  # L3Harris' Apply led to its candidate portal, and the window waited on (2026-12-29)
            _EMAILED.add(id(page))  # so apply.py's own wait reads it as confirmed too (the email is used up here)
            return "confirmed"
        if ctx.go_on():
            return "changed"
        if look:
            look()
        stage = _stage(page)
        # another step on the same address counts too: Landis+Gyr's Quick Apply Apply led to its passcode page at
        # /careers, the form's own path, and the window waited instead of reading the code (2026-12-26)
        if (urlparse(page.url).path != path and stage != "form") or stage not in (start, "form", "unknown"):
            page.wait_for_timeout(2000)
            return "confirmed" if is_confirmation(page) else "changed"
        # a pick and his Apply click can be a second apart
        page.wait_for_timeout(int((min(ctx.poll_seconds, 1) if look else ctx.poll_seconds) * 1000))
    return "timeout"
