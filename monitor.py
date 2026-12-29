import html
import json
import os
import re
import smtplib
import sys
import time
import uuid
from email.message import EmailMessage
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from functools import partial
from urllib.parse import quote, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:  # optional: lets you keep the two Telegram values in a local .env file
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # e.g. GitHub Actions, where only `requests` is installed
    pass

TELEGRAM_BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip().strip("\"'")
TELEGRAM_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip().strip("\"'")
# Optional email copy of every alert, so Claude can read the jobs through the Gmail connector.
# Leave these three secrets unset and nothing changes: only Telegram is used.
SMTP_USER = os.environ.get("SMTP_USER", "").strip()                 # sending Gmail address
SMTP_APP_PASSWORD = os.environ.get("SMTP_APP_PASSWORD", "").replace(" ", "").strip()  # Gmail app password
EMAIL_TO = os.environ.get("EMAIL_TO", "").strip()                   # the alerts-only address
SENT_THIS_RUN = []           # (job, years) pairs that were sent to Telegram in this run
STATE_FILE = "seen_jobs.json"
MAX_ALERTS_PER_RUN = 30      # leftovers are sent on the next run (avoids Telegram rate limits)
MAX_RETRIES = 3              # give up on a job whose description keeps failing to load
FAIL_ALERT_AFTER = 3         # Telegram alert when a source fails this many runs in a row
PRUNE_AFTER_DAYS = 45        # forget job IDs not seen in any successful fetch for this long
WORKDAY_MAX_JOBS = 200       # max postings read per Workday company (20 per page)
RUN_BUDGET_SECONDS = 480     # after this, no new job-description downloads (rest wait for next run)
WORKDAY_BUDGET_SECONDS = 200 # max time spent listing Workday companies per run
WORKDAY_PER_RUN = 6          # Workday companies fetched per run (oldest first, round-robin)
WORKDAY_DELAY = 4            # seconds between Workday requests
WORKDAY_SEARCH = "India"     # keyword sent to Workday, so the 200-job limit isn't used up abroad
BACKFILL_EXISTING = True     # True: alert for matching roles that ALREADY exist when a company is
                             # first seen. False: silently record them, alert only on new postings.
MAX_DESC_FETCHES_PER_RUN = 250  # cap on description downloads per run; the rest wait for the next run

# ---------- EXPERIENCE FILTER (Tuned for 3 YOE) ----------
MIN_YEARS = 2          # skip jobs whose MAXIMUM stated experience is below this
MAX_YEARS = 4          # skip jobs whose MINIMUM stated experience is above this
ALLOW_UNKNOWN = True   # True: still alert when the posting doesn't state years of experience

# ---------- HTTP session with retries ----------
session = requests.Session()
session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; PersonalJobMonitor/1.0)"})
_retry = Retry(total=3, backoff_factor=2, status_forcelist=[429, 500, 502, 503, 504],
               allowed_methods=frozenset(["GET", "POST"]))
session.mount("https://", HTTPAdapter(max_retries=_retry))

wd_session = requests.Session()
wd_session.headers.update(session.headers)
wd_session.mount("https://", HTTPAdapter(max_retries=Retry(
    total=2, backoff_factor=2, status_forcelist=[500, 502, 503, 504],
    respect_retry_after_header=False,
    allowed_methods=frozenset(["GET", "POST"]))))


class RateLimited(Exception):
    """The site answered 429 repeatedly. Not a real failure: try again next run."""


# ---------- FILTERS (Tuned for Java + Spring Boot + Agentic AI / Spring AI) ----------
ROLE_REGEX = re.compile(
    r"software\s+(engineer|developer|development\s+engineer)|\bsde\b|\bswe\b|"
    r"back-?end|full[\s-]?stack|\bjava\b|\bspring\b|microservices|"
    r"\b(ai|ml|genai|llm)\b|machine\s+learning|generative\s+ai|agentic|\brag\b|"
    r"data\s+engineer|\bdatabricks\b|\bkafka\b|member\s+of\s+technical\s+staff|"
    r"platform\s+engineer|applied\s+(scientist|engineer)",
    re.I,
)
EXCLUDE_REGEX = re.compile(
    r"\b(sales|account\s+executive|marketing|recruit\w*|counsel|legal|payroll|"
    r"customer\s+success|solutions?\s+(architect|consultant)|"
    r"test(er|ing)?|qa|sdet|quality\s+(assurance|engineer))\b",
    re.I,
)
JUNIOR_TITLE = re.compile(
    r"\b(intern|internship|trainee|graduate|fresher|apprentice|junior|entry[\s-]level|"
    r"new\s+grad|campus)\b", re.I)

# Removed "sr" so you don't miss 3 YOE "Sr. Software Engineer" roles at FinTechs/GCCs
TOO_SENIOR_TITLE = re.compile(
    r"\b(principal|distinguished|director|vice\s+president|vp|head\s+of|fellow|"
    r"lead|manager|architect)\b|"
    r"\bstaff\s+(software|engineer|data|backend|machine|ai|ml)", re.I)

# Strict Description Skill Filter: Must mention Java/Spring OR Agentic AI/LLM/Kafka
SKILL_DESC_REGEX = re.compile(
    r"\b(java|spring(\s*(boot|ai|framework|mvc|data|security|cloud|batch))?|hibernate|jpa|langchain4j|agentic|ai\s*agent|tool\s*calling|"
    r"mcp|model\s*context\s*protocol|llm|generative\s*ai|\brag\b|pgvector|kafka|microservices)\b",
    re.I,
)

