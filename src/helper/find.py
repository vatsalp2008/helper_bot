"""`helper find`: postings from the last day, from everywhere helper can read in public (Vatsal, 2026-11-16).

Read-only. It reads each company's public job feed on Greenhouse, Lever, Ashby, Workday and SmartRecruiters, and the
public GitHub lists (SimplifyJobs, speedyapply, vanshb03), which cover every system (company sites, Oracle, Eightfold,
Taleo, iCIMS...). Companies come from data/sources.yaml (a public list), Vatsal's tracker history (read at run time,
never written anywhere), the lists themselves, and every company an earlier search learned from the lists
(data/learned_sources.json, git-ignored; Vatsal, 2026-12-17: a company whose postings left the lists was never
read again). YC's hiring companies come too (find_yc, Vatsal 2026-12-29): their own boards join the feeds, and the
postings of companies with none are read on YC's public job pages ("you apply"). Handshake is searched in the university
browser Vatsal is signed in to (find_handshake; his call, 2026-12-15). LinkedIn, Indeed and Glassdoor aren't searched:
they turn automated readers away and their terms forbid it.

What comes back is filtered to early-career software, data and ML roles in the US that he hasn't applied to and that
aren't on the job hunt's list, then checked for eligibility the same way `helper apply --dry-run` does. Picking the
best fits is Claude's job in the session (CLAUDE.md, "Unattended job hunt").
"""

from __future__ import annotations

import html
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import urljoin, urlparse

from .ats import adp_job, clean_url, detect_ats, job_id_from_url, job_id_key, normalize_url, site_job_key
from .config import Paths, load_yaml

# --------------------------------------------------------------------------- what counts

EARLY = re.compile(r"(?i)\bintern(ship)?s?\b|\bco-?op\b|new[- ]grad|university grad|\bgraduate\b|early[- ]career|"
                   r"entry[- ]level|\b20(26|27)\b|\bjunior\b|\bassociate\b|\b(engineer|developer|scientist|analyst)"
                   r"\s*(i|1)\b|\blevel (i|1)\b|apprentice")
FIELD = re.compile(r"(?i)software|developer|programmer|\bdata\b|analytics|machine learning|\bml\b|\bai\b|"
                   r"artificial intelligence|computer vision|\bnlp\b|(data|research|applied|computer) scien|quant|"
                   r"cloud|cyber|security engineer|back[- ]?end|front[- ]?end|full[- ]?stack|platforms? engineer|"
                   r"infrastructure|devops|\bsre\b|site reliability|\bweb\b|mobile|\bios\b|android|"
                   r"information technology|\bIT\b|digital engineer|automation|robotics software|embedded software|"
                   # autonomy teams write the software that drives or flies (Neros's "Autonomy Intern", 2026-11-22)
                   r"\bautonom(y|ous)\b|"
                   r"forward deployed|solutions? engineer|"
                   # a startup's first engineers: YC's "Founding Engineer" open to new grads (2026-12-29)
                   r"founding (?:\w+ )?engineer|"
                   # a title that is only "Engineering Internship" (Genius Sports' "Summer Engineering Internship 2027",
                   # a software internship, 2026-12-13); another discipline named in it is still blocked
                   r"^\W*(?:(?:summer|fall|spring|winter)\s+)?(?:20\d\d\s+)?engineering\s+intern(?:ship)?s?\b|"
                   # Vatsal, 2026-11-17: "i have a wide range of roles, i can do supply chain as well"
                   r"supply chain|operations analyst|business analyst|product analyst|"
                   # product management: 17 of his sent applications are PM roles; First Resonance's "Product
                   # Management Intern" was dropped by the title (2026-11-23)
                   r"product manag|"
                   # "Summer Internship - Business Intelligence" (Lifeway, 2026-11-23) was dropped by the title
                   r"business intelligence|\bBI\b|"
                   # "Engineering Intern, Architecture Platform" / "..., Security Platforms" (Illumio, 2026-11-23)
                   r"engineering intern\W.{0,40}\bplatforms?\b|"
                   # dropped by the title until 2026-12-31: "Engineering Applications Development Co-op" (Kinetic
                   # Vision), "Digital Technology Intern" (United, Oshkosh), "Technology Solutions Intern" (Brown &
                   # Brown), "Systems Analyst Intern" (HCSC), "Knowledge Engineer Intern" (AI agents over documents,
                   # Dalio) and "Summer Intern, Innovation" (DC Water's AI and Python internship)
                   r"\bapp(?:lication)?s? development\b|digital technology|technology solutions|systems? analyst|"
                   r"knowledge engineer|\binnovation\b|"
                   # left out by their titles on 2026-12-31: "Predictive Modeler Intern" (Auto-Owners), "Marketing
                   # Operations & Digital Transformation" (Haemonetics) and "Technology Sourcing & Vendor Management
                   # Intern" (Elevance: supply chain work, which he wants; not a recruiter's talent sourcing)
                   r"predictive model|digital transformation|information systems|procurement|(?<!talent )sourcing\b|"
                   # "Technical Program Management Intern" (NVIDIA, for computer science students, 2027-01-01) and
                   # "Technology Summer 2027 Intern" (Centene)
                   r"technical program|\bTPM\b|^\W*technology\s+(?:(?:summer|spring|fall)\s+)?(?:20\d\d\s+)?intern|"
                   # AI by its other names ("Reinforcement Learning Engineer Intern", Intuitive, 2026-12-31)
                   r"(?:deep|reinforcement) learning|\bgen ?ai\b|generative|\bllms?\b")
NOT_FIELD = re.compile(r"(?i)mechanical|electrical|civil|chemical|environmental|technician|propulsion|"
                       # manufacturing engineers, not Veolia's "Manufacturing Software Engineer Intern" (2026-11-24)
                       r"manufactur(?!ing (?:software|data|analytics|it)\b)|"
                       r"structural|optical|"
                       # packaging engineers, not Calyx's "Junior Software Developer - Print & Packaging" (2026-11-23)
                       r"packaging (engineer|technician|specialist|design|development)|industrial|nurs|sales(?!force)|recruit|"
                       r"account (executive|"
                       r"manager)|legal|hardware|fpga|asic|\brf\b|power systems|battery|process engineer|(?<!software )quality "
                       r"engineer|field (service )?engineer|(?<!data )warehouse|construction|mechatronic|geotech|hvac|plumbing|"
                       r"water resources|plant engineer|business development|clinical|photonics|laser|electro-optic|"
                       r"displays engineer|watchlist|technical support|help ?desk|customer success|"
                       # research roles: Vatsal doesn't apply to them (2026-11-17, TRI's "Machine Learning Research")
                       # not the department in "Quality Data Analytics Intern, Research and Development" (Keurig Dr
                       # Pepper, 2026-12-31); a posting that calls itself research is still blocked by eligibility
                       r"\bresearch(er|ers)?\b(?!\s*(?:and|&)\s*development\b)")
# Of those words, the ones that can name the team a data or software job sits in rather than the job itself: "Data Analyst
# Intern, Sales" (Textron) was left out by its title until 2027-01-02, and so would be "Data Science Intern (Customer
# Success)". With the trade's own noun after it, the word is the job: "Data Analytics Sales Intern", "Manufacturing
# Engineering Intern - Data Analytics"
_TEAM = re.compile(r"(?i)\b(?:sales|recruit(?:ing|ment)|legal|clinical|customer success|business development|construction|"
                   r"warehouse|battery|manufacturing)\b(?!\s+(?:associate|rep|representative|intern|internship|co-?op|"
                   r"trainee|specialist|manager|consultant|executive|coordinator|program|support|development|engineer|"
                   r"engineering|lead|advisor|agent)s?\b)")
