"""`helper find` (the job hunt, 2026-11-16): the public feeds and lists, read from saved samples; nothing is fetched."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from helper.find import (Found, dedupe, parse_list, real_company, scan_ashby, scan_greenhouse, scan_lever, scan_smartrecruiters,
                         scan_workday, wanted, workday_req)

NOW = datetime.now(timezone.utc)
SINCE = NOW - timedelta(hours=24)


def iso(delta_hours: float) -> str:
    return (NOW - timedelta(hours=delta_hours)).isoformat()


def test_his_roles_under_their_other_names_are_wanted() -> None:  # all dropped by the title until 2026-12-31
    for title in ("(Summer-2027) Engineering Applications Development Co-op", "Early Careers - Systems Analyst Intern",
                  "Digital Technology Intern, Application Development", "Technology Solutions Intern",
                  "815003-105:Summer Intern, Project Management Information Systems Analyst",
                  "400000-920:Summer Intern, Innovation", "Knowledge Engineer Intern", "Deep Learning Intern",
                  "Reinforcement Learning Engineer Intern", "GenAI Engineer Intern", "LLM Engineer, New Grad",
                  "Quality Data Analytics Intern, Research and Development",
                  "Data Science Intern, Research & Development",
                  "Developer Relations Manager Intern - CSP Team - Summer 2027",
                  "Predictive Modeler Intern - Summer 2027", "Information Systems Intern Summer 2027",
                  "Internship - Marketing Operations & Digital Transformation (Hybrid, Boston)",
                  "Technology Sourcing & Vendor Management Intern \u2013 Summer 2027", "Procurement Intern"):
        assert wanted(title, "Chicago, IL"), title
    for title in ("Research Intern - Large Language Model Foundations", "Run Research Data Science Intern",
                  "Deep Learning Research Intern", "Developer Relations Manager", "Data Manager, Internal Audit",
                  "Innovation Manager, New Grad Programs", "Senior Systems Analyst", "Systems Analyst",
                  "Talent Sourcing Intern"):
        assert not wanted(title, "Chicago, IL"), title


def test_one_posting_for_several_levels_from_i_up_is_early_career() -> None:  # Lifetime's Business Analyst, 2026-12-31
    for title in ("Provider Operations Business Analyst I/II/III", "Software Engineer I/II - Radar Software",
                  "Software Development Engineer I,\u202fII & III (C#, .NET, Azure)", "Data Analyst I - II",
                  "Software Engineer I or II", "Data Engineer 1/2"):
        assert wanted(title, "Rochester, NY"), title
    for title in ("Software Engineer II", "Business Analyst II/III", "Associate Data Analyst II",
                  "Software Engineer I/II, Senior Platform Team", "Associate Data Engineer III"):
        assert not wanted(title, "Rochester, NY"), title


def test_titles_for_undergraduates_are_wanted_like_their_postings() -> None:  # his rule, 2026-11-25
    for title in ("Undergraduate and Graduate - Artificial Intelligence Specialty Intern",
                  "Undergraduate/Graduate Intern (Year-Round) - Data Science", "Software Engineer Intern, Undergraduate",
                  "Software Engineer I - Bachelor's", "Bachelors Data Science Intern"):
        assert wanted(title, "Golden, CO"), title
    assert not wanted("High School Software Intern", "Golden, CO") and not wanted("MBA Data Intern", "Golden, CO")


def test_only_early_career_tech_roles_in_the_us() -> None:
    assert wanted("Software Engineer Intern (Summer 2027)", "Seattle, WA")
    assert wanted("Data Science Intern", "Remote - US")
    assert wanted("Machine Learning Engineer I", "")  # no location shown: kept for the eligibility check
    assert not wanted("Senior Software Engineer", "New York, NY")
    assert not wanted("Mechanical Engineering Intern", "Boston, MA")
    assert wanted("Summer Engineering Internship 2027", "New York, New York, United States")  # Genius Sports
    assert wanted("Engineering Intern", "NYC")
    assert not wanted("Civil Engineering Intern", "Boston, MA")
    assert not wanted("Process Engineering Intern", "Austin, TX")
    assert not wanted("[2027] Data Scientist - PhD Intern", "San Mateo, CA")
    # Master's/PhD titles are open to master's students (Applied Materials, 2026-12-16); PhD-only ones stay out
    assert wanted("Summer 2027 AI/Machine Learning Engineering Intern- Master's/PhD (Santa Clara, CA)", "Santa Clara,CA")
    assert wanted("Machine Learning Intern (MS or PhD)", "Seattle, WA")
    assert wanted("Data Science Intern - PhD/Masters", "Remote - US")
    assert not wanted("Machine Learning Intern (PhD)", "Seattle, WA")
    assert not wanted("Senior Machine Learning Engineer (MS/PhD)", "Seattle, WA")
    assert not wanted("Software Engineer Intern", "Toronto, ON, Canada")
    assert not wanted("Software Engineer (Platform Team)", "Palo Alto, CA")  # not early career
    assert wanted("Software Engineer Intern", "Toronto, Canada; New York, NY, United States")
    # a list of places with a U.S. one in it (Proofpoint, 2026-12-07); a list of places abroad stays out
    assert wanted("Software Engineer Intern", "Draper, UT; Toronto, Canada; Pittsburgh, PA")
    assert wanted("Software Engineer Intern", "London, UK | Austin, TX")
    assert not wanted("Software Engineer Intern", "Toronto, Canada; Vancouver, BC")


def test_a_state_written_out_is_in_the_us() -> None:  # Garmin, 2026-11-22: "Salem, Oregon" read as outside the U.S.
    assert wanted("Software Engineer 1", "Salem, Oregon")
    assert wanted("Data Analyst Intern", "Des Moines, Iowa")
    assert wanted("Software Engineer Intern", "Albuquerque, New Mexico")
    assert not wanted("Software Engineer 1", "Waterloo, Ontario")


def test_research_roles_are_left_out() -> None:  # Vatsal, 2026-11-17: no research positions
    assert not wanted("Automated Driving Advanced Development Intern, Machine Learning Research (Cambridge)", "Cambridge, MA")
    assert not wanted("Research Scientist Intern, LLMs", "Remote - US")
    assert not wanted("AI Researcher Intern", "Seattle, WA")
    assert wanted("Machine Learning Engineer Intern", "Seattle, WA")


def test_autonomy_roles_count_as_software() -> None:  # Neros, 2026-11-22: its "Autonomy Intern" writes C++ and Python
    assert wanted("Autonomy Intern - Summer 2027", "Torrance, California, United States")
    assert wanted("Autonomous Vehicles Engineering Intern", "Pittsburgh, PA")
    assert not wanted("Autonomy Hardware Intern", "Boston, MA")
    assert not wanted("Autonomy Research Intern", "Boston, MA")
    assert not wanted("Electrical Engineer Intern - Summer 2027", "Torrance, California, United States")


def test_product_management_roles_are_searched() -> None:  # First Resonance, 2026-11-23
    assert wanted("Product Management Intern (Summer 2027)", "El Segundo, CA")
    assert wanted("Associate Product Manager, New Grad 2027", "New York, NY")
    assert not wanted("Senior Product Manager", "New York, NY")
    assert not wanted("Product Manager, Manufacturing Intern", "Austin, TX")
    assert wanted("Product Manager Intern", "Seattle, WA")
    assert not wanted("Engineering Manager, New Grad Programs", "Seattle, WA")


def test_business_intelligence_roles_are_searched() -> None:  # Lifeway, 2026-11-23
    assert wanted("Summer Internship - Business Intelligence", "Remote in USA")
    assert wanted("BI Developer Intern", "Austin, TX")
    assert not wanted("Business Development Intern", "Austin, TX")


def test_technical_program_internships_are_searched() -> None:  # NVIDIA, 2027-01-01
    from helper.find import dropped_by, wanted
    for title in ("Technical Program Management Intern", "Technical Program Manager Intern - Summer 2027", "TPM Intern",
                  "Technology Summer 2027 Intern (Undergraduate)", "Technology Internship"):
        assert wanted(title, "Santa Clara, CA") and dropped_by(title) == "", title
    for title in ("Technical Program Manager", "Technology Sales Intern", "Veterinary Technology Intern"):
        assert not wanted(title, "Santa Clara, CA"), title


def test_a_data_or_software_job_isnt_ruled_out_by_the_team_it_sits_in() -> None:  # Textron, 2027-01-02
    from helper.find import dropped_by
    for title in ("Data Analyst Intern, Sales", "2027 Internship - Data Analyst - Sales",
                  "Pricing & Sales Analytics Intern - Summer 2027", "Business Analytics (Commercial Sales) Intern",
                  "Summer 2027 Intern: Sales Capabilities Data Analyst", "Sales Operations Analyst Intern",
                  "Clinical Biomarker Data Analytics Intern", "Data Science Intern (Customer Success)",
                  "Internship, Software Engineering, Recruiting", "Data Science Intern, Legal",
                  "Software Integration Engineer Intern, Battery Management Systems",
                  "Software Engineering Intern - Digital Manufacturing Automation",
                  "Additive Manufacturing Materials Data Intern", "Intern, Software Quality Engineering",
                  "Salesforce Developer Intern", "Data Warehouse Engineer Intern", "Construction Data Analyst Intern"):
        assert wanted(title, "Wichita, KS") and dropped_by(title) == "", title
    for title in ("Software Sales Intern", "Data Analytics Sales Intern", "AI Sales Engineer Intern",
                  "Technical Sales Engineer Intern - Software Engineering", "Sales Associate, AI Products, New Grad",
                  "Sales Development Representative Intern, Developer Tools", "Business Development Intern, Data Analytics",
                  "Building Automation Early Career Sales Program", "Legal Intern, AI and Data Analytics",
                  "Technical Recruiter Intern, Software Engineering", "Clinical Data Management Intern",
                  "Manufacturing Engineering Intern - Data Analytics", "Quality Engineer Intern, Software Tools",
                  "Warehouse Associate, Data Entry, Entry Level", "Mechanical Engineering Intern, Data Analytics",
                  "Data Research Intern - Data Analytics", "Hardware Data Co-op"):
        assert not wanted(title, "Wichita, KS"), title


def test_platform_engineering_internships_are_searched() -> None:  # Illumio, 2026-11-23
    assert wanted("Engineering Intern, Architecture Platform", "Sunnyvale, CA")
    assert wanted("Engineering Intern, Security Platforms", "Sunnyvale, CA")
    assert wanted("Security Platforms Engineer Intern", "Sunnyvale, CA")
    assert not wanted("Mechanical Engineering Intern, Test Platform", "Sunnyvale, CA")


def test_german_style_gender_tags_mean_not_us() -> None:  # GE Aerospace, 2026-11-17: "Remote" hid Germany
    assert not wanted("Applied AI Engineer Intern (m/f/d) – Spring 2027", "Remote")
    assert not wanted("Data Science Intern (m/w/d)", "Remote")
    assert not wanted("Software Engineer Intern (all genders)", "")
    assert not wanted("Software Engineer Intern", "Remote, Germany")
    assert wanted("Software Engineer Intern (AI/ML)", "Remote - US")


def test_a_us_town_with_a_namesake_abroad_is_told_by_its_state() -> None:
    """"Dublin, OH", "Vienna, VA" and "Vancouver, WA" were left out of every search as abroad (2027-01-02)."""
    for place in ("Dublin, OH", "Dublin, Ohio", "Vancouver, WA", "Vancouver, Washington", "London, KY", "Manchester, NH",
                  "Melbourne, Florida", "Paris, Texas", "Rome, New York", "Warsaw, IN", "Milan, Michigan", "Dublin, CA",
                  "Vienna, VA", "Perth Amboy, NJ", "Peru, IN", "Remote, Dublin, Ohio", "Dublin, OH; Toronto, Canada",
                  "Dublin, Ohio, United States", "Dublin, OH (Hybrid)", "Vienna, VA 22182", "Vienna, VA, 22182",
                  "Dublin - OH", "Hybrid - Dublin, OH"):
        assert wanted("Software Engineer Intern", place), place
    # a code that is also that very city's country or province, a country named after it, or no state at all
    for place in ("Dublin", "Dublin, Ireland", "Hyderabad, IN", "Mumbai, MH, IN", "Chennai, TN", "Chennai, TN, India",
                  "Toronto, CA", "Berlin, DE", "Tel Aviv, IL", "Bogota, CO", "Bogota, DC", "Milan, MI", "Milan, MI, IT",
                  "Madrid, MD, ES", "Amsterdam, NH", "Perth, WA", "Krakow, MA", "Vancouver, BC", "London, Ontario",
                  "Melbourne, Victoria", "Paris, La Defense", "London, in person"):
        assert not wanted("Software Engineer Intern", place), place
    # a Workday link names the place too
    site = "https://mock.wd1.myworkdayjobs.com/Careers/job/"
    for path in ("Vienna-VA/Software-Engineer-Intern_R1", "VA---Vienna/Software-Engineer-Intern_R1", "US-OH-Dublin/Intern_R1",
                 "Dublin-Ohio/Software-Engineer-Intern_R1", "Dublin-United-States/Software-Engineer-Intern_R1"):
        assert wanted("Software Engineer Intern", "2 Locations", site + path), path
    for path in ("Vienna/Software-Engineer-Intern_R1", "Dublin-Ireland/Intern_R1", "IN-Kochi/Intern_R1", "Hyderabad-IN/Intern_R1",
                 "DE-Frankfurt/Intern_R1", "Remote/Software-Engineer-Intern---Mexico-City_R1", "Ohio/Intern-London-Office_R1"):
        assert not wanted("Software Engineer Intern", "2 Locations", site + path), path


def test_remote_in_another_country_is_not_us() -> None:  # NVIDIA Armenia, 2026-11-23
    assert not wanted("Software Engineering Intern", "Armenia, Yerevan; Armenia, Remote")
    assert not wanted("Software Engineering Intern", "Remote - Ukraine")
    assert not wanted("Data Engineer Intern", "Istanbul, Turkey")
    assert not wanted("Software Engineer Intern", "Lisbon, Portugal")
    assert not wanted("Software Engineer Intern", "", url="https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/"
                                                         "job/Armenia-Yerevan/Software-Engineering-Intern_JR2030226")
    # U.S. places that share a name with a country or city elsewhere still count
    assert wanted("Software Engineer Intern", "Atlanta, Georgia")
    assert wanted("Software Engineer Intern", "Remote - US")
    assert wanted("Software Engineer Intern", "Remote, United States; Oslo, Norway")


def test_greenhouse_counts_new_postings_and_reused_ones() -> None:
    jobs = {"jobs": [
        {"id": 1, "title": "Software Engineer Intern", "first_published": iso(3), "updated_at": iso(3),
         "location": {"name": "New York, NY"}, "company_name": "Acme"},
        {"id": 2, "title": "Data Intern", "first_published": iso(24 * 400), "updated_at": iso(2),  # Octaura: reused
         "location": {"name": "New York"}, "company_name": "Acme"},
        {"id": 3, "title": "Software Engineer Intern", "first_published": iso(24 * 30), "updated_at": iso(2),
         "location": {"name": "Austin, TX"}, "company_name": "Acme"},  # a month old, only refreshed
    ]}
    found = scan_greenhouse("acme", SINCE, lambda url: jobs)
    assert [f.job_id for f in found] == ["1", "2"]
    assert found[0].url == "https://job-boards.greenhouse.io/acme/jobs/1" and found[0].ats == "greenhouse"


def test_lever_ashby_smartrecruiters_and_workday_feeds() -> None:
    lever = [{"id": "a1", "text": "Data Analyst Intern", "createdAt": (NOW - timedelta(hours=5)).timestamp() * 1000,
              "categories": {"location": "Chicago, IL"}, "hostedUrl": "https://jobs.lever.co/acme/a1"},
             {"id": "a2", "text": "Old Intern", "createdAt": (NOW - timedelta(days=9)).timestamp() * 1000}]
    assert [f.job_id for f in scan_lever("acme", SINCE, lambda url: lever)] == ["a1"]
    ashby = {"jobs": [{"id": "b1", "title": "AI Engineer Intern", "publishedAt": iso(1), "location": "Remote",
                       "jobUrl": "https://jobs.ashbyhq.com/acme/b1", "isListed": True}]}
    assert scan_ashby("acme", SINCE, lambda url: ashby)[0].url.endswith("/b1")
    sr = {"content": [{"id": "744000000000001", "name": "Software Engineer Intern", "releasedDate": iso(2),
                       "location": {"city": "Austin", "region": "TX", "country": "us"}, "company": {"name": "Acme"}}]}
    found = scan_smartrecruiters("Acme", SINCE, lambda url: sr)
    assert len(found) == 1 and found[0].url == "https://jobs.smartrecruiters.com/Acme/744000000000001"

    def post(url: str, payload: dict[str, Any]) -> Any:
        return {"jobPostings": [
            {"title": "Software Engineer Intern", "postedOn": "Posted Today", "locationsText": "Boston, MA",
             "externalPath": "/job/Boston-MA/Software-Engineer-Intern_JR123-1"},
            {"title": "Data Intern", "postedOn": "Posted 5 Days Ago", "externalPath": "/job/X/Data-Intern_JR9"}]}
    wd = scan_workday(("acme.wd1.myworkdayjobs.com", "acme", "External"), SINCE, post)
    assert len(wd) == 1 and wd[0].job_id == "jr123"
    assert wd[0].url == "https://acme.wd1.myworkdayjobs.com/External/job/Boston-MA/Software-Engineer-Intern_JR123-1"
    assert workday_req("/job/X/Intern---Data-Science--SMAI_JR117444") == "jr117444"
    # ids with a dash keep it (ASML's J-, Leidos's R-, Revvity's JR-): a bare 'r' matched every R- posting
    assert workday_req("/job/San-Diego-CA-USA/Internship-Co-Op--AI-Engineer_J-00358475") == "j-00358475"
    assert workday_req("/job/Fort-Belvoir-VA/Cybersecurity-Intern_R-00197087") == "r-00197087"
    assert workday_req("/job/CAD-Remote--ON/Full-stack-AI-Developer-Intern_JR-045796") == "jr-045796"
    assert workday_req("/job/X/Data-Intern_R12345-1") == "r12345"
    # an id with two dashed parts keeps both; only a 1 or 2 digit repost suffix goes (Moog, Direct Supply, 2026-12-02)
    assert workday_req("/job/Buffalo-NY/Intern--IT-Computer-Science---Data-Analytics_R-26-21766") == "r-26-21766"
    assert workday_req("/job/Milwaukee-WI/Software-Engineer-Intern_REQ-2026-2559") == "req-2026-2559"
    assert workday_req("/job/X/Robotics-Intern_202611-129832") == "202611-129832"
    assert workday_req("/job/X/Data-Intern_R-26-21766-2") == "r-26-21766"


ROW = ('<tr>\n<td><strong><a href="https://simplify.jobs/c/Acme">Acme</a></strong></td>\n<td>Software Engineer Intern'
       ' 🎓</td>\n<td>Austin, TX</td>\n<td><div align="center"><a href="https://jobs.smartrecruiters.com/Acme/'
       '744000000000002?utm_source=Simplify&ref=Simplify"><img src="x.png" width="50" alt="Apply"></a></div></td>\n'
       '<td>0d</td>\n</tr>\n'
       '<tr>\n<td>↳</td>\n<td>Data Intern</td>\n<td>NYC</td>\n<td><div align="center"><a href="https://job-boards.'
       'greenhouse.io/acme/jobs/55"><img src="x.png" alt="Apply"></a></div></td>\n<td>3d</td>\n</tr>')


def test_lists_give_todays_rows_and_teach_feeds() -> None:
    found, links = parse_list(ROW, "list: SimplifyJobs/New-Grad-Positions")
    assert [(f.company, f.title, f.ats) for f in found] == [("Acme", "Software Engineer Intern", "smartrecruiters")]
    assert found[0].url == "https://jobs.smartrecruiters.com/Acme/744000000000002"  # tracking removed
    assert "https://job-boards.greenhouse.io/acme/jobs/55" in links  # an older row still teaches Acme's board


def test_a_url_encoded_title_in_a_list_reads_as_text() -> None:  # Equitable's Taleo internship, 2026-12-16
    row = ROW.replace("Software Engineer Intern 🎓", "Marketing Insights %26 Analytics Intern - 100% in office")
    found, _ = parse_list(row, "list: SimplifyJobs/Summer2027-Internships")
    assert found[0].title == "Marketing Insights & Analytics Intern - 100% in office"


def test_lists_also_give_yesterdays_rows() -> None:
    # 2026-11-22: New-Grad-Positions didn't update from Nov 18 to Nov 21 4:30pm, so Friday's postings (Garmin, Oracle,
    # TransCore...) came in already 1d old and no search saw them. Rows an earlier search saw are dropped as known.
    found, _ = parse_list(ROW.replace("<td>0d</td>", "<td>1d</td>"), "list: SimplifyJobs/New-Grad-Positions")
    assert [f.title for f in found] == ["Software Engineer Intern"]
    assert found[0].posted_at == (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    assert parse_list(ROW.replace("<td>0d</td>", "<td>2d</td>"), "list: x")[0] == []


def test_a_list_row_splits_cities_on_any_line_break() -> None:  # JP Morgan, 2026-11-23: "Columbus, OH</br>NYC"
    for br in ("</br>", "<br>", "<br/>", "<br />"):
        found, _ = parse_list(ROW.replace("<td>Austin, TX</td>", f"<td>Columbus, OH{br}NYC</td>"), "list: x")
        assert found[0].location == "Columbus, OH; NYC"
        assert wanted(found[0].title, found[0].location, found[0].url)


def test_list_city_abbreviations_are_in_the_us() -> None:  # Benchling's "SF", 2026-11-23
    assert wanted("Software Engineer Intern", "SF")
    assert wanted("Software Engineer Intern", "SF Bay Area")
    assert wanted("Data Science Intern", "Bay Area, CA")

def test_packaging_means_the_engineering_discipline_only() -> None:  # Calyx Containers, 2026-11-23
    assert wanted("Junior Software Developer - Print & Packaging", "West Valley City, UT")
    assert not wanted("Packaging Engineer Intern", "Austin, TX")
    assert not wanted("Packaging Engineering Co-op", "Austin, TX")

def test_manufacturing_means_the_engineering_discipline_only() -> None:  # Veolia, 2026-11-24
    assert wanted("Manufacturing Software Engineer Intern", "Boulder, CO")
    assert wanted("Manufacturing Data Analyst Intern", "Boulder, CO")
    assert not wanted("Manufacturing Engineer Intern", "Boulder, CO")
    assert not wanted("Manufacturing Engineering Co-op", "Austin, TX")

def test_dedupe_drops_applied_listed_and_repeated_postings() -> None:
    a = Found(url="https://job-boards.greenhouse.io/acme/jobs/1", company="Acme", title="SWE Intern", location="NY",
              ats="greenhouse", source="greenhouse", job_id="1")
    same_from_list = Found(url="https://acme.com/careers/1", company="Acme", title="SWE Intern", location="NY",
                           ats="generic", source="list: x")
    applied = Found(url="https://jobs.lever.co/acme/x9", company="Acme", title="Data Intern", location="NY",
                    ats="lever", source="lever", job_id="x9")
    sr = Found(url="https://jobs.smartrecruiters.com/Acme/7", company="Acme", title="ML Intern", location="NY",
               ats="smartrecruiters", source="smartrecruiters", job_id="7")
    out = dedupe([same_from_list, a, applied, sr], known_urls={"https://jobs.lever.co/acme/x9"}, known_ids=set())
    assert [f.url for f in out] == [a.url, sr.url]  # the feed's link wins over the list's copy
    assert [f.how for f in out] == ["helper fills", "you apply"]


def test_dedupe_matches_a_lists_application_link_to_the_feeds_posting() -> None:  # DriveWealth, 2026-11-18
    feed = Found(url="https://jobs.ashbyhq.com/drivewealth/85147395-3dfa-4c16-880f-8c7522a538ec",
                 company="DriveWealth", title="AI CAP People Analytics Intern - Summer 2027", location="Chicago, IL",
                 ats="ashby", source="ashby", job_id="85147395-3dfa-4c16-880f-8c7522a538ec")
    listed = Found(url="https://jobs.ashbyhq.com/drivewealth/85147395-3dfa-4c16-880f-8c7522a538ec/application?embed=true",
                   company="DriveWealth", title="AI CAP People Analytics Intern", location="Chicago, IL; NYC",
                   ats="ashby", source="list: SimplifyJobs/Summer2027-Internships")
    assert [f.url for f in dedupe([listed, feed], known_urls=set(), known_ids=set())] == [feed.url]
    # and once it is on the list, the application link is the same posting
    assert dedupe([listed], known_urls={feed.url}, known_ids=set()) == []


def test_dedupe_knows_an_icims_job_by_its_number_on_either_host() -> None:  # Lettuce, 2026-12-01
    listed = Found(url="https://careers-leye.icims.com/jobs/3562/job?mobile=true&needsRedirect=false",
                   company="Lettuce Entertain You", title="Lettuce Corporate Intern - Marketing Analytics",
                   location="Chicago, IL", ats="icims", source="list: SimplifyJobs/Summer2027-Internships")
    assert dedupe([listed], known_urls={"https://leye.jibeapply.com/jobs/3562?icims=1&lang=en-us"}, known_ids=set()) == []
    # another job number, or another company's job 3562, is a new posting
    other = Found(url="https://careers-leye.icims.com/jobs/3563/job", company="Lettuce Entertain You",
                  title="Lettuce Corporate Intern - Finance", location="Chicago, IL", ats="icims", source="list: x")
    elsewhere = Found(url="https://careers-acme.icims.com/jobs/3562/job", company="Acme", title="Data Intern",
                      location="Chicago, IL", ats="icims", source="list: x")
    known = {"https://leye.jibeapply.com/jobs/3562?icims=1&lang=en-us"}
    assert [f.url for f in dedupe([other, elsewhere], known_urls=known, known_ids=set())] == [other.url, elsewhere.url]


def test_dedupe_knows_an_oracle_job_under_another_of_the_tenants_sites() -> None:  # INL, 2026-12-30
    base = "https://abcd.fa.us8.oraclecloud.com/hcmUI/CandidateExperience/en/sites"
    listed = Found(url=f"{base}/pro/job/2517", company="Example Lab", title="Embedded Software Intern",
                   location="Idaho Falls, ID", ats="oracle", source="list: x")
    assert dedupe([listed], known_urls={f"{base}/intern/job/2517/?utm_medium=jobshare"}, known_ids=set()) == []
    # another job number, or another tenant's job 2517, is a new posting
    other = Found(url=f"{base}/pro/job/2518", company="Example Lab", title="Data Intern", location="Idaho Falls, ID",
                  ats="oracle", source="list: x")
    elsewhere = Found(url="https://wxyz.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/2517",
                      company="Other Co", title="Data Intern", location="Washington, DC", ats="oracle", source="list: x")
    known = {f"{base}/intern/job/2517"}
    assert [f.url for f in dedupe([other, elsewhere], known_urls=known, known_ids={"2517"})] == [other.url, elsewhere.url]


def test_dedupe_knows_a_job_on_amazons_googles_or_microsofts_site_without_its_title() -> None:
    # 2027-01-02: of 34 listed postings Vatsal had applied to himself, 16 would have come back as new
    google = "https://www.google.com/about/careers/applications/jobs/results"
    listed = [Found(url=u, company=c, title="Software Intern", location=f"City {n}", ats="unknown", source="list: x")
              for n, (c, u) in enumerate([
                  ("Amazon", "https://amazon.jobs/en/jobs/10123456/software-intern-2027"),
                  ("Google", f"{google}/78703249065943750"),
                  ("Microsoft", "https://apply.careers.microsoft.com/careers/job/1970393556999999?domain=microsoft.com"),
                  ("Amazon", "https://amazon.jobs/en/jobs/10123457/software-intern-2027")])]
    known = {"https://www.amazon.jobs/en/jobs/10123456", f"{google}/78703249065943750-software-intern",
             "https://apply.careers.microsoft.com/careers/job/1970393556999999"}
    assert [f.url for f in dedupe(listed, known_urls=known, known_ids=set())] == [listed[3].url]  # another number


def test_dedupe_keeps_new_postings_behind_a_page_address_every_job_shares() -> None:  # 0 new postings, 2026-11-18
    known = {"https://boards.greenhouse.io/embed/job_app?for=acme&token=4606014005",
             "https://www.jumptrading.com/hr/job?jid=7", "https://www.vantage.sh/careers?gh_jid=5551234"}
    new = [Found(url="https://boards.greenhouse.io/embed/job_app?for=beta&token=4608584101", company="Beta",
                 title="SWE Intern", location="NY", ats="greenhouse", source="list: x"),
           Found(url="https://www.jumptrading.com/hr/job?jid=8", company="Jump Trading", title="Quant Dev Intern",
                 location="Chicago, IL", ats="generic", source="list: x"),
           Found(url="https://www.example.com/careers?gh_jid=7771234", company="Example", title="Data Intern",
                 location="Remote", ats="generic", source="list: x")]
    assert [f.url for f in dedupe(new, known_urls=known, known_ids=set())] == [f.url for f in new]
    # a path that names the job is still the same posting on another host
    moved = Found(url="https://boards.greenhouse.io/acme/jobs/4606014005", company="Acme", title="SWE Intern",
                  location="NY", ats="generic", source="list: x")
    assert dedupe([moved], known_urls={"https://job-boards.greenhouse.io/acme/jobs/4606014005"}, known_ids=set()) == []


def test_dedupe_keeps_jobs_named_only_in_a_taleo_or_classic_successfactors_query() -> None:  # Chicago Transit, 2026-12-20
    taleo = [Found(url=f"https://chicagotransit.taleo.net/careersection/jobdetail.ftl?job={n}",
                   company="Chicago Transit Authority", title=t, location="Chicago, IL", ats="taleo", source="list: x")
             for n, t in (("54700", "Transit Data Analyst Intern"), ("54633", "Safety Computer Asset/Data Analysis Intern"),
                          ("54689", "Safety Data Analyst Intern"), ("54702", "Project and Data Analytics Intern"))]
    assert [f.url for f in dedupe(taleo, known_urls=set(), known_ids=set())] == [f.url for f in taleo]
    assert dedupe(taleo[:1], known_urls={taleo[0].url}, known_ids=set()) == []
    sf = "https://career8.successfactors.com/career?career_ns=job_listing&company={}&career_job_req_id={}"
    known = {sf.format("teleflex", "14912")}
    new = [Found(url=sf.format("teleflex", "14913"), company="Teleflex", title="Data Intern", location="NC",
                 ats="successfactors", source="list: x"),
           Found(url=sf.format("acme", "14912"), company="Acme", title="SWE Intern", location="NC",
                 ats="successfactors", source="list: x")]
    assert [f.url for f in dedupe(new, known_urls=known, known_ids=set())] == [f.url for f in new]


def test_noise_from_the_first_live_run_is_filtered() -> None:  # 2026-11-16
    assert not wanted("Water Resources Engineer – Entry Level (Hybrid)", "Minneapolis, MN")
    assert not wanted("Associate Scientist, Combination Product Characterization", "USA - New Jersey - Rahway")
    assert not wanted("Entry Level Software Engineer - SECRET", "US-VA-Dahlgren")
    # hidden until 2026-12-31, though postings for undergraduates are applied to anyway (Vatsal, 2026-11-25)
    assert wanted("Associate Forward Deployed Solution Engineer Intern (Bachelors Summer 2027)", "Santa Clara, CA")
    assert wanted("Forward Deployed Solution Engineer Intern (Masters Summer 2027)", "Santa Clara, CA")
    # an internship for rising seniors isn't a senior role (Cobot, 2026-12-16); a senior one still is
    assert wanted("SWE Intern, Autonomy - Rising Senior", "Santa Clara")
    assert not wanted("Senior Software Engineer Intern Mentor", "Santa Clara, CA")
    assert not wanted("Graduate Test Software Engineer", "2 Locations",
                      "https://leonardocompany.wd3.myworkdayjobs.com/LeonardoCareerSite/job/GB---Edinburgh/Graduate_R1")
    assert wanted("Software Engineer Intern", "2 Locations", "https://acme.wd1.myworkdayjobs.com/x/job/Boston-MA/SWE_R1")
    assert not wanted("Summer 2027 Business Development, Physical & Edge AI Internship", "Bellevue, Washington")
    assert wanted("Summer 2027 AI Engineering Internship", "Bellevue, Washington")


def test_supply_chain_and_business_analyst_roles_count() -> None:  # Vatsal, 2026-11-17: a wide range of roles
    assert wanted("Supply Chain Analyst Intern", "Atlanta, GA")
    assert wanted("Business Analyst Intern (Summer 2027)", "New York, NY")
    assert wanted("Enterprise AI Associate", "New York City")


def test_a_placeholder_company_on_the_page_keeps_the_lists_name() -> None:  # Lettuce, 2026-12-01
    assert real_company("UNAVAILABLE", "Lettuce Entertain You") == "Lettuce Entertain You"
    assert real_company("Unknown", "UKG") == "UKG"
    assert real_company("Lettuce Entertain You Restaurants", "Lettuce Entertain You") == "Lettuce Entertain You Restaurants"
    assert real_company("Kp", "Kaiser Permanente") == "Kaiser Permanente"  # kp.taleo.net, 2026-12-24
    assert real_company("IBM", "IBM") == "IBM"
    assert real_company("Pega", "Pegasystems") == "Pega"


# --------------------------------------------------------------------------- more lists, and feeds remembered (2026-12-17)

def test_an_off_season_list_s_terms_column_keeps_its_apply_link() -> None:
    """The off-season list has a Terms column before the link: "Winter 2026" sat where the link was looked for."""
    row = ROW.replace("<td>Austin, TX</td>\n", "<td>Austin, TX</td>\n<td>Winter 2026</td>\n")
    found, links = parse_list(row, "list: SimplifyJobs/Summer2027-Internships")
    assert [f.title for f in found] == ["Software Engineer Intern"]
    assert "https://job-boards.greenhouse.io/acme/jobs/55" in links


def _md_date(days_ago: int) -> str:
    return (datetime.now(timezone.utc).date() - timedelta(days=days_ago)).strftime("%b %d").replace(" 0", " ")


SPEEDY = ("| Company | Position | Location | Salary | Posting | Age |\n|---|---|---|---|---|---|\n"
          '| <a href="https://acme.com"><strong>Acme</strong></a> | Software Engineer Intern - Summer 2027 | Austin, TX | '
          '$50/hr | <a href="https://job-boards.greenhouse.io/acme/jobs/77?utm_source=x"><img src="a.png" alt="Apply" '
          'width="70"/></a> | 1d |\n'
          '| <a href="https://beta.com"><strong>Beta</strong></a> | Data Intern 🛂 | NYC | $40/hr | <a href="https://jobs.'
          'ashbyhq.com/beta/1b2c3d4e-0000-4000-8000-000000000001"><img src="a.png" alt="Apply" width="70"/></a> | 9d |\n')
VANSH = ("| Company | Role | Location | Application/Link | Date Posted |\n| --- | --- | --- | :---: | :---: |\n"
         f'| **Gamma** | Software Engineer, New Grad 🇺🇸 | Remote | <a href="https://go.vansh.nyc/24A?s=A"><img src="a.png" '
         f'width="118" alt="Apply"></a> | {_md_date(0)} |\n'
         f'| **Delta** | Data Engineer | Austin, TX | <a href="https://go.vansh.nyc/24B?s=A"><img src="a.png" width="118" '
         f'alt="Apply"></a> | {_md_date(5)} |\n'
         f'| **Epsilon** | ML Intern | Austin, TX | <a href="https://go.vansh.nyc/24C?s=A"><img src="a.png" width="118" '
         f'alt="Apply"></a> | {_md_date(3)} |\n')


def test_a_read_that_fails_is_tried_once_more_and_then_counted(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # one scan lost 123 working Workday sites of 842 for a while, without a word (2026-12-31)
    from helper import find

    waits: list[float] = []
    monkeypatch.setattr(find.time, "sleep", waits.append)

    class Reply:
        def __init__(self, status_code: int, headers: Any = None) -> None:
            self.status_code, self.headers, self.text = status_code, headers or {}, "{}"

        def json(self) -> Any:
            return {"jobs": []}

    def http(*replies: Any) -> Any:
        client, left = find.Http(), list(replies)

        def request(method: str, url: str, **options: Any) -> Any:
            reply = left.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        client.session.request = request
        return client

    url = "https://api.smartrecruiters.com/v1/companies/acme/postings"
    dropped = http(ConnectionError("no route"), Reply(200))
    assert dropped.get(url) == {"jobs": []} and waits == [find.Http.PAUSE] and not dropped.unanswered
    busy = http(Reply(429, {"Retry-After": "7"}), Reply(200))
    assert busy.post(url, {}) == {"jobs": []} and waits[-1] == 7 and not busy.unanswered
    gone = http(Reply(404))  # a board that's gone isn't asked again, or counted
    assert gone.get(url) is None and len(waits) == 2 and not gone.unanswered
    down = http(*[Reply(503)] * 4)
    assert down.get(url + "?q=intern") is None and down.get(url + "?q=graduate") is None
    assert down.unanswered == {url}  # one site, however many of its searches failed
    assert "1 site(s) didn't answer" in find.Sources(unanswered=1).counts()
    assert "didn't answer" not in find.Sources().counts()


def test_a_state_code_that_is_also_a_countrys_is_read_by_its_place() -> None:  # HCSC, 2026-12-31
    site = "https://acme.wd1.myworkdayjobs.com/Careers/job/"
    for place, location in (("IL---Chicago", "2 Locations"), ("IN-Indianapolis", "IN - Indianapolis"),
                            ("CA-San-Jose", "CA - San Jose"), ("CA---Ontario", "Ontario, CA"),
                            ("DE---Wilmington", "Wilmington, DE"), ("US-CA-Santa-Clara", "2 Locations")):
        assert wanted("Systems Analyst Intern", location, f"{site}{place}/Systems-Analyst-Intern_R1"), place
    for place in ("CA-ON---Toronto", "CA-QC-Laval", "CA_BC_Burnaby", "IL-Tel-Aviv", "IL-Haifa", "IN-Hyderabad",
                  "IN-KA-Kochi", "IND-Pune", "DE-Munich", "DE---Frankfurt", "GB---Edinburgh", "IT-Roma"):
        assert not wanted("Systems Analyst Intern", "2 Locations", f"{site}{place}/Systems-Analyst-Intern_R1"), place
    # a link without a place: "IT" starts the title, it isn't Italy
    assert wanted("IT Data Analyst Intern", "Remote - US", f"{site}IT-Data-Analyst-Intern_R2")


def test_a_new_grad_lists_plain_titles_are_early_career() -> None:  # Fiery's Software Engineer, 2026-12-31
    from helper.find import read_list

    plain = VANSH.replace("Software Engineer, New Grad 🇺🇸", "Software Engineer")
    raw = "https://raw.githubusercontent.com/vanshb03/{}/dev/README.md"
    (gamma, epsilon), links = read_list(raw.format("New-Grad-2027"), plain)
    assert (gamma.title, gamma.early, epsilon.early) == ("Software Engineer", True, True) and len(links) == 3
    assert gamma.source == "list: vanshb03/New-Grad-2027"
    assert wanted(gamma.title, gamma.location, gamma.url, gamma.early)
    # an internship list says nothing about a plain title, and a new-grad list doesn't make a senior role wanted
    (gamma, _), _ = read_list(raw.format("Summer2027-Internships"), plain)
    assert not gamma.early and not wanted(gamma.title, gamma.location, gamma.url, gamma.early)
    assert not wanted("Senior Software Engineer", "Fremont, CA", early=True)
    assert not wanted("Field Marketing Specialist", "Fremont, CA", early=True)  # early career, but not his field


def test_markdown_lists_give_fresh_rows_and_teach_feeds() -> None:  # speedyapply and vanshb03, Vatsal 2026-12-17
    from helper.find import parse_md_list

    found, links = parse_md_list(SPEEDY, "list: speedyapply/2027-SWE-College-Jobs")
    assert [(f.company, f.title, f.ats, f.url) for f in found] == [
        ("Acme", "Software Engineer Intern - Summer 2027", "greenhouse", "https://job-boards.greenhouse.io/acme/jobs/77")]
    assert found[0].posted_at == (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    assert "https://jobs.ashbyhq.com/beta/1b2c3d4e-0000-4000-8000-000000000001" in links  # a 9-day-old row teaches Beta
    found, links = parse_md_list(VANSH, "list: vanshb03/New-Grad-2027")
    # a dated row added late (3 days back) is still read; a 5-day-old one only teaches its feed (2026-12-20)
    assert [(f.company, f.title, f.url) for f in found] == [
        ("Gamma", "Software Engineer, New Grad", "https://go.vansh.nyc/24A?s=A"),  # looked up later
        ("Epsilon", "ML Intern", "https://go.vansh.nyc/24C?s=A")]
    assert links == ["https://go.vansh.nyc/24A?s=A", "https://go.vansh.nyc/24B?s=A", "https://go.vansh.nyc/24C?s=A"]


def test_short_links_are_looked_up_once_and_kept() -> None:
    """vanshb03's Apply links go through go.vansh.nyc: one redirect hop is the posting; each is looked up once."""
    from helper.find import parse_md_list, resolve_short_links

    learned: dict[str, dict[str, dict[str, str]]] = {"short_links": {}}
    asked: list[str] = []
    targets = {"https://go.vansh.nyc/24A?s=A": "https://job-boards.greenhouse.io/gamma/jobs/9?utm_source=v",
               "https://go.vansh.nyc/24B?s=A": "https://jobs.lever.co/delta/0b1c2d3e-1111-4111-8111-000000000002",
               "https://go.vansh.nyc/24C?s=A": "https://job-boards.greenhouse.io/epsilon/jobs/11"}

    def locate(url: str) -> str:
        asked.append(url)
        return targets[url]

    today = datetime.now(timezone.utc).date()
    ((rows, links),) = resolve_short_links([parse_md_list(VANSH, "list: v")], learned, locate, today)
    assert [(f.url, f.ats) for f in rows] == [("https://job-boards.greenhouse.io/gamma/jobs/9", "greenhouse"),
                                              ("https://job-boards.greenhouse.io/epsilon/jobs/11", "greenhouse")]
    assert links == ["https://job-boards.greenhouse.io/gamma/jobs/9",
                     "https://jobs.lever.co/delta/0b1c2d3e-1111-4111-8111-000000000002",
                     "https://job-boards.greenhouse.io/epsilon/jobs/11"]
    ((rows, _),) = resolve_short_links([parse_md_list(VANSH, "list: v")], learned, locate, today)
    assert len(asked) == 3 and rows[0].url == "https://job-boards.greenhouse.io/gamma/jobs/9"  # the second time: kept
    # at most `cap` new ones per search, today's rows first; a fresh row not looked up yet waits for the next search
    learned = {"short_links": {}}
    ((rows, links),) = resolve_short_links([parse_md_list(VANSH, "list: v")], learned, locate, today, cap=0)
    assert rows == [] and links == []


