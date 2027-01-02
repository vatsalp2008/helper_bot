"""Which system a posting link belongs to."""

from helper.ats import detect_ats, site_job_key


def test_sap_s_own_career_site_is_successfactors() -> None:  # SAP iXp internship, 2026-11-23
    url = ("https://careers.sap.com/job/Alpharetta-SAP-iXp-Intern-Digital-Value-Advisory-GA-30009/1389644833/"
           "?locale=en_US")
    assert detect_ats(url) == "successfactors"
    assert detect_ats("https://jobs.sap.com/job/Newtown-Square-Intern/123/") == "successfactors"
    assert detect_ats("https://career5.successfactors.eu/career?company=x") == "successfactors"
    assert detect_ats("https://www.sap.com/products.html") == "unknown"  # SAP's other pages aren't job sites


def test_oracle_on_a_company_domain_is_oracle() -> None:  # Dell, 2026-11-23
    dell = "https://enterpriseplatform.dell.com/hcmUI/CandidateExperience/en/sites/careers/job/R271283/?utm_medium=x"
    assert detect_ats(dell) == "oracle"
    assert detect_ats("https://hdhl.fa.us6.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/1009005") \
        == "oracle"
    assert detect_ats("https://www.dell.com/en-us/shop") == "unknown"


def test_ukg_postings_on_one_board_are_different_links() -> None:  # CoServ, 2026-12-23
    from helper.ats import normalize_url
    board = "https://recruiting2.ultipro.com/DEN1011DCEC/JobBoard/2615a3dd-3aa5-47ba-9a80-f7725d698200/OpportunityDetail"
    swe = normalize_url(f"{board}?opportunityId=31b9ba4d-8cea-43a7-b825-09cc347d1d2b")
    bsa = normalize_url(f"{board}?opportunityId=195ae250-4c31-46af-90d9-8bf2b3e14614")
    assert swe != bsa
    assert swe == normalize_url(f"{board.lower()}?opportunityId=31b9ba4d-8cea-43a7-b825-09cc347d1d2b&source=LinkedIn")


def test_avature_postings_on_one_site_are_different_links() -> None:  # Siemens, 2026-12-23
    from helper.ats import normalize_url
    site = "https://jobs.siemens.com/en_US/externaljobs/ApplicationMethods"
    assert normalize_url(f"{site}?folderId=531804") != normalize_url(f"{site}?folderId=531925")


def test_pages_that_name_the_job_outside_the_path_are_different_links() -> None:  # Point72, 2027-01-01
    """One known Point72 job hid its 14 others, and one known employer on Taleo Business Edition everyone else there."""
    from helper.ats import normalize_url
    p72 = "https://careers.point72.com/CSJobDetail"
    swe = normalize_url(f"{p72}?jobName=quantitative-software-developer-intern&jobCode=CSS-0011537&utm_source=x")
    assert swe == normalize_url(f"{p72}?jobName=other-text&jobCode=CSS-0011537&location=New%20York&retURL=/Search")
    assert swe != normalize_url(f"{p72}?jobName=data-engineer&jobCode=CSS-0012952")
    tbe = "https://phf.tbe.taleo.net/phf01/ats/careers/requisition.jsp"
    assert normalize_url(f"{tbe}?cws=45&org=MGE&rid=2158") != normalize_url(f"{tbe}?cws=51&org=ACME&rid=2158")
    for page, key in (("https://careers.qualcomm.com/careers/job", "pid"), ("https://www.indeed.com/viewjob", "jk"),
                      ("https://superhuman.com/company/careers/jobs", "ashby_jid"),
                      ("https://secure4.saashr.com/ta/6014154.careers", "ShowJob"),
                      ("https://secure.dc4.pageuppeople.com/apply/823/aw/applicationForm/initApplication.asp", "lJobID")):
        assert normalize_url(f"{page}?{key}=446720740529") != normalize_url(f"{page}?{key}=446720741668"), page
    # the job in the fragment: RippleHire, JobDiva
    ripple = "https://usource.ripplehire.com/candidate/?token=8YxW"
    assert normalize_url(f"{ripple}#detail/job/56559") != normalize_url(f"{ripple}&lang=en&source=X#detail/job/56363")
    assert normalize_url(f"{ripple}#detail/job/56559") == normalize_url(f"{ripple}&lang=en#detail/job/56559")


def test_a_partner_id_on_a_link_that_names_its_job_does_not_count() -> None:
    from helper.ats import normalize_url
    link = "https://careers.example.com/job/446720740529/software-engineer-intern"
    assert normalize_url(link) == normalize_url(f"{link}?pid=99&org=partner&rid=7#apply")
    assert normalize_url(f"{link}#/jobs/12345") == normalize_url(link)


def test_avature_job_ids_match_across_link_forms() -> None:  # University of Phoenix, 2026-12-23
    from helper.ats import job_id_from_url
    assert job_id_from_url("https://uop.avature.net/careers/JobDetail/26122") == "26122"
    assert job_id_from_url("https://uop.avature.net/careers/ApplicationMethods?jobId=26122") == "26122"
    assert job_id_from_url("https://jobs.siemens.com/en_US/externaljobs/ApplicationMethods?folderId=531926") is None  # not avature.net


def test_adp_links_name_their_job_once() -> None:  # iA, 2026-12-25: its Nov 20 postings came back as new
    from helper.ats import job_id_from_url, normalize_url
    wfn = "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid=93fdfc70-37a2-4cde"
    old, new = f"{wfn}&jobId=9200936414429_1", f"{wfn}&jobId=9200936414429_1&requisitionId=9200936414429_1"
    assert normalize_url(old) == normalize_url(new)
    assert normalize_url(old) != normalize_url(f"{wfn}&jobId=9200936413732_1")
    assert job_id_from_url(new) == "9200936414429_1"
    assert job_id_from_url("https://myjobs.adp.com/bradycorp/cx/job-details?reqId=5001242071800") == "5001242071800"


