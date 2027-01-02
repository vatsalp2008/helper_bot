"""Form answers (spec 10.3, 10.4): what is filled, what is confirmed, what is drafted, what pauses."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Optional

import pytest
import yaml

from helper.adapters.greenhouse import job_from_api
from helper.answers import AnswerContext, AnswerPlan, key_for, match_option, plan_answers
from helper.models import AnswersFile, ApprovedAnswer, Config, FormQuestion, Profile

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FIGMA = job_from_api(json.loads((FIXTURES / "greenhouse_figma_job.json").read_text(encoding="utf-8")),
                     "https://job-boards.greenhouse.io/figma/jobs/6178851004", "figma")
PROFILE = Profile.model_validate(yaml.safe_load((FIXTURES / "profile_sample.yaml").read_text(encoding="utf-8")))
PROFILE.tier1.how_did_you_hear = "Career site"
PROFILE.tier1.work_location_preferences = "Open to all locations"
PROFILE.tier1.preferred_name = PROFILE.tier1.preferred_name or PROFILE.tier1.first_name


def ctx(**kw: object) -> AnswerContext:
    base = dict(profile=PROFILE, cfg=Config(), job=FIGMA, grad_date="May 2027", employment="internship",
                season="summer", season_year=2027, past_employers=["Kalini Industries"])
    base.update(kw)
    return AnswerContext(**base)  # type: ignore[arg-type]


def q(label: str, type_: str = "text", options: Optional[list[str]] = None, required: bool = True,
      name: str = "question_1", description: Optional[str] = None) -> FormQuestion:
    return FormQuestion(label=label, field_name=name, type=type_, options=options or [], required=required,
                        description=description)


def one(question: FormQuestion, **kw: object):  # type: ignore[no-untyped-def]
    (answer,) = plan_answers([question], ctx(**kw)).answers
    return answer


def test_the_figma_form() -> None:
    plan = plan_answers(FIGMA.questions, ctx())
    by_label = {a.label: a for a in plan.answers}
    assert by_label["First Name"].kind == "auto" and by_label["First Name"].value == PROFILE.tier1.first_name
    assert by_label["Resume/CV"].kind == "file"
    grad = by_label["If you are currently enrolled in university or a program, what is your expected graduation date?"]
    assert (grad.kind, grad.value) == ("auto", "Spring 2027")
    hub = by_label["From which US hub do you prefer to work?"]
    assert hub.kind in ("auto", "confirm") and hub.value == "Either"
    assert by_label["Why do you want to join Figma?"].kind == "free_text"
    assert by_label["Are you authorized to work in the country for which you applied?"].value == "Yes"
    previous = by_label["Have you ever worked for Figma before, as an employee or a contractor/consultant?"]
    assert (previous.kind, previous.value) == ("auto", "No")
    assert by_label["Are you Hispanic/Latino?"].value == "Decline To Self Identify"
    assert by_label["Pronouns"].kind == "skip"  # optional, and no option says "decline"
    connect = by_label["How did you connect with us?"]
    assert (connect.kind, connect.value) == ("auto", "Other")  # "Career site" isn't offered: any source (Vatsal, 2026-11-16)
    assert "Why do you want to join Figma?" in {a.label for a in plan.open_items()}  # the source is picked by the rule


@pytest.mark.parametrize(
    "value,options,expected",
    [
        ("Yes", ["Yes", "No"], "Yes"),
        ("No", ["Yes, I have a disability", "No, I do not have a disability", "I do not want to answer"],
         "No, I do not have a disability"),
        ("Not a protected veteran", ["I don't wish to answer", "I identify as one or more of the classifications of a "
                                     "protected veteran", "I am not a protected veteran"], "I am not a protected veteran"),
        ("Male", ["Decline To Self Identify", "Female", "Male"], "Male"),
        ("Decline to self identify", ["Yes", "No", "Decline To Self Identify"], "Decline To Self Identify"),
    ],
)
def test_option_matching(value: str, options: list[str], expected: str) -> None:
    best, score = match_option(value, options)
    assert best == expected and score >= 0.85


def test_option_matching_refuses_a_poor_fit() -> None:
    assert match_option("Career site", ["FigFest", "Virtual event", "Other"])[1] < 0.6


def test_sponsorship_follows_the_cpt_opt_rule() -> None:
    plain = one(q("Will you now or in the future require visa sponsorship?", "select", ["Yes", "No"]))
    assert (plain.kind, plain.value) == ("auto", "No")
    includes = one(q("Will you require sponsorship? Sponsorship includes CPT and OPT.", "select", ["Yes", "No"]))
    assert includes.value == "Yes"
    unclear = one(q("Do you require sponsorship (CPT/OPT)?", "select", ["Yes", "No"]))
    assert unclear.kind == "unknown" and "CPT/OPT" in (unclear.note or "")
    # Badger Meter, 2026-11-23: "i.e." defines sponsorship to include OPT
    defined = one(q("Do you now or in the future require sponsorship for employment? (i.e., H-1B, Visa Status, OPT, L2)",
                    "select", ["Yes, I require sponsorship.", "No, I do not require sponsorship."]))
    assert defined.value == "Yes, I require sponsorship."
    # Cboe, 2026-11-24: F-1 given as an example of sponsorship
    f1 = one(q("Will you now or in the future, require sponsorship for employment visa status (ex: F-1 student visa, "
               "H-1B visa status)?", "select", ["Yes", "No"]))
    assert f1.value == "Yes"
    # Tactile Medical, 2026-12-04: a bare list of visa kinds with F1 in it
    kinds = one(q("Will you, now or in the future, require sponsorship (H1B, F1, J1, TN, etc.) for employment in the "
                  "United States?", "select", ["Yes", "No"]))
    assert kinds.value == "Yes"
    left_out = one(q("Will you require visa sponsorship, not including OPT?", "select", ["Yes", "No"]))
    assert left_out.kind == "unknown"
    authorized = one(q("Are you legally authorized to work in the US without sponsorship?", "select", ["Yes", "No"]))
    assert authorized.value == "Yes"


def test_graduation_date_options_follow_the_run() -> None:
    options = ["Spring 2027", "Fall 2027", "Spring 2028"]
    assert one(q("Expected graduation date", "select", options)).value == "Spring 2027"
    assert one(q("Expected graduation date", "select", options), grad_date="December 2027").value == "Fall 2027"
    assert one(q("Expected graduation date")).value == "May 2027"


def test_start_date_by_season() -> None:
    assert one(q("Earliest start date")).value == "May 1, 2027"
    fall = one(q("Earliest start date"), season="fall")
    assert fall.kind == "unknown"  # profile says "ask" for fall internships
    # no term named (Nelnet, 2026-11-17): the first day he's free, January 2027 (free_from)
    assert one(q("Date Available to Start:", "date"), season=None, season_year=None,
               today=date(2026, 11, 17)).value == "January 1, 2027"
    assert one(q("Date Available to Start:", "date"), season=None, season_year=None,
               today=date(2027, 2, 10)).value == "February 10, 2027"
    # Little Caesars (2026-12-07): a written box that asks it as "how soon", which went to Claude
    soon = one(q("How soon after accepting an offer would you be able to start working?", "textarea"))
    assert (soon.key, soon.kind, soon.value) == ("start_date", "auto", "May 1, 2027")


def test_gpa_and_cover_letters_are_never_filled() -> None:
    gpa = one(q("Cumulative GPA"))
    assert gpa.kind == "unknown" and gpa.value is None and "rule 3" in (gpa.note or "")  # no grades file
    assert one(q("GPA (optional)", required=False)).kind == "skip"
    assert one(q("Cover Letter", "file", name="cover_letter")).kind == "unknown"


def test_a_past_employer_is_left_to_vatsal() -> None:
    from helper.models import Job

    kalini = Job(company="Kalini Industries", role_title="Intern", description_text="x", source="jd_file",
                 fetched_at="now")
    answer = one(q("Have you ever worked for Kalini Industries before?", "select", ["Yes", "No"]), job=kalini)
    assert answer.kind == "unknown"


def test_unknown_questions() -> None:
    assert one(q("What is your favorite color?")).kind == "unknown"
    assert one(q("Anything else?", "textarea", required=False)).kind == "skip"
    assert one(q("Tell us about a project you are proud of", "textarea")).kind == "free_text"


@pytest.mark.parametrize("label,kind", [
    ("Why are you interested in working for CrowdStrike?", "textarea"),
    ("Why Cognitiv? Why are you interested in this role with us?", "textarea"),
    ("What interests you about building a career in data engineering, data integration, or enterprise technology?",
     "textarea"),
    ("What new technologies, tools, or technical skills are you currently interested in learning, and why?", "textarea"),
    ("What are your occupational goals?", "textarea"),
    ("Please summarize why you are qualified or interested in this position?", "textarea"),
    ("Tell us about a project you built and what you learned", "textarea"),
    ("Technology is constantly changing. Please share an example of a new technology, tool, or skill you had to learn "
     "and how you approached learning it.", "textarea"),
    ("How do you think this internship will further your career development?", "textarea"),
    ("Please introduce yourself. Tell us why you'd be perfect for RELEX and this position.", "textarea"),
    ("In 150 characters or fewer, tell us what makes you unique.", "textarea"),
    ("3. Do you have experience using SQL to query, retrieve, and manipulate data?", "text"),
    ("What is your favorite personal project?", "text"),
])
def test_an_optional_question_about_him_goes_to_claude(label: str, kind: str) -> None:
    """27 sent applications left 46 of these blank, 13 of them on USAble Mutual's three forms (found 2027-01-01)."""
    plan = plan_answers([q(label, kind, required=False)], ctx())
    (a,) = plan.answers
    assert (a.kind, a.required, a.value) == ("free_text", False, None)
    assert plan.open_items() == [a]  # Claude sees it; left out of the answers, it stays blank and holds nothing up


@pytest.mark.parametrize("label,kind", [
    ("Why did you leave this job? If still employed, enter \"still employed\"", "text"),
    ("Please provide reason for leaving last 3 positions.", "textarea"),
    ("If yes, please describe", "textarea"),
    ("If no, please provide additional context on why these dates do not work with your schedule.", "text"),
    ("Responsibilities / Key Accomplishments", "textarea"),
    ("Job Title and Brief Description of Duties", "textarea"),
    ("Do you want to tell us anything else about yourself?", "textarea"),
    ("Human Validation: If you are reading this, do not answer.", "textarea"),
    ("Please leave this question blank. It is used to help us identify automated submissions.", "textarea"),
    ("Please describe any need for a reasonable accommodation for this hiring process (no documentation required).",
     "text"),
    ("Please provide three professional or business references, who you know well, and whom we may contact.", "textarea"),
    ("Please provide what your pay and benefits expectations are", "textarea"),
    ("Employee ID (if applicable)", "text"),
])
def test_other_optional_questions_stay_blank(label: str, kind: str) -> None:
    plan = plan_answers([q(label, kind, required=False)], ctx())
    assert plan.answers[0].kind == "skip" and not plan.open_items()


def test_an_optional_why_question_goes_to_claude_whatever_rule_it_touches() -> None:
    """The relocation rule's bare "Yes" is no answer to "Why...", and neither is an empty profile value."""
    profile = PROFILE.model_copy(deep=True)
    for willing in ("Yes", None):
        profile.tier1.willing_to_relocate = willing
        a = one(q("Why are you willing to relocate to Chicago? Please share what interests you.", "textarea",
                  required=False), profile=profile)
        assert (a.kind, a.value) == ("free_text", None)


JAZZHR_LEVELS = ["No answer", "GED or Equivalent", "High School", "Some College", "College - Associates",
                 "College - Bachelor of Arts", "College - Bachelor of Fine Arts", "College - Bachelor of Science",
                 "College - Master of Arts", "College - Master of Science", "College - Doctorate", "Other"]


@pytest.mark.parametrize("degree,options,expected", [
    ("Bachelor of Engineering", JAZZHR_LEVELS, "College - Bachelor of Science"),  # Flexi Software, 2027-01-01: got Arts
    ("Bachelor of Engineering", ["Bachelor of Arts", "Bachelor of Engineering", "Bachelor of Science"],
     "Bachelor of Engineering"),
    ("Bachelor of Engineering", ["High School", "BA/BS/BSN", "MA/MS/MBA"], "BA/BS/BSN"),  # Merck
    ("Bachelor of Engineering", ["High School", "Bachelor's Degree", "Master's Degree"], "Bachelor's Degree"),
    ("Bachelor of Arts", JAZZHR_LEVELS, "College - Bachelor of Arts"),
])
def test_an_engineering_degree_is_never_an_arts_degree(degree: str, options: list[str], expected: str) -> None:
    profile = PROFILE.model_copy(deep=True)
    profile.education.append(profile.education[0].model_copy(update={"degree": degree, "end": "May 2025"}))
    a = one(q("What's your highest level of education completed?", "select", options), profile=profile)
    assert (a.key, a.value) == ("degree_completed", expected)


def test_approved_answers_are_reused() -> None:
    approved = AnswersFile(answers=[ApprovedAnswer(id="why", question_patterns=["why .*join"], answer="Because...")])
    answer = one(q("Why do you want to join Figma?", "textarea"), approved=approved)
    assert (answer.kind, answer.value, answer.source) == ("auto", "Because...", "data/answers.yaml")


def test_label_keys() -> None:
    assert key_for(q("Preferred First Name"))[0] == "preferred_first_name"
    assert key_for(q("Chosen Name"))[0] == "preferred_first_name"  # MongoDB, 2026-11-19
    assert key_for(q("LinkedIn Profile"))[0] == "linkedin_url"
    has = one(q("Do you have a LinkedIn profile?", "select", ["Yes", "No"]))  # CSI, 2026-12-08
    assert (has.kind, has.value) == ("auto", "Yes")
    assert one(q("LinkedIn Profile")).value == PROFILE.tier1.linkedin_url
    assert key_for(q("What is your expected graduation date?"))[0] == "graduation_date"


# --------------------------------------------------------------------------- forms with checkbox groups (Lever, Ashby)


def test_checkbox_groups() -> None:
    offices = ["New York, NY", "San Francisco, CA", "Remote (US)"]
    every = one(q("Which office locations would you consider?", "multi_select", offices))
    assert (every.kind, every.value) == ("auto", "New York, NY; San Francisco, CA; Remote (US)")  # open to all
    # National Life, 2026-12-08: open to all means every place, never the refusal beside them
    move = one(q("Are you open to relocating to Montpelier, VT or Dallas, TX area(s) if you don't currently reside "
                 "there?", "multi_select", ["Texas", "Vermont", "Not willing to relocate"]))
    assert (move.kind, move.value) == ("auto", "Texas; Vermont")
    sites = one(q("Which office locations would you consider?", "multi_select",
                  ["Chicago, IL", "Austin, TX", "None of these", "Other (please specify)"]))
    assert sites.value == "Chicago, IL; Austin, TX"
    heard = one(q("How did you hear about us? (select all that apply)", "multi_select", ["LinkedIn", "Career site", "Referral"]))
    assert (heard.kind, heard.value) == ("auto", "Career site")
    degree = one(q("Degree Type", "multi_select", ["Bachelor's", "Master's", "PhD"]))
    assert (degree.kind, degree.value) == ("auto", "Master's")


def test_status_questions_that_ask_for_a_date_or_details_go_to_vatsal() -> None:  # Akuna, 2026-11-18
    expiry = one(q("If you have a current work authorization/status, when does it expire? (Please enter N/A if you do "
                   "not require work authorization.)", "text"))
    assert expiry.value is None and "date or details" in (expiry.note or "")  # was "Yes"
    detail = one(q("Please provide additional detail about your sponsorship needs, current work authorization status, "
                   "or eligibility for a work authorization status.", "textarea"))
    assert detail.value is None  # was "No"
    # the yes/no questions keep their answers, in a text box too
    assert one(q("Will you now or in the future require visa sponsorship?", "text")).value == "No"
    assert one(q("Are you legally authorized to work in the US without sponsorship?", "text")).value == "Yes"


def test_sponsorship_choices_that_name_a_student_visa_pause() -> None:
    choices = ["None", "F1 Visa (CPT/OPT/STEM OPT)", "H-1B", "Other"]
    answer = one(q("Will you require any of the below sponsorship for employment?", "radio", choices))
    assert answer.kind == "unknown" and answer.value is None
    # GE Appliances' wording (2026-12-03): an F-1 student's CPT comes through the school, so "No" isn't safe
    school = one(q("Will you now or in the future require employer or school sponsorship to maintain your work "
                   "authorization?", "radio", ["Yes", "No"]))
    assert school.value is None


def test_a_question_in_the_eeo_survey_is_trusted() -> None:
    assert key_for(q("Race"))[1] == 0.85
    survey = FormQuestion(label="Race", field_name="race", type="radio", options=["Asian", "White"], section="eeoc")
    assert key_for(FormQuestion(**{**survey.model_dump(), "field_name": "ashby:race"})) == ("eeo_race", 0.95)


def test_transcripts_are_uploaded_only_when_a_form_requires_one() -> None:
    from helper.answers import format_plan

    docs = {"transcript": "/docs/Masters_Record.pdf", "undergrad_transcript": "/docs/Transcript.pdf"}
    required = one(q("Unofficial Transcript", "file", name="transcript_upload"), documents=docs)
    assert (required.kind, required.key, required.value) == ("file", "transcript", "/docs/Masters_Record.pdf")
    assert "(Masters_Record.pdf)" in format_plan(plan_answers([q("Unofficial Transcript", "file", name="t")],
                                                               ctx(documents=docs)))
    undergrad = one(q("Undergraduate transcript", "file", name="t2"), documents=docs)
    assert undergrad.value == "/docs/Transcript.pdf"
    assert one(q("Transcript (optional)", "file", required=False), documents=docs).kind == "skip"
    missing = one(q("Transcript", "file"))
    assert missing.kind == "unknown" and "documents.transcript" in (missing.note or "")
    resume = one(q("Resume/CV", "file", name="resume"), documents=docs)
    assert (resume.kind, resume.key, resume.value) == ("file", "resume", None)  # the resume is unchanged


@pytest.mark.parametrize("words, want", [
    ("Transfer students must have a GPA from current university. Must attach a copy of unofficial transcript.", ["transcript"]),
    ("Cumulative GPA of 3.0 or higher (Please upload ALL transcripts as part of the application process).",
     ["transcript", "undergrad_transcript"]),
    ("- Current Resume or CV\n- Unofficial Transcripts (include current and completed degree programs)",
     ["transcript", "undergrad_transcript"]),
    ("- 3.3 GPA or above (transcript required)\n- STEM degrees", ["transcript"]),
    ("Candidates will be required to provide an official or unofficial transcript during the application process.", ["transcript"]),
    ("How to apply\n- Resume\n- Unofficial transcript", ["transcript"]),
    ("Undergraduate students must submit a transcript.", ["transcript"]),  # the program he's in now
    ("Please include your undergraduate transcript.", ["undergrad_transcript"]),
    ("Enrolled at an accredited college, and able to provide transcripts upon request.", []),
    ("Official transcripts will be required prior to your start date.", []),
    ("Evaluate AI assistant quality using call transcripts; you must include session data.", []),
    ("Apply with your resume, plus links to your deployed app, repo, AI transcript, and a short video.", []),
    ("Experience with spatial transcriptomics is required. We submit recordings for transcription.", []),
    ("", []),
])
def test_a_posting_that_asks_for_a_transcript_is_recognized(words: str, want: list[str]) -> None:
    from helper.answers import transcripts_asked

    assert transcripts_asked(words) == want


def test_a_posting_that_asks_for_a_transcript_gets_it_in_an_optional_box() -> None:
    """GEICO and Nissan (December 2026): the posting asked for it, the form's box was optional, and helper left it empty."""
    docs = {"transcript": "/docs/Masters_Record.pdf", "undergrad_transcript": "/docs/Transcript.pdf"}
    asks = FIGMA.model_copy(update={"description_text": "Must attach a copy of unofficial transcript."})
    label = "Please upload your official or unofficial transcript here."
    own = one(q(label, "file", required=False, name="t1"), documents=docs, job=asks)
    assert (own.kind, own.key, own.value) == ("file", "transcript", "/docs/Masters_Record.pdf")
    assert one(q(label, "file", required=False, name="t1"), job=asks).kind == "skip"  # the profile has none
    # a form with no box named for it: the one for other documents (ETC: 'transcripts (under "additional files")')
    form = [q("Resume/CV", "file", name="r"), q("Additional Files", "file", required=False, name="more"),
            q("Portfolio", "file", required=False, name="p")]
    by_name = {a.field: a for a in plan_answers(form, ctx(documents=docs, job=asks)).answers}
    assert (by_name["more"].kind, by_name["more"].key, by_name["more"].value) == ("file", "transcript", docs["transcript"])
    assert by_name["r"].key == "resume" and by_name["p"].kind != "file"
    # one that asks for none leaves both alone
    assert {a.field: a.kind for a in plan_answers(form, ctx(documents=docs)).answers}["more"] == "skip"


def test_a_numbers_only_salary_box_goes_to_vatsal() -> None:
    salary = one(q("What are your annual salary expectations?", "number"))
    assert salary.kind == "unknown" and "number only" in (salary.note or "")
    assert one(q("What are your annual salary expectations?")).value == "Negotiable"  # a text box takes the word


def test_salary_comes_from_the_posting_when_vatsal_says_so() -> None:
    from helper.answers import posted_pay
    from helper.models import Job

    assert posted_pay("anticipates the hourly range for this position to be between $32-$36.") .yearly == 70720
    assert posted_pay("The base salary range is $120,000 - $150,000 per year.").period == "year"
    assert posted_pay("Interns earn $8,000/month.").yearly == 96000
    assert posted_pay("We cover a $50 application fee.") is None and posted_pay("No pay listed.") is None
    job = Job(company="PTC", role_title="Intern", description_text="the hourly range is between $32-$36.",
              source="test", fetched_at="now")
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.salary_from_posting = True
    assert one(q("What are your annual salary expectations?", "number"), job=job, profile=profile).value == "71000"
    assert one(q("What are your annual salary expectations?"), job=job, profile=profile).value == "71000"
    # text boxes get the plain number too: iCIMS rejected "$36 per hour" (Cotiviti, 2026-11-15)
    assert one(q("What are your hourly rate expectations for this position?"), job=job, profile=profile).value == "34"
    assert one(q("Expected hourly pay?", "number"), job=job, profile=profile).value == "34"
    unposted = one(q("What are your annual salary expectations?", "number"), profile=profile)
    assert unposted.kind == "unknown"  # no pay in the posting and the box takes numbers: Vatsal decides
    # what he earns now is never the posting's pay: Serko's Workable form got 100000 for "Current Salary" (2026-11-24)
    for label in ("Current Salary", "What is your current base compensation?", "Previous salary", "Current CTC"):
        current = one(q(label), job=job, profile=profile)
        assert (current.key, current.kind, current.value) == ("current_salary", "unknown", None), label
    assert one(q("Expected Salary"), job=job, profile=profile).value == "71000"
    # expectations with a note not to give the current salary are expectations (Assurant, 2026-12-10)
    told_not_to = one(q("What are your salary/wage compensation expectations? *Please do NOT disclose salary "
                        "history/current salary information.", "textarea"), job=job, profile=profile)
    assert (told_not_to.key, told_not_to.value) == ("salary", "71000")


def test_ai_screening_and_talent_pool_consents_follow_the_profile() -> None:
    profile = PROFILE.model_copy(deep=True)
    for item in (profile.tier2.ai_screening_consent, profile.tier2.keep_for_other_roles):
        item.auto_answer, item.value = True, "Yes"
    ai = q("PTC uses HiredScore, a Workday AI-assisted recruiting tool, to help ... If you opt-in, HiredScore will help",
           "select", ["I understand and I’m ready for to continue with my application involving AI.",
                      "I understand and I’m ready for to continue without my application involving AI."])
    assert one(ai, profile=profile).value == ai.options[0] and one(ai, profile=profile).kind == "auto"
    pool = q("You may opt in to have your candidate information retained for future or alternative opportunities.",
             "select", ["I understand and I’m ready for my application to be retained for other opportunities.",
                        "I understand and I’m not ready for my application to be retained."])
    assert one(pool, profile=profile).value == pool.options[0]
    # GE Vernova's mentions email too, and went to the email rule (2026-11-24)
    ge = q("In addition to the role you are applying for, do you consent to GE Vernova retaining your Candidate "
           "profile* to assess your suitability for roles for which you may not have applied, and to contact you by "
           "email and by other electronic means about job opportunities and GE Vernova news?",
           "select", ["I consent", "I do not consent"])
    assert key_for(ge)[0] == "keep_for_other_roles" and one(ge, profile=profile).value == "I consent"
    assert one(ai).kind == "unknown"  # without the profile setting, Vatsal answers
    assert key_for(q("Do you have experience with AI tools?"))[0] != "ai_consent"


def test_hispanic_or_latino_follows_the_profile() -> None:
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.eeo.auto_answer = True
    profile.tier2.eeo.hispanic_latino = "No"
    yes_no = q("Are you Hispanic or Latino?", "select", ["Yes", "No", "Decline To Self Identify"])
    assert one(yes_no, profile=profile).value == "No"
    worded = q("Hispanic or Latino", "select", ["Hispanic or Latino", "Not Hispanic or Latino", "I don't wish to answer"])
    assert one(worded, profile=profile).value == "Not Hispanic or Latino"
    assert one(yes_no).value == "Decline To Self Identify"  # not set in the profile: the decline default
    # Grainger (2026-12-04): "Ethnicity" offering "Not Hispanic/Latino", then a race question naming Hispanic or Latino
    slash = q("Ethnicity", "select", ["Hispanic/Latino", "I don't wish to answer", "Not Hispanic/Latino"])
    assert one(slash, profile=profile).value == "Not Hispanic/Latino"
    profile.tier2.eeo.race_ethnicity = "Asian"
    races = ["American Indian or Alaska Native", "Asian", "Black or African American", "White", "Two or more Races"]
    race = one(q("What is your race if not Hispanic or Latino?", "select", races), profile=profile)
    assert (race.key, race.value) == ("eeo_race", "Asian")
    # McKinstry (2026-12-04): a Yes/No Hispanic question that says "regardless of race" is still the Hispanic one
    regardless = q("Are you Hispanic or Latino (A person of Cuban, Mexican, Chicano, Puerto Rican, South or Central "
                   "American, or other Spanish culture or origin, regardless of race)?", "radio",
                   ["Yes", "No", "Decline to Self Identify"])
    assert key_for(regardless)[0] == "eeo_hispanic" and one(regardless, profile=profile).value == "No"
    # Dallas Mavericks' Paycor form (2026-12-23): radio groups labeled by their first choice, named race and gender
    paycor = ["Hispanic or Latino A person of Cuban, Mexican, ... regardless of race.",
              "White (Not Hispanic or Latino) A person having origins in ... Europe...",
              "Asian (Not Hispanic or Latino) A person having origins in ... the Far East...",
              "Two or More Races (Not Hispanic or Latino) All persons who identify with more than one...",
              "I decline to identify"]
    first = one(q("Hispanic or Latino", "radio", paycor, required=False, name="generic:race"), profile=profile)
    assert (first.key, first.value) == ("eeo_race", paycor[2])
    profile.tier2.eeo.gender = "Male"
    sex = one(q("Male", "radio", ["Male", "Female", "I decline to identify"], required=False, name="generic:gender"),
              profile=profile)
    assert (sex.key, sex.value) == ("eeo_gender", "Male")


def test_previous_employment_asked_with_previously_at_the_end() -> None:  # Grainger, 2026-12-04
    worked = q("Have you worked for Grainger, Imperial Supplies or Zoro previously?", "select", ["No", "Yes"])
    assert key_for(worked)[0] == "previous_employee" and one(worked).value == "No"