_DATA_OR_SOFTWARE_JOB = re.compile(
    r"(?i)\banalytics\b|\bdata (?:analy\w+|scien\w+|engineer\w*|develop\w*|(?:intern(?:ship)?s?|co-?op)\b)|"
    r"\b(?:software|machine learning|ml|ai) (?:\w+ )?(?:engineer\w*|developers?|development)\b|"
    r"\b(?:developer|programmer)s?\b|\b(?:business|operations|product|systems?) analysts?\b")
# "(?<!product )manager": an associate product manager or product manager intern is early career (2026-11-23)
# "manager(?! intern)": so is NVIDIA's "Developer Relations Manager Intern" (2026-12-31)
# "(?<!rising )senior": "SWE Intern, Autonomy - Rising Senior" is an internship, not a senior role; postings for rising
# seniors are applied to anyway (Vatsal, 2026-11-25; Cobot, 2026-12-16). So are the ones that say "Undergraduate" or
# "Bachelor's", which this rule hid until 2026-12-31
SENIOR = re.compile(r"(?i)\b((?<!rising )senior|sr\.?|staff|principal|lead|(?<!product )manager(?!\s+(?:intern(?:ship)?s?|co-?op)\b)|director|head of|vp|architect|ii|iii|iv|"
                    r"phd|ph\.d|postdoc|post[- ]doc|high school|mba|secret|clearance|"
                    r"ts/sci|polygraph)\b")
_STATES = ("AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|"
           "OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC")
# states written out: Garmin's "Salem, Oregon" read as outside the U.S. (its Software Engineer 1, 2026-11-22)
_STATE_NAMES = ("alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|"
                "idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|"
                "minnesota|mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|"
                "north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|south carolina|"
                "south dakota|tennessee|texas|utah|vermont|virginia|west virginia|wisconsin|wyoming|"
                "district of columbia")
# "SF" and "Bay Area": the lists write Benchling's San Francisco internship as "SF" (2026-11-23)
US = re.compile(rf"(?i)\b(united states|usa|u\.s\.|us\b|remote|new york|nyc|san francisco|sf|bay area|seattle|"
                rf"bellevue|redmond|"
                rf"boston|austin|chicago|los angeles|mountain view|palo alto|menlo park|sunnyvale|san jose|san mateo|"
                rf"redwood city|denver|atlanta|washington|miami|philadelphia|pittsburgh|portland|salt lake|"
                # a city with no state: the lists write Cobot's internships as "Santa Clara" (2026-12-16)
                rf"santa clara|cupertino|san diego|irvine|dallas|houston|nashville|raleigh|minneapolis|detroit|"
                rf"\d+ locations|{_STATE_NAMES})\b|\b({_STATES})\b|US-")
NOT_US = re.compile(r"(?i)\b(canada|toronto|vancouver|montreal|ottawa|united kingdom|\buk\b|london|ireland|dublin|"
                    r"germany|berlin|munich|poland|india|bengaluru|bangalore|hyderabad|pune|singapore|china|shanghai|"
                    r"beijing|japan|tokyo|israel|tel aviv|netherlands|amsterdam|brazil|australia|sydney|perth|france|"
                    r"(?<!new )mexico|"  # New Mexico is a state
                    r"paris|spain|taiwan|korea|seoul|philippines|malaysia|vietnam|romania|czech|hungary|costa rica|"
                    r"switzerland|zurich|sweden|denmark|uae|dubai|edinburgh|glasgow|manchester|belfast|cork|krakow|"
                    r"warsaw|prague|bucharest|budapest|madrid|barcelona|milan|lisbon|stockholm|copenhagen|vienna|"
                    r"brussels|chennai|mumbai|delhi|gurgaon|gurugram|noida|kolkata|manila|kuala lumpur|shenzhen|"
                    r"hangzhou|taipei|hsinchu|osaka|melbourne|auckland|sao paulo|bogota|buenos aires|guadalajara|"
                    r"monterrey|heredia|"
                    # NVIDIA's "Armenia, Yerevan; Armenia, Remote" read as remote U.S. (2026-11-23). Names that are
                    # also U.S. places (Georgia, Athens, Lima, Lebanon, Belgrade) stay out
                    r"armenia|yerevan|ukraine|kyiv|kiev|lviv|serbia|bulgaria|sofia|croatia|zagreb|slovakia|bratislava|"
                    r"slovenia|ljubljana|estonia|tallinn|latvia|riga|lithuania|vilnius|finland|helsinki|norway|oslo|"
                    r"austria|belgium|luxembourg|portugal|porto|italy|rome|turkey|türkiye|istanbul|ankara|egypt|"
                    r"south africa|cape town|johannesburg|nigeria|lagos|kenya|nairobi|pakistan|karachi|lahore|"
                    r"bangladesh|dhaka|sri lanka|colombo|nepal|indonesia|jakarta|thailand|bangkok|hong kong|"
                    r"new zealand|argentina|chile|colombia|medellin|peru|uruguay|montevideo|saudi arabia|riyadh|"
                    r"qatar|doha|kazakhstan|almaty|"
                    # places that follow a state-like code in Workday's links: DE-Frankfurt, IL-Haifa, IN-Kochi
                    # (2026-12-31). Names a U.S. town shares (Stuttgart, Hamburg, Waterloo) stay out
                    r"frankfurt|d(?:ü|ue?)sseldorf|darmstadt|walldorf|nuremberg|haifa|yokneam|jerusalem|herzliya|"
                    r"ra'?anana|petah|calgary|edmonton|mississauga|quebec|winnipeg|ahmedabad|kochi|coimbatore|"
                    r"trivandrum|thiruvananthapuram|jaipur|indore|chandigarh)\b")
# a Workday link names its location first: /job/GB---Edinburgh/..., /job/CA-ON---Toronto/..., /job/IND-Hyderabad/...
# IL, IN, CA and DE are states too, so after those only the place itself tells (a Canadian province here, a city in
# NOT_US): HCSC's /job/IL---Chicago/... read as Israel, and every Illinois, Indiana, California and Delaware posting at
# such a site was dropped unseen (2026-12-31). A place has to follow the code: /job/IT-Analyst-Intern_R1 is no Italy
NOT_US_PATH = re.compile(r"(?i)/job/(?:(?:GB|UK|IND|CN|CHN|FR|IE|PL|SG|JP|NL|MX|BR|AU|CR|PH|MY|RO|HU|CZ|ES|IT|"
                         r"KR|TW|VN|CH|SE|DK|AE|ARG|COL|CHL)[-_]"
                         r"|CA[-_]+(?:ON|BC|QC|AB|MB|SK|NS|NB|NL|PE)(?![a-z]))[^/]*/")
# Gender tags that German, Austrian, Swiss and French postings put in titles: "(m/f/d)", "(m/w/d)", "(H/F)"
NOT_US_TITLE = re.compile(r"(?i)\((?:[mwfdhx]\s*/\s*){1,3}[mwfdhx]\)|\(all genders\)")
# Errors that say nothing about the posting: it stays unchecked (not skipped) and the next search finds it again
# Chromium's own network errors too: "Page.goto: net::ERR_INTERNET_DISCONNECTED" during an outage made MTA's and
# Whisker's internships "ineligible" and kept them off later searches (2026-12-15)
TRANSIENT = re.compile(r"(?i)couldn't reach|connection|ssl|timed? ?out|timeout|temporar|try again|too many requests"
                       r"|\b429\b|\b50[0-4]\b|net::ERR_(?:INTERNET_DISCONNECTED|NETWORK_\w+|NAME_NOT_RESOLVED"
                       r"|ADDRESS_UNREACHABLE|PROXY_\w+)")