LOCATION_REGEX = re.compile(
    r"\b(india|bengaluru|bangalore|hyderabad|pune|gurugram|gurgaon|chennai|noida|mumbai|delhi)\b",
    re.I,
)
MULTI_LOCATION = re.compile(r"^\d+\s+locations?$", re.I)

# ==============================================================================
# 1. GREENHOUSE
# ==============================================================================
GREENHOUSE = {
    # Original Repo Companies
    "stripe": "Stripe",
    "anthropic": "Anthropic",
    "databricks": "Databricks",
    "mongodb": "MongoDB",
    "twilio": "Twilio",
    "razorpaysoftwareprivatelimited": "Razorpay",
    "groww": "Groww",
    "okta": "Okta",
    "rubrik": "Rubrik",
    "gitlab": "GitLab",
    "elastic": "Elastic",
    "airbnb": "Airbnb",
    "coinbase": "Coinbase",
    "datadog": "Datadog",
    "observeai": "Observe.AI",
    "figma": "Figma",
    "scaleai": "Scale AI",
    "coupang": "Coupang",
    "ethoslife": "Ethos",
    "zscaler": "Zscaler",
    "samsara": "Samsara",
    "newrelic": "New Relic",
    "legion": "Legion",
    "cleoindia": "Cleo",
    "superapp": "SuperApp",
    # Added ₹17 LPA+ FinTechs, SaaS & AI Companies
    "slice": "Slice",
    "bitgo": "BitGo",
    "druva": "Druva",
    "cloudflare": "Cloudflare",
    "robinhood": "Robinhood",
    "affirm": "Affirm",
    # Found by Discover Job Slugs (28 Dec)
    "fourkites": "FourKites",
    "ADYEN": "Adyen",
}

# ==============================================================================
# 2. LEVER
# ==============================================================================
LEVER = {
    # Original Repo Companies
    "cred": "CRED",
    "meesho": "Meesho",
    "zeta": "Zeta",
    "hevodata": "Hevo Data",
    "paytm": "Paytm",
    "fampay": "FamPay",
    # Added ₹17 LPA+ Startups, Commerce & Logistics
    "greenlight": "Greenlight",
    "porter": "Porter",
    # Found by Discover Job Slugs (28 Dec)
    "nium": "Nium",
}

# ==============================================================================
# 3. ASHBY
# ==============================================================================
ASHBY = {
    # Original Repo Companies
    "openai": "OpenAI",
    "sarvam": "Sarvam AI",
    "snowflake": "Snowflake",
    "notion": "Notion",
    "composio": "Composio",
    "aiprise": "AiPrise",
    "elevenlabs": "ElevenLabs",
    "Kognitos": "Kognitos",
    "harvey": "Harvey",
    "supa": "Supa",
    "overview": "Overview",
    # Added ₹17 LPA+ AI & Modern Tech
    "bureau": "Bureau",
    "linear": "Linear",
    "supabase": "Supabase",
    "perplexity": "Perplexity",
    # Found by Discover Job Slugs (28 Dec)
    "TEKION": "Tekion",
    "AIRWALLEX": "Airwallex",
}

# ==============================================================================
# 4. SMARTRECRUITERS
# ==============================================================================
SMARTRECRUITERS = {
    # Original Repo Companies
    "SWIGGY": "Swiggy",
    "Freshworks": "Freshworks",
    "grab": "Grab",
    "unacademy": "Unacademy",
    "cars24": "Cars24",
    "PHONEPELIMITED": "PhonePe",
    "BoschGroup": "Bosch",
    # Added ₹17 LPA+ GCCs & Digital Engineering
    "Experian": "Experian",
    # Found by Discover Job Slugs (28 Dec)
    "LENDINGKART": "Lendingkart",
    "UPSTOX": "Upstox",
    "TURTLEMINT": "Turtlemint",
}