def test_feeds_learned_from_the_lists_are_read_by_later_searches(repo) -> None:  # type: ignore[no-untyped-def]
    """Vatsal, 2026-12-17: a company whose postings left the lists was never read again (Notion's Nov 6 internship)."""
    import json

    from helper.config import Paths
    from helper.find import search

    paths = Paths(repo)
    sources = repo / "data" / "sources.yaml"
    sources.write_text("lists:\n  - https://raw.githubusercontent.com/x/y/dev/README.md\ngreenhouse: []\n",
                       encoding="utf-8")

    class Http:
        def __init__(self, readme: str) -> None:
            self.readme, self.boards = readme, []

        def text(self, url: str) -> str:
            return self.readme

        def get(self, url: str) -> Any:
            self.boards.append(url)
            return {"jobs": []}

        def post(self, url: str, payload: dict[str, Any]) -> Any:
            return None

    first = Http(ROW)  # links Acme's SmartRecruiters and Greenhouse boards
    _, src = search(paths, 24, set(), set(), ["https://job-boards.greenhouse.io/tracked/jobs/1"], http=first)
    assert {"acme", "tracked"} <= src.greenhouse and src.remembered == 0
    saved = json.loads((repo / "data" / "learned_sources.json").read_text(encoding="utf-8"))
    assert "acme" in saved["greenhouse"] and "Acme" in saved["smartrecruiters"]
    assert "tracked" not in saved["greenhouse"]  # the tracker's companies are never written
    later = Http("<p>no rows today</p>")
    _, src = search(paths, 24, set(), set(), [], http=later)
    assert "acme" in src.greenhouse and src.remembered == 2  # Acme's two boards, from memory
    assert any("/boards/acme/" in u for u in later.boards)
    assert "remembered from earlier lists" in src.counts()