def test_a_long_country_list_is_searched_for_the_name() -> None:
    """Grainger's SuccessFactors Country showed 99 countries until typed into, the United States not among them
    (2026-12-04): the name is searched for at fill time."""
    shown = [f"Country {n}" for n in range(99)]
    country = FormQuestion(label="Country", field_name="sf:country", type="select", options=shown, required=True,
                           searchable=True)
    assert (one(country).kind, one(country).value) == ("auto", "United States")
    short = FormQuestion(label="Country", field_name="sf:country", type="select", options=shown[:20], required=True,
                         searchable=True)
    assert one(short).kind == "unknown"  # a short list shows every choice: no guessing
    unsearched = FormQuestion(label="Country", field_name="sf:country", type="select", options=shown, required=True)
    assert one(unsearched).kind == "unknown"


def test_the_runs_cover_letter_goes_wherever_a_form_asks_for_one() -> None:
    docs = {"cover_letter": "/runs/x/AlexExample_CoverLetter.pdf", "cover_letter_text": "Dear Hiring Team,\n\nHello."}
    upload = one(q("Cover Letter", "file", required=False, name="cover_letter"), documents=docs)
    assert (upload.kind, upload.value, upload.status) == ("file", docs["cover_letter"], "ready")  # no review needed
    typed = one(q("Cover letter", "textarea", required=False, name="letter_box"), documents=docs)
    assert (typed.kind, typed.value) == ("auto", docs["cover_letter_text"])
    short_box = one(q("Cover letter", "textarea", name="letter_box"), documents={**docs, "cover_letter_text": "x" * 900})
    assert short_box.kind == "free_text" or short_box.kind == "auto"
    assert one(q("Cover Letter", "file", name="cover_letter")).kind == "unknown"  # no letter in this run


def test_a_note_to_the_hiring_manager_is_drafted_short() -> None:
    from helper.apply import _merge

    note = one(q("Note to Hiring Manager", "textarea", required=False, name="note"))
    assert note.kind == "free_text" and "60 to 90 words" in (note.note or "")
    plan = plan_answers([q("Note to Hiring Manager", "textarea", required=False, name="note")], ctx())
    long_note = "Hi,\n\n" + "word " * 150 + "\n\nThank you,\nVatsal Patel"
    assert "hiring-manager note" in _merge(plan, {"answers": [{"field": "note", "answer": long_note}]})[0]
    good = ("Hi,\n\nI enjoy figuring out why a system behaves the way it does, not just whether it works. My favorite "
            "example is a fix I got merged into Chef that had crashed every resource for three and a half years, hidden "
            "behind a second error that pointed elsewhere.\n\nYour platform team is where I want to grow.\n\n"
            "Thank you,\nVatsal Patel")
    assert _merge(plan, {"answers": [{"field": "note", "answer": good}]}) == []


def test_a_message_to_the_founders_is_the_hiring_manager_note() -> None:  # YC and Wellfound runs, 2026-12-29
    from helper.answers import key_for

    for label in ("Message to the founders (Work at a Startup)", "Note to the hiring manager (Wellfound)",
                  "A short note for the founder"):
        assert key_for(q(label, "textarea"))[0] == "hiring_manager_note", label
        note = one(q(label, "textarea", name="note"))
        assert note.kind == "free_text" and "60 to 90 words" in (note.note or "")
    assert key_for(q("Who are the founders you know here?", "textarea"))[0] != "hiring_manager_note"


def test_privacy_notices_and_terms_are_accepted() -> None:
    notice = one(q("Candidate Notice: Please read and accept the Global Personal Data Privacy Notice for Candidates.",
                   "select", ["Acknowledge/Confirm"]))
    assert (notice.key, notice.kind, notice.value) == ("terms_consent", "auto", "Acknowledge/Confirm")
    box = one(q("I acknowledge that I have read the privacy policy", "boolean", ["I acknowledge"]))
    assert box.value == "Yes"
    assert one(q("Do you have any employment restrictions such as a non-compete?", "select", ["Yes", "No"])).kind == "unknown"


def test_an_accept_terms_of_service_box_is_ticked() -> None:  # isolvedhire's wording, 2026-12-23
    tos = one(q("Accept Terms of Service", "boolean", ["Accept Terms of Service"], required=False))
    assert (tos.key, tos.kind, tos.value) == ("terms_consent", "auto", "Yes")


def test_a_non_compete_question_follows_the_profile() -> None:
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.employment_restrictions.auto_answer, profile.tier2.employment_restrictions.value = True, "No"
    question = q("Do you have any employment restrictions such as a non-compete?", "select", ["Yes", "No"])
    assert (one(question, profile=profile).kind, one(question, profile=profile).value) == ("auto", "No")


def test_a_mailing_address_box_gets_the_whole_address() -> None:
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.address.unit = "Apt 1"
    full = one(q("Current Mailing Address"), profile=profile)
    assert full.value == "1 Example Way, Apt 1, Springfield, ST 00000, United States"
    assert one(q("Address Line 1"), profile=profile).key == "address_street"


def test_a_company_form_s_only_address_box_gets_the_whole_address() -> None:  # Altren AI's Workable, 2026-12-28
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.address.unit = "Apt 1"
    lone = one(q("Address", name="generic:address"), profile=profile)
    assert (lone.key, lone.value) == ("address_full", "1 Example Way, Apt 1, Springfield, ST 00000, United States")
    with_city = plan_answers([q("Address", name="generic:address"), q("City", name="generic:city")],
                             ctx(profile=profile)).answers
    assert (with_city[0].key, with_city[0].value) == ("address_street", "1 Example Way, Apt 1")
    # another site's own address box keeps its street (Oracle's Address Line 1 is a search box)
    assert one(q("Address", name="oracle:addressLine1"), profile=profile).key == "address_street"
    # and so does a page-by-page site's lone box read by its labels: Oracle's address block can appear on its own (TI)
    oracle_job = FIGMA.model_copy(update={"ats": "oracle"})
    late = one(q("Address Line 1", name="generic:street"), profile=profile, job=oracle_job)
    assert late.key == "address_street"


def test_school_questions_follow_the_profile_and_the_graduation_date() -> None:
    from helper.answers import _school_status

    enrolled = one(q("Are you currently enrolled in a degree program?", "select", ["Yes", "No"]))
    assert (enrolled.kind, enrolled.value) == ("auto", "Yes")
    highest = one(q("What is the highest level of education you are pursuing or have completed?", "select",
                    ["Bachelor's degree", "Master's degree (non-MBA)", "Master's in Business Administration (MBA)"]))
    assert highest.value == "Master's degree (non-MBA)"
    term = one(q("What term did you (or will you) graduate in?", "select",
                 ["Winter (January - March)", "Spring (April - June)", "Summer (July - September)"]))
    assert term.value == "Spring (April - June)"
    status = one(q("Which best describes your status?", "select",
                   ["I’m in my final year of school", "I’m in my second to last year of school"]))
    assert status.value in ("I’m in my final year of school", "I’m in my second to last year of school")
    assert _school_status("May 2027", date(2026, 11, 15)) == "I'm in my final year of school"
    assert _school_status("May 2027", date(2025, 9, 1)) == "I'm in my second to last year of school"


def test_gpa_goes_on_forms_only_from_the_grades_file() -> None:
    grades = {"Example University": "3.6"}
    gpa = one(q("Cumulative GPA"), grades=grades)
    assert (gpa.kind, gpa.value) == ("auto", "3.6")
    ranged = one(q("What is your GPA?", "select", ["Below 3.0", "3.0 - 3.49", "3.5 - 3.79", "3.8 - 4.0"]), grades=grades)
    assert ranged.value == "3.5 - 3.79"
    assert one(q("What scale is your GPA on?"), grades=grades).kind == "unknown"  # Vatsal answers the scale
    # a label that only names the 4.0 scale is still his GPA (Honeywell Aerospace, 2026-11-20)
    honeywell = q("My cumulative GPA (4.0 Scale) for my overall course work is:", "radio",
                  ["3.5-4", "3.0-3.49", "2.75-2.99", "Lower than 2.74", "NA"])
    assert (one(honeywell, grades=grades).kind, one(honeywell, grades=grades).value) == ("auto", "3.5-4")
    assert one(q("GPA (10-point scale)"), grades=grades).kind == "unknown"  # another scale stays his
    low = q("Cumulative GPA", "select", ["3.5-4", "3.0-3.49", "Lower than 2.74"])
    assert one(low, grades={"Example University": "2.5"}).value == "Lower than 2.74"
    # "X or above (out of 4.0)" and "X or below" (Databricks, 2026-12-04: no option fit)
    databricks = q("What is your GPA?", "select", ["2.4 or below", "2.5 - 2.7 (out of 4.0)", "2.8 - 3.0 (out of 4.0)",
                                                   "3.1 - 3.3 (out of 4.0)", "3.4 - 3.5 (out of 4.0)",
                                                   "3.6 or above (out of 4.0)"])
    assert one(databricks, grades=grades).value == "3.6 or above (out of 4.0)"
    assert one(databricks, grades={"Example University": "3.45"}).value == "3.4 - 3.5 (out of 4.0)"
    assert one(databricks, grades={"Example University": "2.2"}).value == "2.4 or below"
    assert one(q("Undergraduate GPA"), grades=grades).kind == "unknown"  # no bachelor's entry in the sample profile
    # a box that asks for the education status as well gets both (S&T Bank, 2026-11-30: it got the GPA alone)
    both = one(q("Please list the status of your educational background (currently enrolled/graduated/did not complete) "
                 "as well as your GPA. If this is not applicable to you, please enter N/A.", "textarea"), grades=grades)
    assert both.value.startswith("Currently enrolled: ") and "Example University" in both.value
    assert both.value.endswith("GPA: 3.6")
    # "What is your current G.P.A.?" (Motorola Solutions, 2026-12-03): the periods hid it from the rule
    dotted = one(q("What is your current G.P.A.?", "textarea"), grades=grades)
    assert (dotted.key, dotted.kind, dotted.value) == ("gpa", "auto", "3.6")


def test_choice_answers_are_remembered_for_later_postings(repo: Path) -> None:
    from helper.answers import PlannedAnswer
    from helper.apply import remember
    from helper.config import Paths, load_yaml

    paths = Paths(repo)
    asked = PlannedAnswer(field="q1", label="Do you have experience with semiconductor equipment?", type="select",
                          required=True, kind="auto", value="No", options=["Yes", "No"], status="needs_review")
    assert remember(paths, [asked]) == 1 and remember(paths, [asked]) == 0  # saved once
    for label, value in (("Fall 2027", "Yes"), ("Spring 2027", "No"), ("Yes", "Yes"), ("None of the above", "No")):
        box = PlannedAnswer(field="cb", label=label, type="boolean", required=False, kind="auto", value=value,
                            options=["Yes"])
        assert remember(paths, [box]) == 0, label  # a box named only by its choice (Evolv, 2026-12-23)
    for field, value in (("sponsor", "No"), ("authorized", "Yes")):  # Anyware Robotics on Gusto, 2026-12-24
        group = PlannedAnswer(field=field, label="Yes", type="radio", required=True, kind="auto", value=value,
                              options=["Yes", "No"])
        assert remember(paths, [group]) == 0  # a radio group read by its own first choice
    headed = PlannedAnswer(field="st", label="United States", type="select", required=True, kind="auto",
                           value="Washington", options=["Oregon", "Washington"])
    assert remember(paths, [headed]) == 0  # a state list headed by its country (Spectrum Brands, found 2027-01-01)
    essay = PlannedAnswer(field="q2", label="Why us?", type="textarea", required=True, kind="auto", value="Because.")
    assert remember(paths, [essay]) == 0  # written answers are saved only when Vatsal asks
    approved = AnswersFile.model_validate(load_yaml(paths.answers))
    later = one(q("Do you have experience with semiconductor equipment?", "radio", ["Yes", "No"]), approved=approved)
    assert (later.kind, later.value, later.source) == ("auto", "No", "data/answers.yaml (remembered)")
    unrelated = one(q("Do you have experience with lithography?", "radio", ["Yes", "No"]), approved=approved)
    assert unrelated.kind == "unknown"
    status = PlannedAnswer(field="q3", label="Which best describes your status?", type="select", required=True,
                           kind="auto", value="I’m in an earlier year of school",
                           options=["I’m in my final year of school", "I’m in an earlier year of school"])
    remember(paths, [status])
    approved = AnswersFile.model_validate(load_yaml(paths.answers))
    again = one(q("Which best describes your status?", "select", ["I’m in my final year of school",
                                                                 "I’m in an earlier year of school"]), approved=approved)
    assert again.source != "data/answers.yaml (remembered)"  # helper's own rule (the graduation date) comes first
    # the best of a shorter list doesn't replace the answer it lacks (Elevance's class standing, 2026-12-31)
    years = ["Freshman", "Sophomore", "Junior", "Senior"]
    standing = PlannedAnswer(field="q5", label="What year of college are you in now?", type="select", required=True,
                             kind="auto", value="Post Graduate", options=[*years, "Post Graduate"])
    assert remember(paths, [standing]) == 1
    assert remember(paths, [standing.model_copy(update={"value": "Junior", "options": years})]) == 0
    assert remember(paths, [standing.model_copy(update={"value": "Junior"})]) == 1  # offered, and changed on purpose
    # a label that names no question isn't remembered: Westinghouse's export-control "Make Selection Here" (2026-12-09)
    generic = PlannedAnswer(field="q4", label="Make Selection Here", type="select", required=True, kind="auto",
                            value="2 - No", options=["1 - Yes", "2 - No", "3 - Not Required"], status="needs_review")
    assert remember(paths, [generic]) == 0
    # nor a field's code name standing in for its label (Dallas Mavericks' Paycor pay period, 2026-12-23)
    coded = PlannedAnswer(field="generic:gnewton_section_40_question_60_answer", label="gnewton_section_40_question_60_answer",
                          type="radio", required=True, kind="auto", value="Yearly", options=["Hourly", "Yearly"],
                          status="needs_review")
    assert remember(paths, [coded]) == 0
    # nor SuccessFactors' "Please select one of the options" (Hubbell, 2026-12-26: its Yes would have met a sponsorship
    # question on the next form)
    vague = PlannedAnswer(field="sf:lbl:please select one of the options@", label="Please select one of the options",
                          type="select", required=True, kind="unknown", value="Yes", options=["No", "Yes"],
                          status="needs_review")
    assert remember(paths, [vague]) == 0
    # nor one school row's box (NYPA's "School - Did you graduate?", 2026-12-26): true of one school, not the next
    row = PlannedAnswer(field="sf:grad", label="School - Did you graduate?", type="select", required=True,
                        kind="unknown", value="No", options=["No", "Yes"], status="needs_review")
    assert remember(paths, [row]) == 0
    # nor where he lives against one posting's office (Tactile's Minneapolis form, 2026-12-23)
    near = PlannedAnswer(field="q9", label="Do you live within a commutable distance (50 miles or less) from the required "
                         "location?", type="select", required=True, kind="auto", value="No", options=["Yes", "No"],
                         status="needs_review")
    assert remember(paths, [near]) == 0


def test_where_he_would_move_from_is_home() -> None:
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.address.city, profile.tier1.address.state, profile.tier1.address.postal_code = "Seattle", "WA", "98105"
    question = q("Relocation assistance may be available for this role. If you would need to relocate, please tell us "
                 "the city, state, and zip code you’d be moving from")
    answer = one(question, profile=profile)
    assert (answer.key, answer.value) == ("relocate_from", "Seattle, Washington - 98105")
    assert one(q("Are you willing to relocate?", "select", ["Yes", "No"]), profile=profile).key == "relocate"


def test_relatives_at_the_company_is_none_always() -> None:  # Vatsal, 2026-11-15
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.relatives_at_company.auto_answer, profile.tier2.relatives_at_company.value = True, "No"
    written = one(q("Do you have any relatives who are currently or were previously employed by Cotiviti? If yes, "
                    "please provide their names. If NO, please put N/A:", "textarea"), profile=profile)
    assert (written.key, written.kind, written.value) == ("relatives_at_company", "auto", "N/A")
    assert one(q("Are you related to anyone who currently works at Figma?", "select", ["Yes", "No"]),
               profile=profile).value == "No"
    assert one(q("Do you have family members employed by Figma?", "radio", ["Yes", "None"]), profile=profile).value == "None"
    assert one(q("Have you previously been employed by Figma?", "select", ["Yes", "No"]),
               profile=profile).key != "relatives_at_company"
    assert one(q("Are you related to anyone who currently works at Figma?", "select", ["Yes", "No"])).kind == "unknown"


def test_start_questions_with_choices_follow_the_role() -> None:  # Vatsal, 2026-11-15
    options = ["— Make a Selection —", "I'm available to start now", "I'm looking for an internship that starts in "
               "the summer", "I'm looking for an internship that starts in the fall"]
    question = q("We are looking to fill this internship role immediately. When would you be able to start?", "select",
                 options)
    assert one(question).value == "I'm available to start now"  # an internship: free from January
    full_time = one(q("When could you start?", "select", ["Immediately", "Summer 2027 (May)", "Fall 2027"]),
                    employment="full_time")
    assert full_time.value == "Summer 2027 (May)"


def test_icims_address_2_gets_the_unit_and_line_1_the_street() -> None:  # Cotiviti kept a stale "Address 2"
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.address.unit = "Apt 1"
    answers = plan_answers([q("Address", name="a1"), q("Address 2", required=False, name="a2")], ctx(profile=profile)).answers
    assert [(a.key, a.value) for a in answers] == [("address_street", profile.tier1.address.street),
                                                   ("address_line2", "Apt 1")]


def test_sponsorship_wins_over_the_words_work_authorization() -> None:  # Fanatics, 2026-11-15: it said "Yes"
    future = one(q("Will you in future require visa sponsorship to maintain work authorization?", "select", ["Yes", "No"]))
    assert (future.key, future.value) == ("sponsorship", "No")
    without = one(q("Are you legally authorized to work in the United States without the need for sponsorship?",
                    "select", ["Yes", "No"]))
    assert (without.key, without.value) == ("work_authorization", "Yes")


def test_a_closer_option_beats_an_alias_and_years_must_agree() -> None:
    from helper.answers import match_option

    options = ["East Asian", "South Asian", "Southeast Asian", "White"]  # Affirm, 2026-11-15: it chose "East Asian"
    assert match_option("Asian (South Asian)", options, aliases=("Asian",))[0] == "South Asian"
    assert match_option("Asian (South Asian)", ["White", "Asian"], aliases=("Asian",))[0] == "Asian"
    # long options that both say "Asian": the one holding every word of the value wins (Strava, 2026-11-25)
    long = ["East Asian (inclusive of Chinese, Japanese, Korean, Mongolian, Tibetan, and Taiwanese)",
            "South Asian (inclusive of Bangladeshi, Bhutanese, Indian, Nepali, Pakistani, and Sri Lankan)"]
    assert match_option("Asian (South Asian)", long, aliases=("Asian",))[0] == long[1]
    assert match_option("May 2027", ["Spring 2028", "Fall 2027"])[0] in (None, "Fall 2027")  # never another year
    grad = one(q("What is your anticipated graduation year?", "select",
                 ["Fall/Winter 2027", "Spring 2028", "Fall/Winter 2028", "Other"]))
    assert grad.value == "Other"  # Fanatics: May 2027 isn't offered, and "Spring" mustn't land on 2028
    assert one(q("Expected graduation", "select", ["Spring 2027", "Fall 2027", "Spring 2028"])).value == "Spring 2027"


def test_commuting_and_on_site_questions_are_always_yes() -> None:  # Vatsal, 2026-11-15
    for label in ("Are you willing and able to commute to our Cambridge office three times per week?",
                  "This internship is designated as on-site and requires working from the office five days per week. "
                  "Can you meet this requirement?",
                  "Please confirm you are willing to be on-site for the duration of the internship in San Jose, CA."):
        answer = one(q(label, "select", ["Yes", "No"]))
        assert (answer.key, answer.kind, answer.value) == ("onsite_ok", "auto", "Yes"), label
    assert one(q("Do you require remote work?", "select", ["Yes", "No"])).key != "onsite_ok"
    assert key_for(q("Date you could start", "date"))[0] == "start_date"  # The Clearing House, 2026-12-23
    status = one(q("What best describes your current education status?", "radio",
                   ["Currently Enrolled", "Completing Final Coursework", "Completed", "Not enrolled"]))
    assert (status.key, status.value) == ("enrolled", "Currently Enrolled")  # Siemens, 2026-12-23
    guardians = one(q("Are you available to work on-site in Cleveland for the full internship (start date determined "
                      "with candidate)?", "text", []))  # Cleveland Guardians, 2026-12-23: not a start date
    assert (guardians.key, guardians.value) == ("onsite_ok", "Yes")
    oscar = one(q("Do you acknowledge the work location expectations listed on this job posting?", "select",
                  ["Yes, I acknowledge the work location expectations for this role.",
                   "No, I do not acknowledge the work location expectation for this role."]))
    assert (oscar.key, oscar.value) == ("onsite_ok", "Yes, I acknowledge the work location expectations for this role.")


def test_an_office_question_that_asks_local_or_relocating_gets_relocating() -> None:  # Cognitiv, 2026-12-23
    options = ["Yes, I am local and can work out of the office MTW.",
               "I need to relocate but can work out of the office MTW.",
               "No, I cannot work out of the office MTW."]
    away = one(q("We have a hybrid culture. Are you able to work out of our San Mateo CA office Monday, Tuesday and "
                 "Wednesday?", "select", options))
    assert (away.key, away.value) == ("onsite_ok", "I need to relocate but can work out of the office MTW.")
    home = one(q("Are you able to work out of our Springfield office Monday, Tuesday and Wednesday?", "select", options))
    assert home.value == "Yes, I am local and can work out of the office MTW."


def test_a_question_about_school_work_is_not_the_school_name() -> None:  # Shield AI, 2026-11-23
    shield = one(q("Technical Accomplishments - School/Internships", "textarea", required=False,
                   description="Tell us about your two strongest technical accomplishments from school or past "
                               "internships."))
    assert shield.key != "school" and shield.value != "Northeastern University"
    assert one(q("School")).key == "school"
    assert one(q("University attended")).key == "school"


def test_a_list_of_immigration_statuses_gets_none() -> None:  # Muon Space, 2026-11-15
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.us_citizen_or_permanent_resident.auto_answer = True
    profile.tier2.us_citizen_or_permanent_resident.value = "No"
    status = one(q("U.S. Export Control laws require that access to certain technical information be limited to U.S. "
                   "Persons. Please indicate your current Immigration and Work Authorization status.", "select",
                   ["US Citizen", "Lawful Permanent Resident", "Protected Person", "None"]), profile=profile)
    assert (status.key, status.value) == ("us_citizen", "None")
    assert one(q("Are you a U.S. person?", "select", ["Yes", "No"]), profile=profile).value == "No"
    visas = one(q("What is your current work authorization status?", "select", ["US Citizen", "F-1 Student Visa"]),
                profile=profile)
    assert visas.value is None  # no "None" to pick: which visa is Vatsal's call


def test_survey_wording_variants_reach_the_right_eeo_rule() -> None:  # SharkNinja, 2026-11-15
    race = one(q("How would you describe your racial/ethnic background? (mark all that apply)", "select",
                 ["East Asian", "Hispanic, Latinx or of Spanish Origin", "South Asian", "White or European"]))
    assert race.key == "eeo_race"
    disability = one(q("Do you have a disability or chronic condition that substantially limits one or more of your "
                       "major life activities?", "select", ["Yes", "No", "I don't wish to answer"]))
    assert disability.key == "eeo_disability"
    upload = one(q("Please attach any additional documents here (if you have multiple files please .zip them)", "file",
                   required=False))
    assert upload.key != "address_zip"  # Riot: an upload is never a zip code


def test_t_mobile_in_a_question_is_not_a_phone_number() -> None:  # T-Mobile, 2026-11-16
    question = q("Have you previously or are you currently working as a contractor for T-Mobile?", "select", ["Yes", "No"])
    assert one(question).key != "phone"
    assert one(q("Mobile phone number")).key == "phone"
    assert one(q("Home telephone")).key == "phone" and one(q("Day time telephone")).key == "phone"  # Yazaki, 2026-12-26


def test_vertiv_s_oracle_wordings() -> None:  # Vertiv on Oracle, 2026-11-19
    hear = one(q("How did you come to know about this opportunity?", "radio",
                 ["Employee Referral", "Career Site", "LinkedIn/Job Portal", "Recruitment Agency", "Other"]))
    assert hear.key == "how_did_you_hear"
    visa = one(q("Will you now or in the future require Vertiv to help you obtain an employment visa?", "radio",
                 ["No", "Yes"]))
    assert (visa.key, visa.value) == ("sponsorship", "No")
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.citizenship = "Canada"  # the fictional sample profile has none
    nationality = one(q("Nationality"), profile=profile)
    assert (nationality.key, nationality.value) == ("citizenship_country", "Canada")
    dual = one(q("Please specify dual citizenship if applicable"), profile=profile)
    assert (dual.key, dual.value) == ("dual_citizenship", "N/A")
    profile.tier1.citizenship = "Canada and France"
    assert one(q("Please specify dual citizenship if applicable"), profile=profile).value is None  # his to answer
    # Draper (2026-11-20): a citizenship besides the U.S. one
    other = q("Do you hold citizenship(s) with country(ies) other than the US?", "select", ["Yes", "No"])
    assert (one(other, profile=profile).key, one(other, profile=profile).value) == ("other_citizenship", "Yes")
    profile.tier1.citizenship = "United States"
    assert one(other, profile=profile).value == "No"


def test_lucid_contractor_sms_and_hours_questions() -> None:  # Lucid and Snowflake, 2026-11-19
    current = one(q("Are you a current contractor for Lucid, or any of its entities?", "select", ["Yes", "No"]))
    assert (current.key, current.value) == ("previous_employee", "No")
    past = one(q("Have you previously worked for Lucid, or any of its entities, as a contractor?", "select",
                 ["Currently a contractor", "Previously a contractor", "Previously an employee",
                  "Never been a contractor or an employee"]))
    assert (past.kind, past.value) == ("auto", "Never been a contractor or an employee")
    # Elevance Health (2026-12-03): "Not Applicable" is the never-worked-here choice
    elevance = one(q("Have you ever been an employee or a contractor/contingent worker with Elevance Health (formerly known "
                     "as Anthem, Inc.) or any other Elevance Health affiliated (acquired or merged) companies?", "select",
                     ["Prior Employee", "Current Employee", "Prior Contractor/Contingent Worker", "Not Applicable"]))
    assert (elevance.key, elevance.kind, elevance.value) == ("previous_employee", "auto", "Not Applicable")
    sms = one(q("Would you like to receive communications via SMS and/or WhatsApp to the number provided on your "
                "application? If you select no, we will only communicate with you via email and/or telephone calls.",
                "select", ["Yes", "No"]))
    assert sms.key == "sms_consent" and sms.value == "Yes"  # the opt-in choice, never the email address
    # FieldPulse on Rippling (2026-12-08): the opt-in choice; a list with no single one goes to Claude
    rippling = one(q("Check Yes or No to indicate your agreement to receive text message updates from FieldPulse "
                     "regarding your job application.", "radio",
                     ["Yes - I consent to receiving text messages", "No - I do not consent to receiving text messages"]))
    assert (rippling.key, rippling.value) == ("sms_consent", "Yes - I consent to receiving text messages")
    unclear = one(q("Where would you like to receive updates: SMS or WhatsApp?", "select", ["SMS", "WhatsApp"]))
    assert unclear.key == "sms_consent" and unclear.value is None
    assert one(q("Email")).key == "email"
    hours = one(q("Please confirm the number of hours per week you can work and be present in the office location "
                  "specified in the job description (full-time is 40 hours per week)"))
    assert (hours.key, hours.value) == ("hours_per_week", "40")
    assert one(q("Are you able to work on-site in our Seattle office?", "select", ["Yes", "No"])).value == "Yes"


