"""Several fills side by side (Vatsal, 2026-11-15): each takes its own browser profile slot."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from helper import browser
from helper.browser import claim_profile, release_profile, trim_cache
from helper.errors import HelperError


def test_each_fill_gets_its_own_profile(tmp_path: Path) -> None:
    base = tmp_path / "browser-profile"
    first = claim_profile(base)
    second = claim_profile(base)
    assert (first, second) == (base, tmp_path / "browser-profile-2")
    release_profile(first)
    assert claim_profile(base) == base  # a released slot is free again
    with pytest.raises(HelperError, match="already open"):
        for _ in range(6):
            claim_profile(base)


def test_locks_left_by_a_crashed_fill_are_cleared(tmp_path: Path) -> None:
    base = tmp_path / "browser-profile"
    base.mkdir()
    dead = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
    pid = dead.stdout.strip()  # that process has ended
    os.symlink(f"{socket.gethostname()}-{pid}", base / "SingletonLock")
    (base / "helper-fill.pid").write_text(pid)
    assert claim_profile(base) == base
    assert not (base / "SingletonLock").is_symlink()


def test_a_profile_chrome_has_open_is_skipped(tmp_path: Path) -> None:
    base = tmp_path / "browser-profile"
    base.mkdir()
    os.symlink(f"{socket.gethostname()}-{os.getpid()}", base / "SingletonLock")  # a live process holds it
    assert claim_profile(base) == tmp_path / "browser-profile-2"


def test_no_window_limit_when_slots_is_zero(tmp_path: Path) -> None:  # the job hunt, 2026-11-16
    base = tmp_path / "browser-profile"
    claimed = [claim_profile(base, 0) for _ in range(9)]  # more than the old limit of 6
    assert len(set(claimed)) == 9 and claimed[-1] == tmp_path / "browser-profile-9"


def test_windows_keep_running_when_hidden() -> None:  # unattended evening timeouts, 2026-11-17
    from helper.browser import KEEP_ACTIVE_ARGS

    assert "--disable-backgrounding-occluded-windows" in KEEP_ACTIVE_ARGS
    assert "--disable-renderer-backgrounding" in KEEP_ACTIVE_ARGS
    assert not any("automation" in a.lower() or "user-agent" in a.lower() for a in KEEP_ACTIVE_ARGS)  # no disguise


def test_a_profiles_page_cache_is_cleared_once_it_is_big(tmp_path: Path) -> None:
    """Nothing ever cleared it, and the profiles held 6.2 GB when the disk ran full (2027-01-01)."""
    profile = tmp_path / "browser-profile"
    keep = [profile / n for n in ("Default/Cookies", "Default/Login Data", "Default/Preferences",
                                  "Default/Local Storage/leveldb/1.ldb", "Default/Service Worker/Database/1.ldb")]
    cached = [profile / n for n in ("Default/Cache/Cache_Data/a", "Default/Code Cache/js/b", "GraphiteDawnCache/c")]
    for path in keep + cached:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 400)
    assert not trim_cache(profile, limit=1200)  # up to the limit it stays, and makes pages open faster
    assert all(path.is_file() for path in keep + cached)
    assert trim_cache(profile, limit=1199)
    assert all(path.is_file() for path in keep) and not any(path.exists() for path in cached)
    assert not trim_cache(tmp_path / "browser-profile-2")  # a new profile has none


def test_a_window_trims_its_own_profile_before_it_opens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from helper.models import Config

    steps: list[object] = []

    class Playwright:
        chromium = SimpleNamespace(launch_persistent_context=lambda path, **_: steps.append(("open", path)) or SimpleNamespace(
            close=lambda: steps.append("close")))

        def __enter__(self) -> "Playwright":
            return self

        def __exit__(self, *_: object) -> None:
            pass

    def trim(profile: Path) -> bool:
        assert (profile / "helper-fill.pid").is_file()  # claimed: no other window can be using it
        steps.append(("trim", str(profile)))
        return True

    monkeypatch.setattr("playwright.sync_api.sync_playwright", Playwright)
    monkeypatch.setattr(browser, "trim_cache", trim)
    base = tmp_path / "browser-profile"
    with browser.browser_session(SimpleNamespace(browser_profile=lambda cfg: base), Config()):  # type: ignore[arg-type]
        pass
    assert steps == [("trim", str(base)), ("open", str(base)), "close"]