# ==============================================================================
# 5. WORKDAY  (paste the careers page URL exactly as your browser shows it)
# ==============================================================================
WORKDAY = [
    ("NVIDIA", "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite"),
    ("Salesforce", "https://salesforce.wd12.myworkdayjobs.com/External_Career_Site"),
    ("Mastercard", "https://mastercard.wd1.myworkdayjobs.com/CorporateCareers"),
    ("Workday", "https://workday.wd5.myworkdayjobs.com/Workday"),
    ("Walmart", "https://walmart.wd504.myworkdayjobs.com/WalmartExternal"),
    ("PayPal", "https://paypal.wd1.myworkdayjobs.com/jobs"),
    ("Adobe", "https://adobe.wd5.myworkdayjobs.com/external_experienced"),
    ("Target", "https://target.wd5.myworkdayjobs.com/targetcareers"),
    ("Cisco", "https://cisco.wd5.myworkdayjobs.com/Cisco_Careers"),
    ("Accenture", "https://accenture.wd103.myworkdayjobs.com/AccentureCareers"),
    ("Bank of America", "https://ghr.wd1.myworkdayjobs.com/lateral-ba_continuum"),
    # Added 28 Dec from the Perufitlife Workday list (16 Nov 2026). Not yet tested on live sites.
    ("Deutsche Bank", "https://db.wd3.myworkdayjobs.com/DBWebsite"),
    ("Citi", "https://citi.wd5.myworkdayjobs.com/2"),
    ("Barclays", "https://barclays.wd3.myworkdayjobs.com/External_Career_Site_Barclays"),
    ("BlackRock", "https://blackrock.wd1.myworkdayjobs.com/BlackRock_Professional"),
    ("Fidelity", "https://fmr.wd1.myworkdayjobs.com/fidelitycareers"),
    ("State Street", "https://statestreet.wd1.myworkdayjobs.com/Global"),
    ("Wells Fargo", "https://wf.wd1.myworkdayjobs.com/WellsFargoJobs"),
    ("Remitly", "https://remitly.wd5.myworkdayjobs.com/Remitly_Careers"),
    ("Postman", "https://postman.wd108.myworkdayjobs.com/careers"),
    ("Sprinklr", "https://sprinklr.wd1.myworkdayjobs.com/careers"),
    ("Zendesk", "https://zendesk.wd1.myworkdayjobs.com/zendesk"),
    ("TransUnion", "https://transunion.wd5.myworkdayjobs.com/transunion"),
    ("BrowserStack", "https://browserstack.wd3.myworkdayjobs.com/External"),
    ("Uniphore", "https://uniphore.wd503.myworkdayjobs.com/Uniphore"),
    ("Equifax", "https://equifax.wd5.myworkdayjobs.com/External"),
    # Intel, Visa and Morgan Stanley addresses are confirmed by the Perufitlife list; run: run `python monitor.py --check`
    ("Intel", "https://intel.wd1.myworkdayjobs.com/External"),
    ("Visa", "https://visa.wd5.myworkdayjobs.com/Visa"),
    ("Morgan Stanley", "https://ms.wd5.myworkdayjobs.com/External"),
    # Addresses not found. Add the real URL, then remove the "#":
    # ("JioStar", ""),
    # ("Sabre", ""),
    # ("BlackLine", ""),
    # ("Vertex", ""),
    # Goldman Sachs is read by goldman_jobs() above. JPMorgan Chase is read by jpmorgan_jobs().
]

# ---------- YOUR TIERS (a direction, not a rule; see the Company Tiers document) ----------
# Shown on every alert so you can see at once where a job sits. Names must match the display
# names used in the dictionaries above. Companies not listed here show as "Other".
TIERS = {
    "Tier 3 (top target)": {"Morgan Stanley", "Deutsche Bank", "Goldman Sachs", "JPMorgan Chase",
        "Wells Fargo", "Bank of America", "PhonePe", "Razorpay", "CRED", "Visa", "PayPal",
        "American Express"},
    "Tier 2 (mid-range)": {"Citi", "HSBC", "Standard Chartered", "Barclays", "Fidelity", "BlackRock",
        "Intuit", "Remitly", "Kotak Mahindra Bank", "IDFC FIRST Bank", "Pine Labs", "Juspay", "Zeta",
        "Navi", "Groww", "Zerodha", "Paytm", "MobiKwik", "PolicyBazaar", "Perfios", "Signzy",
        "Smallcase", "Mastercard", "State Street", "Adyen", "Airwallex", "Nium", "Tekion"},
    "Tier 1 (practice)": {"TCS", "Infosys", "Wipro", "HCLTech", "Tech Mahindra", "Cognizant",
        "Capgemini", "Accenture", "EPAM Systems", "Publicis Sapient", "Upstox", "Lendingkart",
        "Turtlemint", "FourKites"},
}


def tier_of(company):
    for label, names in TIERS.items():
        if company in names:
            return label
    return "Other"


# ---------- SAFETY ----------
def redact(text: str) -> str:
    """Never let the bot token reach the logs."""
    return str(text).replace(TELEGRAM_BOT_TOKEN, "***") if TELEGRAM_BOT_TOKEN else str(text)


# ---------- TEXT HELPERS ----------
def to_text(raw: str) -> str:
    """Turn (possibly escaped) HTML into plain text, keeping line breaks."""
    text = html.unescape(raw or "")
    text = re.sub(r"(?i)<\s*(br|/p|/li|/div|/h\d|/ul|/ol)[^>]*>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text).replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\s*\n\s*", "\n", text).strip()


YEARS_REGEX = re.compile(
    r"(?<![\d.])(\d{1,2})(?:\.\d)?\s*(?:\+|plus)?\s*"
    r"(?:(?:-|–|—|to)\s*(\d{1,2})(?:\.\d)?\s*\+?\s*)?"
    r"(?:years?|yrs?)\b", re.I)
EXPERIENCE_WORDS = re.compile(
    r"experien|\bexp\b|hands[\s-]on|professional|industry|develop|engineering|building|"
    r"working|programming|coding", re.I)
COMPANY_HISTORY = re.compile(
    r"\b(past|last|founded|history|for(\s+(over|more\s+than|nearly))?)\s*$", re.I)


def experience_range(text):
    """(low, high) of the most demanding experience statement, or None. high may be None."""
    found = []
    for match in YEARS_REGEX.finditer(text):
        before = text[max(0, match.start() - 60):match.start()]
        after = text[match.end():match.end() + 80].split("\n")[0]
        if COMPANY_HISTORY.search(before) or re.match(r"\s*(ago|old\b|of\s+age)", after, re.I):
            continue
        low = int(match.group(1))
        if low <= 20 and EXPERIENCE_WORDS.search(f"{before} {after}"):
            high = int(match.group(2)) if match.group(2) else None
            found.append((low, high))
    return max(found, key=lambda item: item[0]) if found else None


