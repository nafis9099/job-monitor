"""
Finds the right job-board address for every company in monitor.py that fails today.

For each company whose current address answers "404 Not Found" (or is empty), it tries several
spellings of the name on Greenhouse, Lever, Ashby and SmartRecruiters. It prints, for every hit,
how many India jobs it saw and three sample job titles, so YOU can confirm it is the right company.
At the end it prints lines you can paste into monitor.py.

It sends nothing to Telegram and changes no file. Run it from the "Discover Job Slugs" workflow.
"""
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "unused")   # monitor.py needs these to import
os.environ.setdefault("TELEGRAM_CHAT_ID", "0")
import monitor as m  # noqa: E402

PLATFORMS = {
    "greenhouse": (m.greenhouse_jobs, m.GREENHOUSE),
    "lever": (m.lever_jobs, m.LEVER),
    "ashby": (m.ashby_jobs, m.ASHBY),
    "smartrecruiters": (m.smartrecruiters_jobs, m.SMARTRECRUITERS),
}
SUFFIXES = ("technologies", "technology", "tech", "payments", "payment", "fintech", "money",
            "financial", "finance", "software", "labs", "hq", "india", "private", "limited")


# Companies from your tier lists that are NOT in monitor.py yet. Names only: nothing is added
# until you read the results and agree. Most big banks use their own careers site, so many
# of these will correctly show "nothing found".
EXTRA = [
    "Goldman Sachs", "JPMorgan Chase", "Wells Fargo", "Deutsche Bank", "Citi", "HSBC",
    "Standard Chartered", "Barclays", "Fidelity", "BlackRock", "American Express", "Northern Trust",
    "State Street", "BNY", "MetLife", "AXA", "Principal", "Intuit", "Remitly", "Kotak Mahindra Bank",
    "IDFC FIRST Bank", "Zerodha", "MobiKwik", "PolicyBazaar", "Credit Saison India", "Stripe India",
    "TCS", "Infosys", "Wipro", "HCLTech", "Tech Mahindra", "Cognizant", "Capgemini", "LTIMindtree",
    "Persistent Systems", "Thoughtworks", "Nagarro", "Sapient", "Mphasis", "Hexaware", "Zoho",
    "Atlassian", "Intuit", "Adyen", "Wise", "Revolut", "Klarna", "Block", "Square", "Nium", "Airwallex",
]


def spellings(slug, name):
    """Several likely slugs for one company."""
    base = re.sub(r"[^a-z0-9 ]", "", re.sub(r"\(.*?\)", "", name).lower()).strip()
    words = base.split()
    cands = {slug, slug.lower(), "".join(words), "-".join(words), "_".join(words)}
    if words:
        cands.add(words[0])
    stripped = [w for w in words if w not in SUFFIXES]
    if stripped:
        cands.update({"".join(stripped), "-".join(stripped)})
    for c in list(cands):
        cands.update({c + "india", c + "-india", c + "hq", c + "careers", c + "tech"})
        cands.add(c.capitalize())
        cands.add(c.upper())
    return sorted(c for c in cands if c)


def probe(args):
    platform, slug, name = args
    fetcher = PLATFORMS[platform][0]
    try:
        jobs = fetcher(slug, name)
    except Exception:
        return None
    if not jobs:
        return None
    india = [j for j in jobs if m.LOCATION_REGEX.search(j["location"] or "")]
    return {"platform": platform, "slug": slug, "name": name, "total": len(jobs),
            "india": len(india), "samples": [j["title"] for j in (india or jobs)[:3]]}


def current_status(args):
    platform, slug, name = args
    try:
        jobs = PLATFORMS[platform][0](slug, name)
        return "OK" if jobs else "EMPTY"
    except Exception as error:
        return "404" if "404" in str(error) else "ERROR"


def main():
    todo = [(p, s, n) for p, (_, companies) in PLATFORMS.items() for s, n in companies.items()]
    with ThreadPoolExecutor(max_workers=8) as pool:
        status = list(pool.map(current_status, todo))
    broken = [item for item, st in zip(todo, status) if st != "OK"]
    working = len(todo) - len(broken)
    lines = [f"# Slug discovery", "",
             f"{working} of {len(todo)} current sources work. Trying new spellings for {len(broken)}.", ""]
    probes = []
    for platform, slug, name in broken:
        for target in PLATFORMS:
            for guess in spellings(slug, name):
                if (target, guess) != (platform, slug):
                    probes.append((target, guess, name))
    known = {n.lower() for _, (_, companies) in PLATFORMS.items() for n in companies.values()}
    for name in dict.fromkeys(EXTRA):
        if name.lower() in known:
            continue
        for target in PLATFORMS:
            for guess in spellings(re.sub(r"[^a-z0-9]", "", name.lower()), name):
                probes.append((target, guess, name))
    with ThreadPoolExecutor(max_workers=8) as pool:
        hits = [h for h in pool.map(probe, probes) if h]
    by_company = {}
    for h in hits:
        by_company.setdefault(h["name"], []).append(h)

    lines.append("## Found (check the sample titles belong to the right company)")
    for platform, slug, name in broken:
        found = sorted(by_company.get(name, []), key=lambda h: -h["india"])
        if not found:
            continue
        lines.append(f"\n**{name}** (was {platform}:{slug})")
        for h in found[:3]:
            lines.append(f"- {h['platform']} / `{h['slug']}`: {h['total']} jobs, {h['india']} in India. "
                         f"Examples: " + " | ".join(h["samples"]))
    lines.append("\n## New companies from your tier lists (not in monitor.py yet)")
    new_names = [n for n in dict.fromkeys(EXTRA) if n.lower() not in known]
    for name in new_names:
        found = sorted(by_company.get(name, []), key=lambda h: -h["india"])
        for h in found[:2]:
            lines.append(f"- **{name}**: {h['platform']} / `{h['slug']}`: {h['total']} jobs, {h['india']} in India. "
                         f"Examples: " + " | ".join(h["samples"]))
    broken_names = {n for _, _, n in broken}
    missing = [n for n in list(broken_names) + new_names if n not in by_company]
    lines += ["", "## Nothing found on the four platforms (own careers site or another tool)",
              ", ".join(missing) or "(none)", ""]
    lines.append("## Lines to paste into monitor.py (best hit per company, YOUR check first)")
    for name in list(dict.fromkeys([n for _, _, n in broken] + new_names)):
        found = sorted(by_company.get(name, []), key=lambda h: -h["india"])
        if found:
            h = found[0]
            lines.append(f'{h["platform"].upper():<16} "{h["slug"]}": "{name}",')
    text = "\n".join(lines)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as file:
            file.write(text + "\n")


if __name__ == "__main__":
    main()
