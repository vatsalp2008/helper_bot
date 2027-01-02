"""Handshake and NUworks, the university career sites (Vatsal, 2026-12-15: "helper fills, I click Submit").

Both sign in through Northeastern's SSO with Duo, which only Vatsal can do. So helper keeps one long-lived browser of
its own for them: Playwright's Chromium with its own profile (~/.helper/browser-profile-nu), separate from his
everyday Chrome. He signs into it once; helper's commands attach to it over a debugging port that only this Mac can
reach, and each works in its own tab, so one sign-in serves every run while the session lasts.

helper never types his university login, never clicks Submit on these sites, and never disguises this browser: it
starts with the same automation flag Playwright sets (navigator.webdriver stays true) and no user-agent change.

Step 0 of the plan, the supervised trial, lives here: `helper login` waits while he signs in, `helper capture --trial`
saves what the pages look like (and the site's own data requests) while he uses them, and `helper capture --mail`
reads Handshake's alert emails. All three only read; sign-in pages are never saved.
"""

from __future__ import annotations

import email
import email.policy
import http.client
import json
import os
import re
import signal
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from urllib.parse import urljoin, urlparse

from .config import Paths
from .errors import HelperError, NeedsUser
from .models import Config

SITES = ("handshake", "nuworks")
PREFIX = {"handshake": "hs", "nuworks": "nu"}
NAMES = {"handshake": "Handshake", "nuworks": "NUworks"}
# NUworks' host is checked in the trial (believed to be Symplicity's CSM); config.yaml university_sites overrides both
DEFAULT_HOME = {"handshake": "https://app.joinhandshake.com/",
                "nuworks": "https://northeastern-csm.symplicity.com/students/"}
PORTAL_HOSTS = {"handshake": re.compile(r"(^|\.)joinhandshake\.com$", re.I),
                "nuworks": re.compile(r"(^|\.)symplicity\.com$|^nuworks\.northeastern\.edu$", re.I)}
# sign-in hosts: Microsoft, Duo, Okta, and Northeastern's own login hosts. Their pages are never saved.
_SSO_HOST_RE = re.compile(
    r"(^|\.)(login\.microsoftonline\.com|login\.microsoft\.com|login\.live\.com|duosecurity\.com|duo\.com|okta\.com)$"
    r"|^(sso|login|idp|shib|shibboleth|auth|adfs|fs|federation|cas|myaccount)[\w-]*\.northeastern\.edu$", re.I)
_SSO_PATH_RE = re.compile(r"(?i)/(saml2?|adfs|idp|cas/login|oauth2?/authorize|login\.srf)(/|$)")
_LOGIN_PATH_RE = re.compile(r"(?i)/(login|log-in|signin|sign-in|sign_in|sso)(/|$)")
_LOGIN_QUERY_RE = re.compile(r"(?i)(^|&)(signin_tab|login)=")
# where Handshake sends a visitor who isn't signed in: its sign-in page, and its public copy of a posting (2027-01-02)
_SIGNED_OUT_PATH = {"handshake": re.compile(r"(?i)^/(access|public)(/|$)")}
STATE = Path.home() / ".helper" / "university-browser.json"
LOG = Path.home() / ".helper" / "university-browser.log"
CAPTURES = Path.home() / ".helper" / "captures"  # the postings helper has read there (never his own data)
FRESH_DAYS = 21  # how long a posting read once counts as read


class SignInNeeded(NeedsUser):
    """The site asks for the university sign-in (SSO and Duo), which is Vatsal's: nothing was read."""

    def __init__(self, site: str) -> None:
        self.site = site
        super().__init__(f"helper isn't signed in to {NAMES[site]}. Run `helper login {site}` and sign in once in the window "
                         "that opens (Northeastern SSO and Duo; helper never types your university login).")


class Blocked(HelperError):
    """The site limits or checks helper (too many requests, a robot check): helper stops there, never around it."""


