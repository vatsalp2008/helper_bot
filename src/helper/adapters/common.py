"""Pieces every adapter shares: field results, finding the form (also inside an embedding frame), confirmations."""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

# Text that means the application went through (Greenhouse, Lever, Ashby).
CONFIRMATION_RE = re.compile(
    # not "your interest": job posts end with it. "Thanks so much for applying to join us at Quora!" (2026-12-16)
    r"(?i)thank(?:s| you)(?: (?:so|very) much)? for (?:applying|your application)"
    # Ashby's green "Success" banner: "Thank you for submitting your application!" (Parallel, 2026-11-25)
    r"|thank(?:s| you) for submitting (?:your |an )?application"
    # Jobvite's "Application Sent! We will review your application..." (McKinstry, 2026-12-04)
    r"|(?:your )?application (?:has been |was )?(?:successfully )?(?:submitted|received|sent\b)"
    # CodeRabbit's Ashby banner: "Hi there, we have received your application." (2026-11-25)
    r"|we(?:'|’)ve received your application|we have (?:successfully )?received your application"
    r"|successfully submitted"
    # Disney's Phenom page after Submit: "Thanks Vatsal! We have all of the information we need. We will be in touch
    # with you soon!" (2026-12-22: both runs were logged submitted_unverified though Vatsal's submits went through)
    r"|we have all (?:of )?the information we need"
    # Cornerstone's "Thank You! You have successfully applied to <role>" (Linde, 2026-12-25: logged submitted_unverified
    # though the page said it went through)
    r"|you(?: have|'ve|’ve) successfully applied\b"
)


@dataclass
class FieldResult:
    field: str
    label: str
    ok: bool
    value: Optional[str]
    detail: str = ""


def file_mark(path: Path) -> str:
    """A file's fingerprint: a resume built again is another file, though it has the same name."""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:24]


LEFT = "left to Vatsal"  # a box helper couldn't empty: what he puts there himself is never touched again in this window


def own_file(ctx: Any, account: str, kind: str, path: Path) -> bool:
    """The file in a form's document box is this run's own: this window put it there, or an earlier window of this run
    did and no other run has put files on the account since (only asked when the account is given: Oracle's drafts don't
    keep their files). An account site starts a new application with the files the account last got, all named
    VatsalPatel_Resume.pdf, so the name proves nothing: BMW, CORSAIR and other applications went out with another
    posting's resume and letter (seen 2027-01-01)."""
    here = ctx.attached.get(kind)
    if here == LEFT or not path.is_file():
        return here == LEFT
    return here == file_mark(path) or bool(account and ctx.is_own_file(account, kind, path))


def note_file(ctx: Any, account: str, kind: str, path: Path) -> None:
    """This run's file is in the box now."""
    ctx.attached[kind] = file_mark(path)
    if account:
        ctx.note_file(account, kind, path)


EARLIER = "the box still has the file of an earlier application"


def earlier_file(ctx: Any, field: str, label: str, kind: str, path: Path) -> FieldResult:
    """A box that still holds an earlier application's file: a gap, so nothing is sent until Vatsal has changed it. Every
    run's file has the same name, so the folder is named too."""
    ctx.attached[kind] = LEFT
    return FieldResult(field, label, False, path.name, f"{EARLIER}; put this run's {path.name} there, from "
                                                       f"{path.parent.parent.name}/{path.parent.name}")


def keyboard(root: Any) -> Any:
    """The keyboard of a Page, or of the page a Frame belongs to."""
    return root.keyboard if hasattr(root, "keyboard") else root.page.keyboard


def find_form(page: Any, anchors: tuple[str, ...], hosts: tuple[str, ...] = (), timeout_ms: int = 20000) -> Optional[Any]:
    """The frame holding the application form: the page itself, or a frame a company careers page embeds.
    Frames on `hosts` are searched first."""
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        frames = [page.main_frame] + sorted((f for f in page.frames if f is not page.main_frame),
                                            key=lambda f: not any(h in f.url for h in hosts))
        for frame in frames:
            try:
                if any(frame.locator(a).count() for a in anchors):
                    return frame
            except Exception:
                continue
        if time.monotonic() > deadline:
            return None
        page.wait_for_timeout(500)


