"""Eligibility (spec 8) and company caps (8.3)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Optional

import pytest
import yaml

from helper.dates import parse_month_year
from helper.eligibility import (
    CompanyApplication,
    Eligibility,
    check_eligibility,
    find_duplicates,
    format_eligibility,
    load_applications,
    same_company,
    window_start,
)
from helper.models import Cap, CapsFile, Config, Job, Profile
from helper.tracker.db import connect, init_db, now_iso

REPO = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
CFG = Config()
CAPS = CapsFile.model_validate(yaml.safe_load((REPO / "data" / "caps.yaml").read_text(encoding="utf-8")))
PROFILE = Profile.model_validate(yaml.safe_load((FIXTURES / "profile_sample.yaml").read_text(encoding="utf-8")))
TODAY = date(2026, 11, 14)
SUMMER = "Software Engineer Intern (Summer 2027)"


def check(text: str, title: str = SUMMER, company: str = "Acme", location: Optional[str] = None,
          apps: Optional[list[CompanyApplication]] = None, profile: Profile = PROFILE, today: date = TODAY) -> Eligibility:
    job = Job(company=company, role_title=title, location=location, description_text=text, source="jd_file",
              fetched_at="2026-11-14")
    return check_eligibility(job, CFG, caps=CAPS, applications=apps or [], profile=profile, today=today)


def levels(e: Eligibility) -> dict[str, str]:
    return {f.id: f.level for f in e.flags}


# --------------------------------------------------------------------------- 1. work authorization


@pytest.mark.parametrize("text", [
    "F-1 and OPT candidates are not eligible for this position.",
    "We are unable to sponsor or take over sponsorship of an employment visa, including F-1 OPT.",
    "This role is not open to candidates on CPT/OPT.",
    "No CPT or OPT.",
    # HP, 2026-11-18
    "HP, Inc. will not provide any assistance or sign documentation in support of immigration sponsorship including "
    "Curricular Practical Training (CPT) or Optional Practical Training (OPT).",
    # Cigna, 2026-11-20
    "Therefore, this position is open only to individuals who are eligible for employment in the United States and who "
    "do not now, or in the future, require visa sponsorship including, but not limited to, H-1B, CPT/OPT/STEM.",
    "Candidates must be able to work without sponsorship, including CPT or OPT.",
    # Cigna's Business Analytics Intern, 2026-11-23: "visa support" rather than "visa sponsorship"
    "Therefore, this temporary internship is open only to individuals who are eligible for employment in the United "
    "States and who would not require visa support including H-1B, CPT/OPT/STEM, etc., now or in the future.",
    # Veeva's Analytics Development Program, 2026-11-23
    "Veeva does not provide sponsorship for employment visa status (e.g., H-1B, OPT, or TN status) for this "
    "employment position.",
    # Sanofi's NCES statistician intern, 2026-11-24
    "Students currently on CPT, OPT, or STEM OPT usually require future sponsorship for long term employment and do "
    "not meet the Internal requirements for this program unless eligible for an alternative long-term status that "
    "does not require company sponsorship.",
    # TQL's Summer 2027 internships, 2026-11-25: the "etc." ended the span before "will not be considered"
    "Employment visa sponsorship is unavailable for this position. Applicants requiring employment visa sponsorship "
    "now or in the future (e.g., F-1 STEM OPT, H-1B, TN, J1 etc.) will not be considered.",
    # CVS Health's Summer 2027 internships, 2026-12-02: CPT, OPT and F-1 named in the sentence after the one that
    # withholds sponsorship
    "Work visa sponsorship is not available for this role. This includes participation in Curricular Practical "
    "Training (CPT), Optional Practical Training (OPT), and F-1 Visa programs.",
    # CME Group's Data & Analytics Intern, 2026-12-03: the statuses in parentheses, with no "including" or "e.g."
    "Please note that our company is unable to provide employment sponsorship for this position and can only consider "
    "candidates who are legally authorized to work in the United States without sponsorship assistance (CPT, H1B, F1, "
    "L etc.).",
    # Vertiv's Software Engineering Intern, 2026-12-03: F-1 sat more than 80 characters before "are not eligible"
    "Individuals with temporary visas such as E, F-1, H-1, H-2, L, B, J, or TN or who need sponsorship for work "
    "authorization now or in the future, are not eligible for hire.",
    # GE Appliances' AI Lab Co-op, 2026-12-03: an F-1 student's CPT comes through the school
    "Candidates must be legally authorized to work in the United States at the time of hire and must be able to "
    "maintain such authorization without current or future employer or school sponsorship.",
    # AstraZeneca's Process Development AI & Data Science Engineering Intern, 2026-12-10
    "US Work Authorization is required at time of application for this role. This role will not be providing OPT "
    "support.",
    "We do not offer CPT/OPT sponsorship for this internship.",
    # Wellmark's Associate Enterprise Cloud Engineer, 2026-12-12: the list follows a not-considering sentence
    "At this time, Wellmark is not considering applicants for this position that require any type of immigration "
    "sponsorship (additional work authorization or permanent work authorization) now or in the future to work in the "
    "United States. This includes, but IS NOT LIMITED TO: F1-OPT, F1-CPT, H-1B, TN, L-1, J-1, etc.",
    # Oracle's Intern Conversion - Application Software Engineer, 2026-12-12
    "Oracle is not in a position now, nor in the future, to offer US immigration sponsorship for this role which "
    "includes, but is not limited to, support of H-1B, TN, O-1, green card or F-1 e.g. OPT, CPT, I-20, Training "
    "Plans/Evaluations",
    # iA (Innovation Associates)'s Software Development Engineering Intern, 2026-12-25: only a warning before
    "Qualified applicants must be authorized to work in the United States on a full-time basis. iA (Innovation "
    "Associates, Inc.) will not provide support for or sponsor work authorization or visas for this role, including "
    "but not limited to F-1 CPT, F-1 OPT, F-1 STEM OPT, J-1, H-1B, TN, O-1, E-3, H-1B1, or L-1.",
])
def test_named_visa_exclusions_block(text: str) -> None:
    e = check(text)
    assert levels(e)["visa_excluded"] == "blocker"
    assert e.recommendation == "skip_and_ask" and e.blocked
    assert e.flags[0].evidence


@pytest.mark.parametrize("text", [
    "Authorized to work in the United States without the need for current or future sponsorship by the company",
    # Siemens' Strategic Student Program: Software Engineering Intern (PES), 2026-12-20: the same rule, words swapped
    "Authorized to work in the United States without the need for future or current sponsorship by the company",
])
def test_no_sponsorship_in_either_word_order_is_a_warning(text: str) -> None:
    e = check(text)
    assert levels(e)["no_sponsorship"] == "warning"
    assert e.recommendation == "build"


def test_ambiguous_no_sponsorship_is_flagged_and_built() -> None:
    e = check("Applicants must be authorized to work in the U.S. without sponsorship now or in the future.")
    assert levels(e)["no_sponsorship"] == "warning"
    assert e.recommendation == "build"


def test_no_sponsorship_with_cpt_opt_welcome_is_not_an_exclusion() -> None:  # the HP rule's near miss
    e = check("We do not provide visa sponsorship for this role, but OPT and CPT students are welcome.")
    assert "visa_excluded" not in levels(e)
    assert levels(e)["visa_welcome"] == "note"
    # the Cigna rule's near miss: OPT counted among those who don't need sponsorship
    cigna = check("Candidates who do not require sponsorship, including students on OPT, are welcome to apply.")
    assert "visa_excluded" not in levels(cigna)
    # the TQL rule's near miss: the exclusion names only work visas, not F-1, CPT or OPT
    tql = check("Applicants requiring sponsorship (e.g., H-1B or TN) will not be considered. OPT students are welcome.")
    assert "visa_excluded" not in levels(tql)
    # the CVS rule's near misses: the next sentence welcomes OPT, or follows "must be authorized", not withheld sponsorship
    cvs = check("Visa sponsorship is not available for this role. This includes H-1B; F-1 students on OPT are welcome.")
    assert "visa_excluded" not in levels(cvs)
    authorized = check("Candidates must be authorized to work in the U.S. This includes F-1 students on OPT.")
    assert "visa_excluded" not in levels(authorized)
    # the CME rule's near miss: the parentheses welcome student statuses
    cme = check("You must be able to work without sponsorship (CPT and OPT students are welcome).")
    assert "visa_excluded" not in levels(cme)
    # the Vertiv rule's near miss: the visa list names only work visas
    vertiv = check("Individuals with temporary visas such as H-1B, L-1 or TN who need sponsorship now or in the future "
                   "are not eligible for hire. F-1 students on CPT are welcome.")
    assert "visa_excluded" not in levels(vertiv)
    # the GE Appliances rule's near miss: school-sponsored practical training welcomed
    ge = check("We will not provide employer sponsorship; school-sponsored CPT is welcome.")
    assert "visa_excluded" not in levels(ge)


def test_cpt_opt_welcome_and_unclear_mentions() -> None:
    welcome = check("International students on CPT/OPT are welcome to apply.")
    assert levels(welcome) == {"visa_welcome": "note", "grad_date": "note"}
    unclear = check("Please tell us whether you will need CPT or OPT paperwork.")
    assert levels(unclear)["cpt_opt_mentioned"] == "warning"
    spelled = check("Tell us whether you will need Optional Practical Training.")
    assert levels(spelled)["cpt_opt_mentioned"] == "warning"
    # "support available" offers it too (Goaly, 2026-12-09): the warning kept its auto-submit from going ahead
    goaly = check("H-1B sponsorship available; OPT/CPT candidates welcome.\n"
                  "Visa sponsorship: H-1B and OPT/CPT support available, with immigration counsel.")
    assert levels(goaly)["visa_welcome"] == "note" and "cpt_opt_mentioned" not in levels(goaly)
    none = check("No OPT/CPT support is available for this role.")
    # a sentence about both still counts: the visa words win over the code set
    both = check("Students on CPT or OPT may code with ICD-10 data in this role.")
    assert levels(both)["cpt_opt_mentioned"] == "warning"
    assert "visa_welcome" not in levels(none)
    # authorized "including through CPT or OPT" counts them (Bayesian Health, 2026-12-09); no sponsorship stays a warning
    bayesian = check("- Work authorization: This internship is open to students who are legally authorized to work in "
                     "the United States for the duration of the internship, including through CPT or OPT. We are not "
                     "able to provide visa sponsorship for this internship.")
    got = levels(bayesian)
    assert got["visa_welcome"] == "note" and "cpt_opt_mentioned" not in got and got["no_sponsorship"] == "warning"


@pytest.mark.parametrize("text", [
    "Familiarity with HL7, FHIR, ICD-10, or CPT is a plus.",  # NationsBenefits, 2026-12-17: medical codes
    "Experience with medical billing codes such as CPT and HCPCS.",
    "Many opt-in culture events across our diverse community.",  # Formlabs, 2026-11-19
    "There is no opt-out for the safety training.",
    "Employees can opt in to the commuter benefit, which is welcome news.",
])
def test_opting_in_or_out_is_not_cpt_or_opt(text: str) -> None:
    assert not {"cpt_opt_mentioned", "visa_excluded", "visa_welcome"} & set(levels(check(text)))


def test_export_control_is_flagged_and_built() -> None:
    e = check("This position involves technology subject to U.S. export control regulations (ITAR).")
    assert levels(e)["export_control"] == "warning"
    assert e.recommendation == "build"


def test_citizenship_and_clearance_follow_the_profile() -> None:
    assert levels(check("Must be a U.S. citizen."))["citizenship_required"] == "blocker"
    citizen = PROFILE.model_copy(deep=True)
    citizen.tier2.us_citizen_or_permanent_resident.value = "Yes"
    assert "citizenship_required" not in levels(check("Must be a U.S. citizen.", profile=citizen))
    assert levels(check("Candidates must be able to obtain a security clearance."))["clearance_required"] == "blocker"


def test_a_us_person_requirement_blocks_a_visa_holder() -> None:  # Anduril, 2026-11-16
    text = ("Must be a U.S. Person due to required access to U.S. export-controlled information or facilities; U.S. "
            "clearance eligibility may be required depending on program.")
    anduril = check(text)
    assert anduril.blocked and levels(anduril)["us_person_required"] == "blocker"
    citizen = PROFILE.model_copy(deep=True)
    citizen.tier2.us_citizen_or_permanent_resident.value = "Yes"
    assert "us_person_required" not in levels(check(text, profile=citizen))
    # a mention without a requirement stays a warning
    assert levels(check("This role involves export-controlled data; deemed export rules may apply."))["export_control"] \
        == "warning"
    rtx = check("Citizen, U.S. Person, or Immigration Status Requirements: This job requires a U.S. Person. A U.S. Person "
                "is a lawful permanent resident as defined in 8 U.S.C. 1101(a)(20).")  # RTX, 2026-11-30
    assert rtx.blocked and levels(rtx)["us_person_required"] == "blocker"


def test_spelled_out_us_person_statuses_block_a_visa_holder() -> None:  # Atlantic Health, 2026-11-19
    atlantic = check("Must be legally authorized to work in the United States as a U.S. citizen, national, asylee, "
                     "refugee, or lawful permanent resident.", title="Pharmacy (Data Analytics) Intern")
    assert atlantic.blocked and levels(atlantic)["us_person_required"] == "blocker"
    # the immigration law notice many postings carry names the same statuses without requiring them
    notice = check("U.S. citizens, nationals, lawful permanent residents, asylees and refugees are protected from "
                   "citizenship status discrimination.")
    assert "us_person_required" not in levels(notice)


def test_only_us_persons_are_eligible_blocks_a_visa_holder() -> None:  # Moderna, 2026-11-23
    moderna = check("Export Control Notice. This position may involve access to technology or data that is subject to "
                    "U.S. export control laws, including the Export Administration Regulations (EAR). Due to the nature "
                    "of the work and regulatory requirements, only individuals who qualify as U.S. persons (citizens, "
                    "permanent residents, asylees, or refugees) are eligible for this position.")
    assert moderna.blocked and levels(moderna)["us_person_required"] == "blocker"


def test_export_access_without_a_license_blocks_a_visa_holder() -> None:  # Planet, 2026-12-17
    planet = check("Export Control Requirements: This position requires access to export-controlled information, and as "
                   "such, employment (or hiring of a contractor) is contingent upon the candidate’s ability to access "
                   "all applicable export-controlled information without additional export licensing being required "
                   "by the Bureau of Industry and Security and/or the Directorate of Defense Trade Controls.",
                   title="Intern, Edge AI")
    assert planet.blocked and levels(planet)["us_person_required"] == "blocker"
    citizen = PROFILE.model_copy(deep=True)
    citizen.tier2.us_citizen_or_permanent_resident.value = "Yes"
    assert "us_person_required" not in levels(check("Employment requires access to export-controlled technology "
                                                    "without an export license.", profile=citizen))
    # a role whose employer applies for the license stays a warning (Intuitive)
    licensed = check("Some roles require access to export-controlled technology; the company may need to obtain an "
                     "export license before the start date.", title="Software Engineering Intern")
    assert not licensed.blocked and levels(licensed)["export_control"] == "warning"


def test_citizen_or_permanent_resident_blocks_a_visa_holder() -> None:  # Johns Hopkins APL, 2026-11-24
    apl = check("You meet our minimum qualifications for the job if you...\n- Have a minimum 3.0 GPA on a 4.0 scale.\n"
                "- Are a US citizen or permanent resident. To access APL's facilities and networks, US Citizenship or "
                "permanent resident status is required, subject to applicable laws.\n",
                title="2027 Internship - Artificial Intelligence and Complex Systems")
    assert apl.blocked and levels(apl)["us_person_required"] == "blocker"
    assert levels(check("- Are a U.S. citizen or permanent resident"))["us_person_required"] == "blocker"
    citizen = PROFILE.model_copy(deep=True)
    citizen.tier2.us_citizen_or_permanent_resident.value = "Yes"
    assert "us_person_required" not in levels(check("US Citizenship or permanent resident status is required.",
                                                    profile=citizen))


def test_us_abbreviation_does_not_split_the_sentence() -> None:  # ICF, 2026-11-16
    icf = check("Bachelor's degree in computer science.\n- Due to contract requirements, U.S. Citizenship is required\n"
                "Preferred: Python.")
    assert icf.blocked and levels(icf)["citizenship_required"] == "blocker"


# --------------------------------------------------------------------------- 2. degree level


def test_degree_level() -> None:
    # a note, not a warning: he applies anyway and auto-submit still sends it (Vatsal, 2026-11-25, Bandwidth)
    bachelors = levels(check("Currently pursuing a Bachelor's degree in Computer Science."))
    assert bachelors["undergrad_only"] == "note" and "warning" not in bachelors.values()
    assert levels(check("Open to rising juniors or seniors."))["undergrad_only"] == "note"
    both = check("Currently pursuing a BS or MS in Computer Science.")
    assert "undergrad_only" not in levels(both)
    curly = check("Currently pursuing a Bachelor’s or Master’s degree in Computer Science.")
    assert "undergrad_only" not in levels(curly)  # postings often use the curly apostrophe
    higher = check("Currently pursuing a bachelor’s degree (or higher) from an accredited college or university.")
    assert "undergrad_only" not in levels(higher)  # Honeywell Aerospace, 2026-11-20
    biomarin = check("Master level degree candidate or a rising senior working towards a bachelor’s degree; in "
                     "information science, computer science or a related discipline.")  # BioMarin, 2026-12-10
    assert "undergrad_only" not in levels(biomarin)
    gpa = check("Currently pursuing a bachelor's degree in Computer Science with a GPA of 3.0 or higher.")
    assert levels(gpa)["undergrad_only"] == "note" and "grad_students_considered" not in levels(gpa)
    # Western Digital's supply chain internship (2026-12-03): "seeking" rather than "pursuing"
    seeking = check("Students who are currently seeking a Bachelor's degree in Industrial Engineering, Supply Chain "
                    "Management, Business Administration, or related fields who are graduating from between December "
                    "2027 - June 2028.")
    assert levels(seeking)["undergrad_only"] == "note"
    assert "undergrad_only" not in levels(check("We are seeking a B.S. graduate with 2 years of experience."))
    pay = check("Hourly rate: Bachelor's students $40/hr, Master's students $45/hr, PhD students $50/hr.")
    assert levels(pay)["grad_students_considered"] == "note"
    # Microsoft CoreAI (2026-12-07): the Master's choice is the next line, opening with "OR"
    microsoft = levels(check(
        "Required Qualifications\n\nCurrently pursuing Bachelor’s Degree in Computer Science or related technical field "
        "with at least one semester/term remaining following the completion of the internship,\nOR currently pursuing "
        "Master’s Degree in Computer Science or related technical field with at least one semester/term remaining "
        "following the completion of the internship."))
    assert "undergrad_only" not in microsoft and microsoft["grad_students_considered"] == "note"


# --------------------------------------------------------------------------- 3. timing


def test_semester_roles_raise_the_cpt_hours_question() -> None:
    fall = check("This is a full-time, on-site internship in Seattle.", title="Software Engineer Intern (Fall 2026)")
    flag = next(f for f in fall.flags if f.id == "semester_timing")
    assert flag.level == "warning" and "full-time hours" in flag.message and "on site" in flag.message
    assert "semester_timing" in levels(check("Join our team.", title="Software Co-op, Fall 2027"))


def test_spring_2027_and_co_ops_are_fine_anywhere() -> None:  # Vatsal, 2026-11-16: free from January, open to co-ops
    spring = check("Location: Milwaukee, WI (on-site)", title="Software Co-op, Spring 2027")
    assert "semester_timing" not in levels(spring) and "far_office" not in levels(spring)
    assert levels(spring)["relocation"] == "note" and not spring.blocked
    co_op = check("Location: Durham, NC. 15-20 hours per week during the academic year.", title="Software Engineer Co-op")
    assert "far_office" not in levels(co_op) and not co_op.blocked
    assert levels(check("Location: New York, NY (on-site)", title="Data Intern (Fall 2027)"))["far_office"] == "note"
    assert "semester_timing" not in levels(check("Join our team."))  # summer
    # Winter 2027 runs January to March 2027, inside the free time (Atoms, 2026-11-18); a later winter still clashes
    winter = check("This is a full-time, on-site internship.", title="Software Engineering Intern - 2027 Winter Term")
    assert "semester_timing" not in levels(winter)
    assert "semester_timing" in levels(check("Join our team.", title="Software Engineering Intern - 2028 Winter Term"))


def test_a_fall_titled_six_month_internship_that_starts_in_summer_is_fine() -> None:  # Genentech, 2026-12-11
    genentech = check("- Intensive 6 months, full-time (40 hours per week) paid internship.\n- Program start dates are in "
                      "May/June 2027 (Summer).", title="2027 Fall Intern - Pharma Technical Development")
    assert "semester_timing" not in levels(genentech) and levels(genentech)["summer_through_fall"] == "note"
    fall_only = check("A 6-month internship starting in September 2027.", title="Software Intern (Fall 2027)")
    assert "semester_timing" in levels(fall_only) and "summer_through_fall" not in levels(fall_only)


def test_immediate_start_is_checked_against_the_target() -> None:
    title = "New Grad Software Engineer"
    text = "We need someone who can start immediately."
    target = parse_month_year(CFG.immediate_start_target)
    assert levels(check(text, title=title))["immediate_start"] == "warning"  # full-time: from the target month
    assert "immediate_start" not in levels(check(text, title=title, today=date(target.year, target.month, 10)))
    # internships can start now (Vatsal, 2026-11-15: free from January)
    assert levels(check(text, title="Software Engineer Intern"))["immediate_start"] == "note"


# --------------------------------------------------------------------------- 4. graduation date


@pytest.mark.parametrize(
    "text,title,expected",
    [
        ("Join our team.", SUMMER, "December 2027"),  # Vatsal, 2026-11-15: summer internships
        ("Candidates must be graduating between December 2027 and June 2028.", SUMMER, "December 2027"),
        ("Must have a graduation date between December 2026 and June 2027.", SUMMER, "May 2027"),
        ("You must be returning to school after the internship.", SUMMER, "December 2027"),
        ("You must be returning to school after the internship.", "Software Engineer Intern (Summer 2026)", "May 2027"),
        ("Open to the class of 2027.", SUMMER, "December 2027"),
        ("Open to the class of 2027.", "New Grad Software Engineer", "May 2027"),
        ("Expected graduation in Fall 2027.", SUMMER, "December 2027"),
        ("Graduating before or in June 2027.", "Systems Engineer, New Grad 2027", "May 2027"),
        ("Looking for engineers graduating before or by June 2027.", "New Grad 2027", "May 2027"),
        ("Must graduate on or before December 2027.", SUMMER, "December 2027"),
        ("Must graduate on or before June 2027.", SUMMER, "May 2027"),  # the window rules December out
    ],
)
def test_graduation_date(text: str, title: str, expected: str) -> None:
    e = check(text, title=title)
    assert e.grad_date == expected, e.grad_date_reason
    assert not e.blocked


def test_graduation_window_that_fits_neither_date_blocks() -> None:
    e = check("Expected graduation between December 2025 and May 2026.")
    assert levels(e)["grad_window"] == "blocker"


# --------------------------------------------------------------------------- 5. location


def test_far_office_during_the_semester_is_only_a_note() -> None:  # Vatsal, 2026-11-17: he can relocate
    fall = "Software Engineer Intern (Fall 2026)"
    far = check("Location: New York, NY (on-site)", title=fall)
    assert levels(far)["far_office"] == "note" and "far_office" not in [f.id for f in far.flags if f.level == "blocker"]
    assert "far_office" not in levels(check("Location: Bellevue, WA", title=fall))
    assert "far_office" not in levels(check("Location: Remote (US)", title=fall))
    assert levels(check("Location: New York, NY"))["relocation"] == "note"  # summer


# --------------------------------------------------------------------------- 6. deadlines


def test_deadlines_and_urgency() -> None:
    assert levels(check("Apply by March 1, 2027."))["deadline"] == "note"
    assert levels(check("Application deadline: October 1, 2026"))["deadline_passed"] == "warning"
    assert levels(check("Applications are reviewed on a rolling basis."))["urgency"] == "note"
    assert levels(check("We have an urgent need for interns this summer."))["urgency"] == "note"
    # a mission statement isn't a hiring deadline (GE Vernova, 2026-11-24)
    assert "urgency" not in levels(check("Addressing the climate crisis is an urgent global priority."))


# --------------------------------------------------------------------------- 7. caps (8.3)


def app(n: int, company: str, status: str = "applied", when: str = "2026-10-01", pct: Optional[float] = None,
        role: str = "SWE Intern") -> CompanyApplication:
    return CompanyApplication(id=n, company=company, role_title=role, status=status, date_applied=when,
                              keyword_match_pct=pct)


def test_caps_flag_but_never_block() -> None:
    three = [app(i, "Salesforce") for i in range(3)]
    reached = check("x", company="Salesforce", apps=three)
    assert levels(reached)["cap_reached"] == "warning" and reached.recommendation == "build"
    assert "recommendation, so building and applying anyway" in next(f.message for f in reached.flags
                                                                    if f.id == "cap_reached")
    two = check("x", company="Salesforce", apps=three[:2])
    near = next(f for f in two.flags if f.id == "cap_near")
    assert near.level == "warning" and "application 3 of the 3 Salesforce recommends per 12 months" in near.message
    google = check("x", company="Google", apps=[app(i, "Google", when="2026-11-01") for i in range(3)])
    assert google.recommendation == "build"
    assert "Their site may refuse this one" in next(f.message for f in google.flags if f.id == "cap_reached")
    assert levels(check("x", company="ByteDance"))["cap_note"] == "note"  # TikTok's limit covers affiliates
    assert "cap_near" not in levels(check("x", company="Salesforce", apps=three[:1]))
    old = [app(1, "Salesforce", when="2025-06-01")] * 3  # outside the 12-month window
    assert "cap_reached" not in levels(check("x", company="Salesforce", apps=old))


def test_caps_by_days_aliases_drafts_and_notes() -> None:
    assert levels(check("x", company="Databricks"))["cap_near"] == "warning"  # this would use the only slot
    recent = [app(1, "Databricks", when="2026-11-01")]
    assert levels(check("x", company="Databricks", apps=recent))["cap_reached"] == "warning"
    stale = [app(1, "Databricks", when="2026-09-01")]
    assert "cap_reached" not in levels(check("x", company="Databricks", apps=stale))
    drafts = [app(i, "Samsung Electronics", status="drafted") for i in range(12)]
    samsung = levels(check("x", company="Samsung Electronics America", apps=drafts))
    assert samsung.get("cap_pending") == "note" and "cap_reached" not in samsung
    assert levels(check("x", company="Google"))["cap_note"] == "note"


def test_tiktok_s_project_intern_roles_are_outside_its_limit() -> None:
    # 2026-12-11: a project intern and a program intern came in together; both were warned "application 2 of the 2"
    # and each counted the other as pending, though TikTok leaves project intern (and PhD) roles out of its limit
    project = "Machine Learning Engineer - Project Intern (Global Monetization Product and Technology) - 2027 Start"
    program = "Machine Learning Engineer - Intern (TikTok Privacy and Security) - 2027 Start"
    earlier = [app(1, "TikTok", when="2026-08-03", role="Backend Software Engineer Graduate - 2027 Start"),
               app(2, "TikTok", status="drafted", when="2026-12-04", role="Product Operations Project Intern")]
    p = check("x", title=project, company="TikTok", apps=earlier)
    assert levels(p).get("cap_exempt") == "note" and not {"cap_near", "cap_reached", "cap_pending"} & set(levels(p))
    assert "leaves out Project Intern roles" in next(f.message for f in p.flags if f.id == "cap_exempt")
    q = levels(check("x", title=program, company="TikTok", apps=earlier + [app(3, "TikTok", status="drafted",
                                                                               when="2026-12-11", role=project)]))
    assert q["cap_near"] == "warning" and "cap_pending" not in q and "cap_exempt" not in q  # the projects don't count
    assert "cap_exempt" in levels(check("x", title="2027 Research Scientist Intern (PhD)", company="ByteDance"))


def test_several_applications_at_one_company_are_ranked() -> None:
    apps = [app(1, "Salesforce, Inc.", pct=60, role="Data Intern"), app(2, "Salesforce", pct=85, role="Backend Intern")]
    e = check("x", company="Salesforce", apps=apps)
    note = next(f for f in e.flags if f.id == "company_applications")
    assert note.message.index("Backend Intern") < note.message.index("Data Intern")


def test_company_matching_and_windows() -> None:
    assert same_company("Salesforce", "Salesforce, Inc.")
    assert not same_company("Meta", "Metabase")
    assert window_start(TODAY, Cap(company="X", max_applications=1, window_months=12)) == date(2025, 11, 14)
    assert window_start(date(2026, 3, 31), Cap(company="X", max_applications=1, window_months=1)) == date(2026, 2, 28)
    assert window_start(TODAY, Cap(company="X", max_applications=1, window_days=30)) == date(2026, 10, 15)


def test_applications_are_read_from_sqlite(tmp_path: Path) -> None:
    db = tmp_path / "helper.db"
    assert load_applications(db) == []
    init_db(db)
    conn = connect(db)
    try:
        conn.execute("INSERT INTO applications (company, role_title, status, date_applied, keyword_match_pct, "
                     "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     ("Salesforce", "Backend Intern", "applied", "2026-10-01", 82.5, now_iso(), now_iso()))
        conn.commit()
    finally:
        conn.close()
    (row,) = load_applications(db)
    assert (row.company, row.status, row.keyword_match_pct) == ("Salesforce", "applied", 82.5)


def test_report_lists_blockers_first() -> None:
    text = format_eligibility(check("Applications are reviewed on a rolling basis. F-1 candidates are not eligible."))
    lines = text.splitlines()
    assert lines[0] == "Eligibility (spec 8): recommend skipping; ask Vatsal"
    assert lines[1].startswith("  [blocker]")


# --------------------------------------------------------------------------- duplicates (spec 9 step 1)


def dup(n: int, status: str = "applied", url: Optional[str] = None, company: str = "Acme",
        role: str = "Software Engineer Intern", location: Optional[str] = None) -> CompanyApplication:
    return CompanyApplication(id=n, company=company, role_title=role, status=status, date_applied="2026-10-01",
                              job_url=url, location=location)


GH = "https://boards.greenhouse.io/acme/jobs/4567890"


def check_url(url: Optional[str], apps: list[CompanyApplication], role: str = "Software Engineer Intern",
              location: Optional[str] = None) -> Eligibility:
    job = Job(url=url, company="Acme, Inc.", role_title=role, location=location, description_text="Join us.",
              source="jd_file", fetched_at="2026-11-14")
    return check_eligibility(job, CFG, caps=CAPS, applications=apps, profile=PROFILE, today=TODAY)


def test_an_oracle_job_under_another_of_the_tenants_sites_is_the_same_posting() -> None:  # INL, 2026-12-30
    base = "https://abcd.fa.us8.oraclecloud.com/hcmUI/CandidateExperience/en/sites"
    applied = dup(9, url=f"{base}/intern/job/2517")
    dups = find_duplicates(f"{base}/pro/job/2517", "Acme", "Software Engineer Intern", [applied])
    assert [(d.application.id, d.kind) for d in dups] == [(9, "exact")]
    # another job number, or another tenant's job 2517, is another posting
    assert find_duplicates(f"{base}/pro/job/2518", "Acme", "Software Engineer Intern", [applied]) == []
    other_tenant = "https://wxyz.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/2517"
    assert find_duplicates(other_tenant, "Other Co", "Data Intern", [applied]) == []


def test_an_amazon_job_with_and_without_its_title_is_the_same_posting() -> None:  # 2027-01-02
    applied = dup(9, url="https://www.amazon.jobs/en/jobs/10123456")
    with_title = "https://amazon.jobs/en/jobs/10123456/software-engineer-intern"
    (found,) = find_duplicates(with_title, "Acme", "Software Engineer Intern", [applied])
    assert (found.kind, found.reason) == ("exact", "same job number on the company's site")
    assert find_duplicates(with_title.replace("456", "457"), "Acme", "Software Engineer Intern", [applied]) == []


def test_applying_twice_to_the_same_posting_blocks() -> None:
    by_id = check_url(GH + "?gh_src=linkedin", [dup(1, url="https://job-boards.greenhouse.io/acme/jobs/4567890")])
    assert levels(by_id)["duplicate"] == "blocker" and "same job id" in by_id.flags[0].message
    by_link = check_url("https://acme.com/careers/swe-intern/", [dup(2, url="https://www.acme.com/careers/swe-intern")])
    assert levels(by_link)["duplicate"] == "blocker" and "same link" in by_link.flags[0].message


def test_a_workday_id_stored_in_another_form_is_the_same_posting() -> None:  # Signet, 2026-12-23
    sent = "https://signetjewelers.wd1.myworkdayjobs.com/SignetCorporateCareers/job/Support-Center---Akron-OH/Developer-Intern_REQ_84731"
    again = "https://signetjewelers.wd1.myworkdayjobs.com/en-US/signetcorporatecareers/job/Support-Center---Akron-OH/Developer-Intern_REQ_84731"
    stored = dup(11, url=sent).model_copy(update={"job_id": "REQ_84731", "ats": "workday"})
    assert levels(check_url(again, [stored]))["duplicate"] == "blocker"
    neuro = "https://neurocrine.wd5.myworkdayjobs.com/Neurocrinecareers/job/US-CA-San-Diego/Data-Platform-Intern_R7596"
    upper = dup(12, url=neuro).model_copy(update={"job_id": "R7596", "ats": "workday"})
    assert levels(check_url(neuro.replace("Neurocrinecareers", "en-US/neurocrinecareers"), [upper]))["duplicate"] == "blocker"
    other = dup(13, url=neuro).model_copy(update={"job_id": "R7599", "ats": "workday"})
    assert "duplicate" not in levels(check_url(neuro, [other]))


def test_one_job_on_two_of_the_company_s_sites_is_the_same_posting() -> None:  # Siemens, 2026-12-25
    # applied Dec 20 through jobs.sw.siemens.com (a GUID link; its page says "Req ID: 531443"), and the same job came
    # back from siemens.avature.net/.../JobDetail/531443 five days later
    sent = dup(21, url="https://jobs.sw.siemens.com/mason-oh/ai-software-development-intern/D872CCCFE882429EB9753BB824E57D05/job",
               company="Siemens").model_copy(update={"job_id": "531443"})
    again = Job(url="https://siemens.avature.net/en_US/externaljobs/JobDetail/531443", company="Siemens",
                role_title="AI Software Development Intern", description_text="Job ID\n531443\nStudent (Not Yet Graduated)",
                source="avature", fetched_at="2026-12-25")
    found = check_eligibility(again, CFG, caps=CAPS, applications=[sent], profile=PROFILE, today=TODAY)
    assert levels(found)["duplicate"] == "blocker"
    # the posting's text names the id when its link doesn't
    by_text = again.model_copy(update={"url": "https://jobs.sw.siemens.com/troy-mi/x/AB12/job"})
    assert levels(check_eligibility(by_text, CFG, caps=CAPS, applications=[sent], profile=PROFILE,
                                    today=TODAY))["duplicate"] == "blocker"
    # another job at Siemens, or the same number at another company, is a new posting
    other = again.model_copy(update={"url": "https://siemens.avature.net/en_US/externaljobs/JobDetail/532096",
                                     "description_text": "Job ID\n532096"})
    assert "duplicate" not in levels(check_eligibility(other, CFG, caps=CAPS, applications=[sent], profile=PROFILE,
                                                       today=TODAY))
    elsewhere = sent.model_copy(update={"company": "Acme"})
    assert "duplicate" not in levels(check_eligibility(again, CFG, caps=CAPS, applications=[elsewhere],
                                                       profile=PROFILE, today=TODAY))


def test_completing_a_degree_between_two_dates_is_a_graduation_window() -> None:  # Freeman, 2026-12-23
    from helper.eligibility import _grad_window, _sentences
    text = "Completing their college degree or program between December 2026 and May 2027."
    assert _grad_window(_sentences(text))[:2] == ((2026, 12), (2027, 5))
    assert _grad_window(_sentences("You will complete a project between June 2027 and August 2027."))[:2] == (None, None)


def test_not_hiring_interns_who_need_sponsorship_including_cpt_opt_excludes_him() -> None:  # Cincinnati Financial
    from helper.eligibility import _sentences, _visa_exclusions
    text = ("We are not currently hiring interns for this role if they will need sponsorship at any time in the future, "
            "including Optional Practical Training (OPT) or Curricular Practical Training (CPT).")
    assert _visa_exclusions(_sentences(text))
    assert not _visa_exclusions(_sentences("We are not currently hiring interns who need sponsorship; OPT students are welcome."))


def test_not_considering_candidates_with_opt_excludes_him() -> None:  # Farm Bureau Financial Services, 2026-12-23
    from helper.eligibility import _sentences, _visa_exclusions
    assert _visa_exclusions(_sentences("For example, we are not considering candidates with OPT status."))
    assert not _visa_exclusions(_sentences("We are considering candidates with OPT status."))


def test_sponsorship_including_student_programs_not_available_excludes_him() -> None:  # BMS, 2026-12-23
    from helper.eligibility import _sentences, _visa_exclusions
    text = ("Visa sponsorship, including for student or temporary work authorization programs, is not available for "
            "this role.")
    assert _visa_exclusions(_sentences(text))
    assert not _visa_exclusions(_sentences("Visa sponsorship is not available for this role."))


def test_must_not_need_sponsorship_naming_f1_excludes_him() -> None:  # Murphy Oil, 2026-12-23
    from helper.eligibility import _sentences, _visa_exclusions
    text = "Applicants must not need sponsorship now or in the future (e.g., F1) to work in the United States."
    assert _visa_exclusions(_sentences(text))


def test_workable_short_and_long_links_are_one_job() -> None:  # Evolv, 2026-12-23
    sent = "https://apply.workable.com/evolv-technology/j/164E81E772/apply"
    stored = dup(14, url=sent).model_copy(update={"ats": "workable"})
    assert levels(check_url("https://apply.workable.com/j/164E81E772", [stored]))["duplicate"] == "blocker"
    other = dup(15, url="https://apply.workable.com/evolv-technology/j/46D1F60503/apply").model_copy(update={"ats": "workable"})
    assert "duplicate" not in levels(check_url("https://apply.workable.com/j/164E81E772", [other]))


def test_a_tracked_but_unsent_posting_is_only_noted() -> None:
    e = check_url(GH, [dup(3, status="drafted", url=GH)])
    assert levels(e)["already_tracked"] == "note" and not e.blocked


def test_the_same_title_with_another_id_link_or_location_is_a_different_posting() -> None:
    other_id = check_url(GH, [dup(4, url="https://boards.greenhouse.io/acme/jobs/1111111")])
    assert not {"duplicate", "possible_duplicate"} & set(levels(other_id))
    other_link = check_url("https://acme.com/careers/swe-intern-seattle", [dup(5, url="https://acme.com/careers/swe-intern-nyc")])
    assert not {"duplicate", "possible_duplicate"} & set(levels(other_link))
    no_link_other_place = check_url(None, [dup(6, url=GH, location="New York, NY")], location="Seattle, WA")
    assert "possible_duplicate" not in levels(no_link_other_place)
    no_location = check_url(None, [dup(7, url=GH, location="Seattle, WA")])
    assert "possible_duplicate" not in levels(no_location)  # can't confirm, so no flag


def test_an_adp_job_under_its_other_number_is_a_possible_duplicate() -> None:  # ASTM, 2027-01-01
    page = "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid=aa-1"
    item = f"{page}&jobId=9202099531856_92&requisitionId=9202099531856_92"
    old = CompanyApplication(id=4, company="Acme International", role_title="Intern, Materials Data", status="drafted",
                             job_url=item, location="Springfield, PA, US")
    same = find_duplicates(f"{page}&jobId=674120", "Acme International", "Intern, Materials Data", [old],
                           location="Springfield, PA")
    assert [d.kind for d in same] == ["possible"] and "two numbers" in same[0].reason
    # another title, or another number of the same kind, is another job
    assert find_duplicates(f"{page}&jobId=674120", "Acme International", "Intern, Product", [old]) == []
    assert find_duplicates(f"{page}&jobId=9202099523990_42", "Acme International", "Intern, Materials Data", [old],
                           location="Springfield, PA") == []


def test_without_a_link_only_company_title_and_location_together_suggest_a_duplicate() -> None:
    e = check_url(None, [dup(8, url=GH, location="Seattle, WA")], location="Seattle, WA")
    assert levels(e)["possible_duplicate"] == "note" and not e.blocked


def test_one_job_on_successfactors_and_on_the_company_career_site_is_caught() -> None:  # 2026-12-26
    # Yazaki: the stored link spelled its commas "%2C"
    yazaki = check_url("https://careers.acme.com/job/Canton-Intern,-Software-Engineer-MI/1379258555/?ats=successfactors",
                       [dup(1, url="https://careers.acme.com/job/Canton-Intern%2C-Software-Engineer-MI/1379258555")])
    assert levels(yazaki)["duplicate"] == "blocker"
    # Teleflex: the career site's description names the requisition SuccessFactors' own link carried
    old = CompanyApplication(id=2, company="Acme", role_title="Software Engineering Intern", status="applied",
                             date_applied="2026-12-19", job_id="14912", ats="successfactors", job_url=(
                                 "https://career8.successfactors.com/career?career_ns=job_listing&company=acme"
                                 "&career_job_req_id=14912"))
    job = Job(url="https://careers.acme.com/job/Morrisville-Software-Engineering-Intern/1459727500/?ats=successfactors",
              company="Acme", role_title="Software Engineering Intern", description_text="Requisition ID: 14912\nJoin us.",
              source="jd_file", fetched_at="2026-12-26")
    teleflex = check_eligibility(job, CFG, caps=CAPS, applications=[old], profile=PROFILE, today=TODAY)
    assert levels(teleflex)["duplicate"] == "blocker"
    # Chiesi: the career site names no requisition, so the same company and title is a possible duplicate
    chiesi_old = "https://career2.successfactors.eu/career?career_job_req_id=8046&career_ns=job_listing&company=acme"
    new = "https://careers.acme.com/job/Boston,-MA-Intern,-Data-Science-MA-02108/1379730757/?ats=successfactors"
    chiesi = check_url(new, [dup(3, url=chiesi_old, role="Intern, Data Science")], role="Intern, Data Science")
    assert levels(chiesi)["possible_duplicate"] == "note" and not chiesi.blocked
    other_role = check_url(new, [dup(4, url=chiesi_old, role="Intern, Data Governance")], role="Intern, Data Science")
    assert "possible_duplicate" not in levels(other_role)
    elsewhere = check_url(new, [dup(5, url=chiesi_old, role="Intern, Data Science", location="Cary, NC")],
                          role="Intern, Data Science", location="Boston, MA")
    assert "possible_duplicate" not in levels(elsewhere)  # another office's opening
    # two links on one career site stay two postings
    same_site = check_url(new, [dup(6, url=new.replace("1379730757", "1379730758"), role="Intern, Data Science")],
                          role="Intern, Data Science")
    assert not {"duplicate", "possible_duplicate"} & set(levels(same_site))
    # Sephora: his Notion history has the role on the company's earlier site, and SuccessFactors said "You already
    # applied" to the same title on its career site
    earlier = CompanyApplication(id=7, company="Acme", role_title="Intern, Data Science", status="rejected",
                                 date_applied="2026-11-01", ats="unknown", location="MA",
                                 job_url="https://join.acme.com/careers/job/790318857421?fbclid=x")
    sephora = check_url(new, [earlier], role="Intern, Data Science")
    assert levels(sephora)["possible_duplicate"] == "note"
    # two links on one career site that isn't SuccessFactors stay two postings
    plain = check_url("https://join.acme.com/careers/job/790318857422", [earlier], role="Intern, Data Science")
    assert "possible_duplicate" not in levels(plain)


def test_a_cornerstone_form_link_is_the_posting_he_applied_to() -> None:  # Chartway, 2026-12-26
    applied = "https://acme.csod.com/ux/ats/careersite/8/home/requisition/2372?c=acme"
    form = "https://acme.csod.com/ux/ats/careersite/8/requisition/2372/application?c=acme"
    assert levels(check_url(form, [dup(1, url=applied)]))["duplicate"] == "blocker"
    other = "https://acme.csod.com/ux/ats/careersite/8/requisition/2368/application?c=acme"
    assert "duplicate" not in levels(check_url(other, [dup(2, url=applied)]))
    # another company's site may use the same number
    elsewhere = "https://mockco.csod.com/ux/ats/careersite/8/requisition/2372/application?c=mockco"
    assert "duplicate" not in levels(check_url(elsewhere, [dup(3, url=applied, company="Mockco")]))


def test_greenhouse_embed_links_compare_by_token() -> None:
    a = "https://boards.greenhouse.io/embed/job_app?for=acme&token=7654321"
    b = "https://boards.greenhouse.io/embed/job_app?for=acme&token=1234567"
    assert "duplicate" not in levels(check_url(a, [dup(9, url=b)]))
    assert levels(check_url(a, [dup(10, url=a)]))["duplicate"] == "blocker"


def test_a_limit_the_posting_states_is_flagged_but_never_blocks() -> None:
    text = "Application limits: Candidates may submit up to 5 applications during any rolling 30-day period."
    calm = check(text, company="Figma", apps=[app(1, "Figma", when="2026-11-01")])
    assert levels(calm)["posting_limit"] == "note"
    full = check(text, company="Figma", apps=[app(i, "Figma", when="2026-11-01") for i in range(5)])
    assert levels(full)["posting_limit"] == "warning" and full.recommendation == "build"
    old = check(text, company="Figma", apps=[app(i, "Figma", when="2026-09-01") for i in range(5)])
    assert levels(old)["posting_limit"] == "note"


def test_the_title_decides_the_role_type_and_the_season_can_come_after_the_year() -> None:  # 2026-11-15
    sharkninja = check("Our co-op program is famous. This summer internship runs May to August.",
                       title="Summer 2027: Data Science Intern (May to August)", location="Needham, MA")
    assert sharkninja.employment == "internship" and not sharkninja.blocked
    formlabs = check("Join us for the summer.", title="2027 (Summer) - Manufacturing - Manufacturing Test Software Intern")
    assert (formlabs.season, formlabs.season_year, formlabs.grad_date) == ("summer", 2027, "December 2027")


def test_a_calendar_year_graduation_window_is_read() -> None:  # Riot, 2026-11-15
    riot = check("Graduating during the 2028 calendar year with an MS or PhD.",
                 title="Machine Learning Engineering Intern (Masters/PhD) - Summer 2027")
    assert riot.blocked and "grad_window" in levels(riot)


def test_an_internship_that_mentions_summer_without_a_year_is_next_summer() -> None:  # ASML, 2026-11-16
    asml = check("Interns present their findings at the end of summer.", title="Internship - EUV Data Science")
    assert (asml.season, asml.season_year, asml.grad_date) == ("summer", 2027, "December 2027")
    assert check("Join our team.", title="Intern - AI Engineer Platform").grad_date == "May 2027"  # no season named


def test_a_co_op_the_posting_calls_a_summer_internship_is_a_summer_term() -> None:  # Draper, 2026-11-20
    draper = check("Join our team at the Microfabrication Facility in Cambridge, MA as a Summer Intern focusing on "
                   "process automation! There is flexibility regarding hours and program duration.",
                   title="Process Automation Co-Op")
    assert (draper.season, draper.season_year, draper.grad_date) == ("summer", 2027, "December 2027")
    spring = check("A six-month co-op from January to June.", title="Software Engineer Co-op")
    assert spring.grad_date == "May 2027"  # a co-op with no summer named keeps the default


@pytest.mark.parametrize("text,title", [
    # The Aerospace Corporation, 2026-11-20: no season named, but back to school after the internship
    ("Availability to work full-time for a minimum of 10 weeks outside of university term and ability to return to "
     "a degree program full-time after completion of the internship.",
     "2027 Software Systems Engineer and Acquisition Grad Intern"),
    # Rockwell Automation, 2026-11-20: a January to August co-op taken as a term away from school
    ("This is a full-time role from January to August 2027. You will have to take off an academic term for this role.",
     "Co-op, Process Standardization & Delivery Automation (LCS)"),
    # T-Mobile, 2026-11-20
    ("Must have one or more course(s) remaining in a Bachelors or Graduate degree program post internship.",
     "Software Engineering Internship"),
    # Intuitive, 2026-11-20: adjectives between "an" and "academic program"
    ("University Enrollment: Must be currently enrolled in and returning to an accredited degree-seeking academic "
     "program after the internship.", "Data Engineering Intern"),
    # Menasha, 2026-12-10: still a student through the internship, whatever its term
    ("- Enrolled as a student during the internship/cooperative period.\n- Internship/Cooperative duration: "
     "January-July or June-December", "Data Analytics Intern"),
    ("- Enrolled as a student during the internship period.", "Pricing Data Governance Intern"),
])
def test_other_ways_of_saying_back_to_school_after_it(text: str, title: str) -> None:
    e = check(text, title=title)
    assert e.grad_date == "December 2027" and not e.blocked, e.grad_date_reason
    assert "returning to school" in e.grad_date_reason


def test_years_listed_before_graduation_year_are_a_window() -> None:  # Great American, 2026-11-20
    gaig = check("Education:\n- Pursuing a degree in Computer Science, Business Administration (with technical focus), "
                 "or related\n- 2028 or 2029 graduation year", title="Desktop AI Intern - Summer 2027")
    assert levels(gaig)["grad_window"] == "blocker"
    assert "Jan 2028 to Dec 2029" in next(f.message for f in gaig.flags if f.id == "grad_window")
    fits = check("Open to 2027 graduates.", title="Software Engineer Intern")
    assert not fits.blocked and fits.grad_date == "May 2027"


def test_now_and_in_the_future_counts_only_beside_sponsorship() -> None:  # Kontoor Brands, 2026-12-17
    kontoor = check("We offer benefits designed to support you and your family's needs, now and in the future.",
                    title="Summer Intern - Data Scientist, Demand Planning")
    assert "no_sponsorship" not in levels(kontoor)
    trimble = check("Candidates must already possess authorization to work in the United States of America without the "
                    "need for employer sponsorship now or in the future.")
    assert levels(trimble)["no_sponsorship"] == "warning"
    assert levels(check("Will you now or in the future require visa sponsorship?"))["no_sponsorship"] == "warning"
    # "without restrictions" is the permanent-authorization family: a note, apply anyway (Vatsal, 2026-11-17)
    unrestricted = check("Are authorized to work in the U.S. without restrictions.")
    assert levels(unrestricted)["permanent_auth_required"] == "note" and not unrestricted.blocked


def test_paired_months_name_a_summer() -> None:  # Trimble, 2026-12-17: read as no season, so May 2027
    trimble = check("Timing: May/June 2027 - August/September 2027. Westminster, CO.", title="Product Management Intern")
    assert (trimble.season, trimble.season_year, trimble.grad_date) == ("summer", 2027, "December 2027")


def test_begin_in_may_of_the_year_is_a_summer() -> None:  # RELEX, 2026-12-23: read as no season, so May 2027
    relex = check("The program will begin in May of 2027 and will last for 10-14 weeks.", title="Technical Analyst Intern")
    assert (relex.season, relex.season_year, relex.grad_date) == ("summer", 2027, "December 2027")


def test_a_title_naming_its_graduates_is_a_window() -> None:  # Appian, 2026-12-17
    appian = check("Join our Solution Engineering team in McLean.", title="Solution Engineering Analyst (Dec 2026 Grads)")
    assert levels(appian)["grad_window"] == "blocker"
    assert "Dec 2026 to Dec 2026" in next(f.message for f in appian.flags if f.id == "grad_window")
    may = check("Join our Solution Engineering team in McLean.", title="Solution Engineering Analyst (May 2027 Grads)")
    assert not may.blocked and may.grad_date == "May 2027"
    year = check("Join our team.", title="Software Engineer (2026 Grad)")
    assert levels(year)["grad_window"] == "blocker"
    assert not check("Join our team.", title="New Grad - Software Engineer 2027").blocked


def test_a_title_with_words_between_season_and_year_is_read() -> None:  # Kensho, 2026-11-16
    kensho = check("Join our team in Cambridge.", title="Machine Learning Engineer - Summer Intern 2027")
    assert (kensho.season, kensho.season_year, kensho.grad_date) == ("summer", 2027, "December 2027")


def test_odd_spaces_never_hide_a_requirement() -> None:  # AbbVie, 2026-12-02
    # "pursuing a\u202fPhD": a narrow no-break space (in 56 saved postings) hid the PhD-only requirement
    from helper.htmltext import html_to_text
    assert html_to_text("<p>pursuing a\u202fPhD in data science.\u200b</p><p>\u200bMinimum\u00a0Qualifications</p>") == \
        "pursuing a PhD in data science.\n\nMinimum Qualifications"
    abbvie = check("- Currently enrolled in university, pursuing a\u202fPhD in computer or data science (or other related "
                   "field) with a focus on artificial intelligence.\n- Must be enrolled in university for at least one "
                   "semester following the internship", title="2027 Biologics Analytical R&D Intern - Data Science (AI/ML)")
    assert levels(abbvie)["phd_only"] == "blocker"


def test_a_research_role_by_its_own_words_pauses() -> None:  # Genentech, 2026-12-02
    genentech = check("Join Genentech's AI for Drug Discovery (AIDD) Large Molecule Drug Discovery team for a 6-month "
                      "research internship developing new machine learning methods for the design of therapeutic "
                      "proteins.", title="2027 Summer Intern - AI for Drug Discovery (AIDD)")
    assert genentech.blocked and levels(genentech)["research_role"] == "blocker"
    for text in ("You'll work closely with our research scientists to ship models to production.",
                 "This is not a research role: you will build and ship product features.",
                 "Partner with the research team and product engineers on our platform.",
                 "Join our research engineering team to build the training infrastructure.",
                 "Read the literature on retrieval and turn it into shipped features."):
        assert "research_role" not in levels(check(text, title="Machine Learning Engineer Intern"))
    # Bosch and Intuitive (2026-12-07): the intern joins the research team, or the duties are literature surveys
    bosch = check("We are looking for highly motivated students (spring/summer/fall 2027) to join our research team in "
                  "developing new AI and Large Language Model (LLM) algorithms for real-world engineering applications.",
                  title="AI for Embedded System Intern")
    assert bosch.blocked and levels(bosch)["research_role"] == "blocker"
    intuitive = check("The candidate will join a leading R&D team to advance research and development in cutting-edge "
                      "computer vision.\n- Conduct literature surveys and summarize key findings in reports and "
                      "presentations", title="Computer Vision Engineering Intern")
    assert intuitive.blocked and levels(intuitive)["research_role"] == "blocker"


def test_a_phd_only_posting_pauses() -> None:  # ASML, 2026-11-16
    asml = check("We are seeking a PhD research intern to explore AI methods.\n- Currently pursuing a PhD in Physics, "
                 "Computer Science, or a related field.", title="Internship- AI Research and Development")
    assert asml.blocked and levels(asml)["phd_only"] == "blocker"
    both = check("Currently pursuing a Master's or PhD degree in Computer Science.", title="ML Intern")
    assert "phd_only" not in levels(both)
    assert levels(check("Join our team.", title="[2027] Data Scientist - PhD Intern"))["phd_only"] == "blocker"
    studying = check("Studying towards a PhD degree in Physics, Engineering, Scientific computing or a related technical "
                     "discipline.", title="Internship: AI & Computational Science")  # ASML, 2026-11-30
    assert studying.blocked and levels(studying)["phd_only"] == "blocker"
    nbme = check("Over an 8-week period, interns will have the opportunity to collaborate with NBME staff and interact "
                 "with fellow graduate students as they complete a research project.\nRequirements\n- Active enrollment "
                 "in a doctoral program in measurement, statistics, computer science, or related field.\n- Completion of "
                 "at least one year of your PhD program by Summer 2027.",
                 title="NBME VIRTUAL Summer Internship in Measurement and Data Science")  # 2026-12-23
    assert nbme.blocked and levels(nbme)["phd_only"] == "blocker" and levels(nbme)["research_role"] == "blocker"
    # Marvell, 2026-12-08: what PhD interns are paid isn't who may apply
    marvell = check("Currently pursuing a Bachelor's degree in Business Administration, Operations Management, Finance, "
                    "or a related field, with an expected graduation date between Fall 2027 and Summer 2028. Additional "
                    "compensation may be available for intern PhD candidates.", title="Business Analyst Intern, BS - Summer 2027")
    assert "phd_only" not in levels(marvell) and not marvell.blocked
    # AstraZeneca, 2026-12-10: "level" between PhD and students
    az = check("We are looking for PhD level students majoring Computer Science, Data Science, Chemical Engineering or "
               "a related field.", title="Process Development AI & Data Science Engineering Intern")
    assert az.blocked and levels(az)["phd_only"] == "blocker"
    assert levels(check("Open to PhD-level candidates in Statistics.", title="Data Intern"))["phd_only"] == "blocker"
    assert "phd_only" not in levels(check("Master's or PhD level students in Computer Science.", title="ML Intern"))
    intuitive = check("Current enrollment in an Engineering (e.g., Biomedical, Electrical), Robotics, Computer Science, or "
                      "related degree-seeking program at the Doctorate level.", title="Reinforcement Learning Engineer Intern")
    assert intuitive.blocked and levels(intuitive)["phd_only"] == "blocker"  # Intuitive, 2026-12-31
    assert "phd_only" not in levels(check("Enrolled in a Computer Science program at the Master's or Doctorate level.",
                                          title="ML Intern"))
    # Intuitive, 2026-12-22: a pay sentence listing degrees doesn't open a PhD posting to master's students
    intuitive = check("Required Education and Training\n- Currently enrolled as a Ph.D Student in one of the computer "
                      "science, electrical engineering, biomedical engineering or equivalent.\nThe actual pay will be "
                      "determined based on the degree-seeking academic program (PhD, Master's, Bachelor's, etc).",
                      title="Computer Vision Software Engineering Intern")
    assert intuitive.blocked and levels(intuitive)["phd_only"] == "blocker"


def test_graduating_no_sooner_than_is_a_lower_bound() -> None:  # Micron, 2026-11-16
    micron = check("Must be graduating no sooner than September 2027.", title="Intern - Segment Marketing Data Analyst")
    assert micron.grad_date == "December 2027" and not micron.blocked


def test_graduates_ruled_out_before_a_date_set_a_lower_bound() -> None:  # Keysight, 2026-12-09: chose May 2027
    keysight = ("- Candidates who wish to be considered must be currently enrolled in an accredited college/university "
                "as of September 2027\n- Applicants who have graduated before September 2027 will not be considered "
                "unless they are starting a MS or PHD program after graduating\n")
    got = check(keysight, title="Machine Learning Engineer - Internship")
    assert got.grad_date == "December 2027" and not got.blocked
    late = check("Students graduating after May 2028 are not eligible.", title="Software Engineering Intern")
    assert late.grad_date == "May 2027" and not late.blocked
    # a plain "graduating before" is still an upper bound
    assert check("Must be graduating before September 2027.", title="Software Engineering Intern").grad_date \
        == "May 2027"


def test_graduates_ruled_out_in_a_month_leave_the_window_alone() -> None:  # PSEG, 2026-12-26: blocked Dec 2027
    pseg = ("The successful candidate(s) must be actively pursuing a bachelor's or master's degree from an accredited "
            "institution in Information Technology / Computer Science or a related field and graduating between "
            "December 2027 and May 2030. Students graduating in May/June 2027 are not eligible unless they are "
            "enrolling in a post-graduate degree program in the fall term of 2027.\n"
            "Compliance with the Department of Energy's regulation 10 CFR 810 is required.")
    got = check(pseg, title="Summer 2027 IT Intern - EAPS Integration")
    assert got.grad_date == "December 2027" and not got.blocked
    assert any(f.id == "export_control" for f in got.flags)


def test_slash_joined_seasons_make_one_window() -> None:  # Atoms, 2026-11-18
    atoms = check("Graduating in Summer/Fall/Winter 2027 or Spring/Summer 2028.",
                  title="Software Engineering Intern - 2027 Winter Term")
    assert atoms.grad_date == "December 2027" and not atoms.blocked  # May 2027 is before the window
    assert "Jun 2027 to Aug 2028" in atoms.grad_date_reason
    early = check("Graduating in Spring/Summer 2026.", title="Software Engineering Intern - 2027 Winter Term")
    assert levels(early)["grad_window"] == "blocker"


def test_or_joined_seasons_make_one_window() -> None:  # MongoDB, 2026-11-19: Spring 2028 was dropped
    mongodb = check("Have a minimum of one quarter/semester remaining in university studies after the internship "
                    "concludes. Graduation date in Fall 2027 or Spring 2028.",
                    title="2027 - AI and People Transformation Intern, NYC")
    assert mongodb.grad_date == "December 2027" and not mongodb.blocked
    assert "Sep 2027 to Jun 2028" in mongodb.grad_date_reason
    one = check("Graduation date in Fall 2027.", title="Software Engineering Intern")
    assert one.grad_date == "December 2027" and "Sep 2027 to Dec 2027" in one.grad_date_reason


def test_a_residency_requirement_is_a_note_and_or_later_graduation_blocks() -> None:  # Quest, ServiceNow, 2026-11-17
    quest = check("We are looking for interns who live in the Kansas City area.\nRequirements:\n- Must live in the Kansas "
                  "City or Rolla metro area\n- Must be pursuing a degree in Computer Science")
    assert levels(quest)["residency"] == "note" and not quest.blocked  # Vatsal, 2026-11-17: he can relocate
    assert "residency" not in levels(check("Candidates must reside in the United States."))
    assert "residency" not in levels(check("Must live in the Seattle area or be willing to relocate."))
    servicenow = check("Expected Masters graduation date of May 2028 or later.", title="Solution Engineer Intern")
    assert servicenow.blocked and "grad_window" in levels(servicenow)


def test_bare_citizenship_and_long_clearance_requirements_block() -> None:  # Technology Service Corp, 2026-11-17
    tsc = check("Required Qualifications\n- Coursework using C or C++.\n- U.S. citizenship.\n- Ability to obtain and "
                "maintain a U.S. Department of Defense Secret security clearance.", title="Software Engineer I")
    assert tsc.blocked and {"citizenship_required", "clearance_required"} <= set(levels(tsc))
    assert "citizenship_required" not in levels(check("We value U.S. citizenship education programs."))
    assert "clearance_required" not in levels(check("Ability to obtain results quickly is key."))


def test_eligibility_for_a_clearance_blocks() -> None:  # Applied Research Associates, 2026-11-22
    for text in ("Applicants selected will be subject to a government security investigation and must meet eligibility "
                 "requirements for obtaining a DoD Security Clearance.",
                 "Required Qualifications:\n- Eligibility to obtain a DoD security clearance, which includes U.S. "
                 "citizenship"):
        ara = check(text, title="Junior Software Developer")
        assert ara.blocked and levels(ara)["clearance_required"] == "blocker", text
    assert "clearance_required" not in levels(check("Check your eligibility to obtain a visa for travel."))


def test_a_polygraph_clearance_without_the_word_clearance_blocks() -> None:  # Freedom TSG, 2026-11-24
    freedom = check("Required Qualifications: TS/SCI with Full Scope Polygraph   A bachelor's degree in a technical "
                    "discipline and three (3) years of experience.", title="Junior Software Engineer 817")
    assert freedom.blocked and levels(freedom)["clearance_required"] == "blocker"
    assert "clearance_required" not in levels(check("TS/SCI with polygraph preferred but not required."))


def test_fully_cleared_individuals_is_a_clearance_requirement() -> None:  # Amentum, Hanover MD, 2026-11-24
    amentum = check("The DevOps team positions require fully cleared individuals with an extensive range of "
                    "experience and abilities to develop applications for Computer Network Operations.",
                    title="Software Engineer 1")
    assert amentum.blocked and levels(amentum)["clearance_required"] == "blocker"
    assert "clearance_required" not in levels(check("Our cleared and uncleared engineers work side by side."))


def test_a_clearance_label_naming_ts_sci_blocks() -> None:  # GRVTY, 2026-12-08
    grvty = check("What You Must Have   Clearance: Active TS/SCI with willingness to obtain CI Polygraph   "
                  "Education: Bachelor's Degree in STEM field or related experience", title="Junior Software Engineer")
    assert grvty.blocked and levels(grvty)["clearance_required"] == "blocker"
    assert "clearance_required" not in levels(check("An active Top Secret clearance is preferred."))
    assert "clearance_required" not in levels(check("We keep secrets management simple with Vault."))


def test_a_security_clearance_header_asking_ability_to_obtain_blocks() -> None:  # HII Mission Technologies, 2026-12-26
    hii = check("Required Travel: 0 - 10%  Employment Type: Part Time/Hourly/Non-Exempt   Security Clearance: Ability to "
                "Obtain    Level of Experience: Intern", title="Software Engineer Intern")
    assert hii.blocked and levels(hii)["clearance_required"] == "blocker"
    assert "clearance_required" not in levels(check("Security Clearance: None   Level of Experience: Intern"))


def test_a_program_that_excludes_an_advanced_degree_blocks() -> None:  # Allen Institute's ASPIRE year, 2026-12-26
    aspire = check("Must have completed a Bachelor's degree prior to the start of the program, and no earlier than "
                   "December 1, 2024, and must not have an advanced degree in field relevant to the role/project.",
                   title="ASPIRE Data Intern")
    assert aspire.blocked and levels(aspire)["no_advanced_degree"] == "blocker"
    plus = check("Pursuing an advanced degree is a plus. Master's students are welcome.", title="Data Intern")
    assert "no_advanced_degree" not in levels(plus)


def test_a_posting_in_another_country_is_blocked() -> None:  # GE Aerospace, 2026-11-17: "Remote, Germany"
    ge = check("This is a remote position open only to candidates who live in Germany.", location="Remote, Germany")
    assert ge.blocked and levels(ge)["outside_us"] == "blocker"
    asana = check("Join our Summer 2027 Engineering Internship Program.", location="Vancouver, BC")  # 2026-12-12
    assert asana.blocked and levels(asana)["outside_us"] == "blocker"
    assert any("Canada" in f.message for f in asana.flags if f.id == "outside_us")
    for place in ("Remote", "Boston, MA (New England)", "Albuquerque, New Mexico", "Poland, OH", "Poland, Ohio", "Remote - US or Canada",
                  "Toronto, Canada; New York, NY, United States", "Vancouver, WA", "Toronto, ON; Seattle, WA"):
        assert "outside_us" not in levels(check("Build data tools.", location=place)), place


def test_indefinite_work_authorization_blocks_a_visa_holder() -> None:  # Bosch, 2026-11-17
    bosch = check("Indefinite U.S. work authorized individuals only. Future sponsorship for work authorization "
                  "unavailable.")
    assert levels(bosch)["permanent_auth_required"] == "note" and not bosch.blocked  # Vatsal: apply anyway
    assert levels(check("Must be permanently authorized to work in the U.S."))["permanent_auth_required"] == "note"
    assert "permanent_auth_required" not in levels(check("You must be authorized to work in the U.S."))
    assert "permanent_auth_required" not in levels(check("Open to permanent residents and visa holders."))
    citizen = PROFILE.model_copy(deep=True)
    citizen.tier2.us_citizen_or_permanent_resident.value = "Yes"
    assert "permanent_auth_required" not in levels(check("Indefinite U.S. work authorized individuals only.",
                                                         profile=citizen))


def test_class_of_two_years_spans_both() -> None:  # Duetti, 2026-11-17: "Class of 2026 or 2027"
    duetti = check("Recent college graduate (Class of 2026 or 2027) or rising senior, with a degree in Computer Science.")
    assert "grad_window" not in [f.id for f in duetti.flags if f.level == "blocker"]
    assert duetti.grad_date == "December 2027"  # a Summer 2027 internship, inside the window
    only_2026 = check("Open to the Class of 2026.")
    assert "grad_window" in [f.id for f in only_2026.flags if f.level == "blocker"]


def test_a_bare_citizenship_item_with_a_reason_blocks() -> None:  # Amentum, 2026-11-17
    amentum = check("Required Qualifications\n- US Citizenship (due to project requirements)\n- Python")
    assert amentum.blocked and "citizenship_required" in levels(amentum)


def test_indefinite_right_to_work_and_not_eligible_for_sponsorship() -> None:  # S&P Global, Samsung, 2026-11-17
    sp = check("This role is limited to persons with indefinite right to work in the United States.")
    assert levels(sp)["permanent_auth_required"] == "note" and not sp.blocked
    samsung = check("This role is not eligible for immigration sponsorship.")
    assert levels(samsung)["no_sponsorship"] == "warning" and not samsung.blocked


def test_public_trust_blocks_a_recent_arrival() -> None:  # Laansu, 2026-11-18
    laansu = check("Public Trust Clearance: Must have lived in the US for at least 3 years to obtain a Public Trust "
                   "Clearance.")
    assert laansu.blocked and levels(laansu)["public_trust"] == "blocker"


@pytest.mark.parametrize("text", [
    # KBR's Trinzic, Sioux Falls, 2027-01-02: the same check in its own words
    "Three years of continuous residency in the U.S. for issuance of a Government Security credential",
    "Candidate must have three years of continuous residency in the U.S.",
    "Must have resided in the United States for three (3) of the last five (5) years.",
    "Applicants must have lived in the US for at least 3 years.",
    "You have lived continuously for the past 5 years in the United States.",
    "A minimum of 3 years of U.S. residency is required for a government badge.",
    "Continuous U.S. residency for the past five years is required.",
])
def test_years_of_us_residency_block_a_recent_arrival(text: str) -> None:
    e = check(text)
    assert e.blocked and levels(e)["us_residency"] == "blocker"


@pytest.mark.parametrize("text", [
    "You live in the United States and have 3+ years of experience with Python.",
    "Must reside in the U.S. and have at least 3 years of experience.",
    "At least 3 years of experience in the U.S. insurance market.",
    "Three years of residency in internal medicine.",
    "You have lived in the US for at least 1 year.",
    "Live in the US for tax purposes, with 5 years of sales experience.",
    "Join us: we have lived in Seattle for 10 years.",
])
def test_other_years_and_places_are_not_a_residency_rule(text: str) -> None:
    assert "us_residency" not in levels(check(text))


def test_a_june_to_august_date_range_is_a_summer_internship() -> None:  # Constellation, 2026-11-18
    constellation = check("The internship runs from June 7th, 2027 through August 13th, 2027.",
                          title="2027 IT Development Intern - San Diego, CA")
    assert constellation.grad_date == "December 2027"  # a Summer 2027 internship: back at school after
    # Akamai, 2026-12-15: the year comes first and the range reads "starts on ... and goes through ..."
    akamai = check("Our 2027 12-week intern program starts on May 24th and goes through August 13th. Interns are paid "
                   "through our managed service provider.", title="Intern - Product Management")
    assert akamai.grad_date == "December 2027"
    plan = check("Our 2027 hiring plan starts in May and runs through August for the team.", title="Software Engineer")
    assert plan.grad_date == "May 2027"  # no internship named in the sentence
    # Northwell, 2026-12-22: a comma after each month
    northwell = check("Schedule and Location:\nIn-person role; full-time hours\nDuration: June, 2027- August, 2027",
                      title="Software Engineer Intern, Urology")
    assert northwell.grad_date == "December 2027"


def test_rising_senior_and_bachelors_enrollment_wording_is_noticed() -> None:  # Attain Partners, 2026-11-18
    attain = check("An eight-week paid internship program onsite for undergraduate students who are rising seniors.\n"
                   "- Current enrollment in an accredited Bachelor's degree program")
    assert "undergrad" in " ".join(levels(attain))


def test_a_continuing_education_benefit_is_no_return_to_school() -> None:  # webAI, 2026-11-23
    from helper.eligibility import _RETURNING_RE

    assert not _RETURNING_RE.search("Benefits: 401k match, Flexible PTO Policy, Continuing education support")
    assert _RETURNING_RE.search("You must continue your studies after the internship.")
    # USAA's full-time role, 2026-12-08: a benefit, and a full-time role never asks him back to school
    usaa = "Our career path planning and continuing education assists employees with their professional goals."
    assert not _RETURNING_RE.search(usaa)
    full_time = check("Must be enrolled in a degree program and return to school after the program.",
                      title="Software Engineer I (Full-Time)")
    assert full_time.grad_date == "May 2027"


def test_the_title_s_season_beats_another_in_the_text() -> None:  # Lifeway, 2026-11-23
    from datetime import date

    from helper.eligibility import _season

    text = ("This intern supports UI improvements planned for Winter-Spring 2027. Program Duration: June 7 - August 11, "
            "2027 (11 weeks).")
    assert _season("Summer Internship | Front-End Engineer", text, date(2026, 11, 23)) == ("summer", 2027)
    assert _season("Summer Internship | Back-End", "We hire every summer.", date(2026, 11, 23)) == ("summer", 2027)
    assert _season("Software Engineer Intern - Summer 2027", text, date(2026, 11, 23)) == ("summer", 2027)
    assert _season("Spring 2027 Co-op", "Summer 2026 alumni say hi.", date(2026, 11, 23)) == ("spring", 2027)
    # AMD, 2026-11-24: "Spring/Summer 2027" co-op runs January to August, a summer term, so December 2027
    amd = "Spring/Summer 2027 Masters AI Rack/Cluster Design Engineering Co-Op"
    assert _season(amd, "Duration: January 25, 2027 to August 13, 2027", date(2026, 11, 24)) == ("summer", 2027)
    assert check("You are currently pursuing a Master's degree in Computer Science.", title=amd).grad_date == \
        "December 2027"


def test_dated_seasons_joined_by_a_slash_or_after_graduating_make_a_window() -> None:  # Illumio, 2026-11-23
    from helper.eligibility import _grad_window

    lo, hi, _ = _grad_window(["Currently enrolled in a full-time bachelors or masters Computer Science program with an "
                              "expected graduation date in Winter 2026/Spring 2027"])
    assert lo == (2026, 12) and hi == (2027, 6)  # May 2027 fits
    lo, hi, _ = _grad_window(["Currently pursuing a full-time Bachelor's or Master's in Computer Science, graduating "
                              "Winter 2027 or Spring 2028"])
    assert lo == (2027, 12) and hi == (2028, 6)  # December 2027 fits, May 2027 doesn't


def test_one_named_graduation_date_is_a_window() -> None:  # LexisNexis, 2026-11-30: built though only May 2028 fit
    from helper.eligibility import _grad_window

    lexis = ("Eligibility Requirements: Candidates must be currently enrolled undergraduate students with an expected "
             "graduation date of May 2028")
    assert _grad_window([lexis])[:2] == ((2028, 5), (2028, 5))
    assert levels(check(lexis, title="Product Management Intern- Insurance"))["grad_window"] == "blocker"
    assert _grad_window(["Expected graduation date: December 2027"])[:2] == ((2027, 12), (2027, 12))
    assert _grad_window(["Expected graduation date of December 2027 or later"])[:2] == ((2027, 12), None)
    assert _grad_window(["Graduation date of May 2027, December 2027 or May 2028"])[:2] == (None, None)  # a list


def test_months_joined_by_a_slash_are_a_graduation_window() -> None:  # Santander, 2026-12-21: built for December 2027
    from helper.eligibility import _grad_window

    santander = ("The 2027 Summer Internship Program is intended for undergraduate students with an anticipated "
                 "graduation date of May/ June 2028")
    assert _grad_window([santander])[:2] == ((2028, 5), (2028, 6))
    assert _grad_window(["An undergraduate student in a four-year program with an expected graduation date of "
                         "May/June 2028"])[:2] == ((2028, 5), (2028, 6))
    assert levels(check(santander, title="2027 Digital Product Management Summer Intern"))["grad_window"] == "blocker"
    fits = check("Expected graduation date of May/June 2027.", title="Software Engineering Intern")
    assert "grad_window" not in levels(fits) or levels(fits)["grad_window"] != "blocker"


def test_a_month_of_a_year_is_a_graduation_date() -> None:  # Staples, 2026-12-01: "May of 2028" read as no window
    from helper.eligibility import _grad_window

    staples = "You must be a student graduating in May of 2028."
    assert _grad_window([staples])[:2] == ((2028, 5), (2028, 5))
    assert levels(check(staples, title="Supply Chain Data & AI Intern"))["grad_window"] == "blocker"
    assert _grad_window(["graduating in Spring of 2027"])[:2] == ((2027, 3), (2027, 6))


def test_graduation_years_given_as_choices_are_joined() -> None:  # Smartsheet, 2026-12-07: read as Jan 2028 to Dec 2027
    from helper.eligibility import _grad_window

    pm = ("You are a rising senior (will graduate in 2028) or a recent graduate (graduated in 2027), in business, "
          "computer science, information systems, design, data science or a related field.")
    assert _grad_window([pm])[:2] == ((2027, 1), (2028, 12))
    assert "grad_window" not in levels(check(pm, title="Product Management Internship - AI Experiences Team"))
    swe = "Be a rising senior (will graduate in 2028) or a rising junior (will graduate in 2029)"
    assert _grad_window([swe])[:2] == ((2028, 1), (2029, 12))
    flags = check(swe, title="Software Engineering Internship, vsActual").flags
    assert [f.message for f in flags if f.id == "grad_window"][0].startswith("It wants graduation between Jan 2028")
    # dates that can all hold still narrow each other
    assert _grad_window(["Graduating in 2027, no later than June 2027"])[:2] == ((2027, 1), (2027, 6))


def test_graduates_sent_to_another_posting_and_the_start_date_set_no_window() -> None:  # Wolverine, 2027-01-01
    from helper.eligibility import _grad_window

    title = "Entry Level C++ Software Engineer (Spring 2027 Graduates)"
    text = ("This posting is specifically for candidates graduating in Spring 2027 (April to June), with an anticipated start "
            "date in Summer 2027.\nGraduating in December 2026 instead? Please apply to our Entry Level C++ Software Engineer "
            "(December 2026 Graduates) posting rather than this one.\nBachelor's or Master's Degree in Computer Science, "
            "graduating in Spring 2027 (April to June 2027).\nAvailable to begin full-time employment in summer 2027.")
    result = check(text, title=title)  # read as Jun 2027 to Dec 2026, which blocked it
    assert "grad_window" not in levels(result) and result.grad_date == "May 2027"
    assert _grad_window(["Graduating in May 2027 and starting full-time in August 2027"])[:2] == ((2027, 5), (2027, 5))
    assert _grad_window(["Graduating in December 2026? Apply to our New Grad 2026 role instead."])[:2] == (None, None)
    # the posting's own requirement still counts
    assert _grad_window(["You must graduate by June 2027 and start in July 2027"])[:2] == (None, (2027, 6))


def test_the_school_year_he_would_enter_is_no_graduation_date() -> None:  # Ralliant, 2027-01-01
    from helper.eligibility import _grad_window

    line = ("Currently pursuing a Bachelor's degree in Computer Science, entering your senior year in Fall 2027 (expected "
            "graduation in 2028).")
    assert _grad_window([line])[:2] == ((2028, 1), (2028, 12))  # read as Sep 2027 to Dec 2028
    assert levels(check(line))["grad_window"] == "blocker"
    codal = "Currently enrolled in a degree program in Computer Science and entering your final academic year in fall 2027"
    assert _grad_window([codal])[:2] == (None, None)


def test_a_line_that_only_says_citizen_or_permanent_resident_is_a_requirement() -> None:  # Ralliant, 2027-01-01
    text = "Location: Tektronix, Beaverton, OR (On-site)\n\nU.S. Citizen or Permanent Resident\n\nRole Summary\n"
    assert levels(check(text))["us_person_required"] == "blocker"
    # a question or a mention isn't
    assert "us_person_required" not in levels(check("Are you a U.S. citizen or permanent resident? Either way, apply."))


def test_graduation_dates_that_contradict_each_other_are_a_warning_never_a_blocker() -> None:  # 2027-01-01
    result = check("Graduating in 2028.\nExpected graduation date of May 2027.")
    assert levels(result).get("grad_window_unclear") == "warning" and "grad_window" not in levels(result)
    assert result.recommendation == "build" and result.grad_date == "December 2027"
    # one clear window he doesn't fit still blocks
    assert levels(check("Expected graduation date of May 2028.")).get("grad_window") == "blocker"


def test_a_month_or_seasons_list_runs_to_the_last_term() -> None:  # Voya, 2026-11-30: read as December 2026 only
    from helper.eligibility import _grad_window

    voya = "Applicants should be graduating with an undergraduate degree in December 2026 or spring or summer 2027."
    assert _grad_window([voya])[:2] == ((2026, 12), (2027, 8))  # May 2027 fits
    assert "grad_window" not in levels(check(voya, title="IM Entry Level Analyst Program"))


def test_a_summer_start_named_only_by_its_date_is_summer() -> None:  # Illumio and ASML, 2026-11-23
    from helper.eligibility import _season

    illumio = "THIS IS A 12 WEEK INTERNSHIP PROGRAM BEGINNING ON MAY 24TH 2027 OR JUNE 21ST 2027."
    assert _season("AI-Based Scale & Performance Test Automation Intern", illumio) == ("summer", 2027)
    asml = ("Must be available for 12 weeks for one of these sessions starting with the following dates: 6/2/2027 or "
            "6/14/2027")
    assert _season("Internship - Data Analyst", asml) == ("summer", 2027)
    assert _season("Data Analyst", "Start date: June 1, 2027. A full-time role.") == (None, None)  # not an internship
    # the month alone (Veolia, 2026-12-04): a summer internship, so December 2027
    veolia = "Ability to commit to a full-time, on-site internship starting in May 2027. Must be able to be on-site."
    assert _season("Manufacturing Software Engineer Intern", veolia) == ("summer", 2027)
    assert check(veolia, title="Manufacturing Software Engineer Intern").grad_date == "December 2027"
    assert _season("Data Analyst", "Start date: June 2027. A full-time role.") == (None, None)
    # a two-digit year (Sallie Mae, 2026-12-09): "starting 6/07/27" got the default May 2027
    sallie = "- Open to rising Seniors\n- Available to work up to 40 hours per week starting 6/07/27\n"
    assert _season("College Intern - Product Management Student Lending", sallie) == ("summer", 2027)
    assert check(sallie, title="College Intern - Product Management Student Lending").grad_date == "December 2027"
    assert _season("Data Analyst", "Starting 6/07/27. A full-time role.") == (None, None)


def test_a_student_named_by_the_graduation_month_is_a_window() -> None:  # Dollar Tree, 2027-01-01: listed as eligible
    from helper.eligibility import _grad_window

    words = ["May 2028 student pursuing a degree in Computer Science, Data Analytics or a related technical field."]
    assert _grad_window(words)[:2] == ((2028, 5), (2028, 5))
    assert _grad_window(["May 2028 graduation required."])[:2] == ((2028, 5), (2028, 5))
    # the co-op after the internship, not the internship
    assert _grad_window(["May 2028 graduation required for co-op eligibility."])[:2] == (None, None)
    assert _grad_window(["June 2027 students start with a week of training."])[:2] == (None, None)
    posting = "Dollar Tree internship, Summer 2027.\n- " + words[0]
    assert "grad_window" in levels(check(posting, title="Merchandising Intern, Summer 2027"))


def test_an_internship_that_names_only_its_months_is_a_summer_one() -> None:  # ASTM, 2027-01-01
    from helper.eligibility import _season

    astm = "Time Requirements & Compensation: 35 hours per week, June through August. Compensation: $20.00/Hour"
    assert _season("Intern, Additive Manufacturing Data Analyst", astm, date(2027, 1, 1)) == ("summer", 2027)
    assert _season("Data Intern", "Full-time, May - mid August, on site.", date(2026, 12, 1)) == ("summer", 2027)
    assert _season("Data Analyst", astm, date(2027, 1, 1)) == (None, None)  # not an internship
    assert _season("Data Intern", "You may work until August.", date(2027, 1, 1)) == (None, None)


@pytest.mark.parametrize("title", [
    "Markets Quantitative Analyst Summer Internship Program 2028 New York",  # Barclays, 2026-11-24
    "Software Engineer Intern (Summer 2028)",
    "Spring 2028 Co-op: Data Engineering",
])
def test_an_internship_term_after_his_graduation_is_blocked(title):
    e = check("Join our 10 week program. Target graduation within one year of the internship's end.", title=title)
    assert levels(e).get("term_after_graduation") == "blocker"
    assert e.recommendation != "build"


@pytest.mark.parametrize("title", [SUMMER, "Winter 2027 Co-op: Data Engineering", "Software Engineer Intern"])
def test_a_term_before_his_graduation_is_fine(title):
    assert "term_after_graduation" not in levels(check("Join our 10 week program.", title=title))


def test_degree_completed_between_window_blocks_a_later_graduate():
    """General Motors, 2026-11-24: 'Degree completed between May 2025 and August 2026, with availability to begin
    employment in 2026.'"""
    e = check("Degree completed between May 2025 and August 2026, with availability to begin employment in 2026.",
              title="Software Systems Engineer - Early Career")
    assert levels(e).get("grad_window") == "blocker"


