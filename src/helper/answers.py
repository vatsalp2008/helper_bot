"""Answers for an application form (spec 10.3 and 10.4).

Each question is matched to a profile value with a confidence:
- at or above match_auto_threshold the value is filled automatically;
- between match_ask_threshold and match_auto_threshold Vatsal confirms it first;
- a free-text question gets an approved answer from data/answers.yaml, or a draft from Claude that Vatsal approves;
- any other required question pauses the run (rule 9). Optional questions nobody can answer stay blank.
A GPA question is never filled (rule 3): required ones pause the run.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Literal, Optional

from pydantic import Field

from .companies import contains_word, same_company
from .dates import parse_month_year
from .models import AnswersFile, Config, FormQuestion, Job, Profile, StrictModel

Kind = Literal["auto", "confirm", "free_text", "unknown", "file", "skip"]


class PlannedAnswer(StrictModel):
    field: str
    label: str
    type: str
    required: bool
    options: list[str] = Field(default_factory=list)
    section: str = "questions"
    key: Optional[str] = None  # the profile value it maps to
    kind: Kind
    value: Optional[str] = None  # text to type, or the option to choose
    confidence: float = 0.0
    source: str = ""
    note: Optional[str] = None  # why it needs a person
    max_length: Optional[int] = None
    description: Optional[str] = None
    status: Literal["ready", "needs_review", "approved"] = "ready"
    searchable: bool = False  # FormQuestion.searchable: the options are what the box showed before typing
    # words the picked suggestion must also show: his city and ZIP for an address search, whose list holds the same
    # street in every state (Vatsal, 2026-12-02: on Oracle, pick the one in his own city and ZIP)
    match_hint: Optional[str] = None


class AnswerPlan(StrictModel):
    answers: list[PlannedAnswer]

    def open_items(self) -> list[PlannedAnswer]:
        """Answers Claude or Vatsal still have to provide or confirm."""
        return [a for a in self.answers if a.kind in ("free_text", "confirm") or (a.kind == "unknown" and a.required)]

    def needs_review(self) -> list[PlannedAnswer]:
        return [a for a in self.answers if a.status == "needs_review"]

    def get(self, field_name: str) -> Optional[PlannedAnswer]:
        return next((a for a in self.answers if a.field == field_name), None)


# --------------------------------------------------------------------------- option matching

_STOP = {"a", "an", "the", "i", "am", "to", "of", "or", "and", "my", "as", "be", "in", "for", "with", "is", "are", "you",
         "your", "this", "that", "have", "has", "had", "do", "does"}
DECLINE = ["decline", "prefer not", "don't wish", "do not wish", "not wish", "not to answer", "do not want to answer",
           "don't want to answer", "rather not", "choose not", "not to disclose", "not specified"]


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9+#]+", " ", text.lower().replace("’", "'").replace("'", "")).split())


def _tokens(text: str) -> set[str]:
    return set(_norm(text).split()) - _STOP


def _negative(text: str) -> bool:
    return bool(re.match(r"\s*(?:no\b|not\b|i am not\b|i'm not\b|i do not\b|i don't\b)", text, re.I))


_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")


def _other_year(value: str, option: str) -> bool:
    """Both name a year, and not the same one."""
    years = set(_YEAR_RE.findall(value))
    return bool(years) and bool(set(_YEAR_RE.findall(option))) and not years & set(_YEAR_RE.findall(option))


def match_option(value: str, options: list[str], aliases: tuple[str, ...] | list[str] = ()) -> tuple[Optional[str], float]:
    """The option that says the same as `value`, with a score from 0 to 1."""
    if not value or not options:
        return None, 0.0
    v = _norm(value)
    best, best_score = None, 0.0
    for option in options:
        n = _norm(option)
        if not n:
            continue
        if n == v:
            return option, 1.0
        if _other_year(value, option):  # "May 2027" is never "Spring 2028"
            continue
        if v and (n.startswith(v + " ") or v.startswith(n + " ")):
            score = 0.95
        else:
            tv, to = _tokens(value), _tokens(option)
            score = len(tv & to) / len(tv | to) if tv and to else 0.0
            if tv and tv <= to:
                score = max(score, 0.85)
            if _negative(value) != _negative(option):
                score *= 0.5
            # an alias ("Asian") counts, but a closer match ("South Asian" for "Asian (South Asian)") still wins
            if aliases and any(_norm(a) and (_norm(a) == n or re.search(rf"\b{re.escape(_norm(a))}\b", n))
                               for a in aliases):
                # an option that starts with an alias counts like one that starts with the value itself ("Never
                # been a contractor or an employee" for the past-employer rule's "never", Lucid, 2026-11-19)
                # "I have never been employed by Rubrik ..." starts with "never been employed" once its "I have" is
                # set aside (Rubrik, 2026-11-24)
                bare = re.sub(r"^i (?:have |am |was |ve )?", "", n)
                # an alias that is the whole option ("Not Applicable", Elevance, 2026-12-03) counts at least as much
                prefix = any(_norm(a) and (n == _norm(a) or n.startswith(_norm(a) + " ") or
                                           bare.startswith(_norm(a) + " ")) for a in aliases)
                score = max(score, (0.95 if prefix else 0.9) + (0.02 if tv and tv <= to else 0.0))
        if score > best_score or (score == best_score and best is not None and len(option) < len(best)):
            best, best_score = option, score  # on a tie the closer (shorter) option wins
    return best, round(best_score, 3)


# --------------------------------------------------------------------------- what a question asks

# a Yes/No question that asks whether he has, or will share, a LinkedIn, GitHub or website of his own
_HAS_A_LINK_RE = re.compile(r"(?i)\b(?:do|have|would|will|can) you\b[^.?!]{0,40}?\b(?:have|own|maintain|keep|includ\w*|"
                            r"shar\w*|provid\w*|submit\w*|attach\w*)\b[^.?!]{0,60}?"
                            r"\b(?:linked ?in|git ?hub|portfolio|web ?site|site|blog)\b")

# (key, pattern, confidence that the label means this). First match wins, so order matters.
# a label naming one part of an address ("Permanent Address City") asks for that part, not the whole address
_ADDRESS_PART = r"(?!\s*(line\b|\d|country\b|state\b|province\b|city\b|town\b|county\b|zip(?:code)?\b|postal\b))"
# a choice in a list of places that isn't a place: a refusal ("Not willing to relocate", "None of these") or a write-in
_NOT_A_PLACE = re.compile(r"(?i)^\W*(no|none|n/?a|other)\b|\bnot (willing|open|interested|able)\b|\bunwilling\b"
                          r"|\bunable\b|\bprefer not\b|\b(do|would|will) not\b|\b(don|won)'?t\b")

LABEL_RULES: list[tuple[str, str, float]] = [
    ("gpa", r"\bgpa\b|grade point|\bG\.\s?P\.\s?A\b", 1.0),  # "What is your current G.P.A.?" (Motorola, 2026-12-03)
    # "How many software engineering or AI projects ... (personal, academic, or internship based)?" counts projects
    # (Direct Supply, 2026-11-16), so it comes before the internship count
    ("project_count", r"\bhow many\b.{0,80}\bprojects?\b|\bnumber of\b.{0,60}\bprojects?\b", 0.9),
    ("internship_count", r"\bhow many\b.{0,100}\binternships?\b|\bnumber of\b.{0,60}\binternships?\b", 0.9),
    ("ai_consent", r"\bhiredscore\b|\bAI[- ]assisted\b.{0,25}?\b(recruit|tool|screen)|\binvolving AI\b|"
                   # "Use of AI for Future AI Matching (Optional)" (Merck, 2026-11-24)
                   r"\buse of (AI|artificial intelligence)\b.{0,40}\bmatch\w*\b|\bAI (matching|screening)\b|"
                   r"\b(consent|opt[- ]?in|agree)\b.{0,80}\b(AI|artificial intelligence)\b|"
                   r"\b(AI|artificial intelligence)\b.{0,80}\b(consent|opt[- ]?in)\b|"
                   # "Company may use an artificial intelligence (AI) tool to support parts of the hiring process...
                   # Optionally you may opt-out" with Opt-In / Opt-Out (Neurocrine, 2026-12-23)
                   r"\b(AI|artificial intelligence)\b.{0,30}\btools?\b.{0,60}\bhiring process\b.{0,200}\bopt[- ]?out\b|"
                   # "Do you permit Labcorp to process your data using Artificial Intelligence (AI) tools to evaluate
                   # you...?" (Labcorp, 2026-11-17: always Yes)
                   r"\b(permit|allow)\b.{0,100}\b(AI|artificial intelligence)\b|"
                   r"\bprocess\w* (your|my) (personal )?(data|information)\b.{0,80}\b(AI|artificial intelligence)\b",
     0.9),
    # "I, hereby declare that all the information contained in this form will be true to the best of my knowledge..."
    # (Siemens' Avature, 2026-12-20): a declaration box he ticks with every application, like the acknowledgments
    ("terms_consent", r"\bhereby (declare|certify)\b.{0,80}\binformation\b.{0,80}\b(true|accurate|correct)\b", 0.9),
    # "I agree to isolved Talent Acquisition's Privacy Policy." (BE&K's ApplicantPro, 2026-12-23): no "the"
    ("terms_consent", r"^\W*I\s+agree\s+to\s+[^.]{0,60}\b(privacy (policy|notice|statement)|terms of (use|service))\W*$", 0.9),
    # "(Required) Allow us to process your personal information." (Pinpoint's consent box: Wolverine, 2027-01-01)
    ("terms_consent", r"\b(allow|permit|authori[sz]e)\b.{0,40}\bto (process|store|use|hold)\b.{0,40}\bpersonal (information|"
                      r"data|details)\b", 0.9),
    # "Do you agree to these terms?" (SPX's SuccessFactors acknowledgment, 2026-12-26)
    ("terms_consent", r"\b(read and accept|accept the|acknowledge (the|that)|agree to (the|these|this|our))\b.{0,100}\b(privacy|terms|notice|"
                      r"policy|conditions)\b|\b(privacy|data protection) (notice|policy)\b.{0,60}\b(accept|acknowledge|"
                      r"agree|consent)\b|\bconfirm\b.{0,40}\b(read|agree)\b.{0,60}\b(privacy|notice|nda|"
                      r"non-?disclosure|terms|policy)\b"  # Shopify: "confirm you've read our applicant privacy notice"
                      # Honeywell Aerospace's Oracle box, 2026-11-20: "I have read the Important Privacy Information"
                      r"|\bI have read\b.{0,60}\b(privacy|terms|notice|policy|disclaimer)\b"
                      # Illumio's Ashby form, 2026-11-28: "Arbitration Acknowledgment:" and "GDPR Acknowledgement",
                      # each with the one choice "I Acknowledge/Accept this Statement". Vatsal: helper ticks these
                      # acknowledgments itself, arbitration included ("u dont need me to do that")
                      r"|\b(arbitration|gdpr|privacy)\b.{0,40}\b(acknowledg\w*|agreement)\b"
                      # "Accept Terms of Service", with no "the" (isolvedhire's wording, 2026-12-23)
                      r"|\baccept\w*\s+(our\s+)?terms\s+(of\s+(service|use)|and\s+conditions)\b"
                      r"|\b(acknowledge|accept|agree to)\b.{0,60}\barbitration\b"
                      # a label that is only the notice's name, its one choice "I acknowledge receipt of the Applicant
                      # Privacy Notice." (Smartsheet, 2026-12-07)
                      r"|^\W*(job )?(applicant|candidate|recruitment) privacy (notice|policy|statement)\W*$"
                      # University of Phoenix's Avature (2026-12-17): an at-will acknowledgment ("I understand that if
                      # an employment relationship is established I have the right to terminate my employment at any
                      # time ... University of Phoenix retains the same right") got his school; and the bare "I
                      # consent" and "I acknowledge" boxes under the contact consent and the Arbitration Policy were
                      # left to him (key_for ticks a bare one only when it's required)
                      r"|\bI understand\b.{0,100}\bemployment\b.{0,160}\b(terminate|at[- ]will)\b"
                      r"|\bat[- ]will\b.{0,80}\b(employment|employee|basis)\b"
                      r"|^\W*I (acknowledge|consent|agree|accept)\W*$", 0.9),
    # Vatsal, 2026-12-01: "for questions like this the answer stays no". The follow-up box under such a question ("If
    # yes, please list the institution name and level of the individual. Enter N/A if not applicable.") got the
    # school, Northeastern University, from the school rule (State Street)
    # the boxes under "do you have a relative here / did you work here": "What is your relationship with the known
    # family member?", "Please provide WM Employee Name and Location", "Hire Date with Waste Management" (WM, 2026-12-01)
    # "have or be willing to obtain a REAL ID, or TSA approved alternative" (WM, 2026-12-01): No, Vatsal's word
    ("real_id", r"\breal\W?id\b", 0.95),
    ("followup_na", r"\bif referred\b.{0,60}\b(name|referr\w*)\b"
                    # 'If "Employee Referral" was selected ... please type the full name of the referring employee. If
                    # not, please type in "N/A".' got his how-did-you-hear answer, "Career site" (iCapital, 2026-12-23)
                    r"|^\W*if\W+(an\s+)?(employee\s+)?referral\W*\s+(was|is|has been)\s+(selected|chosen|checked|picked)\b"
                    r"|\bname of the referr(ing|er)\b"
                    r"|\brelationship (with|to) (the|this|your) (known )?(family member|relative|employee)\b"
                    # "please provide the employee's first and last name" under "Were you referred by an internal
                    # Xometry employee?" got his own name (2026-12-04)
                    r"|\bprovide\b.{0,30}\bemployee'?s? ((first|full|legal)\s*((&|and|/)\s*last\s*)?)?names?\b"
                    # "If you selected Employee Referral, Student Organization, University fair or networking event,
                    # or Other, please specify below" under "How did you hear about this job?", answered Tanium
                    # Website, got his school (Tanium, 2026-12-04)
                    r"|^\W*if you (selected|chose|picked)\b[^?]{0,80}\breferral\b"
                    # "If you were referred by a current Built employee please list their first and last name." got
                    # his last name (Built, 2026-12-07)
                    r"|^\W*if you were referred\b.{0,80}\b(list|provide|enter|share|give)\b.{0,20}"
                    r"\b(their|the (employee|person|referrer)'?s?)\b.{0,30}\bnames?\b"
                    r"|^\W*(hire|end|termination|separation|rehire) date (with|at)\b", 0.9),
    ("if_yes_na", r"^\W*if (yes|so|you answered\W+yes)\b(?=.*\b(n/?a|not applicable)\b)"
                  r"(?=.*\b(individual|relationship|relative|official|institution|person|family)\b)"
                  # 'If you answered "Yes" and are a former LM employee: Enter the LM Person/Employee ID ... If you
                  # answered "No", enter N/A.' got his email from "LM email address" (Lockheed Martin, 2026-12-22);
                  # past employers are all in the master list, so the question above it is No
                  r"|^\W*if you answered\W+yes\W+and (are|were) a (former|previous|past)\b.{0,40}\b(employee|"
                  r"contractor)\b(?=.*\bif you answered\W+no\W+(please )?(enter|type|write|put)\s+n/?a\b)"
                  # "Please list the details of your request. If no disability or religious accommodation is
                  # required, please type N/A." got "No disability" from the EEO rule (Lockheed Martin, 2026-12-22)
                  r"|\bdetails of your (accommodation )?request\b.{0,40}\bif no\b.{0,60}\baccommodation\b.{0,40}"
                  r"\b(required|needed)\b.{0,20}\b(enter|type|write|put)\s+n/?a\b", 0.9),
    # "Do you or any member(s) of your Immediate Family have a Direct Interest in any business that Competes with or is
    # a Supplier or customer of Insulet?" (2026-12-02): No, like his other conflict-of-interest answers
    ("conflict_interest", r"\b(direct|financial|economic|ownership|material)\s+interests?\b.{0,80}\b(compet\w*|"
                          r"suppliers?|vendors?|customers?|clients?)\b"
                          # Arch, 2026-12-02 (all No, like his other conflict-of-interest answers): "...have any
                          # contracts or relationships with any of Arch's suppliers/vendors or customers?", "Do you serve
                          # on the board of directors...?", "If you are offered a role with Arch, do you plan to be
                          # employed, in any capacity, elsewhere?", "Do you have any current or known future involvement
                          # in any civil legal proceedings/disputes with any of Arch's businesses, customers...?"
                          r"|\b(do|does|have|has)\b.{0,60}\b(contracts?|relationships?)\b.{0,40}\b(suppliers?|vendors?|"
                          r"customers?|clients?|competitors?)\b"
                          r"|\b(do|are) you\b.{0,40}\b(serve|sit|member)\b.{0,30}\bboard\b"
                          # (not "Do you plan to work elsewhere or attend school and work here as well?")
                          r"|\b(do|will) you\b(?!.*\b(school|class(es)?|stud(y|ies))\b).{0,40}\b(plan|intend)\b.{0,30}"
                          r"\b(employed|work)\b.{0,40}\belsewhere\b"
                          r"|\b(involve\w*|party to)\b.{0,40}\b(legal proceedings?|lawsuits?|litigation|disputes?)\b", 0.9),
    # "Are you capable of performing the essential functions of the job for which you are applying with or without
    # reasonable accommodation?" (Arch, 2026-12-02): yes
    ("essential_functions", r"\b(able|capable|can you)\b.{0,30}\bperform\w*\b.{0,30}\bessential functions\b", 0.9),
    # "I attest that the information I have provided on my application is accurate and complete..." Yes/No (Arch,
    # 2026-12-02): an acknowledgment he gives (Vatsal, 2026-11-28). Only a choice or a tick box (key_for), never a
    # box for his typed name
    ("attestation", r"\bI (hereby )?(attest|certify|affirm)\b.{0,160}\b(accurate|true|complete|correct)\b", 0.9),
    # Cigna (2026-12-07) lists who counts before naming the office: "Do you have a close friend or relative (spouse,
    # domestic partner, adult living in the same household, sibling, ...) who is a government official?"
    ("relatives_officials", r"\b(relatives?|family members?|immediate family|related to|close (personal )?(relationship|"
                            r"associate))\b.{0,200}\b(public officials?|government officials?|politically exposed|"
                            r"senior (level|commercial) (persons?|figures?)|senior executives?|c-?suite|"
                            r"chief executive officer|"
                            # "Are any of your immediate family members practicing health care professionals that may
                            # use or purchase Heartflow products?" (2026-12-07)
                            r"health ?care (professionals?|providers?|practitioners?)|physicians?|clinicians?)\b"
                            r"|\bpolitically exposed persons?\b", 0.95),
    # "Do you have any relatives (including by marriage) or persons with whom you have a close familial or household
    # relationship (such as a roommate, fiancée, common law spouse, or domestic partner) currently working for Raymond
    # James...?" puts 190 characters between them (TriState Capital, 2026-12-02)
    ("relatives_at_company", r"\b(relatives?|family members?|immediate family|related to|close personal relationship)\b"
                             r".{0,220}\b(employ\w*|work\w*|board|trustee)\b", 0.95),
    # Little Caesars, 2026-11-17. Staples (2026-12-02) wrote them apart: "an Agreement with a current/previous employer
    # containing a provision relating to confidentiality of information, non competition, or non solicitation"
    ("employment_restrictions", r"\bnon[\s-]?compet(e|ition)\b|\bemployment restrictions?\b|\brestrictive covenants?\b|"
                                r"\bnon[\s-]?solicit|\bcovenant not to compete\b", 0.9),
    # GE Vernova, 2026-11-24: "do you consent to GE Vernova retaining your Candidate profile* to assess your
    # suitability for roles for which you may not have applied, and to contact you by email" went to the email rule
    ("keep_for_other_roles", r"\bretain\w*\b.{0,80}\b(future|other|alternative)\b.{0,40}\b(roles?|opportunit\w*|"
                             r"positions?|openings?)\b|\btalent (pool|community)\b"
                             r"|\b(roles?|positions?|jobs?|opportunit\w*) (for which|that) you (may |might )?(have )?"
                             r"(not|never)( yet)?( have)? applied\b"
                             # "use of your stored profile and application to match you against other relevant Trimble
                             # job opportunities" (Trimble, 2026-12-01)
                             r"|\b(match|consider)\w*\b.{0,30}\b(against|for)\b.{0,30}\b(other|future)\b.{0,40}"
                             r"\b(roles?|positions?|opportunit\w*|openings?)\b", 0.9),
    ("transcript", r"\btranscripts?\b|\bacademic record\b", 0.95),
    # "Message to the founders (Work at a Startup)": a YC or Wellfound run's note (Vatsal, 2026-12-29)
    ("hiring_manager_note", r"\b(note|message)\b.{0,25}\b(hiring manager|recruiter|hiring team|founders?)\b", 0.9),
    ("cover_letter", r"\bcover letter\b", 0.95),
    # "Enter your name (required) and the name of your agency (if applicable) or N/A." (State Street, 2026-12-01 and
    # 12-07: it went to Claude both times): his name, and N/A for the agency, since he applies himself
    ("name_and_agency", r"\b(enter|provide|type|list) (your|my) (full |legal )?name\b.{0,60}\bagency\b.{0,60}"
                        r"\bn/?a\b", 0.9),
    # "...I certify that the foregoing answers are true and correct... Signature and Date" (Marvell's export
    # certification, 2026-12-08: went to Claude twice): his typed name and today's date in one box
    ("signature_and_date", r"\bsignature\s*(and|&|/)\s*date\W*$", 0.9),
    # "By typing my name below, I confirm that the facts ... in my resume ... are true" is a signature box, not the
    # resume upload (GoFundMe, 2026-12-01: planned as the resume PDF)
    # "Electronic Signature : Please sign with your full name (first name and last name or surname)" (Westinghouse on
    # SuccessFactors, 2026-12-09: planned as the first name alone)
    ("full_name", r"\bby typing (my|your) (full |legal )?name\b|\b(type|enter) (my|your) (full |legal )?name\b.{0,60}"
                  r"\b(sign|signature|confirm|acknowledg|attest|certif)"
                  r"|\bsign (with |using )?(my|your) (full |legal )?name\b", 0.9),
    ("resume", r"\bresume\b|\bcv\b|^\W*upload (a |your )?files?\b(?!.*\b(additional|other|supporting)\b)", 0.95),
    # ^ Workday's resume box can say only "Upload a file (5MB max)" (ASML, 2026-11-16)
    # "Chosen Name" (MongoDB on Greenhouse, 2026-11-19) asks the same thing
    ("preferred_first_name", r"\b(preferred|chosen) (first )?name\b|\bnickname\b", 0.95),
    # "First & Last Name" (Strava on Ashby, 2026-11-25) is the whole name, not the last name
    ("full_name", r"\bfirst\s*(&|and|\+|/)\s*last\s+names?\b", 0.95),
    # a box for the signature itself: "Typed Signature" under "By typing my name below, I declare..." (Hyundai on
    # SuccessFactors, 2026-12-03)
    # "Electronic Signature (type your name):" (Armstrong on SuccessFactors, 2026-12-07)
    # a bare "Signature" box (OpenBots on Paycor, 2026-12-26: went to Claude)
    ("full_name", r"^\W*((typed|electronic|digital|e-?)\s*)?signature\W*(\((please )?(type|enter) your (full |legal )?name\)\W*)?$",
     0.9),
    ("first_name", r"\bfirst name\b|\bgiven name\b", 0.95),
    ("last_name", r"\blast name\b|\bsurname\b|\bfamily name\b", 0.95),
    # "What is your Legal Name?" (Rubrik, 2026-11-24)
    ("full_name", r"\bfull (legal )?name\b|^\s*(legal )?name\s*\??\s*$"
                  r"|^\s*(what is |please (enter|provide) )?your (full |legal |full legal )?name\s*\??\s*$", 0.9),
    # "Would you like to receive communications via SMS and/or WhatsApp ... we will only communicate with you via email"
    # (Lucid, 2026-11-19) is a consent choice, not the email box: it was matched against the email address
    ("sms_consent", r"\b(receive|send|opt[- ]?in|consent|agree)\b.{0,80}\b(sms|whatsapp|text messag\w*)\b"
                    r"|\b(sms|whatsapp|text messag\w*)\b.{0,80}\b(receive|opt[- ]?in|consent|agree|communications?|updates)\b",
     0.9),
    ("email", r"\be-?mail\b", 0.95),
    # a phone's extension, not "F-1 STEM OPT extension" in a sponsorship question (Bank of America, 2026-11-25)
    ("phone_extension", r"\b(phone|telephone|tel)\.?\s+extension\b|^\W*extension\W*$|^\s*ext\.?\s*$", 0.9),
    ("phone_type", r"\bphone (device )?type\b|\bdevice type\b|\btype of phone\b", 0.9),
    ("phone_country_code", r"\bcountry (phone )?code\b|\bdialing code\b", 0.9),
    # not "T-Mobile" (2026-11-16), and not a question that only mentions one: Voya's "Do you have the capability to
    # successfully Work From Home if required (i.e. internet access, dedicated phone line, ...)" got the number
    # (2026-11-30)
    # SuccessFactors' "Home telephone" and "Day time telephone" (Yazaki, 2026-12-26)
    ("phone", r"^(?!\s*(do|are|can|will|have|would)\b)(?!.*\bwork from home\b).*(\b(tele)?phone\b|(?<!t-)\bmobile\b"
              r"|\bcell(?: ?phone)?\b)", 0.9),  # "Cellphone:" as one word (Fiery, 2026-12-31)
    ("linkedin_url", r"\blinked ?in\b", 0.95),
    ("github_url", r"\bgit ?hub\b", 0.95),
    # a fund's "portfolio companies" and "portfolio management" aren't his portfolio
    ("portfolio_url", r"\bportfolio\b(?!\s+(?:compan|manag|analy|theor|optimi[sz]|construct|risk|monitor|invest|strateg))"
                      r"|\bpersonal (web)?site\b|\bwebsite\b|\bweb ?site\b|\bblog\b", 0.88),
    # "Are you eligible to work in the US without restrictions?" (adidas, 2027-01-01) and "Are you legally authorized to
    # work in the United States without restrictions?" (Sharp, 2026-12-29) got the plain authorization Yes: a visa's right
    # to work has limits. Before the sponsorship wordings: "without restriction or sponsorship" is the same question
    ("permanent_work", r"\b(authori[sz]\w+|eligib\w+|permitted|entitled|right)\b.{0,25}?\bto (legally |lawfully )?work\b"
                       r"(?!.{0,60}\b(shifts?|hours|overtime|weekends?|schedules?)\b).{0,90}?\bwithout (any |other )?"
                       r"((legal|visa|immigration|time|employer) )?restrictions?\b"
                       # "Do you currently possess unrestricted lawful authorization to work in the U.S.? (If you begin
                       # employment, you will be required to provide proof of your ... eligibility to work ...)" (Freddie
                       # Mac, 2026-12-14: Yes, by the proof wording below). "...unrestricted work authorization ..., or
                       # would you require sponsorship?" (Lifetime, 2026-12-30) is an either-or question, for Claude
                       r"|\bunrestricted (legal |lawful )?(right|authori[sz]ation|permission|eligibility) to (legally )?work\b"
                       r"|\bunrestricted (work|employment) authori[sz]ation\b(?!.{0,80}\bor (would|do|will) you\b)"
                       # "authorized to work permanently in the U.S. without a sponsor visa" (The Clearing House), "...for an
                       # unlimited time without sponsorship" (EXL), "...on a full-time unlimited basis" (Teradyne), "...on a
                       # fulltime and indefinite basis" (Analog Devices), "Candidates must be permanently authorized to
                       # work": all got the plain authorization Yes (found 2027-01-01)
                       r"|\b(authori[sz]\w+|eligib\w+|permitted|entitled|allowed|right)\b[^?]{0,40}?\bwork\b[^?]{0,80}?"
                       r"\b(permanently|indefinitely|for an? (unlimited|indefinite) (time|period|duration|amount of time)"
                       r"|(unlimited|indefinite|permanent) basis)\b"
                       r"|\bpermanently (legally |lawfully )?(authori[sz]ed|eligible|permitted|allowed) to (legally |lawfully )?"
                       r"work\b", 0.95),
    # "authorized to work without sponsorship?" asks about authorization (Yes); any other mention of sponsorship asks
    # whether you need it (No), even when it also says "work authorization" (Fanatics, 2026-11-15)
    ("work_authorization", r"\b((authori[sz]ed|eligible|permitted) to work|legally work|work legally|legal(ly)? "
                           r"(able|allowed|authori[sz]ed) to work)\b.{0,80}\bwithout\b.{0,40}\bsponsor"
                           # "Can you work in the U.S. without sponsorship?" got the sponsorship rule's No (2027-01-01)
                           # and so did "Are you authorized (or eligible) to work lawfully ..., without requiring sponsorship"
                           # and "May you work in the United States without sponsorship?" (Broadcastwell, 2027-01-02)
                           r"|\b(able to|can you|could you|may you|legal for you to|right to|ability to|allowed to|"
                           r"authori[sz]ation to|"
                           r"(authori[sz]ed|eligible) \(or (eligible|authori[sz]ed)\) to)\b.{0,40}"
                           r"\bwork\b.{0,80}\bwithout\b.{0,40}\bsponsor"
                           # "If hired, can you produce proof that you are eligible to work in the U.S.? (Ally will not
                           # seek to sponsor you...)" got the sponsorship rule's No (Ally, 2026-12-07)
                           r"|\b(produce|provide|show|present|submit)\b.{0,30}\b(proof|documentation|documents|evidence)\b"
                           r".{0,60}\b(eligib\w*|authori[sz]ed|right) to work\b"
                           # "Will you be able to provide proof of your identity and employment eligibility if you are
                           # hired?" stayed empty (PURIS, 2027-01-01), and Visa's, Citi's and The Clearing House's came
                           # to Claude, each answered Yes
                           # (a permanent or unrestricted right is another question, and his answer to it is No)
                           r"|\b(can|could|will|would|are) you\b(?!.{0,200}\b(permanent\w*|unrestricted|indefinite\w*|"
                           r"unlimited|without restrictions?|citizen\w*)\b)"
                           r"[^?]{0,70}\b(produce|provide|show|present|submit|furnish)\b"
                           r"[^?]{0,30}\b(proof|documentation|documents|evidence|verification)\b[^?]{0,40}\b(identity"
                           r"|(employment|work) (eligibility|authori[sz]ation)|authori[sz]ation (and identity )?to work)\b"
                           # "Do you currently have legal authorization to work for any employer in the United States?
                           # (For example ... Employer Sponsored Visa Holder, EAD Card Holder)" got the sponsorship rule's
                           # No (Bristol Myers Squibb, 2026-12-07); he approved "authorized to work for any employer"
                           # "Do you have lawful authorization to work in the U.S.?" (National Life, 2026-12-08)
                           r"|^\W*do you (currently )?have (a )?(valid )?(legal |lawful )?(authori[sz]ation|right) to work\b"
                           r"(?!.{0,80}\bwithout\b)", 0.95),
    # "What is your current visa status? Choose Not Applicable if you do not require sponsorship." (Boston Scientific)
    # and "...indicate the type of visa you currently hold. If you do not require a visa please put NA." (BorgWarner)
    ("visa_status", r"\bwhat is your (current )?visa (status|type)\b|\b(indicate|state|list) (the |your )?(type of visa|"
                    r"visa type)\b|\btype of visa (you|do you)\b|^\W*(current )?visa (status|type)\W*$", 0.95),
    # "Do you have legal authority to work permanently in the United States?" (Great American): a citizen or permanent
    # resident's right, which his profile says he doesn't have
    ("permanent_work", r"\bwork permanently\b|\bpermanent(ly)? (authori[sz]ation|right) to work\b|\bpermanent work "
                       r"authori[sz]ation\b"
                       # "Do you currently have unrestricted employment authorization that will allow you to work with
                       # any employer in the United States for an unlimited duration?" (Motorola Solutions' IRCA
                       # question, 2026-12-03): CPT/OPT is limited to one employer and a set time
                       r"|\bunrestricted (employment|work) authori[sz]ation\b.{0,120}\b(unlimited|indefinite) (duration|period"
                       r"|time)\b"
                       # "Do you have the unrestricted right to work in the country...? (You must answer "No" if you are
                       # on any visa ...)" (Salesforce, 2026-12-09) and "submit verification of your unrestricted legal
                       # right to work" (AAA, 2026-12-09) got the work-authorization Yes; a visa's right has limits
                       r"|\bunrestricted (legal )?right to work\b", 0.95),
    ("sponsorship", r"\bsponsor", 0.95),
    # "Will you now or in the future require Vertiv to help you obtain an employment visa?" (Vertiv on Oracle, 2026-11-19)
    ("sponsorship", r"\brequire\b.{0,40}\bhelp you (obtain|get|secure)\b.{0,30}\b(employment|work) visa\b", 0.95),
    # "Will you now, or in the future require SDI Presence to file a petition or application for employment-based visa
    # status on your behalf...?" (SDI Presence, 2026-12-16: it came to Claude)
    ("sponsorship", r"\b(file|submit)\b.{0,20}\bpetition\b.{0,60}\bvisa\b", 0.95),
    # "Will you require Immigration Support to maintain work authorization" got the authorization Yes (Cadence, 2026-11-19)
    ("sponsorship", r"\b(require|need)\b.{0,40}\b(immigration|visa)[- ](related )?(support|assistance|help)\b", 0.95),
    # "Are you currently on OPT ... or STEM OPT ... under an F-1 student Visa?" (JB Harris, 2026-12-30) asks whether he
    # works on OPT now, not whether he's a student: No, since he's enrolled and not employed (Vatsal, 2026-12-02). A
    # question that also asks about applying for CPT or OPT later still goes to f1_student
    ("currently_on_opt", r"^(?!.*\b(will|apply\w*|plan\w*|future|cpt|curricular|eligib\w*)\b).*\b(currently|now|presently)"
                         r"\s+(on|using|working on)\s+(an?\s+)?(stem\s+)?opt\b", 0.95),
    # "Are you an F1 student who has or will be applying for CPT, OPT, or STEM OPT?" (Boston Scientific, 2026-11-17):
    # the profile's f1_student answer. After the sponsorship rule, so a sponsorship question naming F-1 stays there.
    ("f1_student", r"\bF-?1\b.{0,12}\b(student|visa|status)\b|\bon an? F-?1\b"
                   # "Are you currently on a Student Visa?" (Blue Cross Blue Shield of Massachusetts, 2026-12-03)
                   r"|\b(on|hold|have) an? student visa\b", 0.95),
    # its follow-up, "Please specify the type of Visa.": F-1 when the profile says he's an F-1 student
    # Siemens's "Indicate your Visa Status" lists the visa types, F-1 among them (2026-12-25)
    ("visa_type", r"^\W*(please\s+)?(specify|state|list|enter|indicate|provide)\b.{0,20}\b(type of visa|visa type|visa status)\b"
                  r"|^\W*(type of visa|visa type)\W*$", 0.9),
    # "Are you a citizen of any of the following countries: Group D (Armenia, ...)" (Analog Devices, 2026-11-16):
    # checked against the profile's citizenship, not the U.S.-citizen answer
    ("citizen_of_listed", r"\bcitizen (of|in) (any|one) (one )?of (these|the following|the listed)\b.{0,20}\bcountr", 0.95),
    # "Is the most recent country from which you hold or have been granted citizenship in Cuba, Iran, North Korea, or
    # Syria?" (Nasdaq, 2026-11-24): the same check, not the country-name answer
    ("citizen_of_listed", r"\bcitizenships?\b[^?]{0,60}\b(in|of|from)\s+(cuba|iran|north korea|syria)\b", 0.95),
    # "To perform this role, an export license would be required for a citizen or national of a Group E country ...
    # (currently Cuba, Iran, North Korea, or Syria) ... If you would require an export license, please do not proceed"
    # with "Do not proceed with application" / "Proceed with application" (RTX, 2026-12-08) got the U.S.-citizen No
    ("export_license_listed", r"\bexport licen[cs]e\b.{0,120}\b(citizen|national)s?\b.{0,160}"
                              r"\b(group e|cuba|iran|north korea|syria)\b", 0.95),
    # "Do you currently hold permanent resident alien status (or similar designation) inside of Cuba, Iran, North
    # Korea, or Syria?" (Nasdaq): not the U.S.-status answer; the profile doesn't record residency elsewhere
    ("listed_residency", r"\bpermanent resident\w*\b[^?]{0,60}\b(in|inside( of)?|of)\s+(cuba|iran|north korea|syria)\b",
     0.95),
    # "Please select all countries in which you currently hold citizenship or have an active permanent resident
    # status" (Marvell, 2026-11-18): a country list, not the U.S.-status question below
    # "Please specify dual citizenship if applicable" (Vertiv on Oracle, 2026-11-19): N/A with one citizenship
    # "Do you hold citizenship(s) with country(ies) other than the US?" (Draper, 2026-11-20): from the profile
    ("other_citizenship", r"\bcitizenships?\b.{0,60}\b(other than|besides|apart from|outside( of)?)\s+(the\s+)?"
                          r"(U\.?\s?S\.?A?\b\.?|United States)", 0.95),
    # "Check all of the following statements that apply to you:" with government, military, relatives-in-office and
    # advisor statements and "No statements apply to me" (Honeywell, 2026-11-20): none of them is his
    # a list of statements, never "How did you hear about us? (select all that apply)"
    ("none_apply", r"\b(check|select|mark) all (of )?the following\b[^?]{0,40}\bapply\b|\bstatements? (that|which) appl(y|ies)\b", 0.9),
    ("dual_citizenship", r"\b(dual|second|other|additional) (citizenship|nationality)\b", 0.9),
    # "List those country(ies):" under "Do you hold citizenship(s) with country(ies) other than the US?" (Draper,
    # 2026-11-25): the profile's citizenship
    ("citizenship_country", r"^\W*(please )?(list|name|specify) (those|these|the|all|each|your)? ?countr(y|ies)\b", 0.9),
    ("citizenship_country", r"^\W*nationality\W*$|\bcountry of citizenship\b|\bcitizenship country\b|"
                            # Siemens' Avature, 2026-12-20: "Country/Region of citizenship" went to the address's
                            # country ("^country"), the U.S., on a form that asked his citizenship
                            r"\bcountry(\s*/\s*region)? (of|where you hold) (citizenship|nationality)\b|\bwhat is your citizenship\b|^\W*citizenship\W*$|"
                            r"\bcountr(y|ies)\b[^.?]{0,40}\b(hold|have|held)\b[^.?]{0,15}\bcitizenships?\b|"
                            # "What country are you a citizen or dual-citizen of?" (Trimble, 2026-12-01)
                            r"\bwhat countr(y|ies) (are|is) you\b[^.?]{0,20}\bcitizens?\b", 0.9),
    # a list of statuses ("US Citizen / Lawful Permanent Resident / Protected Person / None"; Muon Space, 2026-11-15)
    ("us_citizen", r"\b(immigration|citizenship)\b.{0,60}\bstatus\b|\bU\.?\s?S\.? persons?\b|"
                   r"^\W*please indicate your current status\W*$", 0.9),
    # "Are you authorized to lawfully work for Roku...?" (Roku), "Do you have a legal right to live and work in the
    # US?" (Ensign-Bickford, 2026-12-10)
    ("work_authorization", r"\b(legally )?(authori[sz]ed|eligible|permitted) to (lawfully |legally )?work\b"
                           r"|\bwork authori[sz]ation\b|\bright to (live and )?work\b"
                           # "Are you legally eligible for employment in the United States?" (Siemens, 2026-12-20)
                           r"|\blegally (eligible|authori[sz]ed) for employment\b"
                           # "Are you eligible for employment in the U.S.?" (eGourmet's PrismHR form, 2026-12-31)
                           r"|^\W*are you (currently )?(eligible|authori[sz]ed) for employment in the "
                           r"(u\.?\s?s\.?(\s?a\.?)?|united states)\b", 0.95),
    ("us_citizen", r"\bcitizen\b|\bpermanent resident\b|\bgreen card\b|\bU\.?\s?S\.? persons?\b", 0.9),
    # "Please confirm the number of hours per week you can work and be present in the office..." (Snowflake,
    # 2026-11-19) asks for a number: the on-site rule's "Yes" went into a numbers-only box, which refused it
    ("hours_per_week", r"\b(number of|how many) hours\b.{0,60}\b(per|a|each) week\b|\bhours (per|a|each) week\b"
                       r".{0,80}\b(can you|you can|able|available|commit)\b", 0.9),
    # commuting to the office, on-site or hybrid attendance: always yes (Vatsal, 2026-11-15)
    ("onsite_ok",r"\b(willing|able|can you|comfortable|confirm|meet this requirement)\b.{0,120}\b(commut\w*|on-?site|"
                  r"in[- ]office|in the office|in person|in-person|hybrid)\b|\b(commut\w*|on-?site|in[- ]office|"
                  r"in person|in-person|hybrid)\b.{0,160}\b(willing|able to|can you|meet this requirement|comfortable)\b|"
                  r"\backnowledge\b.{0,80}\b(days? (a week |per week )?in the office|in the office \d|on-?site)\b|"
                  # "Do you acknowledge the work location expectations listed on this job posting?" (Oscar, 2026-11-23)
                  r"\backnowledge\b.{0,40}\bwork location (expectations?|requirements?)\b|"
                  # "...will you be able to work from our San Francisco office three days per week?" (GoFundMe,
                  # 2026-12-02); "Are you open to working out of our Torrance (LA) Office 5 Days a Week?"
                  r"\b(willing|able|can you|open to)\b.{0,30}\bwork(ing)? (from|at|in|out of) (our|the|your|this)\b"
                  r".{0,40}\boffices?\b|"
                  # "you will be required to be in the San Francisco office. Are you ok with this requirement?"
                  # (Heartflow, 2026-12-07)
                  r"\b(be|work(ing)?) (in|at|from) (the|our|this) [\w .,()-]{0,40}\boffices?\b.{0,100}"
                  r"\b(ok|okay) with\b|"
                  # "This role requires you to work from the posting location(s) 1 day per week. Are you willing and
                  # able to meet this requirement...?" (Elevance, 2026-12-03): went to his city
                  r"\bwork (from|at|in) the (posting|job|office|work) locations?\b.{0,200}\b(willing|able|meet)\b|"
                  # "Are you available to work on-site in Cleveland for the full internship (start date determined
                  # with candidate)?" got "May 1, 2027" as a start date (Cleveland Guardians, 2026-12-23)
                  r"\bavailab\w* to work\b.{0,20}\b(on-?site|in[- ]office|in person|in-person)\b",
     0.9),
    # "Will you graduate between December 2027 - May 2029?" (Boston Scientific, 2026-12-08): his run's date against it
    ("grad_in_window", r"^\W*(will|do|are) you (expect(ed)? to |going to |planning to )?graduat\w*\b.{0,30}"
                       r"\b(between|from)\b", 0.9),
    ("graduation_date", r"\bgraduat\w*\b.*\b(date|when|year|term|semester)\b|\bexpected graduation\b|\bgraduation\b"
                        r"|\bclass of\b|\bwhen (do|will) you graduate\b|\b(term|semester|season)\b.*\bgraduat"
                        # "If you are enrolled in a university or college, what year do you graduate?" (Strava,
                        # 2026-11-25) was read as the school
                        r"|\b(what|which) (year|term|semester)\b.{0,30}\bgraduat"
                        # "When do you expect to complete your current degree program?" (Analog Devices, 2026-11-16)
                        r"|\bwhen (do|will) you (expect to )?(complete|finish)\b.{0,40}\b(degree|program|studies)\b"
                        r"|\b(expected|anticipated) (degree )?completion\b", 0.9),
    # "Do you intend to return to a college or university for at least one additional semester or quarter after the
    # internship ends?" (T-Mobile, 2026-11-16): yes when the run's graduation date comes after the internship
    ("returning_to_school", r"\b(return|returning|go back|going back) to (a |an |your )?(college|university|school|"
                            r"studies|degree program)\b|\b(additional|remaining) (semester|quarter|term)s?\b.{0,60}\bafter\b"
                            # "Will you continue enrollment in that degree program (if enrolled) at the end of the
                            # internship?" (Atlanta Fed, 2026-12-03) went to the degree key and was left blank
                            r"|\bcontinu\w*\s+(your\s+|my\s+|the\s+)?(enrollment|enrolment)\b"
                            r"|\bcontinu\w*\s+(your\s+|my\s+)?(studies|education|degree)\b.{0,60}"
                            r"\b(after|at the end of|following|once)\b.{0,20}\b(internship|co-?op)\b",
     0.9),
    # never "What university are you currently enrolled with?", which asks for the school's name (MAPEI, 2026-12-25:
    # it got "Yes"; the school rule below answers it)
    ("enrolled", r"^(?!\W*(?:(?:what|which)\s+(?:university|school|college|institution)\b|where\b|"
                 r"(?:the )?name of (?:the |your )?(?:university|school|college|institution)\b))(?:.*?)(?:"
                 r"\bcurrently enrolled\b.*\?\s*$|\bare you (currently )?(a )?(student|enrolled)\b"
                 # "What best describes your current education status?" with Currently Enrolled / Completing Final
                 # Coursework / Completed / Not enrolled (Siemens, 2026-12-23)
                 r"|\bcurrent (education|educational|enrollment|student) status\b"
                 # "Are you currently pursuing a bachelors, masters, or PhD degree?" (The Hartford, 2026-12-02): yes, his
                 # master's (Vatsal, 2026-12-02). A question that starts there, never "What degree are you pursuing?"
                 r"|(?:^|[.?!:]\s+)\W*are you (currently |presently |now )?(pursuing|working (toward|towards|on)|"
                 r"studying (for|toward|towards))\b.{0,80}?\b(degree|diploma|bachelor\w*|master\w*|ph\.?\s?d|"
                 r"doctora\w*|undergraduate|graduate (degree|program|studies|level)"
                 # "Are you currently pursuing further education (e.g., post-secondary education)?" (Cisco, 2026-12-08)
                 r"|(further|post-?secondary|higher|college|university) education)"
                 # "Are you studying computer science, information technology, or another related technology degree?"
                 # (Elevance, 2026-12-03): the field check below decides
                 r"|(?:^|[.?!:]\s+)\W*are you (currently |presently |now )?studying\b.{0,100}?\b(degree|major|program)\b)",
     0.9),
    ("school_status", r"\bbest describes your (current )?(status|situation)\b|\byear of (school|study)\b|"
                      r"\bclass standing\b|\bacademic (status|standing)\b"
                      r"|\bwhat year (are you )?in (college|school|university)\b|\byear in (college|school|university) are you\b",
     0.85),
    ("previous_employee", r"\b(ever|previously|before|formerly|former)\b.*\b(work(ed)?|employ\w*|contractor|consultant)\b"
                          r"|\b(work(ed)?|employ\w*)\b.*\bin the past\b"
                          # "Have you worked for Grainger, Imperial Supplies or Zoro previously?" (2026-12-04)
                          r"|\bhave you (ever )?(worked|been employed)\b[^?]{0,80}\bpreviously\b"
                          r"|\b(have you been|are you currently|are you now)\b.{0,40}\b(employed|working|a contractor)\b"
                          r".{0,20}\b(with|for|by|at)\b"
                          # "Are you a current contractor for Lucid, or any of its entities?" (Lucid, 2026-11-19)
                          r"|\bare you a current (employee|contractor|consultant)\b"
                          # "Are you currently an employee of this company?" (Toro, 2026-11-23)
                          r"|\bare you (currently|now) an? (employee|contractor|consultant)\b"
                          # "Are you currently an active Contractor/Consultant (Contingent Worker) with Insulet"
                          r"|\bare you (currently|now) an? (active |current )?(contractor|consultant|contingent)\b"
                          # "Are you currently an active UMB employee?" (UMB, 2026-12-10): the company's name between
                          r"|\bare you (currently |now )?an? (active |current )?([\w&.'-]+ ){1,3}(employee|associate|"
                          r"team member|contractor)\b"
                          # "Are you or have you in the past been a contingent work or contractor for GLOBAL
                          # FOUNDRIES?" (GlobalFoundries, 2026-12-02)
                          r"|\bhave you\b.{0,25}\bbeen an? (contingent|contractor|consultant)\b"
                          # "Are you currently or have you in the past provided services to Solventum as a contract
                          # worker or consultant?" (Solventum, 2026-12-07)
                          r"|\b(provided|performed) services\b.{0,80}\bas an? (contract(or| worker)|consultant|"
                          r"contingent)\b"
                          # "Have you worked at AppLovin or any of its affiliates before?" (Wurl, 2026-11-20); never
                          # "worked with" (a skill: "Have you worked with Python before?")
                          r"|\bhave you (ever )?(worked|been employed)\s+(at|for|by)\b.{0,80}\bbefore\b"
                          # "I am a CURRENT or PREVIOUS Employee of Ingersoll Rand or Gardner Denver" (Ingersoll Rand,
                          # 2026-12-28); "employee", never "employer" ("your current or previous employer's name")
                          r"|\b(current|previous|former|past) or (current|previous|former|past) (employee|contractor|"
                          r"associate)\b"
                          # "In the last 5 years, have you been an employee of a U.S. federal, state, or local government...?"
                          # (Salesforce, 2026-12-09)
                          r"|\bhave you (ever )?been an employee of\b"
                          r"|\bnever (been employed|worked)\b.{0,20}\b(by|for|at|with)\b", 0.9),
    # "Have you ever applied for a position at a Ryan entity?", "Have you previously applied for a position at Cboe
    # and/or Bats Global Markets?" (2026-11-24): the tracker knows
    ("applied_before", r"\b(ever|previously|before|already)\b.{0,20}\b(applied|submitted an application)\b"
                       r"|\b(applied|submitted an application)\b.{0,80}\b(before|previously|in the past)\b"
                       # "Have you applied to GLOBAL FOUNDRIES within the past 6 months?" (GlobalFoundries,
                       # 2026-12-02): the tracker's dates decide
                       r"|\b(applied|submitted an application)\b.{0,80}\b(within|in|during|over) the (past|last|previous)\b",
     0.9),
    # "Are you currently employed?" (The Hartford, 2026-12-02): No (Vatsal, 2026-12-02: "currently not employed").
    # Only about him, now: "...employed by Lucid?" is previous_employee, "anyone who is currently employed here" a
    # relatives question, "If you are currently employed, what is your notice period?" asks something else
    ("currently_employed", r"^(?!.*\b(unemploy\w*|ever|been|worked|past|last|previous\w*|before|former\w*|"
                           r"if (you|currently)|notice|anyone|someone|relatives?|family|who (is|are))\b).*?"
                           r"\b(are you|currently|presently)\s+((currently|presently|now)\s+)?(employed|working)\b"
                           r"(?!\s+(with|for|by|at|on|in|toward|towards|to|as|remotely|from|under)\b)", 0.9),
    # "Does your major correspond with the job posting and the nature of the work?" (Atlanta Fed, 2026-12-03) asks
    # whether it fits, not its name: "Computer Science" fit neither Yes nor No and the question was left blank
    ("major_fits", r"\b(major|field of study|area of study|degree)\b.{0,40}\b(correspond\w*|align\w*|relat\w*|"
                   r"match\w*|relevant|fit)\b.{0,40}\b(job|posting|position|role|work|opportunity)\b", 0.9),
    ("major", r"\bmajor\b(?! life)|\bdiscipline\b|\bfield of study\b|\barea of study\b", 0.9),  # not "major life activities"
    # "How many credit hours towards your degree do you anticipate having completed by the time you would start this
    # position?" got the degree rule's "Master of Science" (RTX, 2026-12-08): a count nothing records
    ("credit_hours", r"\bcredit[\s-]hours?\b|\b(semester|quarter) hours\b|\bhow many credits?\b"
                     r"|\bcredits? (completed|earned)\b", 0.95),
    # "What is the highest level of education you have completed?" (Scout Motors, 2026-11-18): the finished degree
    # (Bachelor's), not the Master's still in progress. Before the general degree rule.
    # ("...you are pursuing or have completed" still means the degree in progress)
    ("degree_completed", r"^(?!.*\b(?:pursu\w*|currently|in progress|working toward\w*|enrolled)\b).*?(?:"
                         r"\b(?:highest|last)\b.{0,50}\b(?:completed|attained|obtained|earned|finished|achieved)\b|"
                         r"\b(?:completed|attained|obtained|earned)\b.{0,30}\b(?:highest|degree|education)\b)", 0.95),
    ("degree", r"^\s*degree( type| level)?\s*\??\s*$|\bhighest degree\b|\b(type|level) of degree\b|"
               r"\bhighest (level of )?education\b|\beducation level\b", 0.95),
    ("degree", r"\bdegree\b", 0.85),
    # never a question about what he did there: "Technical Accomplishments - School/Internships" took his school's
    # name (Shield AI, 2026-11-23)
    # "Is the university you are currently attending located in the United States?" (Rubrik, 2026-11-24) asks where
    # it is, not its name
    ("school_in_us", r"\b(school|university|college|institution)\b.{0,60}\b(located|based)\b.{0,15}"
                     r"\b(united states|u\.?s\.?a?\b)", 0.9),
    # "Do you have a high school diploma or equivalent?" (GEICO, 2026-12-08) got his university's name: he holds a
    # bachelor's, so yes
    ("high_school_diploma", r"^\W*(do you (have|hold|possess)|have you (earned|completed|received|obtained))\b.{0,30}"
                            r"\b(high school (diploma|degree|education)|GED)\b", 0.95),
    # not where a school is: "Please select the country where your University or School program is/was located" got
    # "Northeastern University" (IBM, 2026-12-26)
    ("school", r"^(?!.*\b(accomplishments?|achievements?|projects?|experiences?|coursework)\b)"
               r"(?!.*\b(country|state|city|location)\b.{0,40}\b(school|university|college|institution)\b)"
               r"(?!.*\b(school|university|college|institution)\b.{0,40}\b(located|location)\b).*?"
               r"(\bschool\b|\buniversity\b|\bcollege\b|\binstitution\b)", 0.85),
    ("relocate_from", r"\b(moving|relocat\w*|move) from\b|\bcity,? state,? (and )?zip\b", 0.9),
    ("relocate", r"\breloca", 0.9),
    # "Which city do you live in now?" got "Open to all locations" as an office preference (Anyware Robotics, 2026-12-24)
    ("current_city", r"\b(which|what) city( and state| or town)? do you (currently |now )?(live|reside)\b"
                     r"|\bwhere do you (currently )?(live|reside)\b|\b(live|reside) in now\b", 0.9),
    # "Please provide any military service experience including branch of the military, start date, end date..." is
    # about military service, not his start date: it got "May 1, 2027" (S&T Bank, 2026-11-30). Veteran-status
    # questions keep their own rule.
    # Lyft's "Please enter your relevant employment and military service above using the + Add Another Employment
    # link." (one choice, "Thank you") is an instruction, not this question
    ("military_service", r"^(?!.*\bveteran).*(\b(any|your)\s+military service\b|\bmilitary service (experience|history)\b"
                         r"|\bbranch of (the )?(military|armed forces)\b)", 0.95),
    # which kind of job this posting is, never an earlier posting's answer: Cisco's "Are you applying for an
    # Internship/Co-Op?" was remembered as No from a full-time role (2026-12-08), and Paycor's "Are you applying for:" as
    # Internship (Fishbeck, 2026-12-31)
    ("applying_for", r"^\W*are you applying for\W*$"
                     r"|^\W*are you applying for (?:an? )?(?:intern(?:ship)?|co-?op|full[- ]?time)\b.{0,30}$", 0.95),
    # Vatsal, 2026-11-16: counted from the master list; and full-time from May 2027 on (graduating then)
    ("full_time_start", r"\b(able to|available to|can you|could you)\b.{0,30}\b(begin|start)\b.{0,40}\bfull[- ]time\b", 0.9),
    # "When will you be available to work as a full-time, permanent employee?" with seasons to pick (Roblox, 2026-12-17)
    ("full_time_season", r"\bwhen\b[^?]{0,40}\bavailab\w*\b[^?]{0,30}\bfull[- ]time\b"
                         r"|\bwhen\b[^?]{0,60}\bfull[- ]time,? (?:permanent )?(?:employee|employment|position|role|hire)\b",
     0.9),
    ("start_date", r"\bstart date\b|\bwhen (can|could|would|will) you (be able to |be available to )?(start|begin)\b"
                   # BambooHR's required "Date Available" came to Claude each time (Overwatch Imaging, 2026-12-31)
                   r"|^\W*(?:date available|date of availability|available (?:start )?date)"
                   r"(?: (?:for|to) (?:work|employment|start|begin(?: work)?))?\W*$"
                   r"|\bavailab\w* to (start|begin)\b"
                   # "Date you could start" (The Clearing House's Workday, 2026-12-23)
                   r"|\bdate (you|I) (can|could|would|will) (start|begin)\b"
                   r"|\bearliest\b.*\b(start|begin)\b"
                   # "How soon after accepting an offer would you be able to start working?" (Little Caesars, 2026-12-07)
                   r"|\bhow soon\b.{0,60}\b(start|begin)\b", 0.9),
    # what he earns now isn't the posting's pay: Serko's Workable form got 100000 for "Current Salary" (2026-11-24)
    ("current_salary", r"\b(current|present|previous|prior|last|most recent)\b.{0,20}\b(salary|compensation|pay|wages?"
                       r"|ctc|base)\b", 0.95),
    # "What forms of deferred compensation do you currently have (e.g., unpaid or deferred bonus, equity, or other
    # long-term incentive)...?" asks what he holds now, not what he wants: none, since he isn't employed (Vatsal,
    # 2026-12-02). It got the salary rule's "114000" (iCapital, 2026-12-07)
    ("deferred_comp", r"\bdeferred (compensation|bonus(es)?)\b|\bunvested (equity|stock|shares|options|rsus?)\b"
                      r"|\b(forfeit|leave behind|walk away from)\b.{0,60}\b(bonus|equity|compensation|incentives?)\b",
     0.9),
    # "Is required rate hourly or annually?" (Thorlabs, 2026-12-08): which unit his pay answer is in
    ("pay_period", r"\b(hourly|per hour)\b.{0,25}\bor\b.{0,25}\b(annual(ly)?|yearly|salary|per year)\b"
                   r"|\b(annual(ly)?|yearly|per year)\b.{0,25}\bor\b.{0,25}\b(hourly|per hour)\b"
                   # Paycor's list beside the amount (Fishbeck, 2026-12-31), and Paylocity's "Desired Salary Type":
                   # Hourly or Yearly (PURIS, 2027-01-01)
                   r"|\b(compensation|salary|pay|wage)\b.{0,20}\b(frequency|type)\W*$", 0.9),
    # "Notice Period" (Thorlabs, 2026-12-08): what he owes a current employer; he has none
    ("notice_period", r"^\W*notice period\W*$|\bhow much notice\b|\bwhat is your notice period\b", 0.9),
    ("salary", r"\bsalary\b|\bcompensation\b|\bpay (expectation|range)s?\b|\bwages?\b|"
               r"\b(desired|expected|hourly|annual)\b.{0,20}\b(pay|rate|wage)\b"
               r"|\brequired (pay )?(rate|pay)\b"  # "What is your required pay rate?" (Thorlabs, 2026-12-08)
               r"|\bminimum (acceptable )?(pay|rate)\b", 0.9),  # "I require a minimum pay of" (TMNA, 2026-12-16)
    ("how_did_you_hear", r"\bhow did you (hear|learn|find|connect|come across|come to know)\b|\bwhere did you (hear|find|"
                         r"learn)\b"  # "How did you come to know about this opportunity?" (Vertiv, 2026-11-19)
                         # "Please tell us how you heard about this position." (PACCAR, 2026-12-17: went to Claude)
                         r"|\b(?:tell us|let us know|share|indicate) (?:how|where) you (?:\w+ )?(?:heard|learned|found(?: out)?)"
                         r" (?:about|of)\b", 0.95),
    # "Source", "Lead source", "Referral source"; not "open source", "data source", "source code" or "source control":
    # Quora's 200-word project question "(coursework, internship, personal, or open source)" got "Career site"
    # (2026-12-16)
    # nor "a report and its source data" (a Yes/No data question, 2027-01-01)
    ("how_did_you_hear", r"(?<!open )(?<!open-)(?<!data )\bsource\b"
                         r"(?![ -](code|control|data|systems?|materials?|files?|documents?|of (truth|income|funds))\b)", 0.85),
    ("referral", r"\b(referred|referral)\b", 0.9),
    # "Please indicate your day and month of birth" (IBM's pre-employment check, with Month and Day boxes; Vatsal,
    # 2026-12-26: from the profile). Not a country or place of birth
    # never an "18th birthday" ("Have you since your 18th birthday ever been convicted...", Chartway, 2026-12-26)
    ("birth_date", r"\b(date|day|month|year)s?\b[^.?]{0,25}\bof birth\b|(?<!th )(?<!st )(?<!nd )(?<!rd )\bbirth ?(date|day)\b"
                   r"|\bd\.?o\.?b\.?(?!\w)", 0.95),
    # never "18 U.S.C. §202" (Salesforce's government-employment question, answered Yes on two applications), "$18.00 an
    # hour" or "18 months" (found 2027-01-01)
    ("age_18", r"(?<![$.,\d-])\b18\b(?![.,]\d)(?!\s*(u\.?\s?s\.?\s?c\b|%|percent\b|(-\s?)?(months?|weeks?|days?|hours?|"
               r"minutes?|credits?|units?|miles?)\b))|\beighteen\b(?![ -]months?\b)|\blegal age\b", 0.9),
    # Vatsal, 2026-11-30 ("the answers were easy"): his record is clean, so convictions, bonding, pretrial diversion,
    # bans from financial institutions or federal health programs, terminations and other names are all No. Before the
    # background-check consent rule; "Do not disclose convictions where the date..." (a date box) isn't one of these
    ("clean_record", r"\b(have|has) you (ever )?(been )?(convicted|bonded|terminated|discharged|dismissed|suspended|known by)\b"
                     r"|\bconvicted of\b|\b(any|a) (felony|felonies|misdemeanou?rs?)\b|\bpretrial diversion\b"
                     r"|\bsurety bond\b|\border prohibiting you from working\b"
                     r"|\bdisqualified from (working|volunteering|participat)|\bexcluded from\b.{0,40}\b(federal|medicare|medicaid)\b"
                     r"|\bresign\w* in lieu of termination\b|\b(known by|used|worked under) (any |an )?other names?\b"
                     r"|\bchanged your (legal )?name\b"
                     # "Have you ever used any prior names other than your current legal name?" (MiTek, 2026-12-27)
                     r"|\b(used|had|gone by|go by) (any )?(prior|previous|former|maiden) names?\b"
                     # "Are there any pending criminal charges against you...?" (TMNA, 2026-12-01)
                     r"|\b(pending )?criminal charges? (against|pending)\b"
                     # "Are you currently on Probation?" "Do you currently have charges pending?" (Chartway, 2026-12-25)
                     r"|\b(are you|currently) (currently )?on (probation|parole)\b|\bhave (any )?charges pending\b"
                     # "If yes, please briefly explain the type of offense, date, location of occurrence and
                     # disposition." (Medical Associates, 2026-12-18: read as his city)
                     r"|^\W*if (yes|so)\b.{0,40}\b(explain|describe|list)\b.{0,60}\b(offen[cs]es?|convictions?)\b"
                     # "Have you ever been or currently debarred by the U.S. FDA or excluded by the OIG?" (Heartflow)
                     r"|\bdebar(red|ment)\b|\bexcluded by (the )?(oig|office of (the )?inspector general)\b"
                     # Bristol Myers Squibb's Workday (2026-12-07): "appeared on the HHS/OIG List of Excluded
                     # Individuals/Entities", "disqualified or restricted by the FDA or HHS from receiving
                     # investigational drugs", "the subject of any pending inquiry by any governmental entity or
                     # licensing association"
                     r"|\blist of excluded individuals\b|\b(disqualified|restricted) by the (fda|hhs)\b"
                     r"|\bpending inquiry by any governmental\b"
                     # Northwell's Oracle (2026-12-22): "sanctioned as a result of alleged fraud and abuse Medicare or
                     # Medicaid...", "on the federal government's exclusion list ... (HEAL)", "the subject of a pending
                     # action or proceeding involving fraud or abuse...", and "Is your license (clinical, driver's
                     # etc.) ... the subject of investigation ... suspended or revoked?"
                     r"|\bsanctioned\b.{0,80}\b(fraud|medicare|medicaid|health ?care programs?)\b|\bexclusion list\b"
                     r"|\bpending (action|proceeding)\b.{0,60}\b(fraud|abuse)\b"
                     r"|\blicen[cs]e\b.{0,120}\b(investigation|surrendered|suspended|revoked)\b"
                     # "Have you ever received a conditional offer from Dominion Energy that was subsequently denied due to
                     # not passing a background check...?" got the background-check consent's Yes (2026-12-18)
                     r"|\b(have you|has an?y?)\b.{0,40}\boffer\b.{0,80}\b(denied|rescinded|withdrawn|revoked)\b"
                     r"|\b(failed|refused|tested positive)\b.{0,60}\b(background|drug|alcohol)\b", 0.95),
    ("background_check", r"\bbackground (check|screen)", 0.9),
    ("clearance", r"\bclearance\b", 0.9),
    # military service, his or a spouse's or partner's: always No (Vatsal, 2026-11-16). Before the veteran rule.
    ("military_service", r"\b(spouse|domestic partner|partner)\b.{0,80}\b(military|armed forces|served)\b|"
                         r"\b(served|serving|affiliated)\b.{0,60}\b(military|armed forces|national guard|reserves?)\b|"
                         # "Are you a veteran or active member of the armed forces?" (Soros, 2026-11-17)
                         r"\bmembers? of the (u\.?s\.? )?(military|armed forces|national guard|reserves?)\b",
     0.95),
    ("eeo_hispanic", r"\bhispanic\b|\blatin[oax]\b", 0.9),
    # "racial/ethnic"; Oracle's "Select the races you identify with." (2026-11-20)
    ("eeo_race", r"\braces?\b|\bracial\b|\bethnicit|\bethnic (background|identity|origin)\b", 0.85),
    ("eeo_gender", r"\bgender\b|^\s*sex\s*\??\s*$", 0.9),
    ("eeo_veteran", r"\bveteran\b", 0.9),
    ("eeo_disability", r"\bdisabilit", 0.9),
    # "Which sexual orientations do you most identify with?" (Netflix, 2026-12-20)
    ("eeo_other", r"\bpronoun|\bsexual orientations?\b|\blgbt|\btransgender\b", 0.95),
    ("work_location", r"\bwhich (\w+ )?(office|hub|location|city)\b|\b(prefer|preference)\w*\b.*\b(location|office|hub|site"
                      r"|city)\b|\bwork (location|arrangement)\b", 0.95),
    # "Zipcode" in one word came to Claude (Wolverine on Pinpoint, 2027-01-01)
    ("address_zip", r"\bzip(?:code)?\b|\bpostal\b|\bpostcode\b", 0.9),
    # "Permanent Address Line 1/Line 2/City/Country/State" are its parts (Armstrong on SuccessFactors, 2026-12-07: all
    # five got the whole address)
    ("address_full", r"\b(mailing|home|current|full|permanent|residential|physical) address\b" + _ADDRESS_PART, 0.9),
    # "Physical Address" (Samsung Semiconductor on Greenhouse, 2026-12-01)
    # "Address Line 3" took the street again, a copy of line 1 (Honeywell and Fortinet on Oracle, 2026-11-20)
    ("address_line_extra", r"\baddress (line )?[3-9]\b", 0.9),
    ("address_line2", r"\baddress (line )?2\b|^\s*(apartment|apt|suite|unit)\b", 0.85),
    # BMW's SuccessFactors asks for the "House Number" beside the "Street Name": it came to Claude in every window
    # (2027-01-01)
    ("address_house_number", r"^\W*(house|street) (number|no\.?|nr\.?)\W*$", 0.9),
    # "Address1" (Oracle's own site, 2026-12-01)
    # "Address1:" with its colon (Entergy's SuccessFactors, 2026-12-21: it came to Claude)
    ("address_street", r"\bstreet\b|\baddress line\b|\b(mailing|home) address\b" + _ADDRESS_PART + r"|^\s*address\s*1?\s*:?\s*$"
     # "Address (cannot be PO Box)" (Medical Associates, 2026-12-18)
     r"|^\s*address\s*\([^)]*\bp\.?\s*o\.?\s*box(es)?\b[^)]*\)\W*$", 0.85),
    # never a numbered "Country 1:", "Country 2:": Entergy's list of citizenship countries for nuclear-facility applicants
    # (2026-12-21) got his address country, "United States", in each
    # "Residence Country" (Seagate's SuccessFactors, 2026-12-21: it went to Claude, whose answer can't name a country
    # its long list hadn't loaded yet)
    ("address_country", r"^\s*country\b(?!\s*\d)|\baddress country\b|^\s*(residence|residential) country\b"
                        r"|^\s*country of residence\b", 0.85),
    # "Do you currently reside in Houston, TX?" (Persona AI, 2026-12-08): checked against his own city
    ("reside_in_place", r"^\W*(do|are) you (currently |presently )?(reside|live|living|residing|located|based) in\b",
     0.9),
    # "What state do you currently reside in?" (Heartflow, 2026-12-07)
    # "Region/State" (Eightfold, Boston Scientific, 2026-12-08)
    ("address_state", r"^\s*(state|province)\b|^\s*region\s*/\s*(state|province)\s*\*?\s*$"
                      r"|\bwhat (state|province) do you (currently )?(reside|live)\b"
                      r"|\bstate of residence\b|\baddress (state|province)\b", 0.85),
    ("address_city", r"^\s*city\b|\baddress (city|town)\b", 0.85),
    ("address_county", r"^\s*county\s*$|\baddress county\b", 0.85),
    ("signature_date", r"^\s*(today'?s )?date\s*$|^\s*date signed\s*$|\bsignature date\b", 0.9),
    ("language", r"^\s*(preferred )?language\s*$", 0.85),
    ("location_city", r"\blocation\b|\bwhere (do you|are you) (live|located|based)\b|\bcurrent city\b", 0.85),
]
FIELD_KEYS = {
    "first_name": "first_name", "last_name": "last_name", "email": "email", "phone": "phone", "resume": "resume",
    "cover_letter": "cover_letter", "location": "location_city", "gender": "eeo_gender", "race": "eeo_race",
    "hispanic_ethnicity": "eeo_hispanic", "veteran_status": "eeo_veteran", "disability_status": "eeo_disability",
    # Workday's standard fields (the automation id of each question block)
    "workday:legalName--firstName": "first_name", "workday:legalName--lastName": "last_name",
    "workday:emailAddress": "email", "workday:phoneNumber": "phone", "workday:phoneType": "phone_type",
    "workday:countryPhoneCode": "phone_country_code", "workday:extension": "phone_extension",
    "workday:addressLine1": "address_street", "workday:addressLine2": "address_line2", "workday:city": "address_city",
    "workday:countryRegion": "address_state", "workday:postalCode": "address_zip", "workday:country": "address_country",
    "workday:regionSubdivision1": "address_county",
    "workday:source": "how_did_you_hear", "workday:candidateIsPreviousWorker": "previous_employee",
    "workday:veteranStatus": "eeo_veteran", "workday:gender": "eeo_gender", "workday:ethnicity": "eeo_race",
    "workday:acceptTermsAndAgreements": "terms_consent", "workday:linkedInAccount": "linkedin_url",
}
SKIP_FIELDS = {"resume_text", "cover_letter_text"}  # typed-in alternatives to an upload
_US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado",
    "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky",
    "LA": "Louisiana", "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire",
    "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio",
    "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming", "PR": "Puerto Rico",
}


def us_state_name(value: str) -> Optional[str]:
    """'WA' -> 'Washington': for state lists that spell the names out (BambooHR, 2026-11-18)."""
    return _US_STATES.get(value.strip().upper()) if value else None


def us_state_code(value: str) -> Optional[str]:
    """'Washington' or 'wa' -> 'WA'."""
    v = (value or "").strip()
    if v.upper() in _US_STATES:
        return v.upper()
    return next((code for code, name in _US_STATES.items() if name.lower() == v.lower()), None)


def _reside_in(q: FormQuestion, address: Any) -> Value:
    """"Do you currently reside in Houston, TX?" answered from his own address: Yes for his city, his state named alone,
    or the U.S.; No for another named place. A list of places or a question that also asks something else goes to
    Claude. A choice that isn't Yes/No goes to Claude too."""
    ask = Value(None, "", note="where he lives, asked in a way helper can't answer from his address: Claude answers")
    if q.options and not all(re.fullmatch(r"(?i)\W*(yes|no)\W*", o) for o in q.options):
        return ask
    m = re.search(r"(?i)\b(?:reside|live|living|residing|located|based) in (?:the )?(.+?)[\s?.!]*$", q.label.strip())
    place = (m.group(1) if m else "").strip()
    if not place or not address.city or re.search(r"(?i)\b(following|one of|any of|either|or|and|within|miles?)\b",
                                                   place) or place.count(",") > 1:
        return ask
    why = "profile address (where he lives now; he can relocate)"
    if re.fullmatch(r"(?i)(united states( of america)?|u\.?\s?s\.?(a\.?)?|us|america)", place):
        us = _norm(address.country or "") in ("united states", "united states of america", "usa", "us")
        return Value("Yes" if us else "No", why)
    if re.search(rf"(?i)\b{re.escape(address.city)}\b", place):
        return Value("Yes", why)
    state = (address.state or "").strip()
    states = {s.lower() for s in (state, _US_STATES.get(state.upper(), "")) if s}
    alone = re.sub(r"(?i)^(the )?(state of )?|\s+(state|area)$", "", place).strip().lower()
    if alone in states:
        return Value("Yes", why)
    if re.match(r"[A-Z]", place):  # a named city, area or state that isn't his
        return Value("No", why)
    return ask