def test_a_posting_s_own_labelled_id_is_read_from_its_text() -> None:  # Siemens, 2026-12-25
    from helper.ats import text_job_id
    assert text_job_id("Mason, OH\nReq ID: 531443\nHybrid") == "531443"
    assert text_job_id("Student (Not Yet Graduated)\nJob ID\n531443") == "531443"
    assert text_job_id("job requisition id R035782") == "r035782"
    assert text_job_id("Requisition #: COOPP001495") == "coopp001495"
    assert text_job_id("Requisition ID: 2082") is None  # too short to tell companies apart
    assert text_job_id("Our job is to help you grow. Number one in service.") is None


def test_ibm_openings_are_yours_to_apply_with_helper_assist() -> None:
    # Vatsal, 2026-12-26: "put all IBM openings in helper assist" (its dropdown searches never answer helper's window)
    import pytest

    from helper.adapters import adapter_for, generic
    from helper.errors import NeedsUser
    from helper.find import YOU_APPLY

    url = "https://careers.ibm.com/en_US/careers/JobDetail?jobId=130876"
    assert detect_ats(url) == "ibm" and detect_ats("https://ibmglobal.avature.net/en_US/careers/x") == "ibm"
    assert detect_ats("https://siemens.avature.net/en_US/careers/x") == "avature"
    assert "ibm" in YOU_APPLY
    assert adapter_for(url, purpose="resume") is generic  # the posting is still read for the resume
    with pytest.raises(NeedsUser, match="helper assist"):
        adapter_for(url)


def test_yc_and_wellfound_postings_have_one_link_each() -> None:  # Vatsal, 2026-12-29
    from helper.ats import clean_url, job_id_from_url, normalize_url

    yc = "https://www.ycombinator.com/companies/quillo/jobs/Ab1Cd-software-engineer-intern"
    assert detect_ats(yc) == detect_ats("https://www.workatastartup.com/jobs/48213") == "yc"
    assert clean_url(yc + "/apply?utm_source=list#top") == yc
    assert clean_url("http://ycombinator.com/companies/quillo/jobs/Ab1Cd-software-engineer-intern/") == yc
    assert clean_url("https://workatastartup.com/jobs/48213/?ref=feed") == "https://www.workatastartup.com/jobs/48213"
    assert job_id_from_url("https://www.workatastartup.com/jobs/48213") == "48213"  # YC's own posting number
    assert job_id_from_url(yc) is None  # compared by its link
    wf = "https://wellfound.com/jobs/3141592-software-engineer-intern"
    assert detect_ats(wf) == detect_ats("https://wellfound.com/company/quillo/jobs/3141592-x") == "wellfound"
    assert clean_url("https://www.wellfound.com/company/quillo/jobs/3141592-software-engineer-intern?utm_x=1") == wf
    assert job_id_from_url("https://wellfound.com/company/quillo/jobs/3141592-x") == job_id_from_url(wf) == "3141592"
    assert normalize_url(clean_url(wf + "/")) == normalize_url(wf)
    # their other pages aren't postings: still the site (never filled), but not cleaned as a posting
    assert detect_ats("https://www.ycombinator.com/companies/quillo") == "yc"
    assert clean_url("https://www.ycombinator.com/companies/quillo?tab=jobs") == \
        "https://www.ycombinator.com/companies/quillo?tab=jobs"


def test_a_dover_job_is_named_by_its_id_under_every_link() -> None:  # Avary.ai, Zingage, 2026-12-31
    from helper.ats import job_id_from_url

    job = "11111111-2222-3333-4444-555555555555"
    for url in (f"https://app.dover.io/apply/job/{job}/", f"https://app.dover.com/apply/Acme%20Voice/{job}?rs=42706078"):
        assert (detect_ats(url), job_id_from_url(url)) == ("dover", job), url


def test_a_job_on_a_company_s_own_site_has_one_name_whatever_the_link() -> None:  # 2027-01-02
    """Amazon, Google and Microsoft number their postings, and a link may carry the title after the number or not."""
    amazon = {site_job_key(u) for u in (
        "https://www.amazon.jobs/en/jobs/10123456", "https://amazon.jobs/en/jobs/10123456/software-intern-2027?ref=x",
        "https://www.amazon.jobs/jobs/10123456/", "https://atoz.amazon/en-us/jobs/job/10123456")}
    assert amazon == {"amazon#10123456"}
    google = {site_job_key(u) for u in (
        "https://www.google.com/about/careers/applications/jobs/results/78703249065943750",
        "https://www.google.com/about/careers/applications/jobs/results/78703249065943750-software-engineer?q=intern",
        "https://careers.google.com/jobs/results/78703249065943750-software-engineer/")}
    assert google == {"google#78703249065943750"}
    microsoft = {site_job_key(u) for u in (
        "https://apply.careers.microsoft.com/careers/job/1970393556999999",
        "https://apply.careers.microsoft.com/careers/job/1970393556999999?domain=microsoft.com")}
    assert microsoft == {"microsoft#1970393556999999"}
    # pages that name no job, and a number on any other site, have no such name
    for url in ("https://www.amazon.jobs/en/search?base_query=intern", "https://www.amazon.com/dp/1012345678",
                "https://www.google.com/about/careers/applications/jobs/results/?q=intern",
                "https://www.example.com/en/jobs/10123456/software-intern", "", None):
        assert site_job_key(url) == ""