def test_questions_about_past_employers_follow_the_master_list() -> None:  # T-Mobile, 2026-11-16
    for label in ("Have you been employed or are you currently employed with an authorized dealer of T-Mobile or "
                  "Metro by T-Mobile?",
                  "Have you previously or are you currently working as a contractor for T-Mobile?",
                  "Have you previously been DIRECTLY employed with Deutsche Telekom AG or Softbank?"):
        answer = one(q(label, "select", ["Yes", "No"]))
        assert (answer.key, answer.kind, answer.value) == ("previous_employee", "auto", "No"), label
    kalini = one(q("Have you ever worked for Kalini Industries?", "select", ["Yes", "No"]))
    assert kalini.value is None  # an employer in the master list: Vatsal answers
    # Wurl (2026-11-20): its parent company named, with "before" after the verb
    parent = one(q("Have you worked at AppLovin or any of its affiliates before?", "select", ["Yes", "No"]))
    assert (parent.key, parent.kind, parent.value) == ("previous_employee", "auto", "No")
    assert one(q("Have you worked with Python before?", "select", ["Yes", "No"])).key != "previous_employee"
    toro = one(q("Are you currently an employee of this company? If NO, continue with your application. If you are "
                 "currently working as an agency employee, contract worker, intern, or are working in any other "
                 "temporary capacity, select NO and continue with your application.", "select", ["Yes", "No"]))
    assert (toro.key, toro.kind, toro.value) == ("previous_employee", "auto", "No")  # Toro, 2026-11-23
    umb = one(q("Are you currently an active UMB employee?", "select", ["Yes", "No"]))  # UMB, 2026-12-10
    biomarin = one(q("Are you a current employee or working for BioMarin in some other capacity?", "select",
                     ["I am a current employee", "I am a contingent worker",
                      "I do not work for BioMarin in any capacity"]))  # BioMarin, 2026-12-10
    assert (biomarin.key, biomarin.value) == ("previous_employee", "I do not work for BioMarin in any capacity")
    assert (umb.key, umb.kind, umb.value) == ("previous_employee", "auto", "No")
    irco = one(q("I am a CURRENT or PREVIOUS Employee of Ingersoll Rand or Gardner Denver", "select",
                 ["No", "Yes"]))  # Ingersoll Rand, 2026-12-28
    assert (irco.key, irco.kind, irco.value) == ("previous_employee", "auto", "No")
    assert one(q("Name of your current or previous employer", "text", [])).key != "previous_employee"
    age = one(q("In order to be employed at T-Mobile, you must be at least 18 years of age. Can you meet this "
                "requirement?", "select", ["Yes", "No"]))
    assert age.key == "age_18"


def test_a_plain_upload_box_is_the_resume() -> None:  # ASML's Workday, 2026-11-16
    assert one(q("Upload a file (5MB max)", "file")).key == "resume"
    attachments = one(q("Upload a file (5MB max)", "file", required=False, description="Additional Attachments section"))
    assert attachments.key != "resume" and attachments.kind == "skip"  # Camping World, 2026-11-16
    # a box in Workday's "Resume/CV/additional documents" section is the resume's (MIPS, 2026-11-24)
    both = one(q("Upload a file (5MB max)", "file", description="Resume/CV/additional documents section"))
    assert (both.key, both.kind) == ("resume", "file")
    assert one(q("Please attach any additional documents here", "file", required=False)).key != "resume"


def test_country_of_citizenship_comes_from_the_profile() -> None:  # ASML, 2026-11-16
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.citizenship, profile.tier1.citizenship_since = "Freedonia", "2001"
    text = one(q("Please provide country of citizenship and/or permanent residency and the year granted.", "textarea"),
               profile=profile)
    assert (text.key, text.value) == ("citizenship_country", "Freedonia, since 2001 (by birth)")
    assert one(q("Country of Citizenship", "select", ["Freedonia", "Sylvania"]), profile=profile).value == "Freedonia"
    assert one(q("Country of Citizenship", "select", ["Freedonia", "Sylvania"])).kind == "unknown"  # not set: ask
    # Marvell, 2026-11-18: a country picker, not the U.S.-status question ("... permanent resident status")
    marvell = one(q("Please select all countries in which you currently hold citizenship or have an active permanent "
                    "resident status:", "multi_select", ["Freedonia", "Sylvania"]), profile=profile)
    assert (marvell.key, marvell.value) == ("citizenship_country", "Freedonia")
    status = one(q("What is your current citizenship or immigration status?", "select",
                   ["U.S. Citizen", "Permanent Resident", "None"]), profile=profile)
    assert status.key == "us_citizen"


def test_military_service_questions_are_no() -> None:  # Vatsal, 2026-11-16
    spouse = one(q("Has your spouse or domestic partner ever served in the U.S. Military?", "select",
                   ["Yes", "No", "I do not wish to answer"]))
    assert (spouse.key, spouse.value) == ("military_service", "No")
    rocket = one(q("Have you or your spouse ever been affiliated with any branch of the U.S. or Canadian Armed Forces?",
                   "select", ["Yes", "No", "Prefer not to answer"]))
    assert rocket.value == "No"
    tmobile = one(q("Please take the time to self-identify your Veterans status with the following questions. Do you "
                    "currently or have you ever served in the U.S. Military?", "select",
                    ["Yes, I am either currently serving or have served", "No, I have never served in the U.S. Armed "
                     "Forces, reserves or national guard", "I do not wish to answer"]))
    assert tmobile.value.startswith("No, I have never served")
    assert one(q("Veteran Status", "select", ["I am not a protected veteran", "I identify as a protected veteran"]),
               ).key == "eeo_veteran"
    # a box asking for the service itself, with "start date" in its label, isn't a start date (S&T Bank, 2026-11-30)
    st = one(q("Please provide any military service experience including branch of the military, start date, end date, "
               "highest rank, and responsiblities. If this is not applicable to you, please enter N/A.", "textarea"))
    assert (st.key, st.value) == ("military_service", "N/A")
    lyft = one(q("Please enter your relevant employment and military service above using the + Add Another Employment "
                 "link.", "select", ["Thank you"]))
    assert lyft.key != "military_service"  # an instruction with one choice, not a question about service


def test_confirm_you_have_read_notices_are_accepted() -> None:  # Shopify, 2026-11-16
    for label in ("Please confirm you've read and agree with our candidate NDA",
                  "Please confirm you've read our applicant privacy notice"):
        answer = one(q(label, "boolean", [label]))
        assert (answer.key, answer.kind) == ("terms_consent", "auto"), label


def test_internship_counts_full_time_starts_and_unlisted_sources() -> None:  # Shopify, 2026-11-16
    count = one(q("How many paid Data (or Data related) internships will you have completed after high school and "
                  "prior to May 31, 2027 *", "radio", ["0", "1", "2", "3", "4+"]), internships_done=2)
    assert (count.key, count.value) == ("internship_count", "2")
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.earliest_start_date.full_time = "May 2027"
    later = one(q("Would you be able to begin full time permanent employment in September 2027?", "radio",
                  ["Yes", "No"]), profile=profile)
    assert (later.key, later.value) == ("full_time_start", "Yes")
    earlier = one(q("Could you start full-time work in January 2027?", "select", ["Yes", "No"]), profile=profile)
    assert earlier.value == "No"
    social = one(q("How did you hear about us?", "select", ["Select...", "Referral", "Social Media", "University event"]))
    assert social.value == "Social Media"
    anything = one(q("How did you hear about us?", "select", ["Employee Referral", "University event"]))
    assert anything.value == "University event"  # never claims a referral


def test_a_date_box_under_a_consent_text_gets_todays_date() -> None:  # Kensho/HiredScore, 2026-11-16
    label = ("Candidate Consent: Use of AI-Assisted Screening Tool (HiredScore) S&P Global requests your consent to use "
             "HiredScore. Enter today’s date below to confirm that you have read and understand the above information.")
    a = one(q(label, "date"))
    assert a.key == "signature_date" and a.value == date.today().strftime("%m/%d/%Y")
    assert key_for(q("Do you consent to the use of AI-assisted screening (HiredScore)?", "select", ["Yes", "No"]))[0] \
        == "ai_consent"
    assert key_for(q("I consent to HiredScore reviewing my application", "date"))[0] != "ai_consent"


def test_a_list_of_countries_is_checked_against_the_profile_citizenship() -> None:  # Analog Devices, 2026-11-16
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.citizenship = "Freedonia"
    group_d = q("Are you a citizen of any of the following countries: Group D (Armenia, Azerbaijan, Belarus, China (PRC), "
                "Russia, Vietnam)", "select", ["Yes", "No"])
    assert key_for(group_d)[0] == "citizen_of_listed" and one(group_d, profile=profile).value == "No"
    listed = q("Are you a citizen of any one of these countries: Cuba, Freedonia, Iran?", "select", ["Yes", "No"])
    assert one(listed, profile=profile).value == "Yes"
    # Nasdaq, 2026-11-24: the embargoed-countries pair, not the country-name and U.S.-status answers
    recent = q("Is the most recent country from which you hold or have been granted citizenship in Cuba, Iran, North "
               "Korea, or Syria?", "select", ["Yes", "No"])
    assert key_for(recent)[0] == "citizen_of_listed" and one(recent, profile=profile).value == "No"
    residency = q("Do you currently hold permanent resident alien status (or similar designation) inside of Cuba, Iran, "
                  "North Korea, or Syria?", "select", ["Yes", "No"])
    assert key_for(residency)[0] == "listed_residency" and one(residency, profile=profile).value is None
    here = q("Are you a citizen of the country in which this job posting is located?", "select", ["Yes", "No"])
    assert key_for(here)[0] == "us_citizen"


def test_a_date_box_only_takes_a_date() -> None:  # Analog Devices, 2026-11-16: "Master of Science" became "/01/"
    done = q("When do you expect to complete your current degree program?", "date")
    assert key_for(done)[0] == "graduation_date"
    assert key_for(q("What degree are you pursuing? Enter the date you started.", "date"))[0] != "degree"
    assert key_for(q("When do you expect to complete your current degree program?", "select", ["Yes", "No"]))[0] \
        == "graduation_date"


def test_counts_pick_their_range_and_projects_are_not_internships() -> None:  # Direct Supply, 2026-11-16
    from helper.answers import count_option
    ranges = ["0", "1-3", "4-6", "7-9", "10+"]
    assert count_option(26, ranges) == "10+" and count_option(2, ranges) == "1-3" and count_option(0, ranges) == "0"
    assert count_option(6, ["Less than 5", "5 or more"]) == "5 or more"
    projects = q("How many software engineering or AI projects have you completed (personal, academic, or internship "
                 "based)?", "select", ranges)
    assert key_for(projects)[0] == "project_count"
    assert one(projects, projects_done=26).value == "10+"
    interns = q("How many paid internships will you have completed?", "select", ranges)
    assert one(interns, internships_done=2).value == "1-3"


def test_two_digit_year_terms() -> None:  # Direct Supply, 2026-11-16: "Winter '27" is December 2027
    terms = ["Winter '26", "Spring '27", "Summer '27", "Winter '27", "Spring '28", "Graduated"]
    grad = q("What is your anticipated graduation date?", "select", terms)
    assert one(grad, grad_date="December 2027").value == "Winter '27"
    assert one(grad, grad_date="May 2027").value == "Spring '27"


def test_returning_to_school_follows_the_graduation_date() -> None:  # T-Mobile, 2026-11-16
    back = q("To be eligible, students must plan to return to school. Do you intend to return to a college or university "
             "for at least one additional semester or quarter after the internship ends?", "select", ["Yes", "No"])
    assert key_for(back)[0] == "returning_to_school"
    summer = dict(employment="internship", season="summer", season_year=2027)
    assert one(back, grad_date="December 2027", **summer).value == "Yes"
    assert one(back, grad_date="May 2027", **summer).value == "No"
    # Atlanta Fed, 2026-12-03: "continue enrollment" went to the degree key, no option fit, and it was left blank
    stay = q("Will you continue enrollment in that degree program (if enrolled) at the end of the internship?", "select",
             ["Yes", "No"])
    assert key_for(stay)[0] == "returning_to_school"
    assert one(stay, grad_date="December 2027", **summer).value == "Yes"
    later = q("Will you be continuing your studies after the internship ends?", "select", ["Yes", "No"])
    assert key_for(later)[0] == "returning_to_school"
    someday = q("Do you plan to continue your education in the future?", "select", ["Yes", "No"])
    assert key_for(someday)[0] != "returning_to_school"


def test_a_major_fits_when_the_posting_names_his_field() -> None:  # Atlanta Fed, 2026-12-03
    fits = q("Does your major correspond with the job posting and the nature of the work?", "select", ["Yes", "No"])
    assert key_for(fits)[0] == "major_fits"

    def posting(text: str):  # type: ignore[no-untyped-def]
        return FIGMA.model_copy(update={"description_text": text})

    assert one(fits, job=posting("Pursuing a degree in Computer Science or a related field.")).value == "Yes"
    assert one(fits, job=posting("Open to all STEM majors.")).value == "Yes"
    events = posting("PREFERRED MAJORS: Hospitality or Event Management, Business Administration. Delays stem from "
                     "vendors.")
    assert one(fits, job=events).value is None  # a judgment call: Claude, or Vatsal
    listed = q("Please list your major and any coursework relevant to this position", "text")
    assert one(listed).value == PROFILE.tier1.major


def test_unlabelled_upload_boxes_get_the_resume_then_the_letter() -> None:  # Laborie on Jobvite, 2026-11-16
    boxes = [q("File", "file", required=False, name="file-0"), q("File", "file", required=False, name="file-1")]
    plan = plan_answers(boxes, ctx()).answers
    assert plan[0].key == "resume" and plan[0].kind == "file"
    assert plan[1].key == "cover_letter"
    labelled = [q("Resume/CV", "file", name="resume"), q("File", "file", required=False, name="file-1")]
    plan = plan_answers(labelled, ctx()).answers
    assert plan[0].key == "resume" and plan[1].key is None  # a named resume box: the extra box stays empty
    paycor = q("Upload a text, word or pdf file by clicking a link below, or drag and drop into this box. Choose a File "
               "Google Drive Dropbox", "file", required=False, name="generic:fileUpload")  # Dallas Mavericks, 2026-12-23
    (box,) = plan_answers([paycor], ctx()).answers
    assert box.key == "resume" and box.kind == "file"
    venetian = q("My Documents Upload either DOC, DOCX, PDF or TXT file types (1 MB max)", "file", required=False,
                 name="generic:field-1")  # The Venetian Resort, 2026-12-30
    (box,) = plan_answers([venetian], ctx()).answers
    assert box.key == "resume" and box.kind == "file"
    extra = q("My Documents Upload any additional documents", "file", required=False, name="generic:field-2")
    assert plan_answers([extra], ctx()).answers[0].key is None


def test_an_autofill_upload_beside_the_resume_box_stays_empty() -> None:  # Dover's form, 2026-12-31
    autofill = q("Autofill from resume Drag & drop or upload to autofill your application.", "file", required=False,
                 name="generic:field-0")
    box, resume = plan_answers([autofill, q("Resume", "file", name="generic:field-4")], ctx()).answers
    assert (box.key, box.kind, box.value) == (None, "skip", None)
    assert (resume.key, resume.kind) == ("resume", "file")
    (only,) = plan_answers([autofill], ctx()).answers  # with no other box it's the way to give the form a resume
    assert (only.key, only.kind) == ("resume", "file")


def test_company_sites_get_a_us_phone_without_the_plus() -> None:  # Boston Scientific, 2026-11-17
    from helper.models import Job
    phone = q("Phone number", "text")
    site = Job(company="Acme", role_title="Intern", description_text="x", source="test", fetched_at="now", ats="eightfold")
    board = Job(company="Acme", role_title="Intern", description_text="x", source="test", fetched_at="now", ats="greenhouse")
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.phone = "+15550100000"
    assert one(phone, job=site, profile=profile).value == "555-010-0000"
    assert one(phone, job=board, profile=profile).value == "+15550100000"


def test_rules_from_the_first_job_hunt_night() -> None:  # 2026-11-17
    legally = q("Can you legally work in the US now or anytime in the future without sponsorship?", "select",
                ["Yes, I can work WITHOUT sponsorship now and in the FUTURE", "No, I will need sponsorship now or in the future"])
    assert key_for(legally)[0] == "work_authorization" and one(legally).value.startswith("Yes")
    na = q("What is your current visa status? Choose Not Applicable if you do not require sponsorship.", "text")
    assert one(na).value == "Not Applicable"
    put_na = q("If you require sponsorship to work in the United States, please indicate the type of visa you currently "
               "hold. If you do not require a visa please put NA.", "textarea")
    assert one(put_na).value == "NA"
    plain = q("What is your current visa status?", "select", ["F-1", "H-1B", "Other"])
    assert one(plain).value is None  # a visa type: Vatsal answers it
    permanent = q("Do you have legal authority to work permanently in the United States?", "select", ["Yes", "No"])
    assert key_for(permanent)[0] == "permanent_work" and one(permanent).value == "No"
    salary = q("What are your salary expectations? (number only please)", "text")
    assert one(salary).value is None  # "Negotiable" can't go in a numbers-only box: Vatsal decides


def test_his_answers_to_bmw_s_co_op_questions_are_reused(repo: Path) -> None:
    from helper.apply import _approved, remember
    from helper.config import Paths

    paths = Paths(repo)
    labels = ("Are you able to commit to three (3) co-op rotations?",
              "If you are supposed to graduate prior to the end of your three co-op rotations, would you be willing to defer "
              "your graduation to maintain your eligibility in our student programs?")
    asked = [FormQuestion(label=label, field_name=f"q{i}", type="radio", required=True, options=["Yes", "No"])
             for i, label in enumerate(labels)]
    left = plan_answers(asked, ctx()).answers
    assert [a.value for a in left] == [None, None]  # his to answer
    for a, pick in zip(left, ("No", "Yes")):
        a.value, a.kind, a.status, a.source = pick, "auto", "approved", "Vatsal, in the window"
    assert remember(paths, left) == 2
    again = ctx()
    again.approved = _approved(paths)
    assert [a.value for a in plan_answers(asked, again).answers] == ["No", "Yes"]


def test_remembered_written_answers_never_beat_a_rule() -> None:  # a remembered "Winter '27", 2026-11-17
    remembered = AnswersFile(answers=[ApprovedAnswer(id="grad", question_patterns=[r"anticipated graduation date"],
                                                     answer="Winter '27", approved_on="2026-11-16")])
    grad = q("What is your anticipated graduation date?", "text")
    assert one(grad, approved=remembered, grad_date="December 2027").value == "December 2027"


def test_an_upload_box_named_resume_takes_the_resume_and_a_paste_box_doesnt() -> None:  # Capstone, 2026-12-23
    upload = q("Use the button below to upload any files associated with your application. Please only use DOC, DOCX, "
               "TXT or PDF files 10 MB or smaller", "file", required=False, name="generic:resume")
    paste = q("Text Resume", "textarea", required=False, name="generic:text")
    plan = {a.field: a for a in plan_answers([paste, upload], ctx()).answers}
    assert (plan["generic:resume"].key, plan["generic:resume"].kind) == ("resume", "file")
    assert plan["generic:text"].kind != "file"
    letter = one(q("Cover Letter", "textarea", required=False, name="generic:cl"))
    assert letter.key == "cover_letter"  # a letter box still gets the letter's text
    # Gusto labels both boxes "Click or drag over to replace the file"; their names say which is which (Anyware, 12-24)
    gusto = [q("Click or drag over to replace the file", "file", required=False, name="generic:job_applicant[resume]"),
             q("Click or drag over to replace the file", "file", required=False,
               name="generic:job_applicant[cover_letter]")]
    keys = {a.field: a.key for a in plan_answers(gusto, ctx()).answers}
    assert keys == {"generic:job_applicant[resume]": "resume", "generic:job_applicant[cover_letter]": "cover_letter"}


def test_an_employer_follow_up_isnt_the_school_and_a_read_box_is_ticked() -> None:  # KIPP DC, 2026-12-23
    team = one(q("If yes, which school or team were you employed with?", "text", required=False))
    assert team.key != "school" and team.value != "Northeastern University"
    read = one(q("I have read and understand this statement.", "boolean", ["I have read and understand this statement."],
                 required=False))
    assert (read.key, read.value) == ("terms_consent", "Yes")
    # the choice carries the form's own mark (SetPoint's Paylocity form, 2027-01-01: it came to Claude)
    marked = "I have read and accept the above acknowledgement"
    for mark in (" (required)", " *", ""):
        a = one(q(marked, "boolean", [marked + mark], required=True))
        assert (a.key, a.kind, a.value) == ("terms_consent", "auto", "Yes"), mark
    licensed = "I have a valid driver's license"
    assert one(q(licensed, "boolean", [licensed + " (required)"], required=True)).key != "terms_consent"


def test_an_i_agree_to_a_named_privacy_policy_box_is_ticked() -> None:  # BE&K's ApplicantPro, 2026-12-23
    box = one(q("I agree to isolved Talent Acquisition's Privacy Policy.", "boolean",
                ["I agree to isolved Talent Acquisition's Privacy Policy."]))
    assert (box.key, box.value) == ("terms_consent", "Yes")


def test_an_if_referred_box_gets_the_word_it_asks_for() -> None:  # State of Indiana, 2026-12-23
    box = one(q('If referred, include the name of the referrer. If this does not apply to you, type "None" in this '
                "field.", "textarea"))
    assert (box.key, box.value) == ("followup_na", "None")


def test_an_ai_tool_opt_out_notice_gets_opt_in() -> None:  # Neurocrine, 2026-12-23
    label = ("Company may use an artificial intelligence (AI) tool to support parts of the hiring process, such as "
             "reviewing applications, analyzing resumes, or assessing responses. Optionally you may opt-out to exclude "
             "your application from (AI) tool evaluation.")
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.ai_screening_consent.value = "Yes"
    answer = one(q(label, "select", ["Opt-In", "Opt-Out"]), profile=profile)
    assert (answer.key, answer.value) == ("ai_consent", "Opt-In")


def test_a_remembered_multi_select_keeps_every_choice() -> None:  # Cognitiv, 2026-12-23: only "Spark" came back
    remembered = AnswersFile(answers=[ApprovedAnswer(id="tools", question_patterns=[r"which of these have you used"],
                                                     answer="Spark; Flink; Kafka; PyTorch; SQL at scale",
                                                     approved_on="2026-12-23")])
    tools = q("Which of these have you used hands-on (internship, research or project, not just a class)?",
              "multi_select", ["Spark", "Flink", "Kafka", "Airflow", "PyTorch", "SQL at scale", "None"])
    assert one(tools, approved=remembered).value == "Spark; Flink; Kafka; PyTorch; SQL at scale"
    fewer = tools.model_copy(update={"options": ["Spark", "Flink", "None"]})  # a choice this form lacks: not remembered
    assert one(fewer, approved=remembered).source != "data/answers.yaml (remembered)"


def test_a_sponsorship_question_that_says_visa_status_stays_a_sponsorship_question() -> None:
    q1 = q("Will you now or in the future require sponsorship for employment visa status?", "select", ["Yes", "No"])
    assert key_for(q1)[0] == "sponsorship" and one(q1).value == "No"


def test_a_hispanic_only_ethnicity_question_and_an_armed_forces_member_question() -> None:  # Soros, 2026-11-17
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.eeo.hispanic_latino = "No"
    ethnicity = one(q("What is your ethnicity? (please check all that apply)", "multi_select",
                      ["Hispanic or Latino", "Not Hispanic or Latino", "I don't wish to answer"]), profile=profile)
    assert ethnicity.key == "eeo_hispanic" and ethnicity.value == "Not Hispanic or Latino"
    race = one(q("What is your race/ethnicity?", "select", ["Asian", "White", "Hispanic or Latino", "Decline"]))
    assert race.key == "eeo_race"
    member = one(q("Are you a veteran or active member of the armed forces?", "select", ["Yes ", "No ", "I don't wish to answer"]))
    assert member.key == "military_service" and member.value.strip() == "No"


def test_the_f1_student_question_follows_the_profile() -> None:  # Boston Scientific, 2026-11-17
    question = q("Are you an F1 student who has or will be applying for CPT, OPT, or STEM OPT?", "radio", ["Yes", "No"])
    assert one(question).kind == "unknown"  # the sample profile doesn't say
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.f1_student.value = "Yes"
    answer = one(question, profile=profile)
    assert (answer.key, answer.value) == ("f1_student", "Yes")
    assert one(q("Are you currently on an F-1 visa?", "select", ["Yes", "No"]), profile=profile).value == "Yes"
    sponsor = one(q("Will you require sponsorship now or in the future (including F-1 OPT)?", "select", ["Yes", "No"]),
                  profile=profile)
    assert sponsor.key == "sponsorship"
    # Blue Cross Blue Shield of Massachusetts (2026-12-03): "a Student Visa" names no F-1, and its follow-up asks the type
    student = one(q("Are you currently on a Student Visa?", "select", ["Yes", "No"]), profile=profile)
    assert (student.key, student.value) == ("f1_student", "Yes")
    kind = one(q("Please specify the type of Visa.", "textarea"), profile=profile)
    assert (kind.key, kind.value) == ("visa_type", "F-1")
    assert one(q("Please specify the type of Visa.", "textarea")).value is None  # the sample profile doesn't say
    visas = ["Not Applicable", "E-3", "F-1", "H-1B", "J-1", "L-1", "O-1", "TN"]  # Siemens, 2026-12-25
    status = one(q("Indicate your Visa Status", "select", visas), profile=profile)
    assert (status.key, status.value) == ("visa_type", "F-1")
    assert one(q("Please indicate whether you will need a change of visa status", "select", ["Yes", "No"]),
               profile=profile).key != "visa_type"


def test_unrestricted_unlimited_authorization_is_permanent_work() -> None:  # Motorola Solutions, 2026-12-03
    label = ("As required by the Immigration Reform and Control Act of 1986 (IRCA), Motorola has a legal obligation to "
             "employ only persons who can establish identity and authorization to work in the United States. Do you "
             "currently have unrestricted employment authorization that will allow you to work with any employer in the "
             "United States for an unlimited duration?")
    answer = one(q(label, "select", ["Yes", "No"]))
    assert answer.key == "permanent_work" and answer.value == "No"


def test_an_unrestricted_right_to_work_is_permanent_work() -> None:  # Salesforce and AAA, 2026-12-09: both got Yes
    for label in ("Do you have the unrestricted right to work in the country to which you're applying? (You must answer "
                  "“No” if you are on any visa or possess any government issued work authorization document that has "
                  "an expiration date; you should answer “Yes” if you have DACA or TPS authorization in the US)",
                  "Can you, after employment, submit verification of your unrestricted legal right to work in the "
                  "United States?"):
        answer = one(q(label, "select", ["Yes", "No"]))
        assert (answer.key, answer.value) == ("permanent_work", "No"), label
    # the plain questions keep the work-authorization Yes
    assert one(q("Are you legally authorized to work in the United States?", "select", ["Yes", "No"])).key \
        == "work_authorization"


def test_work_without_restrictions_is_permanent_work() -> None:  # adidas, 2027-01-01; Sharp and Freddie Mac got Yes
    for label in ("Are you eligible to work in the US without restrictions?",
                  "Are you legally authorized to work in the United States without restrictions?",
                  "Are you authorized to work in the U.S. without restriction or sponsorship?",
                  "I have the legal right to work in the United States without restriction or sponsorship.",
                  "Do you currently possess unrestricted lawful authorization to work in the U.S.? (If you begin "
                  "employment, you will be required to provide proof of your identity and eligibility to work in the "
                  "United States as a condition of employment.)",
                  "Do you have unrestricted work authorization in the United States?",
                  "Do you have unlimited and unrestricted authorization to work in the United States?"):
        answer = one(q(label, "select", ["Yes", "No"]))
        assert (answer.key, answer.value) == ("permanent_work", "No"), label
    # sponsorship alone, and hours, are other questions
    answer = one(q("Are you authorized to work in the United States without sponsorship?", "select", ["Yes", "No"]))
    assert (answer.key, answer.value) == ("work_authorization", "Yes")
    for label in ("Are you eligible to work all shifts without restrictions?",
                  "Do you currently have unrestricted work authorization for the United States, or would you require "
                  "sponsorship for a working visa?"):
        assert one(q(label, "select", ["Yes", "No"])).key != "permanent_work", label


def test_permit_ai_processing_questions_opt_in() -> None:  # Labcorp, 2026-11-17: "answer yes always"
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.ai_screening_consent.value = "Yes"
    for label in ("Do you permit Labcorp to process your data using Artificial Intelligence (AI) tools to evaluate you "
                  "against the listed job qualifications of the role? Opting out will not result in any adverse "
                  "employment action.",
                  "Do you permit Labcorp to process your data to consider you for future job openings using Artificial "
                  "Intelligence (AI) tools ? Opting out will not result in any adverse employment action."):
        answer = one(q(label, "select", ["Yes", "No"]), profile=profile)
        assert (answer.key, answer.value) == ("ai_consent", "Yes")
    assert one(q("Are you legally authorized to work in the United States?", "select", ["Yes", "No"]),
               profile=profile).key == "work_authorization"


def test_a_covenant_not_to_compete_is_the_restrictions_question() -> None:  # Little Caesars, 2026-11-17
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.employment_restrictions.value = "No"
    answer = one(q("Are you under any obligation to a current or previous employer, through a covenant not to compete, "
                   "or otherwise restricted in your acceptance of employment with a competitive firm?", "select",
                   ["Yes", "No"]), profile=profile)
    assert (answer.key, answer.value) == ("employment_restrictions", "No")
    # Staples, 2026-12-02: the words written apart, and "competition"
    answer = one(q("Have you signed an Agreement with a current/previous employer containing a provision relating to "
                   "confidentiality of information, non competition, or non solicitation?", "radio", ["Yes", "No"]),
                 profile=profile)
    assert (answer.key, answer.value) == ("employment_restrictions", "No")


def test_highest_education_completed_is_the_finished_degree() -> None:  # Scout Motors, 2026-11-18
    from helper.models import EducationEntry

    profile = PROFILE.model_copy(deep=True)
    profile.education.append(EducationEntry(school="Sample Institute", degree="Bachelor of Engineering",
                                            major="Computer Engineering", location="Sample City", start="August 2021",
                                            end="May 2025"))
    options = ["High school or equivalent", "Bachelor's degree or international equivalent",
               "Master's degree or international equivalent", "Doctorate"]
    done = one(q("What is the highest level of education you have completed?", "select", options), profile=profile)
    assert (done.key, done.value) == ("degree_completed", "Bachelor's degree or international equivalent")
    assert one(q("Highest level of education", "select", options), profile=profile).key == "degree"
    merck = ["High School Diploma/GED", "Associates Degree/LPN", "BA/BS/BSN", "MA/MS/MBA", "PharmD", "PhD",
             "None of the Above"]  # Merck, 2026-11-24
    done = one(q("Indicate the highest level of education that you have completed:", "select", merck), profile=profile)
    assert (done.key, done.value, done.kind) == ("degree_completed", "BA/BS/BSN", "auto")


def test_ai_matching_consent_opts_in() -> None:  # Merck, 2026-11-24
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.ai_screening_consent.value = "Yes"
    options = ["By checking this box, I consent to the use of AI tools in the recruitment process and to the processing "
               "of my personal information to match me with future opportunities.",
               "By checking this box, I consent to the processing of my personal information, but I want to opt out of "
               "the use of AI tools to match me with future opportunities."]
    answer = one(q("Use of AI for Future AI Matching (Optional)", "select", options), profile=profile)
    assert (answer.key, answer.value) == ("ai_consent", options[0])


def test_a_phone_type_list_without_mobile_gets_personal_primary() -> None:  # BMO, 2026-11-18
    answer = one(q("Phone Device Type", "select", ["Business Primary", "Business Secondary", "Personal Primary",
                                                    "Personal Secondary"]))
    assert answer.value == "Personal Primary"
    assert one(q("Phone Device Type", "select", ["Home", "Mobile", "Work"])).value == "Mobile"
    # Freddie Mac, 2026-12-14
    assert one(q("Phone Device Type", "select", ["Cellular", "Corporate Cellular", "Phone"])).value == "Cellular"
    assert one(q("Phone Device Type", "select", ["Cellphone", "Fax", "Landline"])).value == "Cellphone"  # Tyson


def test_the_county_comes_from_the_profile_address() -> None:  # Great American's Workday, 2026-11-18
    county = one(q("County", "text", name="workday:regionSubdivision1"))
    assert (county.key, county.value) == ("address_county", "Example County")
    assert one(q("County", "text")).key == "address_county"
    assert one(q("Country", "select", ["United States", "Canada"])).key == "address_country"


def test_a_yes_no_question_naming_the_resume_is_not_the_upload() -> None:  # Scout, 2026-11-18
    confirm = one(q("I confirm that the information I have provided in my application and resume is true, complete, "
                    "and accurate to the best of my knowledge.", "select", ["Yes", "No"]))
    assert confirm.kind != "file" and confirm.key != "resume"
    assert one(q("Resume/CV", "file")).key == "resume"


def test_a_place_past_a_search_box_s_first_entries_is_searched_for() -> None:
    # Fortinet and Ralliant (2026-11-20): Oracle's ZIP Code, City and County boxes show the first 500 places of every
    # U.S. place until something is typed, so the profile's own was "not an option" and went to Claude, who couldn't
    # give it either. It's now put in the list's shape and searched for when the box is filled.
    profile = PROFILE.model_copy(deep=True)
    address = profile.tier1.address
    address.postal_code, address.city, address.county, address.state = "55555", "Springfield", "Example County", "Washington"
    zips = ["00501, Holtsville, Suffolk, NY", "00544, Holtsville, Suffolk, NY", "01001, Agawam, Hampden, MA"]
    cities = ["Aaronsburg, Centre, PA", "Abbeville, Abbeville, SC"]
    counties = ["Abbeville, SC", "Acadia, LA"]

    def box(label: str, options: list[str], searchable: bool = True) -> FormQuestion:
        return FormQuestion(label=label, field_name="generic:" + label, type="select", options=options, required=True,
                            searchable=searchable)

    for label, options, wanted in (("ZIP Code", zips, "55555, Springfield, Example, WA"),
                                   ("City", cities, "Springfield, Example, WA"),
                                   ("County", counties, "Example, WA")):
        a = one(box(label, options), profile=profile)
        assert (a.kind, a.value, a.searchable) == ("auto", wanted, True), (label, a)
    # the entry itself when the box already shows it, never a town that only shares the ZIP code
    shown = ["55555, Shelbyville, Example, WA", "55555, Springfield, Example, WA"]
    assert one(box("ZIP Code", shown), profile=profile).value == "55555, Springfield, Example, WA"
    # a plain dropdown's list is whole: no option, no answer
    assert one(box("ZIP Code", zips, searchable=False), profile=profile).kind == "unknown"
    # MAPEI's Oracle lists leave the county out (2026-12-25): "City, ST" and "ZIP, City, ST"
    assert one(box("City", ["Aberdeen, WA", "Abilene, TX"]), profile=profile).value == "Springfield, WA"
    assert one(box("Postal Code", ["00501, Holtsville, NY", "00544, Holtsville, NY"]),
               profile=profile).value == "55555, Springfield, WA"
    # a list in another shape (bare town names) isn't guessed at
    assert one(box("City", ["Aberdeen", "Abilene"]), profile=profile).kind == "unknown"
    # EXL's Oracle list writes the state out (2026-12-17): the place goes in that shape
    spelled = ["00501, Holtsville, Suffolk, New York", "00601, Adjuntas, Adjuntas, Puerto Rico",
               "01001, Agawam, Hampden, Massachusetts"]
    a = one(box("Postal Code", spelled), profile=profile)
    assert (a.kind, a.value, a.searchable) == ("auto", "55555, Springfield, Example, Washington", True), a


def test_a_required_statement_whose_one_choice_acknowledges_is_ticked() -> None:  # EXL's Oracle form, 2026-12-17
    for label, choice in (("EXL maintains a list of restricted locations from which employees may not perform work. I "
                           "agree that I will not perform EXL work from a restricted or otherwise unapproved location.",
                           "I agree"),
                          ("I understand that any offer will be contingent on completion of applicable background "
                           "screening and employment-eligibility verification, including Form I-9 and E-Verify.",
                           "I acknowledge"),
                          ("I understand that if I am selected as a finalist candidate, I will be required to attend an "
                           "in-person interview at an EXL office.", "I acknowledge")):
        a = one(q(label, "radio", [choice]))
        assert (a.key, a.kind, a.value) == ("terms_consent", "auto", choice), label
    # an optional one could be a marketing opt-in, and a real choice between answers is never assumed
    assert one(q("I understand that EXL may contact me about future roles.", "radio", ["I agree"],
                 required=False)).key != "terms_consent"
    assert one(q("Do you agree to relocate?", "radio", ["I agree", "I do not agree"])).key != "terms_consent"


def test_a_salary_list_of_ranges_takes_the_one_holding_the_posted_midpoint() -> None:  # EXL, 2026-12-17
    from helper.answers import money_option
    from helper.models import Job

    ranges = ["Below $20,000", "$20,000 – $29,999", "$50,000 – $59,999", "$60,000 – $69,999",
              "$400,000 and above"]
    assert money_option(55000, ranges) == "$50,000 – $59,999"
    assert money_option(15000, ranges) == "Below $20,000" and money_option(500000, ranges) == "$400,000 and above"
    assert money_option(35000, ranges) is None  # no range holds it
    assert money_option(34, ["$20-$29 per hour", "$30-$39 per hour", "$40+ per hour"]) == "$30-$39 per hour"
    assert money_option(80000, ["$70K-$90K", "$90K-$110K"]) == "$70K-$90K"
    job = Job(company="EXL", role_title="Junior Developer", description_text="US Salary Range- $50K-$60K",
              source="test", fetched_at="now")
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.salary_from_posting = True
    a = one(q("What are your annual base salary range expectations?", "select", ranges), job=job, profile=profile)
    assert (a.kind, a.value) == ("auto", "$50,000 – $59,999")


def test_a_major_question_that_asks_why_goes_to_claude() -> None:  # NinjaHoldings, 2026-12-17
    a = one(q("What is your major? Please describe why you feel it is applicable to our summer internship.", "textarea"))
    assert (a.key, a.kind) == (None, "free_text")  # the bare "Computer Science" would have gone out by auto-submit
    assert one(q("What is your major?")).key == "major"
    assert one(q("Major", "select", ["Computer Science", "Business"])).key == "major"


def test_a_box_saying_he_has_read_the_privacy_information_is_ticked() -> None:  # Honeywell Aerospace on Oracle, 2026-11-20
    a = one(q("I have read the Important Privacy Information", "boolean", ["I have read the Important Privacy Information"]))
    assert (a.key, a.kind, a.value) == ("terms_consent", "auto", "Yes")
    assert one(q("I have read the job description and meet its requirements", "boolean", ["Yes"])).key != "terms_consent"


def test_arbitration_and_gdpr_acknowledgments_are_accepted() -> None:  # Illumio's Ashby form, Vatsal 2026-11-28
    for label in ("Arbitration Acknowledgment:", "GDPR Acknowledgement"):
        a = one(q(label, "radio", ["I Acknowledge/Accept this Statement"]))
        assert (a.key, a.kind, a.value) == ("terms_consent", "auto", "I Acknowledge/Accept this Statement"), label
    box = one(q("I acknowledge and agree to the Arbitration Agreement", "boolean", ["Yes"]))
    assert (box.key, box.value) == ("terms_consent", "Yes")
    # Acuity's required boxes on SuccessFactors' application page have no choices of their own (2026-12-31)
    for label in ("I agree with the statements above", "I acknowledge and agree with the statements above"):
        box = one(q(label, "boolean"))
        assert (box.key, box.kind, box.value) == ("terms_consent", "auto", "Yes"), label
    prism = "I confirm that I have read, understand and agree to the above statement."  # eGourmet's form, 2026-12-31
    box = one(q(prism, "boolean", [prism], required=False))
    assert (box.key, box.kind, box.value) == ("terms_consent", "auto", "Yes")
    license_ = "I confirm that I have a valid driver's license"
    assert one(q(license_, "boolean", [license_])).key != "terms_consent"


def test_statements_that_his_rules_answer_no_to_get_the_none_choice() -> None:  # Honeywell, 2026-11-20
    statements = ["You are a current or former government official including US military service member or civilian "
                  "employee of the US government",
                  "You have a family member, close friend, or person related to you or who referred you in a government "
                  "position or politically exposed that could represent a conflict of interest or appear as one",
                  "You are now serving or have served as an \u201cAdvisor,\u201d \u201cConsultant,\u201d or "
                  "\u201cspecial Government employee\u201d to any U.S. Government agency (such as DoD or NASA)?",
                  "No statements apply to me"]
    a = one(q("Check all of the following statements that apply to you:", "multi_select", statements))
    assert (a.kind, a.value) == ("auto", "No statements apply to me")
    # a statement his rules don't settle (a skill, a preference) leaves the question to him
    mixed = one(q("Check all of the following statements that apply to you:", "multi_select",
                  ["I have a valid driver's license", "No statements apply to me"]))
    assert mixed.kind != "auto"


def test_a_third_address_line_stays_empty() -> None:  # Honeywell and Fortinet on Oracle, 2026-11-20
    third = one(q("Address Line 3", "text", required=False))
    assert third.kind == "skip" and third.value is None
    assert one(q("Address Line 1")).value == PROFILE.tier1.address.street


def test_a_languages_section_is_answered_from_the_spoken_languages() -> None:
    # Advance Auto's Workday (2026-11-21) required a Language and its "Overall" level on My Experience; Vatsal: English,
    # Fluent. The sample profile has none, so it's set here.
    profile = PROFILE.model_copy(deep=True)
    from helper.models import SpokenLanguage

    profile.tier1.spoken_languages = [SpokenLanguage(language="English", level="Fluent")]
    section = "Languages section"
    scale = ["Beginner", "Intermediate", "Advanced", "Fluent", "Native"]
    language = one(q("Language", "prompt", description=section), profile=profile)
    assert (language.kind, language.value) == ("auto", "English")
    overall = one(q("Overall", "select", scale, description=section), profile=profile)
    assert (overall.kind, overall.value) == ("auto", "Fluent")
    # a scale without "Fluent": its top level short of native
    reading = one(q("Reading", "select", ["Beginner", "Intermediate", "Advanced", "Native"], description=section),
                  profile=profile)
    assert (reading.kind, reading.value) == ("auto", "Advanced")
    fluent = one(q("I am fluent in this language.", "boolean", ["I am fluent in this language."], required=False,
                   description=section), profile=profile)
    assert (fluent.kind, fluent.value) == ("auto", "Yes")
    # Home Depot's "Language 1 panel" asks "Read", "Speak" and "Write" (2026-12-17: they came to Claude)
    for label in ("Read", "Speak", "Write"):
        level = one(q(label, "select", ["Basic", "Fluent", "Intermediate"], description="Language 1 panel"),
                    profile=profile)
        assert (level.key, level.kind, level.value) == ("language_level", "auto", "Fluent"), label
    # without the profile value it's his to answer, and a "language" question elsewhere isn't this rule's
    assert one(q("Overall", "select", scale, description=section)).kind == "unknown"
    other = one(q("Language", "text", description="primaryQuestionnaire section"), profile=profile)
    assert other.value != "English" or other.source != "profile spoken_languages"



def test_deferred_compensation_he_holds_is_none() -> None:  # iCapital, 2026-12-07
    label = ("What forms of deferred compensation do you currently have (e.g., unpaid or deferred bonus, equity, or other "
             "long-term incentive), and what is the approximate value?")
    box = one(q(label, "textarea"))
    assert (box.key, box.value) == ("deferred_comp", "None")
    choice = one(q("Would you forfeit any unvested equity or bonus by leaving your current employer?", "select", ["Yes", "No"]))
    assert (choice.key, choice.value) == ("deferred_comp", "No")
    # what he wants is still the salary rule
    assert key_for(q("What is your desired total annual compensation when considering an equity award?", "text"))[0] == "salary"


def test_heartflow_smartsheet_ally_and_northmarq_questions() -> None:  # 2026-12-07: each came to Claude or went wrong
    from helper.answers import Pay, posted_pay

    yes_no = ["Yes", "No"]
    hcp = one(q("Are any of your immediate family members practicing health care professionals that may use or "
                "purchase Heartflow products?", "select", yes_no))
    assert (hcp.key, hcp.value) == ("relatives_officials", "No")
    fda = one(q("Have you ever been or currently debarred by the U.S. FDA or excluded by the OIG?", "select", yes_no))
    assert (fda.key, fda.value) == ("clean_record", "No")
    for bms in ("Are you or have you ever appeared on the HHS/OIG List of Excluded Individuals/Entities?",
                "Are debarment proceedings pending or to your knowledge threatened?",
                "Have you ever been investigated for or disqualified or restricted by the FDA or HHS from receiving "
                "investigational drugs?",
                "Are you currently the subject of any pending inquiry by any governmental entity or licensing "
                "association?"):
        assert (one(q(bms, "select", yes_no)).key, one(q(bms, "select", yes_no)).value) == ("clean_record", "No"), bms
    assert key_for(q("What state do you currently reside in?", "select", ["Alabama", "Alaska"]))[0] == "address_state"
    onsite = one(q("As part of this position, you will be required to be in the San Francisco office. Are you ok with "
                   "this requirement?", "select", yes_no))
    assert (onsite.key, onsite.value) == ("onsite_ok", "Yes")
    # a school list without his school: "Other", filled without asking; his school when it's listed
    school = one(q("Which university are you currently attending?", "select", ["Berkeley", "Stanford", "Other"]))
    assert (school.key, school.value, school.kind) == ("school", "Other", "auto")
    listed = one(q("Which university are you currently attending?", "select", ["Berkeley", "Example University", "Other"]))
    assert listed.value == "Example University"
    notice = one(q("Applicant Privacy Notice", "select", ["I acknowledge receipt of the Applicant Privacy Notice."]))
    assert (notice.key, notice.value) == ("terms_consent", "I acknowledge receipt of the Applicant Privacy Notice.")
    # Ally's aside about sponsorship made this a sponsorship question, and its "No" was sent
    proof = one(q("If hired, can you produce proof that you are eligible to work in the U.S.? (Ally will not seek to "
                  "sponsor you for an employment visa at any time either now or in the future.)", "select", yes_no))
    assert (proof.key, proof.value) == ("work_authorization", "Yes")
    bms = one(q("Do you currently have legal authorization to work for any employer in the United States? (For example "
                "but not limited to: US Citizen, Green Card Holder, Employer Sponsored Visa Holder, EAD Card Holder)",
                "select", yes_no))
    assert (bms.key, bms.value) == ("work_authorization", "Yes")
    canadian = PROFILE.model_copy(deep=True)
    canadian.tier1.citizenship = "Canada"  # the fictional sample profile has none
    export = q("To perform this role, an export license would be required for a citizen or national of a Group E "
               "country as identified by the U.S. Export Administration Regulations (currently Cuba, Iran, North Korea, "
               "or Syria); however, RTX will not seek an export authorization for this role. If you would require an "
               "export license, please do not proceed with this application.", "select",
               ["Do not proceed with application", "Proceed with application"])
    rtx = one(export, profile=canadian)
    assert (rtx.key, rtx.kind, rtx.value) == ("export_license_listed", "auto", "Proceed with application")
    canadian.tier1.citizenship = "Iran"
    assert one(export, profile=canadian).value is None  # his call, never "Proceed"
    credits = one(q("How many credit hours towards your degree do you anticipate having completed by the time you "
                    "would start this position?"))  # RTX: the degree rule typed "Master of Science"
    assert (credits.key, credits.value) == ("credit_hours", None)
    lawful = one(q("Do you have lawful authorization to work in the U.S.?", "select", yes_no))  # National Life
    assert (lawful.key, lawful.value) == ("work_authorization", "Yes")
    # Roku and Ensign-Bickford, 2026-12-10: an adverb before "work", and "live and work"
    for label in ("Are you authorized to lawfully work for Roku in the country to which you are applying?",
                  "Do you have a legal right to live and work in the US?"):
        got = one(q(label, "select", yes_no))
        assert (got.key, got.value) == ("work_authorization", "Yes"), label
    assert key_for(q("Will you now or in the future require sponsorship, employment, immigration support or otherwise "
                     "to work legally in the U.S.?", "select", yes_no))[0] == "sponsorship"
    assert key_for(q("Electronic Signature (type your name):"))[0] == "full_name"  # Armstrong
    assert key_for(q("Signature"))[0] == "full_name"  # OpenBots on Paycor, 2026-12-26
    assert key_for(q("Signature and Date"))[0] != "full_name"
    # Westinghouse (2026-12-09): planned as the first name alone
    assert key_for(q("Electronic Signature : Please sign with your full name (first name and last name or surname)"))[0] \
        == "full_name"
    assert key_for(q("First Name"))[0] == "first_name"
    # cents after a comma-grouped amount ended the range at its low end (Northmarq)
    assert posted_pay("The salary range is $75,000.00 to $90,000.00 annually.") == Pay(75000, 90000, "year")


def test_waymo_persona_and_thorlabs_questions() -> None:  # 2026-12-08: each came to Claude
    yes_no = ["Yes", "No"]
    # where he lives, from his address (the sample profile lives in Springfield, state "ST")
    houston = one(q("Do you currently reside in Houston, TX?", "yesno", yes_no))
    assert (houston.key, houston.kind, houston.value) == ("reside_in_place", "auto", "No")
    assert one(q("Do you currently reside in Springfield?", "select", yes_no)).value == "Yes"
    assert one(q("Are you located in the United States?", "select", yes_no)).value == "Yes"
    washington = PROFILE.model_copy(deep=True)
    washington.tier1.address.state = "WA"
    assert one(q("Do you live in Washington state?", "select", yes_no), profile=washington).value == "Yes"
    assert one(q("Do you live in Washington, DC?", "select", yes_no), profile=washington).value == "No"
    for other in ("Do you currently reside in one of the following states: CA, NY, TX?",
                  "Do you live in the Houston area or are you willing to relocate?"):
        assert one(q(other, "select", yes_no)).value is None, other
    # the countries only in the question's description (Waymo)
    canadian = PROFILE.model_copy(deep=True)
    canadian.tier1.citizenship = "Canada"
    waymo = q("Would you require an export license under the circumstances described below?", "select",
              ["Yes", "No", "I'm not sure"], description="These laws require that export controlled information cannot be "
              "shared without an export license to individuals whose most recent country of citizenship or permanent "
              "residence is Cuba, Iran, North Korea, Syria or Ukrainian territories.")
    license_ = one(waymo, profile=canadian)
    assert (license_.key, license_.kind, license_.value) == ("export_license_listed", "auto", "No")
    canadian.tier1.citizenship = "Syria"
    assert one(waymo, profile=canadian).value is None
    # Thorlabs' pay box takes the posting's pay like any salary question
    assert key_for(q("What is your required pay rate?"))[0] == "salary"
    assert key_for(q("Are you required to pay back a signing bonus?", "select", yes_no))[0] != "salary"
    # its unit follows the salary rule's annual figure
    unit = one(q("Is required rate hourly or annually?", "select", ["Hourly", "Annually"]))
    assert (unit.key, unit.kind, unit.value) == ("pay_period", "auto", "Annually")
    # no current employer, so no notice to give; a full-time start waits for graduation, so Claude picks there
    notice = q("Notice Period", "select", ["Available immediately", "1 week", "2 weeks", "1 month", "Other"])
    assert (one(notice).key, one(notice).value) == ("notice_period", "Available immediately")
    assert one(notice, employment="full_time").value is None


def test_an_if_yes_box_takes_its_explanation() -> None:  # Dalio Family Office, 2026-12-31: a Yes needs one
    from helper.apply import _follow_up, _merge

    asked = one(q("Have you ever been engaged in the recruiting process or interviewed for a position here?", "select",
                  ["Yes", "No"], name="asked"))
    box = one(q('If "Yes", please elaborate.', "textarea", required=False, name="why"))
    phone = one(q("Phone number", "text", name="phone"))
    assert (asked.kind, box.kind, box.value) == ("unknown", "skip", None)
    plan = AnswerPlan(answers=[asked, box, phone])
    assert _follow_up(plan, asked) is box and _follow_up(plan, phone) is None  # the handoff names the box
    why = "I applied for the Data Intern role yesterday."
    assert _merge(plan, {"answers": [{"field": "asked", "answer": "Yes"}, {"field": "why", "answer": why}]}) == []
    assert (plan.get("asked").value, plan.get("why").value, plan.get("why").source) == ("Yes", why, "Claude draft")
    # a field helper's rules fill still isn't Claude's to change
    assert "not a question" in _merge(plan, {"answers": [{"field": "phone", "answer": "555-0100"}]})[0]


def test_a_yes_helper_filled_itself_is_explained_too(repo: Path) -> None:  # Dalio's third form, 2026-12-31
    from helper.apply import _needed
    from helper.config import Paths

    asked = "Have you ever been engaged in the recruiting process or interviewed for a position here?"
    known = AnswersFile(answers=[ApprovedAnswer(id="a", question_patterns=[r"engaged in the recruiting process"],
                                                answer="Yes", approved_on="2026-12-31"),
                                 ApprovedAnswer(id="b", question_patterns=[r"played in the company band"],
                                                answer="No", approved_on="2026-12-31")])
    plan = plan_answers([q(asked, "select", ["Yes", "No"], name="asked"),
                         q('If "Yes", please elaborate.', "textarea", required=False, name="why"),
                         q("Have you ever played in the company band?", "select", ["Yes", "No"], name="band"),
                         q("If yes, please explain.", required=False, name="which")], ctx(approved=known))
    assert (plan.get("asked").value, plan.get("why").kind) == ("Yes", "free_text")
    assert (plan.get("band").value, plan.get("which").kind) == ("No", "skip")  # a No needs no reason
    (handed,) = _needed(plan, FIGMA, {}, Paths(repo), "run-1")["questions"]
    assert handed["field"] == "why" and handed["about"] == {"label": asked, "answer": "Yes"}


def test_several_choices_may_come_as_a_list() -> None:  # iCapital, 2026-12-07: a list crashed helper continue
    from helper.apply import _merge

    offices = ["Greenwich, CT", "New York, NY", "Stamford, CT"]
    question = q("iCapital is an office-first culture... identify the specified location/s for the role.",
                 "multi_select", offices, name="office")
    plan = AnswerPlan(answers=[one(question).model_copy(update={"kind": "unknown", "value": None})])
    assert _merge(plan, {"answers": [{"field": "office", "answer": ["New York, NY", "Stamford, CT"]}]}) == []
    assert plan.get("office").value == "New York, NY; Stamford, CT"
    plan = AnswerPlan(answers=[one(question).model_copy(update={"kind": "unknown", "value": None})])
    assert _merge(plan, {"answers": [{"field": "office", "answer": "New York, NY"}]}) == []  # one choice, as text
    assert plan.get("office").value == "New York, NY"


def test_a_dropdown_s_own_option_may_carry_a_dash() -> None:  # Veeva, 2026-11-23
    from helper.apply import _merge

    options = ["Engineering (Non-Computer Science)", "Engineering – Computer Science & Technology", "Other"]
    question = q("Please select your field of study:", "select", options, name="study")
    plan = AnswerPlan(answers=[one(question).model_copy(update={"kind": "unknown", "value": None})])
    assert _merge(plan, {"answers": [{"field": "study", "answer": "Engineering – Computer Science & Technology"}]}) == []
    plan = AnswerPlan(answers=[one(question).model_copy(update={"kind": "unknown", "value": None})])
    written = _merge(plan, {"answers": [{"field": "study", "answer": "Computer Science – my favorite"}]})
    assert written and "rule 4" in written[0]  # Claude's own words still never carry one


def test_program_lists_and_yes_no_start_dates() -> None:
    """Plains Pipeline's Workday questions (2026-11-24) went to Claude: 'What academic program are you currently
    enrolled in?' listed programs, and 'able to start on the start date listed' was a Yes/No."""
    program = one(q("What academic program are you currently enrolled in?", "select",
                    ["High School", "Diploma", "Bachelor/Masters", "PHD", "Program Not Listed",
                     "I have Already Graduated"]))
    assert (program.key, program.kind, program.value) == ("enrolled", "auto", "Bachelor/Masters")
    assert one(q("Are you currently enrolled in a degree program?", "select", ["Yes", "No"])).value == "Yes"
    # CodeRabbit (2026-11-25): a question naming one school is No unless it's his own
    upenn = one(q("Are you currently enrolled at, or about to graduate from, a UPenn Engineering Program?", "select",
                  ["Yes", "No"]))
    assert (upenn.key, upenn.value) == ("enrolled", "No")
    other = one(q("Are you currently enrolled at the University of Pennsylvania?", "select", ["Yes", "No"]))
    assert other.value == "No"
    own = one(q("Are you currently enrolled at Example University?", "select", ["Yes", "No"]))
    assert own.value == "Yes"
    generic = one(q("Are you currently enrolled in an Accredited University?", "select", ["Yes", "No"]))
    assert generic.value == "Yes"
    start = one(q("Are you able to start on the start date listed on the job posting?", "select", ["Yes", "No"]))
    assert (start.key, start.value) == ("start_date", "Yes")
    full_time = one(q("Are you able to start on the start date listed on the job posting?", "select", ["Yes", "No"]),
                    employment="full_time")
    assert full_time.value != "Yes"  # a full-time start date isn't known: Claude or Vatsal answers it


def test_rubrik_s_name_school_and_employer_questions() -> None:  # Rubrik, 2026-11-24
    legal = one(q("What is your Legal Name?"))
    assert legal.kind == "auto" and legal.value == PROFILE.tier1.full_name
    school = one(q("Is the university you are currently attending located in the United States?", "select",
                   ["Yes", "No"]))
    assert school.kind == "auto" and school.value == "Yes"
    never = "I have never been employed by Figma or contracted to provide services to Figma"
    employed = one(q("Are you currently or have you ever been employed by Figma or contracted to provide services to "
                     "Figma?", "select", [never, "I am currently a full/part-time employee for Figma",
                                          "I was previously a contractor for Figma"]))
    assert employed.kind == "auto" and employed.value == never
    assert key_for(q("What is the name of your university?"))[0] == "school"


def test_an_earlier_application_comes_from_the_tracker() -> None:  # Ryan and Cboe, 2026-11-24
    ryan = q("Have you ever applied for a position at a Ryan entity?", "select", ["Yes", "No"])
    cboe = q("Have you previously applied for a position at Cboe and/or Bats Global Markets?", "select", ["Yes", "No"])
    assert key_for(ryan)[0] == key_for(cboe)[0] == "applied_before"
    assert one(ryan, applied_at_company=1).value == "Yes" and one(cboe, applied_at_company=0).value == "No"
    assert one(ryan).kind == "unknown"  # not looked up
    assert key_for(q("Have you ever worked for Cboe before?", "select", ["Yes", "No"]))[0] == "previous_employee"


def test_an_application_within_a_window_is_checked_against_the_tracker_dates() -> None:  # GlobalFoundries, 2026-12-02
    gf = q("Have you applied to GLOBAL FOUNDRIES within the past 6 months?", "select", ["Yes", "No"])
    assert key_for(gf)[0] == "applied_before"
    today = date(2026, 12, 2)
    assert one(gf, today=today, applied_at_company=1, applied_dates_at_company=["2026-10-20"]).value == "Yes"
    old = one(gf, today=today, applied_at_company=1, applied_dates_at_company=["2026-05-20"])  # before Jun 2
    assert old.kind == "auto" and old.value == "No"
    assert one(gf, today=today, applied_at_company=1).kind == "unknown"  # dates not looked up: can't tell when
    assert one(gf, today=today, applied_at_company=0).value == "No"  # no application at all
    assert one(gf, today=today, applied_at_company=1, applied_dates_at_company=[""]).kind == "unknown"  # no date
    year = q("Have you submitted an application to Acme in the last year?", "select", ["Yes", "No"])
    assert one(year, today=today, applied_at_company=1, applied_dates_at_company=["2025-12-10"]).value == "Yes"
    assert one(year, today=today, applied_at_company=1, applied_dates_at_company=["2025-11-30"]).value == "No"
    weeks = q("Have you applied to Acme in the past two weeks?", "select", ["Yes", "No"])
    assert one(weeks, today=today, applied_at_company=1, applied_dates_at_company=["2026-11-20"]).value == "Yes"
    contractor = one(q("Are you or have you in the past been a contingent work or contractor for GLOBAL FOUNDRIES?",
                       "select", ["Yes", "No"]))
    assert contractor.key == "previous_employee" and contractor.kind == "auto" and contractor.value == "No"
    services = one(q("Are you currently or have you in the past provided services to Solventum as a contract worker or "
                     "consultant?", "select", ["Yes", "No"]))  # Solventum, 2026-12-07: it went to Claude
    assert services.key == "previous_employee" and services.kind == "auto" and services.value == "No"


def test_strava_name_and_graduation_questions() -> None:  # Strava on Ashby, 2026-11-25
    assert key_for(q("First & Last Name"))[0] == "full_name"  # was the last name alone
    assert key_for(q("First and last name"))[0] == "full_name"
    assert key_for(q("Last name"))[0] == "last_name"
    grad = q("If you are enrolled in a university or college, what year do you graduate?", "radio",
             ["Spring 2027", "Summer 2027", "Fall/Winter 2027", "Spring 2028"])
    assert key_for(grad)[0] == "graduation_date"  # was the school


def test_sponsorship_with_an_example_naming_stem_opt_is_yes() -> None:  # Bank of America, 2026-11-25
    label = ("Will you now or in the future require sponsorship for employment visa status with Bank of America as your "
             "employer (example: the application or transfer of F-1 STEM OPT extension, H-1B visa status, and TN visa "
             "status)?")
    a = one(q(label, "select", ["Yes", "No"]))
    assert a.key == "sponsorship" and a.value == "Yes"
    assert key_for(q("Phone Extension"))[0] == "phone_extension" and key_for(q("Extension"))[0] == "phone_extension"


def test_drapers_country_list_and_crowes_ai_notice() -> None:  # 2026-11-25
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.citizenship = "Freedonia"
    listed = q("List those country(ies):")
    assert key_for(listed)[0] == "citizenship_country" and one(listed, profile=profile).value == "Freedonia"
    notice = q("<b>Just-In-Time Notice</b> <br> How we review applications & your choices: </br> We use an "
               "AI\u2011assisted resume\u2011screening tool to help recruiters manage applications.", "select",
               ["Opt In", "Opt Out"])
    assert key_for(notice)[0] == "ai_consent"
    profile.tier2.ai_screening_consent.value = "Yes"
    assert one(notice, profile=profile).value == "Opt In"  # always yes to AI screening (Vatsal, 2026-11-17)


def test_a_clean_record_is_no(  # Vatsal, 2026-11-30: "the answers were easy" (Fifth Third, RaceTrac, CareSource)
) -> None:
    for label in ["Have you been convicted of a felony? Do not answer “Yes” if your conviction record has been "
                  "discharged, annulled, expunged, sealed, pardoned, erased or impounded.",
                  "Have you been convicted of any misdemeanors?", "Have you ever been bonded?",
                  "Have you ever been denied in a surety bond application?",
                  "Since November 29, 1990, have you ever entered into a pretrial diversion or similar program in "
                  "connection with a criminal offense involving dishonesty or breach of trust or money laundering?",
                  "Are you disqualified from working or volunteering in a federally funded program, i.e. Medicaid, "
                  "Medicare?", "Have you ever been terminated or resigned in lieu of termination?",
                  "Are you now, or have you ever been known by any other name, or have you changed your name (first or "
                  "last)?",
                  # TMNA (2026-12-01)
                  "2. Are there any pending criminal charges against you involving dishonesty or breach of trust?",
                  # Chartway (2026-12-25)
                  "Are you currently on Probation?", "Do you currently have charges pending?",
                  # "18th birthday" isn't a birth date question (Chartway, 2026-12-26)
                  "Have you since your 18th birthday ever been convicted or plead guilty to any felony?",
                  "Have you since your 18th birthday ever been convicted or plead guilty to any misdemeanor other than "
                  "for a minor traffic violation, underage drinking/drinking in public, or marijuana related conviction?",
                  # MiTek's Workday (2026-12-27)
                  "Have you ever used any prior names other than your current legal name?"]:
        a = one(q(label, "select", ["Yes", "No"]))
        assert (a.key, a.value) == ("clean_record", "No"), label
    explain = one(q("If you have been convicted of a crime, please explain.", "textarea"))
    assert explain.value == "N/A"
    # a date box about the background disclosure isn't one of these (Fifth Third)
    when = one(q("Please enter today's date acknowledging your review of the below statement prior to answering the "
                 "Background Disclosure. Do not disclose convictions where the date of the conviction occurred prior "
                 "to the last ten (10) years.", "date"))
    assert when.key != "clean_record"


def test_relatives_in_office_are_no_and_their_follow_up_is_na() -> None:
    # State Street (2026-12-01). Vatsal: "for questions like this the answer stays no"; the follow-up box got
    # Northeastern University from the school rule
    long_intro = ("State Street has a policy of zero tolerance of corruption in any form ... Senior Level Person or "
                  "Senior Commercial Person: ... Chief Executive Officer (CEO) ... Senior Investment Officer ")
    for label in [long_intro + "Are you a relative of a current Public Official?",
                  "Are you a relative of a current senior level person or senior commercial person for a company other "
                  "than State Street? (e.g. Chief Executive Officer, Chief Financial Officer, Senior Investment Officer)",
                  "Are you, or is any member of your immediate family, a politically exposed person?",
                  # Cigna (2026-12-07): 126 characters of who counts as a relative before the office
                  "Do you have a close friend or relative (spouse, domestic partner, adult living in the same household, "
                  "sibling, child, parent, in-law, aunt, uncle, cousin) who is a government official?"]:
        a = one(q(label, "select", ["No", "Yes"]))
        assert (a.key, a.value) == ("relatives_officials", "No"), label
    for label in ["If yes, please list the institution name and level of the individual. Enter N/A if not applicable.",
                  "If yes, what is your relationship with this individual? Enter N/A if not applicable."]:
        a = one(q(label, "textarea"))
        assert (a.key, a.value) == ("if_yes_na", "N/A"), label
    # a relative who works at the company is still the profile's own rule
    assert one(q("Do you have any relatives employed by Mockco?", "select", ["Yes", "No"])).key == "relatives_at_company"


def test_a_company_named_street_is_not_his_address() -> None:  # State Street, 2026-12-01
    from helper.answers import key_for

    senior = q("Are you a relative of a current senior level person or senior commercial person for a company other "
               "than State Street? (e.g. Chief Executive Officer, Chief Financial Officer, Senior Investment Officer)",
               "select", ["No", "Yes"])
    assert key_for(senior)[0] != "address_street"
    for label in ["Street", "Street Address", "Address Line 1", "Address1", "Address"]:  # Address1: Oracle's own site
        assert key_for(q(label, "text"))[0] == "address_street", label


def test_a_numbers_only_salary_box_without_posted_pay_gets_his_number() -> None:  # RaceTrac, 2026-11-30
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.salary_number.value = "80000"
    profile.tier2.salary_number.auto_answer = True  # as in his profile
    profile.tier2.salary_expectation.value = "Negotiable"
    box = one(q("What are your salary requirements? Please enter numbers only; text cannot be accepted in this field."),
              profile=profile)
    assert (box.kind, box.value) == ("auto", "80000")
    text = one(q("What are your salary expectations?"), profile=profile)
    assert text.value == "Negotiable"  # a text box keeps the profile's words
    currency = one(q("What is your desired annual salary in the local currency of the job's location?"), profile=profile)
    assert currency.value == "80000"  # an amount in a currency (Thornton Tomasetti's Workday box dropped the words)
    number = one(q("What is your desired base salary?", "number"), profile=profile)
    assert number.value == "80000"  # a box Workday emptied after "Negotiable" (SWIB, 2026-12-01) comes back as a number
    # TMNA's Workday box "I require a minimum pay of" is the salary question too (2026-12-16: it went to Claude, got
    # "Negotiable", and Workday emptied it twice): the word first, his number once Workday shows it takes numbers only
    assert key_for(q("I require a minimum pay of"))[0] == "salary"
    assert one(q("I require a minimum pay of"), profile=profile).value == "Negotiable"
    assert one(q("I require a minimum pay of", "number"), profile=profile).value == "80000"


def test_open_source_in_a_question_isnt_how_he_heard() -> None:  # Quora, 2026-12-16: the essay box got "Career site"
    essay = q("This role is about the infrastructure ML models run on, distributed systems, GPU serving, and developer "
              "tooling. Pick one project (coursework, internship, personal, or open source) and tell us in 200 words "
              "or less: what you built, what you owned or decided, a tradeoff you wrestled with, and what you learned.",
              "textarea")
    assert key_for(essay)[0] != "how_did_you_hear"
    for label in ["Describe an open-source project you contributed to.", "Which data source did you use?",
                  "Have you used source control such as Git?", "Share a link to your source code."]:
        assert key_for(q(label, "textarea"))[0] != "how_did_you_hear", label
    for label in ["Source", "Lead Source", "Referral source", "Application Source"]:  # still the source question
        assert key_for(q(label, "select", ["LinkedIn", "Career site", "Other"]))[0] == "how_did_you_hear", label


def test_a_winter_internship_starts_when_he_is_free() -> None:  # Netic, 2026-11-30: waited for Vatsal
    a = one(q("What is your earliest internship start date?", "text"), season="winter", season_year=2026,
            cfg=Config(free_from="January 2027"), today=date(2026, 11, 30))
    assert a.kind == "auto" and a.value == "January 1, 2027"


def test_a_benefit_amount_isnt_the_pay() -> None:  # Voya, 2026-11-30: the tuition benefit became the salary answer
    from helper.answers import posted_pay

    voya = "Benefits:\n- Tuition reimbursement up to $5,250/year\n\nSalaries are prorated.\n\n$75,000-$90,000 USD"
    pay = posted_pay(voya)
    assert pay is not None and (pay.low, pay.high, pay.period) == (75000.0, 90000.0, "year")
    assert posted_pay("A $2,000 sign-on bonus.") is None
    real = ("Salaries for part-time roles will be prorated based upon the agreed upon number of hours to be regularly "
            "worked.\n\n$75,000-$90,000 USD")
    assert posted_pay(real) is not None and posted_pay(real).period == "year"  # the line says nothing hourly
    assert posted_pay("Pay: $32-$36 per hour").period == "hour"
    # Rippling's range has no dollar sign (GreenLancer, 2026-12-17)
    hourly = posted_pay("The pay range for this role is:\n\n20 - 20 USD per hour (Headquarters)")
    assert hourly is not None and (hourly.low, hourly.high, hourly.period) == (20, 20, "hour")
    yearly = posted_pay("The pay range for this role is:\n\n120,000 - 150,000 USD per year (Remote)")
    assert yearly is not None and (yearly.low, yearly.high, yearly.period) == (120000, 150000, "year")
    assert posted_pay("Founded in 2015 - 2020 USD funding rounds") is None  # no period: not a pay range


def test_a_perks_list_before_the_pay_isnt_the_pay() -> None:  # Disco, 2026-12-16: the commuter benefit became 2000
    from helper.answers import Pay, posted_pay

    disco = ("Perks & Benefits\n\nFlexible PTO + 12 paid holidays\n$250/month lifestyle stipend for the things that "
             "support your wellbeing\n$100/month Disco credit to shop from brands in our network\n$750/month childcare "
             "stipend for family care\n$132/month commuter benefit\n$500 home office setup reimbursement\n$20 daily "
             "Grubhub credit when working from our SF or NYC offices\n\nCompensation\n\n$110,000 - $140,000 plus a "
             "competitive equity package and benefits.")
    assert posted_pay(disco) == Pay(110000, 140000, "year")
    # amounts too small to be a salary for their period are perks, whatever they're called
    assert posted_pay("$1,500/year learning budget. The salary range is $90,000 - $110,000.") == Pay(90000, 110000, "year")
    assert posted_pay("$300/month phone and internet.") is None and posted_pay("$2,400/year gym membership.") is None
    assert posted_pay("Interns earn $4,000/month.") == Pay(4000, 4000, "month")


def test_a_cell_phone_box_gets_the_phone_number() -> None:  # Fiery's "Cellphone:", 2026-12-31
    for label in ("Cellphone:", "Cell phone", "Cell"):
        assert key_for(q(label))[0] == "phone", label
    assert key_for(q("Do you have a cellphone allowance?", "select", ["Yes", "No"]))[0] != "phone"


def test_a_question_that_mentions_a_phone_isnt_the_phone_number() -> None:  # Voya, 2026-11-30
    wfh = one(q("Do you have the capability to successfully Work From Home if required (i.e. internet access, dedicated "
                "phone line, secured working area, etc.)", "select", ["Yes", "No"]))
    assert wfh.key != "phone"
    assert one(q("Phone Number")).key == "phone" and one(q("Mobile phone")).key == "phone"


def test_a_box_for_typing_his_name_is_a_signature_not_the_resume() -> None:  # GoFundMe, 2026-12-01
    from helper.answers import key_for

    sign = q("By typing my name below, I confirm that the facts set forth in this application, including any additional "
             "information provided in my resume or other supplementary materials, are true and complete to the best "
             "of my knowledge.", "text")
    assert key_for(sign)[0] == "full_name"
    assert key_for(q("Resume/CV", "file"))[0] == "resume"
    assert key_for(q("Link to your resume or portfolio", "text"))[0] != "resume"  # a one-line box takes no document
    # Hyundai on SuccessFactors (2026-12-03): the box under "By typing my name below, I declare..." is "Typed Signature"
    typed = one(q("Typed Signature", "text"))
    assert (typed.key, typed.value) == ("full_name", PROFILE.tier1.full_name)
    assert key_for(q("Electronic Signature:", "text"))[0] == "full_name"
    # State Street (2026-12-07): his name and N/A for an agency, in one box; it went to Claude twice
    agency = one(q("Enter your name (required) and the name of your agency (if applicable) or N/A.", "textarea"))
    assert (agency.key, agency.kind, agency.value) == ("name_and_agency", "auto", f"{PROFILE.tier1.full_name}, N/A")
    assert key_for(q("Signature date", "text"))[0] != "full_name"


def test_each_part_of_a_permanent_address_gets_that_part() -> None:  # Armstrong on SuccessFactors, 2026-12-07:
    # Line 1, Line 2 and City got the whole address, and Country and State came to Claude
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.address.unit, profile.tier1.address.state = "Apt 1", "WA"
    countries = [f"Country {i}" for i in range(98)] + ["Italy"]  # the 99 a long list shows before typing
    states = ["Oregon", "Washington", "Wyoming"]
    questions = [q("Permanent Address Line 1", name="address"), q("Permanent Address Line 2", required=False, name="address2"),
                 q("Permanent Address City", name="city"), q("Permanent Address Postal Code", name="zip"),
                 q("Permanent Address Country", "select", countries, name="country"),
                 q("Permanent Address State", "select", states, name="state")]
    questions[4].searchable = True
    answers = plan_answers(questions, ctx(profile=profile)).answers
    assert [(a.key, a.value) for a in answers] == [
        ("address_street", "1 Example Way"), ("address_line2", "Apt 1"), ("address_city", "Springfield"),
        ("address_zip", "00000"), ("address_country", "United States"), ("address_state", "Washington")]
    assert answers[-1].kind == "auto"  # WA is Washington, nothing to confirm
    assert key_for(q("Mailing Address City"))[0] == "address_city"
    assert key_for(q("Permanent Address"))[0] == "address_full"


def test_a_physical_address_is_his_whole_address() -> None:  # Samsung Semiconductor, 2026-12-01: came to Claude
    from helper.answers import key_for

    assert key_for(q("Physical Address", "text"))[0] == "address_full"


def test_what_country_he_is_a_citizen_of_comes_from_the_profile() -> None:  # Trimble, 2026-12-01: came to Claude
    from helper.answers import key_for

    assert key_for(q("What country are you a citizen or dual-citizen of?", "textarea"))[0] == "citizenship_country"


def test_a_choice_that_mentions_an_email_address_is_not_the_email_box() -> None:  # Trimble, Atlanta Fed, 2026-12-01
    from helper.answers import key_for

    consent = q("Do you agree to Trimble's use of your stored profile and application to match you against other "
                "relevant Trimble job opportunities (including through the use of AI-enabled tools)? To submit a request "
                "to opt out of AI tool usage for this purpose, email Careers@Trimble.com.", "select",
                ["Yes, I agree to the use of my profile and application to notify me of future job openings",
                 "No, I do not agree"])
    assert key_for(consent)[0] == "keep_for_other_roles"  # always yes (Vatsal, 2026-11-17)
    assert key_for(q("Email", "text"))[0] == "email"


def test_a_status_list_with_visa_holder_gets_visa_holder() -> None:  # Atlanta Fed, 2026-12-01: came to Claude
    statuses = ["U.S. citizen", "Permanent resident", "U.S. national",
                "Protected individual under 8 U.S.C. 1324b(a)(3) (including asylee or refugee)", "Visa holder"]
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.us_citizen_or_permanent_resident.value = "No"
    profile.tier2.us_citizen_or_permanent_resident.auto_answer = True
    a = one(q("I am one of the following:", "select", statuses), profile=profile)
    assert a.value == "Visa holder"


def test_sponsorship_that_names_the_i983_or_says_pick_yes_on_opt_is_yes() -> None:  # WM, Trimble, 2026-12-01
    wm = q('Will you now or in the future require WM sponsorship or support to ensure your continued eligibility to work '
           'lawfully for WM?[If you are a U.S. citizen, lawful permanent resident, asylee or refugee, sponsorship is not '
           'required to work in the United States.]For purposes of this question "sponsorship" for an immigration-related '
           'employment benefit means any non-immigrant status such as an H-1B, O-1, E-3 or TN status or other support such '
           'as a I-983 training form.', "radio", ["Yes", "No"])
    assert one(wm).value == "Yes"  # was No: the I-983 is STEM OPT's form
    trimble = q('Will you now or in the future require company visa sponsorship to work at this location? (Select "Yes" '
                'if you are currently on an F-1 OPT/STEM OPT, TN, J-1, or L-1 visa, or if you will require H-1B '
                'sponsorship or any other employer-sponsored visa to maintain your right to work.)', "select", ["Yes", "No"])
    assert one(trimble).value == "Yes"  # came to Claude
    assert one(q("Will you now or in the future require sponsorship for employment visa status (e.g., H-1B)?",
                 "select", ["Yes", "No"])).value == "No"
    # a note that tells F-1 OPT/CPT holders to answer Yes (Republic Services, 2026-12-16: it came to Claude)
    republic = q("Will you now or in the future require employment-based immigration sponsorship to work for our company "
                 "(for example, H-1B, TN, L-1, E-3, O-1, Adjustment of Status portability, etc.)? Note: Individuals "
                 "working pursuant to F-1 OPT/STEM OPT/CPT and planning to ask for employment sponsorship in the future "
                 "should answer “Yes.”", "select", ["Yes", "No", "Unsure or I need clarification"])
    assert one(republic).value == "Yes"


def test_a_petition_for_visa_status_is_a_sponsorship_question() -> None:  # SDI Presence, 2026-12-16
    sdi = one(q("Will you now, or in the future require SDI Presence to file a petition or application for "
                "employment-based visa status on your behalf to begin or continue employment with our company?", "radio",
                ["Yes", "No"]))
    assert (sdi.key, sdi.value) == ("sponsorship", "No")


def test_an_employees_name_and_location_is_not_his_city() -> None:  # WM, 2026-12-01
    from helper.answers import key_for

    assert not (key_for(q("Please provide WM Employee Name and Location (or City/State).", "textarea"))[0] or
                "").startswith("location")


def test_sponsorship_or_authorization_in_another_country_follows_his_citizenship() -> None:  # Affirm, 2026-12-01
    canada = q("Do you now, or will you in the future, require immigration sponsorship to work for Affirm in Canada?",
               "select", ["Yes", "No"])
    allowed = q("Are you legally authorized to work in Canada?", "select", ["Yes", "No"])
    elsewhere = PROFILE.model_copy(update={"tier1": PROFILE.tier1.model_copy(update={"citizenship": "Freedonia"})})
    assert (one(canada, profile=elsewhere).value, one(allowed, profile=elsewhere).value) == ("Yes", "No")
    canadian = PROFILE.model_copy(update={"tier1": PROFILE.tier1.model_copy(update={"citizenship": "Canada"})})
    assert (one(canada, profile=canadian).value, one(allowed, profile=canadian).value) == ("No", "Yes")
    assert one(canada).value is None  # no citizenship in the profile: Vatsal answers it
    # the U.S. questions keep the profile's answers, even when Canada is named beside the U.S.
    assert one(q("Will you require sponsorship to work in the United States or Canada?", "select", ["Yes", "No"]),
               profile=elsewhere).value == "No"
    assert one(q("Will you now or in the future require sponsorship?", "select", ["Yes", "No"]),
               profile=elsewhere).value == "No"


def test_what_year_in_college_is_masters_when_the_list_has_it() -> None:  # Intel, 2026-12-01: was read as the school
    year = q("What year in college are you?", "select",
             ["First Year Undergrad", "Sophomore", "Junior", "Senior", "Senior/ Continuing to Masters", "Masters",
              "Masters / Continuing to Doctorate", "Doctorate", "Postdoctoral Studies"])
    assert one(year).value == "Masters"
    # Elevance Health (2026-12-03): "Post Graduate" is the graduate choice
    standing = q("If you are currently in a bachelor’s program, what is your current class standing?", "select",
                 ["Freshman", "Sophomore", "Junior", "Senior", "Post Graduate", "N/A"])
    assert one(standing).value == "Post Graduate"


def test_boxes_under_relative_and_past_job_questions_are_na() -> None:  # WM, 2026-12-01: came to Claude
    for label in ("What is your relationship with the known family member?",
                  "Please provide WM Employee Name and Location (or City/State).",
                  "Hire Date with Waste Management", "End Date with Waste Management"):
        assert one(q(label, "textarea")).value == "N/A", label
    assert one(q("Start Date", "text")).value != "N/A"  # his own start date is another rule


def test_a_real_id_requirement_is_no() -> None:  # Vatsal, 2026-12-01 (WM): not a citizen, so no REAL ID
    assert one(q("This role may require that you have or be willing to obtain, a REAL ID, or TSA approved alternative. "
                 "Can you meet this requirement?", "radio", ["Yes", "No"])).value == "No"


def test_the_street_answer_carries_his_city_and_zip_for_an_address_search() -> None:  # Vatsal, 2026-12-02
    (street,) = [a for a in plan_answers([q("Address Line 1", "text")], ctx()).answers]
    assert street.key == "address_street"
    assert street.match_hint == f"{PROFILE.tier1.address.city} {PROFILE.tier1.address.postal_code}"


def test_a_tick_box_that_mentions_his_phone_number_is_not_the_number() -> None:  # Disney, 2026-12-02
    whatsapp = q("Yes, I would like to receive messages regarding my job application, interviews, recruiting events, "
                 "event reminders and recruiter messaging via WhatsApp using the mobile phone number associated with my "
                 "job application.", "boolean", ["Yes, I would like to receive messages"], required=False)
    answer = one(whatsapp)
    assert answer.key != "phone" and answer.value != PROFILE.tier1.phone


def test_sponsorship_that_asks_about_a_cpt_letter_or_the_i983_is_yes() -> None:  # Disney, 2026-12-02
    disney = q("Will you now or in the future require sponsorship for employment visa status such as H-1B, H-1B1, E-3, "
               "O-1, TN status and/or will you require issuance of an F-1 Curricular Practical Training letter or "
               "completion/signature of a Form I-983 STEM OPT Training Plan?", "radio", ["Yes", "No"])
    assert one(disney).value == "Yes"


def test_an_hourly_pay_range_called_annual_is_hourly_and_an_hourly_box_gets_his_number_per_hour() -> None:
    # Insulet (2026-12-02): "the annual base salary range for this role is $25.00 - $34.00"; and with no pay in a
    # posting, an hourly numbers-only box got his yearly 80000
    from helper.answers import Pay, posted_pay

    assert posted_pay("For U.S.-based positions only, the annual base salary range for this role is $25.00 - $34.00"
                      ) == Pay(25.0, 34.0, "hour")
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.salary_number.value = "80000"
    profile.tier2.salary_number.auto_answer = True
    hourly = one(q("What is your desired hourly rate? Numbers only.", "text"), profile=profile)
    assert hourly.value == "38"  # 80000 a year over 2080 hours
    yearly = one(q("What are your salary requirements? Please enter numbers only."), profile=profile)
    assert yearly.value == "80000"


def test_a_character_code_escaped_twice_is_decoded() -> None:  # Workday, Insulet, 2026-12-02
    from helper.htmltext import html_to_text

    text = html_to_text("<p>The range is $25.00 - $34.00&amp;#xa;&amp;#xa;This position may also be eligible.</p>")
    assert "&#xa;" not in text and "$34.00\n" in text


def test_contingent_workers_and_family_business_interests_are_no() -> None:  # Insulet, 2026-12-02: came to Claude
    contractor = q("Are you currently an active Contractor/Consultant (Contingent Worker) with Insulet", "select",
                   ["Yes", "No"])
    interest = q("Do you or any member(s) of your Immediate Family have a Direct Interest in any business that Competes "
                 "with or is a Supplier or customer of Insulet?", "select", ["Yes", "No"])
    assert (one(contractor).value, one(interest).value) == ("No", "No")


def test_a_choice_that_mentions_a_phone_is_not_the_phone() -> None:  # Piper Sandler's HireVue question, 2026-12-02
    hirevue = q("HireVue OnDemand: Do you have access to an internet connected device with a camera and microphone? If "
                "invited to complete a recorded HireVue OnDemand video, do you have access to an internet connected device "
                "with a camera and microphone (computer, tablet or mobile phone)?", "select", ["Yes", "No"])
    answer = one(hirevue)
    assert answer.key != "phone" and answer.kind == "unknown"  # Claude answers it; "Yes" became an empty phone number
    assert PROFILE.tier1.phone not in (answer.note or "")
    assert one(q("Mobile Phone")).key == "phone"  # the box itself still is


def test_a_private_value_never_shows_in_a_note() -> None:  # 2026-12-02: "no option fits '<his phone number>'"
    from helper.answers import AnswerContext, FormQuestion, PRIVATE_KEYS, _decide, Value
    country = FormQuestion(label="Phone", field_name="x", type="select", options=["Alpha", "Beta"], required=True)
    planned = _decide(country, Value("+1 555 0100", "profile"), 0.9, Config(), "phone")
    assert planned["kind"] == "unknown" and "555" not in str(planned["note"]) and "phone" in str(planned["note"])
    assert "phone" in PRIVATE_KEYS and "school" not in PRIVATE_KEYS


def test_currently_on_opt_is_no_whatever_the_student_answer() -> None:  # JB Harris on BambooHR, 2026-12-30
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.f1_student.value = "Yes"
    jbh = one(q("Are you currently on OPT (Optional Practial Traning) or STEM OPT (Science, Technology, Engineering, and "
                "Mathmatics Optional Practical Training) under an F-1 student Visa?", "radio", ["Yes", "No"]),
              profile=profile)
    assert (jbh.key, jbh.value) == ("currently_on_opt", "No")
    # applying for CPT or OPT later is the student question, not this one
    later = one(q("Are you an F1 student who has or will be applying for CPT, OPT, or STEM OPT?", "select", ["Yes", "No"]),
                profile=profile)
    assert (later.key, later.value) == ("f1_student", "Yes")


def test_currently_employed_is_no_and_pursuing_a_degree_is_yes() -> None:  # The Hartford, 2026-12-02 (Vatsal)
    employed = one(q("Are you currently employed?", "select", ["Yes", "No"]))
    assert (employed.key, employed.kind, employed.value) == ("currently_employed", "auto", "No")
    assert one(q("Are you currently working?")).value == "No"
    assert key_for(q("Are you currently employed by Lucid?", "select", ["Yes", "No"]))[0] == "previous_employee"
    for label in ("Are you related to anyone who is currently employed here?",
                  "If you are currently employed, what is your notice period?",
                  "Are you disqualified from working or volunteering in a federally funded program, i.e. Medicaid?",
                  "Are you open to working out of our Torrance (LA) Office 5 Days a Week?",
                  "Are you currently working, or have you worked, as third party labor or a contractor to PwC?",
                  "Do you know anyone currently working at Postman?"):
        assert key_for(q(label, "select", ["Yes", "No"]))[0] != "currently_employed", label
    hartford = one(q("Are you currently pursuing a bachelors, masters, or PhD degree?", "select", ["Yes", "No"]))
    assert (hartford.key, hartford.kind, hartford.value) == ("enrolled", "auto", "Yes")
    majoring = one(q("Are you currently pursuing a bachelor’s or graduate level degree majoring in Computer/Data "
                     "Science, Software Engineering, or Artificial Intelligence Development?", "select", ["Yes", "No"]))
    assert majoring.value == "Yes"
    assert one(q("Are you currently working towards a degree?", "select", ["Yes", "No"])).value == "Yes"
    # only what's true of his master's: no to a Bachelor's alone, and a field other than his goes to Claude
    assert one(q("Are you currently pursuing a Bachelor's degree?", "select", ["Yes", "No"])).value == "No"
    # Boston Scientific (2026-12-08): "or higher" takes in his master's
    window = q("Will you graduate between December 2027 - May 2029?", "select", ["Yes", "No"])
    assert (one(window).key, one(window).value) == ("grad_in_window", "No")  # May 2027 is before it
    assert one(window, grad_date="December 2027").value == "Yes"
    higher = one(q("Are you currently pursuing a Bachelor's or higher degree in Computer Science, Software or Computer "
                   "Engineering?", "select", ["Yes", "No"]))
    assert (higher.key, higher.value) == ("enrolled", "Yes")
    assert one(q("Are you currently enrolled in an undergraduate program?", "select", ["Yes", "No"])).value == "No"
    assert one(q("Are you currently pursuing a degree in Nursing?", "select", ["Yes", "No"])).kind == "unknown"
    assert one(q("Are you currently enrolled in a full-time degree program at a college or university?", "select",
                 ["Yes", "No"])).value == "Yes"
    assert key_for(q("What degree are you currently pursuing?"))[0] == "degree"  # asks which, not whether
    # Elevance Health (2026-12-03): "studying" a named field went to the degree rule, which gave "Master of Science"
    studying = one(q("Are you studying computer science, information technology, or another related technology degree?",
                     "select", ["Yes", "No"]))
    assert (studying.key, studying.value) == ("enrolled", "Yes")
    assert one(q("Are you studying nursing or another health-related degree?", "select", ["Yes", "No"])).kind == "unknown"


def test_working_from_their_office_is_yes() -> None:  # GoFundMe, 2026-12-02: an on-site question left unanswered
    for label in ("By the start of the internship, will you be able to work from our San Francisco office three days "
                  "per week?", "Are you open to working out of our Torrance (LA) Office 5 Days a Week?"):
        answer = one(q(label, "select", ["Yes", "No"]))
        assert (answer.key, answer.value) == ("onsite_ok", "Yes"), label
    assert key_for(q("Are you able to work in the United States without sponsorship?", "select", ["Yes", "No"]))[0] \
        != "onsite_ok"
    # Elevance Health (2026-12-03): went to his city ("Seattle, Washington, United States"), which no option fit
    elevance = one(q("This role requires you to work from the posting location(s) 1 day per week. Are you willing and able "
                     "to meet this requirement (those who are granted an accommodation by the company as required by law "
                     "will be excepted)?", "select", ["Yes", "No"]))
    assert (elevance.key, elevance.value) == ("onsite_ok", "Yes")


def test_arch_and_arkansas_blue_cross_questions_answer_themselves() -> None:  # 2026-12-02: all came to Claude
    able = one(q("Are you capable of performing the essential functions of the job for which you are applying with or "
                 "without reasonable accommodation?", "select", ["Yes", "No"]))
    attest = one(q("I attest that the information I have provided on my application is accurate and complete. I "
                   "understand that any failure to provide accurate and complete information may result in the "
                   "withdrawal of my application or offer.", "select", ["Yes", "No"]))
    assert (able.value, attest.value) == ("Yes", "Yes")
    # a box for his typed name stays the signature, never "Yes"
    assert key_for(q("By typing my full name below, I certify that the information provided is true and complete"))[0] \
        != "attestation"
    for label in ("Do you or any of your immediate family members have any contracts or relationships with any of "
                  "Arch’s suppliers/vendors or customers?",
                  "Do you, or any of your immediate family members, have any financial interests (stocks, ownership, "
                  "family trusts, etc.) in vendors, suppliers, or customers that could be considered a potential "
                  "conflict of interest?",
                  "Do you serve on the board of directors, in a voting or advisory role, of any companies or "
                  "organizations? (Please list and identify whether profit or nonprofit.)",
                  "If you are offered a role with Arch, do you plan to be employed, in any capacity, elsewhere?",
                  "Do you have any current or known future involvement in any civil legal proceedings/disputes with any "
                  "of Arch’s businesses, customers, competitors, or vendors?"):
        answer = one(q(label, "select", ["Yes", "No"]))
        assert (answer.key, answer.value) == ("conflict_interest", "No"), label
    sponsor = one(q("Applicants must be currently authorized to work in the United States on a full-time basis. AR BCBS "
                    "will not sponsor applicants for work visas in this position now or in the future.", "select",
                    ["I do not need any sponsorship", "I do need sponsorship"]))
    assert sponsor.value == "I do not need any sponsorship"
    gpa = q("Do you have a cumulative GPA of 3.0 or higher?", "select", ["Yes", "No"])
    school = PROFILE.education[0].school
    assert one(gpa, grades={school: "3.4"}).value == "Yes"
    assert one(gpa, grades={school: "2.8"}).value == "No"


def test_a_hiring_range_without_a_period_is_hourly() -> None:  # Arkansas Blue Cross, 2026-12-02
    from helper.answers import Pay, posted_pay
    assert posted_pay("Certifications\n\nHiring Range\n$16.00 - $18.00\n\nSecurity Requirements") == Pay(16, 18, "hour")
    # Greenhouse's "Compensation Statement" heading over a one-number range (Sharp Electronics, 2026-12-29)
    sharp = "subject to the rules governing these programs.\n\nCompensation Statement\n\n$23\u2014$23 USD\n\nSharp is"
    assert posted_pay(sharp) == Pay(23, 23, "hour")
    salary = q("What is your desired salary range?", "select",
               ["$30,000\u2013$40,000", "$40,000\u2013$50,000", "$50,000\u2013$60,000", "$70,000\u2013$80,000"])
    job = FIGMA.model_copy(update={"description_text": sharp})
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.salary_from_posting = True
    assert one(salary, job=job, profile=profile).value == "$40,000\u2013$50,000"


def test_relatives_named_after_a_long_aside_are_none() -> None:  # TriState Capital (Raymond James), 2026-12-02
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.relatives_at_company.auto_answer, profile.tier2.relatives_at_company.value = True, "No"
    answer = one(q("Do you have any relatives (including by marriage) or persons with whom you have a close familial or "
                   "household relationship (such as a roommate, fiancée, common law spouse, or domestic partner) "
                   "currently working for Raymond James or a Raymond James-affiliated company?", "select", ["Yes", "No"]),
                 profile=profile)
    assert (answer.key, answer.value) == ("relatives_at_company", "No")


def test_a_short_pay_number_and_the_degree_still_in_progress() -> None:  # Marmon's Workday, 2026-12-04
    from helper.models import Job

    job = Job(company="Marmon", role_title="Intern", description_text="Pay Range\n$20 - $24/hr.", source="test",
              fetched_at="now")
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.salary_from_posting = True
    rate = one(q("What is your desired hourly pay rate?", "textarea"), job=job, profile=profile)
    assert (rate.key, rate.value) == ("salary", "22") and rate.kind != "unknown"  # a number is an answer, not too short
    assert one(q("Please explain", "textarea", name="why")).kind != "auto"  # a two-letter word still isn't
    choices = ["Yes - Undergraduate", "Yes - Graduate", "No - Undergraduate in progress", "No - Graduate in progress"]
    done = one(q("Have you completed your undergraduate or graduate degree?", "select", choices))
    assert (done.key, done.kind, done.value) == ("degree_in_progress", "auto", "No - Graduate in progress")
    # with no in-progress choice it's the question it was before
    assert key_for(q("Have you completed your undergraduate or graduate degree?", "select", ["Yes", "No"]))[0] == "degree"
    assert key_for(q("What is the highest level of education you have completed?", "select", choices))[0] == \
        "degree_completed"
    # Samsung, 2026-12-10: "received" or "currently pursuing" for each degree; he's still pursuing the MS
    samsung = ["Associates Degree received", "BA currently pursuing", "BA received", "BS currently pursuing",
               "BS received", "MS currently pursuing", "MS received", "MBA currently pursuing", "MBA received",
               "PhD currently pursuing", "PhD received"]
    status = one(q("Degree Status - Please identify your highest degree. Received or the highest degree currently in "
                   "progress.", "select", samsung))
    assert (status.key, status.value) == ("degree_in_progress", "MS currently pursuing")


def test_a_referring_employees_name_is_never_his_own() -> None:  # Xometry, 2026-12-04
    label = "If you answered yes to the last question, please provide the employee's first and last name"
    box = one(q(label, "text", required=False))
    assert (box.key, box.value) == ("followup_na", "N/A")
    assert key_for(q("Referring employee's full name", "text"))[0] != "full_name"
    assert key_for(q("Name of the person who referred you (first and last name)", "text"))[0] != "full_name"
    # Built (2026-12-07): "first and last name" here is the referrer's, and his last name went in
    built = one(q("If you were referred by a current Built employee please list their first and last name.", "text",
                  required=False))
    assert (built.key, built.value) == ("followup_na", "N/A")
    for label in ("Referrer's last name", "Last name of the employee who referred you"):
        assert key_for(q(label, "text"))[0] not in ("last_name", "first_name", "full_name")
    assert key_for(q("Last Name", "text"))[0] == "last_name"
    # his own name boxes still are
    assert key_for(q("First and Last Name", "text"))[0] == "full_name"
    assert key_for(q("Full Name", "text"))[0] == "full_name"
    # TalentLink's "Name (Required)" under Degree Information is the degree's name (Spectrum Brands, 2026-12-20)
    degree = q("Name", "text", name="education_history_school_or_institution_degree_degree_name")
    assert key_for(degree)[0] != "full_name"
    assert key_for(q("Name", "text", name="employment_history_employer_organization_name"))[0] != "full_name"
    assert key_for(q("Name", "text", name="applicant_name"))[0] == "full_name"


def test_pay_per_degree_level_and_the_box_under_how_did_you_hear() -> None:  # TerraPower, Tanium, 2026-12-04
    from helper.answers import posted_pay
    from helper.models import Job

    text = ("Job details\nHourly rate range*\nUndergraduate: $23.15-$29.18\nGraduate: $39.07 - $40.22\nJob Type: Intern\n"
            "**Intern pay rate will be commensurate with degree path and academic year completed at start of Internship.")
    assert posted_pay(text).low == 23.15  # no level given: the first range, as before
    assert posted_pay(text, "graduate").low == 39.07 and posted_pay(text, "undergraduate").low == 23.15
    # iCapital (2026-12-07): the stipends after the "+" are other amounts, and the hourly rate is the pay
    icapital = posted_pay("Pay Rate: $55.00 per hour + relocation stipend and transportation stipend")
    assert icapital and (icapital.low, icapital.high, icapital.period) == (55.0, 55.0, "hour")
    assert posted_pay("Interns get a $5,000 sign-on bonus.") is None
    assert posted_pay("We offer tuition reimbursement up to $5,250/year.") is None
    assert posted_pay("Pay Range\n$20 - $24/hr.", "graduate").low == 20  # one range for everyone stays
    job = Job(company="TerraPower", role_title="AI Developer Intern", description_text=text, source="test",
              fetched_at="now")
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.salary_from_posting = True
    comp = one(q("What is your total compensation requirement (base + bonus/incentives)?", "text"), job=job,
               profile=profile)
    assert comp.value == "82000"  # the graduate rate's midpoint, a year at 2080 hours, to the nearest $1,000
    # Tanium: the box under "How did you hear about this job?" (answered with the career site)
    spec = one(q("If you selected Employee Referral, Student Organization, University fair or networking event, or "
                 "Other, please specify below (e.g., name of employee, organization, or event)", "text"))
    assert (spec.key, spec.value) == ("followup_na", "N/A")


def test_a_bare_choose_one_naming_veteran_statuses_is_the_veteran_question() -> None:  # McKinstry, 2026-12-04
    choices = ["I IDENTIFY AS ONE OR MORE OF THE CLASSIFICATIONS OF PROTECTED VETERAN LISTED ABOVE.",
               "I AM NOT A PROTECTED VETERAN", "DECLINE SELF-IDENTIFICATION"]
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.eeo.veteran_status = "I am not a protected veteran"
    vet = one(q("Choose One", "radio", choices), profile=profile)
    assert (vet.key, vet.value) == ("eeo_veteran", "I AM NOT A PROTECTED VETERAN")
    assert one(q("Choose One", "radio", ["Red", "Blue"])).key is None  # any other bare pick stays unknown


def test_netflix_self_id_wording() -> None:  # 2026-12-20: both went to Claude
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.eeo.veteran_status = "Not a protected veteran"
    vet = one(q("Are you a US veteran, and if so, do you belong to any of the categories of protected statuses listed "
                "here?", "select", ["I AM A US VETERAN IN A NON-PROTECTED STATUS", "I AM A US VETERAN IN A PROTECTED "
                "STATUS", "I AM NEITHER A PROTECTED OR NON-PROTECTED US VETERAN", "I CHOOSE NOT TO DISCLOSE"]),
              profile=profile)
    assert (vet.key, vet.value) == ("eeo_veteran", "I AM NEITHER A PROTECTED OR NON-PROTECTED US VETERAN")
    orientation = one(q("Which sexual orientations do you most identify with? Please select all that apply.",
                        "multi_select", ["Asexual", "Bisexual", "Heterosexual", "I choose not to disclose", "Queer"]))
    assert (orientation.key, orientation.value) == ("eeo_other", "I choose not to disclose")


def test_geico_and_cisco_questions() -> None:  # 2026-12-08
    geico = one(q("Will you now or in the future require any type of immigration/visa sponsorship or support? "
                  "Sponsorship or support for immigration-related employment benefits includes but is not limited to the "
                  "following: H-1B, H-1B1, J-1, TN, E-3, O-1, job portability benefit (I-485 Supplement Js), F-1 CPT, "
                  "F-1 STEM OPT, or any employment authorization application that may require immigration support from "
                  "GEICO.", "select", ["Yes", "No"]))
    assert (geico.key, geico.value) == ("sponsorship", "Yes")
    diploma = one(q("Do you have a high school diploma or equivalent?", "select", ["Yes", "No"]))
    assert (diploma.key, diploma.value) == ("high_school_diploma", "Yes")
    further = one(q("Are you currently pursuing further education (e.g., post-secondary education)?", "select",
                    ["Yes", "No"]))
    assert (further.key, further.value) == ("enrolled", "Yes")
    assert key_for(q("High School Name"))[0] != "high_school_diploma"
    # Boston Scientific's Eightfold form
    assert key_for(q("Region/State", "select", ["Oregon", "Washington", "Wyoming"]))[0] == "address_state"


def test_a_single_checkbox_takes_yes_whatever_its_own_value() -> None:
    # University of Phoenix's Avature "I acknowledge" (2026-12-17): the box's value "1" was read as its only option,
    # so "Yes" was refused, and "1" would have been left unticked
    from helper.apply import _merge

    question = q("I acknowledge", "boolean", ["1"], name="ack")
    for said, kept in [("Yes", "Yes"), ("1", "Yes"), ("true", "Yes"), ("No", "No")]:
        plan = AnswerPlan(answers=[one(question).model_copy(update={"kind": "unknown", "value": None})])
        assert _merge(plan, {"answers": [{"field": "ack", "answer": said}]}) == [], said
        assert plan.get("ack").value == kept
    plan = AnswerPlan(answers=[one(question).model_copy(update={"kind": "unknown", "value": None})])
    assert "single checkbox" in _merge(plan, {"answers": [{"field": "ack", "answer": "maybe later"}]})[0]


def test_university_of_phoenix_s_last_page_boxes_are_ticked() -> None:
    # Avature's last page (2026-12-17): the at-will box got his school ("... University of Phoenix retains the same
    # right") and was left unticked; the bare "I consent" and "I acknowledge" boxes were skipped
    at_will = q("I understand that if an employment relationship is established I have the right to terminate my "
                "employment at any time and for any reason; University of Phoenix retains the same right.", "boolean",
                ["1"])
    a = one(at_will)
    assert (a.kind, a.value) == ("auto", "Yes"), (a.kind, a.value, a.source)
    for bare in ("I consent", "I acknowledge", "I agree"):
        a = one(q(bare, "boolean", ["1"]))
        assert (a.kind, a.value) == ("auto", "Yes"), (bare, a.kind, a.value)
    optional = one(q("I consent", "boolean", ["1"], required=False))  # maybe a marketing opt-in: not ticked by a rule
    assert optional.value != "Yes"
    # a checkbox never takes his school, whatever it names
    a = one(q("I confirm I am a student at a college or university", "boolean", ["1"]))
    assert a.value != PROFILE.tier1.current_school


def test_a_written_question_about_year_major_and_graduation_gets_all_three() -> None:  # GreenLancer, 2026-12-17
    label = ("Academic Standing & Graduation Timeline What is your current academic year, major/area of study, and "
             "expected graduation month and year?")
    a = one(q(label, "textarea"), grad_date="December 2027")
    current = next(e for e in PROFILE.education if e.end == "per_run")
    assert a.key == "graduation_date" and a.value == (f"Graduate student: {current.degree} in {current.major} at "
                                                      f"{current.school}, expected graduation December 2027.")
    # the date alone where that's all it asks, or where the box is too short for the rest
    assert one(q("Expected graduation date"), grad_date="December 2027").value == "December 2027"
    short = q(label, "text")
    short.max_length = 20
    assert one(short, grad_date="December 2027").value == "December 2027"
    # a choice question keeps its options
    picked = one(q("What is your major and expected graduation year?", "select", ["2026", "2027", "2028"]),
                 grad_date="December 2027")
    assert picked.value == "2027"


def test_tell_us_how_you_heard_is_the_source_question() -> None:  # PACCAR, 2026-12-17: went to Claude
    options = ["LinkedIn", "Indeed.com", "Handshake or University Posting", "PACCAR Careers Website", "Employee Referral",
               "PACCAR Recruiter", "Other"]
    hear = one(q("Please tell us how you heard about this position.", "select", options))
    assert (hear.key, hear.value) == ("how_did_you_hear", "PACCAR Careers Website")
    for label in ["Let us know where you first learned about this job.", "Please indicate how you found out about us."]:
        assert key_for(q(label, "select", options))[0] == "how_did_you_hear", label
    # telling how you heard back from a past employer isn't the source question
    assert key_for(q("Tell us how you handled a difficult deadline.", "textarea"))[0] != "how_did_you_hear"


def test_a_box_asking_which_kind_of_sponsorship_is_his_to_fill() -> None:  # Prophet, 2026-12-17
    """"Should you require sponsorship in the future, please note below which type of sponsorship (e.g. H1-B, O-1,
    STEM OPT, etc.)" got "Yes" from the CPT/OPT rule, beside "No" to the yes-or-no question above it."""
    kind = one(q("Should you require sponsorship in the future, please note below which type of sponsorship (e.g. H1-B, "
                 "O-1, STEM OPT, etc.)", "textarea"))
    assert kind.key == "sponsorship" and kind.value is None
    yes_no = one(q("Will you now, or in the future, require sponsorship for employment visa status (e.g. H-1B visa "
                   "status)?", "select", ["Yes", "No"]))
    assert (yes_no.key, yes_no.value) == ("sponsorship", "No")
    # a yes-or-no question typed into a text box still gets the answer
    box = one(q("Will you now or in the future require visa sponsorship?", "text"))
    assert (box.key, box.value) == ("sponsorship", "No")


def test_a_relocation_list_of_offices_takes_the_posting_s_city() -> None:  # Twitch, 2026-12-17
    """"Are you open to relocation?" listing Twitch's offices got "Seattle, WA", remembered from its Seattle role, on a
    San Francisco role."""
    from helper.models import AnswersFile

    profile = PROFILE.model_copy(deep=True)
    profile.tier1.willing_to_relocate = "Yes"
    offices = ["No", "No, but I'm open to a remote position", "San Francisco, CA", "Irvine, CA", "Seattle, WA",
               "New York, NY"]
    remembered = AnswersFile.model_validate({"answers": [{"id": "remembered_are_you_open_to_relocation",
                                                          "question_patterns": [r"^\W*Are\W+you\W+open\W+to\W+relocation\W*$"],
                                                          "answer": "Seattle, WA", "approved_on": "2026-11-18"}]})
    sf = FIGMA.model_copy(update={"location": "San Francisco, CA"})
    move = one(q("Are you open to relocation?", "select", offices), profile=profile, job=sf, approved=remembered)
    assert move.value == "San Francisco, CA"
    # two offices in the posting: the first one listed among the choices
    both = FIGMA.model_copy(update={"location": "New York, NY; Seattle, WA"})
    assert one(q("Are you open to relocation?", "select", offices), profile=profile, job=both).value == "Seattle, WA"


def test_full_time_availability_seasons_follow_the_run_s_graduation() -> None:  # Roblox, 2026-12-17
    """"When will you be available to work as a full-time, permanent employee?" got "Summer 2027", remembered from the
    May 2027 early-career runs, on an internship run graduating December 2027."""
    from helper.models import AnswersFile

    label = ("When will you be available to work as a full-time, permanent employee? Full-time means working 40 hours "
             "per week while being based in our San Mateo, CA headquarters.")
    seasons = ["Available to Start Immediately", "Fall 2026", "Winter 2026", "Spring 2027", "Summer 2027", "Fall 2027",
               "Winter 2027", "Spring 2028", "Summer 2028"]
    remembered = AnswersFile.model_validate({"answers": [{"id": "remembered_full_time", "question_patterns": [
        r"^\W*When\W+will\W+you\W+be\W+available\W+to\W+work\W+as\W+a\W+full\W+time\W+permanent\W+employee"],
        "answer": "Summer 2027", "approved_on": "2026-12-15"}]})
    december = one(q(label, "select", seasons), grad_date="December 2027", approved=remembered)
    assert (december.key, december.value) == ("full_time_season", "Winter 2027")
    assert one(q(label, "select", seasons), grad_date="May 2027").value == "Summer 2027"
    # a list whose winter comes before the same year's spring: January 2028 is Winter 2028
    early = ["Winter 2027", "Spring 2027", "Summer 2027", "Fall 2027", "Winter 2028", "Spring 2028"]
    assert one(q(label, "select", early), grad_date="December 2027").value == "Winter 2028"


def test_undergrad_degree_and_major_questions_take_his_bachelor_s() -> None:  # Wonderschool, 2026-12-18
    """"What did you get your undergrad degree in?" got "Master of Science" and "What was your undergraduate major?"
    got "Computer Science", from the master's he's in."""
    from helper.models import EducationEntry

    profile = PROFILE.model_copy(deep=True)
    profile.education.append(EducationEntry(school="Example Institute", degree="Bachelor of Engineering",
                                            major="Computer Engineering", location="Somewhere", start="August 2019",
                                            end="May 2023"))
    degree = one(q("What did you get your undergrad degree in?", "text"), profile=profile)
    assert degree.value == "Bachelor of Engineering in Computer Engineering"
    major = one(q("What was your undergraduate major?", "text", required=False), profile=profile)
    assert major.value == "Computer Engineering"
    listed = one(q("Undergraduate degree", "select", ["Bachelor's Degree", "Master's Degree", "PhD"]), profile=profile)
    assert listed.value == "Bachelor's Degree"
    # the degree he's pursuing still answers the plain questions
    assert one(q("Degree", "select", ["Bachelor's Degree", "Master's Degree"]), profile=profile).value == "Master's Degree"
    assert one(q("Major", "text"), profile=profile).value == profile.tier1.major


def test_how_you_specifically_heard_is_not_the_portfolio_link() -> None:  # Investure, 2026-12-18
    """"Please tell us how you specifically heard about this position? (e.g Investure website, Handshake, ...)" got the
    portfolio link from "website" in its examples, on a form that auto-submits."""
    label = "Please tell us how you specifically heard about this position? (e.g Investure website, Handshake, ...)"
    assert key_for(q(label, "text"))[0] == "how_did_you_hear"
    assert key_for(q("Portfolio website", "text"))[0] == "portfolio_url"
    assert key_for(q("Personal website or blog", "text"))[0] == "portfolio_url"


def test_a_question_that_only_mentions_a_website_is_not_about_his_portfolio() -> None:  # MiTek, 2026-12-27
    """Four MiTek applications said Yes, "he has one", to having worked for a Berkshire Hathaway company: the question
    ends with where to find the list of them. They sent themselves."""
    berkshire = one(q("Have you ever worked (or currently work) for any Berkshire Hathaway company or any of its "
                      "affiliates? For a list of all Berkshire Hathaway subsidiaries, visit: www.berkshirehathaway.com/"
                      "subs/sublinks.html. Please see our website for the retirement plan rules.", "select",
                      ["Yes", "No"]))
    assert (berkshire.key, berkshire.kind, berkshire.value) == ("previous_employee", "auto", "No")
    brands = one(q("Have you ever been employed by one of the brands that are currently in our portfolio?", "radio",
                   ["Yes", "No"]))
    assert (brands.key, brands.value) == ("previous_employee", "No")
    # DC Water's rates and dates, on its program's website: not the portfolio's to answer
    rates = q("Please review the applicable rates on the DC Water Summer Internship Program website. Do you accept the "
              "hourly rate associated with your classification?", "radio", ["Yes", "No"])
    assert key_for(rates)[0] != "portfolio_url"
    # a question about having or sharing one still gets Yes, and a box for the link gets the link
    for label in ("Do you have a LinkedIn profile?", "Do you have a personal website or portfolio?",
                  "Would you like to share your GitHub?"):
        assert one(q(label, "select", ["Yes", "No"])).value == "Yes", label
    for label in ("Website", "Other website", "Website, Blog or Portfolio",
                  "Please provide a link to your personal or professional website (optional)."):
        assert one(q(label)).value == PROFILE.tier1.portfolio_url, label


def test_a_past_job_s_company_website_is_not_his_portfolio() -> None:  # SetPoint's Paylocity form, 2027-01-01
    site = q("Company Website", required=False, name="generic:workHistory.companyUrl.0")
    assert key_for(site)[0] != "portfolio_url" and one(site).value is None
    assert one(q("Website", required=False, name="generic:workHistory.companyUrl.1")).value is None
    assert one(q("Employer's website", required=False)).value is None
    assert key_for(q("Describe your experience with portfolio management", "textarea"))[0] != "portfolio_url"


def test_where_he_lives_and_how_many_onsite_days_get_real_answers() -> None:  # Anyware Robotics, 2026-12-18 and 12-24
    """Both text boxes got "Yes": "Which city and state do you live in now? If outside the SF Bay Area, are you willing
    to relocate to Fremont before starting, and by when?" and "How many days per week can you work onsite?"."""
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.willing_to_relocate = "Yes"
    fremont = FIGMA.model_copy(update={"location": "Fremont, CA"})
    where = one(q("Which city and state do you live in now? If outside the SF Bay Area, are you willing to relocate to "
                  "Fremont before starting, and by when?", "text"), profile=profile, job=fremont, season="spring")
    assert where.value.startswith(f"I live in {profile.tier1.address.city}, ")
    assert "Yes, I'm willing to relocate to Fremont before starting, by " in where.value and where.value.endswith(".")
    assert "\u2014" not in where.value and "\u2013" not in where.value
    home = FIGMA.model_copy(update={"location": f"{profile.tier1.address.city}, ST"})
    in_town = one(q("Which city and state do you live in now? If outside the area, are you willing to relocate?",
                    "text"), profile=profile, job=home)
    assert in_town.value == f"I live in {profile.tier1.address.city}, {profile.tier1.address.state}."
    # a plain residence question is his city, never an office preference ("Open to all locations")
    assert one(q("Which city do you live in now?", "text"), profile=profile, job=fremont).value == \
        f"{profile.tier1.address.city}, {profile.tier1.address.state}"
    assert key_for(q("Which city would you like to work in?", "text"))[0] == "work_location"
    days = one(q("This internship is onsite at our Fremont, CA office 5 days a week (Mon\u2013Fri). How many days per "
                 "week can you work onsite in Fremont?", "text"), profile=profile, job=fremont)
    assert days.value == "5 days a week"
    assert one(q("How many days per week can you work onsite?", "number"), job=fremont).value == "5"
    assert one(q("Are you able to work onsite?", "select", ["Yes", "No"]), job=fremont).value == "Yes"


def test_a_box_that_says_type_relocating_gets_that_word() -> None:  # Anthropic, 2026-12-18: it got "Yes"
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.willing_to_relocate = "Yes"
    box = one(q("What is the address from which you plan on working? If you would need to relocate, please type "
                "'relocating'.", "text", required=False), profile=profile)
    assert (box.key, box.value) == ("relocate", "relocating")
    assert one(q("Are you willing to relocate?", "select", ["Yes", "No"]), profile=profile).value == "Yes"


def test_a_how_you_heard_question_beats_the_examples_it_names() -> None:  # Investure, 2026-12-18
    """Its examples ("Investure website, Handshake") gave the portfolio link, then "Northeastern University"."""
    label = "Please tell us how you specifically heard about this position? (e.g Investure website, Handshake, ...)"
    assert key_for(q(label, "text"))[0] == "how_did_you_hear"
    assert key_for(q("How did you hear about us?", "select", ["LinkedIn", "Handshake", "Other"]))[0] == \
        "how_did_you_hear"
    assert key_for(q("What university do you attend?", "text"))[0] != "how_did_you_hear"


def test_a_supervisors_contact_and_an_offense_box_arent_his(  # Medical Associates, 2026-12-18
) -> None:
    """The supervisor box got his own email, the offense box his city, and "Address (cannot be PO Box)" nothing."""
    assert key_for(q("Supervisor Name, Title, Email and Phone Number", "textarea"))[0] is None
    assert key_for(q("Reference's email address", "text"))[0] is None
    assert key_for(q("Email", "text"))[0] == "email" and key_for(q("Phone Number", "text"))[0] == "phone"
    offense = q("If yes, please briefly explain the type of offense, date, location of occurrence and disposition.",
                "textarea", required=False)
    assert key_for(offense)[0] == "clean_record" and one(offense).value == "N/A"
    assert key_for(q("Address (cannot be PO Box)", "text"))[0] == "address_street"
    assert key_for(q("What is your current location?", "text"))[0] == "location_city"


def test_a_workday_salary_box_gets_the_number() -> None:  # Copart, 2026-12-19: Workday dropped "Negotiable"
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.salary_number.value = "80000"
    box = q("What is your desired compensation?", "text")
    wd = FormQuestion(**{**box.model_dump(), "field_name": "workday:ded8cb16da7310017a52dbdc6c020009"})
    assert one(wd, profile=profile).value == "80000"
    assert one(q("What is your desired compensation?", "text"), profile=profile).value != "80000"


def test_a_zip_extension_box_gets_only_the_plus_four() -> None:  # CORSAIR's Oracle, 2026-12-19: it got the 5-digit ZIP
    extension = one(q("Postal Code Extension", "text", required=False, name="generic:longPostalCode"))
    assert extension.value is None
    assert one(q("ZIP+4", "text", required=False)).value is None
    assert one(q("Postal Code", "text")).value == PROFILE.tier1.address.postal_code
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.address.postal_code = "12345-6789"
    assert one(q("Postal Code Extension", "text", required=False), profile=profile).value == "6789"


def test_country_or_region_of_citizenship_is_his_citizenship_not_his_address() -> None:
    # Siemens' Avature, 2026-12-20: "Country/Region of citizenship" went to the address's country, the U.S.
    for label in ("Country/Region of citizenship * Select an option", "Country / Region of citizenship",
                  "Country/Region of nationality"):
        assert key_for(q(label, "select", ["Freedonia", "United States"]))[0] == "citizenship_country", label
    assert key_for(q("Country / Region of residence", "select", ["Freedonia", "United States"]))[0] == "address_country"


def test_siemens_eligibility_and_declaration_wording() -> None:  # Siemens' Avature, 2026-12-20
    assert key_for(q("Are you legally eligible for employment in the United States?", "radio", ["Yes", "No"]))[0] \
        == "work_authorization"
    assert key_for(q("Are you eligible for employment in the U.S.?", "radio", ["Yes", "No"]))[0] \
        == "work_authorization"  # eGourmet's PrismHR form, 2026-12-31
    box = ("I, hereby declare that all the information contained in this form will be true to the best of my "
           "knowledge. I understand that withholding or misrepresenting information may lead to any offer of "
           "employment being withdrawn and my employment contract being terminated at any given time during any "
           "subsequent employment. *")
    assert key_for(q(box, "boolean", [box]))[0] == "terms_consent"


def test_entergy_s_address1_and_numbered_countries() -> None:  # Entergy's SuccessFactors, 2026-12-21
    assert one(q("Address1:")).value == PROFILE.tier1.address.street
    # "If yes, please provide your country or countries of Citizenship below. Country 1: Country 2: Country 3:" is no
    # address country: it isn't guessed (it went in as "United States" three times)
    countries = ["India", "United States", "Canada"]
    for n in (1, 2, 3):
        a = one(q(f"Country {n}:", "select", countries, required=False))
        assert a.value is None and a.kind != "confirm"
    assert one(q("Country:", "select", countries)).value == "United States"
    # Seagate's "Residence Country" (2026-12-21) is the address country, also in a long list that shows only its first
    # countries until searched
    assert one(q("Residence Country", "select", countries)).value == "United States"
    assert one(q("Country of Residence", "select", countries)).value == "United States"


def test_lockheeds_n_a_follow_ups_get_n_a() -> None:  # Lockheed Martin's Eightfold form, 2026-12-22
    # the former-employee ID box got his email from "LM email address", and the accommodation details "No disability"
    former = ('If you answered "Yes" and are a former LM employee: Enter the LM Person/Employee ID you received while '
              'working with us. If you answered "Yes" and were a contractor or vendor: Enter the name of the company '
              'that paid you when you provided services to Lockheed Martin (you must have had an LM email address or '
              'badge). If you answered "No", enter N/A.')
    details = ("Please list the details of your request. If no disability or religious accommodation is required, "
               "please type N/A.")
    for label, required in ((former, False), (details, True)):
        a = one(q(label, required=required))
        assert (a.key, a.kind, a.value) == ("if_yes_na", "auto", "N/A"), label
    # a security prescreen question that mentions other positions isn't the talent-pool consent
    prescreen = one(q("If you are applying for a position that requires U.S. Government Security Clearance, are you "
                      "willing to complete a Security Prescreen Questionnaire? Your No answer has no bearing on whether "
                      "or not you will be considered for other positions.", "select", ["Yes", "No"]))
    assert prescreen.key != "keep_for_other_roles"


def test_an_internship_start_and_end_question_gets_both() -> None:  # Tapestry at X, 2026-12-22: only the start date
    a = one(q("When are you available to start and end the internship?"))
    assert a.kind == "auto" and a.value == ("I can start as early as May 1, 2027 and can stay for the full length of "
                                            "the internship.")
    assert one(q("What is your earliest start date?")).value == "May 1, 2027"  # a start-only question is unchanged


def test_an_application_privacy_consent_described_below_its_label_is_accepted() -> None:  # Tapestry at X, 2026-12-22
    desc = ("By clicking the “I Accept” button you expressly give your consent for the collection and use of "
            "your information as described at https://www.google.com/about/careers/privacy/.")
    a = one(q("Application consent for X", "select", ["I Accept"], required=False, description=desc))
    assert (a.key, a.kind, a.value) == ("terms_consent", "auto", "I Accept")
    # an optional consent with no privacy wording could be a marketing opt-in: not ticked
    assert one(q("Marketing consent", "select", ["I Accept"], required=False,
                 description="Send me news and job alerts.")).key != "terms_consent"


def test_northwells_healthcare_record_questions_are_no() -> None:  # Northwell's Oracle form, 2026-12-22
    for label in ("Have you ever been sanctioned as a result of alleged fraud and abuse Medicare or Medicaid fraud or "
                  "abuse or other federal or state healthcare programs?",
                  "Is your license (clinical, driver's etc.) currently, or has it ever been, the subject of "
                  "investigation by licensing authorities, and/or surrendered, restricted, deemed inactive, suspended "
                  "or revoked?",
                  "Are you currently on the federal government’s exclusion list for any reason, including having "
                  "defaulted on a Health Education Assistance Loan (HEAL)?",
                  "Are you the subject of a pending action or proceeding involving fraud or abuse in Medicare, "
                  "Medicaid or other federal healthcare programs?"):
        a = one(q(label, "radio", ["Yes", "No"]))
        assert (a.key, a.kind, a.value) == ("clean_record", "auto", "No"), label
    # a sanctioned-country question isn't about his record
    assert one(q("Are you a national of a sanctioned country?", "radio", ["Yes", "No"])).key != "clean_record"
    # he's over 18, so an under-18 work permit question with N/A its only choice gets N/A
    permit = one(q("If hired and under 18, can you furnish a work permit?", "select", ["N/A"]))
    assert (permit.kind, permit.value) == ("auto", "N/A")
    assert one(q("Are you at least 18 years of age?", "radio", ["Yes", "No"])).value == "Yes"


def test_a_past_job_s_phone_address_and_start_date_aren_t_his() -> None:  # Pennon's Paycor Work History, 2026-12-23
    for name, label in (("generic:workHistory.companyPhone.0", "Company Phone Number"),
                        ("generic:public-candidate-work-history-address-0-address-1", "Address Line 1"),
                        ("generic:public-candidate-work-history-address-0-zip", "Zip Code"),
                        ("generic:txt-workHistory-startDate-0", "Start Date")):
        assert key_for(q(label, name=name))[0] is None, name
    assert key_for(q("Company phone", name="question_7"))[0] is None
    assert key_for(q("Phone", name="generic:phone"))[0] == "phone"  # his own boxes still get his details
    assert key_for(q("Zip Code", name="generic:zip"))[0] == "address_zip"


def test_the_referrer_s_name_box_gets_na_not_how_he_heard() -> None:  # iCapital's Greenhouse, 2026-12-23
    label = ('If "Employee Referral" was selected in the question above, please type the full name of the referring '
             'employee. If not, please type in "N/A".')
    answer = one(q(label))
    assert (answer.key, answer.value) == ("followup_na", "N/A")


def test_authorized_without_sponsorship_past_opt_is_no() -> None:  # RAVE Aerospace's Workable, 2026-12-23
    label = ("Are you authorized to work in the United States on an ongoing basis without the need for employer "
             "sponsorship now or in the future (including after the expiration of any temporary work authorization "
             "such as OPT or CPT)?")
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.work_authorization.auto_answer, profile.tier2.work_authorization.value = True, "Yes"
    assert one(q(label, "select", ["YES", "NO"]), profile=profile).value == "NO"
    plain = one(q("Are you authorized to work in the United States without sponsorship?", "select", ["Yes", "No"]),
                profile=profile)
    assert plain.value == "Yes"  # Fanatics, 2026-11-15: OPT/CPT isn't sponsorship


def test_the_role_s_office_location_isn_t_his_home_city() -> None:  # iCapital, 2026-12-23
    label = ("iCapital is an office-first culture, as such all Interns are required to work in the office "
             "Monday-Friday. Please review the job description before applying, to identify the specified location/s "
             "for the role.")
    assert key_for(q(label, "textarea"))[0] != "location_city"
    assert key_for(q("Current location", "text"))[0] == "location_city"


def test_how_he_heard_never_claims_an_agency_or_a_contact() -> None:  # BMO's Workday source list, 2026-12-23
    bmo = ["Agency: Staffing Firm", "Association: Professional Association", "Networking: I know someone at this company",
           "Recruiter Contacted Me: Social media", "Rehire: I am a former employee"]
    assert one(q("How Did You Hear About Us?", "select", bmo)).value is None
    boards = ["Agency: Staffing Firm", "Job Board: LinkedIn", "Rehire: I am a former employee"]
    assert one(q("How Did You Hear About Us?", "select", boards)).value == "Job Board: LinkedIn"


def test_a_required_upload_for_another_document_never_gets_the_resume() -> None:
    # Illinois Policy (2026-12-23): its required "Writing Sample" upload was planned with the tailored resume
    sample = one(q("Writing Sample", "file", name="writing_sample"))
    assert sample.kind == "unknown" and "only Vatsal" in (sample.note or "")
    assert one(q("Attachment", "file", name="attachment")).kind == "file"


def test_a_list_that_loads_more_as_it_scrolls_takes_an_answer_past_its_first_page() -> None:
    # IBM (2026-12-25): Select2's Country list showed ten countries and "Loading more results…", and "United States"
    # was refused as not one of the options
    from helper.apply import _merge

    shown = ["Afghanistan", "Åland Islands", "Albania", "Loading more results…"]
    question = q("Country", "select", shown, name="field-11")
    plan = AnswerPlan(answers=[one(question).model_copy(update={"kind": "unknown", "value": None})])
    assert _merge(plan, {"answers": [{"field": "field-11", "answer": "United States"}]}) == []
    assert plan.get("field-11").value == "United States"
    question = q("Country", "select", ["Afghanistan", "Albania"], name="c2")
    plan = AnswerPlan(answers=[one(question).model_copy(update={"kind": "unknown", "value": None})])
    assert "is not one of the options" in _merge(plan, {"answers": [{"field": "c2", "answer": "United States"}]})[0]
    # a SuccessFactors list that shows only its first 99 entries is searched too (NYPA, 2026-12-26)
    long = q("School - Country", "select", [f"Country {i}" for i in range(99)], name="sf:country")
    plan = AnswerPlan(answers=[one(long).model_copy(update={"kind": "unknown", "value": None, "searchable": True})])
    assert _merge(plan, {"answers": [{"field": "sf:country", "answer": "United States"}]}) == []


def test_a_birth_date_question_gets_the_profiles_birth_date_or_its_part() -> None:
    # IBM (2026-12-25): "Please indicate your day and month of birth." with Month and Day boxes; Vatsal gave his birth
    # date for the profile on 2026-12-26 (the fictional sample's is used here)
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.birth_date = "1999-03-07"
    legend = "Please indicate your day and month of birth. This data is collected for pre-employment verification"
    months = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
              "November", "December"]
    month = one(q(legend + ": Month", "select", months), profile=profile)
    day = one(q(legend + ": Day", "select", [str(d) for d in range(1, 32)]), profile=profile)
    assert (month.key, month.value, month.kind) == ("birth_date", "March", "auto")
    assert (day.key, day.value) == ("birth_date", "7")
    assert one(q("Date of Birth", "date"), profile=profile).value == "03/07/1999"
    assert one(q("Year of birth", "text"), profile=profile).value == "1999"
    # a country or place of birth isn't the date
    assert one(q("Country of birth", "text"), profile=profile).key != "birth_date"
    # no birth date in the profile: his to answer
    blank = one(q("Date of Birth", "date"))
    assert blank.key == "birth_date" and blank.kind == "unknown"


def test_a_date_asked_in_three_boxes_gets_each_part() -> None:
    # Wolverine's Pinpoint form, 2027-01-01: the Day box of a May 2027 graduation got "5", May's number
    asked = "Please indicate your most recent or expected graduation year/date (for your bachelor's or master's). - "
    days, years = ["Day", *map(str, range(1, 32))], ["Year", *map(str, range(2049, 1970, -1))]
    months = ["Month", "January", "February", "March", "April", "May", "June", "July", "August", "September",
              "October", "November", "December"]
    parts = [one(q(asked + part, "select", options)) for part, options in
             (("Day", days), ("Month", months), ("Year", years))]
    assert [(a.key, a.kind, a.value) for a in parts] == [("graduation_date", "auto", "1"),
                                                         ("graduation_date", "auto", "May"),
                                                         ("graduation_date", "auto", "2027")]
    assert one(q("Expected graduation date")).value == "May 2027"  # one box: the whole date
    start = [one(q("When can you start? - " + part)).value for part in ("Month", "Day", "Year")]
    whole = one(q("When can you start?")).value
    assert start == [whole.split()[0], whole.split()[1].rstrip(","), whole.split()[2]]


def test_a_box_that_allows_processing_his_data_is_ticked() -> None:  # Wolverine on Pinpoint, 2027-01-01
    box = one(q("(Required) Allow us to process your personal information.", "boolean",
                ["(Required) Allow us to process your personal information. *"]))
    assert (box.key, box.kind, box.value) == ("terms_consent", "auto", "Yes")


def test_a_why_question_never_gets_a_bare_yes() -> None:
    # Wolverine's follow-up, 2027-01-01: the relocation rule's "Yes" went into "Why are you willing to relocate...?"
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.willing_to_relocate = "Yes"
    why = one(q("Why are you willing to relocate to Chicago? Please share what interests you about our office.",
                "textarea"), profile=profile)
    assert (why.kind, why.value) == ("free_text", None)
    assert one(q("Are you willing to relocate to Chicago?", "radio", ["Yes", "No"]), profile=profile).value == "Yes"


def test_dated_and_one_city_answers_are_never_remembered(repo: Path) -> None:  # Wolverine, 2027-01-01
    from helper.answers import PlannedAnswer
    from helper.apply import remember
    from helper.config import Paths, load_yaml

    paths = Paths(repo)

    def pick(label: str, value: str, key: Optional[str] = None, options: Optional[list[str]] = None) -> PlannedAnswer:
        return PlannedAnswer(field="f", label=label, type="select", required=True, kind="auto", value=value, key=key,
                             options=options or [value, "Another choice"])

    assert remember(paths, [pick("How soon would you be able to start?", "4-6 Months", "start_date")]) == 0
    assert remember(paths, [pick("When do you graduate?", "May - Aug 2027", "graduation_date")]) == 0
    assert remember(paths, [pick("Are you seeking full-time employment upon graduation?", "Yes", "graduation_date")]) == 1
    assert remember(paths, [pick("Which best describes your current living situation?",
                                 "I do not live in Chicago but am willing to relocate")]) == 0
    # what's attached to this form says nothing of the next one (adidas, 2027-01-01)
    assert remember(paths, [pick("Did you attach your application task/adidas 1-pager PDF as requested in the Job "
                                 "Description?", "Yes"), pick("Have you uploaded an unofficial transcript?", "Yes")]) == 0
    # a dated answer saved before this is no longer reused
    saved = AnswersFile(answers=[ApprovedAnswer(id="old", question_patterns=[r"^How soon can you start"],
                                                answer="4-6 Months", approved_on="2027-01-01")])
    soon = one(q("How soon can you start?", "select", ["Immediately", "1-3 Months", "4-6 Months"]), approved=saved,
               employment="full_time")
    assert soon.key == "start_date" and soon.value is None
    # an answer about C++ isn't reused for C#
    assert remember(paths, [pick("How much experience do you have with C++?", "Coursework")]) == 1
    approved = AnswersFile.model_validate(load_yaml(paths.answers))
    asked = lambda tool: one(q(f"How much experience do you have with {tool}?", "select",  # noqa: E731
                               ["None", "Coursework", "Work"]), approved=approved).value
    assert (asked("C++"), asked("C#")) == ("Coursework", None)


def test_zipcode_in_one_word_is_his_zip() -> None:  # Wolverine on Pinpoint, 2027-01-01
    assert all(key_for(q(label))[0] == "address_zip" for label in ("Zipcode", "ZIP Code", "Home Address Zipcode"))


def test_a_pay_question_that_wants_base_and_bonus_gets_both() -> None:  # Wolverine, 2027-01-01: a bare 100000
    job = FIGMA.model_copy(update={"description_text": "The base compensation range for this role is approximately "
                                   "$80,000-$120,000, plus an annual discretionary bonus."})
    profile = PROFILE.model_copy(deep=True)
    profile.tier2.salary_from_posting = True
    asked = ("What is your total compensation expectation? Please break down base and discretionary bonus expectations "
             "if applicable.")
    assert one(q(asked), job=job, profile=profile).value == "Base salary: $100,000. Bonus: negotiable."
    assert one(q("What are your salary expectations?"), job=job, profile=profile).value == "100000"
    assert one(q(asked, "number"), job=job, profile=profile).value == "100000"  # a number box takes the number alone


def test_a_search_list_that_shows_no_results_until_typed_takes_an_answer() -> None:
    # IBM (2026-12-26): "Please select the university ... where you completed your highest or latest degree" listed
    # only "No results found" before anything was typed, and "Northeastern University" was refused
    from helper.apply import _merge

    question = q("Please select the university or higher-education institution", "select", ["No results found"],
                 name="field-12")
    plan = AnswerPlan(answers=[one(question).model_copy(update={"kind": "unknown", "value": None})])
    assert _merge(plan, {"answers": [{"field": "field-12", "answer": "Northeastern University"}]}) == []
    assert plan.get("field-12").value == "Northeastern University"


