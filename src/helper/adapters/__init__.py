"""Which adapter handles a posting link (spec 10.2), and the sites helper refuses or leaves to Vatsal."""

from __future__ import annotations

from types import ModuleType

from ..ats import detect_ats
from ..errors import NeedsUser

# SuccessFactors left this list on 2026-12-03 (Vatsal: "yes build successfactors support")
MANUAL = {"smartrecruiters": "SmartRecruiters", "taleo": "Taleo",
          "ukg": "UKG",  # UKG Pro (recruiting.ultipro.com): Apply needs an account (CAS, Melaleuca, 2026-11-20)
          # its Apply asks to sign in or register first (Twenty-Six Defense, WoodmenLife, Hightower, Forj, 2026-12-31)
          "dayforce": "Dayforce",
          # the form on ADP's job page is its "Join Our Talent Community" sign-up, not the application, and helper
          # doesn't know its Apply steps yet (Milwaukee Bucks, Maya Hotels, 2026-12-20)
          "adp": "ADP Workforce Now",
          # its school, university and how-did-you-hear lists stay on "Searching…" in helper's window (2026-12-26)
          "ibm": "IBM",
          # a three-page wizard whose radio questions helper's form reader doesn't see (ETC, Americo, TetraMem,
          # Identity Digital, 2026-12-26)
          "clearcompany": "ClearCompany",
          # Vatsal, 2026-12-29: "do steps 1 and 2 for now, skip the platform filling". helper reads their postings for
          # `helper resume` (Wellfound only from a pasted description) and never signs in or fills there
          "yc": "Work at a Startup (YC)", "wellfound": "Wellfound"}
RESUME_ONLY = ("yc", "wellfound")  # `helper apply` builds the resume and cover letter only, then `helper assist`


def adapter_for(url: str, purpose: str = "apply") -> ModuleType:
    """The adapter for a posting link. `purpose` "resume" only reads the posting (no form), so sites helper never
    fills can still give their job description for a resume and cover letter."""
    from . import ashby, generic, greenhouse, handshake, icims, lever, oracle, successfactors, workday

    ats = detect_ats(url)
    if handshake.parse_ref(url):  # read and filled in the university browser he signed in to; Submit is his (2027-01-02)
        return handshake
    if ats == "greenhouse" or greenhouse.parse_ref(url):
        return greenhouse
    if ats == "lever" and lever.parse_ref(url):
        return lever
    if (ats == "ashby" and ashby.parse_ref(url)) or "ashby_jid=" in url:
        return ashby
    if workday.parse_ref(url):
        return workday
    if icims.parse_ref(url):
        return icims
    if oracle.parse_ref(url):  # Oracle's Candidate Experience, page by page (2026-11-19)
        return oracle
    if successfactors.parse_ref(url):  # SuccessFactors, or a career site tagged ?ats=successfactors (2026-12-03)
        return successfactors
    if ats == "workday":
        raise NeedsUser("This Workday link isn't a job posting (it should contain /job/<location>/<title>_<id>). Open "
                        "the posting on Workday and use that link.")
    if ats == "handshake":
        raise NeedsUser("This Handshake link isn't a job posting (it should contain /jobs/<number>). Open the posting on "
                        "Handshake and use that link.")
    if ats == "linkedin":
        raise NeedsUser("helper never automates LinkedIn Easy Apply (rule 7). Find this job on the company's own careers "
                        "page and use that link. If you want, I can read the job description from this posting so the "
                        "resume can still be built: `helper resume --jd-file ...`.")
    if ats in MANUAL:
        if purpose == "resume" and ats in RESUME_ONLY:  # plain requests, never a browser
            from . import wellfound, yc

            return yc if ats == "yc" else wellfound
        if purpose == "resume":
            from . import smartrecruiters

            if smartrecruiters.parse_ref(url):  # its pages turn helper's browser away; its public API doesn't
                return smartrecruiters
            return generic  # the posting page is public: read its job description
        raise manual_stop(MANUAL[ats], url)
    return generic  # anything else: the best-effort adapter, which always stops before Submit


def manual_stop(site: str, url: str) -> NeedsUser:
    why = ("the form on ADP's job page is its \"Join Our Talent Community\" sign-up, not the application, and helper "
           "doesn't know ADP's Apply steps yet" if site == "ADP Workforce Now" else
           "IBM's site doesn't answer its dropdown searches (school, university, how you heard) in helper's window, so "
           "the form can't be finished there (Vatsal, 2026-12-26: IBM openings go to `helper assist`)" if site == "IBM"
           else
           "its application is a three-page wizard whose questions helper's form reader doesn't read yet"
           if site == "ClearCompany" else
           "helper never signs in to or fills Work at a Startup or Wellfound (Vatsal, 2026-12-29)"
           if site in (MANUAL["yc"], MANUAL["wellfound"]) else
           "they need an account at each company, and helper never creates one there (rule 8; the account exceptions "
           "cover Workday, iCIMS and SuccessFactors only)")
    return NeedsUser(f"helper doesn't fill {site} applications: {why}. Apply in your own browser. "
                     f"helper still builds the tailored resume and cover letter from this posting: `helper resume {url}`. "
                     "After you apply, `helper mark <id> applied` logs it.")