_CHECKED_JS = ("i => i.checked || ((i.closest('[role=radio],[role=checkbox],[role=switch]') || "
               "{getAttribute: () => null}).getAttribute('aria-checked') === 'true')")


def error_text(exc: Exception) -> str:
    """A fill error short enough for the log, keeping its reason: a click's timeout says what blocked it only in the
    last lines of Playwright's call log ("<div ...> intercepts pointer events"), which the first 120 characters cut
    off (Boston Scientific's dropdowns, 2026-12-08)."""
    lines = [line.strip() for line in str(exc).splitlines() if line.strip()]
    head = lines[0][:120] if lines else ""
    tail = [line[:160] for line in lines[1:] if line not in ("Call log:",)][-2:]
    return f"{type(exc).__name__}: {head}" + (" | " + " | ".join(tail) if tail else "")


def tick(el: Any) -> bool:
    """Tick a radio button or checkbox. Sites often hide the real box behind a styled wrapper (role=radio with
    aria-checked) or a label, and update a moment after the click: try the wrapper, the box, then the label, and wait
    for the tick each time. Each try only happens while the box is still unticked, so a checkbox never flips back."""
    def ticked() -> bool:
        try:
            return bool(el.evaluate(_CHECKED_JS))
        except Exception:
            return False

    if ticked():
        return True
    page = el.page
    wrapper = el.locator("xpath=ancestor::*[@role='radio' or @role='checkbox' or @role='switch'][1]")
    label = el.locator("xpath=ancestor::label[1]")
    attempts = []
    if wrapper.count():
        attempts.append(lambda: wrapper.first.click())
    attempts.append(lambda: el.click(force=True))
    if label.count():
        attempts.append(lambda: label.first.click())
    attempts.append(lambda: el.evaluate("i => { const l = i.labels && i.labels[0]; if (l) l.click(); }"))
    # a company page's fixed header lay over Paycor's embedded form, and each click on a radio under it went to the header
    # (Fishbeck, 2026-12-31): the box in the middle of the window, then the page's own click on it
    attempts.append(lambda: (el.evaluate("i => i.scrollIntoView({block: 'center'})"), el.click(timeout=3000)))
    attempts.append(lambda: el.evaluate("i => i.click()"))
    for attempt in attempts:
        try:
            attempt()
        except Exception:
            continue
        for _ in range(8):
            if ticked():
                return True
            page.wait_for_timeout(200)
    return ticked()


def visible_buttons(form: Any, selectors: tuple[str, ...]) -> list[Any]:
    """The visible buttons of the first selector that finds any: the form's Submit while the form is still there."""
    for selector in selectors:
        buttons = form.locator(selector)
        shown = [buttons.nth(i) for i in range(buttons.count()) if buttons.nth(i).is_visible()]
        if shown:
            return shown
    return []


def click_submit(form: Any, selectors: tuple[str, ...]) -> bool:
    """Click the form's Submit button once (auto mode only). Only when exactly one visible, enabled button matches."""
    for selector in selectors:
        buttons = form.locator(selector)
        ready = [buttons.nth(i) for i in range(buttons.count())
                 if buttons.nth(i).is_visible() and buttons.nth(i).is_enabled()]
        if len(ready) == 1:
            ready[0].click()
            return True
        if len(ready) > 1:
            return False
    return False


VISIBLE_ERRORS_JS = r"""
() => {
  const visible = e => !!(e.offsetParent || e.getClientRects().length);
  const texts = [...document.querySelectorAll('[role=alert], .error, .error-message, .field-error, .errors, '
                                               + '[class*="error" i]:not(svg):not(path)')]
    .filter(e => visible(e) && (e.innerText || '').trim())
    .map(e => e.innerText.replace(/\s+/g, ' ').trim().slice(0, 120));
  const invalid = [...document.querySelectorAll('[aria-invalid=true]')].filter(visible).length;
  // Ashby's box after a refused submit (Snowflake, 2026-11-19): "Your form needs corrections. Missing entry for
  // required field: ..."
  const said = ((document.body && document.body.innerText) || '').match(
    /your form needs corrections|missing entry for required field|please (?:fix|correct) the (?:errors?|fields?) below/i);
  return [...new Set(texts)].concat(invalid ? [invalid + ' field(s) marked invalid'] : [])
    .concat(said ? ['the form says: ' + said[0]] : []);
}
"""