def test_a_june_to_august_program_with_no_year_is_the_coming_summer() -> None:  # Cboe, 2026-11-24
    from datetime import date

    from helper.eligibility import _RETURNING_RE, _season

    text = ("To be eligible for this internship, applicants must be enrolled in a university or college program and "
            "should not be scheduled to graduate before December of the year in which the internship takes place. Our "
            "internship program runs from June to August and you will wrap up your internship with a final "
            "presentation.")
    assert _season("Software Engineer Intern (C++)", text, date(2026, 11, 24)) == ("summer", 2027)
    assert _RETURNING_RE.search(text)
    assert _season("Software Engineer", "Our busy season runs from June to August.", date(2026, 11, 24)) == (None, None)


def test_summers_with_no_season_named_and_project_interns_still_in_school() -> None:  # 2026-12-04
    from helper.eligibility import _employment

    today = date(2026, 12, 4)
    # First Financial Bank: "over an 11 week period (end of May through August )" got May 2027 (default)
    ffb = check("Through our robust internship program, you will be immersed into our culture over an 11 week period "
                "(end of May through August ) through a variety of professional development opportunities.",
                title="Intern, Advance Analytics & Product Delivery", today=today)
    assert (ffb.season, ffb.grad_date) == ("summer", "December 2027")
    # TerraPower: a table of start dates with no year
    tp = check("Our internships typically run between 12 and 15 weeks, depending on your availability. Please see the "
               "details below for start dates and duration.\nStart Date\nEnd Date 12 Weeks\nEnd Date 13 Weeks\n10-May\n"
               "30-Jul\n6-Aug\n24-May\n13-Aug\n7-Jun\n27-Aug\n21-Jun\n10-Sep", title="Digital Twin Developer Intern",
               today=today)
    assert (tp.season, tp.grad_date) == ("summer", "December 2027")
    # Live Nation: a "College Associate" summer program its posting calls full-time
    ln_text = ("The College Associate Program is a full-time, immersive experience designed to deliver real-world "
               "learning.\nProgram Dates: June 2 – August 13, 2027\nThis role will be based in the New York City office.")
    assert _employment("Product Management - Festiverse, College Associate", ln_text) == "internship"
    assert check(ln_text, title="Product Management - Festiverse, College Associate", today=today).grad_date == \
        "December 2027"
    # TikTok: a project internship "for current students who are not yet graduating"
    tt = check("Project Intern: for current students who are not yet graduating, looking to gain practical hands-on "
               "experience.", title="Product Operations Project Intern (Search Model Data) - 2027 Start", today=today)
    assert tt.grad_date == "December 2027"
    # a job's busy season, or a full-time role's start, stays as it was
    assert check("Our peak season runs from the end of May through August.", title="Data Analyst", today=today
                 ).grad_date == "May 2027"
    assert check("Start date: 10-May. A full-time role.", title="Software Engineer I", today=today).grad_date == \
        "May 2027"


