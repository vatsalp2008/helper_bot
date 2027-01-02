"""Eligibility check before a resume is built (spec 8): posting flags, the graduation date, and company caps (8.3).

Explicit or physical blockers mean "recommend skipping and ask Vatsal" (exit 4):
- a named F-1/OPT/CPT exclusion, or a citizenship or clearance requirement his profile doesn't meet;
- an on-site office far from Seattle during the semester;
- a graduation window that neither May 2027 nor December 2027 fits.
Everything else is flagged and the resume is built. Company limits never block: they are flagged first, then the
resume is built and the application goes ahead (Vatsal, 2026-11-14).
"""

from __future__ import annotations

import calendar
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urlparse

from pydantic import Field

from .ats import (adp_other_number, detect_ats, job_id_from_url, job_id_key, normalize_url, site_job_key,
                  text_job_id)
from .companies import contains_word, norm_title, same_company
from .dates import parse_month_year
from .htmltext import plain_spaces
from .keywords import Keywords
from .models import Cap, CapsFile, Config, Job, Profile, StrictModel

FlagLevel = Literal["blocker", "warning", "note"]
Employment = Literal["internship", "co_op", "full_time", "unknown"]
SUBMITTED = ("applied", "submitted_unverified")  # these count toward a cap
IN_PROGRESS = ("drafted", "filled")


class Flag(StrictModel):
    id: str
    level: FlagLevel
    message: str
    evidence: list[str] = Field(default_factory=list)  # posting text, quoted


class CompanyApplication(StrictModel):
    """An application row as the eligibility and duplicate checks see it."""

    id: int
    company: str
    role_title: str
    status: str
    date_applied: Optional[str] = None
    keyword_match_pct: Optional[float] = None
    job_url: Optional[str] = None
    job_id: Optional[str] = None
    ats: Optional[str] = None
    run_id: Optional[str] = None
    notion_page_id: Optional[str] = None
    location: Optional[str] = None


class Duplicate(StrictModel):
    application: CompanyApplication
    kind: Literal["exact", "possible"]  # exact: same job id or link; possible: see find_duplicates
    reason: str


def _norm_location(text: Optional[str]) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split())


def find_duplicates(url: Optional[str], company: str, role_title: str, applications: list[CompanyApplication],
                    location: Optional[str] = None, text: str = "") -> list[Duplicate]:
    """Spec 9 step 1. A posting is identified by its job id or its link. Postings often share a title while having
    different job ids, links or locations, so a title never makes two postings the same (Vatsal, 2026-11-14). Only
    when there is no link or id to compare does a match on company, title AND location count, as "possible"."""
    ats, job_id, norm, title = detect_ats(url), job_id_from_url(url), normalize_url(url), norm_title(role_title)
    place = _norm_location(location)
    # one job on two of the company's sites: Siemens's Req ID 531443 on jobs.sw.siemens.com (a GUID link) and on
    # siemens.avature.net/.../JobDetail/531443 (2026-12-25). The same id at the same company is the same job
    ids = {job_id_key(i) for i in (job_id, text_job_id(text)) if i} - {""}
    host = _host(url)
    number = site_job_key(url)
    found: list[Duplicate] = []
    for a in applications:
        # one Oracle tenant's job under another of its sites (INL), or a job on Amazon's, Google's or Microsoft's own
        # site whose link carries the title or not
        if number and number == site_job_key(a.job_url):
            site = "Oracle site" if number.startswith("oracle:") else "site"
            found.append(Duplicate(application=a, kind="exact", reason=f"same job number on the company's {site}"))
            continue
        a_ats, a_id = a.ats or detect_ats(a.job_url), a.job_id or job_id_from_url(a.job_url)
        a_ids = {job_id_key(i) for i in (a.job_id, job_id_from_url(a.job_url)) if i} - {""}
        a_host = _host(a.job_url)
        # SuccessFactors names one job on career8.successfactors.com and on the company's careers.<x>.com: Teleflex's
        # Requisition ID 14912 came back from its career site after he'd applied (2026-12-26)
        other_site = a_ats != ats or ats == "unknown" or bool(host and a_host and host != a_host)
        if ids & a_ids and other_site and same_company(a.company, company):
            found.append(Duplicate(application=a, kind="exact", reason="same job id on another of the company's sites"))
            continue
        # ADP's two numbers for one job can't be compared (ASTM's 674120 is 9202099531856_92, 2027-01-01)
        two_numbers = ats == a_ats == "adp" and adp_other_number(job_id, a_id)
        if job_id and a_id and ats == a_ats and ats != "unknown" and not two_numbers:
            if job_id_key(job_id) == job_id_key(a_id):
                found.append(Duplicate(application=a, kind="exact", reason="same job id"))
            continue  # both have ids: different ids are different postings
        a_norm = normalize_url(a.job_url)
        two_sites = False
        if norm and a_norm and not two_numbers:
            if norm == a_norm:
                found.append(Duplicate(application=a, kind="exact", reason="same link"))
                continue
            # different links are different postings, except SuccessFactors' own site and the company's career
            # site, which number one job differently (Chiesi's requisition 8046 is 1379730757 on careers.chiesi.com,
            # 2026-12-26), or a SuccessFactors posting and the company's earlier site (Sephora's "Intern, Applied AI &
            # Automation": join.sephora.com in his Notion history, jobs.sephora.com now; "You already applied",
            # 2026-12-26): there the links can't be compared
            two_sites = "successfactors" in (ats, a_ats) and host != a_host
            if not two_sites:
                continue
        if not (title and same_company(a.company, company) and norm_title(a.role_title) == title):
            continue
        a_place = _norm_location(a.location)
        if two_numbers and (place in a_place or a_place in place):  # "Springfield, PA" and "Springfield, PA, US"
            found.append(Duplicate(application=a, kind="possible", reason="same company and title; ADP gives one job two "
                                                                          "numbers, so the links can't be compared"))
        elif place and a_place == place:
            found.append(Duplicate(application=a, kind="possible", reason=(
                "same company, title and location on another of its sites (SuccessFactors)" if two_sites
                else "same company, title and location; no link to compare")))
        elif two_sites and not (place and a_place):  # a location missing on either: possible, to be checked
            found.append(Duplicate(application=a, kind="possible",
                                   reason="same company and title on another of its sites (SuccessFactors)"))
    return found


def _host(url: Optional[str]) -> str:
    return (urlparse(url or "").hostname or "").lower().removeprefix("www.")


class Eligibility(StrictModel):
    recommendation: Literal["build", "skip_and_ask"]
    flags: list[Flag]
    grad_date: str
    grad_date_reason: str
    employment: Employment
    season: Optional[str] = None  # "summer", "fall", "spring", "winter"
    season_year: Optional[int] = None
    location: Optional[str] = None
    keyword_coverage_pct: Optional[float] = None  # share of the posting's technologies the master list has
    company_applications: list[CompanyApplication] = Field(default_factory=list)
    duplicates: list[Duplicate] = Field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return any(f.level == "blocker" for f in self.flags)


# --------------------------------------------------------------------------- posting text

_MONTHS = (r"January|February|March|April|May|June|July|August|September|October|November|December"
           r"|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec")
_SEASONS = r"Spring|Summer|Fall|Autumn|Winter"
# "Timing: May/June 2027 - August/September 2027" pairs its months (Trimble, 2026-12-17: read as no season, so the
# summer internship got May 2027 instead of December 2027); the first month of each pair counts
# "Duration: June, 2027- August, 2027" puts a comma after each month (Northwell, 2026-12-22)
_MONTH_RANGE_RE = re.compile(
    rf"(?i)\b({_MONTHS})\.?(?:\s*/\s*(?:{_MONTHS})\.?)?\s*(?:\d{{1,2}}(?:st|nd|rd|th)?,?\s*)?(?:,\s*)?(?:(20\d\d)\s*)?"
    rf"(?:-|–|to|through|until)\s*({_MONTHS})\.?(?:\s*/\s*(?:{_MONTHS})\.?)?\s*(?:\d{{1,2}}(?:st|nd|rd|th)?,?\s*)?"
    rf"(?:,\s*)?(20\d\d)\b"
)


def _month_number(name: str) -> int:
    return {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10,
            "nov": 11, "dec": 12}[name[:3].lower()]
# "graduating in May of 2028" (Staples, 2026-12-01)
_WHEN = rf"(?:(?:{_MONTHS})\.?\s+(?:of\s+)?\d{{4}}|(?:{_SEASONS})\s+(?:of\s+)?\d{{4}}|\d{{4}})"

# CPT and OPT are acronyms: capitals only, and never "opt-in" or "opt-out" ("Many opt-in culture events across our
# diverse community", Formlabs, 2026-11-19)
_CPT_OPT = r"(?-i:CPT|OPT)(?!-(?i:in|out)\b)"
_VISA = (rf"(?:F-?1|STEM OPT|{_CPT_OPT}|student visas?|international students?|Curricular Practical Training"
         r"|Optional Practical Training)")