def home_url(cfg: Config, site: str) -> str:
    return (cfg.university_sites or {}).get(site) or DEFAULT_HOME[site]


def is_sso(url: str) -> bool:
    """A sign-in page: Microsoft, Duo, Okta, or a Northeastern login host or path. Never saved, never typed into."""
    p = urlparse(url or "")
    return bool(_SSO_HOST_RE.search(p.hostname or "") or _SSO_PATH_RE.search(p.path or ""))


def portal_of(url: str) -> Optional[str]:
    host = urlparse(url or "").hostname or ""
    return next((site for site, rx in PORTAL_HOSTS.items() if rx.search(host)), None)


def signed_in(url: str, site: str) -> bool:
    """The page is the portal itself, not its login page or an SSO step. The trial tunes this for each site."""
    p = urlparse(url or "")
    if portal_of(url) != site or is_sso(url):
        return False
    away = _SIGNED_OUT_PATH.get(site)
    return not (_LOGIN_PATH_RE.search(p.path or "/") or _LOGIN_QUERY_RE.search(p.query or "")
                or (away is not None and away.search(p.path or "/")))


# --------------------------------------------------------------------------- the university browser


def _endpoint(port: int) -> Optional[str]:
    """The browser's debugging address when it's running on this Mac (http.client: never through a proxy)."""
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.5)
        conn.request("GET", "/json/version")
        resp = conn.getresponse()
        data = json.loads(resp.read() or b"{}") if resp.status == 200 else {}
        conn.close()
        return data.get("webSocketDebuggerUrl")
    except (OSError, ValueError, http.client.HTTPException):
        return None


def _devtools(port: int, method: str, path: str) -> Any:
    """A call to the browser's local DevTools address (http.client: never through a proxy). None when it fails."""
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        conn.request(method, path)
        resp = conn.getresponse()
        data = json.loads(resp.read() or b"null") if resp.status == 200 else None
        conn.close()
        return data
    except (OSError, ValueError, http.client.HTTPException):
        return None


def _windows(port: int) -> int:
    """How many tabs the browser has open. None open: its last window was closed."""
    targets = _devtools(port, "GET", "/json/list")
    return sum(1 for t in targets or [] if t.get("type") == "page")


def _open_window(port: int, url: Optional[str] = None) -> bool:
    """Open a tab in the running browser. On a Mac, Chrome keeps running when its last window closes but unloads the
    profile, and then refuses Playwright's connection with "Browser context management is not supported" (Vatsal
    closed the window after `helper login`, 2026-12-15); a new tab loads the profile again. The sign-in survives:
    Handshake's cookies are kept on disk."""
    from urllib.parse import quote

    return _devtools(port, "PUT", f"/json/new?{quote(url or 'about:blank', safe=':/?&=#%')}") is not None


def _chromium_path() -> str:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        return pw.chromium.executable_path


def launch_args(executable: str, profile: Path, port: int, url: Optional[str] = None) -> list[str]:
    """The browser's command line: Playwright's own Chromium, its own profile, a debugging port only this Mac can
    reach, and --enable-automation, so sites see an automated browser just as with any helper window (no hiding)."""
    from .browser import KEEP_ACTIVE_ARGS

    args = [executable, f"--user-data-dir={profile}", f"--remote-debugging-port={port}",
            "--remote-debugging-address=127.0.0.1", "--enable-automation", "--no-first-run",
            "--no-default-browser-check", "--window-size=1280,900", *KEEP_ACTIVE_ARGS]
    return args + ([url] if url else [])


def ensure_browser(paths: Paths, cfg: Config, url: Optional[str] = None) -> int:
    """The university browser's port, starting it when it isn't running."""
    from .browser import _in_use, no_password_saving

    port = cfg.university_debug_port
    if _endpoint(port):
        if not _windows(port):  # its last window was closed: open one so the profile is loaded again
            _open_window(port, url)
            time.sleep(1)
        return port
    profile = Path(cfg.university_profile_dir).expanduser()
    profile.mkdir(parents=True, exist_ok=True)
    if _in_use(profile):
        raise HelperError(f"The university browser profile ({profile}) is open in a window that isn't answering on "
                          f"port {port}. Close that window and try again.")
    no_password_saving(profile)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("ab") as log:
        proc = subprocess.Popen(launch_args(_chromium_path(), profile, port, url), stdout=log, stderr=log,
                                stdin=subprocess.DEVNULL, start_new_session=True)
    for _ in range(60):
        if _endpoint(port):
            break
        if proc.poll() is not None:
            raise HelperError(f"The university browser closed as it started (details in {LOG}).")
        time.sleep(0.5)
    else:
        raise HelperError(f"The university browser didn't start answering on port {port} (details in {LOG}).")
    STATE.write_text(json.dumps({"pid": proc.pid, "port": port, "profile": str(profile),
                                 "started": datetime.now().isoformat(timespec="seconds")}), encoding="utf-8")
    return port


@contextmanager
def attached(paths: Paths, cfg: Config, url: Optional[str] = None) -> Iterator[Any]:
    """The university browser's context (its tabs and cookies). Leaving only disconnects: the browser stays open,
    signed in, for the next command."""
    from playwright.sync_api import sync_playwright

    port = ensure_browser(paths, cfg, url)
    pw = sync_playwright().start()
    try:
        try:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        except Exception as exc:
            if "context management is not supported" not in str(exc):
                raise
            _open_window(port, url)  # the profile was unloaded after its last window closed
            time.sleep(1.5)
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        yield browser.contexts[0] if browser.contexts else browser.new_context()
    finally:
        try:
            pw.stop()
        except Exception:
            pass


class Tab:
    """What a fill or a read needs of the university browser: only the tabs it opened itself. The others are Vatsal's, or
    another run's."""

    def __init__(self, context: Any) -> None:
        self._context = context
        self.pages: list[Any] = []
        self.targets: list[str] = []  # the browser's own names for them

    def new_page(self) -> Any:
        page = self._context.new_page()
        self.pages.append(page)
        if (target := _target_id(self._context, page)) is not None:
            self.targets.append(target)
        return page


def _target_id(context: Any, page: Any) -> Optional[str]:
    try:
        session = context.new_cdp_session(page)
        try:
            return str(session.send("Target.getTargetInfo")["targetInfo"]["targetId"])
        finally:
            session.detach()
    except Exception:
        return None


@contextmanager
def _closed_when_stopped(port: int, mine: Tab) -> Iterator[None]:
    """A stopped helper (`kill`) closes its tabs before it goes. The browser outlives it, and an Apply window left behind
    kept the old file and a live Submit button beside the next fill's (Solvely, 2027-01-02). Playwright has no time for it
    then, so the tabs are closed through the browser's own DevTools address."""
    def stop(signum: int, frame: Any) -> None:
        for target in mine.targets:
            _devtools(port, "GET", f"/json/close/{target}")
        signal.signal(signum, signal.SIG_DFL)  # then it ends the way `kill` ends any program
        os.kill(os.getpid(), signum)

    try:
        before = signal.signal(signal.SIGTERM, stop)
    except ValueError:  # the search reads Handshake in a thread of its own, which can't listen for it
        yield
        return
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)


@contextmanager
def tab(paths: Paths, cfg: Config) -> Iterator[Tab]:
    """A tab of helper's own in the university browser, closed alone at the end: the browser stays open, signed in."""
    with attached(paths, cfg) as context:
        mine = Tab(context)
        with _closed_when_stopped(cfg.university_debug_port, mine):
            mine.new_page()
            try:
                yield mine
            finally:
                for page in mine.pages:
                    try:
                        page.close()
                    except Exception:
                        pass


# --------------------------------------------------------------------------- postings read there


def stored(site: str, job_id: str, now: Optional[datetime] = None) -> Optional[dict[str, Any]]:
    """A posting helper read on the site in the last FRESH_DAYS days, as the site's own fields, else None."""
    try:
        data = json.loads((CAPTURES / site / f"{job_id}.json").read_text(encoding="utf-8"))
        read = datetime.fromisoformat(data["read_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return data if (now or datetime.now()) - read < timedelta(days=FRESH_DAYS) else None


def store(site: str, job_id: str, data: dict[str, Any], now: Optional[datetime] = None) -> dict[str, Any]:
    folder = CAPTURES / site
    folder.mkdir(parents=True, exist_ok=True)
    data = {**data, "read_at": (now or datetime.now()).isoformat(timespec="seconds")}
    path = folder / f"{job_id}.json"
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return data


def _portal_tab(context: Any, site: str) -> Optional[Any]:
    """An open tab on the site or on one of its sign-in steps (newest first)."""
    for page in reversed(context.pages):
        try:
            if portal_of(page.url) == site or is_sso(page.url):
                return page
        except Exception:
            continue
    return None


def _password_box(page: Any) -> bool:
    try:
        return bool(page.evaluate("() => [...document.querySelectorAll('input[type=password]')]"
                                  ".some(i => i.offsetParent !== null)"))
    except Exception:
        return False


def login(paths: Paths, cfg: Config, site: str, *, check: bool = False, minutes: float = 10,
          say: Callable[[str], None] = print) -> bool:
    """Open the site in the university browser and wait while Vatsal signs in (Northeastern SSO and Duo are his;
    helper types nothing). True once the signed-in portal shows."""
    home = home_url(cfg, site)
    if check:  # in a tab of helper's own: one left open keeps its address after the sign-in ran out
        with tab(paths, cfg) as mine:
            page = mine.pages[0]
            page.goto(home, wait_until="domcontentloaded")
            for _ in range(8):  # the site sends a visitor who isn't signed in on to its sign-in page
                page.wait_for_timeout(500)
                ok = signed_in(page.url, site) and not _password_box(page)
                if not ok:
                    break
            say(f"{NAMES[site]}: {'signed in' if ok else 'not signed in'} ({urlparse(page.url).hostname}).")
            return ok
    with attached(paths, cfg) as context:
        page = _portal_tab(context, site)
        if page is None:
            page = context.new_page()
            page.goto(home, wait_until="domcontentloaded")
        page.bring_to_front()
        say(f"Sign in to {NAMES[site]} in the university window (Northeastern SSO and Duo). helper never types your "
            f"university login; it waits up to {minutes:g} minutes.")
        deadline = time.monotonic() + minutes * 60
        while time.monotonic() < deadline:
            page = _portal_tab(context, site) or page
            if signed_in(page.url, site) and not _password_box(page):
                say(f"Signed in to {NAMES[site]}. Leave the window open, or close it: helper reopens it, still "
                    f"signed in, for its next command.")
                return True
            page.wait_for_timeout(2000)
    raise HelperError(f"Not signed in to {NAMES[site]} yet. Run `helper login {site}` again when you're ready.")


# --------------------------------------------------------------------------- step 0: the trial capture

# What makes a page worth a new snapshot: its address, title, open dialogs, form boxes and Apply buttons
_SIGNATURE_JS = r"""() => {
  const vis = e => !!(e.offsetParent || e.getClientRects().length);
  const apply = [...document.querySelectorAll('button, a, [role=button]')]
    .filter(b => vis(b) && /\bapply\b/i.test(b.innerText || '')).length;
  return [location.href, document.title, document.querySelectorAll('[role=dialog]').length,
          [...document.querySelectorAll('input, textarea, select')].filter(vis).length, apply].join('\u241f');
}"""


def _cookie_facts(context: Any) -> list[dict[str, Any]]:
    """Cookie names, domains and expiry for the portals and SSO, never their values: whether a sign-in can last."""
    keep = re.compile(r"joinhandshake|symplicity|northeastern|microsoftonline|duosecurity", re.I)
    out = []
    for c in context.cookies():
        if keep.search(c.get("domain", "")):
            exp = c.get("expires", -1)
            out.append({"name": c.get("name"), "domain": c.get("domain"),
                        "expires": "session" if exp in (-1, None) else datetime.fromtimestamp(exp).isoformat()})
    return out


def capture_trial(paths: Paths, cfg: Config, site: str, *, minutes: float = 60,
                  say: Callable[[str], None] = print) -> Path:
    """Step 0: while Vatsal uses the site in the university window, save each page he reaches (and each change on it,
    such as an Apply window opening) as {hs,nu}_page_N.html plus a screenshot, the site's own data requests (JSON),
    every address the tabs pass through, and the cookies' names and expiry. Only reads: no clicks, no typing. SSO
    steps and sign-in forms are logged by host only, never saved. Ends after `minutes` or when a file named `stop`
    appears in the capture folder."""
    from .browser import captcha_visible, checkbox_captcha

    out = paths.runs / f"capture-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{site}"
    (out / "net").mkdir(parents=True, exist_ok=True)
    log = (out / "capture_log.jsonl").open("a", encoding="utf-8")
    prefix = PREFIX[site]

    def note(entry: dict[str, Any]) -> None:
        log.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), **entry}) + "\n")
        log.flush()

    responses: list[Any] = []
    hops: list[str] = []
    watched: set[int] = set()

    def watch(page: Any) -> None:
        if id(page) in watched:
            return
        watched.add(id(page))
        page.on("response", lambda r: responses.append(r))
        page.on("framenavigated", lambda f: hops.append(f.url) if f == f.page.main_frame else None)

    with attached(paths, cfg) as context:
        page = _portal_tab(context, site)
        if page is None:
            page = context.new_page()
            page.goto(home_url(cfg, site), wait_until="domcontentloaded")
        page.bring_to_front()
        say(f"Capturing {NAMES[site]} into {out.relative_to(paths.root)} for up to {minutes:g} minutes. Use the site "
            f"in the university window; helper only watches. To end early: touch {out.relative_to(paths.root)}/stop")
        n = net = 0
        last: dict[int, str] = {}
        pending: dict[int, str] = {}
        cookies_at = 0.0
        deadline = time.monotonic() + minutes * 60
        while time.monotonic() < deadline and not (out / "stop").exists():
            pages = [p for p in context.pages if not p.is_closed()]
            if not pages:
                break
            for p in pages:
                watch(p)
                try:
                    sig = p.evaluate(_SIGNATURE_JS)
                except Exception:
                    continue
                if sig == last.get(id(p)):
                    continue
                if pending.get(id(p)) != sig:  # wait one more tick until the page settles
                    pending[id(p)] = sig
                    continue
                last[id(p)] = sig
                url = p.url
                host = urlparse(url).hostname or ""
                if not url.startswith("http"):
                    continue
                if is_sso(url) or _password_box(p):
                    note({"kind": "sign-in step", "host": host})
                    continue
                n += 1
                name = f"{prefix}_page_{n}"
                try:
                    (out / f"{name}.html").write_text(p.content(), encoding="utf-8")
                    p.screenshot(path=str(out / f"{name}.png"))
                except Exception as exc:
                    note({"kind": "save failed", "page": name, "error": str(exc)[:200]})
                parts = sig.split("\u241f")  # a separator no page title uses ("Jobs | Handshake" broke "|")
                note({"kind": "page", "page": name, "url": url, "title": parts[1][:200],
                      "dialogs": parts[2], "boxes": parts[3], "apply_buttons": parts[4],
                      "captcha": captcha_visible(p) or checkbox_captcha(p), "portal": portal_of(url)})
                say(f"  saved {name}: {host}{urlparse(url).path[:80]}")
            while responses:  # the site's own data requests: how search and apply talk to the server
                r = responses.pop(0)
                try:
                    req = r.request
                    if req.resource_type not in ("xhr", "fetch") or portal_of(r.url) is None or is_sso(r.url):
                        continue
                    body = r.text() if "json" in (r.headers.get("content-type") or "") else ""
                except Exception:
                    continue
                net += 1
                (out / "net" / f"{net:04d}.json").write_text(json.dumps({
                    "url": r.url, "method": req.method, "status": r.status,
                    "post_data": (req.post_data or "")[:20000], "body": body[:400000]}, indent=1), encoding="utf-8")
            while hops:
                h = hops.pop(0)
                note({"kind": "address", "host": urlparse(h).hostname} if is_sso(h) else {"kind": "address", "url": h})
            if time.monotonic() - cookies_at > 60:
                cookies_at = time.monotonic()
                try:
                    (out / "cookies.json").write_text(json.dumps(_cookie_facts(context), indent=1), encoding="utf-8")
                except Exception:
                    pass
            try:
                pages[0].wait_for_timeout(1000)  # lets the page events above arrive
            except Exception:
                time.sleep(1)
    log.close()
    say(f"Capture ended: {n} page(s), {net} data request(s) saved in {out.relative_to(paths.root)}.")
    return out


# --------------------------------------------------------------------------- step 0: Handshake's alert emails

_JOB_PATH_RE = re.compile(r"/(?:stu/)?(?:jobs|job-search|postings)/(\d+)")
# What a link says or where it plainly points: never followed. Opening an email's unsubscribe link can unsubscribe him
# (2026-12-15: the first `capture --mail` opened Handshake's /e/encryptedUnsubscribe in four marketing emails).
_SKIP_TEXT_RE = re.compile(r"(?i)unsubscribe|opt.?out|preferences|settings|manage|notification|privacy|terms|"
                           r"help|support|view (this )?(email )?in (your )?browser|download|app store|google play|"
                           r"facebook|twitter|instagram|linkedin|tiktok|youtube|^\s*x\s*$")
_SKIP_URL_RE = re.compile(r"(?i)unsub|opt.?out|preferences|settings|/e/|\.(png|jpe?g|gif|svg|ico)(\?|$)|"
                          r"apps\.apple|play\.google|facebook|twitter|x\.com|instagram|linkedin|tiktok|youtube")
# Click-tracking hosts: the only addresses helper requests while following a link. The destination itself is never
# opened: helper reads where the tracker points and stops there.
_TRACKER_RE = re.compile(r"(?i)^(email\.[\w.-]*joinhandshake\.com|links\.joinhandshake\.com|[\w.-]*ct\.sendgrid\.net|"
                         r"click\.[\w.-]+|[\w.-]*mandrillapp\.com|[\w.-]*list-manage\.com)$")
_ANCHOR_RE = re.compile(r"""(?is)<a\b[^>]*?href\s*=\s*["'](https?://[^"']+)["'][^>]*>(.*?)</a>""")


def job_link(url: str) -> Optional[str]:
    """Handshake's own address for a job: https://app.joinhandshake.com/jobs/<id>, or None."""
    p = urlparse(url or "")
    m = _JOB_PATH_RE.search(p.path or "")
    if portal_of(url) == "handshake" and m:
        return f"https://app.joinhandshake.com/jobs/{m.group(1)}"
    return None


def tracker(url: str) -> bool:
    return bool(_TRACKER_RE.search(urlparse(url or "").hostname or "")) and not _SKIP_URL_RE.search(
        urlparse(url).path or "")


def resolve(url: str, get: Callable[[str], Any], hops: int = 8) -> list[str]:
    """Where a tracking link leads, hop by hop, without cookies. Only click-tracking hops are requested: the first
    address that isn't a tracker (the job page, or anything else) is recorded and never opened. A tracking link
    counts as a click in Handshake's numbers (Vatsal accepted)."""
    chain = [url]
    for _ in range(hops):
        if job_link(chain[-1]) or not tracker(chain[-1]):
            break
        try:
            r = get(chain[-1])
        except Exception:
            break
        loc = (r.headers or {}).get("Location") or (r.headers or {}).get("location")
        if r.status_code not in (301, 302, 303, 307, 308) or not loc:
            break
        chain.append(urljoin(chain[-1], loc))
        if _SKIP_URL_RE.search(urlparse(chain[-1]).path or ""):
            break  # an unsubscribe or settings address: recorded, never opened
    return chain