def experience_ok(years):
    if years is None:
        return ALLOW_UNKNOWN
    low, high = years
    return low <= MAX_YEARS and (high is None or high >= MIN_YEARS)


def title_ok(title):
    return bool(ROLE_REGEX.search(title)) and not (
        EXCLUDE_REGEX.search(title) or JUNIOR_TITLE.search(title)
        or TOO_SENIOR_TITLE.search(title))


# ---------- FETCHERS ----------
def get_json(url, **kwargs):
    response = session.get(url, timeout=30, **kwargs)
    response.raise_for_status()
    return response.json()


def wd_request(method, url, **kwargs):
    for attempt in range(3):
        time.sleep(WORKDAY_DELAY * (attempt + 1))
        response = wd_session.request(method, url, timeout=30, **kwargs)
        if response.status_code != 429:
            response.raise_for_status()
            return response.json()
    raise RateLimited(url)


def make_job(source, job_id, company, title, location, url, desc=None, fetch=None):
    return {"id": f"{source}:{job_id}", "company": company, "title": title or "",
            "location": location or "", "url": url, "desc": desc, "fetch": fetch}


def greenhouse_jobs(slug, company):
    base = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"

    def detail(job_id):
        return lambda: {"desc": to_text(get_json(f"{base}/{job_id}").get("content", ""))}

    return [make_job(f"gh:{slug}", j["id"], company, j["title"],
                     (j.get("location") or {}).get("name"), j["absolute_url"],
                     fetch=detail(j["id"]))
            for j in get_json(base)["jobs"]]


def lever_jobs(slug, company):
    jobs = []
    for j in get_json(f"https://api.lever.co/v0/postings/{slug}", params={"mode": "json"}):
        categories = j.get("categories") or {}
        places = categories.get("allLocations") or [categories.get("location")]
        parts = [j.get("descriptionPlain") or ""]
        parts += [f"{item.get('text', '')}\n{to_text(item.get('content', ''))}"
                  for item in j.get("lists") or []]
        parts.append(j.get("additionalPlain") or "")
        jobs.append(make_job(f"lv:{slug}", j["id"], company, j.get("text"),
                             ", ".join(p for p in places if p), j["hostedUrl"],
                             desc="\n".join(parts)))
    return jobs