NEAR_FILE = "left_out_by_title.json"  # beside candidates.json: Sources.near
HANDSHAKE = "handshake search"  # Found.source of the postings find_handshake adds
REUSED_AFTER_DAYS = 180  # a Greenhouse posting first published this long ago and refreshed today was reused (Octaura)
WORKDAY_TERMS = ("intern", "new grad", "early career", "entry level", "university")  # ~5 searches a company site
SMARTRECRUITERS_TERMS = ("intern", "graduate", "entry", "associate")
YOU_APPLY = {"smartrecruiters", "taleo", "ukg", "ibm",  # helper never fills these (rule 8): `helper assist`
             "adp",  # ADP's page form is its talent community sign-up, not the application (2026-12-20)
             "clearcompany",  # its three-page wizard's questions aren't read yet (2026-12-26)
             "dayforce",  # an account before the form, at every company (2026-12-31)
             "lever",  # Lever's bot check rejects submits from helper's window (TRI, Quest; Vatsal, 2026-11-17)
             "workable",  # so does Workable's (Infleqtion, Evolv, ALTREN AI): none ever went through (2027-01-02)
             "yc", "wellfound"}  # never signed in to or filled (Vatsal, 2026-12-29): resume, founder note, assist
# The public job feeds the scanners read, by company slug (YC companies' boards are found through them too)
FEEDS = {"greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs",
         "lever": "https://api.lever.co/v0/postings/{}?mode=json",
         "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}"}


@dataclass
class Found:
    url: str
    company: str
    title: str
    location: str = ""
    ats: str = ""
    source: str = ""
    posted_at: Optional[str] = None
    job_id: Optional[str] = None
    how: str = ""  # "helper fills" or "you apply"
    eligibility: dict[str, Any] = field(default_factory=dict)
    error: str = ""  # why it couldn't be read this time (a network hiccup): left unchecked, so it comes back
    # the source itself says it's early career: YC's "Any (new grads ok)" or an internship, under a plain "Software
    # Engineer" title with no early-career word (2026-12-29), or a new-grad list (read_list)
    early: bool = False
    also: str = ""  # the same posting on Handshake, when `url` is the employer's own link Handshake sends applicants to


@dataclass
class Sources:
    greenhouse: set[str] = field(default_factory=set)
    lever: set[str] = field(default_factory=set)
    ashby: set[str] = field(default_factory=set)
    workday: set[tuple[str, str, str]] = field(default_factory=set)  # (host, tenant, site)
    smartrecruiters: set[str] = field(default_factory=set)
    lists: list[str] = field(default_factory=list)
    remembered: int = 0  # feeds read only because an earlier search learned them from a list
    yc: str = ""  # what the YC part read (find_yc.YcPart.counts), when it ran
    handshake: str = ""  # what the Handshake part read, or why it couldn't (find_handshake), when it ran
    unanswered: int = 0  # sites that didn't answer, even on a second try (Http.unanswered)
    near: list[dict[str, str]] = field(default_factory=list)  # early-career postings only a title rule left out

    def add_link(self, url: str) -> None:
        """Learn a company's feed from one of its posting links."""
        from .adapters import ashby, greenhouse, lever, smartrecruiters, workday

        try:
            if (ref := greenhouse.parse_ref(url)) and ref.board:
                self.greenhouse.add(ref.board.lower())
            elif (lv := lever.parse_ref(url)):
                self.lever.add(lv[0].lower())
            elif (ab := ashby.parse_ref(url)) and ab[0]:
                self.ashby.add(ab[0])
            elif (wd := workday.parse_ref(url)) and not wd.recruiting:
                self.workday.add((wd.host, wd.tenant, wd.site))
            elif (sr := smartrecruiters.parse_ref(url)):
                self.smartrecruiters.add(sr.company)
        except Exception:
            return

    def counts(self) -> str:
        text = (f"{len(self.greenhouse)} Greenhouse boards, {len(self.lever)} Lever, {len(self.ashby)} Ashby, "
                f"{len(self.workday)} Workday sites, {len(self.smartrecruiters)} SmartRecruiters, {len(self.lists)} lists")
        text += f"; {self.remembered} of the sites remembered from earlier lists" if self.remembered else ""
        text += f"; {self.yc}" if self.yc else ""
        text += f"; {self.handshake}" if self.handshake else ""
        return text + (f"; {self.unanswered} site(s) didn't answer, even on a second try" if self.unanswered else "")


def load_sources(paths: Paths, tracker_urls: Iterable[str]) -> Sources:
    data = load_yaml(paths.root / "data" / "sources.yaml") or {}
    src = Sources(greenhouse={b.lower() for b in data.get("greenhouse", [])}, lever=set(data.get("lever", [])),
                  ashby=set(data.get("ashby", [])), smartrecruiters=set(data.get("smartrecruiters", [])),
                  lists=list(data.get("lists", [])))
    for w in data.get("workday", []):
        src.workday.add((w["host"], w["tenant"], w["site"]))
    for url in tracker_urls:  # the companies he has applied to before (read here, never written anywhere)
        if url:
            src.add_link(url)
    return src



# --------------------------------------------------------------------------- feeds learned from the lists
# Vatsal, 2026-12-17: every search rebuilt its companies from the lists' current rows, so a company whose postings left
# the lists was never read again (Notion's Full Stack internship, published Nov 6, was never seen). Feeds learned from
# the lists are kept in data/learned_sources.json (git-ignored) and read by every later search; one no list has linked
# for a year is dropped. The tracker's companies are never written there.

LEARNED_FILE = "learned_sources.json"
FORGET_AFTER_DAYS = 365
_KINDS = ("greenhouse", "lever", "ashby", "workday", "smartrecruiters")


def _learned_path(paths: Paths) -> Path:
    return paths.root / "data" / LEARNED_FILE


