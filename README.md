# Job Monitor

A personal job alert bot. It checks the careers pages of a list of companies every 25 minutes using GitHub Actions, filters the postings by role, location and years of experience, and sends matching jobs to you on Telegram. It costs nothing to run and needs no server.

## How it works

1. A GitHub Actions workflow runs `monitor.py` on a schedule.
2. The script fetches job listings from each company's public job-board API (Greenhouse, Lever, Ashby, SmartRecruiters and Workday), in parallel.
3. Each posting that hasn't been seen before goes through the filters:
   - **Title:** must look like a role you want (software engineer, backend, ML/AI, data, and so on), and must not be sales, marketing, recruiting, or similar.
   - **Seniority:** entry-level titles (intern, trainee, junior) and very senior titles (principal, director, lead, manager, and so on) are skipped.
   - **Location:** must be in India (India, Bengaluru, Hyderabad, Pune, Gurugram, Chennai, Noida, Mumbai, Delhi).
   - **Experience:** the job description is read for "N years of experience". Mentions marked preferred or nice to have are ignored.
4. Jobs that pass are sent to Telegram. Their IDs are saved in `seen_jobs.json`, which the workflow commits back to the repo, so you never get the same job twice.

An alert looks like this:

```
Company
Job title
Location: Bengaluru, Hyderabad
Experience: 2+ years
Matched: software engineer
Date: 2026-12-10
Apply here
```

The same role listed in several cities is merged into one alert.

## Files

| File | Purpose |
|---|---|
| `monitor.py` | The monitor itself. Company lists and filter settings are at the top. |
| `check_slugs.py` | Tests that company slugs work and discovers which platform a company uses. |
| `seen_jobs.json` | State: jobs already handled, retry counts and source failure counts. Auto-managed. |
| `.github/workflows/job_monitor.yml` | Scheduled workflow that runs the monitor. |
| `.github/workflows/discover_slugs.yml` | Manual workflow that runs `discover.py`. |
| `discover.py` | Finds the right job-board address for companies that fail with 404, and tries extra company names. Sends nothing. |

## Setup

### 1. Create a Telegram bot
1. In Telegram, message **@BotFather**, send `/newbot` and follow the prompts. Copy the bot token.
2. Send any message to your new bot.
3. Open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in a browser and find `"chat":{"id": ...}`. That number is your chat ID.