def ashby_jobs(slug, company):
    jobs = []
    for j in get_json(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")["jobs"]:
        if not j.get("isListed", True):
            continue
        places = [j.get("location")]
        places += [s.get("location") for s in j.get("secondaryLocations") or []]
        address = (j.get("address") or {}).get("postalAddress") or {}
        places.append(address.get("addressCountry"))
        jobs.append(make_job(
            f"as:{slug}", j["id"], company, j.get("title"),
            ", ".join(dict.fromkeys(p for p in places if p)), j["jobUrl"],
            desc=j.get("descriptionPlain") or to_text(j.get("descriptionHtml", ""))))
    return jobs


def smartrecruiters_jobs(slug, company):
    base = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"

    def detail(job_id):
        def load():
            ad = get_json(f"{base}/{job_id}").get("jobAd") or {}
            sections = (ad.get("sections") or {}).values()
            return {"desc": to_text("\n".join(s.get("text", "") for s in sections))}
        return load

    jobs, offset = [], 0
    while True:
        data = get_json(base, params={"country": "in", "limit": 100, "offset": offset})
        for j in data.get("content", []):
            city = (j.get("location") or {}).get("city")
            jobs.append(make_job(
                f"sr:{slug}", j["id"], company, j.get("name"),
                f"{city}, India" if city else "India",
                f"https://jobs.smartrecruiters.com/{slug}/{j['id']}", fetch=detail(j["id"])))
        offset += 100
        if not data.get("content") or offset >= data.get("totalFound", 0):
            return jobs


def parse_workday_url(url):
    parsed = urlparse(url)
    parts = [p for p in parsed.path.split("/")
             if p and not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", p)]  # drop "en-US"
    if not parsed.netloc or not parts:
        raise ValueError(f"Not a full Workday careers URL: {url!r}")
    return f"{parsed.scheme}://{parsed.netloc}", parsed.netloc.split(".")[0], parts[0]


def workday_jobs(company, careers_url, deadline):
    host, tenant, site = parse_workday_url(careers_url)
    api = f"{host}/wday/cxs/{tenant}/{site}"

    def detail(path):
        def load():
            info = wd_request("GET", api + path)["jobPostingInfo"]
            places = [info.get("location"), *(info.get("additionalLocations") or []),
                      (info.get("country") or {}).get("descriptor")]
            return {"desc": to_text(info.get("jobDescription", "")),
                    "location": ", ".join(p for p in places if p)}
        return load

    jobs = []
    for offset in range(0, WORKDAY_MAX_JOBS, 20):
        body = {"appliedFacets": {}, "limit": 20, "offset": offset,
                "searchText": WORKDAY_SEARCH}
        page = wd_request("POST", f"{api}/jobs", json=body).get("jobPostings", [])
        for posting in page:
            path = posting.get("externalPath")
            if path:
                jobs.append(make_job(
                    f"wd:{tenant}/{site}", path.rsplit("/", 1)[-1], company,
                    posting.get("title"), posting.get("locationsText"),
                    f"{host}/{site}{path}", fetch=detail(path)))
        if len(page) < 20 or time.monotonic() > deadline:
            break
    return jobs


# ---------- GOLDMAN SACHS (own careers site, higher.gs.com) ----------
# Goldman is not on Greenhouse, Lever, Ashby or Workday. Its careers page asks a GraphQL
# service for the job list. The query below is the same one the page itself sends
# (seen in the browser's Network tab on 28 Dec 2026). If Goldman changes its site this
# reader will fail and the usual "source is broken" alert will tell you.
GS_API = "https://api-higher.gs.com/gateway/api/v1/graphql"
GS_PAGE_SIZE = 20
GS_MAX_PAGES = 15            # 300 jobs at most per run
GS_DELAY = 2                 # seconds between requests
GS_QUERY = ("query GetRoles($searchQueryInput: RoleSearchQueryInput!) {\n"
            "  roleSearch(searchQueryInput: $searchQueryInput) {\n    totalCount\n    items {\n"
            "      roleId\n      corporateTitle\n      jobTitle\n      jobFunction\n"
            "      locations {\n        primary\n        state\n        country\n        city\n      }\n"
            "      status\n      division\n      skills\n    }\n  }\n}")
GS_INDIA = [{"filter": "India", "subFilters": [
    {"filter": "Karnataka", "subFilters": [{"filter": "Bengaluru", "subFilters": []}]},
    {"filter": "Maharashtra", "subFilters": [{"filter": "Mumbai", "subFilters": []}]},
    {"filter": "Telangana", "subFilters": [{"filter": "Hyderabad", "subFilters": []}]}]}]


def goldman_jobs(company):
    jobs, seen_ids = [], set()
    for page_number in range(GS_MAX_PAGES):
        body = {"operationName": "GetRoles", "query": GS_QUERY, "variables": {"searchQueryInput": {
            "page": {"pageSize": GS_PAGE_SIZE, "pageNumber": page_number},
            "sort": {"sortStrategy": "RELEVANCE", "sortOrder": "DESC"},
            "filters": [{"filterCategoryType": "LOCATION", "filters": GS_INDIA}],
            "experiences": ["EARLY_CAREER", "PROFESSIONAL"], "searchTerm": ""}}}
        headers = {"Content-Type": "application/json", "Origin": "https://higher.gs.com",
                   "Referer": "https://higher.gs.com/",
                   "x-higher-request-id": str(uuid.uuid4()), "x-higher-session-id": str(uuid.uuid4())}
        time.sleep(GS_DELAY)
        response = session.post(GS_API, json=body, headers=headers, timeout=30)
        response.raise_for_status()
        payload = response.json()
        if payload.get("errors"):
            raise ValueError(f"Goldman GraphQL error: {str(payload['errors'])[:200]}")
        result = (payload.get("data") or {}).get("roleSearch") or {}
        items = result.get("items") or []
        for item in items:
            role_id = str(item.get("roleId") or "")
            if not role_id or role_id in seen_ids or item.get("status") not in (None, "POSTED", "OPEN"):
                continue
            seen_ids.add(role_id)
            number = (item.get("externalSource") or {}).get("sourceId") or role_id.split("_")[0]
            places = [", ".join(p for p in (loc.get("city"), loc.get("state"), loc.get("country")) if p)
                      for loc in (item.get("locations") or [])]
            # The level (Analyst, Associate, Vice President) goes into the title, so the normal
            # title filter drops Vice President and above and keeps Analyst and Associate.
            title = f"{item.get('jobTitle') or ''} ({item.get('corporateTitle') or ''}) - {item.get('jobFunction') or ''}"
            info = " ".join(str(x) for x in (item.get("division"), item.get("jobFunction"),
                                             " ".join(item.get("skills") or [])) if x)
            job = make_job("gs", role_id, company, title, "; ".join(places) or "India",
                           f"https://higher.gs.com/roles/{number}", desc=info)
            job["skill_free"] = True  # the list has no full description: judge by title and level
            jobs.append(job)
        if len(items) < GS_PAGE_SIZE or len(seen_ids) >= (result.get("totalCount") or 0):
            break
    return jobs


# ---------- JPMORGAN CHASE (Oracle Recruiting Cloud, jpmc.fa.oraclecloud.com) ----------
# Not on Workday. The careers page asks an Oracle REST address for the job list. This is the
# same address the page itself uses (seen in the browser's Network tab on 28 Dec 2026).
# locationId 300000000289360 is "India" (confirmed from the page's own location list).
JPM_HOST = "https://jpmc.fa.oraclecloud.com"
JPM_SITE = "CX_1001"
JPM_INDIA = "300000000289360"
JPM_PAGE_SIZE = 25
JPM_MAX_PAGES = 12           # 300 jobs at most per run
JPM_DELAY = 2


def oracle_jobs(company, host, site, location_id, page_size, job_url):
    """Oracle Recruiting Cloud list (JPMorgan, American Express). job_url has {id} in it."""
    jobs, seen_ids, total = [], set(), None
    for page in range(JPM_MAX_PAGES):
        finder = (f"findReqs;siteNumber={site},"
                  "facetsList=WORK_LOCATIONS%3BWORKPLACE_TYPES%3BTITLES%3BCATEGORIES%3B"
                  "ORGANIZATIONS%3BPOSTING_DATES%3BFLEX_FIELDS%3BLOCATIONS,"
                  f"limit={page_size},offset={page * page_size},locationId={location_id},"
                  "sortBy=POSTING_DATES_DESC")
        url = (f"{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
               f"?onlyData=true&expand=requisitionList.workLocation,requisitionList.secondaryLocations"
               f"&finder={finder}")
        time.sleep(JPM_DELAY)
        response = session.get(url, timeout=30, headers={"Accept": "application/json",
                                                         "Referer": host + "/"})
        response.raise_for_status()
        entry = (response.json().get("items") or [{}])[0]
        total = entry.get("TotalJobsCount", total)
        listing = entry.get("requisitionList") or []
        for item in listing:
            job_id = str(item.get("Id") or "")
            if not job_id or job_id in seen_ids:
                continue
            seen_ids.add(job_id)
            places = [item.get("PrimaryLocation")] + [
                loc.get("Name") for loc in (item.get("secondaryLocations") or [])]
            family = item.get("JobFamily") or ""
            # The job family goes into the title so the normal title filter can see it.
            # Titles with Lead, Director and similar words are dropped as too senior.
            title = f"{item.get('Title') or ''} - {family}" if family else (item.get("Title") or "")
            info = " ".join(x for x in (family, item.get("JobFunction"),
                                        item.get("ShortDescriptionStr")) if x)
            job = make_job("jp" if "jpmc" in host else "or", job_id, company, title,
                           "; ".join(p for p in places if p) or "India",
                           job_url.format(id=job_id), desc=info)
            job["skill_free"] = True  # the list has only a short description: judge by title
            jobs.append(job)
        if len(listing) < page_size or len(seen_ids) >= (total or 0):
            break
    return jobs


def jpmorgan_jobs(company):
    return oracle_jobs(company, JPM_HOST, JPM_SITE, JPM_INDIA, JPM_PAGE_SIZE,
                       f"{JPM_HOST}/hcmUI/CandidateExperience/en/sites/{JPM_SITE}/job/{{id}}")


# American Express: same Oracle system. Address seen in the user's Network tab on 28 Dec 2026.
# locationId 300000000228786 is expected to be India (to be confirmed from the response).
AMEX_HOST = "https://egug.fa.us2.oraclecloud.com"


def amex_jobs(company):
    return oracle_jobs(company, AMEX_HOST, "CX_1", "300000000228786", 10,
                       "https://careers.americanexpress.com/en/sites/CX_1/jobs/preview/{id}")


# ---------- HSBC (Eightfold careers platform, portal.careers.hsbc.com) ----------
# The careers page asks this public Eightfold address for the job list (seen in the browser's
# Network tab on 28 Dec 2026). The list has no description and no years of experience.
HSBC_API = "https://portal.careers.hsbc.com/api/apply/v2/jobs"
HSBC_PAGE_SIZE = 10
HSBC_MAX_PAGES = 20          # 200 jobs at most per run
HSBC_DELAY = 2


def hsbc_jobs(company):
    jobs, seen_ids, total = [], set(), None
    for page in range(HSBC_MAX_PAGES):
        params = {"domain": "hsbc.com", "start": page * HSBC_PAGE_SIZE, "num": HSBC_PAGE_SIZE,
                  "location": "India", "sort_by": "relevance"}
        time.sleep(HSBC_DELAY)
        response = session.get(HSBC_API, params=params, timeout=30,
                               headers={"Accept": "application/json"})
        response.raise_for_status()
        payload = response.json()
        total = payload.get("count", total)
        listing = payload.get("positions") or []
        for item in listing:
            job_id = str(item.get("id") or "")
            if not job_id or job_id in seen_ids:
                continue
            seen_ids.add(job_id)
            name = item.get("name") or item.get("posting_name") or ""
            unit = item.get("department") or item.get("business_unit") or ""
            place = item.get("location") or "; ".join(item.get("locations") or []) or "India"
            url = item.get("canonicalPositionUrl") or f"https://portal.careers.hsbc.com/careers/job/{job_id}"
            job = make_job("hs", job_id, company, name, place, url,
                           desc=" ".join(x for x in (name, unit, item.get("business_unit")) if x))
            job["skill_free"] = True  # no description in the list: judge by title
            jobs.append(job)
        if len(listing) < HSBC_PAGE_SIZE or len(seen_ids) >= (total or 0):
            break
    return jobs


# ---------- STANDARD CHARTERED (SAP SuccessFactors career site, jobs.standardchartered.com) ----------
# The search page asks this address for the job list with a POST (seen in the browser's Network
# tab on 28 Dec 2026). Page numbers start at 0. The list has no years of experience.
SC_HOST = "https://jobs.standardchartered.com"
SC_API = SC_HOST + "/services/recruiting/v1/jobs"
SC_MAX_PAGES = 60
SC_DELAY = 2


def standard_chartered_jobs(company):
    jobs, seen_ids = [], set()
    for page in range(SC_MAX_PAGES):
        body = {"locale": "en_GB", "pageNumber": page, "sortBy": "", "keywords": "INDIA",
                "location": "", "facetFilters": {}, "brand": "", "categoryId": 0,
                "alertId": "", "rcmCandidateId": "", "skills": []}
        time.sleep(SC_DELAY)
        response = session.post(SC_API, json=body, timeout=30, headers={
            "Content-Type": "application/json", "Origin": SC_HOST,
            "Referer": SC_HOST + "/search/?q=INDIA&locationsearch=&skillsSearch=false"})
        response.raise_for_status()
        results = response.json().get("jobSearchResult") or []
        new_on_page = 0
        for entry in results:
            item = entry.get("response") or {}
            job_id = str(item.get("id") or "")
            if not job_id or job_id in seen_ids:
                continue
            seen_ids.add(job_id)
            new_on_page += 1
            title = item.get("unifiedStandardTitle") or ""
            area = " ".join(item.get("mfield1") or [])
            place = "; ".join(x.strip() for x in (item.get("jobLocationShort") or [])) \
                + " | " + ", ".join(item.get("jobLocationCountry") or [])
            # Job page address format confirmed by the user: /job/<urlTitle>/<id>-en_GB
            url_title = item.get("unifiedUrlTitle") or item.get("urlTitle")
            link = (f"{SC_HOST}/job/{url_title}/{job_id}-en_GB" if url_title else
                    f"{SC_HOST}/search/?q={quote(title)}&locationsearch=&skillsSearch=false")
            job = make_job("sc", job_id, company, f"{title} - {area}".strip(" -"), place, link,
                           desc=f"{title} {area}")
            job["skill_free"] = True  # no description in the list: judge by title
            jobs.append(job)
        if not results or new_on_page == 0:
            break
    print(f"Standard Chartered: {page + 1} pages asked, {len(jobs)} unique jobs")
    return jobs


def board_sources():
    groups = (("gh", GREENHOUSE, greenhouse_jobs), ("lv", LEVER, lever_jobs),
              ("as", ASHBY, ashby_jobs), ("sr", SMARTRECRUITERS, smartrecruiters_jobs))
    return [(f"{prefix}:{slug}", company, partial(fetcher, slug, company))
            for prefix, companies, fetcher in groups
            for slug, company in companies.items()] + [
        ("gs:higher.gs.com", "Goldman Sachs", partial(goldman_jobs, "Goldman Sachs")),
        ("jp:jpmc.fa.oraclecloud.com", "JPMorgan Chase", partial(jpmorgan_jobs, "JPMorgan Chase")),
        ("hs:portal.careers.hsbc.com", "HSBC", partial(hsbc_jobs, "HSBC")),
        ("or:egug.fa.us2.oraclecloud.com", "American Express", partial(amex_jobs, "American Express")),
        ("sc:jobs.standardchartered.com", "Standard Chartered",
         partial(standard_chartered_jobs, "Standard Chartered"))]


def workday_sources(deadline):
    return [(f"wd:{url}", company, partial(workday_jobs, company, url, deadline))
            for company, url in WORKDAY]


def safe_fetch(source):
    key, company, fetch = source
    try:
        return key, company, fetch(), None
    except Exception as error:  # one broken company must not stop the run
        return key, company, [], error


# ---------- STATE ----------
def today():
    return datetime.now(timezone.utc).date().isoformat()


def load_state():
    empty = {"seen": {}, "sources": {}, "retries": {}, "backfill": BACKFILL_EXISTING}
    if not os.path.exists(STATE_FILE):
        return empty
    try:
        with open(STATE_FILE, encoding="utf-8") as file:
            data = json.load(file)
        if not data:
            return empty
        if all(isinstance(data.get(k), dict) for k in ("seen", "sources", "retries")):
            data.setdefault("backfill", BACKFILL_EXISTING)
            return data
    except (ValueError, AttributeError):
        pass
    # Unknown or damaged file: keep a copy and don't flood you with old jobs.
    os.replace(STATE_FILE, STATE_FILE + ".bak")
    print(f"{STATE_FILE} has an unknown format (saved as .bak). Recording current jobs silently.")
    return {**empty, "backfill": False}


def save_state(state):
    with open(STATE_FILE + ".tmp", "w", encoding="utf-8") as file:
        json.dump(state, file, indent=1, sort_keys=True)
    os.replace(STATE_FILE + ".tmp", STATE_FILE)


def prune(state):
    cutoff = (date.fromisoformat(today()) - timedelta(days=PRUNE_AFTER_DAYS)).isoformat()
    state["seen"] = {k: v for k, v in state["seen"].items() if v >= cutoff}


# ---------- TELEGRAM ----------
def send_telegram(message):
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": message[:4000], "parse_mode": "HTML",
               "disable_web_page_preview": "true"}
    try:
        response = session.post(url, data=payload, timeout=30)
        if response.ok:
            return True
        print(redact(f"Telegram error {response.status_code}: {response.text[:200]}"))
    except requests.RequestException as error:
        print(redact(f"Telegram error: {error}"))
    return False


def format_alert(job, years):
    if years is None:
        experience = "not stated"
    else:
        low, high = years
        experience = f"{low}+ years" if high is None else f"{low}-{high} years"
    return (f"🆕 <b>{html.escape(job['title'])}</b>\n"
            f"🏢 {html.escape(job['company'])}  ·  {tier_of(job['company'])}\n"
            f"📍 {html.escape(job['location'])}\n"
            f"🧭 Experience: {experience}\n"
            f"🔗 {html.escape(job['url'])}")


def format_email_line(job, years):
    if years is None:
        experience = "not stated"
    else:
        low, high = years
        experience = f"{low}+ years" if high is None else f"{low}-{high} years"
    return (f"{job['title']}\nCompany: {job['company']} ({tier_of(job['company'])})\nLocation: {job['location']}\n"
            f"Experience: {experience}\nLink: {job['url']}\n")


def send_email_digest(items):
    """One email per run with all new matching jobs. Does nothing unless the three secrets are set."""
    if not (items and SMTP_USER and SMTP_APP_PASSWORD and EMAIL_TO):
        return False
    message = EmailMessage()
    message["Subject"] = f"[JobAlert] {len(items)} new job(s)"
    message["From"] = SMTP_USER
    message["To"] = EMAIL_TO
    message.set_content("\n".join(format_email_line(job, years) for job, years in items))
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as server:
            server.login(SMTP_USER, SMTP_APP_PASSWORD)
            server.send_message(message)
        return True
    except Exception as error:  # an email problem must never stop the Telegram alerts
        print(str(error).replace(SMTP_APP_PASSWORD, "***"))
        return False


# ---------- MAIN ----------
def collect(state):
    """List every board. Returns (unseen jobs, sources that just hit the failure limit)."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(safe_fetch, board_sources()))

    deadline = time.monotonic() + WORKDAY_BUDGET_SECONDS
    queue = sorted(workday_sources(deadline),
                   key=lambda s: state["sources"].get(s[0], {}).get("last_try", ""))
    for source in queue[:WORKDAY_PER_RUN]:
        if time.monotonic() > deadline:
            break
        results.append(safe_fetch(source))
        info = state["sources"].setdefault(source[0], {})
        info["last_try"] = datetime.now(timezone.utc).isoformat()

    unseen, broken = [], []
    for key, company, jobs, error in results:
        info = state["sources"].setdefault(key, {})
        if isinstance(error, RateLimited):
            print(f"{company}: rate limited, will retry next run")
            continue
        if error:
            info["fails"] = info.get("fails", 0) + 1
            print(redact(f"{company} ({key}): {error}"))
            if info["fails"] == FAIL_ALERT_AFTER:
                broken.append(f"{company} ({key})")
            continue
        info["fails"] = 0
        if key.startswith(("gs:", "jp:", "hs:", "sc:", "or:")):
            print(f"{company}: {len(jobs)} jobs read")
        first_time = not info.get("initialized")
        info["initialized"] = True
        for job in jobs:
            if job["id"] in state["seen"] or (first_time and not state["backfill"]):
                state["seen"][job["id"]] = today()
            else:
                unseen.append(job)
    return unseen, broken


def process(jobs, state, started):
    sent = downloads = 0
    for job in jobs:
        if sent >= MAX_ALERTS_PER_RUN:
            break
        if job["id"] in state["seen"] or not title_ok(job["title"]):
            continue
        # Workday often says only "3 Locations": the job page has the real list
        unknown_place = job["fetch"] and (
            not job["location"] or MULTI_LOCATION.match(job["location"].strip()))
        if not unknown_place and not LOCATION_REGEX.search(job["location"]):
            continue

        if job["desc"] is None:
            if (downloads >= MAX_DESC_FETCHES_PER_RUN
                    or time.monotonic() - started > RUN_BUDGET_SECONDS):
                continue
            downloads += 1
            try:
                job.update(job["fetch"]())
                if not job["desc"]:
                    raise ValueError("empty description")
            except RateLimited:
                continue
            except Exception as error:
                tries = state["retries"].get(job["id"], 0) + 1
                state["retries"][job["id"]] = tries
                print(redact(f"{job['company']} - {job['title']}: {error}"))
                if tries >= MAX_RETRIES:
                    state["seen"][job["id"]] = today()
                    del state["retries"][job["id"]]
                continue

        years = experience_range(job["desc"])
        if (LOCATION_REGEX.search(job["location"])
                and (job.get("skill_free") or SKILL_DESC_REGEX.search(job["desc"]))
                and experience_ok(years)):
            if not send_telegram(format_alert(job, years)):
                continue  # not marked as seen, so it is retried next run
            sent += 1
            SENT_THIS_RUN.append((job, years))
            time.sleep(1.1)
        state["seen"][job["id"]] = today()
        state["retries"].pop(job["id"], None)
    return sent


def check():
    """Test every company address. Sends nothing and changes nothing."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(safe_fetch, board_sources()))
    results += [safe_fetch(s) for s in workday_sources(deadline=0)]  # first page only
    for key, company, jobs, error in results:
        status = "FAIL " if error else "OK   " if jobs else "EMPTY"
        detail = redact(error) if error else f"{len(jobs)} postings"
        print(f"{status} {company:<22} {key}  ->  {detail}")
    bad = sum(1 for r in results if r[3] or not r[2])
    print(f"\n{len(results) - bad} working, {bad} failing or empty")


def main():
    started = time.monotonic()
    state = load_state()
    sent = 0
    try:
        jobs, broken = collect(state)
        sent = process(jobs, state, started)
        send_email_digest(SENT_THIS_RUN)
        if broken:
            names = "\n".join(html.escape(name) for name in broken)
            send_telegram(f"⚠️ Failed {FAIL_ALERT_AFTER} runs in a row:\n{names}")
        prune(state)
    finally:
        save_state(state)
    print(f"Done: {sent} alerts sent.")


if __name__ == "__main__":
    check() if "--check" in sys.argv else main()
