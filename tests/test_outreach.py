"""Recruiter emails as Gmail drafts (Vatsal, 2026-12-16): helper fills them, he sends them. Fictional data only."""

from __future__ import annotations

import email
import email.policy
from pathlib import Path
from typing import Any

import pytest

from helper import outreach
from helper.config import Paths

DRAFTS = """# Recruiter emails: drafts

**Signature used below**

```
Best,
Alex Example
M.S. Computer Science, Example University
```

## 1. Jamie Doe, Mockco (Recruiter)

**To:** jamie.doe@mockco.example
**Subject:** Mockco's 2027 software internship
**Attach:** [internship resume](../resumes/run-a/VatsalPatel_Resume.pdf). It has the two projects this email names.

```
Hi Jamie,

I'm a Master's student, and I applied to Mockco's internship.

My resume is attached.
```

**Notes:**
- Before sending, read Mockco's engineering blog post.
- The application is tracker #12.

## 2. Pat Roe, Mockco (Engineer)

**To:** your list has no address for her.
- Mockco's addresses follow first initial plus last name, so proe@mockco.example is likely but unverified.

**Subject:** A question from a student
**Attach:** nothing at first.

```
Hi Pat,

Would you be open to a chat?
```

## 3. Sam Lee, now at Otherco

**To:** a LinkedIn message (linkedin.com/in/example). old@mockco.example probably no longer reaches him.
**Subject (if you find an address):** Otherco internships
**Attach:** [resume](../resumes/run-a/VatsalPatel_Resume.pdf)

```
Hi Sam,

Congrats on the move.
```

## 4. Campus team, Exampleco

**To:** campus@exampleco.example
**Subject:** Summer 2027 internship
**Attach:** [resume](../resumes/run-b/VatsalPatel_Resume.pdf). A [cover letter](../resumes/run-b/VatsalPatel_CoverLetter.pdf) is there too.

```
Hello Exampleco team,

I'd like to be considered for your internship.

Thank you,
```

## Bigco (no contact)

No public address; apply through the portal.
"""


@pytest.fixture()
def drafts_file(tmp_path: Path) -> Path:
    exports = tmp_path / "exports"
    exports.mkdir()
    for run in ("run-a", "run-b"):
        folder = tmp_path / "resumes" / run
        folder.mkdir(parents=True)
        (folder / "VatsalPatel_Resume.pdf").write_bytes(b"%PDF-1.4 fictional resume")
    (tmp_path / "resumes" / "run-b" / "VatsalPatel_CoverLetter.pdf").write_bytes(b"%PDF-1.4 letter")
    md = exports / "recruiter_emails_test.md"
    md.write_text(DRAFTS, encoding="utf-8")
    return md


def test_the_drafts_file_is_read_into_emails(drafts_file: Path) -> None:
    drafts, signature = outreach.parse(drafts_file)
    assert [d.number for d in drafts] == [1, 2, 3, 4]  # the unnumbered "no contact" section isn't an email
    first = drafts[0]
    assert first.to == "jamie.doe@mockco.example" and first.subject == "Mockco's 2027 software internship"
    assert first.attachment == (drafts_file.parent.parent / "resumes/run-a/VatsalPatel_Resume.pdf").resolve()
    assert first.body.startswith("Hi Jamie,") and first.body.endswith("My resume is attached.")
    assert first.notes[0].startswith("Before sending")
    assert signature.startswith("Best,\nAlex Example")
    # no address, or a LinkedIn message: those stay with Vatsal
    assert drafts[1].manual and drafts[1].to is None
    assert drafts[2].manual == "a LinkedIn message"
    # the resume is the first PDF on the Attach line, never the cover letter after it
    assert drafts[3].attachment.name == "VatsalPatel_Resume.pdf"


def test_checks_stop_dashes_gpa_and_missing_resumes(drafts_file: Path) -> None:
    drafts, _ = outreach.parse(drafts_file)
    assert outreach.check(drafts[0]) == []
    d = drafts[0]
    d.body = "I built it — fast."
    assert "an em or en dash" in outreach.check(d)
    d.body = "My GPA is high."
    assert "it mentions GPA" in outreach.check(d)
    d.body = "Fine."
    d.attachment = drafts_file.parent / "nope.pdf"
    assert any("missing" in p for p in outreach.check(d))
    d.attachment, d.to = drafts[3].attachment, "not-an-address"
    assert "no valid address" in outreach.check(d)
    assert outreach.check(drafts[2]) == ["a LinkedIn message"]