_CODE_PROMPT_RE = re.compile(r"(?i)\b(verification|security|confirmation) code\b|\benter the code\b|\bcode (was|we) sent\b")


def asks_for_emailed_code(page: Any, form: Optional[Any] = None) -> bool:
    """The site wants a code it emailed (Greenhouse does this after Submit sometimes). Only Vatsal can enter it."""
    for frame in [page.main_frame] + ([form] if form is not None and form is not page.main_frame else []):
        try:
            if _CODE_PROMPT_RE.search(frame.locator("body").inner_text(timeout=2000)):
                return True
        except Exception:
            continue
    return False


def visible_errors(form: Any) -> list[str]:
    """Error messages the form shows right now (checked before an auto-submit)."""
    try:
        return list(form.evaluate(VISIBLE_ERRORS_JS))
    except Exception:
        return ["helper couldn't read the form to check it for errors"]


def errors_after_leaving(form: Any, wait_ms: int = 800) -> list[str]:
    """visible_errors once the box filled last is left. Some forms check a box only then: Paylocity still said "Please
    accept the acknowledgement" under the one helper had just ticked, and the finished form waited for him (SetPoint,
    2027-01-01)."""
    errors = visible_errors(form)
    if not errors:
        return errors
    try:
        form.evaluate("() => { const e = document.activeElement; if (e && e !== document.body && e.blur) e.blur(); }")
        form.wait_for_timeout(wait_ms)
    except Exception:
        return errors
    return visible_errors(form)


def is_confirmation(page: Any, form: Optional[Any] = None, hosts: tuple[str, ...] = ()) -> bool:
    """The page, the frame that held the form, or an embedded ATS frame shows a confirmation."""
    frames = [page.main_frame] + ([form] if form is not None and form is not page.main_frame else [])
    frames += [f for f in page.frames if f not in frames and any(h in f.url for h in hosts)]
    for frame in frames:
        try:
            # Phenom careers sites (Disney, 2026-11-18) send a finished application to their "apply-thankyou" page
            # ("applythankyou" too), which /thank-you didn't match, so helper waited on after Vatsal submitted
            if re.search(r"/confirmation|/thanks\b|/thank-you\b", frame.url) or \
                    re.search(r"(?i)/(?:apply-?)?thank-?you/?$", urlparse(frame.url).path):
                return True
            if CONFIRMATION_RE.search(frame.locator("body").inner_text(timeout=2000)) \
                    and not frame.evaluate(_SUBMIT_SHOWN_JS):
                return True
        except Exception:
            continue
    return False


# A last step can thank him before anything is sent: Cornerstone's step 8 of 8 says "Thank you for applying with
# Chartway!" above its Submit button, and helper logged the application as sent and closed the window (2026-12-25).
# A page that still shows the form's Submit button isn't a confirmation.
_SUBMIT_SHOWN_JS = r"""
() => [...document.querySelectorAll('button, input[type=submit], [role=button]')].some(b => {
  if (!b.getClientRects().length || b.disabled) return false;
  const label = (b.innerText || b.value || b.getAttribute('aria-label') || '').trim();
  return /^(submit( (my |your |the )?application)?|send( (my )?application)?|complete application)$/i.test(label);
})
"""


# How often a window waiting for Vatsal looks in Gmail for the employer's thank-you email (seconds): first, then after
CONFIRM_EMAIL_FIRST, CONFIRM_EMAIL_EVERY = 45, 120


def email_watch(confirm: Optional[Callable[[], bool]], say: Callable[[str], None]) -> Callable[[], bool]:
    """`check()` -> True once `confirm` (mailcodes.applied_checker) finds the thank-you email, asking it at most every
    CONFIRM_EMAIL_EVERY seconds; always False without one."""
    state = {"next": time.monotonic() + CONFIRM_EMAIL_FIRST}

    def check() -> bool:
        if confirm is None or time.monotonic() < state["next"]:
            return False
        state["next"] = time.monotonic() + CONFIRM_EMAIL_EVERY
        try:
            found = bool(confirm())
        except Exception:
            return False
        if found:
            say("The employer's email confirms the application (read from Gmail).")
        return found

    return check