def test_postings_only_a_title_rule_left_out_are_recorded(repo) -> None:  # type: ignore[no-untyped-def]
    """0 new postings on 2026-12-31 hid 22 good ones behind the title rules: each search says what they left out."""
    import json

    from helper import find
    from helper.config import Paths

    paths = Paths(repo)
    (repo / "data" / "sources.yaml").write_text("lists: []\ngreenhouse: [acme]\n", encoding="utf-8")
    now = datetime.now(timezone.utc).isoformat()
    titles = [("Software Engineer Intern", "Austin, TX"), ("Footwear Line Planning Intern", "Seattle, WA"),
              ("Hardware Data Co-op", "Austin, TX"), ("Senior Software Engineer", "Austin, TX"),
              ("Marketing Intern", "London, United Kingdom"), ("Applied Research Intern", "Remote - US")]

    class Http:
        def text(self, url: str) -> str:
            return ""

        def get(self, url: str) -> Any:
            return {"jobs": [{"id": n, "title": title, "first_published": now, "updated_at": now,
                              "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{n}",
                              "location": {"name": place}} for n, (title, place) in enumerate(titles, 1001)]}

        def post(self, url: str, payload: dict[str, Any]) -> Any:
            return None

    found, src = find.search(paths, 24, set(), set(), [], http=Http())
    assert [f.title for f in found] == ["Software Engineer Intern"]
    assert [(r["why"], r["title"]) for r in src.near] == [
        ("blocked: hardware", "Hardware Data Co-op"), ("blocked: research", "Applied Research Intern"),
        ("no field word", "Footwear Line Planning Intern")]  # not the senior role, nor the one in London
    known = {"https://job-boards.greenhouse.io/acme/jobs/1002"}  # one he has handled already isn't shown again
    _, again = find.search(paths, 24, known, set(), [], http=Http())
    assert "Footwear Line Planning Intern" not in {r["title"] for r in again.near} and len(again.near) == 2
    path = find.save(repo / "runs" / "find-1", found, src.near)
    assert json.loads((path.parent / find.NEAR_FILE).read_text(encoding="utf-8")) == src.near
    assert "Left out by their titles only: 3 early-career postings" in find.summary(found, src, 24, "x")
    assert "Left out" not in find.summary(found, find.Sources(), 24, "x")
    assert find.dropped_by("Software Engineer Intern, Master's/PhD") == ""  # open to master's students, so wanted