def test_a_posting_that_calls_the_role_an_intern_is_an_internship() -> None:  # Trimble, 2026-12-16
    """"Software Product Manager (Summer 2027)" says "Intern" only in its text, and got May 2027 instead of a summer
    internship's December 2027."""
    from helper.eligibility import _employment

    trimble = ("Launch Your Career: Summer 2027 Software Product Management Intern\nTrimble is looking for a curious, "
               "proactive problem-solver to join our Business Transformation Team for Summer 2027!")
    assert _employment("Software Product Manager (Summer 2027)", trimble) == "internship"
    # an intern the candidate was, and words that only start with "intern", aren't this job
    assert _employment("Data Engineer", "Former interns are encouraged to apply.") == "unknown"
    assert _employment("Data Engineer", "Prior intern experience is a plus.") == "unknown"
    assert _employment("Data Engineer", "You'll build internal tools for international teams.") == "unknown"


def test_a_term_title_whose_intern_comes_late_is_an_internship() -> None:  # PACCAR, 2026-12-17
    """"Software Development - Summer 2027" says "Software Development Intern" only after 1,700 characters of the
    careers page and company blurb, and got May 2027 instead of a summer internship's December 2027."""
    from helper.eligibility import _employment

    blurb = "Search by Keyword\nApply now\n" + "PACCAR is a Fortune 500 company with a long history. " * 32
    paccar = blurb + "\nDynacraft is seeking a motivated Software Development Intern to join our team for Summer 2027!"
    assert len(blurb) > 1500
    assert _employment("Software Development - Summer 2027", paccar) == "internship"
    assert check(paccar, title="Software Development - Summer 2027").grad_date == "December 2027"
    # only a title naming a term reads that far, and an internship the candidate had still isn't this job
    assert _employment("Software Developer", paccar) == "unknown"
    assert _employment("Software Development - Summer 2027", blurb + "\nAny prior internship experience helps.") == \
        "unknown"