# Oracle's geography search boxes (ZIP Code, City, County; Fortinet and Ralliant, 2026-11-20) show the first 500 places
# of a list of every U.S. place until something is typed, each with the larger places it lies in: "02115, Boston,
# Suffolk, MA", "Boston, Suffolk, MA", "Suffolk, MA". The profile's place is put in that shape and searched for.
_PLACE_CHAIN = {"address_zip": ("postal_code", "city", "county", "state"),
                "address_city": ("city", "county", "state"),
                "address_county": ("county", "state")}


def searched_place(key: Optional[str], q: FormQuestion, address: Any) -> Optional[str]:
    """The profile's place as a search box's list writes it, when its options show that shape (every entry ends with a
    state code, and has as many parts as the place's chain). None for any other list."""
    chain = _PLACE_CHAIN.get(key or "")
    if not (chain and q.searchable and q.options):
        return None
    if any(len(o.split(",")) != len(chain) for o in q.options):
        # MAPEI's Oracle lists leave the county out: "Aaronsburg, PA" and "00501, Holtsville, NY" (2026-12-25: both
        # boxes went to Claude, who could only pick a listed entry)
        chain = tuple(n for n in chain if n != "county")
        if not chain or any(len(o.split(",")) != len(chain) for o in q.options):
            return None
    lasts = [o.split(",")[-1].strip() for o in q.options]
    codes = all(re.fullmatch(r"[A-Z]{2}", s) for s in lasts)
    # EXL's Oracle list writes the state out: "00501, Holtsville, Suffolk, New York" (2026-12-17); its first 500
    # entries never reached his ZIP, so the box went to Claude, who can only pick a listed entry
    names = not codes and sum(s in _US_STATES.values() for s in lasts) >= 0.9 * len(lasts)
    if not (codes or names):
        return None
    parts = []
    for name in chain:
        value = (getattr(address, name, None) or "").strip()
        if name == "county":
            value = re.sub(r"(?i)\s+(county|parish|borough)$", "", value)
        if name == "state":
            value = us_state_code(value) or ""
            value = value if codes else _US_STATES.get(value, "")
        if not value:
            return None
        parts.append(value)
    return ", ".join(parts)


_FILE_KEYS = ("resume", "cover_letter", "transcript")
# an upload that asks for a document only he has: never the resume in its place
_OTHER_DOCUMENT_RE = re.compile(r"(?i)\b(writing|work|code|design) samples?\b|\bportfolio\b|\b(letters? of )?recommendation\b|"
                                r"\breferences?\b|\bcertificat(e|ion)s?\b|\bdriver'?s licen[cs]e\b|\bphoto\b")
_PLUS_PHONE_SITES = ("greenhouse", "lever", "ashby", "workday", "icims",  # take "+1..." as typed
                     "successfactors")  # Hyundai's Primary Phone took it (2026-12-03)
_DATE_KEYS = ("graduation_date", "start_date", "signature_date", "full_time_start", "birth_date")
# a degree choice still under way: "No - Graduate in progress" (Marmon), "MS currently pursuing" (Samsung)
_IN_PROGRESS_OPTION = r"(?i)\bin progress\b|\b(currently )?pursuing\b"


def _hispanic_choices_only(options: list[str]) -> bool:
    text = " ".join(options).lower()
    return bool(re.search(r"hispanic|latin", text)) and not re.search(
        r"\b(asian|white|black|african|pacific|native|indian|alaska|two or more|caucasian)\b", text)


_ACKNOWLEDGE_ONLY_RE = re.compile(
    # "I confirm that I have read, understand and agree to the above statement." (eGourmet's PrismHR form, 2026-12-31)
    r"(?i)\W*(?:yes,?\s+)?(?:I\s+(?:confirm|certify|acknowledge)\s+that\s+)?(?:I\s+)?(?:have read(?:,|\s+and)\s+)?"
    r"(?:agree|acknowledge|understand|accept|consent|confirm)d?"
    r"(?:\s*(?:/|,|and|&)\s*(?:I\s+)?(?:agree|acknowledge|understand|accept|consent|confirm)d?)*"
    # "I agree with the statements above" (Apex Tool Group's SuccessFactors box, found 2026-12-31)
    r"(?:\s+(?:(?:to|with)\s+)?(?:this|these|the)\s+(?:above\s+)?(?:statements?|above|policy|terms|acknowledg(?:e)?ment)"
    r"(?:\s+above)?)?\W*")


# Which way a question asks. A rule knows its topic, not its direction: SetPoint's "Is there anything that prevents you from
# working in person...?" got the on-site rule's "Yes" (2027-01-01), and a check of every sent application found some forty
# with an answer the wrong way round.
_HINDERS = (r"(?:prevent|preclud|prohibit|hinder|imped|interfer|conflict|limit|restrict)\w*|keep you from|stop you|"
            r"(?:would|could|might|may|will)(?: not|n['\u2019]t)|not be able|unable|cannot|can['\u2019]t")
_OBSTACLE_RE = re.compile(
    rf"(?i)\b(?:is|are) there\b[^.?!]{{0,40}}?\b(?:any(?:thing)?|an? (?:reason|issue|problem|concern))\b(?! else\b)"
    rf"[^?!]{{0,200}}?\b(?:{_HINDERS})\b"
    rf"|\b(?:would|will|could|might|does) anything\b[^?!]{{0,60}}?\b(?:{_HINDERS})\b"
    rf"|\b(?:aware|know) of any(?:thing)?\b[^?!]{{0,160}}?\b(?:{_HINDERS})\b"
    r"|\bdo you have any\b[^.?!]{0,30}?\b(?:concerns?|issues?|problems?|objections?|reservations?|hesitations?|"
    r"restrictions?|limitations?)\b"
    r"|\bdo you object\b|^\W*(?:\d+\W+)?(?:are|will|would) you (?:be )?unable to\b")
# what never stands in his way: on-site work, moving and the hours (Vatsal, 2026-11-15 to 2026-11-17), a background check
_NO_OBSTACLE_RE = re.compile(
    r"(?i)\b(?:on-?site|in[- ]person|in[- ]office|offices?|hybrid|commut\w*|headquarters|locations?|relocat\w*|schedules?|"
    r"shifts?|hours|days|overtime|weekends?|background|drug|references?|pre-?employment|essential functions|"
    r"(?:job|position|role)(?:['\u2019]?s)? (?:duties|responsibilities|functions|requirements))\b")
# and what may, or needs its own answer: his right to work, a clearance, his health, a start date, an agreement
_OBSTACLE_UNSURE_RE = re.compile(
    r"(?i)\b(?:clearances?|visas?|sponsor\w*|immigration|citizen\w*|authori[sz]\w*|legal\w*|export|licen[cs]\w*|"
    r"disabilit\w*|medical\w*|physical\w*|mental\w*|accommodat\w*|start\w*|begin\w*|travel\w*|agreements?|"
    r"covenants?|contract\w*|obligations?|(?:current|previous|prior|former|past) employers?|conflicts? of interest)\b"
    r"|\bnon[- ]?(?:compet|solicit|disclos)\w*")
# rules that answer No: what one of them says to "I agree that I will not disclose..." is a refusal
_NO_RULES = {"previous_employee", "relatives_at_company", "relatives_officials", "employment_restrictions",
             "conflict_interest", "clean_record"}
_AGREES_RE = re.compile(r"(?i)(?:^|[.;:!,\n]\s*|\b(?:and|that)\s+)\W*I (?:(?:hereby|further|also|fully) )?"
                        r"(?:agree|acknowledge|understand|accept)\b")
_CONFIRMS_NOT_RE = re.compile(
    # "I certify that I have not been convicted of a felony.", "I attest/confirm that I have no post-government employment
    # restrictions...", "Please confirm you have not previously worked here", "Are you free of any non-compete?"
    r"(?i)\b(?:I|you|please)(?: hereby)? (?:attest|certify|confirm|affirm|declare|verify|acknowledge)(?:/\w+)?\b"
    r"[^.?]{0,40}?\b(?:I|you)(?: (?:have|are|am|do|did|will|were)(?: (?:not|no|never|neither)\b|n['\u2019]t\b)"
    r"|['\u2019]?(?:m|ve|re) (?:not|no|never)\b)"
    r"|\bdo you agree (?:not )?to\b|^\W*(?:\d+\W+)?are you (?:currently )?free (?:of|from|to)\b")
# a question about needing sponsorship, whatever else it mentions ("...for work authorization", "...to work legally")
_NEEDS_SPONSOR_RE = re.compile(
    r"(?i)\b(?:do|does|will|would|may|might|are) you\b(?:(?!\bwithout\b)[^.?!]){0,80}?\b(?:require|need|request|seek)\w*\b"
    r"(?:(?!\bwithout\b)[^.?!]){0,80}?\b(?:sponsor\w*|(?:immigration|visa)[- ](?:related )?(?:support|assistance|help))\b")
_ASKS_IF_AUTHORIZED_RE = re.compile(
    r"(?i)^\W*(?:\d+\W+)?are you (?:currently |presently )?(?:legally |lawfully )?(?:authori[sz]ed|eligible|permitted) to "
    r"(?:legally |lawfully )?work (?:legally |lawfully )?in (?:the )?(?:u\.?\s?s\.?(?:\s?a\.?)?|united states(?: of america)?)\s*\?")
_PLAINLY_ASKS_RE = re.compile(  # asks about authorization, with no word of sponsorship before its question mark
    r"(?i)^\W*(?:\d+\W+)?are you (?:currently |presently )?(?:legally |lawfully )?(?:authori[sz]ed|eligible|permitted)\b"
    r"(?![^?]*\bsponsor)[^?]{0,30}\bto (?:legally |lawfully )?work\b[^?]*\?")
_PAST_EMPLOYER_ABROAD_RE = re.compile(
    r"(?i)\b(?:have you|ever|previously)\b[^?]{0,60}\b(?:employed|worked|employee)\b[^?]{0,40}\b(?:non-?\s?u\.?s\.?a?\.?|foreign|"
    r"overseas)[ -]+(?:based |owned )?(?:entit\w+|compan\w+|employers?|organi[sz]ations?|business\w*|corporations?|firms?)\b")


def asks_for_an_obstacle(text: str) -> bool:
    """Whether the question asks what stands in the way ("Is there anything that prevents you from...?"), so that a rule's
    Yes would say the opposite of what it means."""
    return bool(_OBSTACLE_RE.search(text))


def _agrees_to(text: str) -> bool:
    """Whether the label is a statement to agree with, or asks him to confirm something isn't so, where Yes is the answer a
    "No" rule means: GE Vernova's "I agree that I will not disclose..." was answered "No, I do not agree", which withdrew
    him from three applications (2026-11-24, 2026-12-10)."""
    return bool(("?" not in text and _AGREES_RE.search(text)) or _CONFIRMS_NOT_RE.search(text))


def _asked_differently(text: str) -> Optional[tuple[Optional[str], float]]:
    """The rule for a question whose words belong to one rule while it asks something else. (None, 0.0) leaves it to Claude;
    None means nothing special, and the rules below decide."""
    if re.match(r"(?i)^\W*(?:\d+\W+)?did you (?:answer|respond|select|choose)\b", text):
        return None, 0.0  # "Did you answer "No" to Question 1...?" (Snap, 2026-12-14): about the form's other answers
    if re.match(r"(?i)^\W*if (?:no|not)\b\W*have you (?:applied|filed)\b", text):
        return None, 0.0  # "If no, have you applied for work authorization...? If yes, what is the status" (Celestica)
    if asks_for_an_obstacle(text) and _NO_OBSTACLE_RE.search(text) and not _OBSTACLE_UNSURE_RE.search(text):
        return "no_obstacle", 0.9
    if re.search(r"(?i)\b(?:would you like|do you (?:want|wish|choose|prefer)|I (?:want|wish|choose|prefer|would like)) to "
                 r"opt[- ]?out\b", text):
        return "stays_opted_in", 0.9
    if re.search(r"(?i)\b(?:do|will|would) you (?:also |currently |now )?(?:need|require|request|expect)\b[^.?]{0,40}"
                 r"\brelocation (?:assistance|support|help|package|benefits?)\b", text):
        return "relocation_help", 0.9  # not whether he'd move: "Will you need relocation assistance?" got that rule's Yes
    if _PAST_EMPLOYER_ABROAD_RE.search(text):
        return "employer_abroad", 0.9
    if re.search(r"(?i)\bauthori[sz]ation\b[^?]{0,60}\b(?:based on|through|as)\b[^?]{0,40}\bspouse\b|\bspousal (?:visa )?"
                 r"status\b", text):
        return "spouse_visa", 0.95  # "Is your current U.S. work authorization based on your status as a spouse...?" (Snap)
    if re.match(r"(?i)^\W*(?:\d+\W+)?are you (?:currently |presently |now )?working\b[^?]{0,40}\b(?:pursuant to|under|on)\b"
                r"[^?]{0,80}\b(?:OPT|CPT|H-?1-?B|EAD)\b", text):
        return "currently_on_opt", 0.95  # "Are you currently working in the US pursuant to an H1B, ..., F1 OPT/CPT" (UOP)
    if re.search(r"(?i)\bwilling to (?:provide|supply|give|share)\b[^?]{0,20}\b(?:further|additional|more)\b[^?]{0,20}"
                 r"\binformation\b[^?]{0,120}\b(?:immigration|visa|sponsor)", text):
        return "more_information", 0.9  # "...as requested by our immigration counsel" (Sallie Mae, 2026-11-26)
    # a citizen or permanent resident, asked as "work authorization" (Stantec, 2026-11-23), and "authorized to work ... as a
    # (i) U.S. citizen or national; (ii) permanent resident; ..." with no visa on the list
    # ("...of Iran, Syria, North Korea, Cuba...?" is another question)
    if re.search(r"(?i)\bare you (?:currently )?(?:an? )?(?:u\.?\s?s\.? )?citizen,? or (?:an? )?(?:lawful |legal )?permanent "
                 r"resident\b(?![^?]{0,120}\b(?:authori[sz]ed|eligible|visa|able to work)\b)"
                 r"(?!\s+(?:of|in)\s+(?!(?:the\s+)?(?:country|u\.?\s?s\b|usa|united states)))", text):
        return "us_citizen", 0.95
    listed = re.search(r"(?i)\bauthori[sz]ed to work\b[^?]{0,80}?\bas an?\b\W*(?:\w{1,3}\)\W*)?(?:an? )?(?:u\.?\s?s\.? )?"
                       r"citizen\b([^?]*)", text)
    if listed and not re.search(r"(?i)\b(?:visas?|F-?1|OPT|CPT|H-?1-?B|EAD|non-?immigrant|permit|alien|other)\b", listed.group(1)):
        return "us_citizen", 0.95
    return None


# a box that belongs to a reference by its own name: Paylocity's "references.name.0", "references.email.0"
_REFERENCE_BOX_RE = re.compile(r"(?i)(?:^|[:._\[-])references?[._\[\]-]")


def is_reference_box(field: str) -> bool:
    """A reference is someone else, so only Vatsal can name one: PURIS's required reference got his own name, email and
    phone (2027-01-01, never sent)."""
    return bool(_REFERENCE_BOX_RE.search(field or ""))


# a form's own question whether a person is applying, such as Broadcastwell's required box "I am a human." (2027-01-02)
_HUMAN_CHECK_RE = re.compile(
    r"(?i)^\W*(?:(?:please )?(?:confirm|verify|prove) (?:that )?)?(?:i(?: am|['\u2019]?m)|you(?: are|['\u2019]?re)|are you)"
    r" (?:an? )?(?:real )?(?:human(?!\s+(?:resources?|capital|factors|rights|services))|(?<=real )person"
    r"|(?:not (?:an? )?)?(?:ro)?bot)\b")


def key_for(q: FormQuestion) -> tuple[Optional[str], float]:
    if is_reference_box(q.field_name or ""):
        return None, 0.0
    if q.field_name in FIELD_KEYS:
        return FIELD_KEYS[q.field_name], 1.0
    own = (q.field_name or "").split(":", 1)[-1].lower()
    if own in FIELD_KEYS and q.options and q.label.strip() and any(
            o.strip().lower().startswith(q.label.strip().lower()) for o in q.options):
        # a radio group labeled by its first choice: "Hispanic or Latino" over the race list read as the Hispanic
        # question, and "Male" over gender found no match (Dallas Mavericks' Paycor form, 2026-12-23). The input's own
        # name says what it asks
        return FIELD_KEYS[own], 0.95
    if q.type == "file" and re.search(r"(?i)(?:^|[:_.\[-])cover[_-]?letter(?:$|[\]_.-])", q.field_name or ""):
        # Gusto's "job_applicant[cover_letter]" box, labeled only "Click or drag over to replace the file", went without
        # the letter (Anyware Robotics, 2026-12-24)
        return "cover_letter", 0.95
    if q.type == "file" and re.search(r"(?i)(?:^|[:_.\[-])(?:resume|cv)(?:$|[\]_.-])", q.field_name or ""):
        # an upload box named "resume" whose label is only instructions: "Use the button below to upload any files
        # associated with your application..." (isolvedhire, Capstone Research, 2026-12-23)
        return "resume", 0.95
    # "AI‑assisted" with a non-breaking hyphen and "<b>Just-In-Time Notice</b>" markup (Crowe, 2026-11-25)
    text = re.sub(r"[\u2010-\u2015\u2212]", "-", re.sub(r"<[^>]+>", " ", q.label))
    if q.type == "date" and re.search(r"(?i)\b(today['’]?s|the current) date\b", text):
        # "Enter today's date below to confirm..." under a long AI-consent text (Kensho/HiredScore, 2026-11-16): the
        # consent rule's "Yes" typed into a date box came out as "/01/2001"
        return "signature_date", 0.95
    if re.match(r"(?i)^\W*languages?\b", q.description or ""):  # a Languages section's entry (Workday: "Languages section")
        if re.fullmatch(r"(?i)\W*(spoken\s+)?languages?\W*", text):
            return "spoken_language", 0.95
        if q.type == "boolean" and re.search(r"(?i)\b(fluent|native)\b", text):
            return "language_fluent", 0.95  # "I am fluent in this language."
        if re.search(r"(?i)\b(overall|reading|speaking|writing|comprehension|listening|translation|proficiency|level|fluency)\b", text):
            return "language_level", 0.95
        if re.fullmatch(r"(?i)\W*(read|speak|write|listen|understand)\W*", text):  # Home Depot's "Language 1 panel":
            return "language_level", 0.95  # "Read", "Speak", "Write" (2026-12-17)
    if re.search(r"(?i)\bexport licen[cs]e\b", text) and re.search(
            r"(?i)\b(citizen|national)s?(hip)?\b.{0,200}\b(group e|cuba|iran|north korea|syria)\b", q.description or ""):
        # "Would you require an export license under the circumstances described below?" with the countries only in
        # its description (Waymo, 2026-12-08)
        return "export_license_listed", 0.95
    # the one choice without the form's own mark: Paylocity's "I have read and accept the above acknowledgement (required)"
    # came to Claude (SetPoint, 2027-01-01)
    choice = re.sub(r"(?i)\s*(?:\(\s*required\s*\)|\*)\s*$", "", q.options[0]) if q.options and len(q.options) == 1 else ""
    if q.type == "boolean" and choice and _ACKNOWLEDGE_ONLY_RE.fullmatch(choice) and _ACKNOWLEDGE_ONLY_RE.fullmatch(text):
        # an optional box that only says "I have read and understand this statement." is an acknowledgment too: helper
        # ticks those itself (Vatsal, 2026-11-28; KIPP DC's was left empty, 2026-12-23)
        return "terms_consent", 0.9
    if q.required and q.type == "boolean" and not q.options and _ACKNOWLEDGE_ONLY_RE.fullmatch(text):
        return "terms_consent", 0.9  # a required box whose whole label acknowledges, with no choices of its own
    if q.required and choice and q.type not in ("text", "textarea") and _ACKNOWLEDGE_ONLY_RE.fullmatch(choice):
        # EXL's Oracle form (2026-12-17): four required statements (restricted work locations, background and I-9
        # screening, identity validation, an in-person final interview), each with the one choice "I agree" or "I
        # acknowledge", came to Claude. A required question whose only answer acknowledges is one of the
        # acknowledgments helper ticks itself (Vatsal, 2026-11-28: "tick those urself")
        return "terms_consent", 0.9
    if choice and _ACKNOWLEDGE_ONLY_RE.fullmatch(choice) and re.search(r"(?i)\b(consent|privacy)\b", text) and \
            re.search(r"(?i)\bprivacy\b.{0,40}\b(policy|notice|statement)\b|/privacy\b", q.description or ""):
        # "Application consent for X" with the one choice "I Accept", its privacy-policy consent only in the
        # description (Tapestry at X, Google's Greenhouse board, 2026-12-22): an application privacy consent he
        # accepts like the others (Vatsal, 2026-11-28), even where the form marks it optional
        return "terms_consent", 0.9
    if q.options and re.fullmatch(r"(?i)\W*i am (one of the following|an?)\W*", text) and \
            sum(bool(re.search(r"(?i)\bu\.?\s?s\.? citizen\b|\bpermanent resident\b", o)) for o in q.options) >= 2:
        # "I am one of the following:" with U.S. citizen, Permanent resident, ..., Visa holder (Atlanta Fed, 2026-12-01)
        return "us_citizen", 0.9
    # a "how did you hear" question can name examples ("e.g Investure website, Handshake, ...") that earlier rules take:
    # Investure's got the portfolio link, then "Northeastern University" from the school rule (2026-12-18)
    if re.search(r"(?i)\bhow (?:did )?you (?:\w+ )?(?:hear|heard|learn(?:ed)?|f(?:ou|i)nd)\b[^?]{0,30}?\babout\b", text) \
            and not re.search(r"(?i)\brefer", text.split("?")[0] if q.options else text):
        # (University of Phoenix's label repeats its choices, "A current UOPX employee referred me" and "Previous UOPX
        # Employee" among them, which the past-employer rule then took: 2026-12-17)
        return "how_did_you_hear", 0.95
    if q.type != "file" and (special := _asked_differently(text)) is not None:
        return special
    obstacle = asks_for_an_obstacle(text)
    needs_sponsor = _NEEDS_SPONSOR_RE.search(text)
    for key, pattern, confidence in LABEL_RULES:
        if q.type == "file" and key not in _FILE_KEYS:  # an upload takes a document, never a zip code (Riot: ".zip")
            continue
        if key in _FILE_KEYS and q.type == "text":  # a one-line box can't take a document
            continue
        if key in ("resume", "transcript") and q.type == "textarea":
            # nor can a paste box: isolvedhire's "Text Resume" beside its upload took the resume, and the upload box
            # was left empty (Capstone Research, 2026-12-23). A cover letter box still gets the letter's text
            continue
        if key == "school" and re.search(r"(?i)\b(?:employed|employment|worked|work(?:ing)? (?:at|for))\b", text):
            continue  # "If yes, which school or team were you employed with?" isn't his school (KIPP DC, 2026-12-23)
        if key.startswith("location") and re.search(r"(?i)\bemployee'?s? name\b|\breferr", text):
            continue  # "Please provide WM Employee Name and Location (or City/State)" isn't his city (WM, 2026-12-01)
        if key in ("full_name", "first_name", "last_name", "preferred_first_name") and re.search(
                r"(?i)\b(employee|referr\w*|recruiter|relative|supervisor|manager)'s\b|\b(referr\w*|referring)\b", text):
            continue  # someone else's name is never his (Xometry's referrer box, 2026-12-04; Built's, 2026-12-07)
        if key in ("full_name", "first_name", "last_name", "preferred_first_name") and re.search(
                r"(?i)degree|education|school|institution|employer|organi[sz]ation|company|position|certificat",
                q.field_name or ""):
            continue  # TalentLink's degree box is "Name (Required)" under Degree Information, named
            # education_history_..._degree_name: it got his name (Spectrum Brands, 2026-12-20)
        if key == "location_city" and re.search(
                r"(?i)\blocations?\b.{0,40}\b(for|of) (the|this) (role|position|job|internship)\b|\boffice[- ]first\b",
                text):
            # "iCapital is an office-first culture ... identify the specified location/s for the role" asks for the
            # role's office: it got his home city, where four earlier runs had "New York, NY" (iCapital, 2026-12-23)
            continue
        if key in ("email", "phone", "start_date") or key.startswith("address_"):
            if re.search(r"(?i)work[-_. ]?history|employment[-_. ]?history|job[-_. ]?history|employer|"
                         r"previous[-_. ]?(?:job|employ)", q.field_name or "") or (
                    key in ("phone", "email") and re.search(r"(?i)\b(company|employer)('s)? (phone|email)\b", text)):
                # a past job's own phone, address and start date aren't his: Paycor's Work History got his phone, his
                # home address and the internship's start date (Pennon, 2026-12-23)
                continue
        if key in ("email", "phone") and re.search(
                r"(?i)\b(supervisor|manager|reference|referee|emergency contact)'?s?\b", text):
            continue  # "Supervisor Name, Title, Email and Phone Number" is someone else's (Medical Associates, 2026-12-18)
        if key == "email" and q.options:  # a choice that mentions an email address isn't the email box: "...email
            continue  # Careers@Trimble.com" (Trimble's AI consent) and "your work email address" (Atlanta Fed), 2026-12-01
        if key == "attestation" and not (q.type == "boolean" or q.options):
            continue  # "By typing my name below, I certify that..." is the signature box
        if key in ("major", "major_fits") and not q.options and re.search(
                r"(?i)\b(why|describe|explain)\b|\btell us about\b|\bcareer goals?\b", text):
            # "What is your major? Please describe why you feel it is applicable to our summer internship."
            # (NinjaHoldings, 2026-12-17) asks for a reason too: the bare "Computer Science" left it unanswered on a
            # form that auto-submits, so Claude drafts it. So does "Tell us about your current education, including your
            # major, areas of interest, and future career goals." (Overwatch Imaging, 2026-12-31)
            continue
        if key == "keep_for_other_roles" and re.search(r"(?i)\bsecurity (clearance|prescreen)", text):
            # "...are you willing to complete a Security Prescreen Questionnaire? Your No answer has no bearing on
            # whether or not you will be considered for other positions." isn't the talent-pool consent (Lockheed
            # Martin, 2026-12-22)
            continue
        if key == "terms_consent" and not q.required and re.fullmatch(r"(?i)\W*I (acknowledge|consent|agree|accept)\W*",
                                                                      text):
            continue  # a bare "I consent" nobody requires could be a marketing opt-in: only a required one is ticked
        if key == "portfolio_url" and re.search(r"(?i)\bhow\b[^?]{0,40}?\b(?:hear|heard|learn\w*|f(?:ou|i)nd)\b", text):
            # "Please tell us how you specifically heard about this position? (e.g Investure website, Handshake, ...)"
            # got the portfolio link from "website" in its examples, on a form that auto-submits (2026-12-18)
            continue
        if key in ("linkedin_url", "github_url", "portfolio_url") and (q.options or q.type == "boolean") and \
                not _HAS_A_LINK_RE.search(text):
            # a choice that only mentions a website: "Have you ever worked ... for any Berkshire Hathaway company or any
            # of its affiliates? For a list ... visit ..." was answered Yes, "he has one", on four MiTek applications
            # that sent themselves (2026-12-27)
            continue
        if key == "portfolio_url" and not re.search(r"(?i)\bportfolio\b", text) and (
                re.search(r"(?i)\b(company|employer|organi[sz]ation|business|school|university)('s)? (web ?site|site|url)\b",
                          text)
                or re.search(r"(?i)work[-_. ]?history|employment[-_. ]?history|job[-_. ]?history|employer|company[-_. ]?url",
                             q.field_name or "")
                or (len(re.findall(r"\w+", text)) > 12 and not re.search(
                    r"(?i)\b(your|personal|professional)\b[^.?!]{0,40}\b(web ?site|site|blog)\b", text))):
            # a past job's "Company Website" got his portfolio link (SetPoint's Paylocity form, 2027-01-01), and a long
            # question can mention the employer's site without asking for his
            continue
        if q.type == "boolean" and key == "school":
            # a single checkbox is ticked or left, never a school's name: University of Phoenix's at-will box
            # ("... University of Phoenix retains the same right") got "Northeastern University" (2026-12-17)
            continue
        if key == "current_salary" and re.search(r"(?i)\bexpect\w*|\bdesired\b", text) and re.search(
                r"(?i)\b(do not|don't|not to|never)\s+(disclose|share|include|provide|list)\b", text):
            # "What are your salary/wage compensation expectations? *Please do NOT disclose salary history/current
            # salary information." asks what he wants; the current salary is only what not to give (Assurant,
            # 2026-12-10: it came to Claude as his current pay)
            continue
        if key in ("phone", "email") and (q.type == "boolean" or q.options):  # a tick box or choice that mentions his
            # number isn't the number: "...via WhatsApp using the mobile phone number associated with my application"
            # (Disney, 2026-12-02); "a device with a camera and microphone (computer, tablet or mobile phone)?" Yes/No
            continue  # (Piper Sandler's HireVue question, 2026-12-02: "Yes" became an empty phone number)
        if key in _FILE_KEYS and q.options:  # a choice naming the resume isn't the upload: "I confirm the information
            continue  # in my application and resume is true... Yes/No" was left empty as a file (Scout, 2026-11-18)
        if q.type == "date" and key not in _DATE_KEYS:  # only a date goes into a date box: "Yes" and "Master of
            continue  # Science" came out as "/01/2001" and "/01/" (Kensho, Analog Devices, 2026-11-16)
        if q.type == "file" and key == "resume" and not re.search(r"(?i)\bresume|\bcv\b", q.label) and \
                re.search(r"(?i)additional|attachment|supporting|other", q.description or "") and \
                not re.search(r"(?i)\bresume|\bcv\b", q.description or ""):
            # "Upload a file" under Additional Attachments isn't the resume box (Camping World, 2026-11-16); under a
            # "Resume/CV/additional documents section" it is (MIPS's Workday, 2026-11-24: left to Vatsal)
            continue
        if found := re.search(pattern, text, re.IGNORECASE):
            if key in ("permanent_work", "work_authorization") and needs_sponsor and needs_sponsor.start() < found.start():
                # "Do you now ... require immigration sponsorship for work authorization? Examples of statuses that do not
                # have permanent work authorization..." (BCBST) and "Will you at any time need TI to sponsor you for a visa
                # to work legally in the U.S.?" (Texas Instruments) ask about sponsorship
                continue
            if key == "sponsorship" and not needs_sponsor and _PLAINLY_ASKS_RE.match(text):
                # "Are you legally authorized to work in the country where this job is located? ... Invesco does not offer any
                # type of immigration sponsorship": the question is the first one, and a No there says he may not work
                continue
            if key == "work_authorization" and re.search(
                    r"(?i)\b(?:do|will|would) you (?:currently |now )?(?:require|need)\b[^?]{0,30}\bwork authori[sz]ation\b", text):
                continue  # "Do you require work authorization?" (Waymo) isn't "Are you authorized to work?"
            if key == "us_citizen" and _ASKS_IF_AUTHORIZED_RE.match(text) and re.search(
                    r"(?i)\b(?:proof|verif\w*|evidence|documentation)\b", text):
                # "Are you currently legally authorized to work in the United States? Proof of citizenship or immigration
                # status will be required upon employment" got the citizen rule's No
                continue
            if key == "address_street" and re.search(r"\b[A-Z][a-z]+ Street\b", text) and not re.search(
                    r"(?i)\bstreet address\b|\baddress line\b|\bmailing address\b|\bhome address\b|^\W*address\W*$|"
                    r"^\W*street\W*$", text):
                # "State Street" names the company, not his street: "Are you a relative of a current senior level
                # person ... for a company other than State Street?" got the home address (State Street, 2026-12-01)
                continue
            if key == "eeo_race" and q.options and _hispanic_choices_only(q.options):
                key = "eeo_hispanic"  # "What is your ethnicity?" offering only Hispanic or Latino (Soros, 2026-11-17)
            if key == "eeo_hispanic" and re.search(r"(?i)\braces?\b", text) and not (
                    q.options and _hispanic_choices_only(q.options)) and (not q.options or any(
                    re.search(r"(?i)\b(asian|white|black|african|native|pacific|indian|two or more)\b", o)
                    for o in q.options)):
                # "What is your race if not Hispanic or Latino?" lists races (Grainger, 2026-12-04: it got "No");
                # "Are you Hispanic or Latino (..., regardless of race)?" with Yes/No stays itself (McKinstry,
                # 2026-12-04: read as race, it found no choice for his race)
                key, confidence = "eeo_race", 0.85
            if key in ("degree", "degree_completed") and q.options and re.search(
                    r"(?i)\bhave you\b.{0,20}\b(completed|finished|earned|obtained)\b", text) and any(
                    re.search(r"(?i)\bin progress\b", o) for o in q.options):
                # "Have you completed your undergraduate or graduate degree?" offering "No - Graduate in progress"
                # (Marmon, 2026-12-04): the degree he's in the middle of; his Master's name guessed "Yes - Graduate"
                key, confidence = "degree_in_progress", 0.9
            if key == "degree" and q.options and any(re.search(r"(?i)\breceived\b|\bcompleted\b", o) for o in q.options) \
                    and any(re.search(_IN_PROGRESS_OPTION, o) for o in q.options):
                # "Degree Status - Please identify your highest degree. Received or the highest degree currently in
                # progress." listing "MS received" and "MS currently pursuing" (Samsung, 2026-12-10: it got "MS received")
                key, confidence = "degree_in_progress", 0.9
            if key.startswith("eeo_") and q.section in ("eeoc", "demographic"):
                confidence = max(confidence, 0.95)  # a question in the EEO survey means what it says
            if key in _NO_RULES and _agrees_to(text):
                return "terms_consent", 0.9
            if obstacle and key not in _NO_RULES and not key.startswith("eeo_") and key != "terms_consent":
                # asks what stands in the way of something this rule says yes to, or of a clearance ("Are you aware of
                # anything that may prevent you from obtaining a government security clearance?" got No: L3Harris,
                # 2026-12-29, while he isn't a U.S. citizen): Claude answers
                return None, 0.0
            return key, confidence
    return None, 0.0


# --------------------------------------------------------------------------- values


@dataclass
class AnswerContext:
    profile: Profile
    cfg: Config
    job: Job
    grad_date: str
    employment: str = "unknown"
    season: Optional[str] = None
    season_year: Optional[int] = None
    approved: AnswersFile = field(default_factory=AnswersFile)
    past_employers: list[str] = field(default_factory=list)
    internships_done: Optional[int] = None  # internship entries in the master list (Vatsal, 2026-11-16)
    projects_done: Optional[int] = None  # projects in the master list
    documents: dict[str, str] = field(default_factory=dict)  # "transcript" / "undergrad_transcript" -> a file that exists
    grades: dict[str, str] = field(default_factory=dict)  # school -> GPA, from data/grades.yaml (forms only, rule 3)
    today: Optional[date] = None  # tests pin it; otherwise the real date
    applied_at_company: Optional[int] = None  # sent applications at this company in the tracker; None = not looked up
    applied_dates_at_company: Optional[list[str]] = None  # their dates (YYYY-MM-DD, "" unknown); None = not looked up
    worked_abroad: Optional[bool] = None  # a job on the resume was outside the U.S.; None = not looked up


@dataclass
class Value:
    text: Optional[str]
    source: str
    aliases: tuple[str, ...] = ()
    candidates: tuple[str, ...] = ()  # alternative forms to try against options, in order
    note: Optional[str] = None
    confidence: float = 1.0
    fallback_other: bool = False  # no good option: suggest "Other" for Vatsal to confirm
    searched: Optional[str] = None  # for a search box whose shown options lack it: the option to search for


@dataclass(frozen=True)
class Pay:
    low: float
    high: float
    period: str  # hour | week | month | year

    @property
    def yearly(self) -> float:
        return (self.low + self.high) / 2 * {"hour": 2080, "week": 52, "month": 12, "year": 1}[self.period]


# "$75,000.00 to $90,000.00 annually" read as $75,000 alone: the cents stopped the range (Northmarq, 2026-12-07).
# Millions and billions are no one's pay: T-Mobile's "$100M incremental revenue every year" and "$6B in annual
# compensation" read as $100 and $6 an hour (2026-12-31)
_MONEY = (r"\$\s?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?(?!\d|[.,]\d))(?![MBTmbt]\b|MM\b|\s?(?i:[mb]n|[mbt]r?illion)\b)"
          r"\s*([kK])?")
# a unit can stand between the two amounts: "$27/hour to $50/hour" (T-Mobile) and "$80,625.00 USD - $134,375.00 USD"
# (Manulife) read as the low end alone, and five forms got it as his salary answer (2026-12-31)
_PAY_UNIT = (r"(?i:\s*(?:USD|(?:/|per\b|an?\b)\s*(?:hour|hr|week|wk|month|mo|year|yr|annum)|hourly|weekly|monthly|yearly|"
             r"annually)\b\.?)")
_TO = r"\s*(?:-{1,2}|\u2013|\u2014|(?i:to)\b"
_PAY_RE = re.compile(_MONEY + r"(?:(?:" + _TO + r"|(?i:and)\b)|" + _PAY_UNIT + "{1,2}" + _TO + r"))\s*"
                     r"(?i:(?:USD|max(?:imum|\.)?)\s*)?" + _MONEY + r")?")  # "$29.00- USD $34.00" (Zebra)
# Rippling writes the range without a dollar sign: "20 - 20 USD per hour" (GreenLancer, 2026-12-17)
_BARE_MONEY = r"(?<![\d.,$])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*([kK])?"
_PAY_USD_RE = re.compile(_BARE_MONEY + r"\s*(?:-|\u2013|\u2014|to)\s*" + _BARE_MONEY + r"\s*USD\b")


# What a posting can pay for each period. Under it is a perk ("$132/month commuter benefit") or a company's revenue
# ("$1.2 billion in annual revenues" gave Apex Tool Group a desired salary of 2000, 2026-12-28); over it is a budget
# ("Manage $400,000+ monthly procurement budget", Atoms)
_PLAUSIBLE = {"hour": (7.25, 500), "week": (250, 15_000), "month": (1_000, 50_000), "year": (10_000, 1_000_000)}


def _pay_period(context: str, low: float) -> Optional[str]:
    if re.search(r"hour|/\s*hr\b|\bhr\b", context):
        return "hour"
    if re.search(r"\bweek", context):
        return "week"
    if re.search(r"\bmonth", context):
        return "month"
    if re.search(r"year|annual|/\s*yr\b|salary", context) or low >= 20000:
        return "year"
    return None


def _own_line(text: str, start: int, end: int) -> str:
    """The line an amount sits on (up to 60 characters before it), lowercased: what that amount is for."""
    line_start = max(text.rfind("\n", 0, start) + 1, start - 60, 0)
    line_end = text.find("\n", end)
    return text[line_start:(line_end if line_end != -1 else len(text))][:200].lower()


def _attached(text: str, start: int, end: int) -> str:
    """What an amount is for: its own sentence, up to a "+", ";" or "plus" after the amount.
    "Pay Rate: $55.00 per hour + relocation stipend and transportation stipend" is pay, and the stipends after the "+"
    are other amounts (iCapital, 2026-12-07); "Tuition reimbursement up to $5,250/year" and "a $5,000 sign-on bonus"
    are benefits."""
    line = _own_line(text, start, end)
    at = line.find(text[start:end].lower())
    if at < 0:
        return line
    before = re.split(r"(?<=[.!?])\s+", line[:at])[-1]
    # its sentence ends there too: "$35/hour to $55/hour. U.S. interns currently receive a $500-per-week housing/
    # relocation stipend" is pay (Astera Labs, 2026-12-31)
    after = re.split(r"\+|;|\bplus\b|(?<=[.!?])\s", line[at + end - start:], maxsplit=1)[0]
    return before + line[at:at + end - start] + after


def _pay_level(line: str) -> Optional[str]:
    """The degree level a pay line is for: "Undergraduate: $23.15-$29.18" / "Graduate: $39.07 - $40.22"."""
    if re.search(r"(?i)\bearned an? bachelor", line):  # his: "for individuals who have earned a bachelor's degree"
        return "graduate"
    if re.search(r"(?i)\bunder\s*-?\s*grad\w*|\bbachelor", line):
        return "undergraduate"
    if re.search(r"(?i)\bgrad(uate)?\b|\bmaster|\bph\.?\s?d\b|\bdoctor|\bmba\b", line):
        return "graduate"
    return None


def _amount_level(text: str, start: int, end: int) -> Optional[str]:
    """The degree level one amount is for, by the words beside it: Skydio's "$47/hr for Undergrad, $53/hr for Masters,
    and $70/hr for PhD students" is one line, and its first rate became the answer (2026-12-31). The words follow the
    amount after "for" or "(", or come before it ("Undergraduate Interns: $23.41/hr; Graduate Interns: $28.32/hr")."""
    line = _own_line(text, start, end)
    at = line.find(text[start:end].lower())
    if at < 0:
        return _pay_level(line)
    after = re.match(r"(?:\s*(?:per|an?|/)?\s*\w+)?\s*(?:for\b|\()([^$]*)", line[at + end - start:])
    return _pay_level(after.group(1) if after else line[:at].rsplit("$", 1)[-1]) or _pay_level(line)


def posted_pay(text: str, level: Optional[str] = None) -> Optional[Pay]:
    """The first pay range a posting states ("$32-$36" hourly, "$120,000 - $150,000" a year), or None. When the
    posting gives one range per degree level, the one for his `level` ("graduate" or "undergraduate"): TerraPower's
    "Undergraduate: $23.15-$29.18" came first and became his answer over "Graduate: $39.07 - $40.22" (2026-12-04)."""
    found: list[tuple[Pay, Optional[str]]] = []
    for m in sorted([*_PAY_RE.finditer(text or ""), *_PAY_USD_RE.finditer(text or "")], key=lambda x: x.start()):
        def amount(number: Optional[str], k: Optional[str]) -> Optional[float]:
            return float(number.replace(",", "")) * (1000 if k else 1) if number else None

        low, high = amount(m.group(1), m.group(2)), amount(m.group(3), m.group(4))
        high = high or low
        if not low or high < low:
            continue
        around = text[max(0, m.start() - 80):m.end() + 40].lower()
        # a benefit's amount isn't pay: Voya's "Tuition reimbursement up to $5,250/year" came before its salary range
        # and became the answer (2026-11-30)
        # (Disco's perks list, "$132/month commuter benefit", came before its "$110,000 - $140,000" and became 2000,
        # 2026-12-16)
        if re.search(r"tuition|reimburse|bonus|stipend|relocation|401\s*\(?k|allowance|credit|sign[- ]on|referral"
                     r"|per diem|wellness|commut|budget", _attached(text, m.start(), m.end())):
            continue
        # the amount's own line says the period first: Voya's "$75,000-$90,000 USD" followed a sentence about
        # prorating "hours", which read as an hourly rate and dropped it (2026-11-30)
        period = _pay_period(_own_line(text, m.start(), m.end()), low) or _pay_period(around, low)
        if period is None and re.search(r"\b(hiring|pay(?: or shift)?|salary|wage|compensation)\s+(range|statement|rate)\b", around):
            # "Hiring Range\n$16.00 - $18.00" names no period: cents under $200 are an hourly rate (Arkansas Blue
            # Cross, 2026-12-02); so is Greenhouse's "Compensation Statement\n\n$23—$23 USD" (Sharp Electronics,
            # 2026-12-29: its salary dropdown was about to get the $70,000 fallback)
            period = "hour" if high < 200 else None
        if period is None:
            continue  # a fee or a bonus, not a pay range
        if period == "year" and high < 200:
            # "the annual base salary range for this role is $25.00 - $34.00" is an hourly rate (Insulet, 2026-12-02)
            period = "hour"
        if not _PLAUSIBLE[period][0] <= low < _PLAUSIBLE[period][1]:
            continue
        if level is None:
            return Pay(low, high, period)
        found.append((Pay(low, high, period), _amount_level(text, m.start(), m.end())))
    return next((p for p, lv in found if lv == level), found[0][0] if found else None)


def _posting_pay(ctx: AnswerContext) -> Optional[Pay]:
    """The pay this run's posting states, when the profile answers salary questions with it. His level picks between
    ranges given per degree (TerraPower's undergraduate and graduate rates, 2026-12-04)."""
    if not ctx.profile.tier2.salary_from_posting:
        return None
    current = next((e for e in ctx.profile.education if e.end == "per_run"), None)
    level = "graduate" if current and re.search(r"(?i)\b(master|doctor|ph\.?\s?d|mba)", current.degree) else \
        "undergraduate" if current else None
    return posted_pay(ctx.job.description_text, level)