def test_the_signature_never_signs_off_twice() -> None:
    sig = "Best,\nAlex Example"
    assert outreach.with_signature("Hi,\n\nMy resume is attached.", sig).endswith("attached.\n\nBest,\nAlex Example\n")
    assert outreach.with_signature("Hi,\n\nThanks.\n\nThank you,", sig).endswith("Thank you,\n\nAlex Example\n")


def test_the_message_has_the_resume_attached(drafts_file: Path) -> None:
    drafts, sig = outreach.parse(drafts_file)
    msg = outreach.build_message(drafts[0], sig, "Alex Example", "alex@example.com")
    assert msg["To"] == "jamie.doe@mockco.example" and msg["From"] == "Alex Example <alex@example.com>"
    assert msg["Message-ID"].endswith("@example.com>")
    parts = list(msg.iter_attachments())
    assert len(parts) == 1 and parts[0].get_filename() == "VatsalPatel_Resume.pdf"
    assert parts[0].get_content_type() == "application/pdf"
    assert "Best,\nAlex Example" in msg.get_body(("plain",)).get_content()
    assert outreach.masked("jamie.doe@mockco.example") == "j***@mockco.example"


class FakeImap:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.appended: list[tuple[str, str, bytes]] = []
        self.calls: list[str] = []

    def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        self.calls.append("login")
        return "OK", [b"ok"]

    def list(self) -> tuple[str, list[bytes]]:
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Drafts) "/" "[Gmail]/Drafts"',
                      b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"']

    def append(self, mailbox: str, flags: str, date_time: str, message: bytes) -> tuple[str, list[bytes]]:
        self.appended.append((mailbox, flags, message))
        return "OK", [b"[APPENDUID 1 1] done"]

    def logout(self) -> None:
        self.calls.append("logout")

    def __getattr__(self, name: str) -> Any:  # store, expunge, copy, move: never used
        raise AssertionError(f"helper only appends drafts; it never calls {name}")


def test_drafts_go_to_gmail_drafts_and_nothing_is_sent(repo: Path, drafts_file: Path, monkeypatch: Any,
                                                       tmp_path: Path, sample_profile_text: str) -> None:
    import smtplib

    (repo / "data" / "profile.yaml").write_text(sample_profile_text, encoding="utf-8")

    monkeypatch.setattr(smtplib, "SMTP", lambda *a, **k: pytest.fail("helper never sends email"))
    monkeypatch.setattr(smtplib, "SMTP_SSL", lambda *a, **k: pytest.fail("helper never sends email"))
    monkeypatch.setenv("GMAIL_ADDRESS", "alex@example.com")
    monkeypatch.setenv("GMAIL_APP_PASSWORD", "abcd efgh ijkl mnop")
    fake = FakeImap()
    state = tmp_path / "outreach.json"
    said: list[str] = []
    created = outreach.create_drafts(Paths(repo), drafts_file, say=said.append, connect=lambda *a, **k: fake,
                                     state_path=state)
    assert [d.number for d in created] == [1, 4]
    assert all(box == '"[Gmail]/Drafts"' and flags == "(\\Draft)" for box, flags, _ in fake.appended)
    sent = email.message_from_bytes(fake.appended[0][2], policy=email.policy.default)
    assert sent["Subject"] == "Mockco's 2027 software internship"
    assert [p.get_filename() for p in sent.iter_attachments()] == ["VatsalPatel_Resume.pdf"]
    text = "\n".join(said)
    assert "jamie.doe@mockco.example" not in text and "j***@mockco.example" in text  # addresses masked
    assert "yours: 2. Pat Roe" in text and "yours: 3. Sam Lee" in text
    assert "note: Before sending" in text
    # a second run never drafts the same email again
    again = FakeImap()
    assert outreach.create_drafts(Paths(repo), drafts_file, say=said.append, connect=lambda *a, **k: again,
                                  state_path=state) == []
    assert again.appended == []


def test_a_dry_run_writes_nothing(repo: Path, drafts_file: Path, tmp_path: Path) -> None:
    said: list[str] = []
    out = outreach.create_drafts(Paths(repo), drafts_file, dry_run=True, say=said.append,
                                 connect=lambda *a, **k: pytest.fail("a dry run never connects"),
                                 state_path=tmp_path / "outreach.json")
    assert out == [] and not (tmp_path / "outreach.json").exists()
    assert "2 ready, 2 yours, 0 already drafted (dry run: nothing written)." in said[-1]
    only = []
    outreach.create_drafts(Paths(repo), drafts_file, only={4}, dry_run=True, say=only.append,
                           connect=lambda *a, **k: pytest.fail("no"), state_path=tmp_path / "outreach.json")
    assert any(line.startswith("ready: 4.") for line in only) and not any("1." in line for line in only[:-1])