def email_links(plain: str, markup: str) -> list[str]:
    """The links worth following in an email: anchors whose text and address say nothing about unsubscribing,
    settings, apps or social sites. A plain-text-only email gives only direct job addresses."""
    import html as html_mod

    if markup:
        found = []
        for href, inner in _ANCHOR_RE.findall(markup):
            text = " ".join(html_mod.unescape(re.sub(r"<[^>]+>", " ", inner)).split())
            href = html_mod.unescape(href)
            if not _SKIP_TEXT_RE.search(text) and not _SKIP_URL_RE.search(href):
                found.append(href)
        return list(dict.fromkeys(found))
    return [u for u in dict.fromkeys(re.findall(r"https?://[^\s<>\"')\]]+", plain)) if job_link(u)]


def _shown(url: str) -> str:
    """A link without its query string: tracking and sign-in tokens never reach the screen."""
    p = urlparse(url)
    return f"{p.hostname or ''}{p.path or ''}"


def capture_mail(paths: Paths, *, days: int = 30, say: Callable[[str], None] = print,
                 source: Optional[Any] = None, get: Optional[Callable[[str], Any]] = None) -> Path:
    """Step 0: save Handshake's emails from the last `days` days (read-only) and where each of their links leads.
    Prints each email's job links without query strings; the full chains stay in the capture folder (git-ignored)."""
    from . import mailcodes

    out = paths.runs / f"capture-{datetime.now().strftime('%Y%m%d-%H%M%S')}-mail"
    (out / "mail").mkdir(parents=True, exist_ok=True)
    if source is None:
        from .inbox import gmail_from_env

        source, _ = gmail_from_env(paths)
    if get is None:
        import requests

        session = requests.Session()
        get = lambda u: session.get(u, allow_redirects=False, timeout=15)  # noqa: E731
    imap = source.imap
    typ, data = imap.uid("SEARCH", "X-GM-RAW", f'"from:joinhandshake.com newer_than:{days}d"')
    uids = data[0].split() if typ == "OK" and data and data[0] else []
    summary = []
    for i, uid in enumerate(uids, 1):
        typ, got = imap.uid("FETCH", uid, "(BODY.PEEK[])")
        raw = next((part[1] for part in got or [] if isinstance(part, tuple)), b"")
        if not raw:
            continue
        (out / "mail" / f"{i:03d}.eml").write_bytes(raw)
        msg = email.message_from_bytes(raw, policy=email.policy.default)
        subject = " ".join(str(msg.get("Subject", "")).split())
        plain, markup = mailcodes._texts(msg)
        links = email_links(plain, markup)
        chains = {u: resolve(u, get) for u in links}
        jobs = sorted({j for c in chains.values() if (j := job_link(c[-1]))})
        summary.append({"n": i, "date": str(msg.get("Date", "")), "subject": subject, "links": len(links),
                        "jobs": jobs, "chains": chains})
        say(f"{i:3d}. {subject[:90]}\n     {len(links)} link(s); job pages: " + (", ".join(_shown(j) for j in jobs)
                                                                                 or "none"))
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    say(f"{len(summary)} Handshake email(s) saved in {out.relative_to(paths.root)}.")
    return out


def stop_browser() -> bool:
    """Close the university browser (`helper login --close`): its sign-in ends with it."""
    try:
        state = json.loads(STATE.read_text(encoding="utf-8"))
        os.kill(int(state["pid"]), 15)
        STATE.unlink(missing_ok=True)
        return True
    except (OSError, ValueError, KeyError):
        return False
