"""Auto-submit (spec 10.5): off by default; helper submits by itself only when every condition holds."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from helper.adapters.common import FieldResult
from helper.answers import PlannedAnswer
from helper.apply import fill_run
from helper.autosubmit import Gate, blockers, clean_review_runs, readiness, record_fill_run, run_problems
from helper.config import Paths, load_config
from helper.models import Job, RunState
from helper.runs import load_state, save_state, set_step, write_json
from helper.tracker import repo as tracker_repo
from helper.tracker.commands import open_db

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def answer(field: str, **kw: Any) -> PlannedAnswer:
    base: dict[str, Any] = dict(field=field, label=field.replace("_", " ").title(), type="text", required=True,
                                kind="auto", value="x", confidence=1.0, source="profile")
    base.update(kw)
    return PlannedAnswer(**base)


def gate(**kw: Any) -> Gate:
    answers = [answer("first_name"), answer("resume", type="file", kind="file", value=None)]
    base: dict[str, Any] = dict(ats="greenhouse", clean_runs=5, min_clean_runs=5, answers=answers,
                                results=[FieldResult(a.field, a.label, True, "x") for a in answers])
    base.update(kw)
    return Gate(**base)


def test_every_condition_holds() -> None:
    assert blockers(gate()) == []


@pytest.mark.parametrize("change,reason", [
    ({"clean_runs": 3}, "greenhouse has 3 clean review-mode run(s) so far; auto-submit needs 5"),
    ({"ats": "icims"}, "iCIMS runs always stop before Submit for you"),
    ({"ats": "unknown"}, "unknown runs stop before Submit for you"),
    ({"answers": [answer("why", status="needs_review")]}, "'Why' still needs your review"),
    ({"answers": [answer("why", kind="confirm")]}, "'Why' wasn't answered from your profile or an approved answer"),
    ({"answers": [answer("gpa", kind="unknown", value=None)]}, "wasn't answered from your profile"),
    ({"results": [FieldResult("first_name", "First Name", False, None, "boom")]}, "'First Name' wasn't filled"),
    ({"eligibility": {"flags": [{"level": "warning", "message": "It won't sponsor visas."}]}},
     "eligibility flags: It won't sponsor visas."),
    ({"eligibility": {"duplicates": [{"kind": "possible"}]}}, "the duplicate check found a matching application"),
    ({"captcha_seen": True}, "a CAPTCHA or verification step appeared"),
    ({"page_errors": ["Phone is invalid"]}, "the form shows errors: Phone is invalid"),
    ({"has_submit_button": False}, "couldn't find exactly one Submit button"),
])
def test_each_condition_blocks_on_its_own(change: dict[str, Any], reason: str) -> None:
    found = blockers(gate(**change))
    assert any(reason in r for r in found), found


def test_notes_and_optional_questions_dont_block() -> None:
    g = gate(eligibility={"flags": [{"level": "note", "message": "Graduation date: May 2027 (default)."}]},
             answers=[answer("first_name"), answer("pronouns", required=False, kind="skip", value=None)])
    assert blockers(g) == []


def test_clean_runs_are_counted_per_site(repo: Path) -> None:
    paths = Paths(repo)
    conn = open_db(paths, load_config(paths))
    try:
        assert record_fill_run(conn, "r1", "greenhouse", "review", "applied", [])
        assert not record_fill_run(conn, "r2", "greenhouse", "review", "applied", ["not filled: Phone"])
        assert not record_fill_run(conn, "r3", "greenhouse", "review", "filled", [])  # never submitted
        assert record_fill_run(conn, "r4", "greenhouse", "auto", "applied", [])  # auto runs don't add to the count
        assert record_fill_run(conn, "r5", "lever", "review", "applied", [])
        assert (clean_review_runs(conn, "greenhouse"), clean_review_runs(conn, "lever"),
                clean_review_runs(conn, "ashby")) == (1, 1, 0)
        assert readiness(conn, 5, {"workday": 0, "generic": 0}) == (
            "Auto-submit readiness (clean review-mode runs): greenhouse 1/5, lever 1/5, ashby 0/5, workday ready "
            "(no count needed), generic ready (no count needed); iCIMS and unfamiliar sites: review only")
    finally:
        conn.close()
    assert run_problems([FieldResult("a", "Phone", False, None)], True, ["Answer these yourself"]) == [
        "not filled: Phone", "a CAPTCHA or verification step appeared", "Answer these yourself"]


# --------------------------------------------------------------------------- the whole fill, on the stand-in form


def start(repo: Path, clean_runs: int) -> tuple[Paths, str, int]:
    import importlib.util

    spec = importlib.util.spec_from_file_location("stand_in", Path(__file__).with_name("test_fill.py"))
    stand_in = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(stand_in)  # type: ignore[union-attr]
    MINI_QUESTIONS, SEATTLE, mini_plan = stand_in.MINI_QUESTIONS, stand_in.SEATTLE, stand_in.mini_plan

    (repo / "data" / "profile.yaml").write_text(SEATTLE, encoding="utf-8")
    import re as _re

    config = repo / "config.yaml"  # the spec's threshold, whatever the local config says
    config.write_text(_re.sub(r"(?m)^auto_submit_min_clean_runs:.*$", "auto_submit_min_clean_runs: 5",
                              config.read_text(encoding="utf-8")), encoding="utf-8")
    paths = Paths(repo)
    cfg = load_config(paths)
    run_id = "20261115-100000-acme-swe-intern"
    folder = paths.runs / run_id
    folder.mkdir(parents=True)
    pdf = paths.resumes / run_id / "AlexExample_Resume.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-1.4 test")
    job = Job(url="https://job-boards.greenhouse.io/acme/jobs/1", ats="greenhouse", company="Acme",
              role_title="Software Engineer Intern", description_text="x", source="greenhouse_api", fetched_at="now",
              questions=MINI_QUESTIONS, apply_url=f"file://{(FIXTURES / 'greenhouse_mini_form.html').resolve()}")
    write_json(folder / "job.json", job.model_dump(mode="json"))
    write_json(folder / "answers_plan.json", mini_plan().model_dump(mode="json"))
    write_json(folder / "eligibility.json", {"flags": [{"level": "note", "message": "Graduation date: May 2027."}],
                                             "duplicates": []})
    conn = open_db(paths, cfg)
    app_id = tracker_repo.insert(conn, company="Acme", role_title="Software Engineer Intern", job_url=job.url,
                                 run_id=run_id, resume_path=f"resumes/{run_id}/AlexExample_Resume.pdf")
    for n in range(clean_runs):
        record_fill_run(conn, f"earlier-{n}", "greenhouse", "review", "applied", [])
    conn.commit()
    conn.close()
    state = RunState(run_id=run_id, created_at="now", command="apply", url=job.url, application_id=app_id,
                     options={"run": {"projects_per_resume": 5, "bullets_per_item": 2, "grad_date": "May 2027"},
                              "result": {"pdf": f"resumes/{run_id}/AlexExample_Resume.pdf"}, "submit_mode": "auto"})
    set_step(state, "answers", "done")
    save_state(paths, state)
    return paths, run_id, app_id


def test_auto_mode_submits_once_when_every_condition_holds(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    paths, run_id, app_id = start(repo, clean_runs=5)
    outcome = fill_run(paths, load_config(paths), run_id, headless=True, wait_minutes=0.5, poll_seconds=0.3)
    printed = capsys.readouterr().out
    assert outcome.status == "applied", outcome.message
    assert "Clicking Submit once" in printed and "helper clicked Submit once" in printed
    conn = open_db(paths, load_config(paths))
    try:
        assert tracker_repo.get(conn, app_id)["status"] == "applied"
        rows = conn.execute("SELECT mode, outcome, clean FROM fill_runs WHERE run_id = ?", (run_id,)).fetchall()
        assert [tuple(r) for r in rows] == [("auto", "applied", 1)]
    finally:
        conn.close()
    saved = json.loads((paths.runs / run_id / "state.json").read_text(encoding="utf-8"))
    assert saved["options"]["helper_clicked_submit"]  # kept, so no refill of this run clicks Submit (rule 10)


def test_a_refill_never_clicks_submit_again(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Formlabs (2026-11-20): helper clicked Submit and Greenhouse held it for an emailed code; a refill with every
    # condition still holding would have clicked Submit a second time (rule 10)
    paths, run_id, app_id = start(repo, clean_runs=5)
    state = load_state(paths, run_id)
    state.options["helper_clicked_submit"] = "2026-11-19T22:41:00"
    save_state(paths, state)
    outcome = fill_run(paths, load_config(paths), run_id, headless=True, wait_minutes=0.05, poll_seconds=0.2)
    printed = capsys.readouterr().out
    assert "never clicks it again (rule 10)" in printed and "Clicking Submit once" not in printed
    assert outcome.status == "filled"  # filled, and nobody clicked Submit


def test_vatsal_s_word_sends_a_held_run_once(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Vatsal, 2026-12-07: "submit these. if session timed out, open again and submit again. auto submit" (Smartsheet
    # held for a won't-sponsor note; CodeRabbit's first click came mid-upload and sent nothing)
    paths, run_id, app_id = start(repo, clean_runs=2)
    write_json(paths.runs / run_id / "eligibility.json",
               {"flags": [{"level": "warning", "message": "It won't sponsor visas."}], "duplicates": []})
    state = load_state(paths, run_id)
    state.options["helper_clicked_submit"] = "2026-12-07T13:32:31-08:00"
    save_state(paths, state)
    outcome = fill_run(paths, load_config(paths), run_id, headless=True, wait_minutes=0.5, poll_seconds=0.3,
                       vatsal_submit=True)
    printed = capsys.readouterr().out
    assert outcome.status == "applied", outcome.message
    assert "clicks once more (rule 10, at your word)" in printed and "Clicking Submit once" in printed
    assert json.loads((paths.runs / run_id / "state.json").read_text(encoding="utf-8"))["options"]["vatsal_said_submit"]


def test_what_still_stops_a_run_vatsal_said_to_submit() -> None:
    from helper.autosubmit import after_vatsal_said_submit

    held = ["greenhouse has 2 clean review-mode run(s) so far; auto-submit needs 5", "'Why us?' still needs your review",
            "eligibility flags: It won't sponsor visas.", "helper read this form in the window (nothing was planned "
            "before the fill), so you check it and submit"]
    hard = ["a CAPTCHA or verification step appeared", "the form shows errors: School is required",
            "'Reason for leaving' wasn't filled", "helper couldn't find exactly one Submit button",
            "the duplicate check found a matching application"]
    assert after_vatsal_said_submit(held + hard) == hard


def test_auto_mode_falls_back_to_review_and_says_why(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    paths, run_id, app_id = start(repo, clean_runs=2)
    outcome = fill_run(paths, load_config(paths), run_id, headless=True, wait_minutes=0.05, poll_seconds=0.2)
    printed = capsys.readouterr().out
    assert outcome.status == "filled"  # nobody clicked Submit: helper didn't, and the wait ran out
    assert "Auto-submit is off for this run" in printed
    assert "greenhouse has 2 clean review-mode run(s) so far; auto-submit needs 5" in printed
    assert "click Submit yourself" in printed
    conn = open_db(paths, load_config(paths))
    try:
        assert tracker_repo.get(conn, app_id)["status"] == "filled"
        row = conn.execute("SELECT mode, clean FROM fill_runs WHERE run_id = ?", (run_id,)).fetchone()
        assert tuple(row) == ("review", 0)
    finally:
        conn.close()
    saved = json.loads((paths.runs / run_id / "state.json").read_text(encoding="utf-8"))
    assert saved["options"]["submit_mode"] == "auto"


def test_workday_can_submit_with_best_guesses_but_not_with_gaps() -> None:  # Vatsal, 2026-11-16
    guess = answer("disability", kind="confirm", value="No, I do not have a disability")
    ok = gate(ats="workday", clean_runs=0, min_clean_runs=0, best_guesses_ok=True,
              answers=[answer("first_name"), guess], results=[FieldResult("first_name", "First Name", True, "x"),
                                                              FieldResult("disability", "Disability", True, "x")])
    assert blockers(ok) == []
    assert blockers(gate(ats="workday", clean_runs=0, min_clean_runs=0, answers=[guess],
                         results=[FieldResult("disability", "Disability", True, "x")]))  # Greenhouse-style: blocks


def test_company_sites_named_by_their_system_follow_the_company_site_rule() -> None:  # Laborie, Fortinet, 2026-11-16
    from helper.autosubmit import site_kind
    assert site_kind("jobvite") == "generic" and site_kind("rippling") == "generic" and site_kind("generic") == "generic"
    assert site_kind("workday") == "workday" and site_kind("icims") == "icims" and site_kind("taleo") == "taleo"
    assert site_kind("oracle") == "oracle"  # its own adapter since 2026-11-19


def test_a_page_without_its_form_is_reloaded_once(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # TRI, 2026-11-17: Lever answered with "Something went wrong on our end. Please try reloading your browser."
    from helper import apply as ap

    calls: list[str] = []

    class Page:
        def goto(self, url: str, wait_until: str = "") -> None:
            calls.append("goto")

        def reload(self, wait_until: str = "") -> None:
            calls.append("reload")

        def wait_for_load_state(self, *a: object, **k: object) -> None:
            pass

    class Adapter:
        tries = 0

        def find_form(self, page: object) -> object:
            Adapter.tries += 1
            return "form" if Adapter.tries == 2 else None

    monkeypatch.setattr(ap, "_wait_out_captcha", lambda page, wait, poll: False)
    monkeypatch.setattr(ap, "check_beside_form", lambda page: False)
    seen = {"captcha": False}
    assert ap._open_form(Page(), Adapter(), "https://jobs.lever.co/tri/x/apply", 1, 0.1, seen) == "form"
    assert calls == ["goto", "reload"]
    Adapter.tries = -5  # never shows: one reload, then give up
    calls.clear()
    assert ap._open_form(Page(), Adapter(), "https://jobs.lever.co/tri/x/apply", 1, 0.1, seen) is None
    assert calls == ["goto", "reload"]


def test_a_submit_the_site_rejects_is_not_sent(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # TRI, 2026-11-17: Lever answered Submit with "There was an error verifying your application. Please try again."
    from helper import apply as ap

    class Body:
        def __init__(self, text: str) -> None:
            self.text = text

        def inner_text(self, timeout: int = 0) -> str:
            return self.text

    class Page:
        def __init__(self, text: str) -> None:
            self.body = Body(text)

        def locator(self, selector: str) -> Body:
            return self.body

        def is_closed(self) -> bool:
            return False

        def wait_for_timeout(self, ms: float) -> None:
            pass

    class Adapter:
        def is_confirmation(self, page: object, form: object = None) -> bool:
            return False

    monkeypatch.setattr(ap, "captcha_visible", lambda page: False)
    monkeypatch.setattr(ap, "checkbox_captcha", lambda page: False)
    monkeypatch.setattr(ap, "asks_for_emailed_code", lambda page, form=None: False)
    clock = iter(range(0, 10_000, 2))
    monkeypatch.setattr(ap.time, "monotonic", lambda: next(clock))
    rejected = Page("Automated Driving Intern\n✱ There was an error verifying your application. Please try again.")
    assert ap._wait_for_submit(rejected, Adapter(), {"value": True}, 5, 0.01) == "rejected"
    assert ap._submit_rejected(Page("Thanks for applying! We received your application.")) is None
    # Benchling's Ashby, 2026-11-23: the spam check refuses the submit outright
    ashby = Page("We couldn't submit your application\nYour application submission was flagged as possible spam.")
    assert ap._submit_rejected(ashby)
    assert ap._submit_rejected(Page("Submission flagged as potential spam")) is not None
    # Infleqtion's Workable, 2026-12-14: refused outright, and the banner stays up through later clicks
    workable = Page("We couldn't process your request. Please access the application from a different browser and "
                    "try again.\nSummer 2027 Software Engineering Intern")
    assert ap._submit_rejected(workable)
    assert ap._wait_for_submit(workable, Adapter(), {"value": True}, 5, 0.01) == "rejected"
    assert ap._submit_rejected(Page("Try it in a different browser for the best experience.")) is None


def test_page_messages_are_shortened_at_a_word() -> None:
    from helper.apply import _clip

    text = "We couldn't submit your application Your application submission was flagged as possible spam. " * 3
    short = _clip(text)
    assert len(short) <= 163 and short.endswith("...") and not short.endswith(" p...")
    assert short.rsplit(" ", 1)[-1].rstrip(".") in text.split()
    assert _clip("Please make a selection.") == "Please make a selection."


_REFUSING_FORM = """<form>
  <label for="s">State *</label>
  <select required id="s"><option value="">-Select-</option><option>Washington</option></select>
  <button type="button" id="go">Submit Application</button>