def test_internship_experience_asked_for_isnt_an_internship() -> None:  # Meyer Distributing, 2026-11-30
    from helper.eligibility import _employment

    meyer = "We are hiring immediately! Full-time role.\nPreferred:\n- Internship or project experience with web apps"
    assert _employment("Junior Full Stack Developer", meyer) == "full_time"
    assert _employment("Developer", "Prior internship experience preferred.") == "unknown"
    assert _employment("Junior Developer", "Prior internship experience preferred.") == "full_time"
    assert _employment("Data Analyst", "This summer internship runs 10 weeks.") == "internship"
    # a bank's summer program (TriState Capital, 2026-12-02)
    assert _employment("2027 TriState Capital - Enterprise Data Office Summer Associate - Pittsburgh, PA", "") == \
        "internship"
    assert _employment("2027 Investment Banking Summer Analyst", "") == "internship"
    assert _employment("Deep Learning Software Engineer - New College Grad 2027", "") == "full_time"  # NVIDIA
    assert _employment("Associate Equipment Software Engineer (Early Career / New Graduate)",
                       "Whether your experience comes from coursework, internships, personal projects") == "full_time"
    # Nike (2026-12-03): a level title, and internships named only as ways to show the skills
    nike = ("Senior Software I - CP&I WHO WE ARE LOOKING FOR We're looking for an entry-level Software Engineer. "
            "WHAT YOU BRING Bachelor's degree in Computer Science or a related field, or equivalent coursework, "
            "bootcamp, internship, or personal projects that show you can learn technical work 0-2+ years of "
            "professional software development experience (internships, side projects )")
    assert _employment("Software Engineer I", nike) == "full_time"
    assert _employment("Software Engineer", nike) == "full_time"  # the text alone: entry-level
    assert _employment("Data Analyst 1", "") == "full_time"
    assert _employment("Software Engineer Intern I", "") == "internship"  # the title's intern still decides
    assert _employment("Engineer in Training", "This internship runs 12 weeks.") == "internship"