_EXCLUSION_RES = [
    # "For example, we are not considering candidates with OPT status." (Farm Bureau Financial Services, 2026-12-23)
    re.compile(rf"(?i)\bnot\s+(?:currently\s+)?(?:considering|accepting|hiring|able to consider)\s+(?:any\s+)?"
               rf"(?:candidates|applicants|students|individuals)\s+(?:with|on|in|who (?:have|hold|are on))\s+[^.\n]{{0,20}}?{_VISA}"),
    # "visa sponsorship, including for student or temporary work authorization programs, is not available for this
    # role" (Bristol Myers Squibb, 2026-12-23): the student programs are F-1's CPT and OPT
    re.compile(r"(?i)\bsponsorship\b,?\s*(?:including|incl\.|such as)\s+(?:for\s+)?(?:any\s+)?student\b[^.\n]{0,60}?"
               r"\b(?:is|are)\s+not\s+(?:available|offered|provided|supported)\b"),
    # "not currently hiring interns for this role if they will need sponsorship at any time in the future, including
    # Optional Practical Training (OPT) or Curricular Practical Training (CPT)" (Cincinnati Financial, 2026-12-23)
    re.compile(rf"(?i)\bnot\s+(?:currently\s+)?(?:hiring|considering|accepting)\b[^.\n]{{0,80}}?\bsponsorship\b"
               rf"[^.\n]{{0,60}}?\b(?:including|such as|incl\.|e\.g\.)\s[^.\n]{{0,20}}?{_VISA}"),
    # "This position is not open for Visa sponsorship or to existing Visa holders" (Daimler Truck, 2026-12-18): an F-1
    # student holds a visa, so it excludes him; no pattern read it and the run was built for auto-submit
    re.compile(r"(?i)\b(?:not open|not available|closed|(?:unable to|cannot|can't|will not|won't|do not|does not) "
               r"(?:consider|hire|accept))\b[^.\n]{0,60}?\b(?:existing|current|any)\s+visa\s+holders?\b"),
    # "Students currently on CPT, OPT, or STEM OPT usually require future sponsorship ... and do not meet the Internal
    # requirements for this program" (Sanofi, 2026-11-24)
    re.compile(rf"(?i)\b{_VISA}\b[^.\n]{{0,80}}?\b(?:(?:are|is)\s+not\s+(?:eligible|considered|accepted|supported)"
               r"|ineligible|not eligible|(?:will|can)\s*not be considered|won't be considered|cannot be considered"
               r"|do(?:es)?\s+not\s+(?:meet|qualify|satisfy)\b)"),
    re.compile(rf"(?i)\b(?:not eligible|ineligible|not open to|not available (?:to|for)|(?:unable to|cannot|can't|will not|"
               rf"won't|do not|does not|not able to) (?:consider|accept|hire|support|sponsor|employ))\b[^.\n]{{0,100}}?\b{_VISA}\b"),
    re.compile(rf"(?i)\bno\s+(?:F-?1|{_CPT_OPT})\b"),
    # "HP, Inc. will not provide any assistance or sign documentation in support of immigration sponsorship
    # including Curricular Practical Training (CPT) or Optional Practical Training (OPT)" (HP, 2026-11-18): CPT/OPT
    # named as part of what it won't support; "no sponsorship, but OPT students are welcome" stays a note
    re.compile(rf"(?i)\b(?:will not|won't|cannot|can't|do not|does not|not able to|unable to)\s+(?:provide|offer|sign"
               rf"|give)\b[^.\n]{{0,120}}?\b(?:sponsorship|documentation|paperwork|assistance)\b[^.\n]{{0,40}}?"
               rf"\b(?:including|such as|incl\.)\s+{_VISA}\b"),
    # "iA (Innovation Associates, Inc.) will not provide support for or sponsor work authorization or visas for this
    # role, including but not limited to F-1 CPT, F-1 OPT, F-1 STEM OPT, J-1, H-1B, ..." (iA, 2026-12-25): F-1 CPT
    # and OPT lead the list of what it won't support; a list that starts with H-1B stays a warning
    re.compile(rf"(?i)\b(?:will not|won't|cannot|can't|do not|does not|not able to|unable to)\s+(?:(?:provide|offer|give)"
               rf"\s+)?(?:support|sponsor\w*)\b[^.\n]{{0,80}}?\b(?:work authori[sz]ation|visas?|sponsorship)\b"
               rf"[^.\n]{{0,40}}?\b(?:including|such as|incl\.)(?:,?\s*but\s+not\s+limited\s+to)?[,:\s]+{_VISA}\b"),
    # "Veeva does not provide sponsorship for employment visa status (e.g., H-1B, OPT, or TN status) for this
    # employment position" (Veeva, 2026-11-23): OPT named among the statuses it won't sponsor; only a warning before
    re.compile(rf"(?i)\b(?:will not|won't|cannot|can't|do not|does not|not able to|unable to)\s+(?:provide|offer)\b"
               rf"[^.\n]{{0,40}}?\bsponsorship\b[^.\n]{{0,60}}?\be\.g\.,?\s+(?:[\w/-]+,?\s+(?:or\s+)?){{0,3}}?{_VISA}\b"),
    # "open only to individuals who ... do not now, or in the future, require visa sponsorship including, but not
    # limited to, H-1B, CPT/OPT/STEM" (Cigna, 2026-11-20): CPT/OPT named as sponsorship candidates mustn't need;
    # "who don't require sponsorship, including students on OPT, are welcome" stays open. Cigna's Business Analytics
    # Intern says "would not require visa support including H-1B, CPT/OPT/STEM" (2026-11-23)
    # "...authorized to work in the United States without sponsorship assistance (CPT, H1B, F1, L etc.)" (CME Group,
    # 2026-12-03): the statuses in parentheses right after it
    # "...must not need sponsorship now or in the future (e.g., F1)" (Murphy Oil, 2026-12-23): "must not" too
    re.compile(rf"(?i)\b(?:(?:do|does|will|would|shall|must|cannot|can't)\s+not\b[^.\n]{{0,40}}?\b(?:require|need)\w*|without)\b"
               rf"[^.\n]{{0,40}}?\b(?:sponsorship|support|assistance)\b(?:[^.\n]{{0,40}}?\b(?:including|such as|incl\.|"
               rf"e\.g\.)|\s*\()[^.\n]{{0,60}}?\b{_VISA}\b"
               rf"(?![^.\n]{{0,40}}?\b(?:welcome|are eligible|is eligible|encouraged)\b)"),
    # "Individuals with temporary visas such as E, F-1, H-1, H-2, L, B, J, or TN or who need sponsorship for work
    # authorization now or in the future, are not eligible for hire." (Vertiv, 2026-12-03): F-1 in a list of visas, too
    # far from "are not eligible" for the first pattern
    re.compile(rf"(?i)\bvisas?\b[^.\n]{{0,20}}?\b(?:such as|including|e\.g\.,?|like)\s[^.\n]{{0,40}}?\b{_VISA}\b"
               rf"[^.\n]{{0,140}}?\b(?:(?:are|is)\s+(?:not\s+|in)eligible|not eligible|(?:will|can)\s*not be considered"
               rf"|won't be considered|cannot be considered)\b"),
    # "...must be able to maintain such authorization without current or future employer or school sponsorship"
    # (GE Appliances, 2026-12-03): an F-1 student's status and CPT come through the school
    re.compile(r"(?i)\b(?:without|not\s+(?:require|need)\w*)\b[^.\n]{0,60}?\b(?:school|university)\s+sponsorship\b"),
    # "Applicants requiring employment visa sponsorship now or in the future (e.g., F-1 STEM OPT, H-1B, TN, J1 etc.)
    # will not be considered" (TQL, 2026-11-25): the "etc." stopped the first pattern short of "will not be considered"
    re.compile(rf"(?i)\b(?:requir|need)\w*\b[^.\n]{{0,60}}?\bsponsorship\b[^.\n]{{0,40}}?\b(?:including|such as|incl\.|"
               rf"e\.g\.)[^\n]{{0,80}}?\b{_VISA}\b[^\n]{{0,60}}?\b(?:(?:will|would|shall)\s+not\s+be\s+considered|"
               rf"won't be considered|cannot be considered|(?:are|is)\s+(?:not|in)eligible|not eligible)\b"),
    # "...will not sponsor a new applicant for employment authorization, or offer any immigration related support for
    # this position (i.e. H1B, F-1 OPT, ...)" (DataLab USA), "Please do not apply for this role if at any time (now or
    # in the future) you will need immigration support (i.e., H-1B, TN, STEM OPT Training Plans, etc.)" (USAA,
    # 2026-12-08): the statuses listed in parentheses after the immigration support it won't give
    re.compile(rf"(?i)\b(?:will not|won't|cannot|can't|do not|does not|not able to|unable to)\b[^\n]{{0,140}}?"
               rf"\b(?:immigration|visa)(?:[- ]related)?\s+(?:support|sponsorship|assistance)\b[^\n(]{{0,30}}?\(\s*"
               rf"(?:i\.e\.|e\.g\.)?[,\s]*[^\n)]{{0,60}}?\b{_VISA}\b"
               rf"(?![^\n]{{0,40}}?\b(?:welcome|are eligible|is eligible|encouraged|available|offered|provided)\b)"),
    # "Oracle is not in a position now, nor in the future, to offer US immigration sponsorship for this role which
    # includes, but is not limited to, support of H-1B, TN, O-1, green card or F-1 e.g. OPT, CPT, I-20" (Oracle,
    # 2026-12-12)
    re.compile(rf"(?i)\bnot in a position\b[^.\n]{{0,40}}?\bto (?:offer|provide|support)\b[^.\n]{{0,60}}?\bsponsorship\b"
               rf"[^.\n]{{0,40}}?\b(?:includ\w*|such as|incl\.|e\.g\.)[^.\n]{{0,80}}?\b{_VISA}\b"),
    # "Bloom Energy is unable to provide VISA sponsorship to interns or new grad hires on an F-1, J-1 or other visa for
    # this position, regardless of CPT or OPT status." (Bloom Energy, 2026-12-14): student visa holders are out, whatever
    # their CPT or OPT
    re.compile(rf"(?i)\b(?:will not|won't|cannot|can't|do not|does not|not able to|unable to)\b[^.\n]{{0,80}}?"
               rf"\bsponsor\w*\b[^.\n]{{0,140}}?\bregardless of\b[^.\n]{{0,20}}?\b{_VISA}\b"),
    # "This role will not be providing OPT support." (AstraZeneca, 2026-12-10): the support it won't give is CPT/OPT itself
    re.compile(rf"(?i)\b(?:will not|won't|cannot|can't|do not|does not|is not|not able to|unable to)\s+(?:be\s+)?"
               rf"(?:provid(?:e|ing)|offer(?:ing)?|giv(?:e|ing))\s+(?:any\s+)?{_VISA}(?:\s*/\s*{_VISA})*\s+"
               rf"(?:support|sponsorship|assistance)\b"),
]
# "Work visa sponsorship is not available for this role. This includes participation in Curricular Practical Training
# (CPT), Optional Practical Training (OPT), and F-1 Visa programs." (CVS Health, 2026-12-02): the next sentence names
# CPT/OPT as part of what isn't offered. Only a sentence that withholds sponsorship counts, never "must be authorized"
_SPONSORSHIP_WITHHELD_RE = re.compile(
    r"(?i)\bsponsorship\b[^.\n]{0,40}?\b(?:is|are)\s+(?:not\s+|un)(?:available|offered|provided|supported)\b"
    r"|\b(?:will not|won't|cannot|can't|do not|does not|not able to|unable to)\s+(?:offer|provide|support|sponsor)\b"
    r"[^.\n]{0,40}?\b(?:sponsorship|visas?)\b|\bno (?:work |employment )?(?:visa |immigration )?sponsorship\b"
    # "Please note that this position is not eligible for visa sponsorship now or in the future." (AmFam, 2026-12-08)
    r"|\bnot eligible for (?:work |employment )?(?:visa |immigration )?sponsorship\b"
    # "Wellmark is not considering applicants for this position that require any type of immigration sponsorship ...
    # now or in the future" (Wellmark, 2026-12-12), followed by "This includes, but IS NOT LIMITED TO: F1-OPT, F1-CPT"
    r"|\bnot (?:considering|accepting|hiring)\s+(?:applicants|candidates|individuals)\b[^.\n]{0,60}?\b(?:requir|need)\w*"
    r"\b[^.\n]{0,60}?\bsponsorship\b")
_INCLUDES_VISA_RE = re.compile(
    # "This includes H-1B sponsorship, as well as any candidates currently requiring or anticipated to require OPT,
    # CPT, or STEM OPT extension sponsorship." (AmFam, 2026-12-08)
    # "This includes, for example, situations where a candidate may have temporary work authorization while enrolled in
    # school or upon graduation (e.g., CPT, OPT) but would need H-1B visa sponsorship within a few years" (Zions
    # Bancorporation, 2026-12-24): read with _no_abbreviations, so "e.g." doesn't end the reach
    rf"(?i)^(?:this|that)\s+(?:also\s+)?(?:includes?|applies to|extends to)\b[^.\n]{{0,160}}?\b{_VISA}\b"
    r"(?![^.\n]{0,40}?\b(?:welcome|are eligible|is eligible|encouraged)\b)")
# "Candidates must be legally authorized to work in the U.S. without requiring immigration sponsorship now or in the
# future. This includes holders of H-1B, H4, L-1, L-2, TN, OPT, CPT, and other nonimmigrant visas." (Allianz,
# 2026-12-11): after a without-sponsorship rule, a list that puts OPT or CPT beside H-1B names who needs sponsorship
_WITHOUT_SPONSORSHIP_RE = re.compile(
    r"(?i)\b(?:without|not\s+(?:require|need)\w*)\b[^.\n]{0,40}?\b(?:visa |immigration |employment )?sponsorship\b")
_INCLUDES_H1B_LIST_RE = re.compile(
    rf"(?i)^(?:this|that)\s+(?:also\s+)?(?:includes?|applies to|extends to)\b[^.\n]{{0,60}}?\bH-?1-?B\b[^.\n]{{0,80}}?"
    rf"\b{_VISA}\b(?![^.\n]{{0,40}}?\b(?:welcome|are eligible|is eligible|encouraged)\b)")
_VISA_POSITIVE_RE = re.compile(rf"(?i)\b{_VISA}\b[^.\n]{{0,60}}?\b(?:welcome|are eligible|is eligible|encouraged|supported)\b")
# "Visa sponsorship: H-1B and OPT/CPT support available, with immigration counsel." offers it too (Goaly, 2026-12-09),
# unless the sentence says there is none ("No OPT/CPT support is available")
_VISA_SUPPORT_RE = re.compile(rf"(?i)\b{_VISA}\b[^.\n]{{0,30}}?\bsupport\s+(?:is\s+|are\s+)?(?:available|offered|provided)\b")
_NEGATED_RE = re.compile(r"(?i)\b(?:no|not|isn't|aren't|without|unable|cannot|can't)\b")
# "open to students who are legally authorized to work in the United States for the duration of the internship,
# including through CPT or OPT" (Bayesian Health, 2026-12-09) counts them as authorized
_VISA_INCLUDED_RE = re.compile(rf"(?i)\b(?:authori[sz]ed|eligible|permitted) to work\b[^.\n]{{0,120}}?\bincluding\s+"
                               rf"(?:through|via|on|with|under)?\s*(?:an?\s+)?{_VISA}")
# a graduation date that rules applicants out: "Applicants who have graduated before September 2027 will not be
# considered" (Keysight, 2026-12-09)
_GRAD_EXCLUDED_RE = re.compile(r"(?i)\b(?:will not|won't|would not|cannot|can't|are not|aren't|is not|isn't)\s+(?:be\s+)?"
                               r"(?:considered|eligible|accepted)\b|\bineligible\b")
# who should take another posting, not who may take this one: "Graduating in December 2026 instead? Please apply to our
# ... (December 2026 Graduates) posting rather than this one" on Wolverine's posting for Spring 2027 graduates (2027-01-01)
_OTHER_POSTING_RE = re.compile(r"(?i)\binstead\s*\?|\brather than (?:to )?this (?:one|posting|role|position|job)\b"
                               r"|\bapply (?:to|for) (?:our|the) [^\n]{0,140}\b(?:posting|role|position|job|requisition)s?\b"
                               r"[^\n]{0,20}\binstead\b")
# the role's own start, never a graduation: "graduating in Spring 2027 (April to June), with an anticipated start date in
# Summer 2027" read as June 2027 alone (Wolverine, 2027-01-01)
_ROLE_START_RE = re.compile(rf"(?i)\bstart(?:ing)?\s+dates?\s*(?:of|is|in|on|by|:)?\s*(?:early |mid[- ]|late )?{_WHEN}"
                            rf"|\b(?:start|begin)(?:ing|ning)?(?:\s+(?:full[- ]time|work(?:ing)?|employment))*\s+(?:in|on)\s+"
                            rf"(?:early |mid[- ]|late )?{_WHEN}")
# the school year he'd be in, never a graduation: "entering your senior year in Fall 2027 (expected graduation in 2028)"
# read as Sep 2027 to Dec 2028, so a December 2027 graduate fit a posting for 2028 graduates (Ralliant, 2027-01-01)
_SCHOOL_YEAR_RE = re.compile(rf"(?i)\b(?:enter|start|begin(?:n)?|return)(?:ing|s)?\s+(?:(?:to|for)\s+)?(?:(?:your|their|his|her|the|an?)"
                             rf"\s+)?(?:\w+\s+){{0,2}}year\b[^.;,()\n]{{0,40}}?\b(?:in|by|during)\s+(?:the\s+)?{_WHEN}")
_CPT_OPT_RE = re.compile(rf"\b{_CPT_OPT}\b|(?i:\b(?:curricular|optional) practical training\b)")
# CPT is also healthcare's code set, Current Procedural Terminology: "Familiarity with HL7, FHIR, ICD-10, or CPT is a
# plus." (NationsBenefits, 2026-12-17) read as an unclear CPT/OPT mention, and its warning would hold auto-submit
_MEDICAL_CODES_RE = re.compile(
    r"(?i)\bICD[- ]?(?:9|10|11)(?:-CM|-PCS)?\b|\bHCPCS\b|\bHL7\b|\bFHIR\b|\bSNOMED\b|\bLOINC\b|\bDRGs?\b|\bNDC\b"
    r"|\b(?:procedure|procedural|billing|medical|diagnosis|diagnostic) cod(?:e|es|ing)\b|\bcurrent procedural terminology\b")
_STUDENT_VISA_RE = re.compile(rf"(?-i:\bOPT\b)|(?i:practical training|\bF-?1\b|\bvisas?\b|\bsponsor|\binternational student)")


def _medical_cpt(sentence: str) -> bool:
    """A sentence whose CPT is the medical code set: it names other medical codes and nothing about student visas."""
    return bool(_MEDICAL_CODES_RE.search(sentence)) and not _STUDENT_VISA_RE.search(sentence)