</form>
<script>
document.getElementById('go').onclick = () => {
  const s = document.getElementById('s');
  if (!s.value) {
    s.setAttribute('aria-invalid', 'true');
    const note = document.createElement('div');
    note.className = 'fab-FormNote--error';
    note.innerText = 'Please make a selection.';
    s.parentElement.appendChild(note);
  }
};
</script>"""


def test_a_submit_the_form_refuses_is_not_logged_as_sent(monkeypatch: Any) -> None:
    """All Options' BambooHR (2026-11-18): Submit was clicked, the form showed "Please make a selection." under a
    State box that had reset, and helper logged it as submitted_unverified (and put it in Notion). A form still
    showing its Submit button with new field errors sent nothing: say so and keep watching."""
    playwright_api = pytest.importorskip("playwright.sync_api")
    import helper.apply as ap
    from helper.adapters import generic

    said: list[str] = []
    monkeypatch.setattr(ap, "_say", said.append)
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        page = browser.new_page()
        page.set_content(_REFUSING_FORM)
        page.evaluate(generic.SUBMIT_WATCH_JS)
        before = ap.visible_errors(page.main_frame)
        assert before == []
        page.click("#go")  # helper's own click comes before the wait, so the wait gets the errors from before it
        outcome = ap._wait_for_submit(page, generic, {"value": False}, 0.12, 0.25, page.main_frame,
                                      errors_before=before)
        browser.close()
    assert outcome == "timeout"  # never "unverified": nothing was sent, and helper doesn't click Submit again
    assert any("didn't take the submit; nothing was sent" in s and "Please make a selection." in s for s in said)
    assert not any(".." in s for s in said)  # a message ending in "." gets no second one (Serko, 2026-11-24)



# a BambooHR-style form with an "I'm not a robot" box at its foot (Actfore, 2026-12-15); the box is a stand-in frame
# whose address only looks like reCAPTCHA's, so nothing is fetched
_ROBOT_BOX_FORM = """<form>
  <label for="n">First Name *</label><input id="n" value="Mock">
  <iframe src="data:text/html,recaptcha/api2/anchor" style="width:304px;height:78px;border:0"></iframe>
  <div id="note"></div>
  <button type="button" id="go">Submit Application</button>