def test_a_window_counted_in_months_from_today() -> None:  # Intel's Automation and ServiceNow Intern, 2026-12-02
    text = "Minimum Qualifications\n- Expected graduation date within the next 12-24 months."
    intel = check(text, title="Automation and ServiceNow - Intern", today=date(2026, 12, 2))
    assert intel.grad_date == "December 2027" and not intel.blocked  # May 2027 is too soon, December 2027 fits
    assert check(text, title="Automation and ServiceNow - Intern", today=date(2026, 3, 1)).grad_date == "May 2027"
    soon = check("Graduating within the next 6 months.", title="Data Intern", today=date(2026, 12, 2))
    assert soon.grad_date == "May 2027" and not soon.blocked  # only an upper bound
    late = check("Expected graduation within the next 3 months.", title="Data Intern", today=date(2026, 12, 2))
    assert late.blocked and levels(late)["grad_window"] == "blocker"


def test_opt_named_in_immigration_support_or_includes_lists_blocks() -> None:  # AmFam, DataLab, USAA, 2026-12-08
    amfam = check("Please note that this position is not eligible for visa sponsorship now or in the future. This "
                  "includes H-1B sponsorship, as well as any candidates currently requiring or anticipated to require "
                  "OPT, CPT, or STEM OPT extension sponsorship.", title="Associate Data & AI Governance Specialist")
    assert amfam.blocked and levels(amfam)["visa_excluded"] == "blocker"
    datalab = check("At this time, DataLab USA will not sponsor a new applicant for employment authorization, or offer "
                    "any immigration related support for this position (i.e. H1B, F-1 OPT, F-1 STEM OPT, F-1 CPT, J-1).",
                    title="Programmer Analyst")
    assert datalab.blocked and levels(datalab)["visa_excluded"] == "blocker"
    usaa = check("Please do not apply for this role if at any time (now or in the future) you will need immigration "
                 "support (i.e., H-1B, TN, STEM OPT Training Plans, etc.).", title="Quantitative Risk Analyst I")
    assert usaa.blocked and levels(usaa)["visa_excluded"] == "blocker"
    # support that is offered, or a list naming no student status, doesn't block
    ok = check("We do not sponsor H-1B, but immigration support (e.g., STEM OPT training plans) is available.")
    assert "visa_excluded" not in levels(ok)
    assert "visa_excluded" not in levels(check("We will not offer immigration support (e.g., H-1B or TN) for this role."))
    assert "visa_excluded" not in levels(check("This role is not eligible for visa sponsorship. This includes H-1B."))


