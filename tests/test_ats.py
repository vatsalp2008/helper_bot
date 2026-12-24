"""Which system a posting link belongs to."""

from helper.ats import detect_ats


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


def test_avature_job_ids_match_across_link_forms() -> None:  # University of Phoenix, 2026-12-23
    from helper.ats import job_id_from_url
    assert job_id_from_url("https://uop.avature.net/careers/JobDetail/26122") == "26122"
    assert job_id_from_url("https://uop.avature.net/careers/ApplicationMethods?jobId=26122") == "26122"
    assert job_id_from_url("https://jobs.siemens.com/en_US/externaljobs/ApplicationMethods?folderId=531926") is None  # not avature.net