def load_learned(paths: Paths) -> dict[str, dict[str, dict[str, str]]]:
    try:
        data = json.loads(_learned_path(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {k: dict(data.get(k) or {}) for k in (*_KINDS, "short_links")}


def _feeds_of(src: Sources) -> dict[str, set[str]]:
    return {"greenhouse": set(src.greenhouse), "lever": set(src.lever), "ashby": set(src.ashby),
            "workday": {"|".join(w) for w in src.workday}, "smartrecruiters": set(src.smartrecruiters)}


def add_learned(src: Sources, learned: dict[str, dict[str, dict[str, str]]]) -> None:
    """The feeds earlier searches learned from the lists, beside today's; `remembered` counts the ones only they add."""
    before = sum(len(v) for v in _feeds_of(src).values())
    src.greenhouse |= set(learned["greenhouse"])
    src.lever |= set(learned["lever"])
    src.ashby |= set(learned["ashby"])
    src.smartrecruiters |= set(learned["smartrecruiters"])
    for key in learned["workday"]:
        parts = key.split("|")
        if len(parts) == 3 and all(parts):
            src.workday.add((parts[0], parts[1], parts[2]))
    src.remembered = sum(len(v) for v in _feeds_of(src).values()) - before


def remember_feeds(learned: dict[str, dict[str, dict[str, str]]], from_lists: Sources, today: date) -> None:
    stamp = today.isoformat()
    for kind, keys in _feeds_of(from_lists).items():
        for key in keys:
            learned[kind].setdefault(key, {"first_seen": stamp})["last_seen"] = stamp
    cutoff = (today - timedelta(days=FORGET_AFTER_DAYS)).isoformat()
    for kind in (*_KINDS, "short_links"):
        learned[kind] = {k: v for k, v in learned[kind].items()
                         if (v.get("last_seen") or v.get("first_seen") or stamp) >= cutoff}


def save_learned(paths: Paths, learned: dict[str, dict[str, dict[str, str]]]) -> None:
    path = _learned_path(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(learned, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


# --------------------------------------------------------------------------- filters


# "Master's/PhD" in a title is open to master's students: Applied Materials' "AI/Machine Learning Engineering Intern-
# Master's/PhD" read as PhD-only (2026-12-16)
_MASTERS_OR_PHD = re.compile(r"(?i)\b(?:master[’']?s?|ms|m\.s\.)\s*(?:/|,|&|\bor\b|\band\b)\s*(?:ph\.?\s?d\.?|doctoral)"
                             r"|\bph\.?\s?d\.?\s*(?:/|,|&|\bor\b|\band\b)\s*(?:master[’']?s?\b|ms\b|m\.s\.)")

# one posting for several levels, the first of them entry level: "Provider Operations Business Analyst I/II/III"
# (Lifetime, 2026-12-31) and "Software Development Engineer I, II & III" are open to a new graduate
_LEVEL_SEP = r"\s*(?:[/,&]|-|\u2013|\band\b|\bor\b|\bto\b|\s)+\s*"
_FROM_LEVEL_ONE = re.compile(rf"(?i)\b(i|1){_LEVEL_SEP}(?:ii|2)\b(?:{_LEVEL_SEP}(?:iii|iv|3|4)\b)*")


def _blocking_word(title: str) -> str:
    """The word in a title that rules the posting out: seniority or a degree level, another discipline, a non-U.S.
    gender tag. '' when nothing does."""
    title = _FROM_LEVEL_ONE.sub(r"\1 ", _MASTERS_OR_PHD.sub(" master's ", title))
    if _DATA_OR_SOFTWARE_JOB.search(title):
        title = _TEAM.sub(" ", title)
    word = next((m for rule in (SENIOR, NOT_FIELD, NOT_US_TITLE) if (m := rule.search(title))), None)
    return (word.group(0).strip().lower() or "?") if word else ""


def title_blocked(title: str) -> bool:
    return bool(_blocking_word(title))


def wanted(title: str, location: str, url: str = "", early: bool = False) -> bool:
    """A posting worth reading: early career (in its title, or `early` when its source says so), in his field, not
    ruled out by a title word, in the U.S."""
    if not title or title_blocked(title):
        return False
    return bool((early or EARLY.search(title)) and FIELD.search(title)) and _in_us(location, url)


def dropped_by(title: str, early: bool = False) -> str:
    """The title rule that leaves an early-career posting out of the search: the word that blocks it, or "no field
    word". '' for a title the search wants, and for one that isn't early career (most of every feed)."""
    if not (early or EARLY.search(title)):
        return ""
    word = _blocking_word(title)
    return f"blocked: {word}" if word else "" if FIELD.search(title) else "no field word"


def _in_us(location: str, url: str) -> bool:
    if url and (NOT_US_PATH.search(url) or _abroad_by_path(url)):
        return False
    # a list of places is in the U.S. when one of them is: Proofpoint's "Draper, UT; Toronto, Canada; Pittsburgh, PA"
    # was dropped for its Toronto (2026-12-07)
    return not location or any(_us_place(part) for part in re.split(r"\s*;\s*|\s+\|\s+", location) if part.strip())


# A U.S. town with a namesake abroad, told by the state after it: "Dublin, OH", "Vienna, VA" and "Vancouver, Washington" were
# left out of every search as abroad (2027-01-02). Another name after the state ("Milan, MI, Italy") decides instead
_TOWN = re.compile(rf"^\s*(?:(?i:remote|hybrid)\s*[,-]\s*)?([^,;|]+?)\s*(?:,|\s[-\u2013])\s*"
                   rf"(?:((?i:{_STATE_NAMES}|washington|new york))|({_STATES}))\b(?!\s*,\s*[^\W\d])")
# A state's code that is also that very city's country or province says nothing: "Hyderabad, IN", "Amsterdam, NH"
_SAME_CODE = {
    "IN": r"india|bengaluru|bangalore|hyderabad|pune|chennai|mumbai|delhi|gurgaon|gurugram|noida|kolkata|ahmedabad|kochi|"
          r"coimbatore|trivandrum|thiruvananthapuram|jaipur|indore|chandigarh",
    "CA": r"canada|toronto|vancouver|montreal|ottawa|calgary|edmonton|mississauga|quebec|winnipeg",
    "DE": r"germany|berlin|munich|frankfurt|d(?:ü|ue?)sseldorf|darmstadt|walldorf|nuremberg",
    "IL": r"israel|tel aviv|haifa|yokneam|jerusalem|herzliya|ra'?anana|petah", "AR": r"argentina|buenos aires",
    "CO": r"colombia|bogota|medellin|cork|dublin", "DC": r"bogota", "ID": r"indonesia|jakarta", "LA": r"lagos|paris",
    "MA": r"krakow", "MI": r"milan", "MD": r"madrid", "CT": r"barcelona", "NH": r"amsterdam", "SD": r"karachi",
    "TN": r"chennai|coimbatore", "WA": r"perth",
}


_STATE_NEXT = re.compile(rf"^\s+(?:((?i:{_STATE_NAMES}|washington|new york))|({_STATES}))\b")
_STATE_BEFORE = re.compile(rf"(?:\b((?i:{_STATE_NAMES}|washington|new york))|\b({_STATES}))\s+$")


def _own_code(place: str, code: Optional[str]) -> bool:
    return bool(code and code in _SAME_CODE and re.search(_SAME_CODE[code], place, re.I))


def _us_town(location: str) -> bool:
    m = _TOWN.match(location)
    return m is not None and not _own_code(m.group(1), m.group(3))


def _abroad_by_path(url: str) -> bool:
    """The link's own words name a place abroad: /job/Armenia-Yerevan/... Not for a U.S. town of that name, which has its
    state or the country beside it: /job/Vienna-VA/..., /job/VA---Vienna/..., /job/US-OH-Dublin/..."""
    for part in urlparse(url).path.replace("-", " ").split("/"):
        for m in NOT_US.finditer(part):
            state = _STATE_NEXT.search(part[m.end():]) or _STATE_BEFORE.search(part[:m.start()])
            if not (re.search(r"\bUSA?\b|(?i:united states)", part) or (state and not _own_code(m.group(0), state.group(2)))):
                return True
    return False


def abroad(location: str) -> bool:
    """The location names a place outside the U.S. and none in it."""
    return bool(NOT_US.search(location)) and not _in_us(location, "")


def _us_place(location: str) -> bool:
    if NOT_US.search(location) and not re.search(r"(?i)united states|\bUSA\b|\bUS\b", location):
        return _us_town(location)
    return bool(US.search(location))


def _ts(value: Any) -> Optional[datetime]:
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):  # Lever: milliseconds
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
        text = str(value).replace("Z", "+00:00")
        when = datetime.fromisoformat(text)
        return when if when.tzinfo else when.replace(tzinfo=timezone.utc)
    except (ValueError, OSError):
        return None


def workday_req(path: str) -> str:
    """'.../Intern---Data-Science--SMAI_JR117444' -> 'jr117444' (the req id helper stores, lowercased). The same id
    `job_id_from_url` reads: '_R-00197087' is 'r-00197087', never 'r' (a stored 'r' hid every later R- posting as
    already seen, 2026-11-24)."""
    # a repost suffix is 1 or 2 digits ("_R12345-1"); a longer part is the id's own: "_R-26-21766", "_REQ-2026-2559"
    # were read as "r-26" and "req-2026", which hid every later posting in that series (2026-12-02)
    m = re.search(r"_([A-Za-z]*-?\d[\w-]*?)(?:-\d{1,2})?/?$", path or "")
    return m.group(1).lower() if m else ""


# --------------------------------------------------------------------------- sources


def scan_greenhouse(board: str, since: datetime, get: Callable[..., Any]) -> list[Found]:
    r = get(FEEDS["greenhouse"].format(board))
    if r is None:
        return []
    out = []
    for j in r.get("jobs", []):
        title = j.get("title") or ""
        first, updated = _ts(j.get("first_published")), _ts(j.get("updated_at"))
        when = first
        if (first and updated and updated >= since and (updated - first).days >= REUSED_AFTER_DAYS
                and EARLY.search(title)):
            when = updated  # reused for a new season: Octaura's 2027 intern posting kept its 2025 date
        if not when or when < since:
            continue
        out.append(Found(url=f"https://job-boards.greenhouse.io/{board}/jobs/{j['id']}",
                         company=j.get("company_name") or board, title=title,
                         location=(j.get("location") or {}).get("name") or "", ats="greenhouse", source="greenhouse",
                         posted_at=when.isoformat(), job_id=str(j["id"])))
    return out


def scan_lever(company: str, since: datetime, get: Callable[..., Any]) -> list[Found]:
    items = get(FEEDS["lever"].format(company))
    if not isinstance(items, list):
        return []
    out = []
    for j in items:
        when = _ts(j.get("createdAt"))
        if not when or when < since:
            continue
        cats = j.get("categories") or {}
        out.append(Found(url=j.get("hostedUrl") or f"https://jobs.lever.co/{company}/{j.get('id')}",
                         company=company, title=j.get("text") or "", location=cats.get("location") or "",
                         ats="lever", source="lever", posted_at=when.isoformat(), job_id=j.get("id")))
    return out


def scan_ashby(org: str, since: datetime, get: Callable[..., Any]) -> list[Found]:
    data = get(FEEDS["ashby"].format(org))
    if not isinstance(data, dict):
        return []
    out = []
    for j in data.get("jobs", []):
        when = _ts(j.get("publishedAt"))
        if not when or when < since or j.get("isListed") is False:
            continue
        out.append(Found(url=j.get("jobUrl") or f"https://jobs.ashbyhq.com/{org}/{j.get('id')}", company=org,
                         title=j.get("title") or "", location=j.get("location") or "", ats="ashby", source="ashby",
                         posted_at=when.isoformat(), job_id=j.get("id")))
    return out


def scan_workday(site: tuple[str, str, str], since: datetime, post: Callable[..., Any]) -> list[Found]:
    host, tenant, name = site
    today = datetime.now(timezone.utc)
    out: dict[str, Found] = {}
    for term in WORKDAY_TERMS:
        data = post(f"https://{host}/wday/cxs/{tenant}/{name}/jobs",
                    {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": term})
        if not isinstance(data, dict):
            return list(out.values())
        for j in data.get("jobPostings", []):
            posted = (j.get("postedOn") or "").lower()
            if "today" in posted:
                when = today
            elif "yesterday" in posted:
                when = today - timedelta(days=1)
            else:
                continue
            if when < since - timedelta(days=1):
                continue
            path = j.get("externalPath") or ""
            url = f"https://{host}/{name}{path}"
            out.setdefault(url, Found(url=url, company=tenant, title=j.get("title") or "",
                                      location=j.get("locationsText") or "", ats="workday", source="workday",
                                      posted_at=when.date().isoformat(), job_id=workday_req(path) or None))
    return list(out.values())


def scan_smartrecruiters(company: str, since: datetime, get: Callable[..., Any]) -> list[Found]:
    out: dict[str, Found] = {}
    for term in SMARTRECRUITERS_TERMS:
        data = get(f"https://api.smartrecruiters.com/v1/companies/{company}/postings?limit=100&q={term}")
        if not isinstance(data, dict):
            return list(out.values())
        for j in data.get("content", []):
            when = _ts(j.get("releasedDate"))
            if not when or when < since:
                continue
            loc = j.get("location") or {}
            url = f"https://jobs.smartrecruiters.com/{company}/{j.get('id')}"
            out.setdefault(url, Found(url=url, company=(j.get("company") or {}).get("name") or company,
                                      title=j.get("name") or "", location=loc.get("fullLocation") or ", ".join(
                                          x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x),
                                      ats="smartrecruiters", source="smartrecruiters", posted_at=when.isoformat(),
                                      job_id=str(j.get("id"))))
    return list(out.values())


# a list can write a title URL-encoded: Equitable's Taleo internship came as "Marketing Insights %26 Analytics"
# (2026-12-16). Only punctuation escapes are read, so "100% remote" stays as it is
_ESCAPED = re.compile(r"%(2[0-9A-F]|3[A-F]|40|5[BD])", re.I)


def _unescaped(text: str) -> str:
    return _ESCAPED.sub(lambda m: chr(int(m.group(1), 16)), html.unescape(text))


def parse_list(text: str, source: str) -> tuple[list[Found], list[str]]:
    """SimplifyJobs-style README tables: rows aged 0d or 1d, and every link (to learn feeds). A list can lag: New-Grad
    didn't update from Nov 18 to Nov 21 4:30pm, so Friday's postings came in already 1d old and no search saw them
    (2026-11-22). The search drops the rows an earlier one saw (dedupe)."""
    found, links = [], []
    company = ""
    for row in re.findall(r"<tr>(.*?)</tr>", text, re.S):
        cells = re.findall(r"<td>(.*?)</td>", row, re.S)
        if len(cells) < 5:
            continue
        first = re.sub(r"<[^>]+>", "", cells[0]).replace("🔥", "").strip()
        if first != "↳":
            company = _unescaped(first)
        # the Apply link is the fourth cell, or the fifth when a Terms column comes first (the off-season list,
        # 2026-12-17: "Winter 2026" sat where the link was looked for, so the list gave nothing)
        m = next((m for c in cells[3:] if (m := re.search(r'href="([^"]+)"[^>]*>\s*<img[^>]+alt="Apply"', c))),
                 None)
        if not m:
            continue  # closed postings have no Apply link
        link = clean_url(html.unescape(m.group(1)))
        links.append(link)
        age = re.fullmatch(r"([01])d", re.sub(r"<[^>]+>", "", cells[-1]).strip())
        if not age:
            continue
        title = _unescaped(re.sub(r"<[^>]+>", "", cells[1])).strip()
        # cities are split by <br>, </br> or <br/>: JP Morgan's "Columbus, OH</br>NYC" read as "OHNYC" (2026-11-23)
        location = re.sub(r"<[^>]+>", "", html.unescape(re.sub(r"</?br\s*/?>", "; ", cells[2]))).strip()
        posted = datetime.now(timezone.utc).date() - timedelta(days=int(age.group(1)))
        found.append(Found(url=link, company=company, title=re.sub(r"\s*🎓|\s*🛂|\s*🇺🇸", "", title).strip(),
                           location=location, ats=detect_ats(link), source=source, posted_at=posted.isoformat()))
    return found, links



# Markdown tables (speedyapply's and vanshb03's lists, Vatsal, 2026-12-17): "| Company | Position | Location | Salary |
# Posting | Age |" with "2d", or "| Company | Role | Location | Application/Link | Date Posted |" with "Dec 17". Each row's
# Apply image is a link, straight to the posting or through a link shortener (SHORT_LINK_HOSTS).
_MD_APPLY = re.compile(r'<a\s+href="([^"]+)"[^>]*>\s*<img[^>]+alt="Apply"|\[\s*<img[^>]+alt="Apply"[^>]*>\s*\]\(([^)\s]+)\)',
                       re.I)
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"), start=1)}
_TITLE_MARKS = re.compile(r"\s*(?:🎓|🛂|🇺🇸|🔥|🔒)")


def _md_plain(cell: str) -> str:
    text = re.sub(r"<[^>]+>", "", html.unescape(re.sub(r"</?br\s*/?>", "; ", cell)))
    return _unescaped(re.sub(r"\*\*|__", "", text)).strip()


def _age_days(cell: str, today: date) -> Optional[int]:
    """"0d", "15m", "3h", "2w", "1mo", or a date ("Dec 17", "Dec 17, 2026")."""
    text = _md_plain(cell).lower()
    m = re.fullmatch(r"(\d+)\s*(mo|d|h|m|w)", text)
    if m:
        n = int(m.group(1))
        return {"mo": 30 * n, "d": n, "h": 0, "m": 0, "w": 7 * n}[m.group(2)]
    m = re.fullmatch(r"([a-z]{3})[a-z]*\.?\s+(\d{1,2})(?:,?\s*(\d{4}))?", text)
    if m and m.group(1) in _MONTHS:
        year = int(m.group(3)) if m.group(3) else today.year
        try:
            when = date(year, _MONTHS[m.group(1)], int(m.group(2)))
            if when > today and not m.group(3):  # "Dec 30" read on Jan 2 was last year
                when = date(year - 1, when.month, when.day)
        except ValueError:
            return None
        return (today - when).days
    return None


# A list that dates rows by the employer's posting day ("Dec 18") adds many of them a day or two later: Unanet,
# Tepa, Teleflex and Sephora appeared dated Dec 18 after the Dec 19 searches, so "0 or 1 days old" never saw them
# (2026-12-20). Rows up to 3 days old are read; ones an earlier search saw are known and dropped by dedupe.
MD_DATED_MAX_AGE_DAYS = 3


def _is_dated(cell: str) -> bool:
    return not re.fullmatch(r"\d+\s*(?:mo|d|h|m|w)", _md_plain(cell).lower())


def parse_md_list(text: str, source: str, today: Optional[date] = None) -> tuple[list[Found], list[str]]:
    """A markdown table list: rows aged 0 or 1 days (3 when dated), and every Apply link (to learn feeds), as
    parse_list does."""
    today = today or datetime.now(timezone.utc).date()
    found, links = [], []
    cols: dict[str, int] = {}
    company = ""
    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            cols = {} if not line.strip() else cols
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        names = [_md_plain(c).lower() for c in cells]
        if "company" in names and any(n in ("role", "position", "title") for n in names):
            cols = {}
            for i, n in enumerate(names):
                key = ("company" if n == "company" else "title" if n in ("role", "position", "title")
                       else "location" if n == "location" else "age" if n in ("age", "date posted", "posted", "date")
                       else "")
                if key and key not in cols:
                    cols[key] = i
            continue
        if not cols or all(re.fullmatch(r":?-+:?", c) for c in cells if c):
            continue
        m = next((m for c in cells if (m := _MD_APPLY.search(c))), None)
        if not m:
            continue  # closed postings have no Apply link
        link = html.unescape(m.group(1) or m.group(2))
        link = link if _is_short(link) else clean_url(link)
        links.append(link)

        def cell(key: str) -> str:
            i = cols.get(key)
            return cells[i] if i is not None and i < len(cells) else ""

        name = _md_plain(cell("company")).replace("🔥", "").strip()
        if name and name != "↳":
            company = name
        age = _age_days(cell("age"), today)
        if age is None or age > (MD_DATED_MAX_AGE_DAYS if _is_dated(cell("age")) else 1):
            continue
        title = _TITLE_MARKS.sub("", _md_plain(cell("title"))).strip()
        posted = today - timedelta(days=age)
        found.append(Found(url=link, company=company, title=title, location=_md_plain(cell("location")),
                           ats="" if _is_short(link) else detect_ats(link), source=source,
                           posted_at=posted.isoformat()))
    return found, links


# Link shorteners some lists use for every Apply link (vanshb03's go.vansh.nyc): one redirect hop is the posting. Each
# is looked up once and kept in data/learned_sources.json; a search looks up at most MAX_NEW_SHORT_LINKS new ones,
# today's rows first, so the shortener isn't flooded (the rest come in later searches).
SHORT_LINK_HOSTS = ("go.vansh.nyc",)
MAX_NEW_SHORT_LINKS = 300


def _is_short(url: str) -> bool:
    return (urlparse(url).hostname or "").lower() in SHORT_LINK_HOSTS


def resolve_short_links(parsed: list[tuple[list[Found], list[str]]], learned: dict[str, dict[str, dict[str, str]]],
                        locate: Callable[[str], Optional[str]], today: date,
                        cap: int = MAX_NEW_SHORT_LINKS, workers: int = 8) -> list[tuple[list[Found], list[str]]]:
    """Each list's rows and links with short links replaced by the postings they point to. A fresh row whose link
    can't be looked up yet is left out: the next search tries again while it's fresh."""
    cache, stamp = learned["short_links"], today.isoformat()
    fresh = [f.url for rows, _ in parsed for f in rows if _is_short(f.url)]
    rest = [link for _, links in parsed for link in links if _is_short(link)]
    todo = [u for u in dict.fromkeys(fresh + rest) if u not in cache][:cap]
    if todo:
        with ThreadPoolExecutor(workers) as pool:
            for short, real in zip(todo, pool.map(lambda u: _safe_locate(locate, u), todo)):
                if real and not _is_short(real):
                    cache[short] = {"url": clean_url(real), "last_seen": stamp}

    def real_url(url: str) -> Optional[str]:
        if not _is_short(url):
            return url
        entry = cache.get(url)
        if not entry:
            return None
        entry["last_seen"] = stamp
        return entry["url"]

    out = []
    for rows, links in parsed:
        kept = []
        for f in rows:
            url = real_url(f.url)
            if url:
                f.url, f.ats = url, f.ats or detect_ats(url)
                kept.append(f)
        out.append((kept, [u for link in links if (u := real_url(link))]))
    return out


def _safe_locate(locate: Callable[[str], Optional[str]], url: str) -> Optional[str]:
    try:
        return locate(url)
    except Exception:
        return None


# --------------------------------------------------------------------------- the search


class Http:
    """Plain, honest requests (helper never disguises itself), with failures read as 'nothing there'. A read that fails
    for a passing reason (no connection, a 429, a 5xx) is tried once more after a pause, and one that fails again is
    counted, so the search says how many sites it missed: one scan lost 123 working Workday sites of 842 for a while,
    without a word (2026-12-31), and "0 new postings" reads the same as a search that saw nothing."""

    PAUSE = 3.0  # seconds before the one retry; a site's own Retry-After counts up to 20

    def __init__(self) -> None:
        import requests

        self.session = requests.Session()
        self.unanswered: set[str] = set()  # sites (links without their query) that failed twice

    def _send(self, method: str, url: str, **options: Any) -> Any:
        """The response, or None when it still can't be had."""
        for last in (False, True):
            try:
                r = self.session.request(method, url, **options)
            except Exception:
                r = None
            if r is not None and r.status_code != 429 and r.status_code < 500:
                return r
            if not last:
                asked = str(r.headers.get("Retry-After") or "") if r is not None else ""
                time.sleep(min(float(asked), 20) if asked.isdigit() else self.PAUSE)
        self.unanswered.add(url.partition("?")[0])
        return None

    def get(self, url: str) -> Any:
        r = self._send("GET", url, timeout=25)
        if r is None or r.status_code != 200:
            return None
        try:
            return r.json()
        except ValueError:
            return r.text

    def fetch(self, url: str) -> tuple[int, Any]:
        """The HTTP status with the JSON (or text), so a caller can stop at a 429 (never tried again here); status 0
        when unreachable."""
        try:
            r = self.session.get(url, timeout=25)
        except Exception:
            return 0, None
        if r.status_code != 200:
            return r.status_code, None
        try:
            return 200, r.json()
        except ValueError:
            return 200, r.text

    def post(self, url: str, payload: dict[str, Any]) -> Any:
        r = self._send("POST", url, json=payload, headers={"Accept": "application/json"}, timeout=25)
        return r.json() if r is not None and r.status_code == 200 else None

    def text(self, url: str) -> Optional[str]:
        r = self._send("GET", url, timeout=40)
        return r.text if r is not None and r.status_code == 200 else None

    def location(self, url: str) -> Optional[str]:
        """Where a short link points: its redirect's Location, one hop, never followed further."""
        try:
            r = self.session.get(url, timeout=15, allow_redirects=False)
        except Exception:
            return None
        where = r.headers.get("Location") if r.status_code in (301, 302, 303, 307, 308) else None
        return urljoin(url, where) if where else None


# Lists that hold only new-grad postings, by repository name: SimplifyJobs/New-Grad-Positions, vanshb03/New-Grad-2027.
# A plain "Software Engineer" there is early career: Fiery's, written for "a motivated new graduate" with a Master's in
# Computer Science, was dropped because its title has no such word (2026-12-31)
NEW_GRAD_LIST = re.compile(r"(?i)/new-?grad")


def read_list(url: str, text: str, today: Optional[date] = None) -> tuple[list[Found], list[str]]:
    """One of the lists in sources.yaml: its fresh rows and every link."""
    source = "list: " + "/".join(urlparse(url).path.split("/")[1:3])
    rows, links = parse_list(text, source) if "<tr>" in text else parse_md_list(text, source, today)
    if NEW_GRAD_LIST.search(url):
        for f in rows:
            f.early = True
    return rows, links


def search(paths: Paths, hours: float, known_urls: set[str], known_ids: set[str], tracker_urls: Iterable[str],
           http: Optional[Http] = None, workers: int = 8) -> tuple[list[Found], Sources]:
    http = http or Http()
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    sources = load_sources(paths, tracker_urls)
    learned = load_learned(paths)
    today = datetime.now(timezone.utc).date()
    found: list[Found] = []
    parsed: list[tuple[list[Found], list[str]]] = []
    for url in sources.lists:
        text = http.text(url)
        if not text:
            continue
        parsed.append(read_list(url, text, today))
    from_lists = Sources()
    for rows, links in resolve_short_links(parsed, learned, getattr(http, "location", lambda u: None), today):
        found += rows
        for link in links:
            sources.add_link(link)
            from_lists.add_link(link)
    add_learned(sources, learned)  # after today's links, so `remembered` counts only what memory adds
    if parsed:  # a search that read no list learns nothing and forgets nothing
        remember_feeds(learned, from_lists, today)
        save_learned(paths, learned)
    yc = _yc_part(paths, sources, http)
    jobs: list[Callable[[], list[Found]]] = []
    jobs += [lambda b=b: scan_greenhouse(b, since, http.get) for b in sorted(sources.greenhouse)]
    jobs += [lambda c=c: scan_lever(c, since, http.get) for c in sorted(sources.lever)]
    jobs += [lambda o=o: scan_ashby(o, since, http.get) for o in sorted(sources.ashby)]
    jobs += [lambda s=s: scan_workday(s, since, http.post) for s in sorted(sources.workday)]
    jobs += [lambda c=c: scan_smartrecruiters(c, since, http.get) for c in sorted(sources.smartrecruiters)]
    # YC's pages are read beside the feed scans (in a thread of its own); its new companies are checked for boards
    # once the feeds are read, since those checks ask the feeds' own hosts (find_yc.search_part)
    feeds_done = threading.Event()
    yc_pool = ThreadPoolExecutor(1) if yc is not None else None
    yc_found = yc_pool.submit(_yc_jobs, paths, yc, http, hours, deepcopy(sources), feeds_done) if yc_pool else None
    try:
        with ThreadPoolExecutor(workers) as pool:
            for batch in pool.map(lambda job: _safe(job), jobs):
                found += batch
    finally:
        feeds_done.set()
    if yc_pool is not None and yc_found is not None:
        found += _safe(yc_found.result)
        yc_pool.shutdown()
        sources.yc = yc.counts()
    sources.unanswered = len(getattr(http, "unanswered", ()))
    sources.near = near_misses(found, known_urls, known_ids)
    new = dedupe([f for f in found if wanted(f.title, f.location, f.url, f.early)], known_urls, known_ids)
    return drop_adp_twins(new, known_urls, http.get), sources


def near_misses(found: list[Found], known_urls: set[str], known_ids: set[str]) -> list[dict[str, str]]:
    """The fresh early-career postings in the U.S. that only a title rule left out, with the rule, so the session can
    see what the search hid: a night with 0 new postings had 22 good ones behind these rules (2026-12-31)."""
    kept = dedupe([f for f in found if dropped_by(f.title, f.early) and _in_us(f.location, f.url)], known_urls,
                  known_ids)
    rows = [{"why": dropped_by(f.title, f.early), "company": f.company, "title": f.title, "location": f.location,
             "posted_at": str(f.posted_at or ""), "source": f.source, "url": f.url} for f in kept]
    return sorted(rows, key=lambda r: (r["why"], r["company"].lower(), r["title"].lower()))


def _yc_part(paths: Paths, sources: Sources, http: Any) -> Any:
    """YC's hiring companies, the boards found for them before added to the search's feeds (Vatsal, 2026-12-29). None
    when the YC part can't run: a search never fails because of it."""
    fetch = getattr(http, "fetch", None)
    if fetch is None:
        return None
    try:
        from . import find_yc

        part = find_yc.prepare(paths, fetch, datetime.now(timezone.utc))
        find_yc.add_boards(sources, part)
        return part
    except Exception:
        return None


def _yc_jobs(paths: Paths, part: Any, http: Any, hours: float, scanned: Sources,
             feeds_done: Optional[threading.Event] = None) -> list[Found]:
    """YC's own pages, read while the feeds are, and new YC companies' boards, after them (find_yc.search_part)."""
    from . import find_yc

    return find_yc.search_part(paths, part, http.fetch, http.get, hours, datetime.now(timezone.utc), scanned,
                               feeds_done)


def _safe(job: Callable[[], list[Found]]) -> list[Found]:
    try:
        return job()
    except Exception:
        return []


_JOB_IN_PATH = re.compile(r"\d{4,}|[0-9a-f]{8}-[0-9a-f]{4}-", re.I)


def _path_key(url: str) -> str:
    """The link's path when it names one job (a job number or id in it), else ''. A page address that every job on a
    site shares, with the job in the query (/embed/job_app?token=, /careers?gh_jid=, /hr/job?jid=), matched any
    posting on any site with that address, so one known link hid every new one (0 new postings, 2026-11-18)."""
    path = urlparse(url).path.rstrip("/").lower()
    return path if _JOB_IN_PATH.search(path) else ""


def _icims_key(url: str) -> str:
    """An iCIMS job number belongs to the company's site, whichever of its two hosts the link names:
    careers-leye.icims.com/jobs/3562/job and leye.jibeapply.com/jobs/3562 are one job (Lettuce, 2026-12-01)."""
    parsed = urlparse(url)
    site = re.match(r"(?:careers-|jobs-)?([a-z0-9-]+)\.(?:icims|jibeapply)\.com$", (parsed.hostname or "").lower())
    number = re.match(r"/jobs/(\d+)(?:/|$)", parsed.path)
    return f"icims:{site.group(1)}#{number.group(1)}" if site and number else ""


def dedupe(found: list[Found], known_urls: set[str], known_ids: set[str]) -> list[Found]:
    """Drop what he applied to or listed already (by job id or link), and repeats across sources (a feed's link wins
    over a list's)."""
    ids = {job_id_key(i) for i in known_ids} - {""}
    paths_known = {key for key in (_path_key(u) for u in known_urls if u) if key}
    # a job number on the company's own site: iCIMS on either host, Oracle under any of the tenant's sites (INL,
    # 2026-12-30), Amazon, Google and Microsoft with or without the title in the link (2027-01-02)
    links_known = ({normalize_url(u) for u in known_urls if u} | {_icims_key(u) for u in known_urls if u}
                   | {site_job_key(u) for u in known_urls if u}) - {""}
    out: dict[str, Found] = {}
    taken_ids: set[str] = set()
    taken_links: set[str] = set()
    # a feed's link wins, then a list's, then YC's page (a company's own board is filled by helper; YC's is yours), then
    # Handshake's, where at most a few applications a day are filled and the Submit click is yours
    last = {"yc": 2, HANDSHAKE: 3}
    for f in sorted(found, key=lambda f: last.get(f.source, 1 if f.source.startswith("list") else 0)):
        # a list's link carries no id of its own, and its ".../application?embed=true" ending hid the Ashby posting
        # the feed had already found (DriveWealth, 2026-11-18): read the id from the link and compare clean links
        key_id = job_id_key(f.job_id or job_id_from_url(f.url))
        link = normalize_url(f.url) or ""
        path = _path_key(f.url)
        site_key = _icims_key(f.url) or site_job_key(f.url)
        if (f.url in known_urls or (key_id and key_id in ids) or (path and path in paths_known)
                or (link and link in links_known) or (site_key and site_key in links_known)):
            continue
        if (key_id and key_id in taken_ids) or (link and link in taken_links) or (site_key and site_key in taken_links):
            continue
        key = f"{f.company.lower()}|{f.title.lower()}|{f.location.lower()}"
        if key not in out and not any(f.url == g.url for g in out.values()):
            out[key] = f
            taken_ids.add(key_id)
            taken_links.update({link, site_key})
    for f in out.values():
        f.how = "you apply" if f.ats in YOU_APPLY else "helper fills"
    return list(out.values())


_ADP_JOB_DATA = ("https://workforcenow.adp.com/mascsr/default/careercenter/public/events/staffing/v1/job-requisitions/"
                 "{job}?cid={cid}&lang=en_US&locale=en_US")


def adp_numbers(url: str, get: Callable[[str], Any]) -> set[str]:
    """Every number ADP gives the job behind this link (see ats.adp_job), from the public data its page reads."""
    ref = adp_job(url)
    if ref is None:
        return set()
    numbers = {ref[1]}
    data = get(_ADP_JOB_DATA.format(cid=ref[0], job=ref[1]))
    if isinstance(data, dict):
        numbers.add(str(data.get("itemID") or "").lower())
        for field in (data.get("customFieldGroup") or {}).get("stringFields") or []:
            if (field.get("nameCode") or {}).get("codeValue") == "ExternalJobID":
                numbers.add(str(field.get("stringValue") or "").lower())
    return numbers - {""}


def drop_adp_twins(found: list[Found], known_urls: Iterable[str], get: Callable[[str], Any]) -> list[Found]:
    """Drop an ADP job that's already known, or already among these, under its other number."""
    taken = {ref[1] for u in known_urls if (ref := adp_job(u))}
    kept: list[Found] = []
    for f in found:
        numbers = adp_numbers(f.url, get)
        if numbers & taken:
            continue
        taken |= numbers
        kept.append(f)
    return kept


# --------------------------------------------------------------------------- eligibility


def real_company(page: Optional[str], listed: str) -> str:
    """The page's company, unless it gave only a placeholder: then the list's name stays (UKG's "Unknown",
    2026-11-20; iCIMS's "UNAVAILABLE" for Lettuce Entertain You, 2026-12-01)."""
    if not page or page.strip().lower() in ("unknown", "?", "unavailable", "not available", "n/a",
                                            # the site, not the employer (Vatsal, 2026-12-29)
                                            "y combinator", "ycombinator", "work at a startup", "wellfound"):
        return listed
    words = re.findall(r"[A-Za-z]+", listed or "")
    if len(words) > 1 and re.sub(r"[^a-z]", "", page.lower()) == "".join(w[0] for w in words).lower():
        return listed  # a site host's initials: Taleo's kp.taleo.net read as "Kp" for Kaiser Permanente (2026-12-24)
    return page


def real_title(page: Optional[str], listed: str) -> str:
    """The page's role title, unless it gave none: TalentLink's page title is "Jobs" (Spectrum Brands, 2026-12-20)."""
    from .adapters.generic import PLACEHOLDER_TITLE

    return page if page and page.strip() and not PLACEHOLDER_TITLE.match(page) else listed


def check_all(paths: Paths, cfg: Any, found: list[Found], limit: int = 100) -> None:
    """The same checks as `helper apply --dry-run`, for up to `limit` postings; the real company, title and location
    replace what the feed showed."""
    from .apply import fetch_job
    from .eligibility import check_eligibility, load_applications
    from .keywords import extract_keywords
    from .models import CapsFile, Profile
    from .validate import RunOptions, load_context

    run = RunOptions(projects_per_resume=cfg.projects_per_resume, bullets_per_item=cfg.bullets_per_item,
                     grad_date=cfg.default_grad_date)
    ctx = load_context(paths, cfg, run)
    profile = Profile.model_validate(load_yaml(paths.profile))
    caps = CapsFile.model_validate(load_yaml(paths.caps))
    applications = load_applications(paths.db(cfg))

    def one(f: Found) -> None:
        try:
            if f.source == HANDSHAKE:
                from .find_handshake import read

                job = read(f)
            else:
                job = fetch_job(f.url, purpose="resume" if f.how == "you apply" else "apply")
        except Exception as exc:
            message = (str(exc).splitlines() or [type(exc).__name__])[0][:160]
            if TRANSIENT.search(message):  # Nelnet's SSLError (2026-11-17) isn't a reason to skip the posting
                f.error = message
            else:  # closed, or not a posting at all
                f.eligibility = {"recommendation": "unreadable", "blockers": [message]}
            return
        keywords = extract_keywords(job.description_text, ctx.master, ctx.vocab, ctx.project_sets, ctx.families)
        e = check_eligibility(job, cfg, caps=caps, applications=applications, profile=profile, keywords=keywords)
        f.company = real_company(job.company, f.company)
        f.title = real_title(job.role_title, f.title)
        f.location = job.location or f.location
        f.eligibility = {"recommendation": e.recommendation, "grad_date": e.grad_date,
                         "blockers": [x.message for x in e.flags if x.level == "blocker"],
                         # a possible duplicate is only a note, but the hunt has to see it before picking (Chiesi on
                         # its two SuccessFactors sites, 2026-12-26)
                         "warnings": [x.message for x in e.flags if x.level == "warning" or x.id == "possible_duplicate"]}

    # read over plain HTTP, several at a time (YC's posting pages too, 2026-12-29)
    feeds = [f for f in found[:limit] if f.ats in ("greenhouse", "lever", "ashby", "workday", "smartrecruiters", "yc")]
    pages = [f for f in found[:limit] if f not in feeds]  # company sites open a hidden browser: one at a time
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(one, feeds))
    for f in pages:
        one(f)


def save(folder: Path, found: list[Found], near: Iterable[dict[str, str]] = ()) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "candidates.json"
    for name, rows in ((path.name, [asdict(f) for f in found]), (NEAR_FILE, list(near))):
        (folder / name).write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    return path


def summary(found: list[Found], sources: Sources, hours: float, path: str) -> str:
    def blocked(f: Found) -> bool:
        return bool(f.eligibility.get("blockers"))

    def line(i: int, f: Found) -> str:
        warn = f" [{'; '.join(w[:60] for w in f.eligibility.get('warnings', []))}]" if f.eligibility.get("warnings") else ""
        return (f"  {i:>2}. {f.company} | {f.title} | {f.location or '?'} | {f.ats} | {str(f.posted_at or '')[:16]}"
                f"{warn}\n      {f.url}")

    checked = [f for f in found if f.eligibility]
    fills = [f for f in checked if not blocked(f) and f.how == "helper fills"]
    yours = [f for f in checked if not blocked(f) and f.how == "you apply"]
    skipped = [f for f in checked if blocked(f)]
    unchecked = [f for f in found if not f.eligibility]
    out = [f"{len(found)} new postings from the last {hours:g} hours ({sources.counts()})."]
    n = 0
    for name, group in (("helper fills", fills), ("you apply (helper builds the resume; `helper assist`)", yours)):
        out.append(f"\nEligible, {name}: {len(group)}")
        for f in group:
            n += 1
            out.append(line(n, f))
    if skipped:
        out.append(f"\nIneligible (on the list as skipped): {len(skipped)}")
        out += [f"  - {f.company} | {f.title}: {f.eligibility['blockers'][0][:110]}" for f in skipped]
    if unchecked:
        out.append(f"\nNot checked (unreadable this time, or beyond --limit; run `helper apply <url> --dry-run` "
                   f"first): {len(unchecked)}")
        for f in unchecked:
            n += 1
            out.append(line(n, f) + (f"\n      couldn't read it: {f.error}" if f.error else ""))
    out.append(f"\nSaved: {path}")
    if sources.near:
        out.append(f"Left out by their titles only: {len(sources.near)} early-career postings ({NEAR_FILE}, beside it)")
    return "\n".join(out)