def test_cpt_opt_named_after_e_g_in_an_includes_sentence_blocks() -> None:  # Zions Bancorporation, 2026-12-24
    zions = check("Zions Bancorporation's Internship and Banker Development Program positions are not eligible for "
                  "employment visa sponsorship (e.g., H-1B visa). This includes, for example, situations where a "
                  "candidate may have temporary work authorization while enrolled in school or upon graduation (e.g., "
                  "CPT, OPT) but would need H-1B visa sponsorship within a few years of employment in order to maintain "
                  "employment eligibility.", title="Intern- Software Engineer")
    assert zions.blocked and levels(zions)["visa_excluded"] == "blocker"
    welcome = check("Visa sponsorship is not available. This includes, e.g., H-1B; students on CPT or OPT are welcome.")
    assert "visa_excluded" not in levels(welcome)


def test_opt_listed_with_h1b_after_a_without_sponsorship_rule_blocks() -> None:  # Allianz, 2026-12-11
    allianz = check("Candidates must be legally authorized to work in the U.S. without requiring immigration sponsorship "
                    "now or in the future. This includes holders of H-1B, H4, L-1, L-2, TN, OPT, CPT, and other "
                    "nonimmigrant visas.", title="Data Science Intern")
    assert allianz.blocked and levels(allianz)["visa_excluded"] == "blocker"
    # a list that counts OPT among those who qualify, or names no sponsored visa beside it, stays open
    welcome = check("You must be authorized to work without sponsorship. This includes students on OPT or CPT.")
    assert "visa_excluded" not in levels(welcome)
    authorized = check("Candidates must be authorized to work without requiring sponsorship. This includes holders of "
                       "H-1B visas.")
    assert "visa_excluded" not in levels(authorized)