_NO_SPONSOR_RE = re.compile(
    # "without requiring company sponsorship to obtain or keep U.S. work authorization" (Regal Rexnord, 2026-12-17);
    # "without the need for future or current sponsorship" (Siemens' Strategic Student Program, 2026-12-20)
    r"(?i)\bwithout (?:the need for |requiring |needing |requiring the need for )?(?:current or future |future or current |future |"
    r"employer |company )?(?:visa |immigration )?sponsorship|\bnot require (?:visa |immigration )?sponsorship"
    # "now or in the future" counts only beside sponsorship or work authorization: "...your family's needs, now and in
    # the future" was the only evidence for Kontoor's no-sponsorship warning (2026-12-17)
    r"|\b(?:sponsor\w*|visas?|immigration|authori[sz]\w*)\b[^.\n]{0,120}?\bnow (?:and|or) in the future\b"
    r"|\bnow (?:and|or) in the future\b[^.\n]{0,80}?\b(?:sponsor\w*|visas?|immigration|authori[sz]\w*)\b"
    r"|\b(?:will not|won't|unable to|cannot|can't|do not|does not|not able to) (?:offer |provide |support )?"
    r"(?:visa |immigration |employment visa )?sponsor|\bno (?:visa |immigration )?sponsorship|\bsponsorship (?:is )?not "
    r"(?:available|offered|provided)|\bmust be (?:legally )?authorized to work in the (?:U\.?S\.?|United States)"
    r"|\bnot eligible for (?:visa |immigration )?sponsorship"  # Samsung, 2026-11-17
    # YC's visa field "US citizen/visa only" (2026-12-29): the company won't sponsor, and a visa holder already allowed
    # to work (CPT/OPT) is fine, so it reads as any no-sponsorship posting, never as a citizenship requirement
    r"|\bU\.?S\.? citizen\s*/\s*visa only\b"
)
_EXPORT_RE = re.compile(
    r"(?i)\bexport[- ]control|\bITAR\b|\bexport administration regulations|\bU\.?S\.? persons?\b|\bdeemed export"
    r"|\bgovernment authori[sz]ation|\bexport licen[cs]e"
    # "Compliance with the Department of Energy's regulation 10 CFR 810 is required." (PSEG, 2026-12-26): nuclear
    # technology rules that only a U.S. person or a "Generally Authorized" country's national meets without a license
    r"|\b10\s*C\.?F\.?R\.?\s*(?:Part\s*)?810\b|\bPart\s+810\b"
)
# "Indefinite U.S. work authorized individuals only" (Bosch, 2026-11-17): CPT/OPT is time-limited, so only a citizen
# or permanent resident meets it (his rule answers "No" to permanent work authorization questions)
_PERMANENT_AUTH_RE = re.compile(
    r"(?i)\b(?:indefinite(?:ly)?|permanent(?:ly)?)\s+(?:U\.?S\.?\s+)?"
    r"(?:work[- ]?authori[sz](?:ed|ation)|authori[sz]ed to work|right to work)\b"  # "indefinite right to work" (S&P)
    r"|\bauthori[sz]ed to work in the (?:U\.?S\.?|United States)\s+(?:on an? )?(?:indefinite(?:ly)?|permanent(?:ly)?)\b"
    # "Are authorized to work in the U.S. without restrictions" (Kontoor Brands, 2026-12-17): CPT/OPT is restricted
    r"|\bauthori[sz]ed to work in the (?:U\.?S\.?|United States)\s+without (?:any )?restrictions?\b"
    r"|\bunrestricted (?:U\.?S\.? )?(?:work authori[sz]ation|authori[sz]ation to work)\b"
)
_US_PERSON_RE = re.compile(
    r"(?i)\b(?:must be|required to be|need to be|candidates? must be)\b[^.\n]{0,20}?\bU\.?S\.? persons?\b"
    r"|\bU\.?S\.? persons? (?:status )?(?:is |are )?(?:required|only)\b|\bonly (?:open to )?U\.?S\.? persons\b"
    # "This job requires a U.S. Person" (RTX, 2026-11-30): only an export-control warning before
    r"|\brequires? (?:an? )?U\.?S\.? persons?\b"
    # "only individuals who qualify as U.S. persons (citizens, permanent residents, asylees, or refugees) are eligible
    # for this position" (Moderna's co-ops, 2026-11-23): only a warning before, so both were built
    r"|\bonly (?:individuals|candidates|applicants|persons|people|those)\b[^.\n]{0,30}?\bU\.?S\.? persons\b"
    # "Must be legally authorized to work in the United States as a U.S. citizen, national, asylee, refugee, or lawful
    # permanent resident" (Atlantic Health, 2026-11-19): the U.S. person statuses spelled out, which F-1 isn't
    r"|\b(?:must|required to|need to)\b[^.\n]{0,40}?\bauthori[sz]ed to work\b[^.\n]{0,40}?\bas an?\s+(?:U\.?S\.?\s+)?"
    r"citizen\b[^.\n]{0,80}?\b(?:asylees?|refugees?|(?:lawful )?permanent residents?)\b"
    # "- Are a US citizen or permanent resident. To access APL's facilities and networks, US Citizenship or permanent
    # resident status is required" (Johns Hopkins APL, 2026-11-24): find listed it as eligible
    r"|\bU\.?S\.? citizen(?:ship)? or (?:lawful )?permanent resident(?:cy| status)?\b[^.\n]{0,20}?\b(?:is |are )?"
    r"required\b"
    r"|^(?:are|be|must be) an? U\.?S\.? citizen or (?:a )?(?:lawful )?permanent resident\b"
    # a line of its own under the posting's place: "U.S. Citizen or Permanent Resident" (Ralliant, 2027-01-01)
    r"|^U\.?S\.? citizens? or (?:lawful |U\.?S\.? )?permanent residents?(?:\s*\([^)]*\))?(?:\s+only)?\s*\.?$"
    # "employment ... is contingent upon the candidate's ability to access all applicable export-controlled information
    # without additional export licensing being required" (Planet, 2026-12-17): only a U.S. person needs no license, so
    # it was only an export-control warning and four Planet internships were listed as eligible
    r"|\bexport[- ]controlled\b[^.\n]{0,80}?\bwithout (?:(?:any|additional|an?|the need for|further)\s+)*export "
    r"licen[cs](?:e|es|ing)\b"
)
# a form question that states the rule: "Pursuant to OTTO's government contracts, applicants must be (a) a U.S. citizen,
# (b) a U.S. permanent resident, or (c) a 'protected person' as defined by 8. U.S.C. § 1324b(a)(3)." (2026-12-18: the
# description only said it can't sponsor, so it was built). Read whole: its "U.S." and "8." aren't sentence ends
_FORM_US_PERSON_RE = re.compile(
    r"(?i)\b(?:must|required to|need to)\s+be\b.{0,20}?\bU\.?\s?S\.?\s+citizens?\b.{0,80}?\bpermanent residents?\b"
    r".{0,80}?\b(?:protected (?:persons?|individuals?)|asylees?|refugees?)\b"
)
_STATES_RULE_RE = re.compile(r"(?i)\b(?:requires?|required)\b")
_CITIZEN_RE = re.compile(
    r"(?i)\b(?:must be|requires?|required to be|only|open to)\b[^.\n]{0,40}?\bU\.?S\.? citizens?(?:hip)?\b"
    r"|\bU\.?S\.? citizens?(?:hip)? (?:is |are )?(?:required|only)\b"
    # a bare list item under the requirements: "- U.S. citizenship." (Technology Service Corp, 2026-11-17)
    r"|^(?:U\.?S\.?|United States) citizen(?:ship)?(?:\s*\([^)]*\))?\.?$"  # "US Citizenship (due to project ...)"
)
# "Public Trust Clearance: Must have lived in the US for at least 3 years" (Laansu, 2026-11-18): a federal
# background check that needs 3 years of U.S. residency, which a recent arrival doesn't have yet
_PUBLIC_TRUST_RE = re.compile(r"(?i)\bpublic trust\b")
# the same check in its own words: "Three years of continuous residency in the U.S. for issuance of a Government Security
# credential" (KBR's Trinzic, Sioux Falls, 2027-01-02). "Must live in the U.S. and have 3+ years of experience" isn't one.
_THE_US = r"(?:the\s+)?(?:(?-i:U\.?S\.?(?:A\.?)?)(?!\w)|United\s+States)"
_THREE_YEARS = (r"(?:three|four|five|six|seven|eight|nine|ten|[3-9]|10)(?:\s*\(\d+\))?\+?"
                r"(?:\s+(?:consecutive|continuous|full|cumulative)"
                r"|\s+(?:out\s+)?of\s+the\s+(?:last|past|previous|prior)\s+\w+(?:\s*\(\d+\))?)*[-\s]+years?")
_FOR_AT_LEAST = (r"(?:for|of)\s+(?:(?:at\s+least|a\s+minimum\s+of|no\s+less\s+than|more\s+than|over"
                 r"|(?:the\s+)?(?:last|past|previous|prior|preceding))\s+)*")
_US_YEARS_RE = re.compile(
    rf"(?i)\b{_THREE_YEARS}['’]?\s+(?:of\s+)?(?:\w+\s+){{0,2}}?(?:residen(?:cy|ce)\s+(?:with)?in\s+{_THE_US}"
    rf"|{_THE_US}\s+residen(?:cy|ce)\b)"
    rf"|(?:\b{_THE_US}\s+residen(?:cy|ce)|\bresiden(?:cy|ce)\s+in\s+{_THE_US})\s+{_FOR_AT_LEAST}{_THREE_YEARS}\b"
    # "Must have lived in the US for at least 3 years", "resided in the United States for three (3) of the last five (5) years"
    rf"|\b(?:resid(?:e|ed|ing|ents?)|liv(?:e|ed|ing))\b(?:\s+\w+ly)?\s+(?:in|of)\s+{_THE_US}\s+(?:\w+ly\s+)?{_FOR_AT_LEAST}"
    rf"{_THREE_YEARS}\b"
    rf"|\b(?:resid(?:e|ed|ing)|liv(?:e|ed|ing))\b(?:\s+\w+ly)?\s+{_FOR_AT_LEAST}{_THREE_YEARS}\s+(?:\w+\s+)?in\s+{_THE_US}"
)
_CLEARANCE_RE = re.compile(
    r"(?i)\b(?:active|current|secret|top secret|TS/SCI|security) clearance\b[^.\n]{0,60}?\b(?:required|must|needed)\b"
    # "Ability to obtain and maintain a U.S. Department of Defense Secret security clearance" (TSC, 2026-11-17)
    r"|\b(?:must|required to|ability to|able to|eligible to) (?:hold|have|obtain|maintain)"
    r"(?:U\.S\.(?:A\.)?|[^.\n]){0,60}?\bclearance\b"
    # "Eligibility to obtain a DoD security clearance, which includes U.S. citizenship", "must meet eligibility
    # requirements for obtaining a DoD Security Clearance" (Applied Research Associates, 2026-11-22)
    r"|\beligibility\b[^.\n]{0,40}?\b(?:obtain(?:ing)?|hold(?:ing)?)\b(?:U\.S\.(?:A\.)?|[^.\n]){0,40}?\bclearance\b"
    # "Required Qualifications: TS/SCI with Full Scope Polygraph" names no "clearance" (Freedom Technology
    # Solutions Group, 2026-11-24); a preferred one doesn't block
    r"|\b(?:TS/SCI|top secret)\b[^.\n]{0,30}?\b(?:with|w/)\s*(?:an?\s+)?(?:full[- ]scope\s+|FS\s+|CI\s+)?poly(?:graph)?\b"
    r"(?![^.\n]{0,40}\b(?:preferred|desired|a plus|nice to have|bonus)\b)"
    # "What You Must Have ... Clearance: Active TS/SCI with willingness to obtain CI Polygraph" (GRVTY, 2026-12-08)
    r"|(?:\bclearance\s*:\s*(?:an?\s+)?|\b(?:active|current)\s+)(?:active\s+|current\s+)?(?:TS/SCI|top secret|secret)\b"
    r"(?![^.\n]{0,40}\b(?:preferred|desired|a plus|nice to have|bonus)\b)"
    # a posting's header field "Security Clearance: Ability to Obtain" (HII Mission Technologies, 2026-12-26); its
    # "Security Clearance: None" postings stay open
    r"|\bsecurity clearance\s*:\s*(?:the\s+)?(?:ability|able|eligib(?:le|ility)|willing(?:ness)?) to obtain\b"
    # "The DevOps team positions require fully cleared individuals" (Amentum, Hanover MD, 2026-11-24)
    r"|\b(?:requires?|required|must be|only)\b[^.\n]{0,10}?\b(?:fully |currently |actively )?cleared "
    r"(?:individuals|candidates|applicants|personnel|people|engineers|staff)\b"
)
_UNDERGRAD_RE = re.compile(
    r"(?i)\b(?:pursuing|enrolled in|working towards?|candidates? for|currently in)\s+(?:a |an |your )?"
    # "Currently pursuing an Associate's or Bachelor's degree" (Regal Rexnord, 2026-12-17: no note)
    r"(?:associate['’]?s(?: degree)?\s+or\s+(?:a |an )?)?"
    r"(?:bachelor['’]?s|B\.?S\.?|B\.?A\.?|undergraduate)(?: degree| program)?\b"
    r"|\bundergraduate (?:students?|candidates?) only\b|\bonly (?:open to )?undergraduates?\b"
    r"|\b(?:rising )?(?:sophomores?|juniors? or seniors?|sophomore or junior)\b"
    # "for undergraduate students who are rising seniors", "enrollment in an accredited Bachelor's degree program"
    # (Attain Partners, 2026-11-18)
    r"|\bfor undergraduate students\b|\brising seniors?\b"
    r"|\benrollment in an? (?:accredited )?(?:bachelor['’]?s|undergraduate) (?:degree )?program\b"
    # "Students who are currently seeking a Bachelor's degree in Industrial Engineering..." (Western Digital,
    # 2026-12-03); never a hiring line like "We are seeking a B.S. graduate"
    r"|\b(?:currently seeking|(?:students?|candidates?|applicants?) (?:who are )?seeking)\s+(?:a |an |your )?"
    r"(?:bachelor['’]?s|B\.?S\.?|B\.?A\.?|undergraduate)(?: degree| program)?\b"
)
_PHD_ONLY_RE = re.compile(
    # "Studying towards a PhD degree in Physics..." (ASML, 2026-11-30: read as graduate students considered)
    r"(?i)\b(?:pursuing|enrolled in|enrollment in|candidates? for|currently in|working towards?|studying (?:towards?|for))\s+"
    r"(?:a |an |your )?(?:Ph\.?D|doctora)|\bPh\.?D\.?\s*(?:[\s-]*level\s+)?(?:research\s+)?(?:intern|internship|students?|candidates?)\b"
    # "Active enrollment in a doctoral program ... Completion of at least one year of your PhD program by Summer 2027"
    # (NBME, 2026-12-23: read as "graduate students are considered")
    r"|\b(?:years?|semesters?)\s+of\s+(?:your|a|their)\s+(?:Ph\.?D|doctoral)\.?\s+(?:program|studies)\b"
    # "We are looking for PhD level students majoring Computer Science, Data Science..." (AstraZeneca, 2026-12-10)
    # "Current enrollment in an Engineering ..., Computer Science, or related degree-seeking program at the Doctorate
    # level" (Intuitive's Reinforcement Learning Engineer Intern, 2026-12-31: read as open to him)
    r"|\bat the (?:doctora(?:l|te)|Ph\.?D\.?)[- ]level\b"
)
# "must not have an advanced degree in field relevant to the role/project" (Allen Institute's ASPIRE year, 2026-12-26):
# his MS in Computer Science, finished before such a program starts, rules him out
_NO_ADVANCED_DEGREE_RE = re.compile(
    r"(?i)\b(?:must|should|can|may)\s*(?:not|n['’]t)\s+(?:already\s+)?(?:have|hold|possess)\s+(?:earned\s+|completed\s+)?"
    r"(?:an?\s+|any\s+)?(?:advanced|graduate|master['’]?s|post-?graduate)\s+degrees?\b"
    r"|\bno\s+(?:advanced|graduate|master['’]?s)\s+degrees?\b[^.\n]{0,40}\b(?:allowed|permitted|eligible|accepted)\b"
    r"|\bcandidates?\s+(?:with|holding)\s+(?:an?\s+)?(?:advanced|graduate|master['’]?s)\s+degrees?\s+(?:are|is|will)\s+not\b")
