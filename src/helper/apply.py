"""`helper apply`: from a posting link to a filled form (spec 9 steps 2 and 8 to 11).

After the resume is built, form answers are planned (answers.py). Free-text and uncertain answers go to Claude through
questions_needed.json -> answers_provided.json, and Vatsal approves them (spec 10.4). `helper fill` then fills the form
in a headed browser, never clicks Submit, waits for Vatsal to submit, and logs the result.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from pydantic import ValidationError

from .adapters.common import FieldResult, asks_for_emailed_code, errors_after_leaving, visible_errors
from .answers import (FOLLOW_UP_RE, NOTE_STYLE, PRIVATE_KEYS, AnswerContext, AnswerPlan, PlannedAnswer, format_plan,
                      is_blank_follow_up, is_reference_box, match_option, plan_answers, transcripts_asked, us_state_code)
from .autosubmit import (REVIEW_ONLY, SECTION_ENTRIES, Gate, after_vatsal_said_submit, blockers, clean_review_runs,
                         record_fill_run, run_problems, site_kind)
from .browser import browser_session, captcha_visible, check_beside_form, checkbox_captcha, make_pause
from . import mailcodes
from .config import Paths, env_value, load_yaml
from .errors import HelperError, NeedsUser, WaitingForClaude, problems, window_closed
from .models import AnswersFile, Config, FormQuestion, Job, Profile, RunState
from .runs import load_state, read_json, rel, run_dir, save_state, set_step, write_json
from .validate import Context, RunOptions, load_context

PLAN = "answers_plan.json"
NEEDED = "questions_needed.json"
PROVIDED = "answers_provided.json"
ANSWER_RULES = [
    "Use only facts from data/master.yaml (the master list) and the job description. No new claims.",
    "Short to medium unless the question says otherwise, specific to this role, natural and conversational, honest.",
    "No em dashes or en dashes.",
    "An 'about yourself' answer includes who Vatsal is personally, not only his work.",
    "When describing a project, give a brief background before the story.",
    "Respect every character or word limit (max_length) and report the count in a note.",
    "For a dropdown, the answer must be exactly one of its options.",
    "Leave out anything only Vatsal can answer; he will be asked.",
]


MULTI_PAGE = {"workday": "Workday", "icims": "iCIMS", "oracle": "Oracle",  # questions appear page by page
              "successfactors": "SuccessFactors", "handshake": "Handshake"}


def fetch_job(url: str, jd_text: Optional[str] = None, purpose: str = "apply") -> Job:
    from .adapters import adapter_for
    from .ats import clean_url, detect_ats

    url = clean_url(url)
    job: Job = adapter_for(url, purpose).fetch_job(url)
    if purpose == "apply" and detect_ats(url) == "handshake":  # its Apply can lead to the employer's own site
        from .adapters import MANUAL, handshake, manual_stop

        if job.ats in MANUAL:
            raise manual_stop(MANUAL[job.ats], job.url or url)
        if job.ats == "handshake" and job.apply_url:
            raise handshake.external_stop(job)
    if job.apply_url and job.ats not in ("icims", "handshake"):  # a company page whose Apply button leads to iCIMS, Taleo...
        from .adapters import MANUAL, icims, manual_stop, successfactors

        site = MANUAL.get(detect_ats(job.apply_url))
        if site and purpose == "apply":
            raise manual_stop(site, url)
        if icims.parse_ref(job.apply_url):  # Jibe pages apply on iCIMS: that's the form helper fills
            job = job.model_copy(update={"ats": "icims"})
        elif job.ats != "successfactors" and (successfactors.is_sf_host(job.apply_url)
                                              or successfactors.is_rmk_apply(job.apply_url)):
            # a company career site whose Apply goes to SuccessFactors (2026-12-03), or to its account page on the
            # company's own host (Corning, 2026-12-18): that's the form helper fills
            job = job.model_copy(update={"ats": "successfactors"})
    if jd_text:  # rule 12: a job description Vatsal gave is used as is
        job = job.model_copy(update={"description_text": jd_text, "description_html": None})
    return job


# --------------------------------------------------------------------------- answers (spec 10.3, 10.4)


def _approved(paths: Paths) -> AnswersFile:
    """data/answers.yaml as it is now, so answers remembered on a fill's earlier pages count on its later ones
    (Ralliant, 2026-11-19: Oracle drew the page anew and helper asked the 'Covered DoD official' question again)."""
    return AnswersFile.model_validate((load_yaml(paths.answers) if paths.answers.is_file() else None) or {})


def _context(paths: Paths, cfg: Config, run_id: str, job: Job) -> AnswerContext:
    state = load_state(paths, run_id)
    folder = run_dir(paths, run_id)
    eligibility = read_json(folder / "eligibility.json")
    run = RunOptions.model_validate(state.options["run"])
    try:
        profile = Profile.model_validate(load_yaml(paths.profile))
    except ValidationError as exc:
        raise HelperError(f"data/profile.yaml needs these filled in before helper can plan form answers (see data/profile.example.yaml):\n{problems(exc)}") from None
    loaded = load_context(paths, cfg, run)
    master = loaded.master
    sent = _sent_at(paths, cfg, job.company, run_id)
    return AnswerContext(
        profile=profile, cfg=cfg, job=job, grad_date=run.grad_date,
        employment=eligibility.get("employment", "unknown"), season=eligibility.get("season"),
        season_year=eligibility.get("season_year"), approved=_approved(paths),
        past_employers=[e.organization for e in master.experience if e.organization],
        internships_done=sum(1 for e in master.experience if re.search(r"(?i)\bintern(ship)?\b", e.name or "")),
        projects_done=len(master.projects),
        documents={**documents(paths, profile), **_letter_documents(paths, state.options)},
        grades=grades(paths), applied_at_company=len(sent), applied_dates_at_company=sent,
        worked_abroad=_worked_abroad(loaded),
    )


def _worked_abroad(loaded: Context) -> bool:
    """Whether a past job was outside the U.S., by its location: "Mumbai, India" (INL asks "Have you ever been employed by a
    non-U.S. entity?", and the past-employer rule said No on three applications, 2026-12-22)."""
    places = [(loaded.meta.experience[e.id].location if e.id in loaded.meta.experience else None) or e.location
              for e in loaded.master.experience]
    ends = [p.rsplit(",", 1)[-1].strip() for p in places if p and "," in p]
    return any(us_state_code(end) is None and not re.fullmatch(r"(?i)u\.?s\.?a?\.?|united states( of america)?", end)
               for end in ends)


def _sent_at(paths: Paths, cfg: Config, company: str, run_id: str) -> list[str]:
    """The dates (YYYY-MM-DD, "" when unknown) of the sent applications at this company in the tracker, this run's own
    left out."""
    from .companies import same_company
    from .eligibility import IN_PROGRESS, load_applications
    return [(a.date_applied or "")[:10] for a in load_applications(paths.db(cfg))
            if a.run_id != run_id and same_company(a.company, company)
            and a.status not in IN_PROGRESS + ("skipped", "failed")]


def grades(paths: Paths) -> dict[str, str]:
    """GPA by school, for forms that ask (data/grades.yaml, git-ignored). Never on a resume (rule 3)."""
    path = paths.data / "grades.yaml"
    data = load_yaml(path) if path.is_file() else None
    return {str(k): str(v) for k, v in ((data or {}).get("gpa") or {}).items()}


def _letter_documents(paths: Paths, options: dict[str, Any]) -> dict[str, str]:
    """The run's cover letter, when one is built: the PDF for uploads and the plain text for text boxes."""
    letter = options.get("cover_letter") or {}
    found = {}
    if letter.get("pdf") and (paths.root / letter["pdf"]).is_file():
        found["cover_letter"] = str(paths.root / letter["pdf"])
    if letter.get("text") and (paths.root / letter["text"]).is_file():
        found["cover_letter_text"] = (paths.root / letter["text"]).read_text(encoding="utf-8").strip()
    return found


def documents(paths: Paths, profile: Profile) -> dict[str, str]:
    """The profile's documents that exist on disk, as absolute paths."""
    found = {}
    for name in ("transcript", "undergrad_transcript"):
        value = getattr(profile.documents, name)
        if value:
            path = Path(value).expanduser()
            path = path if path.is_absolute() else paths.root / path
            if path.is_file():
                found[name] = str(path)
    return found


def transcripts_wanted(paths: Paths, profile: Profile, job: Job) -> list[Path]:
    """The transcripts the posting itself asks for that the profile has (BMW: "Must attach a copy of unofficial
    transcript", 2027-01-01)."""
    have = documents(paths, profile)
    return [Path(have[name]) for name in transcripts_asked(job.description_text) if name in have]


def _needed(plan: AnswerPlan, job: Job, state_options: dict[str, Any], paths: Paths, run_id: str) -> dict[str, Any]:
    folder = run_dir(paths, run_id)
    return {
        "run_id": run_id,
        "write_to": rel(paths, folder / PROVIDED),
        "then_run": f"helper continue {run_id}",
        "format": {"answers": [{"field": "<field>", "answer": "<text, or one of the options>"}]},
        "rules": ANSWER_RULES,
        "job": {"company": job.company, "role_title": job.role_title, "description_text": job.description_text},
        "resume": state_options.get("result", {}),
        "questions": [
            {"field": a.field, "label": a.label, "type": a.type, "required": a.required, "options": a.options,
             "max_length": a.max_length, "description": a.description, "kind": a.kind, "suggested": a.value,
             "note": a.note, **({"style": NOTE_STYLE} if a.key == "hiring_manager_note" else {}),
             **({"if_yes": {"field": f.field, "label": f.label, "note": "when your answer is Yes, answer this too"}}
                if (f := _follow_up(plan, a)) else {}),
             **({"about": {"label": above.label, "answer": above.value}} if (above := _explained(plan, a)) else {})}
            for a in plan.open_items()
        ],
    }


def _follow_up(plan: AnswerPlan, a: PlannedAnswer) -> Optional[PlannedAnswer]:
    """The blank "If yes, ..." box right after this question. An answer to it was refused, so Claude's Yes to Dalio
    Family Office's recruiting question would have gone out unexplained (2026-12-31)."""
    fields = [x.field for x in plan.answers]
    i = fields.index(a.field) + 1
    return plan.answers[i] if i < len(fields) and is_blank_follow_up(plan.answers[i]) else None


def _explained(plan: AnswerPlan, a: PlannedAnswer) -> Optional[PlannedAnswer]:
    """The question whose Yes this "If yes, ..." box explains (answers._explain_yes)."""
    i = [x.field for x in plan.answers].index(a.field)
    return plan.answers[i - 1] if i and a.kind == "free_text" and FOLLOW_UP_RE.match(a.label or "") else None


def _merge(plan: AnswerPlan, provided: dict[str, Any]) -> list[str]:
    """Apply Claude's answers. Every one of them still needs Vatsal's review."""
    problems = []
    open_fields = {a.field for a in plan.open_items()}
    for item in provided.get("answers", []):
        raw = item.get("answer")
        if isinstance(raw, list):  # several choices as a list (iCapital's office question, 2026-12-07)
            raw = "; ".join(str(x) for x in raw if x is not None)
        name, text = item.get("field"), ("" if raw is None else str(raw)).strip()
        a = plan.get(name or "")
        if a is None or (name not in open_fields and not is_blank_follow_up(a)):
            problems.append(f"{name}: not a question that needed an answer")
            continue
        if not text:
            continue
        # the site's own option can carry a dash ("Engineering – Computer Science & Technology", Veeva, 2026-11-23):
        # picking it writes nothing of ours, so rule 4 holds
        if ("—" in text or "–" in text or "--" in text) and text not in a.options:
            problems.append(f"{name}: no em dashes or en dashes (rule 4)")
            continue
        if a.max_length and len(text) > a.max_length:
            problems.append(f"{name}: {len(text)} characters, the limit is {a.max_length}")
            continue
        if a.key == "hiring_manager_note":
            words = len(text.split())
            if not 40 <= words <= 110 or not text.startswith("Hi") or not text.rstrip().endswith("Vatsal Patel"):
                problems.append(f"{name}: a hiring-manager note opens with 'Hi,', runs about 60 to 90 words "
                                f"(this one has {words}), and ends 'Thank you,' then 'Vatsal Patel'")
                continue
        if a.type == "boolean":
            # one checkbox: its own value ("1", "on") is no choice, the answer says whether to tick it (University of
            # Phoenix's "I acknowledge", 2026-12-17: "Yes" was refused as "not one of the options (1)")
            if text.strip().lower() in ("yes", "true", "checked", "i agree", "agree") or text in a.options:
                text = "Yes"
            elif text.strip().lower() in ("no", "false", "unchecked"):
                text = "No"
            else:
                problems.append(f"{name}: a single checkbox takes 'Yes' (tick it) or 'No' (leave it)")
                continue
        elif a.options and a.type == "multi_select":  # "C#; Python; SQL" (Quest's tech stack, 2026-11-17)
            picks, bad = [], []
            for part in (p.strip() for p in text.split(";")):
                if not part:
                    continue
                best, score = match_option(part, a.options)
                if best is None or score < 0.95:
                    bad.append(part)
                elif best not in picks:
                    picks.append(best)
            if bad or not picks:
                problems.append(f"{name}: {', '.join(repr(b) for b in bad) or repr(text)} not among the options "
                                f"({', '.join(a.options)}); separate several choices with ';'")
                continue
            text = "; ".join(picks)
        elif a.options:
            best, score = match_option(text, a.options)
            if (best is None or score < 0.95) and not _PARTIAL_LIST_RE.search(a.options[-1]) and not a.searchable:
                problems.append(f"{name}: '{text}' is not one of the options ({', '.join(a.options)})")
                continue
            # a list that loads more as it scrolls (Select2's "Loading more results…": IBM's Country showed ten
            # countries, and "United States" was refused, 2026-12-25) is searched on the page for the answer, and so
            # is a SuccessFactors list that shows its first entries only (NYPA's School - Country stopped at Saudi
            # Arabia, and "United States" was refused twice while its session timed out, 2026-12-26)
            text = best if best is not None and score >= 0.95 else text
        a.value, a.kind, a.status, a.confidence = text, "auto", "needs_review", 1.0
        a.source = "Claude draft" if a.type in ("textarea", "text") and not a.options else "Claude (confirm)"
    return problems


def answers_step(paths: Paths, cfg: Config, run_id: str, approve: bool = False) -> str:
    state = load_state(paths, run_id)
    folder = run_dir(paths, run_id)
    job = Job.model_validate(read_json(folder / "job.json"))
    step = state.steps.get("answers")
    if step and step.status == "done":
        return f"Answers are approved. Fill the form with `helper fill {run_id}`."
    if job.ats in MULTI_PAGE and not job.questions:
        site = MULTI_PAGE[job.ats]
        write_json(folder / PLAN, AnswerPlan(answers=[]).model_dump(mode="json"))
        set_step(state, "answers", "done", f"{site}: questions are answered page by page during the fill")
        save_state(paths, state)
        stop = "on Workday's Review page" if job.ats == "workday" else "at the Submit button"
        return (f"{site} shows its questions page by page, so `helper fill {run_id}` answers them as it goes. Claude "
                f"drafts any written answers while it runs, and you review everything {stop} before you submit.")
    if not (folder / PLAN).is_file():
        plan = plan_answers(job.questions, _context(paths, cfg, run_id, job))
        _job_rows(paths, cfg, run_id, plan.answers)
        write_json(folder / PLAN, plan.model_dump(mode="json"))
        if plan.open_items():
            write_json(folder / NEEDED, _needed(plan, job, state.options, paths, run_id))
            set_step(state, "answers", "waiting_for_claude", f"write {PROVIDED}")
            save_state(paths, state)
            raise WaitingForClaude(run_id, rel(paths, folder / NEEDED), rel(paths, folder / PROVIDED),
                                   "Form answers planned:\n" + format_plan(plan))
    plan = AnswerPlan.model_validate(read_json(folder / PLAN))
    step = state.steps.get("answers")
    if step and step.status == "waiting_for_claude":
        if not (folder / PROVIDED).is_file():
            raise WaitingForClaude(run_id, rel(paths, folder / NEEDED), rel(paths, folder / PROVIDED),
                                   f"{PROVIDED} isn't there yet.")
        problems = _merge(plan, read_json(folder / PROVIDED))
        if problems:
            raise WaitingForClaude(run_id, rel(paths, folder / NEEDED), rel(paths, folder / PROVIDED),
                                   "Fix these answers:\n" + "\n".join(f"  {p}" for p in problems))
        write_json(folder / PLAN, plan.model_dump(mode="json"))
        set_step(state, "answers", "waiting_for_user", "Vatsal reviews the drafted answers")
        save_state(paths, state)
    elif step and step.status == "waiting_for_user" and (folder / PROVIDED).is_file():
        # answers only Vatsal could give, added to answers_provided.json after the review pause
        still_open = {a.field for a in plan.answers if a.kind == "unknown"}
        late = [x for x in read_json(folder / PROVIDED).get("answers", []) if x.get("field") in still_open]
        if late:
            problems = _merge(plan, {"answers": late})
            if problems:
                raise WaitingForClaude(run_id, rel(paths, folder / NEEDED), rel(paths, folder / PROVIDED),
                                       "Fix these answers:\n" + "\n".join(f"  {p}" for p in problems))
            write_json(folder / PLAN, plan.model_dump(mode="json"))
    missing = [a for a in plan.answers if a.kind == "unknown" and a.required]
    review = plan.needs_review()
    if cfg.answer_review == "in_form" and not approve:  # drafts go into the form; Vatsal reviews them there
        saved = remember(paths, review)  # choice answers are reused on later postings
        if not cfg.drafts_need_review:  # Claude's drafts count as approved (Vatsal, 2026-11-15); helper's own unsure
            for a in review:            # matches still wait for him
                if a.source.startswith("Claude"):
                    a.status = "approved"
        write_json(folder / PLAN, plan.model_dump(mode="json"))
        set_step(state, "answers", "done", f"{len(review)} drafted answer(s) go into the form for review")
        save_state(paths, state)
        lines = [f"Answers ready. Fill the form with `helper fill {run_id}`."]
        if review:
            lines.append("Drafted answers that go into the form for you to check before Submit:")
            lines += [f"  {a.label}\n    -> {a.value}" for a in review]
        if missing:
            lines.append("Only you can answer these; they're left for you in the window:")
            lines += [f"  {a.label}{' (options: ' + ', '.join(a.options) + ')' if a.options else ''}" for a in missing]
        if saved:
            lines.append(f"Remembered {saved} choice answer(s) for later postings.")
        return "\n".join(lines)
    if (missing or review) and not approve:
        lines = ["Paused for Vatsal (exit 4): review the form answers below (spec 10.4)."]
        if review:
            lines.append("Drafted or suggested, needs your OK:")
            lines += [f"  {a.label}\n    -> {a.value}" for a in review]
        if missing:
            lines.append("Required, and only you can answer (tell Claude, who adds it to answers_provided.json):")
            lines += [f"  {a.label}{' (options: ' + ', '.join(a.options) + ')' if a.options else ''}"
                      f"{'  [' + a.note + ']' if a.note else ''}" for a in missing]
        lines.append(f"When they look right: `helper continue {run_id} --approve-answers`.")
        raise NeedsUser("\n".join(lines))
    if missing:
        raise NeedsUser("These required questions still have no answer:\n" + "\n".join(f"  {a.label}" for a in missing))
    for a in review:
        a.status = "approved"
    remember(paths, review)  # choice answers Vatsal approved are reused on later postings
    write_json(folder / PLAN, plan.model_dump(mode="json"))
    set_step(state, "answers", "done", f"{len(review)} answer(s) approved")
    save_state(paths, state)
    drafted = [a for a in review if a.source == "Claude draft"]
    save_hint = (f"\nTo reuse {'this answer' if len(drafted) == 1 else 'these answers'} later, ask Claude to save "
                 f"{'it' if len(drafted) == 1 else 'them'} to data/answers.yaml.") if drafted else ""
    return f"Answers approved. Fill the form with `helper fill {run_id}`.{save_hint}"


# --------------------------------------------------------------------------- YC and Wellfound: the founder note

# Vatsal, 2026-12-29: helper never signs in to or fills Work at a Startup or Wellfound. Their runs are resume runs, and
# after the cover letter passes, Claude drafts the short note those sites ask for (and a YC company's own questions)
# through the usual questions handoff; the drafts go into answers_plan.json, so `helper assist`'s paste sheet shows them
NOTE_LABELS = {"yc": "Message to the founders (Work at a Startup)",
               "wellfound": "Note to the hiring manager (Wellfound)"}
NOTE_FIELD = "founder_note"


def note_site(job: Job) -> Optional[str]:
    """"yc" or "wellfound" for a posting on those sites (a pasted description keeps its link), else None."""
    from .ats import detect_ats

    site = job.ats if job.ats in NOTE_LABELS else detect_ats(job.url or job.apply_url)
    return site if site in NOTE_LABELS else None


def note_step(paths: Paths, cfg: Config, run_id: str) -> Optional[str]:
    """A YC or Wellfound resume run's note, once its cover letter is built. Raises WaitingForClaude while the note is
    Claude's to write; returns a message when it was just added; None for every other run, and once it's done."""
    state = load_state(paths, run_id)
    folder = run_dir(paths, run_id)
    letter, step = state.steps.get("cover_letter"), state.steps.get("answers")
    if (state.command != "resume" or not (letter and letter.status == "done") or (step and step.status == "done")
            or not (folder / "job.json").is_file()):
        return None
    job = Job.model_validate(read_json(folder / "job.json"))
    site = note_site(job)
    if site is None:
        return None
    if step is None or not (folder / PLAN).is_file():
        note = FormQuestion(label=NOTE_LABELS[site], field_name=NOTE_FIELD, type="textarea", required=True)
        extra = [q for q in job.questions if q.field_name != NOTE_FIELD]  # a YC company's own questions
        plan = plan_answers([note, *extra], _context(paths, cfg, run_id, job))
        write_json(folder / PLAN, plan.model_dump(mode="json"))
        write_json(folder / NEEDED, _needed(plan, job, state.options, paths, run_id))
        set_step(state, "answers", "waiting_for_claude", f"write {PROVIDED}")
        save_state(paths, state)
        more = f" and the company's {len(extra)} question(s)" if extra else ""
        raise WaitingForClaude(run_id, rel(paths, folder / NEEDED), rel(paths, folder / PROVIDED),
                               f"Next, the note for {NOTE_LABELS[site]}{more}, for `helper assist`'s paste sheet.")
    plan = AnswerPlan.model_validate(read_json(folder / PLAN))
    if not (folder / PROVIDED).is_file():
        raise WaitingForClaude(run_id, rel(paths, folder / NEEDED), rel(paths, folder / PROVIDED),
                               f"{PROVIDED} isn't there yet.")
    problems = _merge(plan, read_json(folder / PROVIDED))
    note = plan.get(NOTE_FIELD)
    if not problems and note is not None and not note.value:
        problems = [f"{NOTE_FIELD}: the note has no answer yet"]
    if problems:
        raise WaitingForClaude(run_id, rel(paths, folder / NEEDED), rel(paths, folder / PROVIDED),
                               "Fix these answers:\n" + "\n".join(f"  {p}" for p in problems))
    write_json(folder / PLAN, plan.model_dump(mode="json"))
    set_step(state, "answers", "done", "the note is on the paste sheet for Vatsal to check")
    save_state(paths, state)
    drafted = [a for a in plan.answers if a.value and a.source.startswith("Claude")]
    lines = ["Drafted for the paste sheet (check them before you send):"]
    lines += [f"  {a.label}\n" + "\n".join(f"    {line}" for line in str(a.value).splitlines()) for a in drafted]
    return "\n".join(lines)


# --------------------------------------------------------------------------- filling (spec 10.1, 10.2, 9 steps 8-11)


_PRIVATE_KEYS = PRIVATE_KEYS  # profile values that stay out of helper's printed messages (answers.PRIVATE_KEYS)


def _shown(a: Any) -> str:
    """An answer's value for a message: a private profile value only by what it is."""
    if a.key in _PRIVATE_KEYS and a.value:
        return f"<your {a.key.replace('_', ' ')}>"
    return repr(a.value)


def replan(paths: Paths, cfg: Config, run_id: str) -> list[str]:
    """Plan a single-page form's answers again with today's rules, for a refill after a rule was fixed (Scout,
    2026-11-18: the saved plan still said Master's for "highest level completed" and took a Yes/No confirmation for
    the resume upload). Claude's earlier answers stay wherever the new plan has nothing better than a question for
    Claude. Returns the changes, one line each."""
    folder = run_dir(paths, run_id)
    job = Job.model_validate(read_json(folder / "job.json"))
    if not (folder / PLAN).is_file():
        return []
    old = {a.field: a for a in AnswerPlan.model_validate(read_json(folder / PLAN)).answers}
    # a form read in the window has no questions in job.json, only in its plan: Gusto's (behind a robot check for the
    # hidden browser) kept skipping the cover letter after its rule was fixed, and the refill said "no answers changed"
    # (Anyware Robotics, 2026-12-24)
    questions = job.questions or [FormQuestion(label=a.label, field_name=a.field, type=a.type, options=a.options,
                                               required=a.required, description=a.description, section=a.section,
                                               max_length=a.max_length)
                                  for a in old.values()]
    if not questions:
        return []
    new = plan_answers(questions, _context(paths, cfg, run_id, job))
    _job_rows(paths, cfg, run_id, new.answers)
    changes: list[str] = []
    for i, a in enumerate(new.answers):
        before = old.get(a.field)
        if before is None:
            continue
        if before.source.startswith("Claude") and (a.kind in ("free_text", "unknown") or a.source.startswith("Claude")):
            new.answers[i] = before  # Claude's answer to a question the rules still can't answer
            continue
        if (a.value, a.kind) != (before.value, before.kind):
            changes.append(f"{a.label[:70]}: {_shown(before)} -> {_shown(a)}")
    if not cfg.drafts_need_review:  # Vatsal, 2026-11-15: Claude's drafts count as approved
        for a in new.answers:
            if a.status == "needs_review" and a.source.startswith("Claude"):
                a.status = "approved"
    write_json(folder / PLAN, new.model_dump(mode="json"))
    # a question a rule answered before and no longer does goes to Claude, as `--rescan` does: Quora's 200-word
    # project question had "Career site" from the source rule, and after that rule was fixed the refill left it empty
    # for Vatsal instead of asking (2026-12-16)
    was_open = {f for f, a in old.items() if a.kind in ("free_text", "confirm", "unknown")}
    newly_open = [a for a in new.open_items() if a.field not in was_open]
    if newly_open:
        state = load_state(paths, run_id)
        write_json(folder / NEEDED, _needed(new, job, state.options, paths, run_id))
        if (folder / PROVIDED).is_file():  # the first handoff's answers are in the plan already
            (folder / PROVIDED).replace(folder / PROVIDED.replace(".json", ".before-replan.json"))
        set_step(state, "answers", "waiting_for_claude", f"write {PROVIDED}: {len(newly_open)} question(s) a fixed "
                                                         "rule no longer answers")
        save_state(paths, state)
        raise WaitingForClaude(run_id, rel(paths, folder / NEEDED), rel(paths, folder / PROVIDED),
                               "Planned again with today's rules; these now need Claude:\n"
                               + "\n".join(f"  {a.label[:100]}" for a in newly_open)
                               + (("\nOther changes:\n" + "\n".join(f"  {c}" for c in changes)) if changes else ""))
    return changes


def rescan(paths: Paths, cfg: Config, run_id: str, scan: Optional[Any] = None) -> str:
    """Read a company-site form's questions again and plan its answers afresh, for a refill after helper learned to
    read that kind of form (Rippling, 2026-11-18: the first read missed its dropdowns and rating questions, so most of
    the form stayed empty). The old plan and answer files stay beside the new ones as *.before-rescan.json. Questions
    the rules can't answer go to Claude as in `helper continue` (WaitingForClaude)."""
    from .adapters import adapter_for, ashby, dom, generic

    folder = run_dir(paths, run_id)
    job = Job.model_validate(read_json(folder / "job.json"))
    link = job.apply_url or job.url or ""
    adapter = adapter_for(link)
    wall = False
    if adapter is ashby:
        # Ashby's form is read from its page too (Illumio, 2026-11-23: a phone box with a consent choice was read as
        # the choice alone), so a refill after a reading fix needs it read again
        questions, _ = (scan or (lambda url: dom.scan_form(url, ashby.ANCHORS, ashby.HOSTS)))(link)
        apply_url = None
    elif adapter is generic:
        result = (scan or generic.scan_posting)(link)
        questions, apply_url = result.questions, result.apply_url
        wall = bool(getattr(result, "login_wall", False) or getattr(result, "steps_first", False))
    else:
        raise HelperError(f"--rescan is for company-site and Ashby forms; {job.ats} forms are read from the site's own "
                          "data.")
    # a sign-in or identity step before the form: the old plan's fields weren't the application's (isolvedhire's
    # "verify your identity" step, where the first read took the job-alert box beside it for the form; Capstone
    # Research, 2026-12-23). It's set aside, and the fill reads the form once Vatsal is past that step.
    if not questions and not wall:
        raise HelperError("helper couldn't read the form's questions again (the posting may have closed, or the page "
                          "turned helper's hidden browser away). The old plan stays as it was.")
    job.questions = questions
    if apply_url:  # the form behind the Apply button (Disney: .../hvhapply?jobSeqNo=..., 2026-11-18), so the
        job.apply_url = apply_url  # fill opens it, not the posting page the questions aren't on
    write_json(folder / "job.json", job.model_dump(mode="json"))
    for name in (PLAN, NEEDED, PROVIDED):
        if (folder / name).is_file():
            (folder / name).replace(folder / name.replace(".json", ".before-rescan.json"))
    state = load_state(paths, run_id)
    set_step(state, "answers", "pending", f"the form was read again: {len(questions)} question(s)")
    save_state(paths, state)
    return answers_step(paths, cfg, run_id)


@dataclass
class FillOutcome:
    status: str  # dry_run | filled | applied | submitted_unverified
    message: str
    results: list[Any] = field(default_factory=list)


_HUNT: dict[str, Any] = {}  # the fill under way, so a stop for Vatsal shows on the job hunt's list


def _say(text: str) -> None:
    # the browser's driver can leave stdout non-blocking, and a long message into a full pipe then raised
    # BlockingIOError and ended IBM's fill (2026-12-26): writes wait instead
    try:
        os.set_blocking(sys.stdout.fileno(), True)
    except (OSError, ValueError, AttributeError):
        pass
    print(text, flush=True)
    sys.stdout.flush()
    if _HUNT:
        from .hunt import on_fill_message

        on_fill_message(_HUNT["paths"], _HUNT["cfg"], _HUNT["run_id"], text)


# helper's own command, `.venv/bin/helper fill ...` or `python -m helper ...`; not a Chrome whose profile folder is
# ~/.helper/browser-profile
_HELPER_COMMAND = re.compile(r"(?:^|\s)(?:\S*/)?helper(?:\s|$)|\s-m\s+helper(?:\.\S+)?(?:\s|$)")


def _runs_helper(pid: int) -> bool:
    """The process holding a run's claim is still helper. A fill that was killed (a stopped task runs no exit
    handlers) leaves its claim behind, and the system soon gives that process id to something else: a Chrome helper
    process had it a minute later, and the run's window couldn't be opened again (2026-12-20)."""
    import subprocess

    try:
        command = subprocess.run(["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True,
                                 timeout=5).stdout
    except Exception:
        return True  # can't tell: the claim stands
    return bool(_HELPER_COMMAND.search(command))


def _claim_run(folder: Path, run_id: str) -> None:
    """One window per run: a second `helper fill` of a run whose window is still open is refused (Vatsal, 2026-12-19:
    "dont repeat windows. that blocks applications": two windows of one job, or of one Oracle account, sign each
    other out). The claim is this process's id in the run folder, released when it exits."""
    import atexit
    import os

    lock = folder / "fill.pid"
    try:
        other = int(lock.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        other = 0
    if other and other != os.getpid():
        try:
            os.kill(other, 0)
            alive = True
        except ProcessLookupError:
            alive = False
        except PermissionError:
            alive = True
        if alive and _runs_helper(other):
            raise HelperError(f"a window for {run_id} is already open (helper process {other}). Use that window, or "
                              f"close it first (stop that fill) and run `helper fill {run_id}` again.")
    lock.write_text(str(os.getpid()), encoding="utf-8")

    def release() -> None:
        try:
            if lock.read_text(encoding="utf-8").strip() == str(os.getpid()):
                lock.unlink()
        except OSError:
            pass
    atexit.register(release)


UNIVERSITY = ("handshake",)  # filled in the university browser he signed in to; Submit there is always his


def _take_a_turn(paths: Paths, cfg: Config, run_id: str, site: str) -> Callable[[], None]:
    """One of the day's fills on a university site, counted by run, so filling the same run again doesn't count twice. Over
    `university_daily_limit` nothing opens (exit 4). Returns what gives the turn back when nothing was filled."""
    from .tracker import repo
    from .tracker.commands import open_db

    key = f"filled_today:{site}"
    today = date.today().isoformat()

    def change(add: bool) -> None:
        conn = open_db(paths, cfg)
        try:
            conn.commit()
            conn.execute("BEGIN IMMEDIATE")  # several fills can start at once
            data = json.loads(repo.get_state(conn, key) or "{}")
            runs = list(data.get("runs") or []) if data.get("day") == today else []
            limit = cfg.university_daily_limit.get(site)
            if add and run_id not in runs:
                if limit is not None and len(runs) >= limit:
                    raise NeedsUser(f"helper has filled {len(runs)} {MULTI_PAGE[site]} application(s) today, its daily limit "
                                    f"there (university_daily_limit in config.yaml). Run `helper fill {run_id} --keep-open` "
                                    "tomorrow, or raise the limit.")
                runs.append(run_id)
            elif not add:
                runs = [r for r in runs if r != run_id]
            repo.set_state(conn, key, json.dumps({"day": today, "runs": runs}))
            conn.commit()
        finally:
            conn.close()

    def give_back() -> None:
        change(False)

    change(True)
    return give_back


def fill_run(paths: Paths, cfg: Config, run_id: str, *, dry_run: bool = False, wait_minutes: Optional[float] = None,
             headless: Optional[bool] = None, poll_seconds: float = 2.0, vatsal_submit: bool = False) -> FillOutcome:
    from .adapters import adapter_for

    state = load_state(paths, run_id)
    folder = run_dir(paths, run_id)
    if state.command != "apply":
        raise HelperError(f"run {run_id} was a `helper resume` run; `helper apply <url>` starts one that fills a form")
    if not (state.steps.get("answers") and state.steps["answers"].status == "done"):
        raise HelperError(f"the form answers aren't approved yet: run `helper continue {run_id}`")
    job = Job.model_validate(read_json(folder / "job.json"))
    plan = AnswerPlan.model_validate(read_json(folder / PLAN))
    pdf = paths.root / state.options["result"]["pdf"]
    if not dry_run:
        _claim_run(folder, run_id)
    if dry_run:
        if job.ats == "workday":
            return FillOutcome("dry_run", f"Would fill {job.apply_url or job.url} page by page: the account step, "
                                          "My Information, My Experience (from the resume and your profile), the "
                                          "company's questions and the disclosures, stopping on the Review page.")
        if job.ats == "icims":
            return FillOutcome("dry_run", f"Would fill {job.apply_url or job.url} page by page: sign in or create the "
                                          "iCIMS account, then every application page, stopping at the Submit button.")
        if job.ats == "successfactors":
            return FillOutcome("dry_run", f"Would open {job.url or job.apply_url}, click Apply, sign in or create the "
                                          "SuccessFactors account (its emailed passcode read from Gmail), then fill the "
                                          "application page and stop at Apply.")
        if job.ats in UNIVERSITY:
            return FillOutcome("dry_run", f"Would open {job.url} in the university browser you signed in to, click Apply, "
                                          "put this run's resume (and letter) in its window, answer its questions, and "
                                          "stop: you click Submit Application.")
        return FillOutcome("dry_run", f"Would fill {job.apply_url or job.url} with:\n{format_plan(plan)}")
    if not pdf.is_file():
        raise HelperError(f"the resume PDF is missing: {rel(paths, pdf)}")
    if job.ats in UNIVERSITY and vatsal_submit:  # his rule for these sites: "helper fills, I click Submit"
        raise NeedsUser(f"helper never clicks Submit on {MULTI_PAGE[job.ats]} (Vatsal, 2026-12-15): run `helper fill {run_id} "
                        "--keep-open` without --submit, then look it over and click Submit Application yourself.")
    if job.ats == "successfactors":  # a company career site that applies on SuccessFactors
        from .adapters import successfactors as adapter
    else:
        adapter = adapter_for(job.apply_url if job.ats == "icims" and job.apply_url else job.url or job.apply_url or "")
    profile = Profile.model_validate(load_yaml(paths.profile))
    if isinstance(getattr(adapter, "RESIDENCE", None), dict):  # Jobvite's "location of residence" step (Barracuda)
        adapter.RESIDENCE.update(state=profile.tier1.address.state, country=profile.tier1.address.country)
    wait = cfg.fill_wait_timeout_minutes if wait_minutes is None else wait_minutes
    mode = state.options.get("submit_mode") or cfg.submit_mode
    if vatsal_submit:  # Vatsal, 2026-12-07: "submit these. if session timed out, open again and submit again"
        from .tracker.db import now_iso

        state.options["vatsal_said_submit"] = now_iso()
        save_state(paths, state)
        mode = "auto"
        if state.options.get("helper_clicked_submit"):
            _say("helper clicked Submit on this run once before; you said to submit it, so it clicks once more (rule "
                 "10, at your word).")
        _say("You said to submit this run: helper clicks Submit once the form is filled, past the eligibility notes "
             "and review holds. A CAPTCHA, form errors or an empty required field still stop it.")
    elif mode == "auto" and state.options.get("helper_clicked_submit"):
        # rule 10: helper clicked Submit on this run once already, so a refill never clicks it again (Formlabs,
        # 2026-11-20: Greenhouse held the first submit for an emailed code, and the refill would have auto-submitted)
        mode = "review"
        _say("helper already clicked Submit on this run once, so it never clicks it again (rule 10): fill only, and "
             "you submit.")
    give_back = _take_a_turn(paths, cfg, run_id, job.ats) if job.ats in UNIVERSITY else None
    _HUNT.update(paths=paths, cfg=cfg, run_id=run_id)
    from .hunt import on_fill_started

    on_fill_started(paths, cfg, run_id)
    if hasattr(adapter, "run_flow"):
        outcome = _fill_flow(paths, cfg, state, job, pdf, adapter, profile, wait, headless, poll_seconds, mode,
                             vatsal_submit=vatsal_submit)
        if give_back is not None and not any(r.ok for r in outcome.results):
            give_back()  # nothing went into a form (closed, already applied, not signed in): it doesn't count
        return outcome
    submit_seen = {"value": False}
    seen = {"captcha": False}
    with browser_session(paths, cfg, headless=headless) as context:
        page = context.pages[0] if context.pages else context.new_page()
        page.on("request", _submit_watcher(adapter, submit_seen, folder))
        form = _open_form(page, adapter, job.apply_url or job.url, wait, poll_seconds, seen)
        gone = getattr(adapter, "posting_closed", None) if form is None else None
        words = gone(page) if gone else None
        if words:  # nothing to fill or send: the window closes now, not after a day
            _say(f"This posting is closed: {words}. Nothing was sent.")
            return _posting_closed(paths, cfg, state, words, [], quoted=False)
        signed = _avature_sign_in(paths, state, page) if form is not None and site_kind(job.ats) == "generic" else None
        if signed:
            _say("Signed in to your account on this site with the application login.")
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass
            form = adapter.find_form(page)
        elif signed is False:  # never the create-account choices beside it, and never a second try (rule 8)
            _say("The sign-in with the application login didn't go through, and helper never tries it again (rule 8). "
                 "Sign in in the window yourself and fill the application; helper still watches for the confirmation.")
            form = None
        if form is None and signed is None and site_kind(job.ats) == "generic":
            signed = _ibmid_sign_in(paths, state, page)  # IBM's Apply opens IBMid (Vatsal, 2026-12-25)
            if signed:
                _say("Signed in to IBMid with your application login.")
                try:
                    page.wait_for_load_state("networkidle", timeout=20000)
                except Exception:
                    pass
                form = adapter.find_form(page)
                if form is None:  # IBM's application page draws its form a while after the sign-in
                    page, form = _await_form(page, adapter, 120, poll_seconds)
            elif signed is False:
                _say("The IBMid sign-in didn't go through with either password, and helper never tries it again "
                     "(rule 8). Sign in in the window yourself; helper fills the form once it shows.")
                signed = None  # the window still waits for him below
        if form is None and signed is None and site_kind(job.ats) == "generic":
            screened = _paycor_prescreen(paths, cfg, state, job, page, adapter, wait, poll_seconds)
            if screened is not None:  # its Yes/No step answered (or left to him): the form comes after it
                page, form = _await_form(page, adapter, 60 if screened else wait * 60, poll_seconds)
        wall = getattr(adapter, "login_wall", None)
        if form is None and signed is None and wall is not None and wall(page):
            # Vatsal signs in himself (rule 8: helper never creates the account), then helper reads the form from the
            # page and fills it (D. E. Shaw, 2026-12-01: "de shaw is open, start filling it")
            _say("This site asks you to sign in before its form; helper never creates accounts there (rule 8). Sign "
                 "in (or create the account) in the window yourself, and helper fills the form once it shows.")
            first = page
            page, form = _await_form(page, adapter, wait * 60, poll_seconds)
            if page is not first:  # the form opened in a new tab: its submit is watched there
                page.on("request", _submit_watcher(adapter, submit_seen, folder))
        live_read = False
        if form is not None and not plan.answers and site_kind(job.ats) == "generic":
            # the posting was read from behind a sign-in wall, so nothing was planned: read the form off the page now
            # (D. E. Shaw, 2026-12-01: his sign-in held, the form opened at once, and helper filled 0 of 0 fields)
            current = _plan_live(paths, cfg, state, job, page, form, adapter, wait, poll_seconds)
            live_read = True
            plan.answers.extend(current)
            write_json(folder / PLAN, plan.model_dump(mode="json"))
            _say(f"helper read the form on the page: filling {sum(a.kind not in ('skip', 'unknown') for a in current)} "
                 "question(s).")
        if form is None:
            reason = getattr(adapter, "no_form_reason", None)
            _say(reason(page) if reason else "helper couldn't find the application form on this page, so it filled "
                 "nothing. Fill it in the browser window yourself; helper still watches for the confirmation and logs it.")
            results = []
        else:
            results = adapter.fill_form(form, plan.answers, pdf, country=profile.tier1.address.country,
                                        city=profile.tier1.address.city, pause=make_pause(cfg))
            if hasattr(adapter, "fill_employment"):  # the jobs on the resume, for forms with an Employment section
                results += adapter.fill_employment(form, lambda: _history(paths, cfg, state, folder, profile)[0],
                                                   make_pause(cfg))
            if hasattr(adapter, "fill_education"):  # the profile's schools, for forms with an Education section
                results += adapter.fill_education(form, lambda: _history(paths, cfg, state, folder, profile)[1],
                                                  make_pause(cfg))
            if site_kind(job.ats) == "generic":
                # questions a pick draws below it: Eightfold's State after Country and Source Detail after Source
                # stayed empty and held the submit (Boston Scientific, 2026-12-08). Twice at most: a pick there can
                # draw one more
                for _ in range(2):
                    late = _plan_live(paths, cfg, state, job, page, form, adapter, wait, poll_seconds,
                                      known=frozenset(a.field for a in plan.answers)
                                      | frozenset(_norm_label(a.label) for a in plan.answers))
                    if not late:
                        break
                    plan.answers.extend(late)
                    write_json(folder / PLAN, plan.model_dump(mode="json"))
                    _say(f"{len(late)} more question(s) appeared on the form after those answers; filling them.")
                    results += adapter.fill_form(form, late, pdf, country=profile.tier1.address.country,
                                                 city=profile.tier1.address.city, pause=make_pause(cfg))
                places = getattr(adapter, "job_places", None)
                moved, kept = places(form, lambda: _resume_jobs(paths, cfg, state.run_id)) if places else ([], [])
                if moved:
                    _say("The form had put these jobs in the United States; set to where they were: " + "; ".join(moved))
                details = getattr(adapter, "job_details", None)
                rows = details(form, lambda: _resume_jobs(paths, cfg, state.run_id)) if details else []
                if rows:
                    _say("The form's past jobs: " + "; ".join(f"{r.label}{'' if r.ok else f' NOT filled ({r.detail})'}"
                                                              for r in rows))
                    results += rows
                if kept:  # sent like this, the application would name the wrong country: it waits for him
                    _say("The form puts these jobs in the United States and helper couldn't change it: " + "; ".join(kept))
                    results += [FieldResult(f"{SECTION_ENTRIES[1]}place", f"Country of {k.split(':')[0]}", False, None,
                                            "the form still says United States") for k in kept]
            page, form, results = _more_pages(paths, cfg, state, job, context, page, form, adapter, plan, results,
                                              pdf, profile, wait, poll_seconds)
        _snapshot(page, form, folder / "filled.png")
        write_json(folder / "fill_log.json", [vars(r) for r in results])
        if site_kind(job.ats) == "generic" and any(not r.ok for r in results):
            try:  # the page as a field failed, for tuning (Disney's reasons pick-list showed nothing, 2026-12-18)
                (folder / "form_page_failed.html").write_text(page.content(), encoding="utf-8")
                if form is not None and form not in (page, page.main_frame):  # a form in a frame isn't in the page's
                    (folder / "form_frame_failed.html").write_text(form.content(), encoding="utf-8")  # own markup
            except Exception:
                pass
        failed_required = [r for r in _settled(results) if not r.ok and (_required(plan, r.field)
                                                                         or r.field.startswith(SECTION_ENTRIES))]
        _record_status(paths, cfg, state, "filled")
        set_step(state, "fill", "done", f"{sum(r.ok for r in results)} field(s) filled")
        save_state(paths, state)
        submitted_by_helper = False
        errors_before: Optional[list[str]] = None
        turn: Optional[mailcodes.CodeTurn] = None
        if mode == "auto":
            reasons = _auto_blockers(paths, cfg, folder, job, plan, results, page, form, adapter, seen)
            if live_read:  # its questions were read in the window, never planned ahead: Vatsal checks and submits
                reasons.append("helper read this form in the window (nothing was planned before the fill), so you "
                               "check it and submit")
            if vatsal_submit:
                reasons = after_vatsal_said_submit(reasons)
            if reasons:
                _say("Auto-submit is off for this run, so it's in review mode. Why:\n"
                     + "\n".join(f"  - {r}" for r in reasons))
            else:
                _say("Auto-submit: every condition holds (spec 10.5). Clicking Submit once; helper never retries.")
                turn = _code_turn(adapter, job.company)
                errors_before = visible_errors(form) if form is not None else []
                _note_submit_click(paths, state)
                submitted_by_helper = adapter.submit(form)
                if not submitted_by_helper:
                    _say("helper couldn't click Submit after all, so it's in review mode: submit it yourself.")
        if submitted_by_helper:
            _say(f"Filled {sum(r.ok for r in results)} of {len(results)} field(s); helper clicked Submit once.")
        else:
            _say(_fill_summary(results, failed_required, wait))
            drafted = [a for a in plan.needs_review() if a.value]
            yours = [a for a in plan.answers if a.kind == "unknown" and a.required]
            if drafted:
                _say("Claude drafted these; check them in the window:\n"
                     + "\n".join(f"  {a.label[:90]} -> {a.value[:120]}" for a in drafted))
            if yours:
                _say("Only you can answer these; fill them in the window:\n"
                     + "\n".join(f"  {a.label[:120]}" for a in yours))
        try:
            outcome = _wait_for_submit(page, adapter, submit_seen, wait, poll_seconds, form, seen, errors_before,
                                       from_email=mailcodes.fetcher(paths, job.company, _say),
                                       resubmit=_resubmitter(paths, state, adapter, form), code_turn=turn,
                                       confirm_email=mailcodes.applied_checker(paths, job.company, job.role_title,
                                                                               time.time()))
        finally:
            if turn is not None:
                turn.release()
        shot = None
        if outcome in ("confirmed", "unverified"):
            shot = folder / "confirmation.png"
            if not _snapshot(page, form, shot):
                shot = None
    return _log_outcome(paths, cfg, state, outcome, shot, results, mode="auto" if submitted_by_helper else "review",
                        problems=run_problems(_settled(results), seen["captcha"]), ats=job.ats)


FORM_PAGES = 8  # a company form's steps helper follows by itself


def _more_pages(paths: Paths, cfg: Config, state: Any, job: Job, context: Any, page: Any, form: Any, adapter: Any,
                plan: AnswerPlan, results: list[Any], pdf: Path, profile: Profile, wait: float,
                poll_seconds: float) -> tuple[Any, Any, list[Any]]:
    """A company form that spans pages ("Page 1 of 3 - Basic Information", Veeva, 2026-11-23: helper filled page 1 and
    stopped, and the next page opened in a window it didn't watch). While a page has Next and no final Submit, helper
    clicks Next, reads the new page's questions, plans them (Claude drafts what the rules can't answer while the window
    waits), and fills them. A required answer only Vatsal has, or a page that refuses Next, waits for him to move on.
    Returns the page and form now in front and every fill result; Submit stays with the usual rules."""
    if not hasattr(adapter, "next_button"):
        return page, form, results
    folder = run_dir(paths, state.run_id)
    actx: Optional[AnswerContext] = None  # built only when there is a next page: a one-page form needs nothing more
    current = list(plan.answers)
    for _ in range(FORM_PAGES):
        nxt = adapter.next_button(form)
        if nxt is None:
            break
        yours = {a.label: ("Reference: " if is_reference_box(a.field) else "") + a.label for a in current
                 if a.required and a.type != "file" and (a.kind in ("unknown", "skip") or a.value is None)}
        if yours and hasattr(adapter, "empty_required"):
            # a box the page already shows filled isn't his to answer: Siemens's citizenship box came filled from his
            # account, its search list read only "Searching…", and helper waited for him on a finished page (2026-12-25)
            empty = set(adapter.empty_required(form))
            yours = {label: shown for label, shown in yours.items() if label in empty}
        before_pages, sig = list(context.pages), adapter.form_signature(page)
        if yours:
            try:  # the page as he got it, so Claude can read what a bare "Month" or "Day" box belongs to (IBM, 2026-12-25)
                (run_dir(paths, state.run_id) / "form_page_held.html").write_text(page.content(), encoding="utf-8")
            except Exception:
                pass
            _say("Answer these yourself in the window, then click Next (helper continues on the next page):\n"
                 + "\n".join(f"  - {shown[:120]}" for shown in list(yours.values())[:8]))
            moved = _await_step(context, page, sig, adapter, before_pages, wait * 60, poll_seconds)
        else:
            nxt.click()
            moved = _await_step(context, page, sig, adapter, before_pages, 30, poll_seconds)
            if moved is None:
                shown = visible_errors(form)
                # what helper itself couldn't fill on this page (Disney, 2026-12-02: the page refused Next and showed
                # no error, so the message named nothing to look at)
                # with the reason, numbers masked (IBM's school country failed six times with no reason shown,
                # 2026-12-26)
                failed = [r.label + (" (" + re.sub(r"[0-9]", "#", r.detail)[:140] + ")" if r.detail else "")
                          for r in results if not r.ok][-6:]
                try:  # the page as it refused Next, for tuning (Disney's pick-list read as a text box, 2026-12-02)
                    (folder / "form_page_stalled.html").write_text(page.content(), encoding="utf-8")
                except Exception:
                    pass
                _say("The form didn't go on to its next page" + (": it shows " + "; ".join(_clip(e) for e in shown[:3])
                                                                 if shown else "")
                     + (". helper couldn't fill: " + "; ".join(_clip(f, 320) for f in failed) if failed else "")
                     + ". Fix it in the window yourself and click Next; helper continues on the next page.")
                moved = _await_step(context, page, sig, adapter, before_pages, wait * 60, poll_seconds)
        if moved is None:
            break
        if moved is not page:
            _say("The form's next page opened in a new window; helper follows it there.")
            page = moved
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        found = (getattr(adapter, "step_form", None) or adapter.find_form)(page, timeout_ms=15000)
        if found is None:
            _say("helper couldn't read the form's next page. Finish it in the window yourself; helper watches for the "
                 "confirmation and logs it.")
            break
        form = found
        if adapter.is_confirmation(page, form):
            break
        actx = actx or _context(paths, cfg, state.run_id, job)
        actx.approved = _approved(paths)
        stop = False
        for _ in range(FORM_PAGES):
            current = plan_answers(_settled_questions(adapter, form, page), actx).answers
            _job_rows(paths, cfg, state.run_id, current)
            _keep_shown(adapter, form, current)
            here = adapter.form_signature(page)
            _ask_claude_midfill(paths, state, job, current, lambda here=here: adapter.form_signature(page) != here,
                                wait * 60, poll_seconds)
            if adapter.form_signature(page) == here:
                break
            # Vatsal went on in the window while helper waited for Claude (BioMarin's Jobvite EEO page, 2026-12-10):
            # these answers belong to a page that's gone, and filling them came back "field not found" seven times.
            # Read the page in front now instead.
            current = []
            found = (getattr(adapter, "step_form", None) or adapter.find_form)(page, timeout_ms=15000)
            if found is not None:
                form = found
            if found is None or adapter.is_confirmation(page, form):
                stop = True
                break
        if stop:
            break
        if not cfg.drafts_need_review:  # Vatsal, 2026-11-15: Claude's drafts need no review
            for a in current:
                if a.status == "needs_review" and a.source.startswith("Claude"):
                    a.status = "approved"
        # what an earlier window of this run planned for the same boxes makes way: kept beside the new answers, Advantive's
        # plan held every question twice (2027-01-01), and an old blank would still count as unanswered
        fresh = {(a.field, _norm_label(a.label)) for a in current}
        plan.answers[:] = [a for a in plan.answers if (a.field, _norm_label(a.label)) not in fresh] + current
        write_json(folder / PLAN, plan.model_dump(mode="json"))
        _say(f"Next page: filling {sum(a.kind not in ('skip', 'unknown') for a in current)} question(s).")
        results += adapter.fill_form(form, current, pdf, country=profile.tier1.address.country,
                                     city=profile.tier1.address.city, pause=make_pause(cfg))
        if site_kind(getattr(job, "ats", "") or "") == "generic":
            # a question an answer draws below it, on a later page too: Disney's "If no, please select the answer
            # that best describes you" showed after the student visa answer and stayed empty (2026-12-22)
            again = _shown_again(adapter, form, plan.answers, current)
            if again:
                # planned by an earlier fill of this run, so not new: Chartway's Race shows only after Ethnicity is
                # picked, and a refill left it empty and stalled on the EEO page (2026-12-25)
                _say(f"{len(again)} question(s) planned earlier appeared on this page; filling them.")
                current.extend(again)
                results += adapter.fill_form(form, again, pdf, country=profile.tier1.address.country,
                                             city=profile.tier1.address.city, pause=make_pause(cfg))
            for _ in range(2):
                late = _plan_live(paths, cfg, state, job, page, form, adapter, wait, poll_seconds,
                                  known=frozenset(a.field for a in plan.answers)
                                  | frozenset(_norm_label(a.label) for a in plan.answers))
                if not late:
                    break
                plan.answers.extend(late)
                write_json(folder / PLAN, plan.model_dump(mode="json"))
                _say(f"{len(late)} more question(s) appeared on this page after those answers; filling them.")
                results += adapter.fill_form(form, late, pdf, country=profile.tier1.address.country,
                                             city=profile.tier1.address.city, pause=make_pause(cfg))
    return page, form, results


def _shown_again(adapter: Any, form: Any, planned: list[PlannedAnswer],
                 current: list[PlannedAnswer]) -> list[PlannedAnswer]:
    """Answers an earlier fill of this run planned whose question now shows on this page (same box and label) and
    that this page's plan doesn't hold: the last one planned for each box."""
    try:
        here = {(q.field_name, _norm_label(q.label)) for q in adapter.discover(form)}
    except Exception:
        return []
    mine = {a.field for a in current}
    found: dict[str, PlannedAnswer] = {}
    for a in planned:
        if a.field in mine or (a.field, _norm_label(a.label)) not in here:
            continue
        if a.kind in ("skip", "unknown") or (a.value is None and a.type != "file"):
            continue
        found[a.field] = a
    return list(found.values())


SETTLE_SECONDS = 8.0


def _settled_questions(adapter: Any, form: Any, page: Any, seconds: float = SETTLE_SECONDS,
                       poll_ms: int = 700) -> list[Any]:
    """A new step's questions once they stop arriving: Disney's last page drew its questions a moment after its
    address changed, helper read none of them, and the College Program, housing, academic level and student visa
    questions stayed empty (2026-12-22). Read until three reads in a row find the same questions (some arrive in
    two waves), or time runs out."""
    deadline = time.monotonic() + seconds
    last: Optional[list[str]] = None
    same = 0
    while True:
        found = adapter.discover(form)
        keys = [getattr(q, "field_name", "") for q in found]
        same = same + 1 if keys == last else 0
        if (found and same >= 2) or time.monotonic() > deadline:
            return found
        last = keys
        try:
            page.wait_for_timeout(poll_ms)
        except Exception:
            return found


def _norm_label(label: str) -> str:
    """A question's label for comparing two reads of one form: the live page may number its boxes differently."""
    return "label:" + " ".join(re.sub(r"[^a-z0-9]+", " ", (label or "").lower()).split())


def _plan_live(paths: Paths, cfg: Config, state: Any, job: Job, page: Any, form: Any, adapter: Any, wait: float,
               poll_seconds: float, known: frozenset[str] = frozenset()) -> list[PlannedAnswer]:
    """Plan the questions of the form in front of helper, asking Claude for what the rules can't answer. Fields in
    `known` were planned already and are left out."""
    found = _unplanned(adapter.discover(form), known)
    if not found:
        return []
    actx = _context(paths, cfg, state.run_id, job)
    actx.approved = _approved(paths)
    current = plan_answers(found, actx).answers
    _job_rows(paths, cfg, state.run_id, current)
    if not current:
        return []
    _graduated_last(current)
    _keep_shown(adapter, form, current)
    here = adapter.form_signature(page)
    _ask_claude_midfill(paths, state, job, current, lambda: adapter.form_signature(page) != here, wait * 60,
                        poll_seconds)
    if not cfg.drafts_need_review:  # Vatsal, 2026-11-15: Claude's drafts need no review
        for a in current:
            if a.status == "needs_review" and a.source.startswith("Claude"):
                a.status = "approved"
    return current


def _unplanned(found: list[FormQuestion], known: frozenset[str]) -> list[FormQuestion]:
    """The questions whose field and label weren't planned yet. A school row's box is asked even when his address has a
    box with its label: Paylocity's resume reader put Northeastern in "Boston" and helper set only the state, so the form
    said "Boston, WA" (SetPoint, 2027-01-01). A job row's stays out, or his home address would go into it."""
    return [q for q in found if q.field_name not in known
            and (_norm_label(q.label) not in known or _PAYLOCITY_ROW_RE.match(q.field_name))]


def _graduated_last(answers: list[PlannedAnswer]) -> None:
    """Paylocity's "Did you Graduate?" goes after its row's other boxes: a "No" hides the degree and its date, and the
    form kept the resume reader's "Other" for his master's (SetPoint, 2027-01-01)."""
    answers.sort(key=lambda a: ".didYouGraduate." in a.field)


def _paycor_prescreen(paths: Paths, cfg: Config, state: Any, job: Job, page: Any, adapter: Any, wait: float,
                      poll_seconds: float) -> Optional[bool]:
    """Paycor's Yes/No questions before its form (DRC, Covation Global, 2026-12-26), answered by the rules and Claude,
    then Continue. None: no such step. False: left to Vatsal in the window (an answer missing, or the page refused)."""
    find = getattr(adapter, "paycor_prescreen", None)
    questions = find(page) if find else []
    if not questions:
        return None
    found = [FormQuestion(label=q["text"], field_name=f"paycor:{q['yes'].removeprefix('y_')}", type="radio",
                          options=["Yes", "No"], required=True) for q in questions]
    actx = _context(paths, cfg, state.run_id, job)
    actx.approved = _approved(paths)
    current = plan_answers(found, actx).answers
    _ask_claude_midfill(paths, state, job, current, lambda: not find(page), wait * 60, poll_seconds)
    answers = [a.value for a in current]
    missing = [q["text"] for q, v in zip(questions, answers) if v not in ("Yes", "No")]
    if missing:
        _say("Paycor asks these before its form, and helper has no answer for them: " + "; ".join(missing[:4])
             + ". Answer them in the window and click Continue; helper fills the form after.")
        return False
    _say(f"Paycor's {len(questions)} question(s) before its form: "
         + "; ".join(f"{_clip(q['text'])} -> {v}" for q, v in zip(questions, answers)) + ". Continuing.")
    if not adapter.answer_paycor_prescreen(page, questions, answers):
        _say("Paycor didn't take those answers or its Continue. Finish that step in the window; helper fills the form "
             "after.")
        return False
    return True


def _keep_shown(adapter: Any, form: Any, answers: list[PlannedAnswer]) -> None:
    """A required question the rules can't answer whose box the page already filled keeps what it shows, and isn't
    asked of Claude: IBM's Avature filled Country and State from his account ("Country * United States"), and
    Cornerstone filled 105 "Skill / Certification" rows and the job rows from the resume, and helper asked about every
    one of them (2026-12-25)."""
    unknown = [a for a in answers if a.kind == "unknown" and a.required and a.type != "file"]
    shows = getattr(adapter, "shows_answer", None)
    if not unknown or shows is None:
        return
    for a in unknown:
        if shows(form, a.field):
            a.kind, a.value, a.status, a.note = "skip", None, "ready", "the page already shows an answer"


def _await_form(page: Any, adapter: Any, seconds: float, poll: float) -> tuple[Any, Optional[Any]]:
    """The page and application form once Vatsal has signed in, in this window or a tab it opened. No form when it
    never showed or the window was closed."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            pages = [p for p in page.context.pages if not p.is_closed()]
        except Exception:
            return page, None
        if not pages:
            return page, None
        for p in reversed(pages):  # the newest tab first: a sign-in can open the form in one
            try:
                wall = getattr(adapter, "login_wall", None)
                if wall is not None and wall(p):
                    continue
                form = adapter.find_form(p, timeout_ms=1000)
            except Exception:
                continue
            if form is not None and adapter.discover(form):
                return p, form
        time.sleep(poll)
    return page, None


def _await_step(context: Any, page: Any, sig: str, adapter: Any, before_pages: list[Any], seconds: float,
                poll: float) -> Optional[Any]:
    """The page showing the form's next step: a window it opened, or this page with a different form. None when
    nothing moved in time or the window was closed."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        fresh = [p for p in context.pages if p not in before_pages and not p.is_closed()]
        if fresh:
            return fresh[-1]
        if page.is_closed():
            return None
        try:
            if adapter.form_signature(page) != sig:
                return page
        except Exception:
            pass
        time.sleep(poll)
    return None


def _submit_watcher(adapter: Any, submit_seen: dict[str, bool], folder: Path) -> Callable[[Any], None]:
    """Counts the site's submit request, and notes which request it was in submit_requests.log: three Illumio forms
    were logged as submitted while their screenshots showed the form untouched (2026-11-23), and nothing said which
    request had counted."""
    submits = getattr(adapter, "submits", None)  # Handshake sends everything to one address: the request says what it is

    def watch(req: Any) -> None:
        if submits(req) if submits is not None else adapter.is_submit_request(req.url, req.method):
            submit_seen["value"] = True
            try:
                with (folder / "submit_requests.log").open("a", encoding="utf-8") as log:
                    log.write(f"{datetime.now().isoformat(timespec='seconds')} {req.method} {req.url}\n")
            except OSError:
                pass
    return watch


def _auto_blockers(paths: Paths, cfg: Config, folder: Path, job: Job, plan: AnswerPlan, results: list[Any], page: Any,
                   form: Optional[Any], adapter: Any, seen: dict[str, bool]) -> list[str]:
    """Spec 10.5: the reasons helper must not submit this run by itself (none means it may)."""
    from .tracker.commands import open_db

    if site_kind(job.ats) == "generic":  # Vatsal, 2026-11-16: company sites submit once everything is filled
        reasons = []
        unknown = [a for a in plan.answers if a.required and a.kind in ("unknown", "skip")]
        read = getattr(adapter, "DISCOVER_JS", None)
        here: Optional[set[str]] = None
        if form is not None and read is not None:
            try:
                here = {" ".join((f.get("label") or "").lower().split()) for f in form.evaluate(read)}
            except Exception:
                here = None
        if here is not None:
            # a question on a page the site already took Next on was answered there: Siemens's citizenship box came
            # filled from his account but read as unanswered, and held the finished last page for him (2026-12-25)
            unknown = [a for a in unknown if " ".join(a.label.lower().split()) in here]
        empty = [a.label[:60] for a in unknown]
        # the form's own required fields, read live: a plan with no questions finds nothing missing (Serko's Workable
        # form, 2026-11-24: helper filled nothing and clicked Submit)
        live = getattr(adapter, "empty_required", None)
        live_empty = live(form) if form is not None and live is not None else None
        failed = [r for r in _settled(results)
                  if not r.ok and (_required(plan, r.field) or r.field.startswith(SECTION_ENTRIES))]
        if here is not None:
            # an earlier step's answer looked for on a later step: Cornerstone's last step (step 8 of 8) holds no
            # boxes, and the earlier steps' Phone, Institution and Degree, "field not found on the page", held it
            # for him though the site had taken every step (Chartway, 2026-12-25)
            failed = [r for r in failed if "not found" not in (r.detail or "")
                      or " ".join(r.label.lower().split()) in here]
        if live_empty is not None:
            # an upload the page shows as done isn't empty: Dover's resume box named VatsalPatel_Resume.pdf though
            # helper's own upload timed out, and the finished form waited for him (Incepta, 2026-12-25)
            files = {a.field for a in plan.answers if a.type == "file"}
            shown = {re.sub(r"[\s*]+", " ", label).strip().lower() for label in live_empty}
            failed = [r for r in failed
                      if r.field not in files or re.sub(r"[\s*]+", " ", r.label).strip().lower() in shown]
        empty += [r.label[:60] for r in failed]
        if live_empty is not None:
            empty += [label[:60] for label in live_empty]
        if empty:
            reasons.append("required fields still empty: " + "; ".join(dict.fromkeys(empty)))
        if not any(r.ok and r.value not in (None, "") for r in results):
            reasons.append("helper filled nothing on this form")
        errors = errors_after_leaving(form) if form is not None else ["helper couldn't find the form"]
        if errors:
            reasons.append("the form shows errors: " + "; ".join(_clip(e) for e in errors[:3]))
        if form is None or len(adapter.submit_buttons(form)) != 1:
            turned_off = getattr(adapter, "disabled_submit_buttons", None)
            if form is not None and turned_off and not adapter.submit_buttons(form) and turned_off(form):
                reasons.append("the form's Submit button is still turned off, so the site wants something more (a "
                               "field it marks, or an upload still processing)")
            else:
                reasons.append("helper couldn't find exactly one Submit button")
        if _robot_check(page):  # rule 6: the box is Vatsal's (Actfore's BambooHR, 2026-12-15)
            reasons.append("a CAPTCHA or verification step appeared")
        return reasons

    conn = open_db(paths, cfg)
    try:
        clean = clean_review_runs(conn, job.ats)
    finally:
        conn.close()
    eligibility = read_json(folder / "eligibility.json") if (folder / "eligibility.json").is_file() else {}
    gate = Gate(ats=job.ats, clean_runs=clean, min_clean_runs=cfg.auto_submit_min_clean_runs, answers=plan.answers,
                results=results, eligibility=eligibility, captcha_seen=seen["captcha"] or _robot_check(page),
                page_errors=visible_errors(form) if form is not None else ["helper couldn't find the form"],
                has_submit_button=hasattr(adapter, "submit") and form is not None)
    return blockers(gate)


# --------------------------------------------------------------------------- multi-page flows (Workday)


def _fill_flow(paths: Paths, cfg: Config, state: Any, job: Job, pdf: Path, adapter: Any, profile: Profile, wait: float,
               headless: Optional[bool], poll_seconds: float, mode: str = "review", *,
               vatsal_submit: bool = False) -> FillOutcome:
    """Fill a form that spans several pages. Questions are planned page by page; written answers are drafted by Claude
    while the window stays open; the flow ends on the site's Review page, and Vatsal submits."""
    folder = run_dir(paths, state.run_id)
    actx = _context(paths, cfg, state.run_id, job)
    work, schools = _history(paths, cfg, state, folder, profile)
    planned: list[PlannedAnswer] = []

    def plan_page(questions: list[Any]) -> list[PlannedAnswer]:
        actx.approved = _approved(paths)  # what this fill remembered on earlier pages counts here too
        answers = plan_answers(questions, actx).answers
        planned.extend(answers)
        write_json(folder / PLAN, AnswerPlan(answers=planned).model_dump(mode="json"))
        return answers

    def ask_claude(answers: list[PlannedAnswer], moved_on: Any) -> None:
        _ask_claude_midfill(paths, state, job, answers, moved_on, wait * 60, poll_seconds)
        if not cfg.drafts_need_review:  # Vatsal, 2026-11-15: Claude's drafts need no review
            for a in answers:
                if a.status == "needs_review" and a.source.startswith("Claude"):
                    a.status = "approved"
        write_json(folder / PLAN, AnswerPlan(answers=planned).model_dump(mode="json"))

    go_flag = folder / "go_on"

    def go_on() -> bool:
        if go_flag.exists():
            go_flag.unlink()
            return True
        return False

    submit_seen = {"value": False}
    pauses: list[str] = []

    def say(text: str) -> None:  # pauses for Vatsal keep the run from counting as clean (spec 10.5)
        if any(w in text for w in ("yourself", "didn't accept", "CAPTCHA", "Paused", "verification", "ran out")):
            pauses.append(text.splitlines()[0][:120])
        _say(text)

    if mode == "auto" and job.ats in UNIVERSITY:
        mode = "review"  # nothing to say: Submit there is never helper's
    elif mode == "auto" and job.ats == "successfactors":
        _say("Auto-submit: helper clicks SuccessFactors' Apply once the draft is saved and nothing is missing (Vatsal, "
             "2026-12-23).")
    elif mode == "auto" and job.ats in REVIEW_ONLY:
        _say(f"Auto-submit is off for this run: {REVIEW_ONLY[job.ats]}.")
    with _flow_browser(paths, cfg, job, headless) as context:
        page = context.pages[0] if context.pages else context.new_page()
        page.on("request", _submit_watcher(adapter, submit_seen, folder))
        hops: list[str] = []  # every address the window's navigations went through, redirects too
        page.on("request", lambda req: hops.append(req.url) if req.is_navigation_request() else None)
        start = getattr(adapter, "start_url", None)  # iCIMS: the posting, then its Apply button (2026-11-28)
        page.goto((start(job) if start else None) or job.apply_url or job.url, wait_until="domcontentloaded")
        if job.ats == "workday":
            from .adapters import workday_page

            workday_page.DEBUG_DIR = folder
            if workday_page.went_down(hops + [page.url]):
                return _site_down(paths, cfg, state, "Workday is down for maintenance (it sends the posting to its "
                                                     "outage page)")
        if job.ats == "oracle":
            from .adapters import oracle

            oracle.DEBUG_DIR = folder
        if job.ats == "successfactors":
            from .adapters import successfactors

            successfactors.DEBUG_DIR = folder
        if job.ats == "handshake":
            from .adapters import handshake

            handshake.DEBUG_DIR = folder
        flow = adapter.FlowContext(
            company=job.company, plan=plan_page, ask_claude=ask_claude, resume_pdf=pdf, work=work, schools=schools,
            skills=_resume_skills(folder), certifications=_certifications(paths) if cfg.fill_certifications else [],
            websites=[profile.tier1.linkedin_url, profile.tier1.github_url, profile.tier1.portfolio_url],
            say=say, pause=make_pause(cfg), credentials=_credentials(paths, job.ats, job),
            has_account=(_has_workday_account(paths, cfg, state, job) if job.ats == "workday"
                         else _has_sf_account(paths, job) if job.ats == "successfactors" else False), go_on=go_on,
            # a university site's sign-in codes (SSO, Duo) are never helper's
            from_email=mailcodes.fetcher(paths, job.company, say) if job.ats not in UNIVERSITY else None,
            on_account=lambda kind: _note_account(paths, job),
            applicant={"first": profile.tier1.first_name or "", "last": profile.tier1.last_name or "",
                       "country": profile.tier1.address.country or "", "phone": profile.tier1.phone or ""},
            wait_seconds=wait * 60,
            poll_seconds=poll_seconds,
            confirm_email=mailcodes.applied_checker(paths, job.company, job.role_title, time.time()),
            transcripts=transcripts_wanted(paths, profile, job),
        )
        if job.ats == "successfactors":  # the account by the site's own company id too (BMW, 2027-01-01)
            flow.knows_site = lambda key: _sf_site_account(paths, key)
            flow.note_site = lambda key, long: _note_sf_site(paths, key, long)
        # whose resume and letter the account last got: the next application starts with them (BMW, CORSAIR, 2027-01-01)
        flow.is_own_file = lambda account, kind, path: _is_own_file(paths, cfg, state.run_id, account, kind, path)
        flow.note_file = lambda account, kind, path: _note_file(paths, cfg, state.run_id, account, kind, path)
        def his_answers(answers: list[PlannedAnswer]) -> None:  # the next form that asks the same gets his answer
            write_json(folder / PLAN, AnswerPlan(answers=planned).model_dump(mode="json"))
            if remember(paths, answers):
                _say("helper remembers what you answered in the window, for the next form that asks: "
                     + "; ".join(a.label for a in answers))

        flow.his_answers = his_answers
        flow.posting = job.url or ""  # Handshake's sign-in pages don't say which posting they lead to
        # SuccessFactors clicks Apply itself once the draft is saved and nothing is missing (Vatsal, 2026-12-23: "if
        # the draft is saved successfully, click apply automatically without waiting for me"); once per run (rule 10:
        # mode is "review" when an earlier fill already clicked)
        sf_auto = job.ats == "successfactors" and mode == "auto"
        if vatsal_submit or sf_auto:  # a site that otherwise stops at Submit for him (Oracle) clicks it once (2026-12-07)
            def clicked() -> None:
                _note_submit_click(paths, state)
                submit_seen["value"] = True

            flow.submit, flow.on_submit_click = True, clicked
        try:
            result = adapter.run_flow(page, flow)
        except Exception as exc:
            if not window_closed(exc):
                raise
            # the window was closed while the flow waited for Vatsal (Constellation, Sheetz and Epsilon, 2026-11-20):
            # the list says so instead of its last "Paused for you", and a submit request seen first is unverified
            return _log_outcome(paths, cfg, state, "unverified" if submit_seen["value"] else "closed", None, [],
                                ats=job.ats, problems=pauses + ["the window was closed"])
        _snapshot(page, None, folder / "filled.png")
        write_json(folder / "fill_log.json", [vars(r) for r in result.results])
        if getattr(result, "closed", None):  # nothing to fill or send: the window closes now, not after a day
            return _posting_closed(paths, cfg, state, result.closed, result.results)
        if getattr(result, "applied", None):  # he applied to this posting there himself
            return _applied_already(paths, cfg, state, job, result.applied)
        if getattr(result, "down", False) and not any(r.ok for r in result.results):
            return _site_down(paths, cfg, state, "Workday is down (its 'currently unavailable' page)")
        _record_status(paths, cfg, state, "filled")
        set_step(state, "fill", "done", f"{sum(r.ok for r in result.results)} field(s) filled"
                                        + ("; stopped on the Review page" if result.reached_review else ""))
        save_state(paths, state)
        _say(_flow_summary(result, planned, wait, job.ats))
        submitted_by_helper = bool((vatsal_submit or sf_auto) and submit_seen["value"])  # the adapter's own click
        if mode == "auto" and job.ats not in REVIEW_ONLY and hasattr(adapter, "submit_review") and not submitted_by_helper:
            reasons = _flow_blockers(paths, cfg, folder, job, planned, result, page, adapter, pauses)
            if reasons:
                _say("Auto-submit is off for this run, so it waits on the Review page for you. Why:\n"
                     + "\n".join(f"  - {r}" for r in reasons))
            else:
                _say("Auto-submit: every condition holds. Clicking Submit once; helper never retries.")
                _note_submit_click(paths, state)
                submitted_by_helper = bool(adapter.submit_review(page))
                if submitted_by_helper:
                    submit_seen["value"] = True
                else:
                    _say("helper couldn't click Submit after all: submit it yourself on the Review page.")
        outcome = _wait_for_submit(page, adapter, submit_seen, wait, poll_seconds, None,
                                   confirm_email=mailcodes.applied_checker(paths, job.company, job.role_title,
                                                                           time.time()))
        shot = None
        if outcome in ("confirmed", "unverified"):
            shot = folder / "confirmation.png"
            if not _snapshot(page, None, shot):
                shot = None
    return _log_outcome(paths, cfg, state, outcome, shot, result.results, ats=job.ats,
                        mode="auto" if submitted_by_helper else "review",
                        problems=run_problems(result.results, False, pauses + ([] if result.reached_review else
                                                                                ["stopped before the Review page"])))


def _flow_browser(paths: Paths, cfg: Config, job: Job, headless: Optional[bool]) -> Any:
    """The browser a page-by-page fill works in: helper's own window, or, for a university site, a tab of helper's own in the
    browser he signed in to (only that tab is closed at the end)."""
    if job.ats in UNIVERSITY:
        from . import university

        return university.tab(paths, cfg)
    return browser_session(paths, cfg, headless=headless)


def _applied_already(paths: Paths, cfg: Config, state: Any, job: Job, when: str) -> FillOutcome:
    """The site says he already applied to this posting (Handshake's "Applied on December 15, 2026"): the run's own
    application takes that day and counts as applied, unless the tracker has the posting already."""
    from .ats import normalize_url
    from .tracker import repo
    from .tracker.commands import export_csv, open_db, push_one
    from .hunt import on_fill_outcome

    try:
        day = datetime.strptime(when, "%B %d, %Y").date().isoformat()
    except ValueError:
        day = date.today().isoformat()
    site = MULTI_PAGE.get(job.ats, job.ats)
    notion = ""
    conn = open_db(paths, cfg)
    try:
        link = normalize_url(job.url)
        known = next((r for r in conn.execute("SELECT id, job_url, status FROM applications WHERE id != ?",
                                              (state.application_id or -1,))
                      if link and normalize_url(r["job_url"]) == link and r["status"] not in ("drafted", "filled", "skipped",
                                                                                              "failed")), None)
        if state.application_id:
            if known is not None:
                repo.set_status(conn, state.application_id, "skipped",
                                note=f"the same posting as #{known['id']}, which he applied to on {day}")
            else:
                repo.set_status(conn, state.application_id, "applied", note=f"{site} shows he applied on {day}")
                repo.update(conn, state.application_id, date_applied=day)
        conn.commit()
        if state.application_id and known is None:
            notion = push_one(paths, conn, state.application_id)
        export_csv(conn, paths.exports / "applications.csv")
    finally:
        conn.close()
    on_fill_outcome(paths, cfg, state.run_id, state.application_id, "confirmed")  # off the job hunt's list
    set_step(state, "submit", "done", f"{site} shows he applied on {day}")
    save_state(paths, state)
    logged = f"It's in the tracker as #{known['id']}." if known is not None else f"Logged as applied that day. {notion}"
    return FillOutcome("applied", f"{site} shows that you already applied to this posting on {day}: nothing was filled or "
                                  f"sent now. {logged}".rstrip())


def _posting_closed(paths: Paths, cfg: Config, state: Any, words: str, results: list[Any], *,
                    quoted: bool = True) -> FillOutcome:
    """The employer took the posting down (HPE, 2026-11-19): the application is marked skipped and leaves the job
    hunt's list. `words` are the site's own, or (quoted=False) helper's description of what it saw."""
    from .hunt import on_fill_outcome
    from .tracker import repo
    from .tracker.commands import open_db

    why = f"the site says '{words}'" if quoted else words
    note = f"posting closed: {why}; nothing was sent"
    if state.application_id:
        conn = open_db(paths, cfg)
        try:
            repo.set_status(conn, state.application_id, "skipped", note=note)
            conn.commit()
        finally:
            conn.close()
    on_fill_outcome(paths, cfg, state.run_id, state.application_id, "posting_closed", note)
    set_step(state, "submit", "skipped", note)
    save_state(paths, state)
    return FillOutcome("skipped", f"Nothing was sent: this posting is closed ({why}). The "
                                  "application is marked skipped and is off the job hunt's list.", results)


def _site_down(paths: Paths, cfg: Config, state: Any, why: str) -> FillOutcome:
    """The site itself is down (Workday's maintenance on a Friday night, 2026-12-04): nothing was filled or sent, the
    window closes, and the posting stays on the job hunt's list for a later session to fill."""
    from .hunt import on_fill_outcome

    again = f"helper fill {state.run_id} --keep-open"
    on_fill_outcome(paths, cfg, state.run_id, state.application_id, "site_down",
                    f"not filled yet: {why}. The next session fills it (`{again}`)")
    set_step(state, "fill", "pending", f"not filled: {why}")
    save_state(paths, state)
    return FillOutcome("site_down", f"Nothing was filled or sent: {why}. Run `{again}` again later.")


def _flow_blockers(paths: Paths, cfg: Config, folder: Path, job: Job, planned: list[PlannedAnswer], result: Any,
                   page: Any, adapter: Any, pauses: list[str]) -> list[str]:
    """Why a multi-page run must not submit by itself on the Review page (Workday, Vatsal 2026-11-16): every field
    filled, nothing left for Vatsal, no errors, no eligibility warnings or duplicates. Best guesses don't stop it."""
    from .tracker.commands import open_db

    if not result.reached_review:
        return ["it didn't reach the Review page"]
    conn = open_db(paths, cfg)
    try:
        clean = clean_review_runs(conn, job.ats)
    finally:
        conn.close()
    eligibility = read_json(folder / "eligibility.json") if (folder / "eligibility.json").is_file() else {}
    errors = adapter.page_errors(page) if hasattr(adapter, "page_errors") else []
    if job.ats == "workday":
        # Vatsal, 2026-11-16: on Workday's Review page, submit whether or not he stepped in along the way. Workday only
        # shows Review once every required field is filled; an error on the page or an unclear button still stops it.
        reasons = ["the Review page shows errors: " + "; ".join(_clip(e) for e in errors[:3])] if errors else []
        if not hasattr(adapter, "submit_review"):
            reasons.append("helper can't click this site's Submit button")
        try:
            shown = page.inner_text("body")
        except Exception:
            shown = ""
        missing = resume_missing(result.results, shown)
        if missing:
            reasons.append(missing)
        return reasons
    gate = Gate(ats=job.ats, clean_runs=clean,
                min_clean_runs=cfg.auto_submit_min_clean_runs_by_site.get(job.ats, cfg.auto_submit_min_clean_runs),
                answers=planned, results=result.results, eligibility=eligibility, captcha_seen=False,
                page_errors=errors, has_submit_button=hasattr(adapter, "submit_review"), best_guesses_ok=True)
    reasons = blockers(gate)
    reasons += [f"not filled: {r.label[:70]}" for r in result.results if not r.ok]
    reasons += [f"you had to step in: {p[:90]}" for p in pauses if re.search(r"(?i)answer these|fix it in the window", p)]
    return list(dict.fromkeys(reasons))


def resume_missing(results: list[Any], review_text: str) -> Optional[str]:
    """Why Workday's Review page must not be submitted: the resume upload didn't finish and the page doesn't list the
    file. Caterpillar (2026-12-09) doesn't require a resume, so Review appeared without it and the application went
    with none; four slow uploads (M&T, S&T, Proofpoint, RTX) did finish and showed on Review, so those still go."""
    for r in results:
        if getattr(r, "field", "") != "workday:resume" or getattr(r, "ok", True):
            continue
        name = Path(str(getattr(r, "value", "") or "")).stem
        if not name or name not in (review_text or ""):
            return ("the resume isn't on the Review page (its upload didn't finish): go back to My Experience, upload "
                    f"{getattr(r, 'value', '') or 'the resume'}, then Submit")
    return None


EARLIER_ANSWERS = "claude_answers.json"  # field -> Claude's answer, for this run only


def _label_key(label: str) -> Optional[str]:
    """A question's words, to find Claude's earlier answer when the site numbers its fields anew (Oracle redraws
    the page after Submit, Ralliant 2026-11-19). Short labels ('Please explain') are too common to match by."""
    words = " ".join(re.findall(r"[a-z0-9]+", (label or "").lower()))
    return f"label:{words}" if len(words) >= 25 else None


def _copy_merged(plan: AnswerPlan, answers: list[PlannedAnswer]) -> None:
    by_field = {a.field: a for a in plan.answers}
    for a in answers:
        merged = by_field.get(a.field)
        # a confirmed best guess keeps its value but is settled now (JPMC's race question, asked on every Oracle step
        # while helper's guess and Claude's answer were the same, 2026-11-24)
        if merged is not None and merged.value is not None and (a.value, a.kind) != (merged.value, merged.kind):
            for name in ("value", "kind", "status", "confidence", "source"):
                setattr(a, name, getattr(merged, name))


def _ask_claude_midfill(paths: Paths, state: Any, job: Job, answers: list[PlannedAnswer], moved_on: Any,
                        wait_seconds: float, poll: float) -> None:
    """questions_needed.json -> answers_provided.json while the form stays open. No approval step: Vatsal reviews
    the answers on the site's Review page (Vatsal, 2026-11-14)."""
    folder = run_dir(paths, state.run_id)
    plan = AnswerPlan(answers=[a.model_copy() for a in answers])
    if not plan.open_items():
        return
    # Claude's answers from earlier in this fill: a page Workday made helper fill again asks the same questions
    # (Analog Devices, Kensho, 2026-11-16), so reuse them instead of asking twice
    earlier_file = folder / EARLIER_ANSWERS
    earlier: dict[str, str] = read_json(earlier_file) if earlier_file.is_file() else {}

    def earlier_answer(a: PlannedAnswer) -> Optional[str]:  # by field, or by its wording (fields renumbered)
        key = _label_key(a.label)
        answer = earlier.get(a.field) or (earlier.get(key) if key else None)
        # a box Workday emptied takes numbers only, so words Claude gave it before don't go in again: "Negotiable" in
        # TMNA's "I require a minimum pay of" came back empty twice and the page stopped for Vatsal (2026-12-16)
        if answer is not None and a.type == "number" and not re.search(r"\d", str(answer)):
            return None
        return answer

    reuse = [{"field": a.field, "answer": ans} for a in plan.open_items() if (ans := earlier_answer(a))]
    if reuse and not _merge(plan, {"answers": reuse}):
        _copy_merged(plan, answers)
        plan = AnswerPlan(answers=[a.model_copy() for a in answers])
        if not plan.open_items():
            _say(f"Reusing Claude's earlier answers for {len(reuse)} question(s) on this page.")
            return
    needed = _needed(plan, job, state.options, paths, state.run_id)
    needed["then_run"] = "nothing: `helper fill` is waiting and continues by itself"
    needed["note"] = ("Questions on the open application page. Answer what the master list and the job description "
                      "support; leave out what only Vatsal can answer (he fills those in the window).")
    provided = folder / PROVIDED
    started = time.time()
    write_json(folder / NEEDED, needed)
    _say(f"waiting for Claude: read {rel(paths, folder / NEEDED)} and write {rel(paths, provided)} "
         "(helper fill continues by itself once it's there)")
    seen: Optional[float] = None
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if moved_on():
            _say("You moved on in the window, so helper continues from there.")
            return
        mtime = provided.stat().st_mtime if provided.is_file() else None
        if mtime is not None and mtime >= started - 1 and mtime != seen:
            seen = mtime
            try:
                data = read_json(provided)
            except Exception:
                data = None
            if data is not None:
                problems = _merge(plan, data)
                if not problems:
                    _copy_merged(plan, answers)
                    labels = {a.field: a.label for a in answers}
                    for item in data.get("answers", []):
                        value = item.get("answer")
                        if isinstance(value, list):  # several choices as a list: Vanguard's FINRA exams crashed here
                            value = "; ".join(str(v) for v in value if v is not None)  # (2026-12-18), as _merge joins them
                        if item.get("field") and str(value or "").strip():
                            earlier[item["field"]] = value
                            if key := _label_key(labels.get(item["field"], "")):
                                earlier[key] = value
                    write_json(earlier_file, earlier)
                    saved = remember(paths, [a for a in answers if a.status == "needs_review"])
                    _say("Claude's answers are in; filling them." + (f" Remembered {saved} for later postings."
                                                                     if saved else ""))
                    return
                _say("waiting for Claude: fix these answers in " + rel(paths, provided) + ":\n"
                     + "\n".join(f"  {p}" for p in problems))
                plan = AnswerPlan(answers=[a.model_copy() for a in answers])
        time.sleep(poll)
    _say("No answers from Claude in time; those questions are left for you in the window.")


# a label that names no question: Westinghouse's export-control "Make Selection Here" (2026-12-09) answers the
# paragraph above it, so another posting's "Make Selection Here" is a different question
# "Please select one of the options" (Hubbell's SuccessFactors labels, 2026-12-26: its Yes was saved and would have
# answered the next form's sponsorship question)
_GENERIC_LABEL_RE = re.compile(r"(?i)^\W*(make (a |your )?selection( here)?|(please )?(select|choose)( one( of the (options?"
                               r"|following))?| an option| an answer| here| from (the )?(list|options|below)| below)?"
                               r"|answer|response|your answer)\W*$"
                               # a field's code name standing in for a label: Paycor's pay-period radio was saved as
                               # "gnewton_section_40_question_60_answer" = Yearly (Dallas Mavericks, 2026-12-23)
                               r"|^\s*[A-Za-z]*[_\d][\w.:-]*\s*$")


# a list named by its section or the value it shows, not by a question: Spectrum Brands' state list was headed "United
# States", so "United States" = Washington was saved and almost went into Pinpoint's Country box (Wolverine, 2027-01-01)
def _names_only_a_country(label: str) -> bool:
    from .answers import _OTHER_COUNTRIES

    words = " ".join(re.findall(r"[a-z]+", label.lower()))
    return bool(re.fullmatch(r"(the )?(united states( of america)?|u ?s( ?a)?)", words)) or words in _OTHER_COUNTRIES


_PLACE_BOUND_RE = re.compile(r"(?i)\bcommutable\b|\bwithin\s+(a\s+)?\d+\s*(-|\s)?miles?\b|\b(do|does) you (currently )?live "
                             r"(in|near|within|around)\b|\b(local|nearby) to\b")


# an answer true for one city: "I do not live in Chicago but am willing to relocate" (Wolverine, 2027-01-01) would also
# fit the next form's "I do not live in <its city> but..."
_PLACE_ANSWER_RE = re.compile(r"(?i)\b(live|living|reside|located|based)\s+(in|near|within|outside)\b")


# "Did you attach your application task/adidas 1-pager PDF ...?" (adidas, 2027-01-01) is about the files on this form: the
# saved Yes would answer a later form that has none
_THIS_FORM_RE = re.compile(r"(?i)\b(did|have) you (already |also )?(attach|upload|includ|submit|provid)(e|ed)?\b.{0,80}"
                           r"\b(resume|cv|cover letter|transcripts?|pdf|portfolio|documents?|files?|1-pager|samples?|video)\b")


_ONE_ROW_RE = re.compile(r"(?i)^\W*(school|college|university|education|degree|employer|job|employment|work experience)"
                         r"\s*(-|:|\u2013)\s*\w")


_BARE_OPTION_RE = re.compile(r"(?i)^\W*(?:yes|no|none(?: of the above)?|other|n/?a|(?:spring|summer|fall|autumn|winter)\b"
                             r"[\w\s/]*\d{4}|\d{4}(?: or (?:later|earlier))?)\W*$")


def _offers(a: PlannedAnswer, answer: str) -> bool:
    """Whether this question's choices include a remembered answer, every part of it for a pick-several question."""
    parts = [p.strip() for p in answer.split(";") if p.strip()] if a.type == "multi_select" else [answer]
    return not a.options or all(match_option(p, a.options)[1] >= 0.8 for p in parts)


def remember(paths: Paths, answers: list[PlannedAnswer]) -> int:
    """Save answers to choice questions (dropdowns, radios, checkboxes) in data/answers.yaml, so the same question
    is answered the same way on later postings (Vatsal, 2026-11-15). Returns how many were added or changed."""
    import yaml

    from .answers import CHOICE_TYPES, label_pattern, never_remembered
    from .models import ApprovedAnswer

    path = paths.answers
    current = AnswersFile.model_validate(load_yaml(path) or {}) if path.is_file() else AnswersFile()
    changed = 0
    for a in answers:
        if a.type not in CHOICE_TYPES or not a.value or never_remembered(a.key, a.value) or \
                _GENERIC_LABEL_RE.search(a.label):
            continue
        if _names_only_a_country(a.label):
            continue
        if _ONE_ROW_RE.search(a.label) or _row_title(a):
            # one school's or job's box: NYPA's "School - Did you graduate?" No is true of his master's, not of the
            # Bachelor's a later form's row may ask about (2026-12-26)
            continue
        if _THIS_FORM_RE.search(a.label):
            continue
        if _PLACE_BOUND_RE.search(a.label) or _PLACE_ANSWER_RE.search(a.value):
            # "Do you live within a commutable distance (50 miles or less) from the required location?" is true for one
            # posting's office, not the next: a "No" saved from Tactile's Minneapolis form would answer a Seattle one
            # (2026-12-23)
            continue
        bare = " ".join(re.findall(r"\w+", a.label.lower()))
        if bare and bare in {" ".join(re.findall(r"\w+", o.lower())) for o in a.options}:
            # a radio group read by its own first choice: Gusto's sponsorship and work-authorization questions both
            # came out as "Yes" and were saved as the question "Yes", one over the other (Anyware Robotics, 2026-12-24)
            continue
        if a.type == "boolean" and (len(re.findall(r"\w+", a.label)) <= 3 or _BARE_OPTION_RE.search(a.label)):
            # a checkbox labelled only with its choice belongs to a question it doesn't name: Evolv's graduation boxes
            # were saved as "Fall 2027" = Yes and "Spring 2027" = No, which a later availability question would have
            # reused (2026-12-23)
            continue
        hit = next((e for e in current.answers if any(re.search(p, a.label, re.IGNORECASE)
                                                       for p in e.question_patterns)), None)
        if hit is not None:
            # the best of a shorter list doesn't replace it: Elevance's class standing offered "Post Graduate" until
            # its form of 2026-12-31 stopped at Senior
            if hit.answer != a.value and _offers(a, hit.answer):
                hit.answer, hit.approved_on = a.value, date.today().isoformat()
                changed += 1
            continue
        slug = "_".join(re.findall(r"[a-z0-9]+", a.label.lower()))[:60]
        current.answers.append(ApprovedAnswer(id=f"remembered_{slug}", question_patterns=[label_pattern(a.label)],
                                              answer=a.value, approved_on=date.today().isoformat()))
        changed += 1
    if changed:
        header = ("# Approved answers (git-ignored): free text Vatsal approved, and dropdown answers helper remembers so\n"
                  "# the same question gets the same answer on later postings (Vatsal, 2026-11-15).\n")
        body = yaml.safe_dump({"answers": [e.model_dump(exclude_none=True) for e in current.answers]}, sort_keys=False,
                              allow_unicode=True, width=120)
        path.write_text(header + body, encoding="utf-8")
    return changed


def _plain(bullet: str) -> str:
    return " ".join(bullet.replace("**", "").split())


_PARTIAL_LIST_RE = re.compile(r"(?i)^\s*(loading more|load more|more results|searching|no results( found)?|no matches( found)?|type to search)\b")
_ROW_FIELD_RE = re.compile(r"^(generic:\d+)-(\d+)-(\d+)$")
# Paylocity names a school row's boxes educationHistory.<column>.<row> (and txt-educationHistory-<column>-<row>): its
# second row took his master's too, "Northeastern University", Computer Science, May 2027 (Midland, 2026-12-28)
_PAYLOCITY_ROW_RE = re.compile(r"^generic:(?:txt-)?(educationHistory)[.-](\w+)[.-](\d+)$")
# Paylocity's past jobs, workHistory.<column>.<row> and their addresses: its resume reader fills them, and
# generic.job_places and job_details set what it can't know, so they're never questions. PURIS's first row came to Claude
# as six (2027-01-01)
_PAYLOCITY_JOB_RE = re.compile(r"^generic:(?:(?:txt-)?workHistory[.-]\w+[.-]\d+$|public-candidate-work-history-address-\d+-)")
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")


def _resume_jobs(paths: Paths, cfg: Config, run_id: str) -> list[dict[str, Any]]:
    """The tailored resume's jobs, in its order: company, title, start and end ("January 1, 2026"), current, and
    location ("Seattle, WA")."""
    from .validate import load_context

    folder = run_dir(paths, run_id)
    try:
        state = load_state(paths, run_id)
        ctx = load_context(paths, cfg, RunOptions.model_validate(state.options["run"]))
        tailor = read_json(folder / "tailor_output.json")
    except Exception:
        return []

    def day(iso: Optional[str]) -> Optional[str]:
        m = re.match(r"^(\d{4})-(\d{2})$", iso or "")
        return f"{_MONTHS[int(m.group(2)) - 1]} 1, {m.group(1)}" if m else None

    jobs = []
    for e in tailor.get("experience", []):
        item = ctx.master.item(e["entry_id"])
        dates = item.dates
        meta = ctx.meta.experience.get(e["entry_id"])
        jobs.append({"company": item.organization or "", "title": e["title"], "start": day(dates.start if dates else None),
                     "end": day(dates.end if dates else None),
                     "current": bool(dates and (dates.end or "").lower() == "present"),
                     "location": (meta.location if meta else None) or item.location or "",
                     "responsibilities": " ".join(_plain(b) for b in e["bullets"]),
                     "reasonForLeaving": _why_it_ended(e["title"], dates.end if dates else None)})
    return jobs


def _why_it_ended(title: str, end: Optional[str]) -> Optional[str]:
    """A form's "Reason for Leaving" for a job on the resume: an internship ended with its term, and a teaching
    assistant's appointment with the semester, as he answered Pennon and CoxHealth in December 2026. None for a job he
    still has and for any other: that's his to say."""
    ended = re.match(r"^(\d{4})-(\d{2})$", end or "")
    if not ended:
        return None
    if re.search(r"(?i)\bintern(ship)?\b", title):
        return "The internship ended as scheduled."
    if re.search(r"(?i)\bteaching assistant\b", title):
        term = "Spring" if int(ended.group(2)) <= 6 else "Summer" if int(ended.group(2)) <= 8 else "Fall"
        return f"The teaching assistant appointment ended with the {term} {ended.group(1)} semester."
    return None


def _job_rows(paths: Paths, cfg: Config, run_id: str, answers: list[PlannedAnswer]) -> None:
    """A company form's numbered job rows (IBM's Avature: Company, Position title, Start date, End date, "Is current
    position?" as <id>-<column>-<row>) get the tailored resume's jobs in order. Their "Start date" took his
    availability date, January 1, 2027, and IBM refused the page: "The date must be before 26-Dec-2026" (2026-12-25).
    Paylocity's are left out of the plan: see _PAYLOCITY_JOB_RE."""
    answers[:] = [a for a in answers if not _PAYLOCITY_JOB_RE.match(a.field)]
    _titled_rows(paths, cfg, run_id, answers)
    groups: dict[str, list[tuple[int, PlannedAnswer]]] = {}
    for a in answers:
        m = _ROW_FIELD_RE.match(a.field) or _PAYLOCITY_ROW_RE.match(a.field)
        if m:
            groups.setdefault(m.group(1), []).append((int(m.group(3)), a))
    _school_rows(paths, run_id, [g for g in groups.values()
                                 if any(_SCHOOL_LABEL_RE.match(a.label) for _, a in g)
                                 and not any(re.match(r"(?i)\s*(company|employer)\b", a.label) for _, a in g)])
    rows = [g for g in groups.values() if any(re.match(r"(?i)\s*(company|employer)\b", a.label) for _, a in g)]
    if not rows:
        return
    jobs = _resume_jobs(paths, cfg, run_id)
    for group in rows:
        for row, a in group:
            if row >= len(jobs):
                continue
            job, label = jobs[row], a.label.lower()
            value: Optional[str] = None
            if re.match(r"\s*(company|employer)\b", label):
                value = job["company"]
            elif re.search(r"\b(position|job)\s+title\b|^\s*title\b", label):
                value = job["title"]
            elif re.search(r"\bstart\s+date\b", label):
                value = job["start"]
            elif re.search(r"\bend\s+date\b", label):
                value = None if job["current"] else job["end"]
            elif re.search(r"\bcurrent\b", label):
                want = "yes" if job["current"] else "no"
                value = next((o for o in a.options if o.strip().lower() == want), None) if a.options else want.title()
            if value:
                a.kind, a.value, a.key, a.source, a.status = "auto", value, None, "the tailored resume's jobs", "ready"
                a.confidence, a.note = 1.0, None


# Paycor's rows, named by their section's title: "2nd Previous Employer: Start Date", "Graduate School: Major"
_ROW_TITLE_RE = re.compile(r"(?i)^([^:]*\b(?:employer|school|college|university|reference)\b[^:]*): (.+)$")


def _row_title(a: PlannedAnswer) -> Optional[re.Match[str]]:
    return _ROW_TITLE_RE.match(a.label) if a.field.startswith("generic:gnewton_section_") else None


def _titled_rows(paths: Paths, cfg: Config, run_id: str, answers: list[PlannedAnswer]) -> None:
    """Paycor's employer rows get the tailored resume's jobs in order, and its school rows the profile's schools by
    level. Every other box there stays empty: a job or school he doesn't have, pay, supervisors, reasons for leaving, and
    the references, who are other people. The rules had filled them with his own name, home city and availability
    (Fishbeck, 2026-12-31). A required one nobody can derive (the high school's name) is left to him."""
    rows: dict[str, list[tuple[str, PlannedAnswer]]] = {}
    for a in answers:
        if m := _row_title(a):
            rows.setdefault(" ".join(m.group(1).split()), []).append((m.group(2).strip(), a))
    if not rows:
        return
    jobs = _resume_jobs(paths, cfg, run_id) if any(re.search(r"(?i)\bemployer\b", t) for t in rows) else []
    employer = 0
    for title, boxes in rows.items():
        if re.search(r"(?i)\breference\b", title):
            for _, a in boxes:
                _set_row(a, None, "")
        elif re.search(r"(?i)\bemployer\b", title):
            job = jobs[employer] if employer < len(jobs) else None
            employer += 1
            for label, a in boxes:
                _set_row(a, _job_value(label, a, job) if job else None, "the tailored resume's jobs")
    _titled_schools(paths, run_id, {t: b for t, b in rows.items()
                                    if not re.search(r"(?i)\b(employer|reference)\b", t)})


def _set_row(a: PlannedAnswer, value: Optional[str], source: str) -> None:
    """One row box's answer; without one it stays empty, and a required one is left to Vatsal."""
    a.key, a.value, a.status, a.note = None, value, "ready", None
    a.kind = "auto" if value else "unknown" if a.required else "skip"
    a.source, a.confidence = (source, 1.0) if value else ("", 0.0)


def _job_value(label: str, a: PlannedAnswer, job: dict[str, Any]) -> Optional[str]:
    """What one of Paycor's employer boxes holds for a job on the resume; None leaves it empty."""
    from .answers import us_state_name

    place = [p.strip() for p in job["location"].split(",") if p.strip()]
    state = us_state_name(place[1]) if len(place) == 2 else None
    low = label.lower()
    if re.search(r"\b(job|position) title\b|^title\b", low):
        return job["title"] or None
    if re.search(r"\b(employer|company)( name)?\W*$", low):
        return job["company"] or None
    if low.startswith("country"):
        country = "United States" if state else place[-1] if len(place) > 1 else ""
        return next((o for o in a.options if country and o.strip().lower().startswith(country.lower())), None) \
            if a.options else country or None
    if low.startswith("city"):
        return place[0] if place else None
    if low.startswith("state"):  # a job abroad keeps the page's own list, which names no state of his
        want = {state.lower(), place[1].lower()} if state else set()
        return next((o for o in a.options if o.strip().lower() in want), None) if a.options else state
    if "start date" in low:
        return job["start"]
    if "end date" in low:
        return None if job["current"] else job["end"]
    if "current" in low:  # a lone checkbox: unticked says no
        return _option(a, "Yes") if job["current"] else None
    return None


def _titled_schools(paths: Paths, run_id: str, rows: dict[str, list[tuple[str, PlannedAnswer]]]) -> None:
    if not rows:
        return
    schools, grad_date = _profile_schools(paths, run_id)
    graduate = [e for e in schools if re.match(r"(?i)\s*(master|doctor|ph\.?\s?d|m\.?s\b|mba)", e.degree or "")]
    college = [e for e in schools if e not in graduate]
    separate = any(re.search(r"(?i)\bgraduate\b", t) for t in rows)
    for title, boxes in rows.items():
        if re.search(r"(?i)\bhigh school\b", title):
            for label, a in boxes:  # a degree needs one; its name and town aren't in the profile
                finished = schools and re.search(r"(?i)\bgraduated?\b|\bGED\b|\bdiploma\b", label)
                _set_row(a, _option(a, "Yes") if finished else None, "rule: he holds a college degree")
            continue
        if re.search(r"(?i)\b(trade|technical|vocational|business school)\b", title):
            here = []
        elif re.search(r"(?i)(?<!under)(?<!under-)\bgraduate\b", title):
            here = graduate[:1]
        else:  # with a Graduate School section beside it, "College or University" is the Bachelor's
            here = college[:1] if separate else schools[:1]
        for label, a in boxes:
            whole, a.source = a.label, ""
            if here:
                a.label = label
                _fill_school_rows([[(0, a)]], here, grad_date)
                a.label = whole
            if not a.source:
                _set_row(a, None, "")


def _option(a: PlannedAnswer, want: str) -> Optional[str]:
    """The choice that says just this, or the word itself in a box without choices."""
    if not a.options:
        return want
    return next((o for o in a.options if re.sub(r"\W", "", o).lower() == want.lower()), None)


_SCHOOL_LABEL_RE = re.compile(r"(?i)\s*(?:name of (?:the )?)?(university|school|college|institution)\b")


def _school_rows(paths: Paths, run_id: str, groups: list[list[tuple[int, PlannedAnswer]]]) -> None:
    """A company form's numbered school rows (IBM's Avature: Degree name, Type of Degree, University, Start Date,
    End date, Completed? as <id>-<column>-<row>) get the profile's schools in order. Each row took his master's
    degree and his availability date, so the University of Mumbai row read "Master of Science, Northeastern
    University" (2026-12-25)."""
    if not groups:
        return
    schools, grad_date = _profile_schools(paths, run_id)
    if schools:
        _fill_school_rows(groups, schools, grad_date)


def _profile_schools(paths: Paths, run_id: str) -> tuple[list[Any], str]:
    """The profile's schools and this run's graduation date; none when either can't be read."""
    try:
        profile = Profile.model_validate(load_yaml(paths.profile))
        run = RunOptions.model_validate(load_state(paths, run_id).options["run"])
    except Exception:
        return [], ""
    return list(profile.education), run.grad_date


def _fill_school_rows(groups: list[list[tuple[int, PlannedAnswer]]], schools: list[Any], grad_date: str) -> None:
    from .answers import us_state_name

    def month(text: Optional[str], short: bool = False) -> Optional[str]:
        from .dates import parse_month_year

        my = parse_month_year(text or "")
        if not my:
            return None
        return f"{_MONTHS[my.month - 1]} {my.year}" if short else f"{_MONTHS[my.month - 1]} 1, {my.year}"

    def option(options: list[str], *patterns: str) -> Optional[str]:
        return next((o for pat in patterns for o in options if re.search(pat, o, re.I)), None)

    for group in groups:
        for row, a in group:
            label = a.label.lower()
            value: Optional[str] = None
            skip = False
            if row < len(schools):
                ed = schools[row]
                end = grad_date if ed.end == "per_run" else ed.end
                done = month(end) is not None and ed.end != "per_run"
                short = "educationHistory" in a.field  # Paylocity's month boxes take "May 2027"
                place = [p.strip() for p in (getattr(ed, "location", None) or "").split(",") if p.strip()]
                us = len(place) == 2 and bool(us_state_name(place[1]))
                if re.search(r"\bschool\s+type\b|\btype\s+of\s+(school|institution)\b", label):
                    # a longer list has "Community College" before "College / University", and both his universities
                    # got it (SetPoint's Paylocity form, 2027-01-01); a master's has "Graduate School" there
                    graduate = re.search(r"(?i)\b(master|doctor|ph\.?\s?d|mba)", ed.degree or "")
                    college = graduate or re.search(r"(?i)\bbachelor", ed.degree or "")
                    value = option(a.options, *([r"^\W*graduate school\b"] if graduate else []), r"\buniversity\b",
                                   r"\b(?:4|four)[- ]year\b",
                                   r"^(?!.*\b(?:community|junior|vocational|technical|trade|2|two)\b).*\bcollege\b") \
                        if college else None
                    skip = value is None
                elif re.match(r"\s*country\b", label):
                    country = "United States" if us else (place[-1] if place else "")
                    value = (option(a.options, rf"^\s*{re.escape(country)}\s*$") if a.options else country) or None
                    skip = value is None
                elif re.match(r"\s*state\b", label):
                    name = us_state_name(place[1]) if us else None
                    value = (option(a.options, rf"^\s*{re.escape(name)}\s*$", rf"^\s*{re.escape(place[1])}\s*$")
                             if a.options else place[1]) if name else None
                    skip = value is None  # a school abroad keeps what the page put there
                elif re.match(r"\s*city\s*(and|,|/|&)\s*state\b", label):
                    value = ", ".join(place) or None
                    skip = value is None
                elif re.match(r"\s*city\b", label):
                    value = place[0] if place else None
                    skip = value is None
                elif _SCHOOL_LABEL_RE.match(label):
                    value = ed.school
                elif re.search(r"\b(type|level)\s+of\s+degree\b|\bdegree\s+(type|level)\b", label):
                    word = (ed.degree or "").split()[0].lower() if ed.degree else ""
                    value = next((o for o in a.options if o.lower().startswith(word)), None) if word else None
                    skip = value is None
                elif re.search(r"\bdegree\b", label):
                    word = (ed.degree or "").split()[0].lower() if ed.degree else ""
                    # a list of levels ("Degree Obtained": Bachelor, Master...; Paylocity) takes the level, never "Other"
                    value = (next((o for o in a.options if word and o.lower().startswith(word)), None)
                             if a.options else ed.degree)
                    skip = value is None
                elif re.search(r"\b(major|field of study|area of study|discipline)\b", label):
                    value = ed.major
                elif re.search(r"\bstart\s+date\b", label):
                    value, skip = month(ed.start), True
                elif re.search(r"\b(end|graduation|completion)\s+date\b", label):
                    value, skip = month(end, short), True
                elif re.search(r"\bcompleted\b|\bdid you graduate\b|^\W*graduated?\W*$", label):
                    want = "yes" if done else "no"
                    value = next((o for o in a.options if o.strip().lower() == want), None) if a.options else want.title()
            else:
                skip = True  # a row the profile has no school for keeps what the page put there
            if value:
                a.kind, a.value, a.key, a.source, a.status = "auto", value, None, "the profile's schools", "ready"
                a.confidence, a.note = 1.0, None
            elif skip or a.source in ("profile earliest_start_date",):
                a.kind, a.value, a.key, a.status, a.note = "skip", None, None, "ready", None


def _history(paths: Paths, cfg: Config, state: Any, folder: Path, profile: Profile) -> tuple[list[Any], list[Any]]:
    """The resume's experience entries and the profile's schools, for forms that ask for them one by one."""
    from .adapters.workday_page import SchoolEntry, WorkEntry
    from .dates import MonthYear, parse_month_year

    def month(iso: Optional[str]) -> Optional[MonthYear]:
        if not iso or not re.match(r"^\d{4}-\d{2}$", iso):
            return None
        return MonthYear(int(iso[:4]), int(iso[5:]))

    run = RunOptions.model_validate(state.options["run"])
    ctx = load_context(paths, cfg, run)
    tailor = read_json(folder / "tailor_output.json") if (folder / "tailor_output.json").is_file() else {}
    work = []
    for e in tailor.get("experience", []):
        item = ctx.master.item(e["entry_id"])
        meta = ctx.meta.experience.get(e["entry_id"])
        dates = item.dates
        work.append(WorkEntry(
            title=e["title"], company=item.organization or "", location=(meta.location if meta else None) or item.location,
            start=month(dates.start if dates else None), end=month(dates.end if dates else None),
            current=bool(dates and (dates.end or "").lower() == "present"),
            description="\n".join(f"- {_plain(b)}" for b in e["bullets"]),
        ))
    gpa = grades(paths)
    schools = [SchoolEntry(school=ed.school, degree=ed.degree, field_of_study=ed.major, start=parse_month_year(ed.start),
                           end=parse_month_year(run.grad_date if ed.end == "per_run" else ed.end),
                           gpa=gpa.get(ed.school), location=ed.location)
               for ed in profile.education]
    return work, schools


def _resume_skills(folder: Path) -> list[str]:
    """The tailored resume's skills lines, in order, once each."""
    tailor = read_json(folder / "tailor_output.json") if (folder / "tailor_output.json").is_file() else {}
    return list(dict.fromkeys(i for line in tailor.get("skills_lines", []) for i in line.get("items", [])))


def _certifications(paths: Paths) -> list[dict[str, Any]]:
    """Vatsal's certificates (data/certifications.yaml, git-ignored), for forms that list certifications."""
    data = load_yaml(paths.data / "certifications.yaml") if (paths.data / "certifications.yaml").is_file() else None
    return [c for c in (data or {}).get("certifications", []) if isinstance(c, dict) and c.get("name")]


def _credentials(paths: Paths, ats: str, job: Optional[Job] = None) -> Optional[Any]:
    """The application login from .env for sites where helper signs in (rule 8's exceptions). Never printed."""
    if ats in UNIVERSITY:  # Northeastern's SSO and Duo are his alone
        return None
    if ats == "icims":
        from .adapters.icims import Credentials

        email, password = env_value(paths, "ICIMS_EMAIL"), env_value(paths, "ICIMS_PASSWORD")
        return Credentials(email, password, env_value(paths, "ICIMS_USERNAME")) if email and password else None
    if ats == "successfactors":  # the application login, as on Workday (Vatsal, 2026-12-03)
        from .adapters.workday import Credentials as LongCredentials

        email, password = env_value(paths, "WORKDAY_EMAIL"), env_value(paths, "WORKDAY_PASSWORD")
        if not (email and password):
            return None
        # NetJets (2026-12-14) wants 13 to 25 characters: the long password, remembered per account like Workday's
        key = _sf_account_key(job) if job else None  # "successfactors:<site>", apart from Workday's keys
        return LongCredentials(email, password, long_password=env_value(paths, "APPLICATION_PASSWORD_LONG"),
                               uses_long=bool(key and key in _long_password_accounts(paths)),
                               note_long=(lambda: _note_long_password(paths, key)) if key else None)
    if ats == "oracle":  # Oracle asks only for the application email, then emails Vatsal a code (no password)
        from .adapters.icims import Credentials

        email = Profile.model_validate(load_yaml(paths.profile)).tier1.email
        return Credentials(email, "") if email else None
    return _workday_credentials(paths, job)


def _workday_credentials(paths: Paths, job: Optional[Job] = None) -> Optional[Any]:
    from .adapters.workday import Credentials, parse_ref

    email, password = env_value(paths, "WORKDAY_EMAIL"), env_value(paths, "WORKDAY_PASSWORD")
    if not (email and password):
        return None
    ref = (parse_ref(job.url or "") or parse_ref(job.apply_url or "")) if job else None
    key = ref.account_key if ref else None
    return Credentials(email, password, long_password=env_value(paths, "APPLICATION_PASSWORD_LONG"),
                       uses_long=bool(key and key in _long_password_accounts(paths)),
                       note_long=(lambda: _note_long_password(paths, key)) if key else None)


def _long_password_accounts(paths: Paths) -> set[str]:
    """Accounts made with the long password (data/accounts.yaml, git-ignored; it holds no secrets)."""
    return set(_accounts_file(paths).get("long_password", []))


def _note_long_password(paths: Paths, key: str) -> None:
    _update_accounts(paths, lambda data: _add_account(data, "long_password", key))


def _accounts_file(paths: Paths) -> dict[str, Any]:
    path = paths.data / "accounts.yaml"
    return (load_yaml(path) if path.is_file() else None) or {}


def _write_accounts_file(paths: Paths, data: dict[str, Any]) -> None:
    """Written whole to a file beside it, then put in its place in one step, so a fill reading it never sees half a file
    (a FHLBank Topeka fill read it mid-write and stopped with a YAML error, 2026-12-29)."""
    import yaml

    path = paths.data / "accounts.yaml"
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(
        "# Application accounts helper knows about (git-ignored, no secrets). long_password: made with\n"
        "# APPLICATION_PASSWORD_LONG; workday, successfactors: accounts that exist, so helper signs in first.\n"
        + yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    os.replace(tmp, path)


def _update_accounts(paths: Paths, change: Callable[[dict[str, Any]], bool]) -> None:
    """Read, change and write accounts.yaml under a lock: several fills note accounts at once, and two that read it
    together would each write back without the other's account. `change` returns False when there's nothing to write."""
    import fcntl

    paths.data.mkdir(parents=True, exist_ok=True)
    with open(paths.data / ".accounts.yaml.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            data = _accounts_file(paths)
            if change(data):
                _write_accounts_file(paths, data)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _add_account(data: dict[str, Any], section: str, key: str) -> bool:
    known = set(data.get(section) or [])
    if key in known:
        return False
    data[section] = sorted(known | {key})
    return True


def _sf_account_key(job: Job) -> Optional[str]:
    """A SuccessFactors account is the company's: keyed by its career site (or SuccessFactors company id)."""
    from .adapters import successfactors

    ref = successfactors.parse_ref(job.url or "") or successfactors.parse_ref(job.apply_url or "")
    return ref.account_key if ref else None


def _has_sf_account(paths: Paths, job: Job) -> bool:
    key = _sf_account_key(job)
    return bool(key and key in _accounts_file(paths).get("successfactors", []))


def _sf_site_account(paths: Paths, key: str) -> str:
    """The account at a SuccessFactors site, by its own company id ("successfactors:bmwag"): "" when none is known, else
    the password it was made with, "usual" or "long"."""
    if key not in _accounts_file(paths).get("successfactors", []):
        return ""
    return "long" if key in _long_password_accounts(paths) else "usual"


def _note_sf_site(paths: Paths, key: str, long: bool) -> None:
    def note(data: dict[str, Any]) -> bool:
        added = _add_account(data, "successfactors", key)
        return (_add_account(data, "long_password", key) if long else False) or added

    _update_accounts(paths, note)


def _note_account(paths: Paths, job: Job) -> None:
    from .adapters.workday import parse_ref

    if job.ats == "successfactors":
        key = _sf_account_key(job)
        if key:
            _update_accounts(paths, lambda data: _add_account(data, "successfactors", key))
        return
    ref = parse_ref(job.url or "") or parse_ref(job.apply_url or "")
    if ref is None:
        return
    _update_accounts(paths, lambda data: _add_account(data, "workday", ref.account_key))


def _last_files(conn: Any, account: str) -> dict[str, Any]:
    from .tracker import repo

    try:
        return json.loads(repo.get_state(conn, f"files:{account}") or "{}")
    except ValueError:
        return {}


def _is_own_file(paths: Paths, cfg: Config, run_id: str, account: str, kind: str, path: Path) -> bool:
    """This run was the last to put files on the account, and this is the very file it put there. SuccessFactors copies
    an account's files into its next application, where helper took them for the run's own (2027-01-01)."""
    from .adapters import common
    from .tracker.commands import open_db

    conn = open_db(paths, cfg)
    try:
        last = _last_files(conn, account)
    finally:
        conn.close()
    return last.get("run") == run_id and (last.get("files") or {}).get(kind) == common.file_mark(path)


def _note_file(paths: Paths, cfg: Config, run_id: str, account: str, kind: str, path: Path) -> None:
    from .adapters import common
    from .tracker import repo
    from .tracker.commands import open_db

    conn = open_db(paths, cfg)
    try:
        last = _last_files(conn, account)
        files = dict(last.get("files") or {}) if last.get("run") == run_id else {}
        files[kind] = common.file_mark(path)
        repo.set_state(conn, f"files:{account}", json.dumps({"run": run_id, "files": files}))
        conn.commit()
    finally:
        conn.close()


def _has_workday_account(paths: Paths, cfg: Config, state: Any, job: Job) -> bool:
    """An earlier application or a known account at this company's Workday means the account exists: sign in first."""
    from .adapters.workday import parse_ref
    from .tracker.commands import open_db

    ref = parse_ref(job.url or "") or parse_ref(job.apply_url or "")
    if ref is None:
        return False
    if ref.account_key in _accounts_file(paths).get("workday", []):
        return True
    conn = open_db(paths, cfg)
    try:
        # a drafted application never reached Workday, so it says nothing about an account: both S&T Bank runs (and
        # both CareSource runs) counted each other, signed in first to an account that didn't exist, and stopped
        # (2026-11-30)
        row = conn.execute("SELECT 1 FROM applications WHERE job_url LIKE ? AND id != ? AND status NOT IN ('drafted', "
                           "'skipped') LIMIT 1", (f"%{ref.account_key}%", state.application_id or -1)).fetchone()
    finally:
        conn.close()
    return row is not None


ACCOUNT_LABELS = {"oracle": "Oracle sign-in", "icims": "iCIMS account",  # Ralliant's Oracle run said "Workday account"
                  "successfactors": "SuccessFactors account", "handshake": "Handshake sign-in"}
SITE_NAMES = {"oracle": "Oracle", "icims": "iCIMS", "successfactors": "SuccessFactors", "handshake": "Handshake"}


def _settled(results: list[Any]) -> list[Any]:
    """Drop a failed try that a later try of the same field with the same value filled: RTX's resume upload failed
    once and then went through, and the summary still said "NOT filled: Resume/CV" (2026-12-08). A field that only
    wasn't on that page yet goes too once a later page filled it, whatever its value: the second window of Advantive's
    form looked for its last page's boxes on the first, filled them all on the last, and still called them empty, so
    the finished form waited for him (2027-01-01)."""
    return [r for i, r in enumerate(results)
            if r.ok or not any(s.ok and s.field == r.field and (s.value == r.value or _elsewhere(r))
                               for s in results[i + 1:])]


def _elsewhere(result: Any) -> bool:
    """The field wasn't on the page helper tried it on: a multi-page form's answers for its other pages."""
    return (result.detail or "") in ("field not found on the page", "not shown on this form")


def _flow_summary(result: Any, planned: list[PlannedAnswer], wait: float, ats: str = "workday") -> str:
    results = _settled(result.results)
    ok = [r for r in results if r.ok]
    account = f" {ACCOUNT_LABELS.get(ats, 'Workday account')}: {result.account}." if result.account else ""
    lines = [f"Filled {len(ok)} of {len(results)} field(s).{account}"]
    for r in results:
        if not r.ok:
            lines.append(f"  NOT filled: {r.label}: {r.detail}")
    drafted = [a for a in planned if a.status == "needs_review"]
    guesses = [a for a in planned if a.kind == "confirm" and a.value]
    if drafted:
        lines.append("Drafted by Claude (check them on the Review page):")
        lines += [f"  {a.label}\n    -> {a.value}" for a in drafted]
    if guesses:
        lines.append("Best guesses (check them on the Review page):")
        lines += [f"  {a.label}: {a.value}" for a in guesses]
    if result.reached_review and ats in UNIVERSITY:
        lines.append(f"The window is filled up to its Submit button, which is always yours on {SITE_NAMES[ats]}. helper "
                     f"watches for the confirmation for up to {wait:g} minutes.")
    elif result.reached_review:
        # Oracle's last page is its Submit page, not Workday's Review page (Stantec, 2026-11-23)
        where = "Workday's Review page" if ats == "workday" else f"the last page ({SITE_NAMES.get(ats, ats)})"
        lines.append(f"Reached {where}. Unless auto-submit goes ahead (below), check everything there and "
                     f"click Submit yourself. helper watches for the confirmation for up to {wait:g} minutes.")
    else:
        lines.append("helper stopped before the Review page (see above). Finish the application in the window and "
                     f"submit it yourself; helper watches for the confirmation for up to {wait:g} minutes.")
    return "\n".join(lines)


def _snapshot(page: Any, form: Optional[Any], path: Path) -> bool:
    """A screenshot of the form itself: the embedded frame when the form lives in one, else the whole page."""
    try:
        if form is not None and form is not page.main_frame:
            form.frame_element().screenshot(path=str(path))
        else:
            page.screenshot(path=str(path), full_page=True)
        return True
    except Exception:
        try:
            page.screenshot(path=str(path), full_page=True)
            return True
        except Exception:
            return False


def _required(plan: AnswerPlan, field_name: str) -> bool:
    a = plan.get(field_name)
    return bool(a and a.required)


def _fill_summary(results: list[Any], failed_required: list[Any], wait: float) -> str:
    results = _settled(results)
    ok = [r for r in results if r.ok]
    lines = [f"Filled {len(ok)} of {len(results)} field(s)."]
    # once each, and not the answers planned for other pages of a multi-page form ("field not found on the page"
    # hundreds of times for IBM's Avature pages, 2026-12-26): those are counted instead
    elsewhere = 0
    for line, away in dict.fromkeys((f"  NOT filled: {r.label}: {r.detail}", _elsewhere(r)) for r in results if not r.ok):
        if away:
            elsewhere += 1
            continue
        lines.append(line)
    if elsewhere:
        lines.append(f"  ({elsewhere} answer(s) planned for other pages weren't on this one.)")
    if failed_required:
        lines.append("Some required fields need you: fill them in the browser window.")
    lines.append("Review everything in the browser window, then click Submit yourself. helper never clicks it "
                 f"(review mode). It watches for the confirmation for up to {wait:g} minutes.")
    return "\n".join(lines)


# Avature's "Already registered?" sign-in, beside its create-account choices (Upload file, Self-complete): the one
# visible password box, with an email or user name box in the same form
_AVATURE_LOGIN_JS = r"""() => {
  const shown = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const pw = [...document.querySelectorAll('input[type=password]')].filter(shown);
  if (pw.length !== 1) return false;
  const box = pw[0].closest('form') || pw[0].closest('section, fieldset, div');
  return !!(box && [...box.querySelectorAll('input[type=email], input[type=text], input:not([type])')].some(shown));
}"""


def _avature_sign_in(paths: Paths, state: RunState, page: Any) -> Optional[bool]:
    """Sign in on an Avature site where Vatsal has an account (accounts.yaml, avature: "avature:<host>"), with the
    application email and the long password (Siemens, 2026-12-20: "login with my account"; its password is
    APPLICATION_PASSWORD_LONG), instead of the create-account choices beside it. None when this isn't such a page;
    True when the sign-in went through; False when it didn't. Tried once per run, never again (rule 8)."""
    host = (urlparse(page.url).hostname or "").lower()
    if f"avature:{host}" not in set(_accounts_file(paths).get("avature", [])):
        return None
    try:
        if not page.evaluate(_AVATURE_LOGIN_JS):
            return None
    except Exception:
        return None
    failed = set(_accounts_file(paths).get("avature_sign_in_failed", []))
    if f"avature:{host}" in failed:  # a refused sign-in: no window of the site tries again until he looks
        return False
    tried = state.options.get("avature_sign_in_tried")
    # one try per fill; a refill's fresh window (after a helper fix) signs in again only when the run's earlier
    # sign-in went through (Siemens LCS, 2026-12-25: the refill read its own earlier success as a refusal)
    if tried and (tried is True or tried == os.getpid() or not state.options.get("avature_signed_in")):
        return False
    email, password = env_value(paths, "WORKDAY_EMAIL"), env_value(paths, "APPLICATION_PASSWORD_LONG")
    if not (email and password):
        return None
    from .adapters.generic import decline_cookies

    decline_cookies(page)  # Siemens' cookie notice lay over Log in, and the click never reached it (2026-12-20)
    state.options["avature_sign_in_tried"] = os.getpid()
    state.options.pop("avature_signed_in", None)
    save_state(paths, state)
    secret = page.locator("input[type=password]:visible").first
    box = secret.locator("xpath=ancestor::form[1]")
    if not box.count():
        box = page.locator("body")
    try:
        login = box.locator("input[type=email]:visible")
        if not login.count():  # the sign-in's one text box ("Email", named username)
            login = box.locator("input[type=text]:visible, input:not([type]):visible")
        login.first.fill(email, timeout=5000)
        secret.fill(password, timeout=5000)
        button = box.locator("button[type=submit]:visible, input[type=submit]:visible").first
        if not button.count():
            button = box.get_by_role("button", name=re.compile(r"^\s*(log ?in|sign ?in)\s*$", re.I)).first
        try:
            button.click(timeout=5000)
        except Exception:
            # Siemens' cookie notice came up after the login was typed and took the click (2026-12-23): that click
            # never reached the site, so closing the notice and clicking once more isn't a second sign-in
            if not decline_cookies(page):
                raise
            button.click(timeout=5000)
    except Exception:  # the click never landed, so nothing was sent: no sign-in was refused
        return False
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:  # signed in: the sign-in box goes away
        try:
            if not page.locator("input[type=password]:visible").count():
                break
        except Exception:
            break
        page.wait_for_timeout(500)
    try:
        page.wait_for_load_state("domcontentloaded", timeout=15000)
        signed = not page.locator("input[type=password]:visible").count()
    except Exception:
        signed = False
    if not signed:  # the other windows of this site don't try it either: a wrong password tried again can lock it
        _update_accounts(paths, lambda data: _add_account(data, "avature_sign_in_failed", f"avature:{host}"))
    else:
        state.options["avature_signed_in"] = True
        save_state(paths, state)
    return signed


_IBMID_HOST = "login.ibm.com"
_IBMID_KEY = f"ibmid:{_IBMID_HOST}"
_IBMID_CODE_RE = re.compile(r"(?i)\b(verification code|one-time (pass)?code|one-time password|passcode|"
                            r"code sent to your email|enter (the|email) code|verify (it's|it is) you|"
                            r"verify your identity|two-factor|2fa)\b")
_IBMID_PREFIX_RE = re.compile(r"\b([A-Z]\d{3,6})\s*-\s*$|\b([A-Z]\d{3,6})-(?!\d)", re.M)
_IBMID_REFUSED_RE = re.compile(r"(?i)\b(incorrect|invalid|not recognized|wrong password|try again|couldn't sign you in)\b")


def _ibmid_sign_in(paths: Paths, state: RunState, page: Any) -> Optional[bool]:
    """IBM's Apply opens IBMid (login.ibm.com): an email box and Continue, then a password page. Vatsal's IBMid uses
    the application email with the long password, else IBM_PASSWORD (2026-12-25: "same login as Siemens", and his
    IBM password if that one is refused). Listed in accounts.yaml as "ibmid:login.ibm.com". Each password is tried
    once; once both are refused no window tries again until he looks (rule 8). An identity-code page is his: None,
    so the window waits for him. None too when this isn't IBMid or no account is listed; True when signed in."""
    if (urlparse(page.url).hostname or "").lower() != _IBMID_HOST:
        return None
    accounts = _accounts_file(paths)
    if _IBMID_KEY not in set(accounts.get("ibmid", [])):
        return None
    failed = set(accounts.get("ibmid_sign_in_failed", []))
    tried = state.options.get("ibmid_sign_in_tried")
    if _IBMID_KEY in failed or (tried and (tried == os.getpid() or not state.options.get("ibmid_signed_in"))):
        return False
    email = env_value(paths, "WORKDAY_EMAIL")
    # his IBM password first: the long one was refused on 2026-12-25 before IBM_PASSWORD went through, and every
    # refused try counts toward IBMid's lockout
    passwords = list(dict.fromkeys(p for p in (env_value(paths, "IBM_PASSWORD"),
                                               env_value(paths, "APPLICATION_PASSWORD_LONG")) if p))
    if not (email and passwords):
        return None
    from .adapters.generic import decline_cookies

    decline_cookies(page)
    state.options["ibmid_sign_in_tried"] = os.getpid()
    state.options.pop("ibmid_signed_in", None)
    save_state(paths, state)

    def away() -> bool:
        return (urlparse(page.url).hostname or "").lower() != _IBMID_HOST

    def code_page(text: str) -> bool:
        # the code page's address names its one-time-password policy ("...asf:macotp"), and its box can be a
        # password box: on 2026-12-25 it read as the password page and the run was logged as refused
        return bool(re.search(r"(?i)otp", urlparse(page.url).query or "")) or bool(_IBMID_CODE_RE.search(text))

    try:
        page.locator("input[name=username]:visible, input[type=email]:visible").first.fill(email, timeout=10000)
        # passed to Playwright, which runs it as JavaScript: the flag, never an inline "(?i)"
        page.get_by_role("button", name=re.compile(r"^\s*(continue|next)\s*$", re.I)).first.click(timeout=10000)
        page.locator("input[type=password]:visible").first.wait_for(state="visible", timeout=20000)
    except Exception:  # no password was typed, so no sign-in was refused
        text = _body_text(page)
        return _ibmid_code(paths, state, page, text) if code_page(text) else None
    for password in passwords:
        try:
            page.locator("input[type=password]:visible").first.fill(password, timeout=5000)
            page.get_by_role("button", name=re.compile(r"^\s*(log ?in|sign ?in|continue)\s*$", re.I)).first.click(
                timeout=5000)
        except Exception:
            return None  # the password box went away: whatever the page shows now is his
        page.wait_for_timeout(2500)  # an earlier refusal's message stays up until the page answers this one
        refused = False
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if away():
                state.options["ibmid_signed_in"] = True
                save_state(paths, state)
                return True
            text = _body_text(page)
            if code_page(text):
                return _ibmid_code(paths, state, page, text)  # the password went through: IBMid emails a code
            if _IBMID_REFUSED_RE.search(text):
                refused = True
                break
            page.wait_for_timeout(500)
        if not refused:
            return None  # neither through nor refused: the page is his
    _update_accounts(paths, lambda data: _add_account(data, "ibmid_sign_in_failed", _IBMID_KEY))
    return False


def _ibmid_code(paths: Paths, state: RunState, page: Any, text: str) -> Optional[bool]:
    """IBMid's "Enter the code sent to your email": helper reads the code IBM emailed (the one whose prefix the page
    shows) from Gmail, types it and clicks Verify, once (see "Emailed codes"). None when no code came: the page is his."""
    from . import mailcodes
    from .inbox import gmail_from_env

    asked = time.time()
    m = _IBMID_PREFIX_RE.search(text)
    prefix = (m.group(1) or m.group(2)) if m else ""
    if not prefix or not (env_value(paths, "GMAIL_ADDRESS") and env_value(paths, "GMAIL_APP_PASSWORD")):
        return None
    _say("IBMid emailed a sign-in code; helper is reading it from Gmail (up to 4 minutes).")
    try:
        gmail, _ = gmail_from_env(paths)
    except Exception:
        return None
    req = mailcodes.Request(kind="ibmid", since=asked - 120, host=_IBMID_HOST, company="IBM", hint=prefix)
    code = mailcodes.wait_for(req, mailcodes.GmailRecent(gmail), used_file=mailcodes.USED)
    if not code or not mailcodes.enter_code(page.main_frame, code):
        return None
    try:
        page.get_by_role("button", name=re.compile(r"^\s*(verify|continue|submit)\s*$", re.I)).first.click(timeout=5000)
    except Exception:
        return None
    _say("helper typed in the code IBMid emailed (read from Gmail, never shown).")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if (urlparse(page.url).hostname or "").lower() != _IBMID_HOST:
            state.options["ibmid_signed_in"] = True
            save_state(paths, state)
            return True
        page.wait_for_timeout(500)
    return None


def _body_text(page: Any) -> str:
    try:
        return page.locator("body").inner_text(timeout=2000)
    except Exception:
        return ""


def _open_form(page: Any, adapter: Any, url: str, wait: float, poll: float, seen: dict[str, bool]) -> Optional[Any]:
    """Open the form page and find the form. A page that comes up without it gets one reload: Lever answered TRI with
    "Something went wrong on our end. Please try reloading" (2026-11-17). Nothing is typed or sent before this."""
    for attempt in (1, 2):
        if attempt == 1:
            page.goto(url, wait_until="domcontentloaded")
            own = getattr(adapter, "own_form_url", None)
            target = own(url, page.url) if own else None
            if target:  # the posting link went to the company's careers page (Lucid, 2026-11-19)
                _say("The posting link went to the company's own careers page; opening the same application form on "
                     f"{urlparse(target).hostname} instead.")
                page.goto(target, wait_until="domcontentloaded")
        else:
            _say("The page came up without the application form; reloading it once.")
            page.reload(wait_until="domcontentloaded")
        try:
            page.wait_for_load_state("networkidle", timeout=20000)
        except Exception:
            pass
        if check_beside_form(page):
            # Dover's forms hold Cloudflare's check above Submit, and it stays there once passed: helper waited for it
            # to go away and filled nothing (Zingage, 2026-12-31)
            form = adapter.find_form(page)
            if form is not None:
                _say("This form has Cloudflare's human check in it. helper fills the form first; the check and Submit "
                     "are yours (rule 6).")
                return form
        seen["captcha"] = _wait_out_captcha(page, wait, poll) or seen.get("captcha", False)
        form = adapter.find_form(page)
        if form is not None:
            return form
    return None


def _wait_out_captcha(page: Any, wait: float, poll: float) -> bool:
    """True when a CAPTCHA showed (Vatsal solves it; helper never does, rule 6)."""
    if not captcha_visible(page):
        return False
    _say("A CAPTCHA or verification step is showing. Please solve it in the browser window (helper never does, "
         "rule 6). Waiting...")
    deadline = time.monotonic() + wait * 60
    while captcha_visible(page) and time.monotonic() < deadline:
        time.sleep(poll)
    return True


def _robot_check(page: Any) -> bool:
    """A CAPTCHA challenge, or an "I'm not a robot" box Vatsal ticks (rule 6). Actfore's BambooHR form had the box at
    its foot: helper clicked Submit, the form said "Almost there! Please confirm you're not a robot to continue", and
    the run was logged submitted_unverified and put in Notion though nothing was sent (2026-12-15)."""
    try:
        return captcha_visible(page) or checkbox_captcha(page)
    except Exception:  # a window closed while helper looked: no box to tick there (IBM, 2026-12-25: helper crashed)
        return False


# what a form says when its "I'm not a robot" box wasn't ticked at Submit (BambooHR: "Almost there! Please confirm
# you're not a robot to continue.")
_ROBOT_PROMPT_RE = re.compile(r"(?i)\b(confirm|verify|prove) (that )?you(?:'|’)?re not a robot\b"
                              r"|\b(confirm|verify|prove) (that )?you are (not a robot|(a )?human)\b"
                              r"|\bcomplete the (re)?captcha\b|\bcaptcha (is )?required\b")


_CAPTCHA_ANSWER = ("textarea[name='g-recaptcha-response'], textarea[name='h-captcha-response'], "
                   "input[name='cf-turnstile-response']")


def _captcha_unanswered(page: Any) -> bool:
    """The page's CAPTCHA answer is still empty: a check that came up at Submit wasn't solved, or ran out, so the form
    held the submit. Port Authority's Jobvite form showed reCAPTCHA's picture check after helper's click; it timed out
    unsolved with Send Application still on the page, and the run was logged submitted_unverified and put in Notion
    though nothing was sent (2026-12-16). A solved check fills the answer, and a page that moved on has none."""
    values: list[str] = []
    try:
        for frame in page.frames:
            try:
                values += frame.eval_on_selector_all(_CAPTCHA_ANSWER, "els => els.map(e => e.value || '')")
            except Exception:
                continue
    except Exception:
        return False
    return bool(values) and not any(v.strip() for v in values)


def _robot_refused(page: Any) -> bool:
    """The form held Submit for its "I'm not a robot" box: the box is showing and the form asks for it. Nothing was
    sent, so the run waits for Vatsal instead of being logged submitted_unverified. A box alone isn't proof: a ticked
    one stays on the page after a submit that went through."""
    if not checkbox_captcha(page):
        return False
    try:
        text = page.locator("body").inner_text(timeout=2000)
    except Exception:
        return False
    return bool(_ROBOT_PROMPT_RE.search(text or ""))


# A page that answers Submit by saying the application didn't go through: "There was an error verifying your
# application. Please try again." (Lever's check on TRI, 2026-11-17). That's a clear "not sent", not an unclear result.
# Ashby's spam check says "We couldn't submit your application. Your application submission was flagged as possible
# spam" (Benchling, 2026-11-23): refused outright too, so another click in the same window won't help.
# Workable's says "We couldn't process your request. Please access the application from a different browser and try
# again." (Infleqtion, 2026-12-14): the banner stayed up, a later click showed no new error, and the run was logged
# submitted_unverified and put in Notion though nothing was sent.
_SUBMIT_REJECTED_RE = re.compile(
    r"(?i)\berror (verifying|submitting|processing) your application\b"
    r"|\b(access|open) the application (from|in|with) (a )?different browser\b"
    r"|\byour application (could not|couldn't|was not|wasn't) (be )?(submitted|sent|processed|received)\b"
    r"|\b(unable|failed) to submit your application\b"
    r"|\b(we )?(could not|couldn't|were unable to) submit your application\b"
    r"|\bflagged as (possible |potential |likely )?spam\b"
)


def _clip(text: str, limit: int = 160) -> str:
    """A page's message shortened at a word, not mid-word (Ashby's spam flag showed as 'flagged as p', 2026-11-23)."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:") + "..."


def _submit_rejected(page: Any) -> Optional[str]:
    try:
        text = page.locator("body").inner_text(timeout=2000)
    except Exception:
        return None
    m = _SUBMIT_REJECTED_RE.search(text or "")
    return m.group(0) if m else None


def _submit_refused(form: Optional[Any], adapter: Any, before: list[str]) -> list[str]:
    """New field errors on a form that is still there, Submit button and all: the form's own checks stopped the submit
    before anything was sent."""
    if form is None or not hasattr(adapter, "submit_buttons"):
        return []
    try:
        if not adapter.submit_buttons(form):
            return []
    except Exception:
        return []
    return [e for e in visible_errors(form) if e not in before and not e.startswith("helper couldn't")]


def _clear_submit_clicked(page: Any) -> None:
    """Forget the click the page recorded (SUBMIT_WATCH_JS), so the next click on Submit counts as a new one."""
    for frame in page.frames:
        try:
            frame.evaluate("() => { window.__helperSubmitClicked = false; }")
        except Exception:
            pass


def _note_submit_click(paths: Paths, state: Any) -> None:
    """Kept in the run's state before helper's one click on Submit, so no later fill of the run clicks it (rule 10)."""
    from .tracker.db import now_iso

    state.options["helper_clicked_submit"] = now_iso()
    save_state(paths, state)


CONFIRM_EMAIL_FIRST, CONFIRM_EMAIL_EVERY = 45, 120  # seconds: the first look in Gmail for the thank-you email, then


def _wait_for_submit(page: Any, adapter: Any, submit_seen: dict[str, bool], wait: float, poll: float,
                     form: Optional[Any] = None, seen: Optional[dict[str, bool]] = None,
                     errors_before: Optional[list[str]] = None,
                     from_email: Optional[mailcodes.Fetch] = None,
                     resubmit: Optional[Callable[[], bool]] = None,
                     code_turn: Optional[mailcodes.CodeTurn] = None,
                     confirm_email: Optional[Callable[[], bool]] = None) -> str:
    """`errors_before`: the form's errors from before helper's own click on Submit (the click runs first).
    `from_email`: reads a code the site emailed from Gmail (Greenhouse's security code; Vatsal, 2026-11-27).
    `code_turn`: this company's turn for its code, taken before helper's click; let go once the code is in.
    `confirm_email`: True once the employer's thank-you email for this posting is in Gmail, asked every two minutes:
    the proof when the thank-you page isn't one helper knows (State of Indiana's SuccessFactors, 2026-12-23)."""
    deadline = time.monotonic() + wait * 60
    next_mail = time.monotonic() + CONFIRM_EMAIL_FIRST
    since_submit: Optional[float] = None
    warned_captcha = warned_code = held = captcha_at_submit = False
    clicked = getattr(adapter, "submit_clicked", None)
    before = errors_before if errors_before is not None else visible_errors(form) if form is not None else []
    while time.monotonic() < deadline:
        if page.is_closed():
            return "unverified" if submit_seen["value"] and not held else "closed"
        if adapter.is_confirmation(page, form):
            return "confirmed"
        if confirm_email is not None and time.monotonic() >= next_mail:
            next_mail = time.monotonic() + CONFIRM_EMAIL_EVERY
            if confirm_email():
                _say("The employer's email confirms the application (read from Gmail).")
                return "confirmed"
        if clicked is not None and not submit_seen["value"] and clicked(page):
            submit_seen["value"] = True
        if submit_seen["value"] and since_submit is None:
            since_submit = time.monotonic()
        turned_down = getattr(adapter, "refused", None)  # Handshake answers a send it doesn't take with its reasons
        if since_submit is not None and turned_down is not None and (why := turned_down(page)):
            _say(f"{getattr(adapter, 'SITE', 'The site').title()} didn't take the application: {_clip(why)}. Nothing was sent. "
                 "Fix it in the window yourself and submit again; helper keeps watching for the confirmation.")
            submit_seen["value"], since_submit = False, None
        if since_submit is not None and time.monotonic() - since_submit > 3 and _submit_rejected(page):
            return "rejected"  # the site said outright it didn't take the application (TRI's Lever, 2026-11-17)
        refused = _submit_refused(form, adapter, before) if since_submit is not None and \
            time.monotonic() - since_submit > 4 else []
        if refused:
            # the form stopped the submit with its own field errors: nothing was sent, so it isn't a submit to log
            # as unverified (All Options' BambooHR, 2026-11-18: State had reset; logged as sent and put in Notion)
            shown = "; ".join(_clip(e) for e in refused[:4]).rstrip()  # no ".." after "try again later." (Serko)
            _say("The form didn't take the submit; nothing was sent. It shows: " + shown
                 + ("" if shown.endswith((".", "!", "?")) else ".")
                 + " Fix it in the window yourself and click Submit; helper keeps watching for the confirmation.")
            submit_seen["value"], since_submit = False, None
            before = visible_errors(form)
            if clicked is not None:
                _clear_submit_clicked(page)
        # a submit held for an emailed code wasn't sent (Greenhouse says "resubmit" after the code), so it never turns
        # into submitted_unverified while the code box shows (2026-11-27). Nor one held by a CAPTCHA that came up after
        # the click and was never solved: the check runs out and hides, but its answer stays empty (2026-12-16)
        if since_submit is not None and captcha_visible(page):
            captcha_at_submit = True
        held = since_submit is not None and (asks_for_emailed_code(page, form) or _robot_refused(page)
                                             or (captcha_at_submit and _captcha_unanswered(page)))
        if since_submit is not None and (held or captcha_visible(page)):
            # the site holds the submit for a CAPTCHA that Vatsal solves: the minute starts once it's gone (Veeva,
            # 2026-11-23: its thank-you page came after the CAPTCHA, and helper had logged submitted_unverified)
            since_submit = time.monotonic()
        if since_submit is not None and time.monotonic() - since_submit > 60:
            return "unverified"  # rule 10: never retry; an unclear result is submitted_unverified
        if not warned_captcha and _robot_check(page):
            _say("A CAPTCHA appeared: solve it in the browser window; helper keeps watching.")
            warned_captcha = True
            if seen is not None:  # at Submit: Vatsal solves it; the fill itself still counts as clean (Vatsal,
                seen["at_submit"] = True  # 2026-11-16). One that blocks the page before filling still counts.
        if code_turn is not None and code_turn.expired():
            code_turn.release()  # no code asked for in time: the next window of this company may go
        if not warned_code and asks_for_emailed_code(page, form):
            warned_code = True
            if seen is not None:  # Greenhouse's emailed code at Submit: not a problem with the fill (Vatsal, 2026-11-16)
                seen["at_submit"] = True
            if _enter_emailed_code(page, form, adapter, from_email):
                # Greenhouse asks for its code only after a Submit click, and that held click sends no request, so
                # the code box itself is the proof of the first click (SPLC, 2026-11-30: no request was seen and
                # the second click never came). Still once per run, and only after the code is in (rule 10).
                if resubmit is not None and resubmit():
                    since_submit = time.monotonic()
                    _say("helper typed in the security code the site emailed you (read from Gmail, never shown) and "
                         "clicked Submit once more, as Greenhouse asks after its code.")
                else:
                    _say("helper typed in the security code the site emailed you (read from Gmail, never shown). "
                         "Click Submit in the window to send the application; helper keeps watching for the "
                         "confirmation.")
            else:
                _say("The site emailed you a verification code: enter it in the browser window and submit. helper "
                     "keeps watching for the confirmation.")
            if code_turn is not None:
                code_turn.release()
        try:
            page.wait_for_timeout(poll * 1000)
        except Exception:
            return "unverified" if submit_seen["value"] and not held else "closed"
    return "unverified" if submit_seen["value"] and not held else "timeout"


def _resubmitter(paths: Paths, state: Any, adapter: Any, form: Optional[Any]) -> Optional[Callable[[], bool]]:
    """Greenhouse holds a submit for its emailed security code and says to resubmit after entering it. That first
    click sent nothing, so helper clicks Submit once more after typing the code (Vatsal, 2026-11-27: only for
    Greenhouse's code). Once per run, kept in its state like the first click (rule 10)."""
    if form is None or getattr(adapter, "__name__", "").rsplit(".", 1)[-1] != "greenhouse":
        return None

    def resubmit() -> bool:
        from .tracker.db import now_iso

        if state.options.get("helper_resubmitted_after_code"):
            return False
        state.options["helper_resubmitted_after_code"] = now_iso()
        save_state(paths, state)
        return bool(adapter.submit(form))

    return resubmit


def _code_turn(adapter: Any, company: str) -> Optional[mailcodes.CodeTurn]:
    """Greenhouse's turn for this company, taken before helper's own Submit click (2026-12-15: three Roblox windows'
    codes crossed). Another window of the company holding it longer than its wait: helper goes ahead and says so."""
    if getattr(adapter, "__name__", "").rsplit(".", 1)[-1] != "greenhouse":
        return None
    turn = mailcodes.CodeTurn("greenhouse", company)
    if not turn.acquire():
        _say(f"Another {company} window was still waiting for its Greenhouse security code; helper goes ahead.")
        return None
    return turn


def _enter_emailed_code(page: Any, form: Optional[Any], adapter: Any, from_email: Optional[mailcodes.Fetch]) -> bool:
    """Greenhouse's security code at Submit, from Gmail: typed into the code box once. Other sites' code boxes are
    still Vatsal's (helper knows only Greenhouse's code email among the one-page forms)."""
    kind = getattr(adapter, "__name__", "").rsplit(".", 1)[-1]
    if from_email is None or kind != "greenhouse":
        return False
    _say("The site emailed a security code; helper is reading it from Gmail (up to 4 minutes).")
    code = from_email(kind, time.time() - 180, urlparse(page.url).hostname or "")
    if not code:
        _say("No security code email came from Greenhouse for this company.")
        return False
    frames = [form] if form is not None else []
    return any(mailcodes.enter_code(f, code) for f in frames + [page.main_frame])


def _record_status(paths: Paths, cfg: Config, state: Any, status: str, *, screenshot: Optional[Path] = None) -> None:
    from .tracker import repo
    from .tracker.commands import open_db

    if not state.application_id:
        return
    conn = open_db(paths, cfg)
    try:
        current = repo.get(conn, state.application_id)
        if status == "filled" and current["status"] not in ("drafted",):
            return
        repo.set_status(conn, state.application_id, status, note=f"helper fill ({state.run_id})")
        if screenshot:
            repo.update(conn, state.application_id, confirmation_screenshot=rel(paths, screenshot))
        conn.commit()
    finally:
        conn.close()


def _stays(paths: Paths, cfg: Config, state: Any) -> str:
    """The sentence naming the tracker's real status when nothing was sent. Garmin's iCIMS window (2026-11-22) was
    closed at the CAPTCHA before anything was filled, and the message said 'filled' while the row was 'drafted'."""
    from .tracker.commands import open_db

    if not state.application_id:
        return ""
    conn = open_db(paths, cfg)
    try:
        row = conn.execute("SELECT status FROM applications WHERE id = ?", (state.application_id,)).fetchone()
    finally:
        conn.close()
    return f" The application stays '{row['status']}'." if row else ""


def _log_outcome(paths: Paths, cfg: Config, state: Any, outcome: str, shot: Optional[Path], results: list[Any], *,
                 mode: str = "review", problems: Optional[list[str]] = None, ats: Optional[str] = None) -> FillOutcome:
    """Spec 9 steps 10 and 11: SQLite first, then Notion, then the CSV. Every fill is also logged for the auto-submit
    count (spec 10.5)."""
    from .tracker.commands import export_csv, open_db, push_one

    conn = open_db(paths, cfg)
    try:
        status_for_log = {"confirmed": "applied", "unverified": "submitted_unverified"}.get(outcome, outcome)
        record_fill_run(conn, state.run_id, ats, mode, status_for_log, list(problems or []))
        conn.commit()
    finally:
        conn.close()
    from .hunt import on_fill_outcome

    on_fill_outcome(paths, cfg, state.run_id, state.application_id, outcome)  # sent: off the job hunt's list

    if outcome in ("closed", "timeout", "rejected"):
        set_step(state, "submit", "waiting_for_user", "not submitted yet")
        save_state(paths, state)
        stays = _stays(paths, cfg, state)
        if outcome == "rejected":
            return FillOutcome("filled", "Not sent: the site answered Submit with an error and didn't take the "
                                         f"application from helper's window.{stays} Apply in "
                                         f"your normal browser (`helper assist {state.run_id}` opens it with a paste "
                                         f"sheet), then `helper mark {state.application_id} applied`.", results)
        how = "the browser was closed" if outcome == "closed" else "the wait ran out"
        return FillOutcome("filled", f"Not submitted ({how}).{stays} Run `helper fill "
                                     f"{state.run_id}` to fill it again, or mark it after applying by hand: "
                                     f"`helper mark {state.application_id} applied`.", results)
    status = "applied" if outcome == "confirmed" else "submitted_unverified"
    _record_status(paths, cfg, state, status, screenshot=shot)
    set_step(state, "submit", "done", status)
    conn = open_db(paths, cfg)
    try:
        notion = push_one(paths, conn, state.application_id) if state.application_id else "Notion: no application row."
        export_csv(conn, paths.exports / "applications.csv")
    finally:
        conn.close()
    set_step(state, "log", "done", notion)
    save_state(paths, state)
    lead = ("Submitted and confirmed." if status == "applied" else
            "Submit was clicked, but no confirmation showed: logged as submitted_unverified (rule 10, never retried).")
    shot_text = f" Screenshot: {rel(paths, shot)}." if shot else ""
    return FillOutcome(status, f"{lead}{shot_text}\n{notion}\nCSV: exports/applications.csv "
                               f"(applied {date.today().isoformat()}).", results)


def preview(paths: Paths, cfg: Config, job: Job) -> str:
    """`helper apply --dry-run`: what helper would check and fill for this posting. Writes nothing."""
    from .eligibility import check_eligibility, format_eligibility, load_applications
    from .keywords import extract_keywords
    from .models import CapsFile

    run = RunOptions(projects_per_resume=cfg.projects_per_resume, bullets_per_item=cfg.bullets_per_item,
                     grad_date=cfg.default_grad_date)
    ctx = load_context(paths, cfg, run)
    keywords = extract_keywords(job.description_text, ctx.master, ctx.vocab, ctx.project_sets, ctx.families)
    profile = Profile.model_validate(load_yaml(paths.profile))
    eligibility = check_eligibility(job, cfg, caps=CapsFile.model_validate(load_yaml(paths.caps)),
                                    applications=load_applications(paths.db(cfg)), profile=profile, keywords=keywords)
    answer_ctx = AnswerContext(
        profile=profile, cfg=cfg, job=job, grad_date=eligibility.grad_date, employment=eligibility.employment,
        season=eligibility.season, season_year=eligibility.season_year,
        approved=_approved(paths),
        past_employers=[e.organization for e in ctx.master.experience if e.organization],
        documents=documents(paths, profile), grades=grades(paths), worked_abroad=_worked_abroad(ctx),
    )
    gaps = [t.canonical for t in keywords.tech if t.status == "not_in_master"]
    return "\n".join([
        f"{job.company}: {job.role_title} ({job.location or 'location not given'})",
        f"Apply at: {job.apply_url or job.url}",
        f"Technologies named: {len(keywords.tech)}; not in your master list: {', '.join(gaps) or 'none'}",
        "",
        format_eligibility(eligibility),
        "",
        "Form answers (dry run, nothing filled):",
        format_plan(plan_answers(job.questions, answer_ctx)),
    ])