def test_no_sponsorship_for_student_visas_regardless_of_cpt_or_opt_blocks() -> None:  # Bloom Energy, 2026-12-14
    bloom = check("Visa Sponsorship. Bloom Energy is unable to provide VISA sponsorship to interns or new grad hires on an "
                  "F-1, J-1 or other visa for this position, regardless of CPT or OPT status.",
                  title="Procurement Data Analyst Intern")
    assert bloom.blocked and levels(bloom)["visa_excluded"] == "blocker"
    # "regardless" about something else leaves a plain no-sponsorship warning
    other = check("We are unable to sponsor visas for this role, regardless of location. Students on OPT are welcome.")
    assert "visa_excluded" not in levels(other)


def test_unsupported_work_visas_that_name_no_student_status_stay_a_warning() -> None:  # iA's wording, 2026-12-25
    work = check("We will not provide support for or sponsor work authorization or visas for this role, including but "
                 "not limited to H-1B, TN or O-1. Students on OPT are welcome.")
    assert "visa_excluded" not in levels(work)


def test_grad_dates_and_a_start_named_by_two_days_are_read() -> None:  # Boston Scientific, 2026-12-08
    bsc = check("* Current rising junior (grad dates between Dec 2027 - May 2029) * Working towards a Bachelors degree "
                "in Computer Science, Software or Computer Engineering. * Must be able to start internship on May 17th "
                "or 24th, 2027 and work for 12 weeks", title="Software Engineer Intern")
    assert (bsc.season, bsc.season_year) == ("summer", 2027)
    assert bsc.grad_date == "December 2027"