### 2. Add the repo secrets
In your GitHub repo go to **Settings → Secrets and variables → Actions** and add:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`

### 3. Allow the workflow to commit
Go to **Settings → Actions → General → Workflow permissions** and choose **Read and write permissions**. Without this, saving `seen_jobs.json` fails with a 403 error.

### 4. Add the files and run
Push the files above to the repo, then open the **Actions** tab, pick **Job Monitor** and click **Run workflow**. After that it runs on its schedule.

## Email copy (optional)

Set three more repo secrets and the bot also sends one email per run that lists the new matching jobs. This lets Claude read them through its Gmail connector.

| Secret | Value |
|---|---|
| `SMTP_USER` | The sending Gmail address (separate from the one that receives). |
| `SMTP_APP_PASSWORD` | A Gmail app password for that sending address. Never put it in code or chat. |
| `EMAIL_TO` | The alerts-only Gmail address. |

If any of the three is missing, nothing is emailed and Telegram works as before.

## Tier labels

Each alert shows a tier (Tier 3 top target, Tier 2 mid-range, Tier 1 practice, or Other). The names are in the `TIERS` dictionary in `monitor.py`. A tier is a label only; every company still alerts.

## Settings

All of these are constants at the top of `monitor.py`.

| Setting | Default | Meaning |
|---|---|---|
| `MIN_YEARS` | `2` | Skip jobs whose maximum stated experience is below this. "0-2 years" still passes. |
| `MAX_YEARS` | `4` | Skip jobs whose minimum stated experience is above this. Use `99` for no limit. |
| `ALLOW_UNKNOWN` | `True` | Still alert when the posting doesn't state years of experience. |
| `BACKFILL_EXISTING` | `True` | Alert for matching roles that already exist when a company is first seen. `False` records them silently and alerts only on new postings. |
| `MAX_ALERTS_PER_RUN` | `30` | Alerts sent per run. The rest are sent on later runs. |
| `MAX_DESC_FETCHES_PER_RUN` | `250` | Cap on job descriptions downloaded per run. |
| `MAX_RETRIES` | `3` | Runs to retry a job whose description fails to load, before giving up. |
| `FAIL_ALERT_AFTER` | `3` | Telegram alert when a company source fails this many runs in a row. |
| `PRUNE_AFTER_DAYS` | `45` | Forget job IDs not seen for this long. |
| `WORKDAY_MAX_JOBS` | `200` | Postings read per Workday company. |

The role, seniority and location filters are the regular expressions `ROLE_REGEX`, `EXCLUDE_REGEX`, `JUNIOR_TITLE`, `TOO_SENIOR_TITLE` and `LOCATION_REGEX`.

The schedule is the `cron` line in the workflow file. If your repo is private, use an hourly schedule (`"0 * * * *"`) to stay under the 2,000 free minutes per month. Public repos are free.

## Adding a company

Company lists are dictionaries at the top of `monitor.py`: `GREENHOUSE`, `LEVER`, `ASHBY`, `SMARTRECRUITERS` and `WORKDAY`.

1. Find the platform and slug from the company's careers page link:
   - Greenhouse: `boards.greenhouse.io/<slug>` or `job-boards.greenhouse.io/<slug>`
   - Lever: `jobs.lever.co/<slug>`
   - Ashby: `jobs.ashbyhq.com/<slug>`
   - SmartRecruiters: `jobs.smartrecruiters.com/<Slug>`
   - Workday: `<tenant>.wdN.myworkdayjobs.com/<site>`, which gives the entry `("Name", "host", "tenant", "site")`
2. Add the entry to `check_slugs.py` (in `CURRENT` or `CANDIDATES`) and run the **Check Job Slugs** workflow. `OK` with a non-zero `india` count means it will produce alerts.
3. Add it to the matching dictionary in `monitor.py`, for example `"groww": "Groww",`.

`check_slugs.py` can also discover the platform for a company name: put the name in `CANDIDATES` and it tries all four non-Workday platforms.

Companies with their own careers site (for example Amazon, Google, Microsoft and Flipkart) aren't supported by the current fetchers.

## Local run

Python 3.9 or newer and `requests` are needed.

```bash
pip install requests
```

PowerShell:

```powershell
$env:TELEGRAM_BOT_TOKEN = "your-token"
$env:TELEGRAM_CHAT_ID = "your-chat-id"
py monitor.py
```

macOS / Linux:

```bash
export TELEGRAM_BOT_TOKEN="your-token"
export TELEGRAM_CHAT_ID="your-chat-id"
python monitor.py
```

A local run reads and writes `seen_jobs.json` in the current folder, so don't run it locally and push the file at the same time as the scheduled workflow.

## Notes and limits

- **First run:** with `BACKFILL_EXISTING = True`, a new company sends its existing matching roles, 25 alerts per run, until the backlog clears. To resend everything for all companies, delete `seen_jobs.json` and commit.
- **Experience detection** is regex-based, so unusual wording can be misread. Jobs with no stated experience are controlled by `ALLOW_UNKNOWN`.
- **Workday** returns up to 200 postings per company, and Workday companies with thousands of India postings (Walmart, Accenture) are only partly covered. SmartRecruiters reads up to about 500.
- **Platforms with the same name:** a slug that works may belong to a different company than you meant. Check the first alerts from any new company.
- **Source failures** are logged as `::warning::` lines in the Actions run, and you get a Telegram message after 3 failed runs in a row. This usually means the slug changed or the company moved platforms.
- **Secrets:** the bot token is never printed to the logs, but treat it like a password. If it leaks, revoke it with @BotFather (`/revoke`) and update the secret.
- **Schedule delays:** GitHub can delay scheduled runs by several minutes under load, and it disables schedules in repos with no activity for 60 days. The state commits keep the repo active.
