"""
Mines a big public list of job boards for companies that fit YOU.

Input : data/seed_slugs.json  (board codes only: Greenhouse, Lever, Ashby; checked 14 Nov 2026,
        from github.com/jayraj0975/public-ats-job-feeds, no company names, no country).
Check : for every board NOT already in monitor.py, read the job list and keep the board only if it has
        at least one job that passes the SAME rules as your bot: right title, India location,
        a skill word in the description (Java, Spring, Kafka, LLM ...) and 2 to 4 years of experience.
Output: a ranked table with sample job titles (so YOU can confirm the company) and paste-ready lines.

It sends nothing and changes no file. Run it from the "Mine Job Boards" workflow.
"""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "unused")   # monitor.py needs these to import
os.environ.setdefault("TELEGRAM_CHAT_ID", "0")
import monitor as m  # noqa: E402

WORKERS = 14
BUDGET_SECONDS = 50 * 60
FETCHERS = {"greenhouse": m.greenhouse_jobs, "lever": m.lever_jobs, "ashby": m.ashby_jobs}
KNOWN = {"greenhouse": m.GREENHOUSE, "lever": m.LEVER, "ashby": m.ASHBY}
T0 = time.monotonic()


def check(item):
    platform, slug = item
    if time.monotonic() - T0 > BUDGET_SECONDS:
        return item, None, "skipped"
    try:
        jobs = FETCHERS[platform](slug, slug)
    except Exception as error:                      # 404, empty board, timeouts: just skip
        return item, None, type(error).__name__
    india = [j for j in jobs if m.LOCATION_REGEX.search(j["location"])]
    titled = [j for j in india if m.title_ok(j["title"])]
    good = []
    for job in titled[:6]:
        if job["desc"] is None:                      # Greenhouse: description needs one more call
            try:
                job.update(job["fetch"]())
            except Exception:
                continue
        desc = job["desc"] or ""
        if m.SKILL_DESC_REGEX.search(desc) and m.experience_ok(m.experience_range(desc)):
            good.append(job)
    return item, {"total": len(jobs), "india": len(india), "titled": len(titled), "good": good}, None


def main():
    seed = json.load(open(os.path.join(os.path.dirname(__file__), "data", "seed_slugs.json")))["boards"]
    known = {p: {k.lower() for k in KNOWN[p]} for p in KNOWN}
    todo = [(p, s) for p in FETCHERS for s in seed.get(p, []) if s.lower() not in known[p]]
    print(f"{len(todo)} boards to check (already in monitor.py are skipped)", flush=True)

    hits, errors, done = [], 0, 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for item, result, error in pool.map(check, todo):
            done += 1
            if error:
                errors += 1
            elif result["good"]:
                hits.append((item, result))
            if done % 1000 == 0:
                print(f"  {done}/{len(todo)} checked, {len(hits)} fit so far", flush=True)

    hits.sort(key=lambda h: (-len(h[1]["good"]), -h[1]["india"]))
    out = [f"## Boards that fit your profile",
           f"Checked {len(todo)} boards: {len(hits)} have at least one India job that passes your bot's rules; "
           f"{errors} boards could not be read (closed, 404 or skipped).", "",
           "Company names are not in the list. Read the sample titles: do they look like ONE company's jobs?", ""]
    for (platform, slug), r in hits[:250]:
        titles = " | ".join(j["title"] for j in r["good"][:3])
        out.append(f"- **{slug}** ({platform}): {len(r['good'])} fitting job(s), {r['india']} India jobs of {r['total']}. {titles}")
    out += ["", "## Lines to paste into monitor.py (after you check the titles)", "```"]
    for (platform, slug), r in hits[:250]:
        out.append(f'{platform.upper()} "{slug}": "{slug}",')
    out.append("```")
    text = "\n".join(out)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text + "\n")


if __name__ == "__main__":
    sys.exit(main())