def test_program_dates_late_in_the_posting_and_a_stale_season_year() -> None:  # Foot Locker, 2026-12-14
    filler = "Interns build real features with the mobile team and learn from mentors. " * 70
    ios = check(f"About the Internship Program. {filler}\nProgram Logistics\n- Program duration: June 7 - August 13, "
                "2027\n- Program length: 10 weeks", title="Technology, IOS Mobile Engineering - Intern")
    assert (ios.season, ios.season_year) == ("summer", 2027)
    assert ios.grad_date == "December 2027"
    # a leftover "Summer 2022" in the company blurb isn't this program's term
    genai = check(f"Foot Locker wears cool kicks to work every day! Internships are available for Summer 2022. {filler}"
                  "\n- Program duration: June 7 - August 13, 2027", title="Technology, GenAI & Automation - Intern")
    assert (genai.season, genai.season_year) == ("summer", 2027)
    assert genai.grad_date == "December 2027"


def test_twelve_weeks_from_april_may_or_june_is_a_summer_internship() -> None:  # ZOLL, 2026-12-18
    zoll = check("Learn how the technologies work within a business. The duration of the internship will be around 12 "
                 "weeks from April/May/June 2027.", title="IT Application Intern")
    assert (zoll.season, zoll.season_year, zoll.grad_date) == ("summer", 2027, "December 2027")
    # a full-time role that merely starts then isn't an internship
    job = check("The role starts 12 weeks from May 2027 for new graduates.", title="Software Engineer I")
    assert job.grad_date == "May 2027"


def test_a_form_question_that_rules_out_f1_students_is_a_blocker() -> None:
    # GreenLancer (2026-12-17): the description asked only for permanent authorization (a note), and the exclusion sat
    # in the form's own work authorization questions, which helper filled by its usual rules
    from helper.models import FormQuestion

    def form(*labels: str) -> Eligibility:
        qs = [FormQuestion(field_name=f"q{i}", label=label, type="radio", required=True, options=["Yes", "No"])
              for i, label in enumerate(labels)]
        job = Job(company="Acme", role_title=SUMMER, description_text="Build web apps in Python. " * 10,
                  source="jd_file", fetched_at="2026-11-14", questions=qs)
        return check_eligibility(job, CFG, caps=CAPS, applications=[], profile=PROFILE, today=TODAY)

    greenlancer = form("Are you legally authorized to work in the U.S.? Candidates must be permanently authorized to "
                       "work in the U.S., on an ongoing basis, and without sponsorship now or in the future. You are "
                       "likely NOT eligible for this position if you currently hold one of the following work "
                       "authorizations: F-1 Visa (OPT/STEM POT), OPT EAD, H-1B Visa, H-4 EAD, TN Visa, O-1, L-1, E-2.")
    assert levels(greenlancer)["visa_excluded"] == "blocker" and greenlancer.recommendation == "skip_and_ask"
    assert "form's own questions" in next(f.message for f in greenlancer.flags if f.id == "visa_excluded")
    # the usual questions about sponsorship, CPT or OPT rule nobody out, and add no warning either
    usual = form("Will you now or in the future require sponsorship for employment visa status (e.g., H-1B)?",
                 "Do you now, or will you in the future, require sponsorship (including CPT/OPT/STEM OPT)?",
                 "Are you currently on an F-1 visa with OPT or CPT work authorization?",
                 "Will you require visa sponsorship? We do not sponsor visas.")
    assert levels(usual) == {"grad_date": "note"}
    # OTTO Engineering (2026-12-18): the government-contracts rule sat in a required form question only
    otto = form("Pursuant to OTTO's government contracts, applicants must be (a) a U.S. citizen, (b) a U.S. permanent "
                "resident, or (c) a 'protected person' as defined by 8. U.S.C. \u00a7 1324b(a)(3).")
    assert levels(otto)["us_person_required"] == "blocker" and otto.recommendation == "skip_and_ask"
    # asking which one he is rules nobody out
    asked = form("Are you a U.S. citizen, a U.S. permanent resident, or a protected person?",
                 "Are you a U.S. citizen or permanent resident?")
    assert "us_person_required" not in levels(asked)
    # Shield AI (2026-12-22): an optional form question said the role needs a Secret clearance and U.S. citizenship
    shield = form("This position requires an Active or the eligibility to obtain a U.S. DoW Secret Security Clearance "
                  "(U.S. Citizenship Required).")
    assert levels(shield)["citizenship_required"] == "blocker" and levels(shield)["clearance_required"] == "blocker"
    # questions about his own status state no rule
    own = form("Are you a U.S. citizen?", "Do you currently hold an active security clearance?",
               "Do you require sponsorship to work in the U.S.?")
    assert not {"citizenship_required", "clearance_required"} & set(levels(own))


def test_an_associate_s_or_bachelor_s_and_company_sponsorship_are_noted() -> None:  # Regal Rexnord, 2026-12-17
    """"Currently pursuing an Associate's or Bachelor's degree" and "without requiring company sponsorship to obtain or
    keep U.S. work authorization" gave neither note."""
    regal = levels(check("Currently pursuing an Associate's or Bachelor's degree in Computer Science or a related field."
                         "\nCandidates must be eligible to work in the United States without requiring company "
                         "sponsorship to obtain or keep U.S. work authorization.", title="Information Technology Co-Op"))
    assert regal["undergrad_only"] == "note" and regal["no_sponsorship"] == "warning"
    # a Master's beside them still welcomes graduate students
    both = levels(check("Currently pursuing an Associate's or Bachelor's or Master's degree in Computer Science."))
    assert "undergrad_only" not in both


def test_a_2027_internship_with_no_term_named_graduates_in_december() -> None:  # Roblox, 2026-12-17
    """"[2027] Analytics Data Product Intern" names no term, and got May 2027, graduating before a summer internship."""
    text = "Possess or pursuing a Bachelor's or Master's degree in Computer Science, Statistics, or Data Science."
    roblox = check(text, title="[2027] Analytics Data Product Intern")
    assert roblox.grad_date == "December 2027"
    assert "a 2027 internship with no term named" in next(f.message for f in roblox.flags if f.id == "grad_date")
    # a full-time 2027 role, an internship with no year, and a named spring term keep May 2027
    assert check(text, title="[2027] Software Engineer, Early Career").grad_date == "May 2027"
    assert check(text, title="Analytics Data Product Intern").grad_date == "May 2027"
    assert check(text + "\nThis internship runs in Spring 2027.", title="[2027] Analytics Intern").grad_date == "May 2027"
    # the posting's window still decides first
    assert check(text + "\nYou must graduate between December 2026 and June 2027.",
                 title="[2027] Analytics Data Product Intern").grad_date == "May 2027"
    # a title naming its months has a term: State Street's January to June internships keep May 2027 (2026-12-18)
    assert check(text, title="Software Engineering Intern - Full-time Internship (Jan - June 2027)").grad_date == \
        "May 2027"


def test_a_posting_closed_to_existing_visa_holders_excludes_him() -> None:  # Daimler Truck, 2026-12-18
    """"This position is not open for Visa sponsorship or to existing Visa holders" got no flag at all."""
    e = check("This position is not open for Visa sponsorship or to existing Visa holders.", title="Junior Developer")
    assert levels(e)["visa_excluded"] == "blocker" and e.blocked
    assert "visa_excluded" not in levels(check("Visa holders are welcome to apply.", title="Junior Developer"))


def test_the_internship_s_dates_beside_an_offer_upon_graduation_are_no_window() -> None:  # Teleflex, 2026-12-19
    teleflex = check("This internship runs full-time over the Summer (May 2027 - August 2027), with strong potential "
                     "for part-time extension through the Fall semester and full-time offer upon graduation for "
                     "candidates who demonstrate strong performance. Currently pursuing a Bachelor's or Master's degree "
                     "in Computer Science, with at least one academic term remaining after the internship.")
    assert teleflex.grad_date == "December 2027"
    assert "grad_window" not in levels(teleflex)
    # a real window in the same sentence as "upon graduation" still counts
    window = check("Must graduate between May 2027 and August 2027 and start full-time upon graduation.")
    assert window.grad_date == "May 2027"