</form>
<script>
document.getElementById('go').onclick = () => {
  document.getElementById('note').innerText = "Almost there! Please confirm you’re not a robot to continue.";
};
</script>"""


def test_a_submit_held_for_an_i_am_not_a_robot_box_is_not_logged_as_sent(monkeypatch: Any) -> None:
    """Actfore's BambooHR (2026-12-15): helper auto-submitted a form with an "I'm not a robot" box, the form answered
    "Almost there! Please confirm you're not a robot to continue.", and after a minute the run was logged
    submitted_unverified and put in Notion though nothing was sent. The box counts as a CAPTCHA before Submit (so
    auto-submit doesn't click), and a form asking for it after Submit holds the run for Vatsal."""
    playwright_api = pytest.importorskip("playwright.sync_api")
    import helper.apply as ap
    from helper.adapters import generic

    said: list[str] = []
    monkeypatch.setattr(ap, "_say", said.append)
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        page = browser.new_page()
        page.set_content(_ROBOT_BOX_FORM)
        assert ap._robot_check(page) and not ap._robot_refused(page)  # a box alone: no refusal yet
        page.click("#go")
        assert ap._robot_refused(page)
        outcome = ap._wait_for_submit(page, generic, {"value": True}, 0.12, 0.25, page.main_frame)
        page.set_content("<form><button>Submit Application</button></form>")
        assert not ap._robot_check(page)
        browser.close()
    assert outcome == "timeout"  # never "unverified": the form held the submit for the box
    assert any("CAPTCHA" in s for s in said)
    assert ap._ROBOT_PROMPT_RE.search("Please verify you are human")
    assert not ap._ROBOT_PROMPT_RE.search("Thanks for applying! We received your application.")

_ASHBY_REFUSAL = """<form>
  <div class="_box_1x2y" id="box" style="display:none"><p>Your form needs corrections</p>
    <ul><li>Missing entry for required field: A U.S. person is a citizen ...</li></ul></div>
  <button type="button" class="ashby-application-form-submit-button">Submit Application</button>
</form>
<script>
document.querySelector('button').onclick = () => { document.getElementById('box').style.display = 'block'; };
</script>"""


def test_an_ashby_form_that_needs_corrections_is_not_logged_as_sent(monkeypatch: Any) -> None:
    """Snowflake (2026-11-19): after Vatsal's Submit, Ashby's box said "Your form needs corrections. Missing entry for
    required field: ...", and helper logged submitted_unverified and added a Notion row. Its POST went out, but the
    form is still there with its Submit button and that box: nothing was sent."""
    playwright_api = pytest.importorskip("playwright.sync_api")
    import helper.apply as ap
    from helper.adapters import ashby

    said: list[str] = []
    monkeypatch.setattr(ap, "_say", said.append)
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        page = browser.new_page()
        page.set_content(_ASHBY_REFUSAL)
        before = ap.visible_errors(page.main_frame)
        assert before == []
        page.click("button")
        outcome = ap._wait_for_submit(page, ashby, {"value": True}, 0.12, 0.25, page.main_frame, errors_before=before)
        browser.close()
    assert outcome == "timeout"  # never "unverified"
    assert any("didn't take the submit; nothing was sent" in s and "Your form needs corrections" in s for s in said)


def test_a_half_filled_school_entry_blocks_auto_submit() -> None:
    # Lucid (2026-11-19): the second school's Discipline found no match, the entry's boxes are required once it is
    # there, and auto-submit clicked anyway, so the form stopped the submit
    answers = [answer("first_name")]
    results = [FieldResult("first_name", "First Name", True, "x"),
               FieldResult("education-1", "Education 2: Bachelor of Engineering, University of Mumbai", False,
                           "Oct. 2021 to May 2025", "discipline: no option matches 'Computer Engineering'")]
    reasons = blockers(gate(answers=answers, results=results))
    assert any("Education 2: Bachelor of Engineering" in r and "wasn't filled completely" in r for r in reasons)


_STEP_FORM = """<form id="f"><h3>Page 1 of 2 - Basic Information</h3>
  <label for="e">Email *</label><input id="e" name="email" required>
  <button type="button" id="next">NEXT</button>
</form>
<script>
const page2 = '<h3>Page 2 of 2</h3><label for="c">City *</label><input id="c" name="city" required>'
  + '<button type="submit">Submit</button>';
document.getElementById('next').onclick = () => {
  if (location.hash === '#popup') {
    const w = window.open('', '_blank');
    w.document.write('<form>' + page2 + '</form>');
  } else {
    document.getElementById('f').innerHTML = page2;
  }
};
</script>"""


@pytest.mark.parametrize("where", ["same", "popup"])
def test_a_company_form_s_next_pages_are_followed_and_filled(monkeypatch: Any, tmp_path: Path, where: str) -> None:
    """Veeva (2026-11-23): "Page 1 of 3" with NEXT. helper filled page 1, never followed Next, and the next page opened
    in a window it didn't watch. Now it clicks Next, follows the page (or the new window) and fills the next page."""
    playwright_api = pytest.importorskip("playwright.sync_api")
    import helper.apply as ap
    from helper.adapters import generic
    from helper.answers import AnswerPlan, PlannedAnswer

    def planned(questions: list[Any], ctx: Any) -> Any:
        values = {"Email": "alex@example.com", "City": "Seattle"}
        return AnswerPlan(answers=[PlannedAnswer(field=q.field_name, label=q.label, type=q.type, required=q.required,
                                                 kind="auto", value=values.get(q.label.rstrip(" *"), "x"))
                                   for q in questions])

    said: list[str] = []
    monkeypatch.setattr(ap, "_say", said.append)
    monkeypatch.setattr(ap, "_context", lambda *a, **k: SimpleNamespace(approved=None))
    monkeypatch.setattr(ap, "_approved", lambda paths: None)
    monkeypatch.setattr(ap, "plan_answers", planned)
    monkeypatch.setattr(ap, "_ask_claude_midfill", lambda *a, **k: None)
    monkeypatch.setattr(ap, "run_dir", lambda paths, run_id: tmp_path)
    cfg = SimpleNamespace(drafts_need_review=False, human_pause_seconds=[0, 0])
    monkeypatch.setattr(ap, "make_pause", lambda cfg: (lambda: None))
    profile = SimpleNamespace(tier1=SimpleNamespace(address=SimpleNamespace(country=None, city=None)))
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        context = browser.new_context()
        page = context.new_page()
        page.goto("about:blank#" + where)
        page.set_content(_STEP_FORM)
        page.evaluate(f"() => {{ location.hash = '{where}' }}")
        form = page.main_frame
        plan = planned(generic.discover(form), None)
        results = generic.fill_form(form, plan.answers, tmp_path / "r.pdf", country=None, city=None,
                                    pause=lambda: None)
        assert generic.next_button(form) is not None and not generic.submit_buttons(form)
        state = SimpleNamespace(run_id="r1")
        page2, form2, results = ap._more_pages(SimpleNamespace(), cfg, state, SimpleNamespace(), context, page, form,
                                               generic, plan, results, tmp_path / "r.pdf", profile, 0.05, 0.1)
        city = form2.locator("input[name=city]").input_value()
        finals = len(generic.submit_buttons(form2))
        browser.close()
    assert city == "Seattle" and finals == 1, said
    assert (page2 is not page) == (where == "popup")
    assert [a.label.rstrip(" *") for a in plan.answers] == ["Email", "City"]
    assert any("Next page: filling 1 question(s)" in s for s in said), said


def test_a_second_window_of_a_form_with_pages_can_submit(monkeypatch: Any, tmp_path: Path) -> None:
    """Advantive's Hirebridge form (2027-01-01): a run's second window already held every answer. Its last page's boxes
    weren't on page 1, were filled on the last page, and still counted as empty, so the finished form waited for him."""
    playwright_api = pytest.importorskip("playwright.sync_api")
    import helper.apply as ap
    from helper.adapters import generic
    from helper.answers import AnswerPlan, PlannedAnswer

    def planned(questions: list[Any], ctx: Any) -> Any:
        values = {"Email": "alex@example.com", "City": "Seattle"}
        return AnswerPlan(answers=[PlannedAnswer(field=q.field_name, label=q.label, type=q.type, required=q.required,
                                                 kind="auto", value=values.get(q.label.rstrip(" *"), "x"))
                                   for q in questions])

    said: list[str] = []
    monkeypatch.setattr(ap, "_say", said.append)
    monkeypatch.setattr(ap, "_context", lambda *a, **k: SimpleNamespace(approved=None))
    monkeypatch.setattr(ap, "_approved", lambda paths: None)
    monkeypatch.setattr(ap, "plan_answers", planned)
    monkeypatch.setattr(ap, "_ask_claude_midfill", lambda *a, **k: None)
    monkeypatch.setattr(ap, "run_dir", lambda paths, run_id: tmp_path)
    monkeypatch.setattr(ap, "make_pause", lambda cfg: (lambda: None))
    monkeypatch.setattr(ap, "_robot_check", lambda page: False)
    cfg = SimpleNamespace(drafts_need_review=False, human_pause_seconds=[0, 0])
    profile = SimpleNamespace(tier1=SimpleNamespace(address=SimpleNamespace(country=None, city=None)))
    job, state = SimpleNamespace(ats="generic"), SimpleNamespace(run_id="r1")
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        context = browser.new_context()
        plan = AnswerPlan(answers=[])
        checks = []
        for window in range(2):  # the second starts with what the first planned, as a refill does
            page = context.new_page()
            page.set_content(_STEP_FORM)
            form = page.main_frame
            if window == 0:
                plan = planned(generic.discover(form), None)
            results = generic.fill_form(form, plan.answers, tmp_path / "r.pdf", country=None, city=None,
                                        pause=lambda: None)
            page, form, results = ap._more_pages(SimpleNamespace(), cfg, state, job, context, page, form, generic, plan,
                                                 results, tmp_path / "r.pdf", profile, 0.05, 0.1)
            checks.append((ap._auto_blockers(SimpleNamespace(), cfg, tmp_path, job, plan, results, page, form, generic,
                                             {"captcha": False}), [r for r in results if not r.ok],
                           ap._fill_summary(results, [], 1), ap.run_problems(ap._settled(results), False)))
        # a box the last page still shows empty holds it, whatever an earlier window planned
        form.locator("input[name=city]").fill("")
        emptied = ap._auto_blockers(SimpleNamespace(), cfg, tmp_path, job, plan, results, page, form, generic,
                                    {"captcha": False})
        browser.close()
    assert [a.label.rstrip(" *") for a in plan.answers] == ["Email", "City"]  # never kept twice
    (first, _, _, _), (second, missed, summary, problems) = checks
    assert first == [] and second == [], (first, second)
    assert [r.label.rstrip(" *") for r in missed] == ["City"]  # looked for on page 1, where it isn't
    assert "Filled 2 of 2 field(s)." in summary and "other pages" not in summary and problems == []
    assert any("City" in r for r in emptied), emptied


_THREE_STEP_FORM = """<form id="f"><h3>Page 1 of 3</h3>
  <label for="e">Email *</label><input id="e" name="email" required>
  <button type="button" id="next">NEXT</button>
</form>
<script>
const pages = [
  '<h3>Page 2 of 3</h3><label for="g">Gender *</label><input id="g" name="gender" required>'
    + '<button type="button" id="next">NEXT</button>',
  '<h3>Page 3 of 3</h3><label for="c">City *</label><input id="c" name="city" required>'
    + '<button type="submit">Submit</button>'];
let step = 0;
document.getElementById('f').addEventListener('click', e => {
  if (e.target.id === 'next') { document.getElementById('f').innerHTML = pages[step++]; }
});
</script>"""


def test_a_page_vatsal_went_past_while_claude_was_asked_is_read_again(monkeypatch: Any, tmp_path: Path) -> None:
    """BioMarin (2026-12-10): on Jobvite's EEO page helper waited for Claude, Vatsal went on in the window, and helper
    then filled that page's answers into the next page: seven "field not found". Now it reads the page in front."""
    playwright_api = pytest.importorskip("playwright.sync_api")
    import helper.apply as ap
    from helper.adapters import generic
    from helper.answers import AnswerPlan, PlannedAnswer

    def planned(questions: list[Any], ctx: Any) -> Any:
        values = {"Email": "alex@example.com", "City": "Seattle", "Gender": "x"}
        return AnswerPlan(answers=[PlannedAnswer(field=q.field_name, label=q.label, type=q.type, required=q.required,
                                                 kind="auto", value=values.get(q.label.rstrip(" *"), "x"))
                                   for q in questions])

    moved: list[bool] = []

    def midfill(paths: Any, state: Any, job: Any, current: list[Any], moved_on: Any, *rest: Any) -> None:
        if any(a.label.startswith("Gender") for a in current):
            page.click("#next")  # he answered it himself and went on
            moved.append(moved_on())

    said: list[str] = []
    monkeypatch.setattr(ap, "_say", said.append)
    monkeypatch.setattr(ap, "_context", lambda *a, **k: SimpleNamespace(approved=None))
    monkeypatch.setattr(ap, "_approved", lambda paths: None)
    monkeypatch.setattr(ap, "plan_answers", planned)
    monkeypatch.setattr(ap, "_ask_claude_midfill", midfill)
    monkeypatch.setattr(ap, "run_dir", lambda paths, run_id: tmp_path)
    cfg = SimpleNamespace(drafts_need_review=False, human_pause_seconds=[0, 0])
    monkeypatch.setattr(ap, "make_pause", lambda cfg: (lambda: None))
    profile = SimpleNamespace(tier1=SimpleNamespace(address=SimpleNamespace(country=None, city=None)))
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        context = browser.new_context()
        page = context.new_page()
        page.set_content(_THREE_STEP_FORM)
        form = page.main_frame
        plan = planned(generic.discover(form), None)
        results = generic.fill_form(form, plan.answers, tmp_path / "r.pdf", country=None, city=None,
                                    pause=lambda: None)
        _, form3, results = ap._more_pages(SimpleNamespace(), cfg, SimpleNamespace(run_id="r1"), SimpleNamespace(),
                                           context, page, form, generic, plan, results, tmp_path / "r.pdf", profile,
                                           0.05, 0.1)
        city = form3.locator("input[name=city]").input_value()
        browser.close()
    assert moved == [True]
    assert city == "Seattle", said
    assert not [r for r in results if not r.ok], [(r.label, r.detail) for r in results]
    assert [a.label.rstrip(" *") for a in plan.answers] == ["Email", "City"]


_LATE_STEP_FORM = """<form id="f"><label for="e">Email *</label><input id="e" name="email" required>
  <button type="button" id="next">NEXT</button></form>
<script>
document.getElementById('next').onclick = () => {
  const f = document.getElementById('f');
  location.hash = 'step2';
  f.innerHTML = '<label for="p">Phone *</label><input id="p" name="phone" required>';
  setTimeout(() => {
    f.insertAdjacentHTML('beforeend', '<fieldset><legend>Are you on a student visa? *</legend>'
      + '<label><input type="radio" name="visa" value="Yes" required> Yes</label>'
      + '<label><input type="radio" name="visa" value="No"> No</label></fieldset>'
      + '<div id="follow"></div><button type="submit">Submit</button>');
    f.querySelectorAll('input[name=visa]').forEach(r => r.addEventListener('change', () => {
      document.getElementById('follow').innerHTML =
        '<label for="w">If no, which describes you? *</label><input id="w" name="which" required>';
    }));
  }, 1200);
};
</script>"""


def test_a_next_page_s_late_questions_and_follow_ups_are_filled(monkeypatch: Any, tmp_path: Path) -> None:
    """Disney (2026-12-22): its last page drew its questions a moment after the page changed, and helper filled none
    of them; on the other form a follow-up an answer drew below it ("If no, please select...") stayed empty."""
    playwright_api = pytest.importorskip("playwright.sync_api")
    import helper.apply as ap
    from helper.adapters import generic
    from helper.answers import AnswerPlan, PlannedAnswer

    values = {"Email": "alex@example.com", "Phone": "5550100", "Are you on a student visa?": "Yes",
              "If no, which describes you?": "Currently enrolled"}

    def planned(questions: list[Any], ctx: Any) -> Any:
        return AnswerPlan(answers=[PlannedAnswer(field=q.field_name, label=q.label, type=q.type, required=q.required,
                                                 options=q.options, kind="auto",
                                                 value=values.get(q.label.rstrip(" *"), "x"))
                                   for q in questions])

    said: list[str] = []
    monkeypatch.setattr(ap, "_say", said.append)
    monkeypatch.setattr(ap, "_context", lambda *a, **k: SimpleNamespace(approved=None))
    monkeypatch.setattr(ap, "_approved", lambda paths: None)
    monkeypatch.setattr(ap, "plan_answers", planned)
    monkeypatch.setattr(ap, "_ask_claude_midfill", lambda *a, **k: None)
    monkeypatch.setattr(ap, "run_dir", lambda paths, run_id: tmp_path)
    cfg = SimpleNamespace(drafts_need_review=False, human_pause_seconds=[0, 0])
    monkeypatch.setattr(ap, "make_pause", lambda cfg: (lambda: None))
    profile = SimpleNamespace(tier1=SimpleNamespace(address=SimpleNamespace(country=None, city=None)))
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        context = browser.new_context()
        page = context.new_page()
        page.set_content(_LATE_STEP_FORM)
        form = page.main_frame
        plan = planned(generic.discover(form), None)
        results = generic.fill_form(form, plan.answers, tmp_path / "r.pdf", country=None, city=None,
                                    pause=lambda: None)
        _, form2, results = ap._more_pages(SimpleNamespace(), cfg, SimpleNamespace(run_id="r1"),
                                           SimpleNamespace(ats="generic"), context, page, form, generic, plan,
                                           results, tmp_path / "r.pdf", profile, 0.05, 0.1)
        phone = form2.locator("input[name=phone]").input_value()
        visa = form2.locator("input[name=visa][value=Yes]").is_checked()
        which = form2.locator("input[name=which]").input_value()
        browser.close()
    assert (phone, visa, which) == ("5550100", True, "Currently enrolled"), (said, [(r.label, r.detail) for r in results])
    assert any("1 more question(s) appeared on this page" in s for s in said), said


_PREFILLED_STEP_FORM = """<form id="f"><label for="c">Country / Region of citizenship *</label>
  <select id="c" name="country" required><option value="">Select</option><option value="X" selected>Freedonia</option>
  </select><button type="button" id="next">NEXT</button></form>
<script>
document.getElementById('next').onclick = () => {
  document.getElementById('f').innerHTML = '<label for="t">City *</label><input id="t" name="city" required>'
    + '<button type="submit">Submit</button>';
};
</script>"""


def test_a_box_the_page_already_shows_filled_doesn_t_wait_for_vatsal(monkeypatch: Any, tmp_path: Path) -> None:
    """Siemens (2026-12-25): the citizenship box came filled from his account, but its list read only "Searching…",
    so no answer was planned and helper waited for him to answer a box that already showed his answer."""
    playwright_api = pytest.importorskip("playwright.sync_api")
    import helper.apply as ap
    from helper.adapters import generic
    from helper.answers import AnswerPlan, PlannedAnswer

    def planned(questions: list[Any], ctx: Any) -> Any:
        return AnswerPlan(answers=[PlannedAnswer(field=q.field_name, label=q.label, type=q.type, required=q.required,
                                                 kind="auto" if q.label.startswith("City") else "unknown",
                                                 value="Seattle" if q.label.startswith("City") else None)
                                   for q in questions])

    said: list[str] = []
    monkeypatch.setattr(ap, "_say", said.append)
    monkeypatch.setattr(ap, "_context", lambda *a, **k: SimpleNamespace(approved=None))
    monkeypatch.setattr(ap, "_approved", lambda paths: None)
    monkeypatch.setattr(ap, "plan_answers", planned)
    monkeypatch.setattr(ap, "_ask_claude_midfill", lambda *a, **k: None)
    monkeypatch.setattr(ap, "run_dir", lambda paths, run_id: tmp_path)
    cfg = SimpleNamespace(drafts_need_review=False, human_pause_seconds=[0, 0])
    monkeypatch.setattr(ap, "make_pause", lambda cfg: (lambda: None))
    profile = SimpleNamespace(tier1=SimpleNamespace(address=SimpleNamespace(country=None, city=None)))
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        context = browser.new_context()
        page = context.new_page()
        page.set_content(_PREFILLED_STEP_FORM)
        form = page.main_frame
        plan = planned(generic.discover(form), None)
        results: list[Any] = []
        _, form2, results = ap._more_pages(SimpleNamespace(), cfg, SimpleNamespace(run_id="r1"),
                                           SimpleNamespace(ats="generic"), context, page, form, generic, plan,
                                           results, tmp_path / "r.pdf", profile, 0.05, 0.1)
        city = form2.locator("input[name=city]").input_value()
        browser.close()
    assert city == "Seattle", said
    assert not any("Answer these yourself" in s for s in said), said


_REFERENCE_STEP_FORM = """<form id="f"><label for="c">City *</label><input id="c" name="city" required>
  <button type="button" id="next">Next Step</button></form>
<script>
const row = (id, label, req) => `<div class="form-group"><label for="${id}">${label}${req ? '<em> (required)</em>' : ''}`
  + `</label><input type="text" id="${id}"></div>`;
document.getElementById('next').onclick = () => {
  document.getElementById('f').innerHTML = '<div>References</div>' + row('references.name.0', 'Name', 1)
    + row('references.email.0', 'Email Address', 1) + row('references.phone.0', 'Phone Number', 0)
    + '<button type="button" id="next2">Next Step</button>';
  // he fills the reference and clicks Next a moment after helper asks him to
  window.he_fills_it = () => setTimeout(() => { document.getElementById('references.name.0').value = 'Ada Example';
    document.getElementById('references.email.0').value = 'ada@example.com';
    window.before = [...document.querySelectorAll('input')].map(i => i.value);
    document.getElementById('f').innerHTML = '<label for="t">Team *</label><input id="t" name="team" required>'
      + '<button type="submit">Submit</button>'; }, 300);
};
</script>"""


def test_a_reference_is_left_to_vatsal(monkeypatch: Any, tmp_path: Path) -> None:  # PURIS's Paylocity form, 2027-01-01
    """Its references page asks for a name, an email and a phone: helper put his own there, in review mode."""
    playwright_api = pytest.importorskip("playwright.sync_api")
    import helper.apply as ap
    from helper.adapters import generic
    from helper.answers import AnswerContext
    from helper.config import load_yaml
    from helper.models import Config, Profile

    own = Profile.model_validate(load_yaml(Path(__file__).parent / "fixtures" / "profile_sample.yaml"))

    def ctx() -> Any:
        return AnswerContext(profile=own, cfg=Config(), job=Job(company="Mockco", role_title="Intern", source="test",
                                                                description_text="", fetched_at="now"),
                             grad_date="May 2027", employment="internship")

    asked: list[str] = []
    said: list[str] = []

    def say(line: str) -> None:
        said.append(line)
        if "Answer these yourself" in line:  # not on a clock of its own: a busy Mac reached this after 1.5 seconds
            page.evaluate("() => window.he_fills_it()")

    monkeypatch.setattr(ap, "_say", say)
    monkeypatch.setattr(ap, "_context", lambda *a, **k: ctx())
    monkeypatch.setattr(ap, "_approved", lambda paths: ctx().approved)
    monkeypatch.setattr(ap, "_ask_claude_midfill", lambda paths, state, job, current, *a, **k: asked.extend(
        x.field for x in current if x.kind in ("unknown", "free_text", "confirm")))
    monkeypatch.setattr(ap, "run_dir", lambda paths, run_id: tmp_path)
    monkeypatch.setattr(ap, "make_pause", lambda cfg: (lambda: None))
    cfg = SimpleNamespace(drafts_need_review=False, human_pause_seconds=[0, 0])
    profile = SimpleNamespace(tier1=SimpleNamespace(address=SimpleNamespace(country=None, city="Seattle")))
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        page = browser.new_context().new_page()
        page.set_content(_REFERENCE_STEP_FORM)
        form = page.main_frame
        plan = ap.plan_answers(generic.discover(form), ctx())
        results = generic.fill_form(form, plan.answers, tmp_path / "r.pdf", country=None, city="Seattle",
                                    pause=lambda: None)
        page.evaluate("() => { window.fields = () => [...document.querySelectorAll('input')].map(i => i.value); }")
        _, _, results = ap._more_pages(SimpleNamespace(), cfg, SimpleNamespace(run_id="r1"), SimpleNamespace(ats="generic"),
                                       page.context, page, form, generic, plan, results, tmp_path / "r.pdf", profile,
                                       0.2, 0.1)
        typed = page.evaluate("() => window.before")
        browser.close()
    assert typed == ["Ada Example", "ada@example.com", ""]  # nothing of his own in the optional phone either
    ask = next(s for s in said if "Answer these yourself" in s)
    assert "- Reference: Name\n  - Reference: Email Address" in ask and "Phone" not in ask
    assert not [f for f in asked if "references" in f]


def test_a_captcha_after_submit_holds_the_unverified_clock(monkeypatch: Any) -> None:  # Veeva, 2026-11-23
    # helper clicked Submit, a CAPTCHA appeared, Vatsal solved it after a few minutes and the thank-you page showed;
    # helper had given up after 60 seconds and logged submitted_unverified
    from helper import apply as ap

    calls = {"captcha": 0, "confirm": 0}

    def captcha(page: object) -> bool:
        calls["captcha"] += 1
        return calls["captcha"] <= 40  # about 200 simulated seconds of CAPTCHA

    class Page:
        def is_closed(self) -> bool:
            return False

        def wait_for_timeout(self, ms: float) -> None:
            pass

        def locator(self, selector: str) -> Any:
            return SimpleNamespace(inner_text=lambda timeout=0: "")

    class Adapter:
        def is_confirmation(self, page: object, form: object = None) -> bool:
            calls["confirm"] += 1
            return calls["captcha"] > 41  # the thank-you page right after the CAPTCHA

    monkeypatch.setattr(ap, "captcha_visible", captcha)
    monkeypatch.setattr(ap, "checkbox_captcha", lambda page: False)
    monkeypatch.setattr(ap, "asks_for_emailed_code", lambda page, form=None: False)
    monkeypatch.setattr(ap, "_say", lambda text: None)
    clock = iter(range(0, 100_000, 5))
    monkeypatch.setattr(ap.time, "monotonic", lambda: next(clock))
    assert ap._wait_for_submit(Page(), Adapter(), {"value": True}, 60, 0.01) == "confirmed"


@pytest.mark.parametrize("answer, outcome", [("", "timeout"), ("03AFcWeA-solved-token", "unverified")])
def test_a_captcha_that_ran_out_unsolved_held_the_submit(monkeypatch: Any, answer: str, outcome: str) -> None:
    # Port Authority's Jobvite form, 2026-12-16: reCAPTCHA's picture check came up after helper's click, ran out
    # unsolved and hid, Send Application stayed on the page, and the run was logged submitted_unverified and put in
    # Notion though nothing was sent. Its answer box stays empty, so the submit was held; a solved check fills it
    from helper import apply as ap

    calls = {"captcha": 0}

    def captcha(page: object) -> bool:
        calls["captcha"] += 1
        return calls["captcha"] <= 12  # the check shows for a while, then runs out

    class Frame:
        def eval_on_selector_all(self, selector: str, script: str) -> list[str]:
            assert "g-recaptcha-response" in selector
            return [answer]

    class Page:
        frames = [Frame()]

        def is_closed(self) -> bool:
            return False

        def wait_for_timeout(self, ms: float) -> None:
            pass

        def locator(self, selector: str) -> Any:
            return SimpleNamespace(inner_text=lambda timeout=0: "")

    class Adapter:
        def is_confirmation(self, page: object, form: object = None) -> bool:
            return False

    monkeypatch.setattr(ap, "captcha_visible", captcha)
    monkeypatch.setattr(ap, "checkbox_captcha", lambda page: False)
    monkeypatch.setattr(ap, "asks_for_emailed_code", lambda page, form=None: False)
    monkeypatch.setattr(ap, "_say", lambda text: None)
    clock = iter(range(0, 100_000, 5))
    monkeypatch.setattr(ap.time, "monotonic", lambda: next(clock))
    assert ap._wait_for_submit(Page(), Adapter(), {"value": True}, 10, 0.01) == outcome


def test_the_request_counted_as_a_submit_is_logged(tmp_path: Path) -> None:  # Illumio, 2026-11-23
    from helper import apply as ap
    from helper.adapters import ashby

    seen = {"value": False}
    watch = ap._submit_watcher(ashby, seen, tmp_path)
    watch(SimpleNamespace(url="https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobBoardWithTeams", method="POST"))
    assert not seen["value"] and not (tmp_path / "submit_requests.log").exists()
    url = "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiSubmitSingleApplicationFormAction"
    watch(SimpleNamespace(url=url, method="POST"))
    assert seen["value"] and url in (tmp_path / "submit_requests.log").read_text(encoding="utf-8")


def test_a_drafted_application_says_nothing_about_a_workday_account(repo: Path) -> None:
    # S&T Bank and CareSource (2026-11-30): two drafted runs on one site each took the other as proof of an account,
    # signed in first to an account that didn't exist, and stopped at the sign-in
    from helper.apply import _has_workday_account

    paths = Paths(repo)
    cfg = load_config(paths)
    site = "https://mockco.wd1.myworkdayjobs.com/mockco/job/Remote/"  # never a site with a real account
    conn = open_db(paths, cfg)
    try:
        other = tracker_repo.insert(conn, company="Mockco", role_title="Data Monitoring", job_url=site + "Data_R14607")
        mine = tracker_repo.insert(conn, company="Mockco", role_title="Software Engineer", job_url=site + "SWE_R14137")
        conn.commit()
    finally:
        conn.close()
    job = SimpleNamespace(url=site + "SWE_R14137", apply_url=None)
    state = SimpleNamespace(application_id=mine)
    assert not _has_workday_account(paths, cfg, state, job)  # the other one is only drafted
    conn = open_db(paths, cfg)
    try:
        conn.execute("UPDATE applications SET status = 'applied' WHERE id = ?", (other,))
        conn.commit()
    finally:
        conn.close()
    assert _has_workday_account(paths, cfg, state, job)  # an application sent there means the account exists


def test_workday_holds_a_review_page_without_the_resume() -> None:  # Caterpillar, 2026-12-09: sent with no resume
    from helper.apply import resume_missing

    failed = FieldResult("workday:resume", "Resume/CV", False, "VatsalPatel_Resume.pdf", "the upload didn't finish")
    other = FieldResult("workday:q1", "Transcript", True, "Transcript.pdf", "")
    assert "isn't on the Review page" in (resume_missing([failed, other], "Resume/CV\nNo Response\nWebsites") or "")
    # a slow upload that finished shows the file on Review (M&T, S&T, Proofpoint, RTX): it still goes
    assert resume_missing([failed], "Resume/CV\nVatsalPatel_Resume.pdf\n165.69 KB") is None
    ok = FieldResult("workday:resume", "Resume/CV", True, "VatsalPatel_Resume.pdf", "")
    assert resume_missing([ok, other], "Resume/CV\nNo Response") is None


def test_an_unanswered_question_from_an_earlier_page_doesn_t_hold_the_last_one(monkeypatch: Any, tmp_path: Path) -> None:
    """Siemens (2026-12-25): the citizenship box on the first page came filled from his account but was planned as
    unanswered; the site took Next on that page, yet helper held the finished last page for him."""
    playwright_api = pytest.importorskip("playwright.sync_api")
    import helper.apply as ap
    from helper.adapters import generic
    from helper.answers import AnswerPlan, PlannedAnswer

    first = PlannedAnswer(field="generic:field-7", label="Country / Region of citizenship * Freedonia", type="select",
                          required=True, kind="unknown", value=None)
    city = PlannedAnswer(field="generic:city", label="City *", type="text", required=True, kind="auto", value="Seattle")
    monkeypatch.setattr(ap, "_robot_check", lambda page: False)
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        page = browser.new_page()
        page.set_content("<form><label for=c>City *</label><input id=c name=city required value=Seattle>"
                         "<button type=submit>Submit</button></form>")
        form = page.main_frame
        results = [SimpleNamespace(field="generic:city", label="City *", ok=True, value="Seattle")]
        job = SimpleNamespace(ats="generic")
        later = ap._auto_blockers(SimpleNamespace(), SimpleNamespace(), tmp_path, job, AnswerPlan(answers=[first, city]),
                                  results, page, form, generic, {"captcha": False})
        # the same question on the page in front still holds it
        page.set_content("<form><label for=k>Country / Region of citizenship * Freedonia</label><select id=k required>"
                         "<option value=''>Select</option></select><label for=c>City *</label><input id=c name=city "
                         "required value=Seattle><button type=submit>Submit</button></form>")
        here = ap._auto_blockers(SimpleNamespace(), SimpleNamespace(), tmp_path, job,
                                 AnswerPlan(answers=[first, city]), results, page, page.main_frame, generic,
                                 {"captcha": False})
        browser.close()
    assert later == [], later
    assert any("citizenship" in r for r in here), here


def test_an_earlier_steps_field_not_found_on_the_last_step_doesnt_hold_it(monkeypatch: Any, tmp_path: Path) -> None:
    """Chartway's Cornerstone (2026-12-25): step 8 of 8 holds no boxes, only Submit; the earlier steps' Phone and
    Degree came back "field not found on the page" there and held the finished application for him."""
    playwright_api = pytest.importorskip("playwright.sync_api")
    import helper.apply as ap
    from helper.adapters import generic
    from helper.answers import AnswerPlan, PlannedAnswer

    phone = PlannedAnswer(field="generic:field-3", label="Phone", type="text", required=True, kind="auto",
                          value="555-0100")
    monkeypatch.setattr(ap, "_robot_check", lambda page: False)
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        page = browser.new_page()
        page.set_content("<form><h3>Submit Application</h3><p>Review and send.</p>"
                         "<label for=n>Note</label><input id=n name=note value=ok>"
                         "<button type=submit>Submit</button></form>")
        results = [SimpleNamespace(field="generic:field-3", label="Phone", ok=False, value=None,
                                   detail="field not found on the page"),
                   SimpleNamespace(field="generic:note", label="Note", ok=True, value="ok", detail="")]
        job = SimpleNamespace(ats="generic")
        last = ap._auto_blockers(SimpleNamespace(), SimpleNamespace(), tmp_path, job, AnswerPlan(answers=[phone]),
                                 results, page, page.main_frame, generic, {"captcha": False})
        # the same box on the page in front, failed, still holds it
        page.set_content("<form><label for=p>Phone</label><input id=p name=phone required>"
                         "<button type=submit>Submit</button></form>")
        here = ap._auto_blockers(SimpleNamespace(), SimpleNamespace(), tmp_path, job, AnswerPlan(answers=[phone]),
                                 results, page, page.main_frame, generic, {"captcha": False})
        browser.close()
    assert last == [], last
    assert any("Phone" in r for r in here), here


def test_an_error_that_goes_once_its_box_is_left_doesnt_hold_the_form(monkeypatch: Any, tmp_path: Path) -> None:
    """SetPoint's Paylocity form (2027-01-01): "Please accept the acknowledgement" stayed under the box helper had just
    ticked, until the box was left, and the finished application waited for him. A job row that kept the wrong country
    does hold it."""
    playwright_api = pytest.importorskip("playwright.sync_api")
    import helper.apply as ap
    from helper.adapters import generic
    from helper.answers import AnswerPlan, PlannedAnswer

    accept = PlannedAnswer(field="generic:ack", label="I have read and accept the above acknowledgement", type="boolean",
                           required=True, kind="auto", value="Yes")
    done = FieldResult("generic:ack", accept.label, True, "checked", "")
    abroad = FieldResult("employment-place", "Country of Kalini Industries", False, None,
                         "the form still says United States")
    monkeypatch.setattr(ap, "_robot_check", lambda page: False)
    html = ("<form><div class='form-group form-error'><input type=checkbox id=ack name=ack {checked} "
            "onblur=\"if (this.checked) { err.remove(); this.parentElement.className = 'form-group'; }\">"
            "<label for=ack>I have read and accept the above acknowledgement</label>"
            "<div id=err class=error role=alert>Please accept the acknowledgement</div></div>"
            "<button type=submit>Submit</button></form>")
    with playwright_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:
            pytest.skip(f"Chromium isn't installed: {exc}")
        page = browser.new_page()

        def held(results: list[Any], checked: str) -> list[str]:
            page.set_content(html.replace("{checked}", checked))
            page.focus("#ack")
            return ap._auto_blockers(SimpleNamespace(), SimpleNamespace(), tmp_path, SimpleNamespace(ats="generic"),
                                     AnswerPlan(answers=[accept]), results, page, page.main_frame, generic,
                                     {"captcha": False})

        ticked, unticked, wrong = held([done], "checked"), held([done], ""), held([done, abroad], "checked")
        browser.close()
    assert ticked == [], ticked
    assert any("Please accept the acknowledgement" in r for r in unticked), unticked
    assert any("Country of Kalini Industries" in r for r in wrong), wrong
