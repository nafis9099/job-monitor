import html
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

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
STATE_FILE = "seen_jobs.json"
MAX_ALERTS_PER_RUN = 30      # leftovers are sent on the next run (avoids Telegram rate limits)
MAX_RETRIES = 3              # give up on a job whose description keeps failing to load
FAIL_ALERT_AFTER = 3         # Telegram alert when a source fails this many runs in a row
PRUNE_AFTER_DAYS = 45        # forget job IDs not seen in any successful fetch for this long
WORKDAY_MAX_JOBS = 200       # max postings read per Workday company (20 per page)
RUN_BUDGET_SECONDS = 480     # after this, no new job-description downloads (rest wait for next run)
WORKDAY_BUDGET_SECONDS = 200 # max time spent listing Workday companies per run
WORKDAY_PER_RUN = 10         # Workday companies fetched per run (oldest first, round-robin)
WORKDAY_DELAY = 2.5          # seconds between Workday requests
BACKFILL_EXISTING = True     # True: alert for matching roles that ALREADY exist when a company is
                             # first seen. False: silently record them, alert only on new postings.
MAX_DESC_FETCHES_PER_RUN = 250  # cap on description downloads per run; the rest wait for the next run

# ---------- EXPERIENCE FILTER (Tuned for 3 YOE) ----------
MIN_YEARS = 2          # skip jobs whose MAXIMUM stated experience is below this
MAX_YEARS = 5          # skip jobs whose MINIMUM stated experience is above this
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
    r"customer\s+success|solutions?\s+(architect|consultant))\b",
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
    r"\b(java|spring\s*boot|spring\s*ai|langchain4j|agentic|ai\s*agent|tool\s*calling|"
    r"mcp|model\s*context\s*protocol|llm|generative\s*ai|\brag\b|pgvector|kafka|microservices)\b",
    re.I,
)

LOCATION_REGEX = re.compile(
    r"\b(india|bengaluru|bangalore|hyderabad|pune|gurugram|gurgaon|chennai|noida|mumbai|delhi)\b",
    re.I,
)
MULTI_LOCATION = re.compile(r"^\d+\s+locations?$", re.I)

# ==============================================================================
# 1. GREENHOUSE (80 Companies)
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
    "coursera": "Coursera",
    # Added ₹17 LPA+ FinTechs, SaaS & AI Companies
    "slice": "Slice",
    "jupiter": "Jupiter",
    "smallcase": "Smallcase",
    "bitgo": "BitGo",
    "epifi": "Fi Money",
    "jar": "Jar",
    "cashfree": "Cashfree Payments",
    "juspay": "Juspay",
    "setu": "Setu",
    "pinelabs": "Pine Labs",
    "kreditbee": "KreditBee",
    "moneyview": "MoneyView",
    "lendingkart": "Lendingkart",
    "perfios": "Perfios",
    "upstox": "Upstox",
    "dhan": "Dhan",
    "indmoney": "INDmoney",
    "plumhq": "Plum",
    "acko": "Acko",
    "turtlemint": "Turtlemint",
    "m2pfintech": "M2P Fintech",
    "coindcx": "CoinDCX",
    "coinswitch": "CoinSwitch",
    "cleartax": "Clear (ClearTax)",
    "okcredit": "OkCredit",
    "openfinancial": "Open Financial",
    "yubi": "Yubi",
    "hyperverge": "HyperVerge",
    "finbox": "Finbox",
    "volopay": "Volopay",
    "signzy": "Signzy",
    "decentro": "Decentro",
    "postman": "Postman",
    "browserstack": "BrowserStack",
    "chargebee": "Chargebee",
    "icertis": "Icertis",
    "druva": "Druva",
    "sprinklr": "Sprinklr",
    "hasura": "Hasura",
    "yellowai": "Yellow.ai",
    "gupshup": "Gupshup",
    "uniphore": "Uniphore",
    "whatfix": "Whatfix",
    "darwinbox": "Darwinbox",
    "leadsquared": "LeadSquared",
    "confluent": "Confluent",
    "zendesk": "Zendesk",
    "docusign": "DocuSign",
    "splunk": "Splunk",
    "cloudflare": "Cloudflare",
    "robinhood": "Robinhood",
    "plaid": "Plaid",
    "affirm": "Affirm",
    "rippling": "Rippling",
}