def salary_answer(q: FormQuestion, pay: Pay) -> str:
    """The posting's pay for this question, as a plain number: hourly or monthly when it asks that way, otherwise a
    year; rounded."""
    asked = "hour" if re.search(r"(?i)hour", q.label) else "month" if re.search(r"(?i)month", q.label) else "year"
    if asked == "hour":
        value = round(pay.yearly / 2080)
    elif asked == "month":
        value = round(pay.yearly / 12 / 100) * 100
    else:
        value = round(pay.yearly / 1000) * 1000
    return str(value)  # digits only: number boxes (iCIMS: "only the digits 0 to 9") reject "$36 per hour"


# a pay question that wants the base and the bonus named separately
_BASE_AND_BONUS_RE = re.compile(r"(?i)\bbreak\s*(?:it\s+)?down\b.{0,60}\bbonus|\bbase\b[^.?!]{0,60}\b(?:and|&|\+|plus)\b"
                                r"[^.?!]{0,40}\bbonus\w*\s+(?:\w+\s+)?(?:expectations?|requirements?)")
_OPTION_MONEY = r"\$?\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s*([kK])?"


def money_option(amount: float, options: list[str]) -> Optional[str]:
    """The choice a pay amount falls in: 55000 -> "$50,000 – $59,999"; "Below $20,000" and "$400,000 and above" too."""
    def number(digits: str, k: Optional[str]) -> float:
        return float(digits.replace(",", "")) * (1000 if k else 1)

    for option in options:
        o = re.sub(r"[‐-―−]", "-", option).strip()
        if m := re.fullmatch(rf"{_OPTION_MONEY}\s*(?:-|to)\s*{_OPTION_MONEY}(?:\s*(?:per|a|/)\s*\w+)?\W*", o):
            if number(m.group(1), m.group(2)) <= amount <= number(m.group(3), m.group(4)):
                return option
        elif m := re.fullmatch(rf"(?i)(?:below|under|less than|up to)\s*{_OPTION_MONEY}(?:\s*(?:per|a|/)\s*\w+)?\W*", o):
            if amount < number(m.group(1), m.group(2)):
                return option
        elif m := re.fullmatch(rf"(?i){_OPTION_MONEY}\s*(?:\+|and (?:above|up|over|more)|or (?:more|above|higher))"
                               rf"(?:\s*(?:per|a|/)\s*\w+)?\W*", o):
            if amount >= number(m.group(1), m.group(2)):
                return option
        elif m := re.fullmatch(rf"(?i)(?:over|above|more than)\s*{_OPTION_MONEY}(?:\s*(?:per|a|/)\s*\w+)?\W*", o):
            if amount > number(m.group(1), m.group(2)):
                return option
    return None


_NEGATIVE_CHOICE = re.compile(r"(?i)\bwithout\b|\bnot\b|n['\u2019]t\b|\bdecline\b|\bopt(?:[- ])?out\b|^\s*no\b|\brefuse\b")


def affirmative_option(options: list[str]) -> Optional[str]:
    """The one choice that agrees ("...with my application involving AI" over "...without..."), if exactly one does."""
    agree = [o for o in options if not _NEGATIVE_CHOICE.search(o)]
    return agree[0] if len(agree) == 1 else None


def _term_end_of(season: Optional[str], year: Optional[int]) -> Optional[tuple[int, int]]:
    """(year, month) an internship term ends."""
    if not season or not year:
        return None
    return {"spring": (year, 5), "summer": (year, 8), "fall": (year, 12), "winter": (year, 3)}.get(season)


def count_option(n: int, options: list[str]) -> Optional[str]:
    """The choice a count falls in: 26 -> "10+", 2 -> "1-3" ("0", "1-3", "4-6", "10+", "More than 5", "5 or more")."""
    for option in options:
        o = option.lower().replace("–", "-")
        if m := re.fullmatch(r"\s*(\d+)\s*(?:-|to)\s*(\d+)\s*(?:\w+\s*)?", o):
            if int(m.group(1)) <= n <= int(m.group(2)):
                return option
        elif m := re.fullmatch(r"\s*(\d+)\s*(?:\+|or more|and (?:above|up))\s*(?:\w+\s*)?", o):
            if n >= int(m.group(1)):
                return option
        elif m := re.fullmatch(r"\s*(?:more than|over)\s*(\d+)\s*(?:\w+\s*)?", o):
            if n > int(m.group(1)):
                return option
        elif m := re.fullmatch(r"\s*(\d+)\s*", o):
            if n == int(m.group(1)):
                return option
    return None


def _grad_candidates(grad: str) -> tuple[str, ...]:
    my = parse_month_year(grad)
    if not my:
        return (grad,)
    season = "Spring" if my.month <= 6 else ("Summer" if my.month <= 8 else "Fall")
    import calendar

    return (grad, f"{calendar.month_abbr[my.month]} {my.year}", f"{my.month:02d}/{my.year}", f"{my.month}/{my.year}",
            f"{my.year}-{my.month:02d}", f"{season} {my.year}", *(("Winter " + str(my.year),) if my.month == 12 else ()),
            # "Winter '27" for December 2027, "Spring '27" for May 2027 (Direct Supply, 2026-11-16)
            *((f"Winter '{my.year % 100:02d}",) if my.month == 12 else ()), f"{season} '{my.year % 100:02d}",
            season)  # a term without the year: "Spring (April - June)"


# a date asked in three boxes, each named "<question> - Day" (or ": Day"): Pinpoint's graduation date (Wolverine,
# 2027-01-01) got "5", May's number, in its Day box
_DATE_PART_RE = re.compile(r"(?i)\s(?:[-\u2013\u2014]\s*)(month|day|year)\s*$|:\s*(month|day|year)\s*$")

_WRITTEN_DATE_RE = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(?:(\d{1,2})(?:st|nd|rd|th)?,?\s+)?(\d{4})\b")


def _date_part(q: FormQuestion, value: Value) -> Value:
    """The part of a date that one box of a split date asks for: "May 2027" is May, 1 and 2027 (a month stands for its
    first day, as in a full date box), "May 17, 2027" is May, 17 and 2027. Any other question keeps the whole date."""
    asked = _DATE_PART_RE.search(q.label or "")
    when = _WRITTEN_DATE_RE.search(value.text or "") if asked else None
    month_year = parse_month_year(f"{when.group(1)} {when.group(3)}") if when else None
    if not asked or not when or not month_year:
        return value
    part, month = (asked.group(1) or asked.group(2)).lower(), month_year.month
    if part == "year":
        return Value(str(month_year.year), value.source)
    if part == "month":
        name = _MONTH_NAMES[month - 1]
        return Value(name, value.source, candidates=(name, name[:3], f"{month:02d}", str(month)))
    day = int(when.group(2) or 1)
    return Value(str(day), value.source, candidates=(str(day), f"{day:02d}"))


# a written graduation question that asks where he is and what he studies too: "What is your current academic year,
# major/area of study, and expected graduation month and year?" got the date alone (GreenLancer, 2026-12-17)
_ACADEMIC_PARTS_RE = re.compile(r"(?i)\bacademic (year|standing|level|status|classification)\b|\byear in (school|college)\b"
                                r"|\bclass (standing|year|level)\b|\bmajors?\b|\b(area|field|program|course) of study\b"
                                r"|\b(degree|level of study|program) (and|&|/)\b|\bwhat (degree|program)\b")


def _academic_summary(q: FormQuestion, ctx: AnswerContext) -> Optional[str]:
    """For a written question that asks for his program and year as well as his graduation date: his current degree,
    major and school from the profile, with the run's date. None for any other question."""
    if q.options or q.type not in ("text", "textarea") or not _ACADEMIC_PARTS_RE.search(f"{q.label} {q.description or ''}"):
        return None
    entry = next((e for e in ctx.profile.education if e.end == "per_run"), None)
    if entry is None:
        return None
    major = f" in {entry.major}" if entry.major else ""
    text = f"Graduate student: {entry.degree}{major} at {entry.school}, expected graduation {ctx.grad_date}."
    return text if not q.max_length or len(text) <= q.max_length else None


def _school_status(grad: str, today: Optional[date] = None) -> str:
    """Where Vatsal is in his program, from the run's graduation date."""
    my = parse_month_year(grad)
    today = today or date.today()
    months = (my.year - today.year) * 12 + my.month - today.month if my else 0
    if months <= 12:
        return "I'm in my final year of school"
    if months <= 24:
        return "I'm in my second to last year of school"
    return "I'm in an earlier year of school"


def _start_date(ctx: AnswerContext) -> Value:
    sd = ctx.profile.tier2.earliest_start_date
    pick = {("internship", "summer"): sd.summer_internship, ("internship", "spring"): sd.spring_internship,
            ("internship", "fall"): sd.fall_internship}.get((ctx.employment, ctx.season or ""))
    if ctx.employment == "co_op":
        pick = sd.co_op
    elif ctx.employment == "full_time":
        pick = sd.full_time
    elif ctx.employment == "internship" and pick is None and (free := parse_month_year(ctx.cfg.free_from)):
        # no term named (Nelnet, 2026-11-17), or a term with no profile entry (Netic's winter term, 2026-11-30, waited
        # for Vatsal): the first day he's free (free_from, or today once that has passed)
        start = max(date(free.year, free.month, 1), ctx.today or date.today())
        pick = f"{start:%B} {start.day}, {start.year}"
    if not pick or pick.lower() == "ask":
        return Value(None, "profile earliest_start_date", note="start date for this kind of role is 'ask'")
    if ctx.employment == "internship" and ctx.season_year and not re.search(r"\d{4}", pick):
        pick = f"{pick}, {ctx.season_year}"
    return Value(pick, "profile earliest_start_date", candidates=(pick, *_grad_candidates(pick.replace(",", "")
                                                                                         .replace(" 1 ", " "))))


_YES_NO_STATUS = {"work_authorization", "sponsorship", "permanent_work", "f1_student"}
_OTHER_COUNTRIES = {"canada": "Canada", "uk": "United Kingdom", "united kingdom": "United Kingdom", "ireland": "Ireland",
                    "india": "India", "mexico": "Mexico", "germany": "Germany", "france": "France",
                    "netherlands": "Netherlands", "australia": "Australia", "singapore": "Singapore", "japan": "Japan",
                    "israel": "Israel", "poland": "Poland", "spain": "Spain", "brazil": "Brazil",
                    "costa rica": "Costa Rica", "philippines": "Philippines"}


def work_country(text: str) -> Optional[str]:
    """The country a work-authorization or sponsorship question is about when it names one other than the U.S.: "to
    work for Affirm in Canada" (2026-12-01). His profile answers are about the U.S., so they don't carry over."""
    m = re.search(r"(?i)\b(?:in|within)\s+(?:the\s+)?(" + "|".join(_OTHER_COUNTRIES) + r")\b", text)
    if not m or re.search(r"\bUnited States\b|\bU\.S\.(A\.)?|\bUSA?\b|\bAmerica\b", text):
        return None
    return _OTHER_COUNTRIES[m.group(1).lower()]


_COUNT_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
                "ten": 10, "eleven": 11, "twelve": 12, "eighteen": 18, "twenty-four": 24}


def window_start(text: str, today: date) -> tuple[bool, Optional[date]]:
    """A question's look-back window: "within the past 6 months" -> (True, the day 6 months before today). "in the last
    year" counts as one year. (True, None) when there is a window but its length can't be read; (False, None) when the
    question names no window."""
    m = re.search(r"(?i)\b(?:within|in|during|over) the (?:past|last|previous)\s+(?:([\w-]+)\s+)?(day|week|month|year)s?\b",
                  text)
    if not m:
        return False, None
    word = (m.group(1) or "1").lower()
    n = int(word) if word.isdigit() else _COUNT_WORDS.get(word)
    if not n:
        return True, None
    unit = m.group(2).lower()
    if unit in ("day", "week"):
        return True, today - timedelta(days=n * (7 if unit == "week" else 1))
    year, month = divmod(today.year * 12 + today.month - 1 - n * (12 if unit == "year" else 1), 12)
    return True, date(year, month + 1, min(today.day, calendar.monthrange(year, month + 1)[1]))


# One school named in a question: "University of Pennsylvania", "Purdue University", "UPenn", "Penn Engineering".
# Case-sensitive, so "a college or university" names none; generic words before "University" don't count either
_GENERIC_SCHOOL_WORDS = re.compile(r"(?i)^(an?|the|any|your|accredited|recognized|four|four-year|community|public|"
                                   r"private|current|state)$")
_NAMED_SCHOOL_RE = re.compile(r"\bUniversity of(?: the)? [A-Z][\w&.'-]*(?: [A-Z][\w&.'-]*)*"
                              r"|\b[A-Z][\w&.'-]*(?: [A-Z][\w&.'-]*)* (?:University|College|Institute of Technology)\b"
                              r"|\bUPenn\b|\bPenn Engineering\b|\b(?:MIT|CMU|UCLA|USC|NYU|Stanford|Harvard|Princeton|"
                              r"Yale|Cornell|Columbia|Berkeley|Georgia Tech)\b")


def _named_school(label: str) -> Optional[str]:
    for m in _NAMED_SCHOOL_RE.finditer(label or ""):
        words = m.group(0).split()
        while words and _GENERIC_SCHOOL_WORDS.match(words[0]):
            words = words[1:]
        if len(words) >= 2 or (words and words[0] not in ("University", "College")):
            name = " ".join(words)
            if not re.fullmatch(r"(?:University|College|Institute of Technology)", name):
                return name
    return None


def _is_own_school(named: str, education: list[Any]) -> bool:
    """Whether a school a question names is one of his (either name contains the other's distinctive word)."""
    generic = {"university", "college", "of", "the", "institute", "technology", "school", "at", "and"}
    asked = {w for w in re.findall(r"[a-z]+", named.lower()) if w not in generic}
    for e in education:
        own = {w for w in re.findall(r"[a-z]+", (getattr(e, "school", "") or "").lower()) if w not in generic}
        if asked and own and asked & own:
            return True
    return False


_DEGREE_LEVELS = (("associate", r"\bassociate'?s?\s+(degree|program)"),
                  ("bachelor", r"\bbachelor\w*|\bundergrad\w*|\b(4|four)[- ]year (degree|program)"),
                  ("master", r"\bmaster\w*|\bgraduate[- ](level|degree|program|studies|school|students?)\b|"
                             r"\bpost-?graduate\b"),
                  ("doctorate", r"\bph\.?\s?d\b|\bdoctora\w*"))
# "...degree in Computer Science", "...majoring in Computer/Data Science" (not "in progress" or "in good standing")
_FIELD_ASKED = re.compile(r"(?i)\b(degree|major|majoring|program|studies|bachelor'?s|master'?s)\s+in\s+"
                          r"(?!(progress|good standing)\b)"
                          # "Are you studying computer science, information technology, or another related technology
                          # degree?" (Elevance, 2026-12-03): the fields come between "studying" and "degree"
                          r"|\bare you (currently |presently |now )?studying\s+(?!(for|towards?|at|in)\b)\w")


def _levels_named(text: str) -> set[str]:
    """The degree levels a question names ("bachelors, masters, or PhD" -> bachelor, master, doctorate)."""
    return {name for name, rx in _DEGREE_LEVELS if re.search(rx, text or "", re.IGNORECASE)}


def _field_fits(label: str, field_of_study: str) -> bool:
    """Whether a question naming fields of study includes his: every word of it ("Computer/Data Science" has both of
    Computer Science's), or a bucket it belongs to (STEM, a technical field)."""
    words = [w for w in re.findall(r"[a-z]+", (field_of_study or "").lower()) if len(w) > 2]
    if words and all(re.search(rf"(?i)\b{w}", label) for w in words):
        return True
    return bool(re.search(r"\bSTEM\b", label) or re.search(r"(?i)\btechnical (field|discipline|major|degree)s?\b", label))


_ASKS_DETAIL = re.compile(r"(?i)\bwhen (does|do|will|did)\b[^?]{0,60}\bexpir|\bexpir(y|ation) date\b|\bplease (provide|give|"
                          r"share|list|explain|describe|elaborate)\b|\b(additional|more|further) (detail|information|"
                          r"context)\b|\blist any\b")


_NONE_OPTION_RE = re.compile(r"(?i)^\W*(no(ne)?( of (the|these)( above| statements)?)?|no statements? appl(y|ies)( to me)?"
                             r"|not applicable|n/?a)\W*$|\bno statements? appl(y|ies)\b|\bnone of (the|these)\b")
# statements his rules answer No to: military service (2026-11-16), relatives (none, 2026-11-15), government work
# (none in the master list), conflicts of interest and politically exposed people
_NOT_HIS_RE = re.compile(r"(?i)\b(government|military|armed forces|veteran|politically exposed|public official|official"
                         r"|relative|family member|spouse|advisor|adviser|consultant|conflict of interest|debarred"
                         r"|suspended|elected)\b")


# A spoken-language level as proficiency scales name it, closest first: a scale without "Fluent" tops out at
# "Advanced" or "Full Professional Proficiency" short of native.
_LEVEL_FORMS = {
    "fluent": ("Fluent", "Full Professional Proficiency", "Advanced", "Expert", "Proficient"),
    "native": ("Native", "Native or Bilingual Proficiency", "Bilingual", "Fluent"),
}


# fields that take in Computer Science when a posting names them; never bare "engineering" (mechanical, electrical)
_COMPUTING_FIELDS = (r"\bcomputer (science|engineering)\b|\b(software engineering|data science|computing)\b|"
                     r"\binformation (systems|technology|science)\b|(?-i:\bSTEM\b)")


def _yes_no(options: list[str]) -> list[str]:
    """[the Yes option, the No option] when a choice is a plain yes or no, else []."""
    yes = [o for o in options if re.fullmatch(r"(?i)\W*yes\W*", o)]
    no = [o for o in options if re.fullmatch(r"(?i)\W*no\W*", o)]
    return [yes[0], no[0]] if len(yes) == 1 and len(no) == 1 and len(options) == 2 else []


def _bachelor_names(degree: str) -> tuple[str, ...]:
    """A list without his Bachelor of Engineering has the science degree as the closest: JazzHR's "College - Bachelor of
    Arts", "Fine Arts" and "Science" got Arts, the first of them (Flexi Software, 2027-01-01)."""
    return (degree, "Bachelor of Science") if re.search(r"(?i)\bbachelor of (engineering|technology)\b", degree) else ()


def value_for(key: str, q: FormQuestion, ctx: AnswerContext) -> Value:
    t1, t2 = ctx.profile.tier1, ctx.profile.tier2
    text = f"{q.label} {q.description or ''}"

    def tier2(item: object, name: str, **kw: object) -> Value:
        auto = getattr(item, "auto_answer", True)
        value = getattr(item, "value", None)
        return Value(value, f"profile tier2.{name}", confidence=1.0 if auto else 0.7, **kw)  # type: ignore[arg-type]

    if key in ("spoken_language", "language_level", "language_fluent"):  # (Vatsal, 2026-11-21: English, Fluent)
        if not t1.spoken_languages:
            return Value(None, "profile spoken_languages", note="your spoken languages aren't in the profile")
        language, level = t1.spoken_languages[0].language, t1.spoken_languages[0].level
        if key == "spoken_language":
            return Value(language, "profile spoken_languages")
        if key == "language_fluent":
            return Value("Yes" if re.search(r"(?i)fluent|native|bilingual", level) else "No",
                         "profile spoken_languages")
        return Value(level, "profile spoken_languages", candidates=_LEVEL_FORMS.get(level.strip().lower(), (level,)))
    if key == "address_line_extra":
        return Value(None, "nothing for a third address line")
    if key == "none_apply":  # "No statements apply to me" when every statement is one his rules answer No to
        none = [o for o in q.options if _NONE_OPTION_RE.search(o)]
        rest = [o for o in q.options if o not in none]
        if len(none) == 1 and rest and all(_NOT_HIS_RE.search(o) for o in rest):
            return Value(none[0], "his rules: no government service, military, relatives in office or advisory roles")
        return Value(None, "a list of statements that need his answer")
    if key == "first_name":
        return Value(t1.first_name, "profile first_name")
    if key == "last_name":
        return Value(t1.last_name, "profile last_name")
    if key == "preferred_first_name":
        name = t1.preferred_name or t1.first_name
        return Value(name.split()[0] if name and "first" in q.label.lower() else name, "profile preferred_name")
    if key == "full_name":
        return Value(t1.full_name, "profile full_name")
    if key == "signature_and_date":
        return Value(f"{t1.full_name}, {date.today().strftime('%m/%d/%Y')}" if t1.full_name else None,
                     "profile full_name and today's date (a typed signature)")
    if key == "name_and_agency":
        return Value(f"{t1.full_name}, N/A" if t1.full_name else None, "profile full_name; no agency (he applies himself)")
    if key == "email":
        return Value(t1.email, "profile email")
    if key == "phone":
        digits = re.sub(r"\D", "", t1.phone or "")
        if ctx.job is not None and ctx.job.ats not in _PLUS_PHONE_SITES and len(digits) == 11 and digits[0] == "1":
            # company sites often reject "+": "Only use digits (0-9), dashes (-) or parentheses ()" (Boston Scientific,
            # 2026-11-17), so a US number goes in as 206-555-0100
            return Value(f"{digits[1:4]}-{digits[4:7]}-{digits[7:]}", "profile phone (US format for this site)")
        return Value(t1.phone, "profile phone")
    if key == "phone_type":
        # BMO's Workday lists only Business/Personal Primary/Secondary (2026-11-18): his mobile is his personal primary
        # Freddie Mac's lists Cellular / Corporate Cellular / Phone; Tyson's Cellphone / Fax / Landline (2026-12-14)
        return Value("Mobile", "your phone is a mobile", aliases=("mobile", "cell", "cell phone", "mobile phone",
                                                                  "cellular", "cellphone"),
                     candidates=("Mobile", "Cell", "Cellular", "Cellphone", "Personal Primary", "Personal", "Home"))
    if key == "phone_country_code":
        us = (t1.phone or "").replace(" ", "").startswith("+1")
        return Value("United States of America (+1)" if us else None, "profile phone", aliases=("+1", "united states"))
    if key == "phone_extension":
        return Value(None, "", note="no extension")
    if key in ("linkedin_url", "github_url", "portfolio_url"):
        url = {"linkedin_url": t1.linkedin_url, "github_url": t1.github_url, "portfolio_url": t1.portfolio_url}[key]
        # "Do you have a LinkedIn profile?" with Yes and No (CSI, 2026-12-08): he has one, so Yes
        if url and any(re.fullmatch(r"\W*yes\W*", o, re.I) for o in q.options or ()):
            return Value("Yes", f"profile {key} (he has one)")
        return Value(url, f"profile {key}")
    if key == "school_in_us":  # Northeastern University, in Boston
        return Value("Yes", "profile school (Northeastern University, Boston)", confidence=1.0)
    if key == "school":  # a list without his school: "Other" (Heartflow's 15 schools, 2026-12-07)
        return Value(t1.current_school, "profile current_school", fallback_other=True)
    if key == "degree_in_progress":  # the choice that names the degree still in progress (key_for: only with one)
        current = next((e for e in ctx.profile.education if e.end == "per_run"), None)
        graduate = bool(current and re.search(r"(?i)\b(master|doctor|ph\.?\s?d|mba)", current.degree))
        for option in q.options if current else []:
            if re.search(_IN_PROGRESS_OPTION, option) and bool(re.search(r"(?i)\bundergrad", option)) != graduate \
                    and (not graduate or re.search(r"(?i)\bgraduate\b|\bmaster|\bM\.?S\.?(?!\w)", option)):
                return Value(option, "profile education (the degree in progress)")
        return Value(None, "profile education", note="no choice names the degree in progress")
    if key == "degree_completed":
        done = [e for e in ctx.profile.education if e.end != "per_run"]
        if not done:
            return Value(None, "profile education", note="no finished degree in the profile")
        bachelor = re.search(r"(?i)\bbachelor", done[0].degree)
        return Value(done[0].degree, "profile education (finished degree)",
                     # Merck's Workday list writes it "BA/BS/BSN" (2026-11-24)
                     aliases=("bachelor", "bachelors", "bachelor's", "undergraduate", "4 year", "ba", "bs", "bsc")
                     if bachelor else (), candidates=_bachelor_names(done[0].degree))
    # "What did you get your undergrad degree in?" and "What was your undergraduate major?" ask about his bachelor's,
    # not the master's he's in: Wonderschool's got "Master of Science" and "Computer Science" (2026-12-18)
    if key in ("degree", "major") and re.search(r"(?i)\bunder ?grad\w*|\bbachelor", text):
        bachelor = next((e for e in ctx.profile.education if re.match(r"(?i)bachelor", e.degree)), None)
        if bachelor is not None:
            if key == "major":
                return Value(bachelor.major, "profile education (bachelor's major)")
            if not q.options and re.search(r"(?i)\bdegree in\b|\bin what\b|\bfield\b", text):
                return Value(f"{bachelor.degree} in {bachelor.major}", "profile education (bachelor's degree and field)")
            return Value(bachelor.degree, "profile education (bachelor's degree)",
                         aliases=("bachelor", "bachelors", "bachelor's", "undergraduate", "4 year", "ba", "bs", "bsc"),
                         candidates=_bachelor_names(bachelor.degree))
    if key == "degree":
        return Value(t1.degree, "profile degree", aliases=("master", "masters", "ms", "m s", "graduate"))
    if key == "major_fits":
        if not _yes_no(q.options):  # "Please list your major and coursework relevant to this position"
            return Value(t1.major, "profile major")
        if t1.major and re.search(rf"(?i)\b{re.escape(t1.major)}\b|{_COMPUTING_FIELDS}", ctx.job.description_text or ""):
            return Value("Yes", f"the posting names his field ({t1.major})")
        return Value(None, "profile major", note=f"the posting's fields don't name {t1.major}: a judgment call")
    if key == "major":
        return Value(t1.major, "profile major")
    if key == "high_school_diploma":
        return Value("Yes", "profile education (a bachelor's degree, so a high school diploma)",
                     aliases=("yes", "high school diploma", "diploma"))
    if key == "grad_in_window":
        from .eligibility import _grad_window

        lower, upper, _ = _grad_window([q.label], ctx.today)
        mine = parse_month_year(ctx.grad_date)
        if not mine or not (lower or upper):
            return Value(None, "this run's graduation date", note="couldn't read the question's window")
        inside = (not lower or (mine.year, mine.month) >= lower) and (not upper or (mine.year, mine.month) <= upper)
        return Value("Yes" if inside else "No", f"this run's graduation date ({ctx.grad_date}) against the window")
    if key == "graduation_date":
        if (whole := _academic_summary(q, ctx)) is not None:
            return Value(whole, "this run's graduation date, with his degree, major and school (the question asks for "
                         "them too)")
        return Value(ctx.grad_date, "this run's graduation date", candidates=_grad_candidates(ctx.grad_date),
                     fallback_other=True)  # no option for it: "Other", then the date in the follow-up box
    current = next((e for e in ctx.profile.education if e.end == "per_run"), None)
    if key == "returning_to_school":
        grad, end = parse_month_year(ctx.grad_date), _term_end_of(ctx.season, ctx.season_year)
        if ctx.employment != "internship" or not grad or not end:
            return Value(None, "this run's graduation date", note="no internship term to compare with")
        back = (grad.year, grad.month) > end
        return Value("Yes" if back else "No", f"this run's graduation date ({ctx.grad_date}) and the internship term")
    if key == "enrolled":
        if (named := _named_school(q.label)) and not _is_own_school(named, ctx.profile.education):
            # "Are you currently enrolled at, or about to graduate from, a UPenn Engineering Program?" (CodeRabbit,
            # 2026-11-25) asks about one school, not whether he's a student
            return Value("No", f"profile education (the question names {named}, not his school)")
        status = [o for o in q.options if re.fullmatch(r"(?i)\W*(currently )?enrolled\W*", o)]
        if current and status:  # a status list: he's in his master's now (Vatsal, 2026-12-02)
            return Value(status[0], "profile education (a master's in progress)")
        program = [o for o in q.options if re.search(r"(?i)\bmaster", o)]
        if current and q.options and not any(re.fullmatch(r"(?i)\W*(yes|no)\b.*", o) for o in q.options):
            # "What academic program are you currently enrolled in?" lists programs, not Yes/No (Plains, 2026-11-24)
            return Value(program[0] if len(program) == 1 else None, "profile education (a master's in progress)",
                         note=None if len(program) == 1 else "no single master's program among the choices")
        label = q.label.replace("’", "'")
        levels, own = _levels_named(label), _levels_named(current.degree) if current else set()
        # "Are you currently pursuing a Bachelor's or higher degree in Computer Science, Software or Computer
        # Engineering?" (Boston Scientific, 2026-12-08): every level above the one named counts too
        if levels and re.search(r"(?i)\bor (higher|above|greater|more advanced)\b|\bor an? (higher|advanced) degree\b",
                                label):
            order = [name for name, _ in _DEGREE_LEVELS]
            levels = set(order[min(order.index(n) for n in levels):])
        if current and levels and own and not levels & own:
            # "Are you currently pursuing a Bachelor's degree?" names only degrees he isn't working on
            return Value("No", f"profile education (his {current.degree} isn't among the degrees named)")
        if current and _FIELD_ASKED.search(label) and not _field_fits(label, current.major):
            # "...a degree in Nursing?": only a field that includes his is a yes
            return Value(None, "profile education", note=f"names a field of study: is his {current.major} among them?")
        return Value("Yes" if current else None, "profile education (a program in progress)")
    if key == "school_status" and current:
        # "What year in college are you?" lists "Masters" beside the undergraduate years (Intel, 2026-12-01)
        # "Post Graduate" beside Freshman...Senior (Elevance, 2026-12-03)
        masters = [o for o in q.options if re.search(r"(?i)\bmaster'?s?\b|\bgraduate (student|school|program)\b|"
                                                     r"^\W*post[- ]?graduate\W*$", o)
                   and not re.search(r"(?i)doctor|ph\.?d|continuing|undergrad|senior", o)]
        if len(masters) == 1:
            return Value(masters[0], "profile education (a master's in progress)")
        return Value(_school_status(ctx.grad_date), "this run's graduation date",
                     aliases=("final year", "last year", "senior") if _school_status(ctx.grad_date).endswith("final year")
                     else ())
    if key in _YES_NO_STATUS and not q.options and _ASKS_DETAIL.search(q.label):
        # "If you have a current work authorization/status, when does it expire?" and "Please provide additional detail
        # about your sponsorship needs..." want a date or an explanation, not the yes/no answer (Akuna, 2026-11-18)
        return Value(None, key, note="asks for a date or details about his status, not a yes or no: Vatsal answers it")
    country = work_country(text) if key in ("work_authorization", "sponsorship") else None
    if country:
        if not t1.citizenship:
            return Value(None, "profile citizenship", note=f"about working in {country}, not the U.S.: Vatsal answers it")
        citizen = _OTHER_COUNTRIES.get(t1.citizenship.strip().lower(), t1.citizenship.strip()) == country
        yes = citizen if key == "work_authorization" else not citizen
        return Value("Yes" if yes else "No", f"profile citizenship (the question is about working in {country})")
    if key == "no_obstacle":
        why = "rule: nothing stands in the way of on-site work, moving, the hours or a background check (Vatsal, 2026-11-15)"
        if q.options:
            no = [o for o in q.options if re.search(r"(?i)^\W*(no|none|n/?a)\b", o)]
            return Value(no[0], why) if len(no) == 1 else Value(None, why, note="no single 'No' choice to pick")
        return Value("No." if q.type == "textarea" else "No", why)
    if key == "stays_opted_in":  # "Would you like to opt out of AI screening?" (Vatsal, 2026-11-14: always the opted-in choice)
        return Value("No", "rule: he stays opted in (Vatsal, 2026-11-14)")
    if key == "relocation_help":
        return Value(None, "", note="he'd move at his own cost: No, or Yes only when the posting offers relocation help "
                                    "(Claude answers)")
    if key == "employer_abroad":  # Kalini, in India ("Have you ever been employed by a non-U.S. entity?", INL: answered No)
        if ctx.worked_abroad is None:
            return Value(None, "master list", note="whether a past employer was outside the U.S.: Claude answers")
        return Value("Yes" if ctx.worked_abroad else "No", "master list: where his past jobs were")
    if key == "spouse_visa":
        f1 = (tier2(t2.f1_student, "f1_student").text or "").strip().lower()
        return Value("No" if f1 in ("yes", "true") else None, "profile f1_student (his own status, not a spouse's)")
    if key == "more_information":
        return Value("Yes", "rule: willing to give more information when asked")
    if key == "work_authorization":
        # "Yes, without restrictions" / "Yes, with company sponsorship" / "No" (Invesco, 2026-12-05): which Yes is his call
        # ("Yes", "No" and "Yes, but will require sponsorship" has a plain one)
        yeses = [o for o in q.options if re.match(r"(?i)\W*yes\b", o)]
        if len(yeses) > 1 and not any(re.fullmatch(r"(?i)\W*yes\W*", o) for o in yeses):
            # "Yes, on an unrestricted and indefinite basis" went out on six Trimble applications beside "Yes, with
            # restrictions and/or for a fixed time" (2026-12-01 to 12-17): a visa's right to work has limits
            limited = [o for o in yeses if re.search(r"(?i)\b(with restrictions?|restricted|fixed|temporar\w*|limited)\b", o)
                       and not re.search(r"(?i)\b(without|unrestricted|not restricted|unlimited)\b", o)]
            if len(limited) == 1:
                return Value(limited[0], "rule: a visa's right to work has limits (Vatsal, 2026-11-17)")
            return Value(None, "profile tier2.work_authorization", note="more than one kind of Yes: which one fits isn't a rule")
        if re.search(r"(?i)\b(?:does not|do not|doesn['\u2019]t|not) includ\w*\b[^.?]{0,40}\b(?:practical training|OPT|CPT|F-?1|"
                     r"student)\b", text):
            # "Are you authorized to work in the United States? This does not include practical training." (Viavi)
            return Value("No", "rule: authorized through CPT/OPT, which the question leaves out")
        if re.search(r"(?i)\bwithout\b.{0,60}\bsponsor", text) and re.search(
                r"(?i)\b(OPT|CPT|optional practical training|curricular practical training|temporary (work )?"
                r"authori[sz]ation)\b", text):
            # "...without the need for employer sponsorship now or in the future (including after the expiration of any
            # temporary work authorization such as OPT or CPT)?" counts the time after his OPT as needing sponsorship:
            # the profile's Yes was planned (RAVE Aerospace, 2026-12-23)
            return Value("No", "rule: authorized without sponsorship, counted past OPT/CPT (his authorization is temporary)")
        return tier2(t2.work_authorization, "work_authorization")
    if key == "visa_status":
        none = re.search(r"(?i)\b(not applicable|n/?a)\b[^.?]{0,60}\b(do not|don't) (require|need)\b|\b(do not|don't) "
                         r"(require|need)\b[^.?]{0,60}\b(not applicable|n/?a)\b", text)
        needs = (tier2(t2.sponsorship, "sponsorship").text or "").strip().lower()
        if none and needs == "no":
            word = "NA" if re.search(r"\bNA\b", text) else "Not Applicable"
            pick = next((o for o in q.options if re.search(r"(?i)not applicable|^n/?a$", o)), word)
            return Value(pick, "the question's own instruction (no sponsorship needed)")
        return Value(None, "visa type", note="names a visa type: Vatsal answers it (CLAUDE.md)")
    if key == "f1_student":
        return tier2(t2.f1_student, "f1_student")
    if key == "visa_type":
        f1 = (tier2(t2.f1_student, "f1_student").text or "").strip().lower()
        return Value("F-1" if f1 in ("yes", "true") else None, "profile f1_student")
    if key == "permanent_work":
        given = tier2(t2.us_citizen_or_permanent_resident, "us_citizen_or_permanent_resident")
        yes = (given.text or "").strip().lower() in ("yes", "true")
        return Value("Yes" if yes else "No", "profile us_citizen_or_permanent_resident (permanent right to work)")
    if key == "sponsorship":
        # "Should you require sponsorship in the future, please note below which type of sponsorship (e.g. H1-B, O-1,
        # STEM OPT, etc.)" asks for a kind, not yes or no: the CPT/OPT rule put "Yes" in it, beside "No" to the yes-or-no
        # question above it (Prophet, 2026-12-17). Which kind he'd need, and whether OPT counts there, is his to say.
        if not q.options and q.type in ("text", "textarea") and re.search(
                r"(?i)\b(?:which|what)\s+(?:type|kind|category|form)s?\b|\btypes? of (?:visa|sponsorship)\b", text):
            return Value(None, "rule: which kind of sponsorship",
                         note="asks which kind of sponsorship you'd need, which only you can say")
        # "Your answer should be "No" to this question if you are: (1) a U.S. Citizen, or (2) a Lawful Permanent Resident..."
        # (Caterpillar, 2026-12-09): by its own words his would be Yes, by his rule No
        if re.search(r"(?i)\b(?:answer|respond|select|choose)\b[^?]{0,30}\W+no\W[^?]{0,40}\bif you are\b[^?]{0,40}\bcitizen\b", text):
            return Value(None, "rule: sponsorship", note="tells citizens and permanent residents to answer No: yours to answer")
        text = re.sub(r"(?i)\bF-?1\s+to\s+H-?1-?B\b", "H-1B", text)  # a change to H-1B, not F-1 itself as sponsorship
        text = re.sub(r"(?i)\bSTEM\s+extensions?\b", "STEM OPT extension", text)  # Walmart, 2026-12-10
        # "support such as a I-983 training form" (WM, 2026-12-01): the I-983 is STEM OPT's training plan
        mentions = re.search(r"\b(CPT|OPT|F-?1|I-?983)\b", f"{text} {' '.join(q.options)}")
        # "employer or school sponsorship" (GE Appliances, 2026-12-03): an F-1 student's CPT comes through the school
        mentions = mentions or re.search(r"(?i)\b(school|university)\s+sponsor", text)
        # "(i.e., H-1B, Visa Status, OPT, L2)" defines sponsorship to include OPT (Badger Meter, 2026-11-23)
        # "(ex: F-1 student visa, H-1B visa status)" gives F-1 as a kind of sponsorship (Cboe, 2026-11-24), like the
        # "(e.g. H-1B visa status, current F-1 visa)" question Vatsal answered Yes on 2026-11-15
        # "(example: the application or transfer of F-1 STEM OPT extension, H-1B ...)" (Bank of America, 2026-11-25)
        # '(Select "Yes" if you are currently on an F-1 OPT/STEM OPT ... visa)' (Trimble, 2026-12-01)
        includes = re.search(r"(includ\w*|such as|e\.g\.|i\.e\.|\bex\b[:.]?|\bexamples?\b|means|counts?|consider\w*)"
                             r"[^?]{0,60}?\b(CPT|OPT|F-?1|I-?983)\b"
                             # "...includes but is not limited to the following: H-1B, H-1B1, J-1, TN, E-3, O-1, job
                             # portability benefit (I-485 Supplement Js), F-1 CPT, F-1 STEM OPT..." (GEICO, 2026-12-08)
                             r"|\bincludes?,? but (is |are )?not limited to\b[^?]{0,200}?\b(CPT|OPT|F-?1|I-?983)\b"
                             # a bare list of visa kinds: "require sponsorship (H1B, F1, J1, TN, etc.)" (Tactile,
                             # 2026-12-04); "sponsorship (CPT/OPT)" alone, with no work visa beside it, stays unclear
                             r"|\bsponsor\w*\s*\((?=[^)]*\bH-?1-?B\b)[^)]{0,60}?\b(CPT|OPT|F-?1)\b"
                             r"|\b(CPT|OPT)\b[^.?]{0,40}\b(count|includ|consider)"
                             r"|\b(select|answer|choose|check)\W+yes\W+if\b[^?]{0,60}?\b(CPT|OPT|F-?1)\b"
                             # "Note: Individuals working pursuant to F-1 OPT/STEM OPT/CPT and planning to ask for
                             # employment sponsorship in the future should answer "Yes."" (Republic Services, 2026-12-16)
                             r"|\b(CPT|OPT|F-?1)\b[^?]{0,120}?\bshould\s+(answer|select|choose|check)\W+yes\b"
                             # "...and/or will you require issuance of an F-1 Curricular Practical Training letter or
                             # completion/signature of a Form I-983 STEM OPT Training Plan?" (Disney, 2026-12-02)
                             r"|\b(and/or|or)\s+(will you\s+)?(require|need)\b[^?]{0,80}?\b(CPT|OPT|F-?1|I-?983|"
                             r"curricular practical training)\b", text, re.I)
        # "not including OPT" or "other than F-1" leaves student status out of it
        excludes = re.search(r"(not includ\w*|exclud\w*|other than|except\w*|aside from)[^?]{0,40}?\b(CPT|OPT|F-?1)\b",
                             text, re.I)
        if mentions and includes and not excludes and t2.sponsorship.yes_when_question_includes_cpt_opt:
            return Value("Yes", "rule: sponsorship that includes CPT/OPT")
        if mentions:
            return Value(None, "rule: sponsorship and CPT/OPT",
                         note="names CPT/OPT/F-1 (in the question or its choices) without saying they count")
        given = tier2(t2.sponsorship, "sponsorship")
        if not q.options or _yes_no(q.options):
            # "I will not require sponsorship now or in the future.", "Do you confirm you do not need sponsorship?"
            says_not = re.search(r"(?i)(?<!\bif )\b(?:you|I) (?:do|will|would) not\b[^.?]{0,60}?\b(?:require|need)\b[^.?]{0,60}?"
                                 r"\bsponsor", text)
            if says_not and not _NEEDS_SPONSOR_RE.search(text[:says_not.start()]):
                turned = {"no": "Yes", "yes": "No"}.get((given.text or "").strip().lower())
                return Value(turned, given.source, confidence=given.confidence)
        if (given.text or "").strip().lower() == "no":
            # "I do not need any sponsorship" / "I do need sponsorship" (Arkansas Blue Cross, 2026-12-02)
            given.aliases = tuple(given.aliases) + ("do not need", "don't need", "do not require", "will not require")
        return given
    if key == "citizen_of_listed":
        if not t1.citizenship:
            return Value(None, "profile citizenship")
        listed = re.search(rf"(?i)\b{re.escape(t1.citizenship)}\b", q.label)
        return Value("Yes" if listed else "No", "profile citizenship (checked against the countries listed)")
    if key == "credit_hours":
        return Value(None, "", note="credit hours aren't in the master list or profile: yours to give")
    if key == "export_license_listed":  # a license only a citizen of the listed countries needs (RTX, 2026-12-08)
        why = "profile citizenship (not one of the countries that need an export license)"
        if not t1.citizenship or re.search(rf"(?i)\b{re.escape(t1.citizenship)}\b", f"{q.label} {q.description or ''}"):
            return Value(None, "profile citizenship", note="your citizenship is on the export-license list: your call")
        if not q.options:
            return Value("No", why)
        go = [o for o in q.options if re.search(r"(?i)\b(proceed|continue)\b", o)
              and not re.search(r"(?i)\bnot\b|n't\b", o)] or [o for o in q.options if re.search(r"(?i)^\W*no\b", o)]
        return Value(go[0], why) if len(go) == 1 else Value(None, why, note="no single choice that goes on")
    if key == "listed_residency":
        return Value(None, "", note="permanent residency in the listed countries isn't in the profile: Claude answers")
    if key == "reside_in_place":
        return _reside_in(q, t1.address)
    if key == "other_citizenship":  # a citizenship besides the U.S. one (Draper, 2026-11-20)
        if not t1.citizenship:
            return Value(None, "profile citizenship")
        parts = [p.strip() for p in re.split(r",|/|;|&|\band\b", t1.citizenship) if p.strip()]
        us = r"(?i)(the )?(u\.?\s?s\.?a?\.?|united states( of america)?|american)"
        other = any(not re.fullmatch(us, p) for p in parts)
        return Value("Yes" if other else "No", "profile citizenship (a country other than the U.S.)")
    if key == "dual_citizenship":  # one citizenship in the profile: none to name (Vertiv, 2026-11-19)
        single = bool(t1.citizenship) and not re.search(r",|/|;|&|\band\b", t1.citizenship)
        if not single:
            return Value(None, "profile citizenship", note="more than one citizenship: Vatsal answers")
        return Value("N/A" if not q.options else "No", "profile citizenship (one)",
                     aliases=("no", "none", "n/a", "not applicable"))
    if key == "citizenship_country":  # from the profile (Vatsal, 2026-11-16)
        if not t1.citizenship:
            return Value(None, "profile citizenship")
        year = re.search(r"\byear\b", q.label, re.I) and t1.citizenship_since
        text = f"{t1.citizenship}, since {t1.citizenship_since} (by birth)" if year and not q.options else t1.citizenship
        return Value(text, "profile citizenship")
    if key == "us_citizen":
        given = tier2(t2.us_citizen_or_permanent_resident, "us_citizen_or_permanent_resident")
        yes_no = any(_norm(o) in ("yes", "no") for o in q.options)
        if q.options and not yes_no and (given.text or "").strip().lower() in ("no", "false"):
            # a list of statuses (US Citizen, Permanent Resident, Protected Person, None): none of them (Vatsal,
            # 2026-11-15)
            none = [o for o in q.options if re.search(r"(?i)^\W*none\b|none of (the )?(above|these)|^\W*neither\b|"
                                                       r"not an? u\.?\s?s\.? (citizen|person)|non-u\.?\s?s|"
                                                       r"^\W*all others\b.{0,40}\bvisa holder|"  # ASML
                                                       r"^\W*(a )?visa holder\W*$", o)]  # Atlanta Fed, 2026-12-01
            if len(none) == 1:
                return Value(none[0], "profile us_citizen_or_permanent_resident (none of these statuses)",
                             confidence=given.confidence)
        return given
    if key == "sms_consent":
        # every one answered so far opted in (Visa "Opt-In", Lucid "Yes", Rippling "Yes - I consent to receiving text
        # messages", remembered 2026-11-19 to 2026-11-23); Rippling keeps Apply off until it's picked (FieldPulse,
        # 2026-12-08), though it isn't marked required
        yes = [o for o in q.options if re.search(r"(?i)^\W*(yes|opt[- ]?in|i (consent|agree)|agree|accept)\b", o)
               and not re.search(r"(?i)\b(not|don't|do not|decline|opt[- ]?out)\b", o)]
        if len(yes) == 1:
            return Value(yes[0], "rule: text-message updates, opted in as in every earlier answer")
        return Value(None, "", note="a text-message consent choice: Claude answers it")
    if key == "hours_per_week":
        role = f"{ctx.job.role_title if ctx.job is not None else ''} {q.label}"
        if re.search(r"(?i)\bsummer\b|\bfull[- ]time\b", role):
            return Value("40", "rule: a summer internship or full-time role is full time, 40 hours a week")
        return Value(None, "rule: hours per week", note="school-year hours are Vatsal's to give")
    if key == "onsite_ok":
        # "This internship is onsite ... 5 days a week (Mon-Fri). How many days per week can you work onsite in
        # Fremont?" as a text box got "Yes" (Anyware Robotics, 2026-12-24): the days the question names, 5 if none
        if not q.options and re.search(r"(?i)\bhow many days\b", q.label):
            m = re.search(r"(?i)\b([1-7])\s*days?\s*(?:a|per|each)\s*week\b", text)
            days = m.group(1) if m else "5"
            return Value(days if q.type == "number" else f"{days} days a week",
                         "rule: on-site work is yes, every day the office asks (Vatsal, 2026-11-15)")
        # "Yes, I am local and can work out of the office" beside "I need to relocate but can work out of the office":
        # he lives elsewhere, so the relocating yes unless the office is in his own city (Cognitiv's San Mateo office
        # got "I am local", 2026-12-23)
        if q.options:
            home = (t1.address.city or "").strip().lower()
            where = f"{q.label} {ctx.job.location if ctx.job is not None else ''}".lower()
            in_town = bool(home) and re.search(rf"\b{re.escape(home)}\b", where) is not None
            refusal = re.compile(r"(?i)^\s*no\b|\b(cannot|can't|unable|not able|won't|will not)\b")
            moving = [o for o in q.options if re.search(r"(?i)\brelocat", o) and not refusal.search(o)]
            local = [o for o in q.options if re.search(r"(?i)\b(?:i am|i'm|currently)\s+(?:local|in the area)\b", o)
                     and not refusal.search(o)]
            if len(moving) == 1 and len(local) == 1:
                pick = local[0] if in_town else moving[0]
                return Value(pick, "rule: on-site work is yes, relocating where the office isn't his city (Vatsal, "
                                   "2026-11-15 and 2026-11-17)", confidence=0.95)
        return Value("Yes", "rule: commuting and on-site work, always yes (Vatsal, 2026-11-15)",
                     aliases=("yes", "i can", "i am willing", "i am able"))
    open_to_all = "all" in (t1.work_location_preferences or "").lower()
    if key in ("relocate", "work_location") and q.type == "multi_select" and q.options and open_to_all:
        # every place, never the refusal or the write-in beside them ("Texas; Vermont; Not willing to relocate",
        # National Life, 2026-12-08)
        places = [o for o in q.options if not _NOT_A_PLACE.search(o)]
        if places:
            return Value("; ".join(places), "profile work_location_preferences (open to all)", confidence=0.95)
    if key == "relocate" and re.search(r"(?i)\b(?:would|will|do) you (?:need|have) to relocate\b", text) and (
            not q.options or _yes_no(q.options)):  # whether the job is somewhere else, not whether he'd go
        home, office = (t1.address.city or "").strip().lower(), (ctx.job.location or "").lower() if ctx.job is not None else ""
        if not home or not office or "remote" in office:
            return Value(None, "", note="whether this job's office is away from home: Claude answers")
        return Value("No" if re.search(rf"\b{re.escape(home)}\b", office) else "Yes", "rule: the office's city against his own")
    if key == "relocate":
        # "Are you open to relocation?" listing offices ("San Francisco, CA", "Seattle, WA", ...) takes the posting's own
        # city: Twitch's San Francisco role got "Seattle, WA", remembered from its Seattle role (2026-12-17)
        willing = (t1.willing_to_relocate or "").strip().lower() in ("yes", "true")
        # "What is the address from which you plan on working? If you would need to relocate, please type 'relocating'."
        # names the word to type: it got "Yes" (Anthropic, 2026-12-18)
        typed = re.search(r"(?i)\btype\s+['\"“‘]?(relocating|relocate|willing to relocate)\b", text)
        if typed and not q.options and willing:
            return Value(typed.group(1).lower(), "rule: the word the form asks a relocating applicant to type")
        # "Which city and state do you live in now? If outside the SF Bay Area, are you willing to relocate to Fremont
        # before starting, and by when?" got "Yes" (Anyware Robotics, 2026-12-18 and 2026-12-24): where he lives, then
        # the yes, before the start date the form gets elsewhere
        lives = re.search(r"(?i)\b(which|what) city\b|\bwhere do you (currently )?live\b|\blive in now\b", q.label)
        if lives and not q.options and willing and t1.address.city:
            a = t1.address
            place = ", ".join(p for p in (a.city, _US_STATES.get((a.state or "").upper(), a.state or "")) if p)
            office = re.split(r"[,;|/(]", ctx.job.location or "")[0].strip() if ctx.job is not None else ""
            if office and office.lower() == a.city.strip().lower():  # the office is in his own city: nothing to move
                return Value(f"I live in {place}.", "profile address")
            answer = f"I live in {place}. Yes, I'm willing to relocate{' to ' + office if office else ''} before starting"
            start = _start_date(ctx).text if re.search(r"(?i)\bby when\b|\bwhen\b", q.label) else None
            return Value(answer + (f", by {start}." if start else "."),
                         "rule: where he lives (profile address), then open to relocation (profile willing_to_relocate)")
        if q.options and willing and ctx.job.location:
            places = [p.strip().lower() for p in re.split(r"[;|/]|\bor\b", ctx.job.location) if p.strip()]
            for o in q.options:
                city = o.split(",")[0].strip().lower()
                if len(city) > 2 and any(re.search(rf"\b{re.escape(city)}\b", p) for p in places):
                    return Value(o, "rule: the posting's own city among the offices listed (open to relocation)")
        return Value(t1.willing_to_relocate, "profile willing_to_relocate")
    if key == "current_city":
        a = t1.address
        place = ", ".join(p for p in (a.city, _US_STATES.get((a.state or "").upper(), a.state or "")) if p)
        return Value(place or None, "profile address")
    if key == "relocate_from":  # where he'd move from: home (Vatsal, 2026-11-15: "Seattle, Washington - 98105")
        a = t1.address
        state = _US_STATES.get((a.state or "").upper(), a.state or "")
        place = ", ".join(p for p in (a.city, state) if p)
        return Value(f"{place} - {a.postal_code}" if place and a.postal_code else place or None, "profile address")
    if key == "work_location":
        return Value(t1.work_location_preferences, "profile work_location_preferences",
                     aliases=("either", "any", "no preference", "open to", "flexible", "all locations", "both"))
    if key == "start_date":
        if q.options:  # Vatsal, 2026-11-15: internships can start now (he's free from January); full-time in May
            now = [o for o in q.options if re.search(r"(?i)\b(start(ing)? now|immediately|right away|asap|as soon as)\b", o)]
            summer = [o for o in q.options if re.search(r"(?i)\bsummer\b|\bmay\b", o)]
            pick = now if ctx.employment == "internship" else summer if ctx.employment == "full_time" else []
            if len(pick) == 1:
                return Value(pick[0], "rule: internships can start now, full-time roles in the summer (Vatsal, "
                                      "2026-11-15)", confidence=0.95)
        if ctx.employment in ("internship", "co_op") and _yes_no(q.options):
            # "Are you able to start on the start date listed on the job posting?" (Plains, 2026-11-24): he's free
            # from January 2027, so an internship's own start date works
            return Value(_yes_no(q.options)[0], "rule: internships can start now; he's free from January 2027 "
                         "(Vatsal, 2026-11-15)", confidence=0.95)
        start = _start_date(ctx)
        if start.text and not q.options and ctx.employment in ("internship", "co_op") and re.search(
                r"(?i)\bstart\w*\s+(?:and|&|/)\s+end\b|\bstart\b[^?]{0,40}\band\b[^?]{0,20}\bend\b", q.label):
            # "When are you available to start and end the internship?" (Tapestry at X, 2026-12-22) got the bare start
            # date: he's free from January and stays the whole term
            term = "co-op" if ctx.employment == "co_op" else "internship"
            return Value(f"I can start as early as {start.text} and can stay for the full length of the {term}.",
                         start.source)
        return start
    if key == "current_salary":
        return Value(None, "", note="what you earn now isn't in the profile or the master list, so you answer it")
    if key == "salary":
        pay = _posting_pay(ctx)
        if pay is not None:
            amount = salary_answer(q, pay)
            if q.options:
                # a list of ranges takes the one the midpoint falls in: EXL's "$50,000 – $59,999" for its posted
                # $50K-$60K came to Claude (2026-12-17)
                pick = money_option(float(amount), q.options)
                if pick:
                    return Value(pick, "the posting's pay, midpoint rounded, in its range (Vatsal, 2026-11-14)")
            if (q.type in ("text", "textarea") and not (q.field_name or "").startswith("workday:")
                    and _BASE_AND_BONUS_RE.search(q.label) and t2.salary_expectation.value):
                # "What is your total compensation expectation? Please break down base and discretionary bonus
                # expectations" got a bare 100000 (Wolverine, 2027-01-01): the posting's pay is the base, and the bonus
                # gets his no-pay-named answer
                return Value(f"Base salary: ${int(amount):,}. Bonus: {t2.salary_expectation.value.strip().lower()}.",
                             "the posting's pay, midpoint rounded (Vatsal, 2026-11-14), and his salary_expectation")
            return Value(amount, "the posting's pay, midpoint rounded (Vatsal, 2026-11-14)")
        if q.options and t2.salary_number.value and not any(
                re.search(r"(?i)negotiable|\bopen\b|flexible|prefer not|discuss", o) for o in q.options):
            number = float(re.sub(r"[^\d.]", "", str(t2.salary_number.value)) or 0)
            pick = money_option(float(salary_answer(q, Pay(number, number, "year"))), q.options) if number else None
            if pick:  # no pay in the posting and no "Negotiable" choice: his number's range (Vatsal, 2026-11-30)
                return Value(pick, "salary_number, in its range")
        # a numbers-only box with no pay in the posting: his number (Vatsal, 2026-11-30: RaceTrac got 80000). So does
        # one asking for an amount in a currency: Thornton Tomasetti's Workday box "What is your desired annual salary
        # in the local currency of the job's location?" dropped "Negotiable" and stayed required (2026-11-30)
        # Workday's salary boxes are numbers-only widgets read as text: Copart's "What is your desired compensation?"
        # dropped "Negotiable" too (2026-12-19), so every Workday salary box gets the number
        if (q.type == "number" or (q.field_name or "").startswith("workday:")
                or re.search(r"(?i)\bnumbers? only\b|\bdigits only\b|\bnumeric\b|\bcurrency\b|"
                             r"\bamount\b|\bUSD\b|\$", q.label)) and t2.salary_number.value:
            if re.search(r"(?i)hour|month", q.label):  # his number is a year: an hourly box gets it per hour
                number = float(re.sub(r"[^\d.]", "", str(t2.salary_number.value)) or 0)
                if number:
                    return Value(salary_answer(q, Pay(number, number, "year")), "salary_number, per hour or month")
            return tier2(t2.salary_number, "salary_number")
        return tier2(t2.salary_expectation, "salary_expectation")
    if key == "employment_restrictions":
        return tier2(t2.employment_restrictions, "employment_restrictions")
    if key in ("relatives_officials", "conflict_interest"):  # Vatsal, 2026-12-01: "for questions like this the
        # answer stays no"
        why = ("rule: no relatives who are public officials or senior executives (Vatsal, 2026-12-01)"
               if key == "relatives_officials" else
               "rule: no business interests in the company's competitors, suppliers or customers (as his Robinhood "
               "conflict-of-interest answer, 2026-12-01)")
        if q.options:
            no = [o for o in q.options if re.search(r"(?i)^\W*(no|none|n/?a)\b", o)]
            return Value(no[0], why) if no else Value(None, why, note="no 'No' choice to pick")
        if re.search(r"(?i)\bif (yes|so)\b|\b(explain|describe|list|provide|name)\b", q.label):
            return Value("N/A", why)
        return Value("No", why)
    if key in ("essential_functions", "attestation"):
        why = ("rule: able to perform the job's essential functions" if key == "essential_functions" else
               "rule: he attests his application is accurate (acknowledgments, Vatsal, 2026-11-28)")
        if q.options and q.type not in ("boolean", "multi_select"):
            yes = affirmative_option(q.options)
            return Value(yes, why) if yes else Value(None, why, note="can't tell which choice says yes")
        return Value("Yes", why)
    if key == "deferred_comp":  # he isn't employed, so he holds no deferred pay or unvested equity
        why = "rule: not currently employed, so no deferred compensation (Vatsal, 2026-12-02)"
        if q.options:
            no = [o for o in q.options if re.search(r"(?i)^\W*(no|none|not applicable|n/?a)\b", o)]
            return Value(no[0], why) if len(no) == 1 else Value(None, why, note="no single 'No' or 'None' choice to pick")
        return Value("None", why)
    if key == "pay_period":  # the salary rule's figure is annual unless the question asks for hourly or monthly
        why = "salary rule: the pay answer is an annual figure"
        if not q.options:
            return Value("Annually", why)
        year = [o for o in q.options if re.search(r"(?i)\b(annual(ly)?|yearly|per year|salary|salaried)\b", o)]
        return Value(year[0], why) if len(year) == 1 else Value(None, why, note="no single annual choice to pick")
    if key == "notice_period":  # he isn't employed, so he owes no notice (Vatsal, 2026-12-02: "currently not employed")
        why = "rule: not currently employed, so no notice period"
        if ctx.employment != "internship":  # a full-time start is May 2027, after graduation: not "immediately"
            return Value(None, why, note="full-time roles start after graduation (May 2027): Claude picks the choice")
        now = [o for o in q.options if re.search(r"(?i)\bimmediate(ly)?\b|^\W*(none|no notice|0\b)", o)]
        if not q.options:
            return Value("Available immediately", why)
        return Value(now[0], why) if len(now) == 1 else Value(None, why, note="no single 'immediately' choice to pick")
    if key == "currently_on_opt":  # enrolled and not employed (Vatsal, 2026-12-02), so not working on OPT now
        why = "rule: not on OPT now (enrolled, not employed)"
        if q.options:
            no = [o for o in q.options if re.search(r"(?i)^\W*(no|not)\b", o)]
            return Value(no[0], why) if len(no) == 1 else Value(None, why, note="no single 'No' choice to pick")
        return Value("No", why)
    if key == "currently_employed":  # Vatsal, 2026-12-02: "currently not employed"
        why = "rule: not currently employed (Vatsal, 2026-12-02)"
        if q.options:
            no = [o for o in q.options if re.search(r"(?i)^\W*(no|not)\b|\bunemployed\b", o)]
            return Value(no[0], why) if len(no) == 1 else Value(None, why, note="no single 'No' choice to pick")
        return Value("No", why)
    if key == "real_id":  # Vatsal, 2026-12-01: "i am not a citizen hence i cannot get a REAL ID. answer should be no"
        why = "rule: REAL ID (Vatsal, 2026-12-01)"
        if q.options:
            no = [o for o in q.options if re.search(r"(?i)^\W*no\b", o)]
            return Value(no[0], why) if no else Value(None, why, note="no 'No' choice to pick")
        return Value("No", why)
    if key == "followup_na":  # no relatives, referrer or past job at the company, so the box under it is N/A
        if q.options or q.type not in ("text", "textarea"):
            return Value(None, "rule: follow-up box", note="a choice under a relative or past-employer question")
        word = re.search(r"(?i)\btype\s+[\"“']?(none|n/?a|not applicable)[\"”']?", text)
        if word:  # "If this does not apply to you, type "None" in this field." (State of Indiana, 2026-12-23)
            return Value(word.group(1), "rule: the word the box asks for when it doesn't apply (no referrer)")
        return Value("N/A", "rule: follow-up to no relatives or past work at the company (Vatsal, 2026-11-15)")
    if key == "if_yes_na":  # the follow-up to a question his rules answer No, which says to enter N/A
        why = "rule: the follow-up to a question answered No (Vatsal, 2026-12-01)"
        if q.options:
            na = [o for o in q.options if re.search(r"(?i)^\W*(n/?a|not applicable|none)\W*$", o)]
            return Value(na[0], why) if na else Value(None, why, note="no 'N/A' choice to pick")
        return Value("N/A", why)
    if key == "clean_record":
        if q.options:
            no = [o for o in q.options if re.search(r"(?i)^\W*(no|never|none|n/?a)\b", o)]
            if no:
                return Value(no[0], "rule: a clean record, all No (Vatsal, 2026-11-30)")
            return Value(None, "rule: a clean record", note="no 'No' choice to pick")
        if re.search(r"(?i)\bif (yes|so)\b|\b(explain|describe|list|provide|details)\b", q.label):
            return Value("N/A", "rule: a clean record, all No (Vatsal, 2026-11-30)")
        return Value("No", "rule: a clean record, all No (Vatsal, 2026-11-30)")
    if key == "military_service":
        if q.options:
            never = [o for o in q.options if re.search(r"(?i)^\W*no\b|never served|have not served", o)]
            if len(never) == 1:
                return Value(never[0], "rule: military service questions are No (Vatsal, 2026-11-16)")
        # a box asking for the service itself ("...If this is not applicable to you, please enter N/A.") gets N/A
        if not q.options and re.search(r"(?i)\bN/?A\b|\bnot applicable\b|\b(provide|describe|list|explain)\b", q.label):
            return Value("N/A", "rule: no military service (Vatsal, 2026-11-16)")
        return Value("No", "rule: military service questions are No (Vatsal, 2026-11-16)")
    if key in ("internship_count", "project_count"):
        n = ctx.internships_done if key == "internship_count" else ctx.projects_done
        what = "internships" if key == "internship_count" else "projects"
        if n is None:
            return Value(None, "master list")
        bucket = count_option(n, q.options)
        if bucket:
            return Value(bucket, f"master list: {n} {what}")
        return Value(str(n), f"master list: {n} {what}", candidates=(str(n), f"{n}+", "4+" if n >= 4 else str(n)))
    if key == "applying_for":
        why = "rule: this posting's own job type"
        words = {"internship": r"(?i)\bintern(ship|s)?\b", "co_op": r"(?i)\bco-?op\b",
                 "full_time": r"(?i)\bfull[- ]?time\b"}
        if not q.options or _yes_no(q.options):
            asked = {kind for kind, word in words.items() if re.search(word, q.label)}
            if "internship" in asked or "co_op" in asked:  # one early-career program, whichever the form calls it
                asked |= {"internship", "co_op"}
            if ctx.employment in words and asked and not asked >= set(words):
                return Value("Yes" if ctx.employment in asked else "No", why)
            return Value(None, why, note="Claude picks the answer for this posting's job type")
        picks = [o for o in q.options if ctx.employment in words and re.search(words[ctx.employment], o)]
        return Value(picks[0], why) if len(picks) == 1 else Value(None, why, note="no single choice for this job type")
    if key == "full_time_season":
        # seasons to pick ("Fall 2026, Winter 2026, Spring 2027, ..."): the one holding the month after this run's
        # graduation. Roblox's got "Summer 2027", remembered from the May 2027 early-career runs, on an internship run
        # graduating December 2027 (2026-12-17)
        grad = parse_month_year(ctx.grad_date)
        seasons = [(o, m.group(1).lower().replace("autumn", "fall"), int(m.group(2))) for o in q.options
                   if (m := re.match(r"(?i)^\W*(spring|summer|fall|autumn|winter)\s+(20\d\d)\W*$", o))]
        if grad and seasons:
            free = (grad.year + 1, 1) if grad.month == 12 else (grad.year, grad.month + 1)
            order = [(season, year) for _, season, year in seasons]
            # a winter listed after the same year's fall runs December into the next year
            late = any(("fall", y) in order and order.index(("winter", y)) > order.index(("fall", y))
                       for s_, y in order if s_ == "winter")
            for option, season, year in seasons:
                first = {"spring": (year, 3), "summer": (year, 6), "fall": (year, 9)}.get(season) or \
                    ((year, 12) if late else (year - 1, 12))
                last = (first[0] + (first[1] + 1) // 12, (first[1] + 1) % 12 + 1)
                if first <= free <= last:
                    return Value(option, f"rule: the season after graduating {ctx.grad_date}")
        return Value(None, "rule: full-time availability", note="no season choice holds the month after graduation")
    if key == "full_time_start":
        asked = re.search(r"(?i)\b(january|february|march|april|may|june|july|august|september|october|november|"
                          r"december|spring|summer|fall|winter)\s+(\d{4})\b", q.label)
        ready = parse_month_year(ctx.profile.tier2.earliest_start_date.full_time or "")
        when = parse_month_year(" ".join(asked.groups())) if asked else None
        if when and ready:
            ok = (when.year, when.month) >= (ready.year, ready.month)
            return Value("Yes" if ok else "No", "profile full-time start (graduating May 2027)")
        return Value(None, "profile full-time start", note="no date in the question")
    if key == "relatives_at_company":  # Vatsal, 2026-11-15: none, always ("N/A" where a written answer is asked)
        given = tier2(t2.relatives_at_company, "relatives_at_company",
                      aliases=("no", "none", "n/a", "not applicable", "i do not", "no relatives"))
        none = (given.text or "").strip().lower() in ("no", "none", "n/a")
        if none and not q.options and q.type in ("text", "textarea"):
            return Value("N/A", given.source, confidence=given.confidence)
        return given
    if key in ("ai_consent", "keep_for_other_roles"):
        item = t2.ai_screening_consent if key == "ai_consent" else t2.keep_for_other_roles
        name = "ai_screening_consent" if key == "ai_consent" else "keep_for_other_roles"
        given = tier2(item, name)
        if given.text and given.text.strip().lower() in ("yes", "true") and q.options:
            agree = affirmative_option(q.options)
            return Value(agree, given.source, confidence=given.confidence) if agree else \
                Value(None, given.source, note="can't tell which choice opts in")
        return given
    if key == "how_did_you_hear":
        aliases = ("career site", "careers site", "company website", "careers page", "career page", "company career",
                   "careers website", "website")
        if q.options and t1.how_did_you_hear:
            best, score = match_option(t1.how_did_you_hear, q.options, aliases)
            if best is None or score < 0.8:  # not offered: social media, else Other, else any (Vatsal, 2026-11-16)
                # never claims a referral, an agency, a contact or a past job: BMO's list put "Agency: Staffing Firm"
                # first, it was picked, and a required "Please clarify" box asked for the agency (2026-12-23)
                real = [o for o in q.options if not re.match(r"(?i)^\W*(select|choose|--)", o)
                        and not re.search(r"(?i)referr|employee|recruiter|friend|agency|staffing|rehire|former|"
                                          r"i know someone|networking|association|diversity", o)]
                # only a generic source is honest: not an event he didn't attend (Figma's "On-campus event") nor a
                # named platform he didn't use (Shield AI's "LinkedIn Post"), so those fall to the rule's order
                pick = next((o for o in real if re.search(r"(?i)job (board|site|search)|online|website|internet|"
                                                          r"search engine|career (site|page)", o)
                             and not re.search(r"(?i)event|fair|campus|fest|linkedin|post\b|sponsored|\bad\b", o)),
                            None) \
                    or next((o for o in real if re.search(r"(?i)social media", o)), None) \
                    or next((o for o in real if re.match(r"(?i)^\W*other\b", o)), None) or (real[0] if real else None)
                if pick is None:
                    return Value(None, "rule: any source when the usual one isn't listed (Vatsal, 2026-11-16)",
                                 note="no honest source among the choices")
                return Value(pick, "rule: any source when the usual one isn't listed (Vatsal, 2026-11-16)")
        return Value(t1.how_did_you_hear, "profile how_did_you_hear", fallback_other=True, aliases=aliases)
    if key == "birth_date":
        return _birth_date(q, t1.birth_date)
    if key == "age_18":
        # "If hired and under 18, can you furnish a work permit?" with N/A its only choice (Northwell, 2026-12-22):
        # he's over 18, so it doesn't apply
        if re.search(r"(?i)\b(under|younger than|less than) (18|eighteen)\b", q.label):
            na = [o for o in q.options if re.search(r"(?i)^\W*(n/?a|not applicable)\b", o)]
            if na or not q.options:
                return Value(na[0] if na else "N/A", "rule: he is over 18, so an under-18 question doesn't apply")
        # "Are you under 18 years of age?" with Yes and No got "Yes" (Piper Sandler, 2026-12-02)
        if re.match(r"(?i)^\W*(\d+\W+)?are you (currently )?(under|younger than|less than|below)\b", text):
            turned = {"yes": "No", "no": "Yes"}.get((tier2(t2.age_18_or_older, "age_18_or_older").text or "").strip().lower())
            return Value(turned, "profile age_18_or_older (the question asks if he's under 18)")
        return tier2(t2.age_18_or_older, "age_18_or_older")
    if key == "background_check":
        return tier2(t2.background_check_consent, "background_check_consent")
    if key == "clearance":
        return tier2(t2.security_clearance, "security_clearance", aliases=("none", "no clearance"))
    eeo = t2.eeo
    eeo_conf = 1.0 if eeo.auto_answer else 0.7
    if key == "eeo_gender":
        return Value(eeo.gender, "profile eeo.gender", confidence=eeo_conf,
                     aliases=("man",) if (eeo.gender or "").lower() == "male" else ())
    if key == "eeo_race":
        first = (eeo.race_ethnicity or "").split("(")[0].strip()
        return Value(eeo.race_ethnicity, "profile eeo.race_ethnicity", aliases=(first,) if first else (),
                     confidence=eeo_conf)
    if key == "eeo_veteran":
        # Some forms split "not a veteran" from "a veteran, just not a protected one"; "Not a protected veteran"
        # takes the first, never an option that says you are a veteran.
        negative = re.match(r"\s*(i am )?not\b", eeo.veteran_status or "", re.I)
        # "I am neither a protected or non-protected US veteran" is the never-served choice (Netflix, 2026-12-20)
        return Value(eeo.veteran_status, "profile eeo.veteran_status", confidence=eeo_conf,
                     aliases=("not a protected veteran", "not a veteran", "i am not")
                     + (("i am neither a protected", "neither a protected or non-protected") if negative else ()),
                     candidates=("I am not a veteran", "I am not a protected veteran", eeo.veteran_status or "")
                     if negative else ())
    if key == "eeo_disability":
        return Value(eeo.disability_status, "profile eeo.disability_status", confidence=eeo_conf)
    if key == "eeo_hispanic" and eeo.hispanic_latino:
        no = eeo.hispanic_latino.strip().lower() in ("no", "not hispanic or latino")
        return Value(eeo.hispanic_latino, "profile eeo.hispanic_latino", confidence=eeo_conf,
                     aliases=("not hispanic or latino", "not hispanic/latino", "no, not hispanic", "non-hispanic",
                              "i am not") if no else ())  # "Not Hispanic/Latino" (Grainger, 2026-12-04)
    if key in ("eeo_hispanic", "eeo_other"):
        return Value(eeo.default_for_other, "profile eeo.default_for_other", aliases=tuple(DECLINE), confidence=eeo_conf)
    if key == "previous_employee":
        # all of Vatsal's work history is in the master list (Vatsal, 2026-11-16): an employer that isn't there, this
        # company or its affiliates, dealers and contractors, gets "No"
        if any(same_company(e, ctx.job.company) or contains_word(q.label, e) for e in ctx.past_employers):
            return Value(None, "master list", note="the question names an employer in your master list: answer it yourself")
        return Value("No", "master list: no work there (it holds all your experience)", confidence=1.0,
                     aliases=("i have not", "have not worked", "never worked", "never been employed", "none of the above",
                              "never",  # "Never been a contractor or an employee" (Lucid, 2026-11-19)
                              "not applicable",  # beside "Prior Employee", "Current Contractor"... (Elevance, 2026-12-03)
                              # "I do not work for BioMarin in any capacity" (BioMarin, 2026-12-10)
                              "i do not work", "do not work for"))
    if key == "applied_before":
        windowed, start = window_start(q.label, ctx.today or date.today())
        if windowed and start and ctx.applied_dates_at_company is not None:
            since = start.isoformat()
            recent = [d for d in ctx.applied_dates_at_company if d and d[:10] >= since]
            if recent:
                return Value("Yes", f"tracker: {len(recent)} application(s) at {ctx.job.company} since {since}",
                             confidence=1.0)
            if any(not d for d in ctx.applied_dates_at_company):
                return Value(None, "tracker", note="an earlier application here has no date: answer it yourself")
            return Value("No", f"tracker: no application at {ctx.job.company} since {since}", confidence=1.0)
        # not looked up, or earlier applications whose dates can't be checked against the window
        if ctx.applied_at_company is None or (windowed and ctx.applied_at_company):
            return Value(None, "tracker")
        if ctx.applied_at_company:
            return Value("Yes", f"tracker: {ctx.applied_at_company} earlier application(s) at {ctx.job.company}",
                         confidence=1.0)
        return Value("No", f"tracker: no earlier application at {ctx.job.company}", confidence=1.0)
    if key == "location_city":
        state = _US_STATES.get((t1.address.state or "").upper(), t1.address.state or "")
        parts = [p for p in (t1.address.city, state, t1.address.country) if p]
        return Value(", ".join(parts) or None, "profile address")
    if key == "address_street":
        street = ", ".join(p for p in (t1.address.street, t1.address.unit) if p)
        # an address search read as a dropdown lists only suggestions: the street is searched at fill time (First
        # Solar's Oracle Address Line 1 on a refill, 2026-12-25)
        return Value(street or None, "profile address", searched=street if q.type == "select" and street else None)
    if key == "address_house_number":
        number = re.match(r"\s*(\d+[A-Za-z]?)\s", t1.address.street or "")
        return Value(number.group(1), "profile address") if number else \
            Value(None, "", note="your street has no house number in front")
    if key == "address_line2":
        return Value(t1.address.unit, "profile address")
    if key == "address_full":  # one box for the whole address
        return Value(_full_address(t1.address), "profile address")
    if key == "terms_consent":  # privacy notices and terms: accepted (Vatsal, 2026-11-14 and 2026-11-15)
        if q.options and q.type not in ("boolean", "multi_select"):
            agree = affirmative_option(q.options)
            return Value(agree, "you accept privacy notices and terms") if agree else \
                Value(None, "", note="can't tell which choice accepts")
        return Value("Yes", "you accept privacy notices and terms")
    if key == "signature_date":
        return Value(date.today().strftime("%m/%d/%Y"), "today's date")
    if key == "language":
        return Value("English", "you apply in English", confidence=0.9)
    if key == "address_city":
        return Value(t1.address.city, "profile address", searched=searched_place(key, q, t1.address))
    if key == "address_state":
        name = _US_STATES.get((t1.address.state or "").upper(), "")
        # a list of state names takes "Washington" itself for WA, not a guess to confirm (Armstrong, 2026-12-07)
        return Value(t1.address.state, "profile address", aliases=(name,),
                     candidates=(name, t1.address.state) if name else ())
    if key == "address_zip":
        if re.search(r"(?i)\b(extension|ext\.?|plus\s*4|\+\s*4)\s*$|\b(zip|postal)\s*(code\s*)?(extension|\+\s*4)\b",
                     q.label):
            # the ZIP+4's last four digits: CORSAIR's Oracle "Postal Code Extension" got the 5-digit ZIP (2026-12-19)
            plus4 = re.search(r"-\s*(\d{4})\s*$", t1.address.postal_code or "")
            return Value(plus4.group(1), "profile address") if plus4 else Value(None, "", note="no ZIP+4 extension")
        return Value(t1.address.postal_code, "profile address", searched=searched_place(key, q, t1.address))
    if key == "address_country":
        us = _norm(t1.address.country or "") in ("united states", "united states of america", "usa", "us")
        return Value(t1.address.country, "profile address", aliases=("united states", "usa", "us"),
                     candidates=("United States of America", "United States", "USA") if us else ())
    if key == "address_county":
        return Value(t1.address.county, "profile address", searched=searched_place(key, q, t1.address))
    return Value(None, "", note="no profile value for this")


# --------------------------------------------------------------------------- the plan


def _approved_answer(q: FormQuestion, approved: AnswersFile) -> Optional[str]:
    for a in approved.answers:
        if any(re.search(p, q.label, re.IGNORECASE) for p in a.question_patterns):
            if a.max_chars and q.max_length and len(a.answer) > q.max_length:
                continue
            return a.answer
    return None


# "If willing to relocate, please list preferred states", "If yes, which states/country would you open to relocating?" and
# "Where would you relocate to?" got "Yes" too (found 2027-01-01)
_ASKS_FOR_WORDS_RE = re.compile(r"(?i)^\W*(?:\(\w+\)\W*)?(?:if\b[^,?]{0,60},\s*)?(?:why|where|which|how (?:do|does|did|would|will|have|has|"
                                r"are|can|could)|what|describe|explain|tell us|(?:please )?(?:share|describe|explain|tell|list|name|"
                                r"specify|provide|indicate (?:which|where|what)))\b")


# Optional questions that ask him to write about himself, his work or why he wants the job. 46 of them stayed blank on 27
# sent applications ("Why are you interested in working for CrowdStrike?", 13 on USAble Mutual's three forms, found
# 2027-01-01), though Claude answers everything the master list supports (Vatsal, 2026-11-16)
_ABOUT_HIM_RE = re.compile(
    r"(?ix)"
    r"^\W*(?:\(\w+\)\W*|\d+[.)]\s*)?why\b(?!\s+not\b)"
    r"|\bwhy\s+(?:you|you['’]re|you['’]d)\b[^.?!]{0,40}\b(?:interested|want|qualified|perfect|fit|suited|apply\w*|excited)\b"
    r"|\bwhat\b[^.?!]{0,90}\b(?:interests?\s+you|attract(?:s|ed)\s+you|dr(?:ew|aws)\s+you|excites?\s+you"
    r"|inspire[sd]?\s+you|motivates?\s+you|makes\s+you|you\s+bring|hop(?:e|ing)\s+to\s+(?:gain|learn|achieve|get)"
    r"|interested\s+in\s+learning)\b"
    r"|\bwhat\s+(?:are|is)\s+your\b[^.?!]{0,40}\b(?:goals?|strengths?|strongest|proudest"
    r"|favou?rite\s+(?:\w+\s+){0,2}project)\b"
    r"|\bwhat\s+did\s+you\s+(?:build|make|create|learn)\b"
    r"|\b(?:describe|share|tell\s+(?:us|me)|walk\s+(?:us|me)\s+through|give\s+(?:us|me)|provide|summari[sz]e|write)\b"
    r"[^.?!]{0,90}\b(?:projects?|(?:your|you\s+have\s+\w+|an?|other)\s+(?:\w+\s+){0,3}"
    r"(?:experiences?|examples?|accomplishments?|challenges?)|a\s+time|about\s+yourself|(?:more|little)\s+about\s+you"
    r"|your\s+(?:interest|background|skills|qualifications))\b"
    r"|\bintroduce\s+yourself\b|\btechnical\s+accomplishments?\b"
    r"|\bhow\s+(?:do|does|will|would|has|have|did)\b[^.?!]{0,60}\b(?:career|experiences?|skills|background|internship"
    r"|approach\w*|prepared)\b"
    r"|\b(?:do|have)\s+you\b[^.?!]{0,40}\b(?:experience\s+(?:with|using|in|developing|building|working)"
    r"|work\s+experience|hands-on|coursework|projects?)\b")
# a follow-up, a past job's box, a question for the record, or a trap for programs ("If you are reading this, do not
# answer", Frost Bank) isn't one
_NOT_ABOUT_HIM_RE = re.compile(
    r"(?ix)^\W*if\b|\b(?:leave|leaving|left)\b|\bdo\s+not\s+answer\b|\bautomated\b|\bbot\b|accommodat|referr|relative"
    r"|\bemployee\s+(?:id|name)\b|convict|terminat|visa|sponsor|notice\s+period|salary|\bpay\b|compensation"
    r"|\breferences?\b|anything\s+else|\bdut(?:y|ies)\b|responsibilit|previous\s+employer|\bsearch\b|disabilit|agreement"
    r"|\bnon-?compete\b|reason\s+for")
ABOUT_HIM_NOTE = "optional, but it asks about Vatsal: a short answer from the master list and the posting"


def asks_about_him(q: FormQuestion) -> bool:
    """A written question about himself or his interest in the job, worth an answer even where the form doesn't
    require one."""
    return q.type in ("text", "textarea") and not q.options and bool(_ABOUT_HIM_RE.search(q.label or "")) \
        and not _NOT_ABOUT_HIM_RE.search(q.label or "")


def _written(q: FormQuestion, note: str) -> dict[str, Any]:
    """What a question that needs written words becomes: Claude's to draft, or (optional, and not about him) blank."""
    if not q.required and asks_about_him(q):
        return {"kind": "free_text", "note": ABOUT_HIM_NOTE}
    return {"kind": "free_text" if q.type == "textarea" and q.required else "unknown" if q.required else "skip",
            "note": note}


def plan_answers(questions: list[FormQuestion], ctx: AnswerContext) -> AnswerPlan:
    cfg = ctx.cfg
    answers = []
    for q in questions:
        if not q.field_name or q.field_name in SKIP_FIELDS:
            continue
        key, label_conf = key_for(q)
        base = dict(field=q.field_name, label=q.label, type=q.type, required=q.required, options=q.options,
                    section=q.section, key=key, max_length=q.max_length, description=q.description,
                    searchable=q.searchable)
        if is_reference_box(q.field_name):
            answers.append(PlannedAnswer(**base, kind="skip", note="a reference is someone else: yours to name"))
            continue
        if _HUMAN_CHECK_RE.search(q.label or ""):  # never helper's or Claude's to claim
            answers.append(PlannedAnswer(**base, kind="skip", note="asks whether a person is applying: yours to answer (rule 6)"))
            continue
        if q.type == "file" and key is None and q.required and _OTHER_DOCUMENT_RE.search(q.label or ""):
            # a required "Writing Sample" got the resume (Illinois Policy, 2026-12-23): a document only he has
            answers.append(PlannedAnswer(**base, kind="unknown", note="a document only Vatsal has: upload it yourself"))
            continue
        if key == "resume" or (q.type == "file" and key is None and q.required):
            answers.append(PlannedAnswer(**base, kind="file", confidence=1.0, source="the tailored resume PDF"))
            continue
        if key == "gpa":
            gpa = gpa_for(q, ctx)
            if gpa is None:
                answers.append(PlannedAnswer(**base, kind="unknown" if q.required else "skip",
                                             note="no GPA in data/grades.yaml for this (rule 3)"
                                                  + ("; it's required, so Vatsal decides" if q.required else "")))
            elif (at_least := _gpa_meets(q, gpa)) is not None:
                # "Do you have a cumulative GPA of 3.0 or higher?" Yes/No (Arkansas Blue Cross, 2026-12-02): his GPA
                # against the question's minimum, never the number itself
                answers.append(PlannedAnswer(**base, **_decide(q, Value("Yes" if at_least else "No",
                                                                        "data/grades.yaml against the question's "
                                                                        "minimum (Vatsal, 2026-11-15)"), 1.0, cfg)))
            else:
                answers.append(PlannedAnswer(**base, **_decide(q, Value(_with_school_status(q, ctx, gpa),
                                                                        "data/grades.yaml (Vatsal, 2026-11-15)"),
                                                               1.0, cfg)))
            continue
        if key == "cover_letter":
            answers.append(_cover_letter(q, base, ctx))
            continue
        if key == "hiring_manager_note" and q.type in ("textarea", "text"):
            answers.append(PlannedAnswer(**base, kind="free_text", note=NOTE_STYLE))
            continue
        if key == "transcript" and q.type == "file":
            answers.append(_transcript(q, base, ctx))
            continue
        # a remembered written answer only where no rule matched: rules follow the run (graduation date, salary...);
        # a remembered "Winter '27" was about to go into Quest's graduation box (2026-11-17)
        approved = _approved_answer(q, ctx.approved) if q.type in ("text", "textarea") and key is None else None
        if approved:
            answers.append(PlannedAnswer(**base, kind="auto", value=approved, confidence=1.0, source="data/answers.yaml",
                                         status="approved"))
            continue
        if key is None:
            # a bare "Choose One" whose choices are the veteran self-identification (McKinstry's Jobvite form,
            # 2026-12-04: no EEO section around it, so it waited for Vatsal)
            bare = bool(re.fullmatch(r"(?i)\W*(please\s+)?(choose|select|check|pick)\s+(one|an option|one of the "
                                     r"(following|boxes below))\W*", q.label or ""))
            if q.options and (q.section in ("eeoc", "demographic")
                              or bare and _eeo_key_from_options(q.options) in ("eeo_veteran", "eeo_disability")):
                key, label_conf = _eeo_key_from_options(q.options), 0.9
                base["key"] = key
            else:
                answers.append(PlannedAnswer(**base, **_written(q, "no profile value matches this question")))
                continue
        value = value_for(key, q, ctx)
        if not q.options and q.type in ("text", "textarea") and _ASKS_FOR_WORDS_RE.search(q.label) and \
                (value.text or "").strip().lower().rstrip(".") == "yes":
            # "Why are you willing to relocate to Chicago? Please share what interests you..." got the relocation rule's
            # "Yes" (Wolverine, 2027-01-01): it wants a written answer
            answers.append(PlannedAnswer(**base, **_written(q, "asks for a written answer, not a yes")))
            continue
        if key in ("graduation_date", "start_date", "full_time_start"):
            value = _date_part(q, value)
        planned = _decide(q, value, label_conf, cfg, key)
        if planned["kind"] == "skip" and asks_about_him(q):
            planned = _written(q, str(planned.get("note") or ""))
        answers.append(PlannedAnswer(**base, **planned))
    _autofill_uploads(answers)
    _generic_uploads(answers, questions, ctx)
    _posting_transcript(answers, ctx)
    _split_street(answers, ctx)
    _lone_address(answers, ctx)
    _address_hint(answers, ctx)
    _apply_remembered(answers, ctx)
    _explain_yes(answers)
    _pay_in_its_unit(answers, ctx)
    return AnswerPlan(answers=answers)


def _pay_in_its_unit(answers: list[PlannedAnswer], ctx: AnswerContext) -> None:
    """A list of pay units beside an amount gets the posting's own unit, and the amount in it. PURIS pays $20 an hour, and
    its "Salary Range" box was about to get 42000 with "Desired Salary Type" (Hourly, Yearly) left open (2027-01-01).
    Without an amount, an optional list stays as it is."""
    amounts = [a for a in answers if a.key == "salary" and not a.options and re.fullmatch(r"\d+", a.value or "")]
    for unit in (a for a in answers if a.key == "pay_period" and a.options):
        if not amounts:
            if not unit.required and unit.kind == "auto" and any(a.key == "salary" for a in answers):
                unit.kind, unit.value, unit.source, unit.note = "skip", None, "", "no amount to give a unit for"
            continue
        pay = _posting_pay(ctx)
        hourly = [o for o in unit.options if re.search(r"(?i)\b(hourly|per hour)\b|^\W*hour\W*$", o)]
        if pay is None or pay.period != "hour" or len(hourly) != 1:
            continue  # the amounts are a year's, and so is the unit
        unit.kind, unit.value, unit.confidence = "auto", hourly[0], 1.0
        unit.source, unit.note = "the posting's pay is by the hour", None
        for a in amounts:
            if not re.search(r"(?i)\b(annual(ly)?|year(ly)?|month(ly)?)\b", a.label):
                a.value = str(round(pay.yearly / 2080))


# "If "Yes", please elaborate." under a question: no rule fills it, so it's planned blank
FOLLOW_UP_RE = re.compile(r"(?i)^\W*if\W+(?:yes|so)\b")


def is_blank_follow_up(a: PlannedAnswer) -> bool:
    return a.kind == "skip" and a.value is None and not a.options and bool(FOLLOW_UP_RE.match(a.label or ""))


def _explain_yes(answers: list[PlannedAnswer]) -> None:
    """The blank "If yes" box under a Yes helper filled itself goes to Claude. Dalio Family Office's recruiting question
    got its Yes from an earlier posting's answer, so nothing was open and the Yes would have gone out unexplained
    (2026-12-31)."""
    for above, box in zip(answers, answers[1:]):
        if above.kind == "auto" and re.match(r"(?i)\W*yes\b", above.value or "") and is_blank_follow_up(box):
            box.kind, box.note = "free_text", "the question above is answered Yes: explain it"


_AUTOFILL_UPLOAD = re.compile(r"(?i)^\W*(auto-?\s?fill|pre-?\s?fill)\b.{0,60}\b(resume|cv|upload)\b")


def _autofill_uploads(answers: list[PlannedAnswer]) -> None:
    """An optional "Autofill from resume" box beside the form's own Resume box stays empty: helper fills the form itself,
    and the site's reading of the resume could replace what helper typed (Dover's form, 2026-12-31)."""
    boxes = [a for a in answers if a.type == "file" and a.key == "resume"]
    autofill = [a for a in boxes if not a.required and _AUTOFILL_UPLOAD.search(a.label or "")]
    if len(autofill) == len(boxes):
        return  # the only box that takes the resume
    for a in autofill:
        a.key, a.kind, a.confidence, a.source = None, "skip", 0.0, ""
        a.note = "the form's own autofill: helper fills the form itself"


_GENERIC_UPLOAD = re.compile(r"(?i)^\W*(file|upload( a)?( file)?|attach(ment)?( a)?( file)?|choose (a )?file|browse)\W*$"
                             # Paycor's "Apply with a Resume" box: "Upload a text, word or pdf file by clicking a link
                             # below, or drag and drop into this box. Choose a File Google Drive Dropbox" was skipped
                             # as optional and the form refused Submit (Dallas Mavericks, 2026-12-23)
                             r"|^\W*upload an? (text|word|pdf|doc\w*)\b[\w ,/]{0,30}\bfile\b(?!.*\b(additional|other|"
                             r"supporting|cover|transcript)\b)"
                             # the Venetian's only box: "My Documents Upload either DOC, DOCX, PDF or TXT file types (1 MB
                             # max)" was skipped, and auto mode could have sent the form without a resume (2026-12-30)
                             r"|^\W*(my )?documents?\W+upload\b(?!.*\b(additional|other|supporting|cover|transcript)\b)")


OTHER_DOCS_RE = re.compile(r"(?i)\b(?:additional|other|supporting|miscellaneous|supplement\w*)\b.{0,20}"
                           r"\b(?:documents?|documentation|files?|attachments?|materials?)\b")


def _posting_transcript(answers: list[PlannedAnswer], ctx: AnswerContext) -> None:
    """The posting wants a transcript and the form has no box named for one: it goes in the form's box for other
    documents ("Additional Documents"), which stays empty otherwise."""
    asked = transcripts_asked(ctx.job.description_text)
    path = ctx.documents.get(asked[0]) if asked else None
    if not path or any(a.key == "transcript" for a in answers):
        return
    box = next((a for a in answers if a.type == "file" and a.key is None and a.kind in ("skip", "unknown")
                and OTHER_DOCS_RE.search(a.label or "")), None)
    if box is not None:
        box.key, box.kind, box.value, box.confidence, box.note = "transcript", "file", path, 1.0, None
        box.source = "your transcript: the posting asks for one"


def _generic_uploads(answers: list[PlannedAnswer], questions: list[FormQuestion], ctx: AnswerContext) -> None:
    """A form whose upload boxes are only labelled "File" (Laborie on Jobvite, 2026-11-16: both were skipped and the
    resume never went in): with no box named for the resume, the first gets the resume, the second the cover letter."""
    if any(a.key == "resume" or (a.kind == "file" and a.type == "file") for a in answers):
        return
    generic = [a for a in answers if a.type == "file" and a.key is None and _GENERIC_UPLOAD.match(a.label or "")]
    if not generic:
        return
    first = generic[0]
    first.key, first.kind, first.confidence, first.source, first.note = (
        "resume", "file", 0.9, "the tailored resume PDF (first unlabelled upload box)", None)
    if len(generic) > 1:
        second = generic[1]
        q = next((q for q in questions if q.field_name == second.field), None)
        if q is not None:
            letter = _cover_letter(q, dict(field=second.field, label=second.label, type=second.type,
                                           required=second.required, options=second.options, section=second.section,
                                           key="cover_letter", max_length=second.max_length,
                                           description=second.description), ctx)
            answers[answers.index(second)] = letter


CHOICE_TYPES = ("select", "radio", "multi_select", "yesno", "boolean", "prompt")
NEVER_REMEMBERED = ("gpa", "resume", "cover_letter", "transcript", "file",
                    # the posting's job type decides these: "90 days" of notice was a full-time role's answer (Fiery)
                    "applying_for", "notice_period",
                    # his pay follows each posting's range: Advantive's "f. $80-$90k" was saved for the next list (2027-01-01)
                    "salary",
                    # as does whether it offers help with the move
                    "relocation_help")
# these follow the run and today's date: "4-6 Months" until he can start was saved on January 1, right for a few weeks
# (Wolverine, 2027-01-01). A plain yes or no ("Are you seeking full-time employment upon graduation?") stays true
_DATED_KEYS = ("start_date", "full_time_start", "graduation_date")


def never_remembered(key: Optional[str], answer: str) -> bool:
    """Whether a choice answer is worked out anew on every form, never saved for later ones or reused from them."""
    return key in NEVER_REMEMBERED or (key in _DATED_KEYS and not re.fullmatch(r"(?i)\W*(yes|no)\W*", answer or ""))


def _apply_remembered(answers: list[PlannedAnswer], ctx: AnswerContext) -> None:
    """A choice question helper had no sure answer for gets the answer remembered from an earlier posting
    (data/answers.yaml; Vatsal, 2026-11-15). helper's own rules come first, so answers that change over time (like
    "final year of school") keep following the profile."""
    for a in answers:
        if a.type not in CHOICE_TYPES or a.kind not in ("unknown", "confirm", "skip") or (a.key in NEVER_REMEMBERED):
            continue
        stored = _approved_answer(FormQuestion(label=a.label, field_name=a.field, type=a.type), ctx.approved)
        if not stored or never_remembered(a.key, stored):
            continue
        if a.options and a.type == "multi_select":
            # each remembered choice on its own: "Spark; Flink; Kafka; PyTorch; SQL at scale" came back as "Spark"
            # alone (Cognitiv, 2026-12-23)
            picks = [match_option(part.strip(), a.options) for part in stored.split(";") if part.strip()]
            if not picks or any(best is None or score < 0.8 for best, score in picks):
                continue
            stored = "; ".join(dict.fromkeys(best for best, _ in picks if best))
        elif a.options:
            best, score = match_option(stored, a.options)
            if best is None or score < 0.8:
                continue
            stored = best
        a.kind, a.value, a.status, a.confidence, a.note = "auto", stored, "approved", 1.0, None
        a.source = "data/answers.yaml (remembered)"


def label_pattern(label: str) -> str:
    """A pattern that matches this question again, on any posting."""
    words = re.findall(r"C\+\+|\b[CF]#|[A-Za-z0-9']+", label.replace("\u2019", "'"))
    # "your experience working with C++?" is another question than C# or C (Wolverine, 2027-01-01)
    plain_c = lambda w: r"(?![+#])" if w == "C" else ""  # noqa: E731
    return r"^\W*" + r"\W+".join(re.escape(w).replace("'", "['\u2019]") + plain_c(w) for w in words) + r"\W*$"


def _with_school_status(q: FormQuestion, ctx: AnswerContext, gpa: str) -> str:
    """A written box that asks for the status of his education as well as the GPA gets both: "Please list the status
    of your educational background (currently enrolled/graduated/did not complete) as well as your GPA" got the GPA
    alone (S&T Bank, 2026-11-30)."""
    text = f"{q.label} {q.description or ''}"
    if q.options or q.type not in ("text", "textarea") or not re.search(
            r"(?i)\bstatus of (your )?(education|educational|degree|studies)|\bcurrently enrolled\b|"
            r"\benrolled\s*/\s*graduated\b", text):
        return gpa
    undergrad = re.search(r"(?i)under ?grad|bachelor", text)
    entry = next((e for e in ctx.profile.education
                  if (e.degree.lower().startswith("bachelor") if undergrad else e.end == "per_run")), None)
    if entry is None:
        return gpa
    major = f" in {entry.major}" if getattr(entry, "major", "") else ""
    if entry.end == "per_run":
        return f"Currently enrolled: {entry.degree}{major} at {entry.school}, expected graduation {ctx.grad_date}. GPA: {gpa}"
    return f"Graduated: {entry.degree}{major} from {entry.school}. GPA: {gpa}"


def _gpa_meets(q: FormQuestion, gpa: str) -> Optional[bool]:
    """For a Yes/No question naming a minimum ("a cumulative GPA of 3.0 or higher?"), whether his GPA meets it; None
    for any other GPA question."""
    if not q.options or not all(re.fullmatch(r"(?i)\W*(yes|no)\W*", o) for o in q.options if o.strip()):
        return None
    m = re.search(r"\b([0-4]\.\d{1,2})\b", q.label)
    have = re.fullmatch(r"\s*([0-4](?:\.\d+)?)\s*", gpa or "")
    if not m or not have or not re.search(r"(?i)\b(or (higher|above|better|more)|at least|minimum|above|"
                                         r"greater than|exceed\w*)\b", q.label):
        return None
    return float(have.group(1)) >= float(m.group(1))


def gpa_for(q: FormQuestion, ctx: AnswerContext) -> Optional[str]:
    """The GPA a form asks for: the current program's, or the bachelor's when the question says undergraduate.
    Forms only; never on a resume or cover letter (rule 3). A question about the scale is left to Vatsal."""
    text = f"{q.label} {q.description or ''}"
    # a question about the scale, or a GPA on another one, is Vatsal's; "(4.0 Scale)" only says how the GPA reads
    # (Honeywell Aerospace's Oracle form, 2026-11-20)
    four = re.search(r"(?i)\b4(?:\.0+)?[- ]?(?:point )?scale\b|\bscale of 4(?:\.0+)?\b|\bout of 4(?:\.0+)?\b", text)
    if (re.search(r"(?i)\bscale\b", text) and not four) or not ctx.grades:
        return None
    undergrad = re.search(r"(?i)under ?grad|bachelor", text)
    school = next((e.school for e in ctx.profile.education
                   if (e.degree.lower().startswith("bachelor") if undergrad else e.end == "per_run")), None)
    value = ctx.grades.get(school or "")
    if value and q.options:
        try:
            number = float(value)
        except ValueError:
            return value
        for option in q.options:  # "3.5 - 3.79", "3.5-4.0", "3.5-4", "3.5 and above", "Above 3.5", "Lower than 2.74"
            m = re.search(r"(?<![\d.])(\d(?:\.\d+)?)\s*(?:-|to|\u2013)\s*(\d(?:\.\d+)?)(?![\d.])", option)
            if m and float(m[1]) <= number <= float(m[2]):
                return option
            # "3.6 or above (out of 4.0)" and "2.4 or below" (Databricks, 2026-12-04)
            m = re.search(r"(?i)(?:above|over|at least)\s*(\d\.\d+)|(\d\.\d+)\s*(?:\+|(?:and|or) (?:above|higher|"
                          r"greater|more|better)\b)", option)
            if m and number >= float(m[1] or m[2]):
                return option
            m = re.search(r"(?i)(?:below|under|lower than|less than)\s*(\d(?:\.\d+)?)", option)
            if m and number < float(m[1]):
                return option
            m = re.search(r"(?i)(\d\.\d+)\s*(?:and|or) (?:below|lower|less|under)\b", option)
            if m and number <= float(m[1]):
                return option
    return value


NOTE_STYLE = ("a short note in Vatsal's style: 'Hi,' on top, then two short paragraphs, about 60 to 90 words in "
              "all (one specific story from the resume, then one honest line about fit that names a real gap if the "
              "posting asks for something he hasn't done), and 'Thank you,' with 'Vatsal Patel' on the next line")


def _cover_letter(q: FormQuestion, base: dict[str, object], ctx: AnswerContext) -> PlannedAnswer:
    """The run's cover letter (one is written with every resume, Vatsal 2026-11-14): the PDF for an upload, the text
    for a text box. It passed helper's checks, so it needs no separate review and doesn't hold up auto-submit
    (Vatsal, 2026-11-15)."""
    pdf, text = ctx.documents.get("cover_letter"), ctx.documents.get("cover_letter_text")
    if q.type == "file" and pdf:
        return PlannedAnswer(**base, kind="file", value=pdf, confidence=1.0, source="this posting's cover letter")
    if q.type in ("textarea", "text") and text:
        if q.max_length and len(text) > q.max_length:
            return PlannedAnswer(**base, kind="unknown" if q.required else "skip",
                                 note=f"the cover letter has {len(text)} characters; this box takes {q.max_length}")
        return PlannedAnswer(**base, kind="auto", value=text, confidence=1.0, source="this posting's cover letter")
    return PlannedAnswer(**base, kind="unknown" if q.required else "skip", note="this run has no cover letter yet")


# A transcript the posting wants with the application: "Must attach a copy of unofficial transcript" (BMW), "Please
# upload ALL transcripts as part of the application process" (GEICO), "3.3 GPA or above (transcript required)" (ION).
# Until 2027-01-01 only a box the form itself marks required got one: GEICO's and Nissan's optional boxes stayed empty,
# and BMW's "Additional Documents" was never used. Not a call's or an AI chat's transcript, and not one for later.
_TRANSCRIPT_RE = re.compile(
    r"(?i)(?<!call )(?<!calls )(?<!ai )(?<!chat )(?<!interview )(?<!meeting )(?<!video )(?<!audio )(?<!conversation )"
    r"(?<!session )(?<!customer )(?<!earnings )\btranscripts?\b(?! of (?:the |our |all )?(?:calls?|meetings?|interviews?|"
    r"conversations?|sessions?)\b)")
_TRANSCRIPT_ASKED_RE = re.compile(r"(?i)\b(?:attach|submit|submitted|send|provide|upload|include|enclose|required?|"
                                  r"requires|must)\b"
                                  # a line of a list of what to bring: "Unofficial Transcripts"
                                  r"|^\W*(?:a )?(?:copy of )?(?:your )?(?:(?:un)?official |academic |college |university |"
                                  r"current |most recent |latest )*transcripts?\b.{0,60}$")
_TRANSCRIPT_LATER_RE = re.compile(
    r"(?i)\b(?:up)?on request\b|\bif (?:requested|asked|selected|hired|offered|chosen)\b"
    r"|\bmay be (?:required|requested|asked)\b|\bonce (?:hired|selected)\b"
    r"|\b(?:after|upon|before|prior to|at the time of)\b.{0,25}\b(?:offer|hire|hiring|start(?:ing)?|employment|"
    r"onboarding|interviews?)\b")


def transcripts_asked(text: Optional[str]) -> list[str]:
    """The transcripts a posting wants with the application, as the profile's document names: the current program's, the
    undergraduate one, or both ("ALL transcripts"). [] when it wants none, or only later ("upon request")."""
    for piece in re.split(r"[\n\r\u2022;]|(?<=[.!?])\s+", text or ""):
        if not _TRANSCRIPT_RE.search(piece) or not _TRANSCRIPT_ASKED_RE.search(piece) or _TRANSCRIPT_LATER_RE.search(piece):
            continue
        if re.search(r"(?i)\ball\b.{0,30}\btranscripts\b|\bcompleted degree|\b(?:each|every|all) (?:college|universit|"
                     r"institution|school)|\b(?:under)?graduate and (?:under)?graduate\b", piece):
            return ["transcript", "undergrad_transcript"]
        return ["undergrad_transcript" if _UNDERGRAD_TRANSCRIPT_RE.search(piece) else "transcript"]
    return []


# "Undergraduate students must submit a transcript" wants the current one; "your undergraduate transcript" doesn't
_UNDERGRAD_TRANSCRIPT_RE = re.compile(r"(?i)\b(?:under-?\s?grad(?:uate)?|bachelor'?\u2019?s?)(?: degree)? transcripts?\b"
                                      r"|\btranscripts? (?:from|for|of) (?:your |the )?(?:under-?\s?grad|bachelor)")


def _transcript(q: FormQuestion, base: dict[str, object], ctx: AnswerContext) -> PlannedAnswer:
    """A transcript upload the form or the posting requires gets the current program's transcript, or the undergraduate
    one when the question asks for that. Other optional transcript uploads stay empty (Vatsal: "if needed")."""
    undergrad = re.search(r"(?i)under ?grad|bachelor", f"{q.label} {q.description or ''}")
    which = "undergrad_transcript" if undergrad else "transcript"
    if not q.required and not transcripts_asked(ctx.job.description_text):
        return PlannedAnswer(**base, kind="skip", note="optional transcript upload: left empty")
    path = ctx.documents.get(which)
    if not path:
        return PlannedAnswer(**base, kind="unknown" if q.required else "skip",
                             note=f"asks for a transcript: set documents.{which} in data/profile.yaml")
    return PlannedAnswer(**base, kind="file", value=path, confidence=1.0,
                         source="your undergraduate transcript" if undergrad else "your transcript")


def _eeo_key_from_options(options: list[str]) -> str:
    """An EEO question without a telling label ("Please check one of the boxes below"), named by its choices."""
    text = " ".join(options).lower()
    for key, pattern in (("eeo_disability", r"disabilit"), ("eeo_veteran", r"veteran"), ("eeo_hispanic", r"hispanic|latin"),
                         ("eeo_gender", r"\b(male|female|man|woman)\b")):
        if re.search(pattern, text):
            return key
    return "eeo_other"


def _address_hint(answers: list[PlannedAnswer], ctx: AnswerContext) -> None:
    """An address search box (Oracle's Address Line 1) lists the street in every state; the one to pick is his city and
    ZIP, and picking it fills City, State and ZIP below (Vatsal, 2026-12-02)."""
    a = ctx.profile.tier1.address
    hint = " ".join(p for p in (a.city, a.postal_code) if p)
    for answer in answers:
        if answer.key == "address_street" and answer.value and hint:
            answer.match_hint = hint


def _split_street(answers: list[PlannedAnswer], ctx: AnswerContext) -> None:
    """With a separate address line 2, line 1 holds the street alone; with a separate house number, the street's name."""
    if any(a.key == "address_line2" and a.value for a in answers):
        street = ctx.profile.tier1.address.street
        for a in answers:
            if a.key == "address_street" and a.value and street:
                a.value = street
    number = next((a.value for a in answers if a.key == "address_house_number" and a.value), None)
    for a in answers:  # "Street Name" beside a "House Number" box is the name alone
        if number and a.key == "address_street" and a.value and re.match(r"(?i)\W*street name\b", a.label):
            a.value = re.sub(rf"^\s*{re.escape(number)}\s+", "", a.value)


def _full_address(a: Any) -> Optional[str]:
    """Street, unit, city, "<state> <ZIP>" and country on one line."""
    place = " ".join(p for p in (a.state, a.postal_code) if p)
    return ", ".join(p for p in (a.street, a.unit, a.city, place, a.country) if p) or None


_ADDRESS_PARTS = frozenset({"address_line2", "address_city", "address_state", "address_zip", "address_country"})
# sites that plan one page, or one late-appearing block, at a time: a lone address box there is only part of the form
_PAGE_BY_PAGE_SITES = frozenset({"workday", "icims", "oracle", "successfactors", "handshake"})


def _lone_address(answers: list[PlannedAnswer], ctx: AnswerContext) -> None:
    """A company form's only address box, with no City, State or ZIP box beside it, takes the whole address:
    Workable's required "Address" was about to get the street alone (Altren AI, 2026-12-28). Not on the page-by-page
    sites: Oracle's Address Line 1 can show up on its own after the page is filled (TI), and it's a search box."""
    if ctx.job is not None and ctx.job.ats in _PAGE_BY_PAGE_SITES:
        return
    if any(a.key in _ADDRESS_PARTS for a in answers):
        return
    for a in answers:
        if (a.key == "address_street" and a.value and a.field.startswith("generic:")
                and a.type in ("text", "textarea")):
            full = _full_address(ctx.profile.tier1.address)
            if full:
                a.key, a.value = "address_full", full


_MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                "November", "December")