def test_a_street_box_read_as_a_dropdown_keeps_the_street_to_search() -> None:
    # First Solar (2026-12-25): Oracle's Address Line 1 read as a dropdown of its suggestions was left unknown
    a = one(q("Address Line 1", "select", ["1 Other St, Elsewhere, ST"], name="addressLine1"))
    assert a.key == "address_street" and a.kind == "auto" and a.value == PROFILE.tier1.address.street


def test_what_university_are_you_enrolled_with_gets_the_school() -> None:
    # MAPEI (2026-12-25): "What university are you currently enrolled with?" got "Yes" from the enrolled rule
    for label in ["What university are you currently enrolled with?", "Which school are you currently enrolled at?"]:
        a = one(q(label, "text"))
        assert (a.key, a.value) == ("school", PROFILE.tier1.current_school), label
    assert one(q("Are you currently enrolled in a degree program?", "select", ["Yes", "No"])).value == "Yes"
    status = one(q("What best describes your current education status?", "select",
                   ["Currently Enrolled", "Completed", "Not enrolled"]))
    assert (status.key, status.value) == ("enrolled", "Currently Enrolled")


def test_a_pay_range_with_a_unit_between_its_amounts_is_read_whole() -> None:  # Manulife got 81000, 2026-12-31
    from helper.answers import Pay, posted_pay

    manulife = "Base salary range is expected to be between\n$80,625.00 USD - $134,375.00 USD\n\nEmployees also"
    assert posted_pay(manulife, "graduate") == Pay(80625, 134375, "year")
    for text, pay in {"Intern wages range from $27/hour to $50/hour. The successful": Pay(27, 50, "hour"),  # T-Mobile
                      "The hourly range is $18.00 per hour - $35.00 per hour. Pay is": Pay(18, 35, "hour"),  # Amtrak
                      "position is $20.31 an hour to $31.00 an hour and will": Pay(20.31, 31, "hour"),  # HUB
                      "ranges from $1,000 weekly to $2,000 weekly": Pay(1000, 2000, "week"),  # GE Vernova
                      "Salary: USD $29.00- USD $34.00 Hourly": Pay(29, 34, "hour"),  # Zebra
                      "Minimum $18.00 - Maximum $20.00 Hourly": Pay(18, 20, "hour"),
                      "Salary Range: $88,000--$103,000": Pay(88000, 103000, "year"),
                      "Pay or shift range: $28 USD to $30 USD\n\nThe estimated": Pay(28, 30, "hour")}.items():
        assert posted_pay(text) == pay, text
    # pay and another amount aren't a range, and the next sentence's stipend doesn't make pay a benefit (Astera Labs)
    assert posted_pay("Interns earn $25 per hour; $1,000 at the end.") == Pay(25, 25, "hour")
    astera = "ranges from $35/hour to $55/hour. U.S. interns currently receive a $500-per-week housing stipend."
    assert posted_pay(astera) == Pay(35, 55, "hour")


def test_a_companys_millions_are_not_his_pay() -> None:  # T-Mobile, 2026-12-31
    from helper.answers import Pay, posted_pay

    wages = "\nIntern wages range from $27/hour to $50/hour."
    for text in ("we generate over $100M incremental revenue every year", "behind $6B in annual compensation",
                 "annual sales over $7.5 billion", "we pay out over $5 million a week", "a $6B+ retailer, 3 days per hour"):
        assert posted_pay(text) is None, text
        assert posted_pay(text + "." + wages) == Pay(27, 50, "hour"), text
    assert posted_pay("The range is $120K - $150K a year") == Pay(120000, 150000, "year")
    # nothing under the minimum wage is his pay (Apex Tool Group's "$1.2 billion" went in as a salary of 2000)
    assert posted_pay("with more than $1.2 billion in annual revenues") is None
    assert posted_pay("Night shifts add $2.50 per hour") is None and posted_pay("Pay: $7.25 per hour").low == 7.25
    budget = "Manage $400,000+ monthly procurement budget.\nThe base salary range for this role is $20.00 per hour."
    assert posted_pay(budget) == Pay(20, 20, "hour")  # a team's budget isn't pay either (Atoms)
    # a typo in the posting's own range still gives its middle (Tandem's "$82,8000", 2026-12-09)
    assert posted_pay("base pay range for this position is $66,200 - $82,8000 annually") == Pay(66200, 82800, "year")


def test_rates_per_degree_level_on_one_line_give_his() -> None:  # Skydio, Airbnb, PACCAR, UCAR, 2026-12-31
    from helper.answers import posted_pay

    for text, low in {"is $47/hr for Undergrad, $53/hr for Masters, and $70/hr for PhD students*.": 53,
                      "Pay Rate: $7900 monthly (Bachelor\u2019s) / $8100 monthly (Master\u2019s)": 8100,
                      "is $25 an hour for undergraduate students and $30 an hour for graduate students.": 30,
                      "Undergraduate Interns: $23.41/hr; Graduate Interns: $28.32/hr.": 28.32,
                      "The hourly pay is $16.24 for current undergraduate students and $17.24 for individuals who have "
                      "earned a bachelor's degree.": 17.24}.items():
        assert posted_pay(text, "graduate").low == low, text


def test_which_kind_of_job_he_applies_for_follows_the_posting(repo: Path) -> None:
    """Cisco's "Are you applying for an Internship/Co-Op?" was remembered as No from a full-time role (2026-12-08), and
    Paycor's "Are you applying for:" as Internship (Fishbeck, 2026-12-31): each posting's own job type decides."""
    from helper.answers import PlannedAnswer
    from helper.apply import remember
    from helper.config import Paths, load_yaml

    yes_no = ["Yes", "No"]
    kinds = ["Full-Time", "Part-Time", "Internship"]

    def asked(label: str, options: list[str], employment: str, **kw: Any) -> Any:
        return one(q(label, "radio", options), employment=employment, **kw)

    for employment, intern, full, kind in (("internship", "Yes", "No", "Internship"), ("co_op", "Yes", "No", None),
                                           ("full_time", "No", "Yes", "Full-Time")):
        assert asked("Are you applying for an Internship/Co-Op?", yes_no, employment).value == intern
        assert asked("Are you applying for a Full-Time role?", yes_no, employment).value == full
        assert asked("Are you applying for:", kinds, employment).value == kind
    unsure = asked("Are you applying for an Internship/Co-Op?", yes_no, "unknown")
    assert (unsure.kind, unsure.value) == ("unknown", None)
    # a saved answer never stands in for the posting's, and none is saved
    paths = Paths(repo)
    saved = PlannedAnswer(field="q1", label="Are you applying for:", key="applying_for", type="radio", required=True,
                          kind="auto", value="Internship", options=kinds)
    notice = PlannedAnswer(field="q2", label="Notice Period", key="notice_period", type="select", required=True,
                           kind="auto", value="90 days", options=["30 days", "90 days"])
    assert remember(paths, [saved, notice]) == 0
    old = AnswersFile.model_validate({"answers": [
        {"id": "remembered_are_you_applying_for", "question_patterns": [r"^\W*are\W+you\W+applying\W+for\W*$"],
         "answer": "Internship", "approved_on": "2026-12-31"}]})
    assert asked("Are you applying for:", ["Internship", "Seasonal"], "full_time", approved=old).value is None


def test_a_pay_frequency_list_gets_the_annual_figure_s_period() -> None:  # Paycor, Fishbeck, 2026-12-31
    asked = one(q("Desired Compensation: Frequency", "select", ["Select", "Hourly", "Yearly", "Monthly"]))
    assert (asked.key, asked.value) == ("pay_period", "Yearly")


def test_overwatch_s_date_box_and_education_question() -> None:  # BambooHR, 2026-12-31
    for label in ("Date Available", "Date Available *", "Date of availability?", "Date available for work.",
                  "Available date"):
        asked = one(q(label, "text", required=True), employment="internship")
        assert (asked.key, asked.kind) == ("start_date", "auto"), label
    assert one(q("Date your degree will be available", "text")).key != "start_date"
    # an open question that names his major wants more than "Computer Science"
    open_q = one(q("1. Tell us about your current education, including your major, areas of interest, and future career "
                   "goals.", "textarea", required=True))
    assert (open_q.kind, open_q.value) == ("free_text", None)
    assert one(q("What is your major?", "text")).value == "Computer Science"


# --------------------------------------------------------------------------- questions that ask the other way round

# A rule knows its topic, not which way the question asks. SetPoint's "Is there anything that prevents you from working in
# person...?" got the on-site rule's "Yes" (2027-01-01); the others were found in applications already sent.

YN = ["Yes", "No"]


def asked(label: str, options: Optional[list[str]] = None, type_: Optional[str] = None, **kw: object):  # type: ignore[no-untyped-def]
    """The answer to one question, with an F-1 student's profile; None when it's left to Claude or him."""
    profile = PROFILE.model_copy(deep=True)
    for name, value in {"work_authorization": "Yes", "sponsorship": "No", "us_citizen_or_permanent_resident": "No",
                        "f1_student": "Yes", "age_18_or_older": "Yes", "background_check_consent": "Yes",
                        "security_clearance": "No", "employment_restrictions": "No", "relatives_at_company": "No",
                        "ai_screening_consent": "Yes", "keep_for_other_roles": "Yes"}.items():
        item = getattr(profile.tier2, name)
        item.value, item.auto_answer = value, True
    profile.tier1.willing_to_relocate = "Yes"
    options = YN if options is None else options
    a = one(q(label, type_ or ("select" if options else "text"), options), **{"profile": profile, "worked_abroad": True, **kw})
    return a.value if a.kind == "auto" else None


@pytest.mark.parametrize("label,expected", [
    ("Is there any reason you would not be able to work on-site five days a week?", "No"),
    ("Is there anything, other than religious reasons, that would prevent you from working the schedule, as outlined in the "
     "job description?", "No"),
    ("Are there any restrictions on the hours or days of the week that you are available to work?", "No"),
    ("Do you have any issues with relocating to Austin, TX for the summer?", "No"),
    ("Do you have any restrictions as to work location?", "No"),
    ("Are you unable to work on-site five days a week?", "No"),
    ("Is there anything that would prevent you from performing the essential functions of this job?", "No"),
    # what stands in the way of a clearance, a start date or his right to work is asked of Claude
    ("Are you aware of anything that may prevent you from obtaining a government security clearance?", None),
    ("Would anything prevent you from starting in June 2027?", None),
    ("Do you have any physical restrictions that would prevent you from working on-site?", None),
    ("Is there any reason we should not hire you?", None),
    # an agreement with another employer keeps its own rule
    ("Is there any provision of a contract (such as non-compete, non-solicit or conflict of interest provision) or other "
     "obligation that would interfere with your ability to accept or perform this role)", "No"),
    ("Are you subject to any restriction that could prevent or limit your ability to work for Scout Motors (e.g., non-compete "
     "agreement with your former employer)?", "No"),
    # and these ask it straight
    ("This position requires employees to work onsite at the office at least four days per week. Other than for reasons "
     "related to your religion, a disability, or a medical condition, are you able to meet this requirement?", "Yes"),
    ("Are you willing to submit a background check during the hiring process?", "Yes"),
])
def test_what_stands_in_the_way_is_answered_no(label: str, expected: Optional[str]) -> None:
    assert asked(label) == expected


def test_what_prevents_him_in_a_text_box_and_with_worded_choices() -> None:
    label = ("Is there anything that prevents you from working in person, Monday - Friday, from 8 am-5 pm, at company "
             "headquarters located in Valencia, CA during your internship term? Relocation is not provided.")
    assert asked(label, [], "textarea") == "No."
    assert asked("This position requires the successful completion of a criminal background check, professional references, and "
                 "a Drug and Alcohol test. Do you have any concerns passing these pre-employment checks?",
                 ["Yes, I have concerns.", "No, I do not have any concerns."]) == "No, I do not have any concerns."


@pytest.mark.parametrize("label,options,expected", [
    # GE Vernova: the past-employer rule's "No" was "I do not agree and ... withdraws me from consideration"
    ("I agree that I will not disclose or use, while interviewing with or employed with GE Vernova, any confidential or "
     "proprietary information of others, including any former employer.",
     ["Yes, I agree.", "No, I do not agree and I understand that not agreeing to this requirement withdraws me from "
      "consideration for this role."], "Yes, I agree."),
    ("I attest/confirm that I have no post-government employment restrictions currently applicable to me that have not already "
     "been addressed, OR that if I am aware of any applicable restrictions, I will disclose them to the recruiter.", YN, "Yes"),
    ("By applying for a position with Intermountain, I acknowledge that I will comply with all applicable Intermountain policies "
     "and expectations. This includes remote work expectations related to confidentiality, information security, work schedules, "
     "and use of company equipment. I further acknowledge that outside employment may not interfere with job responsibilities.",
     YN, "Yes"),
    ("I confirm that I have never been employed by the company.", YN, "Yes"),
    ("I certify that I have not been convicted of a felony.", YN, "Yes"),
    ("Do you certify that you have never been convicted of a felony?", YN, "Yes"),
    ("Please confirm you have not previously worked for Acme.", YN, "Yes"),
    ("Do you confirm that you are not subject to a non-compete agreement?", YN, "Yes"),
    ("Are you free of any non-compete agreements?", YN, "Yes"),
    # a statement about him that isn't so, and plain questions
    ("I have been convicted of a criminal offense related to Medicaid, Medicare or social services programs under Title XX of "
     "the Social Security Act.", YN, "No"),
    ("Please confirm whether you have previously worked for Acme.", YN, "No"),
    ("Have you ever worked for Elevance Health?", YN, "No"),
    ("Do you have any relatives who currently work for the company?", YN, "No"),
])
def test_a_statement_to_agree_with_is_agreed_to(label: str, options: list[str], expected: str) -> None:
    assert asked(label, options) == expected


@pytest.mark.parametrize("label,expected", [
    ("Government Employment: In the last 5 years, have you been an employee of a U.S. federal, state, or local government, "
     "including a \"special Government employee\" (defined under 18 U.S.C. §202), or a member of the U.S. Armed Services?", "No"),
    ("The starting rate for this position is $18.00 an hour. Would you consider this position at this pay rate?", None),
    ("Are you under 18 years of age?", "No"),
    ("Are you 18 or older?", "Yes"),
    ("Are you at least 18 years of age; or if under age 18, can you provide work permits?", "Yes"),
    ("You receive a report and its source data for the first time. Is that enough to confirm the totals match for each day?",
     None),
    ("Have you ever received a conditional offer from Dominion Energy that was subsequently denied due to not passing a "
     "background check or drug screening?", "No"),
    ("Have you ever failed a background check or drug test?", "No"),
    ("Would you like to opt out of the use of AI in reviewing your application?", "No"),
    ("Have you ever been employed by a non-U.S. entity?", "Yes"),
    ("Have you ever been employed by a foreign government entity?", "No"),
    ("Will you need relocation assistance?", None),  # not whether he'd move; Claude looks at what the posting offers
    ("Are you able to spend the summer of 2027 in Waltham, Massachusetts, without relocation assistance?", "Yes"),
])
def test_words_that_belong_to_another_question(label: str, expected: Optional[str]) -> None:
    assert asked(label) == expected


def test_where_his_past_jobs_were_is_looked_up_not_assumed() -> None:
    label = "Have you ever been employed by a non-U.S. entity?"
    assert asked(label, worked_abroad=False) == "No"
    assert asked(label, worked_abroad=None) is None


@pytest.mark.parametrize("label,expected", [
    ("Work Authorization - Are you a citizen or a permanent resident of the country in which you are applying?", "No"),
    ("Are you currently lawfully authorized to work in the U.S. for any employer, as a (i) U.S. citizen or national; (ii) "
     "permanent resident; (iii) lawful temporary resident; (iv) foreign national admitted as a refugee; or (v) foreign national "
     "for whom asylum has been granted?", "No"),
    ("Is your current U.S. work authorization based on your status as a spouse of an H-1B, L-1, or E-1/E-2/E-3 visa holder?",
     "No"),
    ("Are you authorized to work permanently in the U.S. without a sponsor visa?", "No"),
    ("Are you authorized to work in the U.S. for an unlimited time without sponsorship?", "No"),
    ("Do you have authorization to work on a full-time unlimited basis in the country for which you are applying for?", "No"),
    ("Are you authorized to work in the United States on a fulltime and indefinite basis? If you are hired, you will be required "
     "to present proof of your identity and authorization to work on your first day of work.", "No"),
    ("Are you authorized to work in the United States? This does not include practical training.", "No"),
    ("Are you currently working in the US pursuant to an H1B, L1, TN, O1, E3, F1 OPT/CPT work authorization, or do you have an "
     "EAD work authorization that is tied to a nonimmigrant visa or an I485 applicant", "No"),
    ("Do you require work authorization?", None),  # Waymo: not "are you authorized?"
    # he is authorized, whatever is said about proof or about the company's sponsoring
    ("Are you currently legally authorized to work in the United States? Proof of citizenship or immigration status will be "
     "required upon employment", "Yes"),
    ("Are you authorized to work in the United States? NOTE: If hired, proof of US persons and/or US citizenship will be "
     "required.", "Yes"),
    ("Are you legally authorized to work in the United States? We are unable to sponsor visas for this role.", "Yes"),
    ("Are you a U.S. citizen, permanent resident, or otherwise authorized to work in the United States?", "Yes"),
    ("Are you legally authorized to work in the United States?", "Yes"),
    ("Can you work in the U.S. without sponsorship now and in the future?", "Yes"),
    ("May you work in the United States without sponsorship? Choose an answer Yes No", "Yes"),  # Broadcastwell, 2027-01-02
    ("Is it legal for you to work in the U.S. without sponsorship?", "Yes"),
    ("May you need our sponsorship to work in the United States at any time?", "No"),
    ("Are you authorized (or eligible) to work lawfully in the country where this position is based, without requiring "
     "sponsorship or other immigration-related legal support from your employer, now and in the future?", "Yes"),
])
def test_the_right_to_work_is_read_the_way_it_is_asked(label: str, expected: Optional[str]) -> None:
    assert asked(label) == expected


@pytest.mark.parametrize("label", ["I am a human.", "I'm not a robot", "I\u2019m human", "Are you a human?", "Are you a robot?",
                                   "Please confirm you are a real person", "Please verify that you are not a bot *"])
def test_whether_a_person_is_applying_is_his_to_say(label: str) -> None:  # Broadcastwell's required box, 2027-01-02
    for question in (q(label, "boolean", [label], True), q(label, "select", ["Yes", "No"], True)):
        plan = plan_answers([question], ctx())
        assert plan.answers[0].kind == "skip" and plan.answers[0].value is None and "rule 6" in (plan.answers[0].note or "")
        assert not plan.open_items()  # so Claude is never asked


@pytest.mark.parametrize("label", ["I am a person with a disability", "Are you a human resources professional?",
                                   "Are you a person with a disability?", "Are you a robotics engineer?"])
def test_a_question_about_him_isnt_a_human_check(label: str) -> None:
    assert "rule 6" not in (plan_answers([q(label, "select", ["Yes", "No"], True)], ctx()).answers[0].note or "")


@pytest.mark.parametrize("options,expected", [
    (["Yes, on an unrestricted and indefinite basis (regardless of extensions/renewals)",
      "Yes, with restrictions and/or for a fixed time", "No"], "Yes, with restrictions and/or for a fixed time"),  # Trimble
    (["Yes, without restrictions", "Yes, with company sponsorship", "No"], None),  # Invesco: neither is a rule's to pick
    (["Yes", "No", "Yes, but will require sponsorship in the future"], "Yes"),  # Visa
])
def test_two_kinds_of_yes_to_the_right_to_work(options: list[str], expected: Optional[str]) -> None:
    assert asked("Are you legally eligible to work in the country in which this job is located?", options) == expected


@pytest.mark.parametrize("label,expected", [
    ("U.S. Immigration Form: Will you at any time need TI to sponsor you for a visa to work legally in the U.S.? Answer 'no' "
     "below if you can renew employment authorization without TI sponsorship", "No"),
    ("Will you require Immigration Support to maintain work authorization", "No"),
    ("Will you now or in the future require sponsorship for employment visa status (e.g. H-1B cap registration, F-1 to H-1B, "
     "H-1B change of employer, E-3, O-1, TN, J-1)?", "No"),
    ("Do you now, or may you in the future, require immigration sponsorship for work authorization? Examples of statuses that do "
     "not have permanent work authorization and therefore may require sponsorship in the future include H4-EAD holders, STEM/OPT "
     "holders, DACA recipients, etc.", "Yes"),
    ("Will you now or in the future require \"sponsorship for an immigration-related employment benefit\"? It means: an H-1B, "
     "TN, L-1 or STEM Extension.", "Yes"),
    ("Will you now or in the future require sponsorship to work for the company in the United States? Your answer should be "
     "\"No\" to this question if you are: (1) a U.S. Citizen, or (2) a Lawful Permanent Resident.", None),
    ("I will not require sponsorship now or in the future.", "Yes"),
    ("Would you be willing to provide further information as requested by our immigration counsel to help assess our ability to "
     "accommodate your request for sponsorship?", "Yes"),
    ("3. Did you answer \"No\" to Question 1 (you are not legally authorized to work in the United States) or \"Yes\" to "
     "Question 2 (you will need Snap to sponsor you for a visa)?", None),
    ("Will you now or in the future require sponsorship for employment visa status (e.g. CPT/OPT, TN-1, or H1-B visa status)?",
     "Yes"),
    ("Do you now or will you in the future require sponsorship for a work visa?", "No"),
])
def test_sponsorship_is_read_the_way_it_is_asked(label: str, expected: Optional[str]) -> None:
    assert asked(label) == expected


@pytest.mark.parametrize("label", [
    "If willing to relocate, please list preferred states (2-3 choices).",
    "If yes, which states/country would you open to relocating?",
    "Where would you relocate to?",
    "Please provide more information such as the location(s) where you would be open to relocating, any current plans to "
    "relocate, and if you require relocation assistance.",
    "If previously applied, please provide date(s) and position(s)",
    "If no, have you applied for work authorization in the Country for which you are applying? If yes, what is the status of that "
    "application?",
])
def test_a_box_that_asks_for_places_or_details_never_gets_a_bare_yes(label: str) -> None:
    assert asked(label, [], "textarea") is None


def test_needing_to_relocate_depends_on_where_the_office_is() -> None:
    label = "Would you need to relocate for this role?"
    home = PROFILE.tier1.address.city
    assert asked(label, job=FIGMA.model_copy(update={"location": f"{home}, CA"})) == "No"
    assert asked(label, job=FIGMA.model_copy(update={"location": "Somewhere Else, TX"})) == "Yes"
    assert asked(label, job=FIGMA.model_copy(update={"location": "Remote"})) is None


def test_a_how_did_you_hear_label_that_repeats_its_choices() -> None:  # University of Phoenix, 2026-12-17
    options = ["Current student", "Previous UOPX Employee", "A current UOPX employee referred me", "UOPX Careers page", "Linkedin"]
    a = one(q("How did you hear about us? * Select an option " + " ".join(options), "select", options))
    assert (a.key, a.value) == ("how_did_you_hear", "UOPX Careers page")


def test_a_pay_range_choice_is_never_remembered() -> None:  # Advantive's "f. $80-$90k" was saved for the next list
    from helper.answers import never_remembered
    assert never_remembered("salary", "f. $80-$90k")
    assert not never_remembered("sponsorship", "No")


def test_a_pay_unit_list_gets_the_posting_s_own_unit() -> None:  # PURIS's Paylocity form, 2027-01-01
    """Its internship pays $20 an hour; "Salary Range" was about to get 42000, with "Desired Salary Type" left open."""
    from helper.models import Job

    def planned(text: str, *questions: Any) -> list[Any]:
        profile = PROFILE.model_copy(deep=True)
        profile.tier2.salary_from_posting = True
        job = Job(company="Foodworks", role_title="Intern", description_text=text, source="test", fetched_at="now")
        return [a.value for a in plan_answers(list(questions), ctx(profile=profile, job=job)).answers]

    unit = q("Desired Salary Type", "select", ["--", "Hourly", "Yearly"], required=False, name="type")
    amount = q("Salary Range", required=False, name="low")
    assert planned("Pay Rate/Range: $20.00 hourly", unit, amount) == ["Hourly", "20"]
    assert planned("Pay Rate/Range: $20.00 hourly", amount, unit) == ["20", "Hourly"]  # whichever comes first
    assert planned("The salary range is $90,000 - $110,000 a year.", unit, amount) == ["Yearly", "100000"]
    # a box that names the year keeps the year's figure
    assert planned("Pay Rate/Range: $20.00 hourly", unit, q("Desired annual salary", name="year")) == ["Hourly", "42000"]
    # no pay in the posting: "Negotiable" needs no unit, unless the form insists
    assert planned("Great benefits.", unit, amount) == [None, PROFILE.tier2.salary_expectation.value]
    insists = unit.model_copy(update={"required": True})
    assert planned("Great benefits.", insists, amount) == ["Yearly", PROFILE.tier2.salary_expectation.value]
    assert one(unit).value == "Yearly"  # alone on its page, as before


def test_a_house_number_box_gets_the_number_and_the_street_name_the_rest() -> None:  # BMW's SuccessFactors, 2027-01-01
    profile = PROFILE.model_copy(deep=True)
    profile.tier1.address.street, profile.tier1.address.unit = "1200B Example Ave NE", None
    number, name = q("House Number", name="n"), q("Street Name", name="s")
    both = plan_answers([name, number], ctx(profile=profile)).answers
    assert [(a.key, a.value) for a in both] == [("address_street", "Example Ave NE"), ("address_house_number", "1200B")]
    assert one(name, profile=profile).value == "1200B Example Ave NE"  # no box for the number: it stays
    line = plan_answers([q("Street Address", name="l"), number], ctx(profile=profile)).answers
    assert line[0].value == "1200B Example Ave NE"
    profile.tier1.address.street = "Example Ave NE"
    assert one(number, profile=profile).kind == "unknown"


def test_a_reference_s_boxes_never_get_his_own_details() -> None:  # PURIS's Paylocity form, 2027-01-01
    boxes = [q("Name", name="generic:references.name.0"), q("Email Address", name="generic:references.email.0"),
             q("Phone Number", name="generic:references.phone.1", required=False),
             q("Email", name="generic:candidate[reference][email]")]
    plan = plan_answers(boxes, ctx())
    assert [(a.key, a.kind, a.value) for a in plan.answers] == [(None, "skip", None)] * 4
    assert not plan.open_items()  # nothing for Claude: only Vatsal can name someone
    own = plan_answers([q("Email Address", name="generic:preferences.email"), q("Name", name="generic:info.name")], ctx())
    assert [a.key for a in own.answers] == ["email", "full_name"]


def test_proof_of_identity_and_eligibility_is_a_yes() -> None:  # PURIS, 2027-01-01; Visa, Citi, The Clearing House
    yes_no = ["Yes", "No"]
    for label in ("Will you be able to provide proof of your identity and employment eligibility if you are hired?",
                  "Can you provide verification of your identity upon hire?",
                  "Can you provide proof of authorization to work in the U.S.?",
                  "Can you submit proof of legal authorization and identity to work in the U.S.?",
                  "Can you, within the time period prescribed by law, submit verification of both your identity and "
                  "authorization to work in the country or jurisdiction where the position is located?"):
        a = one(q(label, "radio", yes_no))
        assert (a.key, a.value) == ("work_authorization", "Yes"), label
    for label in ("Can you provide proof of unrestricted work authorization?",
                  "Can you provide proof of your permanent work authorization in the United States?",
                  "Can you provide proof of U.S. citizenship?",
                  "Can you provide documentation of your work experience?"):
        assert one(q(label, "radio", yes_no)).value != "Yes", label