# ==============================================================================
# 2. LEVER (35 Companies)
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
    "navi": "Navi",
    "greenlight": "Greenlight",
    "khatabook": "Khatabook",
    "zepto": "Zepto",
    "urbancompany": "Urban Company",
    "sharechat": "ShareChat",
    "dailyhunt": "Dailyhunt",
    "pratilipi": "Pratilipi",
    "udaan": "Udaan",
    "ninjacart": "Ninjacart",
    "jumbotail": "Jumbotail",
    "licious": "Licious",
    "curefit": "Cure.fit",
    "wakefit": "Wakefit",
    "atherenergy": "Ather Energy",
    "ultrahuman": "Ultrahuman",
    "kukufm": "Kuku FM",
    "porter": "Porter",
    "delhivery": "Delhivery",
    "blackbuck": "BlackBuck",
    "shiprocket": "Shiprocket",
    "locus": "Locus",
    "fareye": "FarEye",
    "fourkites": "FourKites",
    "practo": "Practo",
    "pharmeasy": "PharmEasy",
    "1mg": "Tata 1mg",
    "medibuddy": "MediBuddy",
    "tekion": "Tekion",
}

# ==============================================================================
# 3. ASHBY (21 Companies)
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
    "krutrim": "Krutrim",
    "haptik": "Haptik",
    "hyperface": "Hyperface",
    "tartanhq": "TartanHQ",
    "karza": "Karza Technologies",
    "linear": "Linear",
    "vercel": "Vercel",
    "supabase": "Supabase",
    "perplexity": "Perplexity",
}

# ==============================================================================
# 4. SMARTRECRUITERS (15 Companies)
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
    "Equifax": "Equifax",
    "TransUnion": "TransUnion",
    "WesternUnion": "Western Union",
    "PublicisSapient": "Publicis Sapient",
    "EPAMSystems": "EPAM Systems",
    "Adidas": "Adidas Tech",
    "IKEA": "IKEA Tech",
}

# ==============================================================================
# 5. WORKDAY (75 Companies — Exact "https://myworkdayjobs.com" Format)
# ==============================================================================
WORKDAY = [
    # Original Repo Companies
    ("NVIDIA", "https://myworkdayjobs.com", "nvidia", "NVIDIAExternalCareerSite"),
    ("Salesforce", "https://myworkdayjobs.com", "salesforce", "External_Career_Site"),
    ("Mastercard", "https://myworkdayjobs.com", "mastercard", "CorporateCareers"),
    ("Workday", "https://myworkdayjobs.com", "workday", "Workday"),
    ("Walmart", "https://myworkdayjobs.com", "walmart", "WalmartExternal"),
    ("Intel", "https://myworkdayjobs.com", "intel", "External"),
    ("PayPal", "https://myworkdayjobs.com", "paypal", "jobs"),
    ("Adobe", "https://myworkdayjobs.com", "adobe", "external_experienced"),
    ("Target", "https://myworkdayjobs.com", "target", "targetcareers"),
    ("Cisco", "https://myworkdayjobs.com", "cisco", "Cisco_Careers"),
    ("JioStar", "https://myworkdayjobs.com", "jiostar", "JioStar"),
    ("Sabre", "https://myworkdayjobs.com", "sabre", "confidential"),
    ("BlackLine", "https://myworkdayjobs.com", "blackline", "blacklinecareers"),
    ("Vertex", "https://myworkdayjobs.com", "vertexinc", "VertexInc"),
    ("Accenture", "https://myworkdayjobs.com", "accenture", "AccentureCareers"),
    ("Visa", "https://myworkdayjobs.com", "visa", "Visa"),
    ("Morgan Stanley", "https://myworkdayjobs.com", "ms", "private"),
    # Added ₹17 LPA+ Banking, Investment Banking & Financial GCCs
    ("Goldman Sachs", "https://myworkdayjobs.com", "gs", "GS_Careers"),
    ("JPMorgan Chase", "https://myworkdayjobs.com", "jpmc", "JPMC_Careers"),
    ("Bank of America", "https://myworkdayjobs.com", "ghr", "Lateral-India"),

]

# ---------- SAFETY ----------
def redact(text: str) -> str:
    """Never let the bot token reach the logs."""
    return str(text).replace(TELEGRAM_BOT_TOKEN, "***") if TELEGRAM_BOT_TOKEN else str(text)


# ---------- TEXT HELPERS ----------
def to_text(raw: str) -> str:
