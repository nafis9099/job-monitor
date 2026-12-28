import csv
from monitor import *  # needs the two Telegram env vars set, but sends nothing

sources = (
    [(greenhouse_jobs, (s, n)) for s, n in GREENHOUSE.items()]
    + [(lever_jobs, (s, n)) for s, n in LEVER.items()]
    + [(ashby_jobs, (s, n)) for s, n in ASHBY.items()]
    + [(smartrecruiters_jobs, (s, n)) for s, n in SMARTRECRUITERS.items()]
)


def matches(job):
    """Same filters as the alerts, but only for jobs whose description is already loaded."""
    if not title_ok(job["title"]) or not LOCATION_REGEX.search(job["location"]):
        return False
    if job["desc"] is None:
        try:
            job.update(job["fetch"]())
        except Exception:
            return False
    return bool(SKILL_DESC_REGEX.search(job["desc"])) and experience_ok(experience_range(job["desc"]))


rows = []
for fn, args in sources:
    try:
        rows += [j for j in fn(*args) if matches(j)]
    except Exception as e:
        print("failed:", args[0], e)

rows.sort(key=lambda j: (j["company"], j["title"]))
with open("matching_jobs.csv", "w", newline="", encoding="utf-8-sig") as f:
    w = csv.DictWriter(f, fieldnames=["company", "title", "location", "url"], extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
print(f"Saved {len(rows)} jobs to matching_jobs.csv")