# Research positions: Vatsal doesn't apply to them (2026-11-17; helper find reads titles). A posting whose own words call
# the role research is one too, whatever its title (Vatsal, 2026-12-02: Genentech's "2027 Summer Intern - AI for Drug
# Discovery" is "a 6-month research internship"). "Our research scientists" or "the research team" around an
# engineering role don't count, and neither does "not a research role".
_RESEARCH_ROLE_RE = re.compile(
    r"(?i)(?<!\bnot )(?<!n't )\b(?:a|an|this|our|the)\s+(?:(?!not\b)[\w-]+\s+){0,3}?"
    r"research(?:[- ](?:focused|oriented|based))?\s+(?:internships?|interns?|positions?|roles?|fellowships?|"
    r"residenc(?:y|ies))\b"
    # "students ... to join our research team in developing new AI and LLM algorithms" (Bosch, 2026-12-07); a
    # "research engineering team" is engineering, and partnering with a research team is no joining
    r"|\bjoin\s+(?:our|a|the)\s+(?:[\w&-]+\s+){0,2}?research\s+(?:team|group|lab)\b"
    # "Conduct literature surveys and summarize key findings" (Intuitive's R&D team, 2026-12-07)
    r"|\bliterature\s+(?:surveys?|research)\b"
    # "interns will ... complete a research project. The expected deliverable is an internal research presentation" (NBME)
    r"|\bcomplete\s+(?:a|an|their|your)\s+research\s+projects?\b"
)
# "interact with fellow graduate students" (NBME's PhD internship, 2026-12-23) is who he'd work with, not who may apply
_MASTERS_RE = re.compile(r"(?i)\b(?:master['’]?s|M\.?S\.?(?!\w)|MSc|(?<!fellow )(?<!other )graduate students?)")
_DEGREE_ASK_RE = re.compile(r"(?i)\b(?:pursuing|enrolled|degree|students?)\b")
# a sentence about what PhD interns are paid says nothing about who may apply: "Additional compensation may be
# available for intern PhD candidates" blocked Marvell's Business Analyst Intern, BS (2026-12-08)
_PAY_WORDS = r"\b(?:compensation|salary|salaries|pay|paid|stipends?|bonus)\b"
_PHD_UNLESS_RE = re.compile(_MASTERS_RE.pattern + "|" + _PAY_WORDS, re.IGNORECASE)
# nor does a pay sentence that lists degrees open a PhD posting to master's students: "actual pay will be determined
# based on ... degree-seeking academic program (PhD, Master's, Bachelor's, etc)" let Intuitive's PhD-only Computer
# Vision intern through (2026-12-22)
_PAY_RE = re.compile(_PAY_WORDS, re.IGNORECASE)
# "Master level degree candidate or a rising senior working towards a bachelor's degree" (BioMarin, 2026-12-10)
_GRAD_LEVEL_RE = re.compile(r"(?i)\b(?:master['’]?s|master[\s-]+level|M\.?S\.?|graduate (?:students?|degree|program)"
                            r"|Ph\.?D\.?|MBA)\b")
# "pursuing a bachelor's degree (or higher)" takes graduate students too (Honeywell Aerospace, 2026-11-20); the "or
# higher" belongs to the degree, not to a GPA later in the sentence
_OR_HIGHER_RE = re.compile(r"(?i)\b(?:bachelor['’]?s|B\.?S\.?|B\.?A\.?|undergraduate)(?: degree)?\s*\(?\s*or "
                           r"(?:higher|above|(?:an? )?(?:advanced|graduate) degree)\b")
_IMMEDIATE_RE = re.compile(
    r"(?i)\bimmediate(?:ly)? start|\bstart immediately\b|\bstart(?:ing)? (?:ASAP|as soon as possible)\b"
    r"|\bimmediate (?:opening|availability|start date)\b"
)
_FULL_TIME_HOURS_RE = re.compile(r"(?i)\bfull[- ]time\b|\b40\s*(?:hours|hrs)\b")
_ONSITE_RE = re.compile(r"(?i)\bon[- ]?site\b|\bin[- ]office\b|\bin[- ]person\b|\bhybrid\b|\brelocat")
# "2027 Fall Intern ... Intensive 6 months, full-time ... Program start dates are in May/June 2027 (Summer)." (Genentech,
# 2026-12-11): a 6-month internship that starts in the summer runs through the fall, which is fine (Vatsal, 2026-12-02)
_SIX_MONTHS_RE = re.compile(r"(?i)\b(?:6|six)[- ]months?\b")
_SUMMER_START_RE = re.compile(r"(?i)\bstart(?:s|ing)?(?:\s+dates?)?\b[^.\n]{0,30}?\b(?:May|June|summer)\b"
                              r"|\b(?:May|June|summer)\b[^.\n]{0,20}?\bstart")
_REMOTE_RE = re.compile(r"(?i)\b(?:fully |100% )?remote\b")
_NOT_REMOTE_RE = re.compile(r"(?i)\b(?:not|no|non)[- ]remote\b|\bremote work is not\b")
_SEATTLE_RE = re.compile(
    r"(?i)\b(?:Seattle|Bellevue|Redmond|Kirkland|Bothell|Renton|Issaquah|Sammamish|Lynnwood|Everett|Tukwila"
    r"|Mercer Island|SeaTac|Shoreline|Woodinville|Kenmore|Puget Sound)\b"
)
# "Must live in the Kansas City or Rolla metro area" (Quest Analytics, 2026-11-17): a residency requirement, not an
# office location; relocating for the summer doesn't meet it
_RESIDENCY_RE = re.compile(
    r"(?i)\bmust (?:currently )?(?:live|reside|be located|be based)\s+(?:in|within|near)\b[^.\n]{0,90}"
    r"|\b(?:who|that) (?:currently )?live (?:in|within|near) the\b[^.\n]{0,60}\barea\b|\blocal (?:candidates|applicants) only\b"
)
_NATIONWIDE_RE = re.compile(r"(?i)\b(?:united states|u\.s\.|usa|\bus\b|the country|north america|remote)\b")
# A location in another country ("Remote, Germany": GE Aerospace, 2026-11-17, open only to people living in Germany).
_FOREIGN_COUNTRY_RE = re.compile(
    r"(?i)\b(?:Germany|Deutschland|Canada|United Kingdom|(?<!New )England|Scotland|Wales|Ireland|France|Netherlands"
    r"|Belgium|Switzerland|Austria|Poland|Czechia|Czech Republic|Spain|Portugal|Italy|Sweden|Norway|Denmark|Finland"
    r"|Romania|Hungary|Greece|Turkey|India|China|Hong Kong|Japan|Singapore|Israel|Australia|New Zealand"
    r"|(?<!New )Mexico|Brazil|Argentina|Colombia|Chile|Costa Rica|Philippines|Malaysia|Taiwan|South Korea|Korea"
    r"|Vietnam|Indonesia|Thailand|United Arab Emirates|UAE|Saudi Arabia|Egypt|South Africa|Nigeria|Kenya)\b"
)
# A Canadian office named only by its province code ("Vancouver, BC": Asana, 2026-12-12)
_CANADA_PROVINCE_RE = re.compile(r",\s*(?:AB|BC|MB|NB|NL|NS|NT|NU|ON|PE|QC|SK|YT)\b")
_US_PLACE_RE = re.compile(
    r"(?i)\b(?:united states|u\.s\.a?\.?|usa|us|north america|the americas)\b"
    r"|(?-i:,\s*(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC"
    r"|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC)\b)"
    # the state written out, as Handshake does: "Poland, Ohio", "Mexico, Missouri" (2027-01-02)
    r"|,\s*(?:alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|illinois"
    r"|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana"
    r"|nebraska|nevada|new hampshire|new jersey|new mexico|new york|north carolina|north dakota|ohio|oklahoma|oregon"
    r"|pennsylvania|rhode island|south carolina|south dakota|tennessee|texas|utah|vermont|virginia|washington|west virginia"
    r"|wisconsin|wyoming|district of columbia)\b"
)
_LOCATION_LINE_RE = re.compile(r"(?im)^\s*(?:location|locations|office|based in)\s*:\s*(?P<loc>.+?)\s*$")
_RETURNING_RE = re.compile(
    # "ability to return to a degree program full-time after completion of the internship" (The Aerospace
    # Corporation, 2026-11-20)
    # "returning to an accredited degree-seeking academic program after the internship" (Intuitive, 2026-11-20)
    r"(?i)\breturn(?:ing)? to (?:(?:a|an|the|your|their) )?(?:[\w-]+ ){0,3}?(?:school|university|college|studies"
    r"|campus|(?:degree|academic|university) program)"
    # never the benefit "Continuing education support" (webAI's full-time role, 2026-11-23)
    r"|\bcontinu(?:e|ing) (?:your |their )?(?:studies|education|enrollment|degree)"
    # nor "our career path planning and continuing education assists employees" (USAA's full-time role, 2026-12-08)
    r"(?! (?:support|benefits?|reimbursement|assistance|assists?|helps?|stipends?|allowances?|credits?|programs?"
    r"|budget|opportunities))"
    r"|\b(?:remain|still be) enrolled\b"
    # "Project Intern: for current students who are not yet graduating" (TikTok, 2026-12-04)
    r"|\bstudents? who (?:are|is) not yet graduating\b"
    # "should not be scheduled to graduate before December of the year in which the internship takes place" (Cboe,
    # 2026-11-24): graduating after the internship's term
    r"|\bnot (?:be )?(?:scheduled |expected |planning )?to graduate (?:before|prior to)\b[^.\n]{0,60}?\b(?:internship|program)"
    # "Must have one or more course(s) remaining in a Bachelors or Graduate degree program post internship" (T-Mobile),
    # "a minimum of one quarter/semester remaining" (MongoDB)
    r"|\b(?:at least|a minimum of|one or more)\s+(?:one\s+)?(?:semesters?|quarters?|terms?|courses?|course\(s\)|classes)"
    r"(?:\s*/\s*(?:semesters?|quarters?|terms?))?\s+(?:of (?:school|study|studies)\s+)?(?:remaining|left)\b"
    # "You will have to take off an academic term for this role" (Rockwell Automation's January to August co-op,
    # 2026-11-20): a term away from school, then back
    r"|\btake (?:off|a leave from|time off from)\s+(?:an? |one )?(?:academic )?(?:term|semester|quarter)\b"
    r"|\btake (?:an? |one )(?:academic )?(?:term|semester|quarter) off\b"
    # "Enrolled as a student during the internship/cooperative period" (Menasha, 2026-12-10): still a student through
    # the internship, so the later date
    r"|\benrolled\b[^.\n]{0,30}?\bduring the (?:entire |whole )?(?:internship|co-?op|cooperative)"
    r"(?:\s*/\s*(?:internship|co-?op|cooperative))?\s+(?:period|term|program)\b"
)
_SEASON_RE = re.compile(rf"(?i)\b({_SEASONS})\s*(?:of\s+)?('?\d{{2}}|\d{{4}})\b")
_YEAR_SEASON_RE = re.compile(rf"(?i)\b(\d{{4}})\s*[(\[-]?\s*({_SEASONS})\b")  # "2027 (Summer)" (Formlabs)
# Titles only: a season and a year a few words apart ("Summer Intern 2027", "Summer Internship Program 2027").
_TITLE_SEASON_GAP_RE = re.compile(rf"(?i)\b({_SEASONS})\b(?:[\s,/&-]+[A-Za-z]+){{1,3}}[\s,(-]+(20\d\d)\b")
_DEADLINE_RE = re.compile(
    rf"(?i)(?:apply by|application deadline|deadline(?: to apply)?|applications? (?:close|closes|are due|due|will "
    rf"close)|posting (?:closes|will close|expires)|accepting applications (?:until|through))\s*(?:is|on|by|:)?\s*"
    rf"(?P<date>(?:{_MONTHS})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}|\d{{1,2}}/\d{{1,2}}/\d{{2,4}}"
    rf"|(?:{_MONTHS})\.?\s+\d{{4}})"
)
_STATED_LIMIT_RE = re.compile(
    r"(?i)submit (?:up to|a maximum of|no more than) (?P<n>\d+) applications? (?:during|in|within|per|every) "
    r"(?:any |a )?(?:rolling )?(?P<days>\d+)[- ]day"
)
# "urgent" only about hiring: GE Vernova's "the climate crisis is an urgent global priority" isn't (2026-11-24)
_URGENCY_RE = re.compile(r"(?i)\brolling basis\b|\bapply early\b|\bfill(?:ed)? quickly\b"
                         r"|\burgent(?:ly)? (?:need|hire|hiring|requirement|opening|position|role|vacancy)"
                         r"|\b(?:hiring|needed|filled|fill this role|start) urgently\b"
                         r"|\bpriority deadline\b|\blimited (?:number of )?(?:spots|openings)\b")


# A period after these doesn't end a sentence: "Due to contract requirements, U.S. Citizenship is required" (ICF).
_ABBREV_END = re.compile(r"(?i)(?:\bU\.S|\bU\.K|\be\.g|\bi\.e|\bInc|\bLtd|\bCorp|\bCo|\bJr|\bSr|\bDr|\bMr|\bMs|\bSt|\bNo|"
                         r"\bvs|\bapprox)\.$")
_OR_LINE_RE = re.compile(r"(?i)^or\b")


def _sentences(text: str) -> list[str]:
    out: list[str] = []
    for line in plain_spaces(text).splitlines():  # a pasted posting keeps its no-break spaces too
        line = line.strip().lstrip("-•*·▪◦ \t").strip()
        if not line:
            continue
        parts: list[str] = []
        for s in re.split(r"(?<=[.!?])\s+(?=[A-Z(\"'])", line):
            if parts and _ABBREV_END.search(parts[-1]):
                parts[-1] = f"{parts[-1]} {s}"
            else:
                parts.append(s)
        parts = [s.strip() for s in parts if s.strip()]
        # "Currently pursuing Bachelor's Degree in Computer Science ...," then a new line "OR currently pursuing
        # Master's Degree ..." (Microsoft, 2026-12-07): a line that opens with "or" goes on with the sentence before it
        if out and parts and _OR_LINE_RE.match(parts[0]):
            out[-1] = f"{out[-1]} {parts.pop(0)}"
        out.extend(parts)
    return out


def _quote(text: str, limit: int = 200) -> str:
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _visa_exclusions(sentences: list[str]) -> list[str]:
    """The sentences, quoted, that rule out F-1, OPT or CPT candidates: one alone, or a without-sponsorship rule and
    the list after it."""
    found = _matching(sentences, *_EXCLUSION_RES)
    found += [_quote(f"{a} {b}") for a, b in zip(sentences, sentences[1:])
              if (_SPONSORSHIP_WITHHELD_RE.search(a) and _INCLUDES_VISA_RE.search(_no_abbreviations(b)))
              or (_WITHOUT_SPONSORSHIP_RE.search(a) and _INCLUDES_H1B_LIST_RE.search(b))]
    return found


def _no_abbreviations(sentence: str) -> str:
    """The sentence with "e.g." and "i.e." written without their periods, for patterns that stop at a period."""
    return re.sub(r"(?i)\b(e)\.\s?(g)\.|\b(i)\.\s?(e)\.", lambda m: "".join(g for g in m.groups() if g), sentence)


def _matching(sentences: list[str], *patterns: re.Pattern[str]) -> list[str]:
    return [_quote(s) for s in sentences if any(p.search(s) for p in patterns)]


def _matching_unless(sentences: list[str], pattern: re.Pattern[str], *unless: re.Pattern[str]) -> list[str]:
    """The sentences `pattern` finds, quoted, leaving out any that one of `unless` finds. `unless` reads the whole
    sentence: a long one's quote is cut short, and "..., OR currently pursuing Master's Degree" sits past the cut
    (Microsoft, 2026-12-07)."""
    return [_quote(s) for s in sentences if pattern.search(s) and not any(u.search(s) for u in unless)]


def _first_month(text: str) -> Optional[tuple[int, int]]:
    """(year, month) where a month, season or year starts."""
    r = _when_range(text)
    return r[0] if r else None


def _when_range(text: str) -> Optional[tuple[tuple[int, int], tuple[int, int]]]:
    t = re.sub(r"(?i)\s+of\s+(?=\d{4}$)", " ", text.strip().rstrip(".,"))  # "May of 2028"
    my = parse_month_year(t)
    if my:
        return (my.year, my.month), (my.year, my.month)
    m = re.fullmatch(rf"(?i)({_SEASONS})\s+(\d{{4}})", t)
    if m:
        y = int(m.group(2))
        season = m.group(1).lower()
        return {
            "spring": ((y, 3), (y, 6)),
            "summer": ((y, 6), (y, 8)),
            "fall": ((y, 9), (y, 12)),
            "autumn": ((y, 9), (y, 12)),
            "winter": ((y, 12), (y + 1, 2)),
        }[season]
    m = re.fullmatch(r"\d{4}", t)
    if m:
        y = int(t)
        return (y, 1), (y, 12)
    return None


_SEASON_LIST = rf"(?:{_SEASONS})(?:\s*/\s*(?:{_SEASONS}))*\s+\d{{4}}"


# "May 2028 student pursuing a degree in Computer Science" (Dollar Tree, 2027-01-01) names the month they graduate. Its "May
# 2028 graduation required for co-op eligibility" is about a later co-op, not the internship
_DATED_STUDENT_RE = re.compile(rf"(?i)\b((?:{_MONTHS})\.?\s+(?:of\s+)?\d{{4}})\s+"
                               r"(?:students?\s+(?:pursuing|enrolled|majoring|studying)\b"
                               r"|graduation(?:\s+date)?\s+(?:is\s+)?required\b(?!\s+for\s+(?:the\s+)?co-?op\b))")


def _grad_window(sentences: list[str], today: Optional[date] = None
                 ) -> tuple[Optional[tuple[int, int]], Optional[tuple[int, int]], list[str]]:
    """Lower and upper bounds on the graduation date the posting asks for, with the sentences that say so. A window
    counted in months from now ("within the next 12-24 months") needs today."""
    lower: Optional[tuple[int, int]] = None
    upper: Optional[tuple[int, int]] = None
    evidence = []
    # "Degree completed between May 2025 and August 2026" (General Motors, 2026-11-24)
    # "Current rising junior (grad dates between Dec 2027 - May 2029)" (Boston Scientific, 2026-12-08)
    # "Completing their college degree or program between December 2026 and May 2027" (Freeman, 2026-12-23: read as
    # no window, so the run got December 2027)
    grad = re.compile(r"(?i)\bgraduat\w*|\bgrad\.?\s+dates?\b|\bclass of\b|\bdegree (?:completion|conferral)"
                      r"|\bdegrees? (?:completed|conferred|awarded|earned)\b|\b\d{4}\s+grads?\b"
                      r"|\b(?:complet|finish)\w*\s+(?:their|your|his|her|a|the)?\s*(?:college\s+|university\s+)?"
                      r"(?:degree|program|studies)\b")
    # "This internship runs full-time over the Summer (May 2027 - August 2027), with ... full-time offer upon
    # graduation" (Teleflex, 2026-12-19): an offer after graduation says nothing about when the degree ends, and the
    # internship's own dates were read as a graduation window (May 2027 instead of December 2027)
    after_graduation = re.compile(r"(?i)\b(?:upon|after|following|post-?|at)\s+(?:your\s+)?graduation\b")
    for sentence in sentences:
        if _OTHER_POSTING_RE.search(sentence):
            continue
        s = _SCHOOL_YEAR_RE.sub(" ", _ROLE_START_RE.sub(" ", sentence))
        if not grad.search(after_graduation.sub(" ", s)) and not _DATED_STUDENT_RE.search(s):
            continue
        found = False
        for m in re.finditer(rf"(?i)\b(?:between|from)\s+({_WHEN})\s+(?:and|to|through|-|–)\s+({_WHEN})"
                             rf"|({_WHEN})\s*(?:-|–|to|through)\s*({_WHEN})", s):
            a, b = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
            ra, rb = _when_range(a), _when_range(b)
            if ra and rb:
                lower = max(lower, ra[0]) if lower else ra[0]
                upper = min(upper, rb[1]) if upper else rb[1]
                found = True
        if not found:  # "Expected Masters graduation date of May 2028 or later" (ServiceNow, 2026-11-17)
            for m in re.finditer(rf"(?i)({_WHEN})\s+or\s+(later|after|beyond|earlier|before|sooner)\b", s):
                r = _when_range(m.group(1))
                if not r:
                    continue
                if m.group(2).lower() in ("later", "after", "beyond"):
                    lower = max(lower, r[0]) if lower else r[0]
                else:
                    upper = min(upper, r[1]) if upper else r[1]
                found = True
        if not found:
            # "Graduating in Summer/Fall/Winter 2027 or Spring/Summer 2028" (Atoms, 2026-11-18): seasons joined by
            # slashes, in lists joined by "or", span from the earliest season to the latest. So does a plain list:
            # "Graduation date in Fall 2027 or Spring 2028" (MongoDB, 2026-11-19) read as Fall 2027 alone before
            # "graduating Winter 2027 or Spring 2028" names no "in" (Illumio, 2026-11-23), and "Winter 2026/Spring 2027"
            # joins two dated seasons with a slash (read as Winter 2026 alone, which ruled out May 2027)
            m = re.search(rf"(?i)(?:\b(?:in|during)\s+|\bgraduat\w*\s+(?:dates?\s+)?(?:(?:of|in)\s+)?)"
                          rf"({_SEASON_LIST}(?:\s*(?:,|or|and|/)\s*{_SEASON_LIST})*)", s)
            if m and ("/" in m.group(1) or len(re.findall(rf"(?i)\b(?:{_SEASONS})\b", m.group(1))) > 1):
                spans = [r for g in re.finditer(rf"(?i)((?:{_SEASONS})(?:\s*/\s*(?:{_SEASONS}))*)\s+(\d{{4}})",
                                                m.group(1))
                         for season in re.split(r"\s*/\s*", g.group(1))
                         if (r := _when_range(f"{season} {g.group(2)}"))]
                if spans:
                    lo, hi = min(r[0] for r in spans), max(r[1] for r in spans)
                    lower = max(lower, lo) if lower else lo
                    upper = min(upper, hi) if upper else hi
                    found = True
        if not found:
            # "Solution Engineering Analyst (Dec 2026 Grads)" (Appian, 2026-12-17): a title naming the month or season
            # its hires graduate; find listed it as eligible for a May 2027 graduate
            m = re.search(rf"(?i)\b((?:{_MONTHS})\.?\s+(?:of\s+)?\d{{4}}|(?:{_SEASONS})\s+(?:of\s+)?\d{{4}})"
                          rf"\s+(?:grads?|graduates)\b", s)
            r = _when_range(m.group(1).replace(".", "")) if m else None
            if r:
                lower = max(lower, r[0]) if lower else r[0]
                upper = min(upper, r[1]) if upper else r[1]
                found = True
        if not found:
            m = _DATED_STUDENT_RE.search(s)
            r = _when_range(m.group(1).replace(".", "")) if m else None
            if r:
                lower = max(lower, r[0]) if lower else r[0]
                upper = min(upper, r[1]) if upper else r[1]
                found = True
        if not found:
            # "2028 or 2029 graduation year" (Great American, 2026-11-20): the years come before the word, so the
            # phrases below never saw them
            m = re.search(r"(?i)\b(20\d\d)((?:\s*(?:,|or|and|/|&)\s*20\d\d)*)\s+(?:graduation\s+(?:years?|dates?|class)"
                          r"|graduates|grads?|graduating class)\b", s)
            if m:
                years = [int(y) for y in re.findall(r"20\d\d", m.group(0))]
                lo, hi = (min(years), 1), (max(years), 12)
                lower = max(lower, lo) if lower else lo
                upper = min(upper, hi) if upper else hi
                found = True
        # a sentence that rules dates out names no window: "Students graduating in May/June 2027 are not eligible
        # unless they are enrolling in a post-graduate degree program" (PSEG, 2026-12-26) beside "graduating between
        # December 2027 and May 2030" was read as Dec 2027 to Jun 2027 and blocked a December 2027 graduate
        if not found and not _GRAD_EXCLUDED_RE.search(s):
            # months joined by a slash share the year after them: "an anticipated graduation date of May/ June 2028"
            # (Santander, 2026-12-21) named no date the patterns below could read, so it was built for December 2027
            m = re.search(rf"(?i)\bgraduat\w*\s+(?:(?:date|year|term)\s*)?(?:of|is|in|:|=)?\s*"
                          rf"((?:{_MONTHS})\.?(?:\s*(?:/|or|-|–)\s*(?:{_MONTHS})\.?)+)\s+(?:of\s+)?(\d{{4}})", s)
            spans = [r for name in re.split(r"(?i)\s*(?:/|\bor\b|-|–)\s*", m.group(1))
                     if (r := _when_range(f"{name.rstrip('.')} {m.group(2)}"))] if m else []
            if spans:
                lo, hi = min(r[0] for r in spans), max(r[1] for r in spans)
                lower = max(lower, lo) if lower else lo
                upper = min(upper, hi) if upper else hi
                found = True
        if not found and not _GRAD_EXCLUDED_RE.search(s):
            # one date the graduation must be: "an expected graduation date of May 2028" (LexisNexis, 2026-11-30)
            m = re.search(rf"(?i)\bgraduat\w*\s+(?:date|year|term)\s*(?:of|is|:|=)\s*({_WHEN})"
                          rf"(?!\s*(?:or|and|to|through|-|–|/|,)\s*(?:{_WHEN}|later|after|beyond|earlier|before|sooner))", s)
            r = _when_range(m.group(1)) if m else None
            if r:
                lower = max(lower, r[0]) if lower else r[0]
                upper = min(upper, r[1]) if upper else r[1]
                found = True
        if not found and today is not None:
            # "Expected graduation date within the next 12-24 months" (Intel, 2026-12-02): counted from today, so May
            # 2027 is too soon and December 2027 fits; "within the next 12 months" is only an upper bound
            m = re.search(r"(?i)\bwithin\s+(?:the\s+)?(?:next\s+)?(\d{1,2})(?:\s*(?:-|–|to)\s*(\d{1,2}))?\s+months\b", s)
            if m:
                now = (today.year, today.month)
                near, far = (int(m.group(1)), int(m.group(2))) if m.group(2) else (None, int(m.group(1)))
                if near is not None:
                    lo = _months_later(now, near)
                    lower = max(lower, lo) if lower else lo
                hi = _months_later(now, far)
                upper = min(upper, hi) if upper else hi
                found = True
        if not found:
            # Longest phrases first: "before or in June 2027" is an upper bound, not "in June 2027".
            bounds: list[tuple[Optional[tuple[int, int]], Optional[tuple[int, int]]]] = []
            # "Applicants who have graduated before September 2027 will not be considered" (Keysight, 2026-12-09) rules
            # those dates out: the graduation is September 2027 or later (read as "by August 2027", it chose May 2027)
            excluded = bool(_GRAD_EXCLUDED_RE.search(s))
            for m in re.finditer(rf"(?i)\b(before or (?:in|by|on)|on or before|by or before|no later than|prior to"
                                 rf"|on or after|no (?:earlier|sooner) than|not (?:earlier than|before)|by|before|in|during"
                                 rf"|after)\s+(?:the\s+)?"
                                 rf"(?:calendar\s+year\s+(?:of\s+)?)?({_WHEN})"  # "during the 2028 calendar year" (Riot)
                                 rf"|\bclass of\s+(\d{{4}})(?:\s*(?:or|and|,|/|-|–|to)\s*(\d{{4}}))?", s):
                if m.group(3):
                    r = _when_range(m.group(3))
                    # "Class of 2026 or 2027" spans both years (Duetti, 2026-11-17)
                    end = _when_range(m.group(4)) if m.group(4) else None
                    if r and end:
                        r = (r[0], end[1])
                    word = "in"
                else:
                    r = _when_range(m.group(2))
                    word = " ".join(m.group(1).lower().split())
                    # "in December 2026 or spring or summer 2027" (Voya, 2026-11-30) runs to the last term it lists
                    more = re.match(rf"(?i)\s*(?:,|or|and)\s+(?:(?:{_SEASONS}|{_MONTHS})\.?\s*(?:,|or|and)\s+)*"
                                    rf"((?:{_SEASONS}|{_MONTHS})\.?\s+\d{{4}})", s[m.end():])
                    last = _when_range(more.group(1).replace(".", "")) if more and word in ("in", "during") else None
                    if r and last and last[1] > r[1]:
                        r = (r[0], last[1])
                if not r:
                    continue
                m_lo: Optional[tuple[int, int]] = None
                m_hi: Optional[tuple[int, int]] = None
                if excluded:
                    if word in ("before", "prior to"):
                        bounds.append((r[0], None))
                    elif word == "after":
                        bounds.append((None, r[1]))
                    found = found or word in ("before", "prior to", "after")
                    continue
                if word in ("by", "no later than", "in", "during", "on or before", "by or before") or word.startswith(
                        "before or"):
                    m_hi = r[1]
                if word in ("before", "prior to"):
                    m_hi = _month_before(r[0])
                if word in ("in", "during", "after", "no earlier than", "no sooner than", "not earlier than",
                            "not before", "on or after"):  # "graduating no sooner than September 2027" (Micron)
                    m_lo = r[0] if word != "after" else _month_after(r[1])
                bounds.append((m_lo, m_hi))
                found = True
            if bounds:
                low = max((a for a, _ in bounds if a), default=None)
                high = min((b for _, b in bounds if b), default=None)
                if low and high and low > high:
                    # dates one sentence gives that can't all hold are choices: "a rising senior (will graduate in
                    # 2028) or a recent graduate (graduated in 2027)" (Smartsheet, 2026-12-07) read as Jan 2028 to
                    # Dec 2027 and blocked a 2027 graduate
                    low = min(a for a, _ in bounds if a) if all(a for a, _ in bounds) else None
                    high = max(b for _, b in bounds if b) if all(b for _, b in bounds) else None
                if low:
                    lower = max(lower, low) if lower else low
                if high:
                    upper = min(upper, high) if upper else high
        if found:
            evidence.append(_quote(sentence))
    return lower, upper, evidence