def test_an_adp_job_is_known_under_either_of_its_numbers() -> None:  # ASTM, 2027-01-01
    """One list linked the job by ADP's item id, another by its shorter number, so it came back as new five hours later."""
    from helper.find import Found, adp_numbers, drop_adp_twins

    page = "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid=aa-1"
    jobs = {"9202099531856_92": "674120", "9202099531856_1": "674111", "9202099523990_42": "674118"}
    asked: list[str] = []

    def get(url: str) -> Any:
        asked.append(url)
        number = url.split("/job-requisitions/")[1].split("?")[0]
        item = next((i for i, short in jobs.items() if number in (i, short)), None)
        return {"itemID": item, "customFieldGroup": {"stringFields": [
            {"nameCode": {"codeValue": "CareerCenterRefId"}},
            {"nameCode": {"codeValue": "ExternalJobID"}, "stringValue": jobs[item]}]}} if item else None

    def found(*links: str) -> list[Found]:
        return [Found(url=u, company="Acme", title="Data Intern", location="Austin, TX", ats="adp", source="list: x",
                      posted_at="2027-01-01") for u in links]

    assert adp_numbers(f"{page}&jobId=674120", get) == {"674120", "9202099531856_92"}
    known = {f"{page}&jobId=9202099531856_92&requisitionId=9202099531856_92", "https://example.com/jobs/674111"}
    kept = drop_adp_twins(found(f"{page}&jobId=674120", f"{page}&jobId=674111",
                                f"{page}&jobId=9202099531856_1&requisitionId=9202099531856_1"), known, get)
    assert [f.url for f in kept] == [f"{page}&jobId=674111"]  # 674120 is known; _1 is 674111 again
    # ADP doesn't answer: the posting stays, and another site's posting is never asked about
    asked.clear()
    gone = found(f"{page}&jobId=999999", "https://example.com/jobs/1")
    assert drop_adp_twins(gone, known, lambda url: None) == gone
    assert drop_adp_twins(gone[1:], known, get) == gone[1:] and asked == []


def test_a_feed_no_list_has_linked_for_a_year_is_forgotten() -> None:
    from helper.find import Sources, remember_feeds

    today = datetime.now(timezone.utc).date()
    old = (today - timedelta(days=400)).isoformat()
    learned: dict[str, dict[str, dict[str, str]]] = {
        "greenhouse": {"stale": {"first_seen": old, "last_seen": old}, "kept": {"first_seen": old, "last_seen": old}},
        "lever": {}, "ashby": {}, "workday": {}, "smartrecruiters": {}, "short_links": {}}
    remember_feeds(learned, Sources(greenhouse={"kept"}), today)
    assert set(learned["greenhouse"]) == {"kept"} and learned["greenhouse"]["kept"]["last_seen"] == today.isoformat()