def _birth_date(q: FormQuestion, iso: Optional[str]) -> Value:
    """His birth date, whole or the part a box asks for ("...of birth: Month" gets "August")."""
    m = re.match(r"^\s*(\d{4})-(\d{2})-(\d{2})\s*$", iso or "")
    if not m:
        return Value(None, "profile birth_date", note="your birth date isn't in the profile")
    year, month, day = m.group(1), int(m.group(2)), int(m.group(3))
    part = re.search(r"(?i)(?:^|:\s*)(month|day|year|mm|dd|yyyy)\s*$", q.label)
    kind = (part.group(1).lower() if part else "")
    names = {o.strip().lower() for o in q.options}
    if not kind and q.options and {"january", "february"} <= names:
        kind = "month"
    if not kind and not re.search(r"(?i)\b(date|day)\b", q.label):  # "Year of birth", "Birth month"
        alone = re.search(r"(?i)\b(year|month) of birth\b|\bbirth (year|month)\b", q.label)
        kind = (alone.group(1) or alone.group(2)).lower() if alone else ""
    kind = {"mm": "month", "dd": "day", "yyyy": "year"}.get(kind, kind)
    if kind == "month":
        name = _MONTH_NAMES[month - 1]
        return Value(name, "profile birth_date", candidates=(name, name[:3], f"{month:02d}", str(month)))
    if kind == "day":
        return Value(str(day), "profile birth_date", candidates=(str(day), f"{day:02d}"))
    if kind == "year":
        return Value(year, "profile birth_date")
    return Value(f"{month:02d}/{day:02d}/{year}", "profile birth_date")


# profile values that stay out of helper's messages and notes (Disney's refill printed his phone number, 2026-12-02)
PRIVATE_KEYS = frozenset({"phone", "email", "address_street", "address_house_number", "address_line2", "address_full",
                          "address_zip", "address_county", "citizenship_country", "nuid", "gpa", "birth_date"})


def _decide(q: FormQuestion, value: Value, label_conf: float, cfg: Config,
            key: Optional[str] = None) -> dict[str, object]:
    if value.text is None:
        return {"kind": "unknown" if q.required else "skip", "note": value.note or "no value in your profile",
                "source": value.source}
    text, match_conf = value.text, 1.0
    numbers_only = q.type == "number" or bool(re.search(r"(?i)\bnumbers? only\b|\bdigits only\b|\bnumeric\b", q.label))
    if numbers_only and not re.fullmatch(r"\s*\$?\s*\d[\d,]*(\.\d+)?\s*[kK]?\s*", value.text):
        return {"kind": "unknown" if q.required else "skip", "source": value.source,
                "note": f"the field takes a number only; your profile says '{value.text}'"}
    if q.type == "boolean":  # one checkbox: the value says whether to tick it, its label is not a choice
        if not re.fullmatch(r"(?i)\s*(yes|no|true|false|i agree|agree|checked)\s*", text) and \
                " ".join(text.strip(" *").split()).lower() != " ".join(q.label.strip(" *").split()).lower():
            # a name or a place says nothing about ticking (the at-will box that got his school, 2026-12-17), and the
            # fill leaves such a box unticked: Claude decides instead
            return {"kind": "unknown" if q.required else "skip", "source": value.source,
                    "note": "a single checkbox, and the matched profile value doesn't say whether to tick it"}
        return _finish(q, value, label_conf, text, 1.0, cfg)
    if q.options and value.searched:  # a place in a search box: its own entry, or found by searching at fill time
        opt, s = match_option(value.searched, q.options)  # never a looser match (two towns can share a ZIP code)
        return _finish(q, value, label_conf, opt if opt is not None and s >= 1.0 else value.searched, 1.0, cfg)
    if q.options and q.type == "multi_select":
        picked, scores = [], []
        for part in [p.strip() for p in value.text.split(";") if p.strip()]:
            opt, s = match_option(part, q.options, value.aliases)
            if opt is None or s < 0.8:
                picked = []
                break
            picked.append(opt)
            scores.append(s)
        if picked:
            return _finish(q, value, label_conf, "; ".join(dict.fromkeys(picked)), min(scores), cfg)
    if q.options:
        best, score = None, 0.0
        for candidate in value.candidates or (value.text,):
            opt, s = match_option(candidate, q.options, value.aliases)
            if opt is not None and _other_year(value.text, opt):  # a year-less form ("Spring") of a dated value
                continue
            if s > score:
                best, score = opt, s
            if s >= 0.95:
                break
        if (best is None or score < 0.8) and value.fallback_other:
            other = next((o for o in q.options if _norm(o) in ("other", "others", "other please specify")), None)
            if other:  # a school list without his school surely means "Other"; elsewhere Vatsal confirms it
                best, score = other, (1.0 if key == "school" else 0.7)
        if (best is None or score < cfg.match_ask_threshold) and q.searchable and len(q.options) >= 90 \
                and key in ("address_country", "citizenship_country"):
            # a long list shows only its first entries until typed into: Grainger's Country listed 99 countries, the
            # United States not among them (2026-12-04). The box is searched for the exact name when it's filled.
            return _finish(q, value, label_conf, value.text, 1.0, cfg)
        if best is None or score < cfg.match_ask_threshold:
            return {"kind": "unknown" if q.required else "skip", "source": value.source,
                    "note": f"no option fits your {key.replace('_', ' ')}" if key in PRIVATE_KEYS
                    else f"no option fits '{value.text}'", "confidence": round(score, 3)}
        text, match_conf = best, score
    elif q.type == "textarea" and len(text) < 3 and text.strip().upper() not in ("NA", "N/A") \
            and not re.fullmatch(r"\$?\d[\d,.]*", text.strip()):  # "put NA" (BorgWarner); a number is an answer:
        # Workday's "What is your desired hourly pay rate?" box got "22", the posting's $20 - $24/hr (Marmon, 2026-12-04)
        return {"kind": "unknown" if q.required else "skip", "source": value.source, "note": "needs a written answer"}
    return _finish(q, value, label_conf, text, match_conf, cfg)


def _finish(q: FormQuestion, value: Value, label_conf: float, text: str, match_conf: float,
            cfg: Config) -> dict[str, object]:
    confidence = round(label_conf * match_conf * value.confidence, 3)
    if confidence >= cfg.match_auto_threshold:
        kind = "auto"
    elif confidence >= cfg.match_ask_threshold:
        kind = "confirm"
    else:
        kind = "unknown" if q.required else "skip"
    note = value.note or (f"best guess for '{value.text}'" if kind == "confirm" else None)
    return {"kind": kind, "value": text, "confidence": confidence, "source": value.source, "note": note}


def format_plan(plan: AnswerPlan) -> str:
    order = {"unknown": 0, "free_text": 1, "confirm": 2, "file": 3, "auto": 4, "skip": 5}
    lines = []
    for a in sorted(plan.answers, key=lambda a: (order[a.kind], a.label.lower())):
        star = "*" if a.required else " "
        value = (a.value or "") if a.kind != "file" else (f"({a.value.rsplit('/', 1)[-1]})" if a.key in (
            "transcript", "cover_letter") and a.value else "(the tailored resume PDF)")
        if a.kind == "free_text" and a.value:
            value = f"{a.value[:70]}..." if len(a.value) > 70 else a.value
        conf = f" [{a.confidence:.2f}]" if a.kind in ("auto", "confirm") and a.confidence < 1 else ""
        why = f"  ({a.note})" if a.note and a.kind != "auto" else ""
        lines.append(f"  {a.kind:<9}{star} {a.label[:70]}: {value}{conf}{why}")
    return "\n".join(lines)