def _month_before(ym: tuple[int, int]) -> tuple[int, int]:
    y, m = ym
    return (y - 1, 12) if m == 1 else (y, m - 1)


def _month_after(ym: tuple[int, int]) -> tuple[int, int]:
    y, m = ym
    return (y + 1, 1) if m == 12 else (y, m + 1)


def _months_later(ym: tuple[int, int], n: int) -> tuple[int, int]:
    y, m = divmod(ym[0] * 12 + ym[1] - 1 + n, 12)
    return y, m + 1


def _fmt(ym: tuple[int, int]) -> str:
    return f"{calendar.month_abbr[ym[1]]} {ym[0]}"


def _employment(title: str, text: str) -> Employment:
    head = f"{title}\n{text[:1500]}"
    if re.search(r"(?i)\bco-?op\b", title):  # the title decides first: SharkNinja's intern posting mentions co-ops
        return "co_op"
    if re.search(r"(?i)\bintern(?:ship)?s?\b", title):
        return "internship"
    # "2027 TriState Capital - Enterprise Data Office Summer Associate" is a bank's summer internship: it got the
    # default May 2027 graduation instead of a summer internship's December 2027 (2026-12-02)
    # so is Live Nation's "Product Management - Festiverse, College Associate", a June 2 to August 13 program that its
    # posting calls "a full-time, immersive experience" (2026-12-04)
    if re.search(r"(?i)\bsummer (?:associate|analyst)s?\b|\bcollege associates?\b", title):
        return "internship"
    if re.search(r"(?i)\bjunior\b", title):  # "Junior Full Stack Developer" is a job's level (Meyer, 2026-11-30)
        return "full_time"
    # so is "Software Engineer I" (Nike, 2026-12-03: read as an internship from "coursework, bootcamp, internship, or
    # personal projects")
    if re.search(r"(?i)\b(?:engineer|developer|analyst|scientist|programmer|specialist|administrator|consultant|"
                 r"architect|technician)\s+(?:I|1)(?![\w+#])", title):
        return "full_time"
    # the title says new grad before any "internships" in the text: Simpson Strong-Tie's "(Early Career / New
    # Graduate)" read as an internship from "coursework, internships, personal projects" (2026-12-01)
    if re.search(r"(?i)\bnew (?:college )?grad|\bearly[- ]career\b|\bentry[- ]level\b|\buniversity grad", title):
        return "full_time"
    if re.search(r"(?i)\bco-?op\b", head):
        return "co_op"
    # "intern" too: Trimble's "Software Product Manager (Summer 2027)" says "Software Product Management Intern" only in
    # its text, and got May 2027 instead of a summer internship's December 2027 (2026-12-16)
    if _names_internship(head):
        return "internship"
    if re.search(r"(?i)\bnew (?:college )?grad|\bearly[- ]career\b|\bfull[- ]time\b|\bentry[- ]level\b|\buniversity grad",
                 head):
        return "full_time"
    # a title naming a term ("Software Development - Summer 2027") is a student program: PACCAR's says "Software
    # Development Intern" only after 1,700 characters of the careers page and company blurb, and got May 2027 instead
    # of a summer internship's December 2027 (2026-12-17)
    if re.search(rf"(?i)\b(?:{_SEASON_WORDS})\b\W{{0,3}}(?:of\s+)?20\d\d\b|\b20\d\d\W{{0,3}}(?:{_SEASON_WORDS})\b", title) \
            and _names_internship(text):
        return "internship"
    return "unknown"


_SEASON_WORDS = "summer|fall|autumn|spring|winter"


def _names_internship(s: str) -> bool:
    """The posting calls this job an internship: an internship the candidate had isn't this job ("Internship or project
    experience" in Meyer's preferred list made its full-time junior role an internship, and its start date January,
    2026-11-30)."""
    for m in re.finditer(r"(?i)\bintern(?:ship)?s?\b", s):
        before, after = s[max(0, m.start() - 25):m.start()].lower(), s[m.end():m.end() + 30].lower()
        if re.search(r"(previous|prior|past|relevant|any|former)\s+$", before) or re.match(
                r"\s*(or|and|/)?\s*(\w+\s+)?(experience|exposure)\b|\s+experience\b", after):
            continue
        # one of the ways to show the skills, beside coursework or projects (Nike, 2026-12-03)
        if re.search(r"(coursework|bootcamps?|projects?|training|education),\s*(or\s+|and\s+)?$", before) or re.match(
                r"\s*,\s*(or\s+|and\s+)?(side|personal|academic|school|class)?\s*(projects?|coursework|bootcamps?)\b",
                after):
            continue
        return True
    return False


_GRADUATION_WORDS_RE = re.compile(r"(?i)\bgraduat\w*|\bclass of\b|\bdegree (?:completion|conferral)")


def _term_mention(source: str, pattern: re.Pattern[str], is_text: bool) -> Optional[re.Match[str]]:
    """The first season the posting names for the role itself: in its text, a season in a sentence about graduation
    is the graduation date ("Graduation date in Fall 2027 or Spring 2028", MongoDB, 2026-11-20), not the term."""
    for m in pattern.finditer(source):
        if not is_text:
            return m
        start = max(source.rfind("\n", 0, m.start()), source.rfind(". ", 0, m.start()))
        ends = [i for i in (source.find("\n", m.end()), source.find(". ", m.end())) if i != -1]
        if not _GRADUATION_WORDS_RE.search(source[start + 1: min(ends) if ends else len(source)]):
            return m
    return None


def _season(title: str, text: str, today: Optional[date] = None) -> tuple[Optional[str], Optional[int]]:
    found = _season_named(title, text, today)
    words = [w.lower().replace("autumn", "fall") for w in re.findall(r"(?i)\b(summer|fall|autumn|spring|winter)\b", title)]
    # a title naming two seasons keeps the one found with its year: "Spring/Summer 2027 ... Co-Op" runs January to
    # August, a summer term (AMD, 2026-11-24)
    if words and (found[0] or "") not in words:
        # the title's own season beats another the text names ("Summer Internship | Front-End Engineer" read as
        # Spring from "UI improvements planned for Winter-Spring 2027", Lifeway, 2026-11-23); its year from the
        # text's mention of that season, the program's dates, or the coming one
        season = words[0]
        m = re.search(rf"(?i)\b{season}\s+'?(\d{{4}}|\d{{2}})\b", text)
        if m:
            raw = m.group(1)
            return season, int(raw) + 2000 if len(raw) == 2 else int(raw)
        if season == "summer":
            for r in _MONTH_RANGE_RE.finditer(text[:_DATES_SPAN]):
                if _month_number(r.group(1)) in (5, 6) and _month_number(r.group(3)) in (7, 8, 9):
                    return season, int(r.group(4))
        if today is not None:
            return season, today.year + 1 if today.month >= 8 else today.year
        return season, None
    return found


# how far into a posting its program dates are read: Foot Locker's "Program duration: June 7 - August 13, 2027" sits
# 4,654 characters in, after the role and qualifications (2026-12-14)
_DATES_SPAN = 8000


def _without_stale_seasons(source: str, today: Optional[date]) -> str:
    """The text with seasons of past years blanked: a leftover "Internships are available for Summer 2022" in Foot
    Locker's 2027 posting made the term Summer 2022 (2026-12-14)."""
    if today is None:
        return source

    def year_of(raw: str) -> int:
        raw = raw.lstrip("'")
        return int(raw) + 2000 if len(raw) == 2 else int(raw)
    source = _SEASON_RE.sub(lambda m: " " * len(m.group(0)) if year_of(m.group(2)) < today.year else m.group(0), source)
    return _YEAR_SEASON_RE.sub(lambda m: " " * len(m.group(0)) if int(m.group(1)) < today.year else m.group(0), source)


def _season_named(title: str, text: str, today: Optional[date] = None) -> tuple[Optional[str], Optional[int]]:
    for is_text, source in ((False, title), (True, _without_stale_seasons(text[:1500], today))):
        m = _term_mention(source, _SEASON_RE, is_text)
        if m:
            raw = m.group(2).lstrip("'")
            year = int(raw) + 2000 if len(raw) == 2 else int(raw)
            season = m.group(1).lower().replace("autumn", "fall")
            return season, year
        m = _term_mention(source, _YEAR_SEASON_RE, is_text)
        if m:
            return m.group(2).lower().replace("autumn", "fall"), int(m.group(1))
    m = _TITLE_SEASON_GAP_RE.search(title)
    if m:  # "Machine Learning Engineer - Summer Intern 2027" (Kensho)
        return m.group(1).lower().replace("autumn", "fall"), int(m.group(2))
    # "June 7th, 2027 through August 13th, 2027" names no season, but it's a summer (Constellation, 2026-11-18)
    for m in _MONTH_RANGE_RE.finditer(text[:_DATES_SPAN]):
        start, end = _month_number(m.group(1)), _month_number(m.group(3))
        if start in (5, 6) and end in (7, 8, 9):
            return "summer", int(m.group(4))
    # the year before the dates, in one sentence about the internship: "Our 2027 12-week intern program starts on May
    # 24th and goes through August 13th" (Akamai, 2026-12-15: read as no season, so May 2027 instead of December)
    for s in re.finditer(r"[^.\n]+", text[:_DATES_SPAN]):
        year = re.search(r"\b(20\d\d)\b", s.group(0))
        if year and re.search(r"(?i)\bintern", s.group(0)) and re.search(
                r"(?i)\b(?:may|june)\b(?:\s+\d{1,2}(?:st|nd|rd|th)?)?[^.\n]{0,40}?\b(?:to|through|thru|until)\s+"
                r"(?:july|august|september)\b", s.group(0)):
            return "summer", int(year.group(1))
    # a start named only by its date: "12 week internship program beginning on May 24th 2027 or June 21st 2027"
    # (Illumio), "sessions starting with the following dates: 6/2/2027 or 6/14/2027" (ASML), 2026-11-23; or by its
    # month alone: "a full-time, on-site internship starting in May 2027" (Veolia, 2026-12-04)
    # "Must be able to start internship on May 17th or 24th, 2027" (Boston Scientific, 2026-12-08)
    # "Available to work up to 40 hours per week starting 6/07/27" has a two-digit year (Sallie Mae, 2026-12-09)
    m = re.search(r"(?i)\b(?:begin\w*|start\w*|commenc\w*)\b[^.\n]{0,60}?\b(?:(?:may|june)(?:\s+\d{1,2}(?:st|nd|rd|th)?"
                  r"(?:\s*(?:or|and|,|/)\s*\d{1,2}(?:st|nd|rd|th)?)*,?)?(?:\s+of)?\s+(20\d\d)|0?[56]/\d{1,2}/(20\d\d|\d\d)\b)",
                  text[:6000])
    if m and re.search(r"(?i)\bintern", f"{title} {text[:6000]}"):
        year = int(m.group(1) or m.group(2))
        return "summer", year + 2000 if year < 100 else year
    # "The duration of the internship will be around 12 weeks from April/May/June 2027" (ZOLL, 2026-12-18: read as no
    # season, so May 2027 instead of December): a summer-length internship that starts in the spring or early summer
    m = re.search(r"(?i)\b(?:[89]|1[0-4])[- ]weeks?\b[^.\n]{0,40}?\b(?:from|starting|beginning)\s+(?:in\s+)?"
                  r"(?:april|may|june)(?:\s*(?:/|,|or|and)\s*(?:april|may|june))*,?\s+(20\d\d)\b", text[:6000])
    if m and re.search(r"(?i)\bintern", f"{title} {text[:6000]}"):
        return "summer", int(m.group(1))
    # "Our internship program runs from June to August" names no year: the coming summer (Cboe, 2026-11-24); so does
    # "over an 11 week period (end of May through August)" (First Financial Bank, 2026-12-04)
    edge = r"(?:(?:the\s+)?(?:end|middle|beginning|start)\s+of\s+|(?:early|mid|late)[- ])"
    if today is not None and re.search(r"(?i)\bintern", f"{title} {text[:6000]}") and re.search(
            rf"(?i)(?:\b(?:from|between)\s+(?:{edge})?|\b{edge})(?:may|june)\b(?:\s+\d{{1,2}}(?:st|nd|rd|th)?)?\s*"
            rf"(?:to|through|until|and|-)\s*{edge}?(?:july|august|september)\b"
            rf"(?!\s*\d{{1,2}}(?:st|nd|rd|th)?,?\s*20\d\d)", text[:6000]):
        return "summer", today.year + 1 if today.month >= 8 else today.year
    # an internship that names its months alone: "35 hours per week, June through August" (ASTM, 2027-01-01: read as no
    # season, so May 2027 instead of December)
    if today is not None and re.search(r"(?i)\bintern", title) and re.search(
            r"(?i)\b(?:may|june?)\b(?:\s+\d{1,2}(?:st|nd|rd|th)?)?\s*(?:to|through|thru|until|-|\u2013)\s*"
            r"(?:(?:early|mid|late)[- ]|(?:the )?(?:end|middle) of )?(?:july?|aug(?:ust)?|sept?(?:ember)?)\b"
            r"(?!\s*\d{1,2}(?:st|nd|rd|th)?,?\s*20\d\d)", text[:6000]):
        return "summer", today.year + 1 if today.month >= 8 else today.year
    # a table of start dates with no year: "Start Date | End Date 12 Weeks ... 10-May, 24-May, 7-Jun, 21-Jun"
    # (TerraPower, 2026-12-04)
    if today is not None and re.search(r"(?i)\bintern", f"{title} {text[:6000]}") and re.search(
            r"(?is)\bstart(?:ing)? dates?\b.{0,300}?\b\d{1,2}[- ](?:may|june?)\b(?![- ]?\d)", text[:8000]):
        return "summer", today.year + 1 if today.month >= 8 else today.year
    # "an end of summer presentation" (ASML): the coming summer; from August on, next year's. A co-op whose posting
    # calls it a summer internship is one too: "Join our team ... as a Summer Intern" (Draper's "Process Automation
    # Co-Op", 2026-11-20)
    if today is not None and ((re.search(r"(?i)\bintern", title) and re.search(r"(?i)\bsummer\b", text))
                              or re.search(r"(?i)\bsummer intern(ship)?s?\b", text[:1500])):
        return "summer", today.year + 1 if today.month >= 8 else today.year
    return None, None


def _term_start(season: str, year: int) -> tuple[int, int]:
    return {"spring": (year, 1), "summer": (year, 5), "fall": (year, 8), "winter": (year, 1)}[season]


def _term_end(season: Optional[str], year: Optional[int]) -> Optional[tuple[int, int]]:
    if not season or not year:
        return None
    return {"spring": (year, 5), "summer": (year, 8), "fall": (year, 12), "winter": (year, 3)}[season]


def _parse_deadline(text: str) -> Optional[date]:
    t = re.sub(r"(\d)(st|nd|rd|th)", r"\1", text.replace(",", " ")).replace(".", "")
    t = " ".join(t.split())
    for fmt in ("%B %d %Y", "%b %d %Y", "%m/%d/%Y", "%m/%d/%y", "%B %Y", "%b %Y"):
        try:
            return datetime.strptime(t.replace("Sept ", "Sep "), fmt).date()
        except ValueError:
            continue
    return None


# --------------------------------------------------------------------------- companies and caps


def cap_for(company: str, caps: CapsFile) -> Optional[Cap]:
    return next((c for c in caps.caps if any(contains_word(company, f) for f in [c.company, *c.match])), None)


def window_start(today: date, cap: Cap) -> date:
    if cap.window_days:
        return today - timedelta(days=cap.window_days)
    months = cap.window_months or 0
    y, m = today.year, today.month - months
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, min(today.day, calendar.monthrange(y, m)[1]))


def _window_text(cap: Cap) -> str:
    return f"{cap.window_days} days" if cap.window_days else f"{cap.window_months} months"


def load_applications(db_path: Path) -> list[CompanyApplication]:
    """Every application row (read-only). An absent database means no applications yet."""
    if not db_path.is_file():
        return []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id, company, role_title, status, COALESCE(date_applied, substr(created_at, 1, 10)) AS date_applied, "
            "keyword_match_pct, job_url, job_id, ats, run_id, notion_page_id, location FROM applications"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    return [CompanyApplication(**dict(r)) for r in rows]


# --------------------------------------------------------------------------- the check


def check_eligibility(
    job: Job,
    cfg: Config,
    *,
    caps: CapsFile,
    applications: list[CompanyApplication],
    profile: Optional[Profile] = None,
    keywords: Optional[Keywords] = None,
    today: Optional[date] = None,
) -> Eligibility:
    today = today or date.today()
    text = job.description_text
    sentences = _sentences(f"{job.role_title}\n{text}")
    flags: list[Flag] = []

    def flag(fid: str, level: FlagLevel, message: str, evidence: Optional[list[str]] = None) -> None:
        flags.append(Flag(id=fid, level=level, message=message, evidence=evidence or []))

    # 0. Duplicates (spec 9 step 1): by job id or link; a title alone never counts.
    posting_location = job.location or (m.group("loc").strip() if (m := _LOCATION_LINE_RE.search(text)) else None)
    duplicates = find_duplicates(job.url, job.company, job.role_title, applications, posting_location, text)
    for kind, level, fid, lead in (
        ("exact", "blocker", "duplicate", "You already applied to this posting"),
        ("exact", "note", "already_tracked", "This posting is already in your tracker"),
        ("possible", "note", "possible_duplicate", "Possibly already in your tracker"),
    ):
        sent = fid != "already_tracked"
        hits = [d for d in duplicates if d.kind == kind and
                (fid == "possible_duplicate" or (d.application.status not in IN_PROGRESS + ("skipped", "failed")) == sent)]
        if hits:
            shown = "; ".join(f"#{d.application.id} {d.application.company}, {d.application.role_title} "
                              f"({d.application.status}{', ' + d.application.date_applied if d.application.date_applied else ''}"
                              f", {d.reason})" for d in hits[:3])
            more = f" and {len(hits) - 3} more" if len(hits) > 3 else ""
            flag(fid, level, f"{lead}: {shown}{more}.")

    # 1. Work authorization.
    excluded = _visa_exclusions(sentences)
    # the form's own questions can carry the rule the description leaves out: GreenLancer's work authorization questions
    # said "You are likely NOT eligible for this position if you currently hold one of the following work
    # authorizations: F-1 Visa (OPT/STEM OPT), OPT EAD, ..." (2026-12-17), and helper filled them by its usual rules.
    # Each question is read alone, so two questions side by side never make one rule.
    in_form: list[str] = []
    for q in job.questions or []:
        in_form += [x for x in _visa_exclusions(_sentences(q.label or "")) if x not in excluded + in_form]
    if excluded or in_form:
        flag("visa_excluded", "blocker", "The posting names F-1, OPT or CPT candidates as ineligible." if excluded else
             "The application form's own questions name F-1, OPT or CPT candidates as ineligible.", excluded + in_form)
    else:
        positive = _matching(sentences, _VISA_POSITIVE_RE)
        positive += [q for q in _matching_unless(sentences, _VISA_SUPPORT_RE, _NEGATED_RE) if q not in positive]
        positive += [q for q in _matching(sentences, _VISA_INCLUDED_RE) if q not in positive]
        if positive:
            flag("visa_welcome", "note", "The posting welcomes CPT/OPT or international students.", positive)
        no_sponsor = _matching(sentences, _NO_SPONSOR_RE)
        if no_sponsor:
            flag("no_sponsorship", "warning", "It won't sponsor visas. CPT/OPT isn't sponsorship, so the resume still "
                 "gets built; confirm with recruiting that CPT/OPT is fine. Your sponsorship answer stays No, unless "
                 "a form's question counts CPT/OPT as sponsorship.", no_sponsor)
        unclear = [s for s in _matching([x for x in sentences if not _medical_cpt(x)], _CPT_OPT_RE) if s not in positive]
        if unclear:
            flag("cpt_opt_mentioned", "warning", "It mentions CPT/OPT without saying clearly whether they count. Read "
                 "the wording; the form's sponsorship question may pause the run.", unclear)
    is_citizen = bool(profile and (profile.tier2.us_citizen_or_permanent_resident.value or "").lower() == "yes")
    # "Must be a U.S. Person due to required access to U.S. export-controlled information" (Anduril, 2026-11-16):
    # a U.S. person is a citizen, permanent resident, refugee or asylee, which a visa holder isn't
    us_person = _matching(sentences, _US_PERSON_RE)
    us_person += [q.label for q in job.questions or [] if _FORM_US_PERSON_RE.search(q.label or "")
                  and q.label not in us_person]
    if us_person and not is_citizen:
        flag("us_person_required", "blocker", "It requires U.S. person status (citizen, permanent resident, refugee "
             "or asylee), which your profile says you don't have.", us_person)
    permanent = _matching(sentences, _PERMANENT_AUTH_RE)
    if permanent and not is_citizen:
        # Vatsal, 2026-11-17: "apply anyways ... remember this for future postings": a note, never a skip
        flag("permanent_auth_required", "note", "It asks for indefinite U.S. work authorization; you apply anyway "
             "(forms that ask directly still get your current answer).", permanent)
    export = [s for s in _matching(sentences, _EXPORT_RE) if s not in us_person or is_citizen]
    if export:
        flag("export_control", "warning", "Export control: the role may require government authorization.", export)
    # a form question that states the rule, never one that asks his status: "This position requires an Active or the
    # eligibility to obtain a U.S. DoW Secret Security Clearance (U.S. Citizenship Required)." was only on Shield AI's
    # Ashby form (2026-12-22), so the posting was built
    stated = [q.label for q in job.questions or [] if q.label and _STATES_RULE_RE.search(q.label)]
    citizen = _matching(sentences, _CITIZEN_RE) + [x for x in stated if _CITIZEN_RE.search(x)]
    if citizen and not is_citizen:
        flag("citizenship_required", "blocker", "It requires U.S. citizenship, which your profile says you don't have.",
             citizen)
    trust = _matching(sentences, _PUBLIC_TRUST_RE)
    if trust and not is_citizen:
        flag("public_trust", "blocker", "It requires a Public Trust clearance, which needs at least 3 years of U.S. "
             "residency.", trust[:2])
    lived = _matching(sentences, _US_YEARS_RE)
    if lived and not trust and not is_citizen:
        flag("us_residency", "blocker", "It requires 3 or more years of living in the U.S., which you don't have yet.",
             lived[:2])
    clearance = _matching(sentences, _CLEARANCE_RE) + [x for x in stated if _CLEARANCE_RE.search(x)]
    has_clearance = bool(profile and (profile.tier2.security_clearance.value or "").lower() not in ("", "no", "none"))
    if clearance and not has_clearance:
        flag("clearance_required", "blocker", "It requires a security clearance; you have none, and getting one needs "
             "U.S. citizenship.", clearance)

    # 2. Degree level.
    undergrad = _matching_unless(sentences, _UNDERGRAD_RE, _GRAD_LEVEL_RE, _OR_HIGHER_RE)
    if undergrad:
        # a note, not a warning, so auto-submit still sends it (Vatsal, 2026-11-25: he sent all six Bandwidth
        # internships that ask for a Bachelor's in progress)
        flag("undergrad_only", "note", "It asks for undergraduates; you apply anyway as an MS student (you may be "
             "screened out).", undergrad)
    # "We are seeking a PhD research intern ... Currently pursuing a PhD in ..." (ASML, 2026-11-16)
    phd_only = _matching_unless([job.role_title, *sentences], _PHD_ONLY_RE, _PHD_UNLESS_RE)
    if phd_only and not any(_MASTERS_RE.search(s) for s in sentences if _DEGREE_ASK_RE.search(s) and not _PAY_RE.search(s)):
        flag("phd_only", "blocker", "It's for PhD students; you're in a master's program.", phd_only[:2])
    no_advanced = _matching(sentences, _NO_ADVANCED_DEGREE_RE)
    if no_advanced:
        flag("no_advanced_degree", "blocker", "It excludes candidates with an advanced degree; you'll hold an MS in "
             "Computer Science.", no_advanced[:2])
    research = _matching(sentences, _RESEARCH_ROLE_RE)
    if research:
        flag("research_role", "blocker", "It's a research position by its own description; you don't apply to research "
             "roles.", research[:2])
    grad_ok = _matching(sentences, re.compile(_GRAD_LEVEL_RE.pattern + r"[^.\n]{0,60}?\b(?:students?|candidates?|"
                                              r"degree|program|rate|/hr|per hour)\b", re.I))
    if grad_ok and not undergrad:
        flag("grad_students_considered", "note", "Graduate students are considered.", grad_ok[:2])

    # 3. Timing.
    employment = _employment(job.role_title, text)
    season, season_year = _season(job.role_title, text, today)
    # Vatsal, 2026-11-16: free from January 2027 and open to co-ops, so Spring 2027 roles and co-ops without a
    # named term are fine anywhere; fall terms still clash with classes (back at school after the summer). A Winter
    # 2027 term runs January to March 2027 (`_term_end`), inside that free time too (Atoms, Cloudflare, 2026-11-18)
    free = parse_month_year(cfg.free_from)
    term_free = bool(free and season in ("spring", "winter") and season_year == free.year)
    in_semester = not term_free and season in ("fall", "spring", "winter") and employment in ("co_op", "internship")
    if in_semester and season == "fall" and _SIX_MONTHS_RE.search(text) and _SUMMER_START_RE.search(text):
        in_semester = False
        flag("summer_through_fall", "note", "It runs 6 months from the summer into the fall; fine (you said so on "
             "2026-12-02).", _matching(sentences, _SUMMER_START_RE)[:1])
    if in_semester:
        term = f"{season.title()} {season_year}" if season and season_year else "This co-op"
        extra = []
        if _FULL_TIME_HOURS_RE.search(text):
            extra.append("it asks for full-time hours")
        if _ONSITE_RE.search(text):
            extra.append("it is on site or hybrid")
        detail = f" ({'; '.join(extra)})" if extra else ""
        flag("semester_timing", "warning", f"{term} runs during your Seattle classes{detail}. CPT hours are limited in "
             "the semester: ask how many hours a week it needs.")
    immediate = _matching(sentences, _IMMEDIATE_RE)
    target = parse_month_year(cfg.immediate_start_target)
    if immediate and employment == "internship":  # Vatsal, 2026-11-15: internships can start now (free from January)
        flag("immediate_start", "note", "It wants an immediate start; fine for an internship (you can start now).",
             immediate)
    elif immediate and target and (today.year, today.month) < (target.year, target.month):
        flag("immediate_start", "warning", f"It wants an immediate start; your target for immediate-start roles is "
             f"{cfg.immediate_start_target}.", immediate)

    # 4. Graduation window. An internship term the title dates after his last possible graduation is for students
    # still in school then: "Summer Internship Program 2028" asks to graduate within a year after it (Barclays,
    # 2026-11-24)
    t_season, t_year = _season_named(job.role_title, "", None)
    latest = max(((my.year, my.month) for d in (cfg.default_grad_date, cfg.alt_grad_date)
                  if (my := parse_month_year(d))), default=None)
    if (employment in ("internship", "co_op") and t_season and t_year and latest
            and _term_start(t_season, t_year) > latest):
        kind = "co-op" if employment == "co_op" else "internship"
        flag("term_after_graduation", "blocker", f"It's a {t_season.title()} {t_year} {kind}, after you graduate "
             f"({cfg.alt_grad_date} at the latest).", [_quote(job.role_title)])
    # a title naming its months has a term: State Street's "Software Engineering Intern - Full-time Internship (Jan -
    # June 2027)" got December 2027 from the no-term rule below, beside May 2027 on its six earlier ones (2026-12-18)
    months_named = re.search(rf"(?i)\b(?:{_MONTHS})\b", job.role_title)
    title_year = int(m.group(1)) if not months_named and (m := re.search(r"\b(20\d\d)\b", job.role_title)) else None
    grad_date, grad_reason, grad_flags = _choose_grad_date(cfg, sentences, employment, season, season_year, today,
                                                           title_year=title_year)
    flags.extend(grad_flags)

    # 5. Location.
    residency = _matching_unless(sentences, _RESIDENCY_RE, _NATIONWIDE_RE, _SEATTLE_RE)
    if residency:  # Vatsal, 2026-11-17: he can relocate, so this is a note, never a reason to skip
        flag("residency", "note", "It requires living in a particular area; fine, you can relocate there.",
             residency[:2])
    location = job.location
    if not location:
        m = _LOCATION_LINE_RE.search(text)
        location = m.group("loc").strip() if m else None
    remote = bool(location and _REMOTE_RE.search(location)) or (
        bool(_REMOTE_RE.search(text)) and not _NOT_REMOTE_RE.search(text) and not _ONSITE_RE.search(text))
    abroad = location and _FOREIGN_COUNTRY_RE.search(location)
    country = abroad.group(0) if abroad else ("Canada" if location and _CANADA_PROVINCE_RE.search(location) else None)
    if country and not _US_PLACE_RE.search(location):
        flag("outside_us", "blocker", f"It's based in {country}, outside the U.S.", [_quote(location)])
    elif location and not remote and not _SEATTLE_RE.search(location):
        place = re.sub(r"\s*\([^)]*\)", "", location).strip() or location
        if in_semester:  # Vatsal, 2026-11-17: he can relocate, so a far-away office never skips a posting
            flag("far_office", "note", f"Based in {place} during the semester; fine, you can relocate.",
                 [_quote(location)])
        elif employment == "internship" and season == "summer":
            flag("relocation", "note", f"Based in {place}; relocating for the summer is fine (you said yes to "
                 "relocation).")
        elif term_free or employment == "co_op":
            flag("relocation", "note", f"Based in {place}; fine, you're free from {cfg.free_from} and open to "
                 "co-ops (you said yes to relocation).")

    # 6. Deadlines and urgency.
    for m in _DEADLINE_RE.finditer(text):
        when = _parse_deadline(m.group("date"))
        if when and when < today:
            flag("deadline_passed", "warning", f"The deadline was {m.group('date')}.", [_quote(m.group(0))])
        else:
            flag("deadline", "note", f"Deadline: {m.group('date')}.", [_quote(m.group(0))])
        break
    urgency = _matching(sentences, _URGENCY_RE)
    if urgency:
        flag("urgency", "note", "Apply soon: the posting signals rolling or limited review.", urgency[:1])

    # 7b. A limit the posting states itself ("submit up to 5 applications during any rolling 30-day period").
    stated = _STATED_LIMIT_RE.search(text)
    if stated:
        limit, days = int(stated.group("n")), int(stated.group("days"))
        since = (today - timedelta(days=days)).isoformat()
        recent = [a for a in applications if same_company(a.company, job.company) and a.date_applied
                  and a.date_applied[:10] >= since and a.status not in IN_PROGRESS + ("skipped", "failed")]
        level: FlagLevel = "warning" if len(recent) + 1 > limit else "note"
        flag("posting_limit", level, f"The posting allows {limit} applications per {days} days; you have {len(recent)} "
             f"at {job.company} since {since}." + (" Its site may refuse this one; building anyway." if level == "warning"
                                                    else ""), [_quote(stated.group(0))])

    # 7. Company caps (8.3) and earlier applications.
    coverage = None
    if keywords and keywords.tech:
        known = sum(1 for t in keywords.tech if t.status != "not_in_master")
        coverage = round(100 * known / len(keywords.tech), 1)
    company_rows = [a for a in applications if same_company(a.company, job.company)]
    flags.extend(_cap_flags(job.company, caps, company_rows, today, job.role_title))
    if company_rows:
        ranked = sorted(company_rows, key=lambda a: -(a.keyword_match_pct or -1))
        parts = [f"{a.role_title} ({a.status}{', ' + a.date_applied if a.date_applied else ''}"
                 f"{', ' + format(a.keyword_match_pct, 'g') + '% keyword match' if a.keyword_match_pct is not None else ''})"
                 for a in ranked]
        here = f"this posting (about {coverage:g}% of its technologies are in your master list)" if coverage is not None \
            else "this posting"
        flag("company_applications", "note", f"{len(company_rows)} earlier application(s) at {job.company}. Strongest "
             f"fits first: {'; '.join(parts)}. Compare with {here}.")

    return Eligibility(
        recommendation="skip_and_ask" if any(f.level == "blocker" for f in flags) else "build",
        flags=flags,
        grad_date=grad_date,
        grad_date_reason=grad_reason,
        employment=employment,
        season=season,
        season_year=season_year,
        location=location,
        keyword_coverage_pct=coverage,
        company_applications=company_rows,
        duplicates=duplicates,
    )


def _choose_grad_date(cfg: Config, sentences: list[str], employment: Employment, season: Optional[str],
                      season_year: Optional[int], today: Optional[date] = None,
                      title_year: Optional[int] = None) -> tuple[str, str, list[Flag]]:
    """Spec 8 item 4: May 2027 by default; December 2027 when the posting's window or a returning-to-school rule
    needs it; May 2027 when a full-time start date needs it."""
    default, alt = cfg.default_grad_date, cfg.alt_grad_date
    options = {d: parse_month_year(d) for d in (default, alt)}
    allowed = [d for d, my in options.items() if my is not None]
    reasons: list[str] = []
    flags: list[Flag] = []

    lower, upper, evidence = _grad_window(sentences, today)
    if lower and upper and lower > upper:
        # sentences whose dates can't all hold say nothing helper can read, so they never rule him out: four postings
        # were skipped over "graduation between Jan 2028 to Dec 2027" and the like (2027-01-01)
        flags.append(Flag(id="grad_window_unclear", level="warning", message="Its graduation dates contradict each other "
                          f"as helper reads them ({_fmt(lower)} to {_fmt(upper)}); check them in the posting.",
                          evidence=evidence))
        lower = upper = None
    if lower or upper:
        fits = [d for d in allowed if (not lower or (options[d].year, options[d].month) >= lower)  # type: ignore[union-attr]
                and (not upper or (options[d].year, options[d].month) <= upper)]  # type: ignore[union-attr]
        window = f"{_fmt(lower) if lower else 'any time'} to {_fmt(upper) if upper else 'any time'}"
        if not fits:
            flags.append(Flag(id="grad_window", level="blocker", message=f"It wants graduation between {window}; yours "
                              f"is {default} or {alt}.", evidence=evidence))
            return default, f"no fit for the posting's window ({window})", flags
        allowed = fits
        reasons.append(f"the posting's graduation window ({window})")

    # a full-time role starts after graduation, so a returning-to-school line there is never about him
    returning = _matching(sentences, _RETURNING_RE) if employment != "full_time" else []
    if returning:
        end = _term_end(season, season_year)
        if end is None:
            keep = [d for d in allowed if d == alt] or allowed
            reasons.append("the posting requires returning to school; the internship term is unclear, so the later date")
        else:
            keep = [d for d in allowed if (options[d].year, options[d].month) > end]  # type: ignore[union-attr]
            reasons.append(f"the posting requires returning to school after {season.title()} {season_year}")  # type: ignore[union-attr]
        if not keep:
            flags.append(Flag(id="grad_window", level="blocker", message="It requires returning to school after the "
                              f"internship, and neither {default} nor {alt} leaves a term after it.", evidence=returning))
            return default, "no fit for the returning-to-school rule", flags
        allowed = keep

    if employment == "full_time" and default in allowed:
        reasons.append("full-time start")
    chosen = default if default in allowed else allowed[0]
    alt_year = options[alt].year if options.get(alt) else None
    if employment in ("internship", "co_op") and season == "summer" and alt in allowed \
            and season_year in (None, alt_year) and chosen != alt:
        # Vatsal, 2026-11-15: always December 2027 for Summer 2027 internships (back at school after the summer),
        # unless the posting's window rules it out; a summer co-op is the same summer term
        chosen = alt
        reasons.append("a Summer 2027 internship: back at school after the summer")
    elif employment == "internship" and season is None and title_year == alt_year and alt in allowed \
            and chosen != alt:
        # "[2027] Analytics Data Product Intern" names its year and no term (Roblox, 2026-12-17: May 2027, so it
        # read as graduating before a summer internship); only December 2027 keeps him a student through 2027
        chosen = alt
        reasons.append("a 2027 internship with no term named: December 2027 keeps you a student through it")
    reason = "default" if not reasons else "; ".join(reasons)
    flags.append(Flag(id="grad_date", level="note", message=f"Graduation date: {chosen} ({reason})."))
    return chosen, reason, flags


def _cap_flags(company: str, caps: CapsFile, rows: list[CompanyApplication], today: date,
               title: str = "") -> list[Flag]:
    flags: list[Flag] = []
    for note in caps.notes:
        if contains_word(company, note.company):
            flags.append(Flag(id="cap_note", level="note", message=f"{note.company}: {note.note}."))
    cap = cap_for(company, caps)
    if cap is None:
        return flags

    def exempt(role: str) -> Optional[str]:
        return next((p for p in cap.exempt_titles if contains_word(role or "", p)), None)

    # TikTok's project intern roles are outside its 2-per-program limit, yet both of the Dec 11 runs (a project intern
    # and a program intern) were warned "application 2 of the 2" and each counted the other as pending
    if (why := exempt(title)) is not None:
        flags.append(Flag(id="cap_exempt", level="note", message=f"{cap.company}'s limit of {cap.max_applications} "
                          f"leaves out {why} roles, so this one doesn't count toward it."))
        return flags
    rows = [r for r in rows if exempt(r.role_title) is None]
    start = window_start(today, cap).isoformat()
    in_window = [r for r in rows if r.date_applied and r.date_applied[:10] >= start]
    submitted = [r for r in in_window if r.status not in IN_PROGRESS + ("skipped", "failed")]
    pending = [r for r in in_window if r.status in IN_PROGRESS]
    window = _window_text(cap)
    kind = "allows" if cap.enforced else "recommends at most"
    if len(submitted) >= cap.max_applications:
        consequence = ("Their site may refuse this one; building and applying anyway." if cap.enforced
                       else "It's a recommendation, so building and applying anyway.")
        flags.append(Flag(id="cap_reached", level="warning", message=f"{cap.company} {kind} {cap.max_applications} "
                          f"application(s) per {window}, and you have {len(submitted)} since {start}. {consequence}"))
    elif len(submitted) + 1 >= cap.max_applications:
        flags.append(Flag(id="cap_near", level="warning", message=f"This would be application {len(submitted) + 1} of "
                          f"the {cap.max_applications} {cap.company} {kind.replace('at most', '').strip()} per "
                          f"{window}."))
    if cap.note:
        flags.append(Flag(id="cap_note", level="note", message=f"{cap.company}: {' '.join(cap.note.split())}"))
    if pending:
        flags.append(Flag(id="cap_pending", level="note", message=f"{len(pending)} more {cap.company} application(s) "
                          f"in progress, not counted yet."))
    return flags


def format_eligibility(e: Eligibility) -> str:
    head = "build" if e.recommendation == "build" else "recommend skipping; ask Vatsal"
    lines = [f"Eligibility (spec 8): {head}"]
    order = {"blocker": 0, "warning": 1, "note": 2}
    for f in sorted(e.flags, key=lambda f: order[f.level]):
        lines.append(f"  [{f.level}] {f.message}")
        for quote in f.evidence[:2]:
            lines.append(f'      "{quote}"')
    return "\n".join(lines)

