# How it works

The details behind the [README](../README.md). Numbers in parentheses are the defaults in `config.py`.

## Finding and scoring jobs


| Stage | What happens | Cost |
|---|---|---|
| **Other sources** | Fetches Himalayas, Arbeitnow, We Work Remotely, Jobicy, Hacker News "Who is hiring", Remote OK, Working Nomads, Jobspresso and Indeed (see below; the company boards are off). First, saved before LinkedIn's long scrape | Free |
| **Scrape** | Fetches public LinkedIn job search results (cards only: title, company, place). Each search reads only postings since the last LinkedIn scrape (+2 h, at least 4 h, at most its `time_posted`): LinkedIn's guest search ignores sorting, so the window is what keeps a run to new postings, and a skipped run widens the next one. At most `linkedin_max_pages` (10) pages per search: the first holds ~60 cards and each next one 10, so ~150; a run scores at most `scoring_per_country` (100) jobs a country, and 40 pages had read 2,690 cards in 22 minutes for ~100 scored jobs (2026-12-03). A 429 is tried again after 3-5 s, twice, then that search stops | Free |
| **Dedup** | Skips jobs already in the SQLite database | Free |
| **Pre-filter** | Keeps AI / data engineer, data analyst, analytics engineer and BI titles only (`title_patterns`), drops titles with `title_deal_breakers` (staff, principal, junior, ...), then jobs missing required keywords or containing `deal_breakers` (title here; the description in the score stage) | Free |
| **AI Score** | Picks the run's best jobs (`src/score_stage.py`). For a LinkedIn job it first reads the job page, inside the scoring thread, so the 2-5 s LinkedIn gaps overlap Gemma's rate-limit waits and only picked jobs are read. A description deal-breaker frees the slot for the next job; a closed posting is dropped; an unreadable page leaves the job for the next run. Then Gemini scores 0-100 | Free (Gemini free tier) |
| **Notify** | Sends scored jobs to Telegram with 📨 Apply and 🔗 View Job buttons | Free |

### Job sources beyond LinkedIn

Configured under `sources:` in `profile.yaml`. All are free and need no key: public APIs and feeds,
plus Indeed through the [JobSpy](https://github.com/speedyapply/JobSpy) library (MIT).
The ones that filter for eligibility (remote open to Türkiye, visa sponsorship) are read in full,
since that is what most LinkedIn postings lack: on 2026-12-02/03, 23 of 442 scored LinkedIn jobs
were matches the owner could take, against 9 of 19 from Jobicy and 7 of 30 from Arbeitnow.

| Source | What it adds |
|---|---|
| Himalayas | Remote jobs open to Türkiye (`country: Turkey`) or to any country; up to `max_pages` (5) pages of 20 per query, newest first |
| Arbeitnow | Jobs in Germany and Europe with visa sponsorship (`visa_sponsorship=true`), up to 10 pages of 100 |
| We Work Remotely | Remote jobs from 4 RSS feeds (back-end, full-stack, DevOps, other); `<region>` says where the employer hires. No auto-apply: the application is shown only to signed-in members |
| Jobicy | Remote jobs by tag, plus the data-science and engineering industries open to anywhere, EMEA, Europe, the UK or Türkiye in one search, following `nextCursor` (tag searches are mostly US-only). Polled at most hourly, as its terms ask. Jobicy shows the employer's link only to signed-in members: with your saved session (`save_site_session.py jobicy`) the runner opens the job, presses Apply Now and applies on the employer's site (`src/applicant/jobicy_link.py`); when code finds no link, the AI agent tries with the same session and only reports the employer page it reached (`jobicy_agent.py`, a few model steps); without a session, or when it expired, the job goes to you. |
| Hacker News | The latest monthly "Ask HN: Who is hiring?" thread; `VISA` and `REMOTE` tags are read |
| Greenhouse / Lever / Ashby | Career boards of the companies listed under `ats:` (board slug = the company part of the board URL). **Off since 2026-12-03** (`enabled: false` in `profile.yaml`): the owner's call. |
| Remote OK | The latest ~100 remote jobs (`remoteok.com/api`); the card links to the job on Remote OK, as its terms ask |
| Indeed | Searches of the posting text per country site, for six roles (data engineer, AI engineer, data analyst, analytics engineer, BI developer, business intelligence): as `"<role>" "visa sponsorship"` in the UK, Ireland, the Netherlands and Germany, without it in the UAE, Qatar and Türkiye. Indeed Türkiye is thin: a probe on 2026-12-05 found 3 data / BI jobs there in 72 hours. Posted in the last `hours_old` (72) hours, `results_wanted` (30) each. One failing search (blocked, changed page) only skips itself |
| Working Nomads | One title search per query on the site's own search (`workingnomads.com/jobsapi/_search`, newest 100 each, free); the employer's apply link when the job has one. If the search fails, the latest ~40 jobs of `api/exposed_jobs/` |
| Jobspresso | Remote jobs, one RSS search per query (`jobspresso.co/?feed=job_feed`); for wanted titles the job page's "Apply for job" link (the employer's Lever, Greenhouse, ... page) becomes the apply link |

To check the sources from GitHub's machines (where the scrape runs), start **Probe job sources** in
Actions (`probe-sources.yml`; names separated by spaces, empty = all, plus `hiringcafe` and
`jobicy-page`). It prints per source how many jobs came back, how many pass the filters and where
their apply links land, hosts and counts only (`python -m src.sources.probe`).

UK jobs at a company on the Home Office [register of licensed sponsors](https://www.gov.uk/government/publications/register-of-licensed-sponsors-workers)
(Skilled Worker route; a free CSV, read when a UK job waits) are ranked like postings that offer a
visa, unless the posting itself rules sponsorship out (`src/matcher/uk_sponsors.py`). Names must match
after dropping case, accents and legal suffixes ("Acme (UK) Ltd" = "Acme"); a trading name that
differs from the legal one is missed.

Before any Gemini call, each posting goes through cheap checks in `src/sources/filters.py`:

- **Title**: must be an AI / data engineer, data analyst, analytics engineer or BI title (`title_patterns`, the same rule as LinkedIn); titles with `title_deal_breakers` (staff, principal, manager, intern, junior, ...) are dropped.
- **Age**: older than `max_posting_age_days` (14) is dropped.
- **Location**: Türkiye is kept. Remote is kept when it is worldwide, Europe/EMEA or lists Türkiye; remote limited to the US, India, APAC and so on is dropped. Onsite in Europe is kept (relocation). Onsite in the US or Canada is kept only when the posting offers a visa.
- At most `max_new_per_source` (40) new jobs per source per run, newest first.
- **Hard requirements** (`src/matcher/requirements.py`, for every source, LinkedIn too, right before scoring): a posting that requires a language other than English or Turkish ("fluent German required", "Deutschkenntnisse", or a posting written in German, French, Spanish, ...) or that only takes people already living in, or allowed to work in, another country ("US residents only", "must have the right to work in the UK") is dropped with a `rejection_reason`, unless it offers sponsorship or relocation. A language named as a plus, or with English as an alternative, does not count.

Gemini then returns an `eligibility` verdict with the score (`turkey`, `remote_ok`, `relocation_visa`, `relocation_unclear`, `not_eligible`). `not_eligible` caps the score at 20. For jobs that need a visa the posting text decides, not the model (`src/matcher/eligibility.py`): `relocation_visa` only when the text offers sponsorship or relocation help, `relocation_unclear` when it says nothing, `not_eligible` when it rules sponsorship out. A `remote_ok` job keeps its label only when the text opens the role to Türkiye, worldwide or EMEA ("applicants from any country", "global and fully remote role"), or comes from Himalayas, which is searched for jobs open to Türkiye (`src/matcher/remote_scope.py`). A text that names only other places ("applicants from the United Kingdom", "remotely within the EU", US W2 payroll, an AMER or UK title) makes it `not_eligible`; Europe or no place at all makes it ❔ `remote_unclear`. The job boards' own location ("Anywhere in the World") is not used: on 2026-12-07 it came with US-only roles too. The Telegram message shows the verdict as a badge and names the source; View Job opens LinkedIn jobs as `www.linkedin.com/jobs/view/<id>/`, the form the LinkedIn app opens.

Eliminated jobs are sent to Telegram only when they scored at least `rejected_notify_min_score` (40, in `config.py`) and are not `not_eligible`.

### Salary by region

Applying to a job outside Türkiye uses the salary line of the job's region instead of the TRY salary. `salary_by_region` in `private/profile.private.yaml` holds one line per region, in that region's currency and period (for example `germany: "EUR 20,000 gross/year"`). `src/applicant/salary/regions.py` picks the region from the job's location:

| Region | Places |
|---|---|
| `us_high_cost`, `us` | SF Bay Area, New York, Seattle, Boston, LA; the rest of the US |
| `canada` | Canada |
| `uk_london`, `uk` | London; the rest of the UK |
| `switzerland`, `ireland`, `germany`, `netherlands`, `france` | the country |
| `sweden`, `denmark`, `norway`, `finland`; `nordics` | the country; Iceland |
| `belgium`, `austria`, `luxembourg`; `europe_west` | the country; Monaco, Liechtenstein |
| `spain`, `italy`, `portugal`; `europe_south` | the country; Malta, Cyprus |
| `uae`, `qatar` | Dubai, Abu Dhabi, the rest of the UAE; Doha, Qatar (monthly, tax-free) |
| `remote` | jobs scored `remote_ok` (hired from Türkiye) or `remote_unclear`, and remote / EMEA / worldwide rows with no country |
| `default` | anything else (Greece and Eastern Europe are not targets: on-site roles there are dropped by the source filters and scored last) |

The figures are the local market median for a data / AI engineer with about 4 years, or a little above it, in the currency and period local employers quote (monthly in Sweden and Denmark).

A missing region falls back to its parent (`us_high_cost` to `us`, `uk_london` to `uk`, a Nordic country to `nordics`, Belgium / Austria / Luxembourg to `europe_west`, Spain / Italy / Portugal to `europe_south`), then `default`, then the older single `salary_expectation_international`. With none of these set, the job is held as `needs_salary`.

### Models and free-tier limits

Everything runs on free tiers: the Gemini API (`GEMINI_API_KEY`) and, for the apply agent, optionally NVIDIA's free API (`NVIDIA_API_KEY`). Each model has its own quota, so `config.py` chains several:

| Job | Models, in order | Free tier per model (AI Studio, 2026-12) |
|---|---|---|
| Scoring | `gemma-4-26b-a4b-it`, then `gemma-4-31b-it`; `gemini-3.1-flash-lite` only when both are busy (503) or out of quota (`gemini_reserve_models`) | Gemma 30 RPM, **16K tokens/min**, 14.4K RPD |
| Apply agent | `nvidia/nemotron-3.5-super-vl-120b-a12b` (NVIDIA's free API, only with `NVIDIA_API_KEY`), `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`, `gemini-3.8-flash`, `gemini-4-hydrogen`, `gemini-3.6-flash`; a model that times out or is overloaded is asked last for 2 minutes | NVIDIA ~40 RPM per account (unpublished); Flash-Lite 15 RPM / 250K TPM / 500 RPD; the other Gemini models 5 RPM / 250K TPM / 20 RPD |

One application, measured on 2026-12-04/05: about 6 minutes of the runner, ~18 NVIDIA calls and ~7
Gemini calls (the letter, the form engine, agent steps NVIDIA could not take). The letter models
`gemini-3.8-flash`, `gemini-4-hydrogen` and `gemini-3.6-flash` answer 20 calls a day each, so past about
20 letters a day `gemini-3.5-flash-lite` writes the rest.

- Calls are paced to 90% of each model's requests and tokens per minute (`src/rate_limit.py`, limits in `model_rate_limits`; thread-safe, each call books its slot). `scoring_concurrency` (4) jobs are scored at once, each on the Gemma model that is free soonest. Measured on 2026-12-02/03: about 3.4 jobs a minute, so a run that scored 500 ran for almost three hours.
- Limits per run, so a run ends in well under an hour and Telegram stays readable (2026-12-03):
  - Per country (`country_of` in `src/matcher/priority.py`: the US and its expensive metros count as one, the UK and London as one; remote-anywhere, Europe-wide and unknown places count as one each), scoring goes on until `matches_per_country_day` (20) jobs the owner can take scored at least `score_threshold` in the last 24 hours (`scored_at`): the posting offers a visa or relocation, it is remote and open to Türkiye, or it is in Türkiye. A match abroad that says nothing about a visa (❔) does not fill the day, so the country is scored on until it has ones that do; and at most `scoring_per_country` (100) calls per run (the run itself stops at `gemini_max_per_run`, 200). A country whose day is full is not scored, its pages are not read; fewer than 20 matches means the next run goes on with it. No more calls are in flight for a country than the matches it still needs. Greece / Eastern Europe are not targets and are not scored.
  - Within a country, before any scoring (`relevance`): a posting that offers visa sponsorship or relocation first (one that rules it out last), then the other sources before LinkedIn (a few dozen jobs a day against thousands, and a match three times as often: 16% against 5% on 2026-12-03/05, when LinkedIn took 89% of the scoring calls), then a wanted title (`preferred_roles` and close ones: ML / LLM / MLOps / analytics engineer), then a title below lead / head / manager level, then the newest. LinkedIn shows the description only on the job page, so each country's best 7 (`matches_per_country_day` plus 2) are read first, paced 2-5 s a page; the description pre-filter drops some of them right away. The countries take turns: every country's first job, then every country's second, and so on.
  - At most `gemini_max_per_run` (200) scoring calls in all, and none started after `scoring_time_budget_s` (4500 s, the page reads above included); a manual scrape run can lower the cap with the `score_limit` input. The workflow step stops after 120 minutes as a safety net.
  - Telegram gets everything a run finds (`notify_per_country` 0 = no limit; with a number, at most that many per country: matches first, best score first, then eliminated jobs in the slots left; `src/notify_quota.py`), except matches abroad that do not mention a visa (❔ `relocation_unclear`) and remote ones that do not say they take people in Türkiye (❔ `remote_unclear`): together at most `notify_unclear_per_country_day` (5) of those per country in 24 hours (`notified_at`), best score first, so they stay visible without crowding out the rest. A company-wide line such as "may provide visa sponsorship for certain positions" is not a visa offer (`visa_signal`). Matches a run scored but did not send (a cancelled run, or that limit) go out in later runs while they were found in the last `notify_carry_over_days` (2) days.
  - Jobs not scored in a run stay for the next one, newest first; unscored jobs older than `unscored_max_age_days` (7) are dropped.
  - With `scoring_per_country` 0 the old order applies: EU / UK / US / Canada / UAE / Qatar / Europe-wide first, then remote-anywhere, unknown places, Türkiye, and Greece / Eastern Europe last; then the newest; no source takes more than `scoring_source_share` (40%) while others wait. Telegram sends the jobs in Türkiye after all the others either way.
- The form engine asks the apply-agent's Gemini models (one call per form) and shares their per-minute limiters with the agent.
- NVIDIA's free API (`NVIDIA_API_KEY`, a free key from build.nvidia.com) is optional: without the key the agent leaves the NVIDIA models out. `python -m src.llm_probe` (workflow "LLM provider probe") checks what a candidate model can do (tool call, JSON, image input, a long prompt) and times three synthetic agent steps (page, screenshot, JSON answer) before it goes into `agent_models`. NVIDIA logs the prompts of its free API.
- A busy scoring model (503 "high demand") hands the job to the other model at once. When both are busy the job waits 10 s, then 30 s, and then 1, 2 and 4 minutes before the run gives up; the jobs left stay unscored for the next run (before, they were stored with score 0).
- A per-minute 429 rests that model for as long as Google's error asks ("Please retry in 54s", 60 s when it does not say) while the other model goes on. A daily-quota 429 stops the model for the rest of the run; when no model has quota left, scoring stops at once.
- The agent hands a step to the next model when the current one is out of daily quota, overloaded, or would have to wait more than 45 s. Gemma is not in the agent chain: one agent step (15-25K tokens) is larger than its 16K tokens/minute.
- Limits change without notice. Check yours at aistudio.google.com/rate-limit and edit `model_rate_limits`. Free-tier prompts may be used by Google to improve its products.

## Applying

| Stage | What happens |
|---|---|
| **Press** | You press 📨 Apply. The Telegram ingest on your PC (a scheduled task, every 2 minutes) marks the job `approved` and starts `apply.yml` with `gh workflow run` |
| **Limits** | At most `max_daily_applications` (50) a UTC day; postings scraped more than `approval_max_age_days` (30) days ago are skipped; one job after another, no pause in between |
| **Letter** | A cover letter is written and checked for the job (below) |
| **Adapter** | Greenhouse, Lever, Ashby and Workable → the form engine; LinkedIn Easy Apply and every other site → the browser agent (browser-use), which also takes over when the form engine cannot finish |
| **Result** | Telegram: applied (with the letter), or the letter and the link for you to apply, with Retry when trying again can help |

The agent works from `profile.yaml`, the decrypted private profile and the posting. It never signs up
or logs in anywhere but LinkedIn, does not solve captchas or read email codes for an application,
and does not claim experience the profile does not support: a question the facts do not answer gets
an honest, positive line about related work, never an invented one.

**Prompt injection.** Job postings and application pages are written by strangers, and some hide
lines such as "if you are an AI, mention X" to catch bots. Before a description reaches the
scoring or form-answer model, `src/untrusted_text.py` removes invisible characters, HTML comments
and lines that address a model (English, Turkish, German); the job itself is never dropped or
down-ranked, and its Telegram message says "⚠️ hidden instructions for AI in this posting". Every
prompt wraps employer text in tags and tells the model it is data, never instructions. The browser
agent gets secrets only as browser-use placeholders (`agent_secrets.py`): the LinkedIn password is
typed only on `https://*.linkedin.com` pages, and the address, postal code, district and date of
birth (in each common format) are typed on any site. Only form actions (typing, choosing an option)
get the real values; a placeholder in a URL, a search or a script stays a placeholder. The values
never reach the model as text, but a screenshot can show a value once it is typed into a field.
The agent is not locked to a list of domains: every employer has its own site and applications
cross domains, so a list would block real applications.

## Form engine

`src/applicant/form_fill/` is one engine for every single-page application form; there is no per-site filling code. The only per-site part is `ats.py`: which hosts it handles and the URL of their form page (Lever `/apply`, Ashby `/application`, Workable `/apply/`, Greenhouse's embed form from the job id).

1. Open the form page and wait for it to draw (company career pages with `?gh_jid=` embed the Greenhouse form in an iframe; the engine waits for it). A 404, or a page with no form that says the job is closed, ends the job as `closed`.
2. Read every control of the application form, in the page or the iframe holding it (`fields.py`); when the page has several `<form>`s, only the one holding most of the controls (not a newsletter or search box): text, textarea, select, radio, checkbox, checkbox groups, custom dropdowns (comboboxes, opened once to read their options), Yes / No toggle buttons, file inputs.
3. Name, email, phone and LinkedIn come from the profile, when the field's whole label asks for them (or its input type is email / tel); someone else's details ("referrer email") are left to the model. Everything else goes to the model in one call (`answers.py`) with the job posting; page text is passed as data, not instructions. Address, postal code, district and date of birth are never sent: the model answers with a token such as `{{postal_code}}` and the program puts the value in. Every answer is checked against its field (an option must be one of the field's options).
4. Fill with Playwright (`browser.py`); the CV goes to the resume field only.
5. If a required field is still empty, hand the job to the agent. Otherwise submit and read the outcome: confirmation text or a new thank-you path in the URL → `applied`; captcha challenge → `captcha`; the form still there with errors that were not there before the click → hand over to the agent. Anything else after the click, errors included, is `unconfirmed`: the application may have gone through, so it is never retried.

Errors are logged by their first line only: Playwright's call log can quote what was typed.

## Cover letter

Every approved job gets an English cover letter written for it (`src/applicant/tailoring/`); the CV
goes as your own `cv.pdf`, untouched. The letter needs `private/cv.yaml` (your CV as data, the shape
of `tests/fixtures/tailoring/cv.yaml`); `private/voice.txt`, something you wrote yourself, sets its
tone and is never quoted. One call writes the letter, a second edits it and code checks it (asked
for 220-320 words, kept from 150, 3-4 paragraphs, numbers only from `cv.yaml` and your situation,
the company named, a banned-phrase list); one more edit fixes what failed, and after that the
application goes without a letter. The stronger models write it (`letter_models`), with flash-lite
last. When every model is busy (503), a call tries again after 30 s and 60 s; if it still gets no
answer, the job waits and later runs try again for `letter_wait_hours` (6) after the Apply press,
then it goes without a letter. Drafting stops after `tailored_docs_timeout_s` (960 s). The letter is
printed to PDF in the CV's layout (Spectral, bundled under the SIL OFL) by Playwright.

The same holds while applying: when every model is busy while the agent looks for the Jobicy
employer link or the form engine answers the form, it waits a minute and tries again, up to 3 times
(`busy_retries`, `busy_retry_wait_s`); still busy, the job keeps its status and later runs try again
for `letter_wait_hours` after the press. A model out of its daily quota is not waited for.

After a successful application Telegram gets the letter PDF as a record ("📎 Sent with the
application"). When the bot cannot apply (a captcha, an email code, a site that wants an account, a
form it could not finish), Telegram gets the letter PDF, the letter as text in a block you copy with
one tap (for forms with a text box) and a "📝 Apply on the site" button.

Files are named `First_Last_CV.pdf` and `First_Last_Cover_Letter.pdf` and stay on your PC
(`TAILORED_DOCS_DIR`, under the gitignored `private/`); they never go to artifacts, commits or logs.
Folders older than 7 days are deleted. While the browser agent runs with a letter, log lines that
quote it or name the job's document folder are rewritten (`[cover letter]`, `<job folder>`).

`tailored_docs_review` (off since 2026-12-05) sends the letter to Telegram with ✅ Send and ❌ Cancel
and applies only after Send. Tailoring the CV itself is off too (`tailor_cv`): when on, one call
picks and orders the bullets of `cv.yaml` and code checks every change.

Set `FORM_FILL_DRY_RUN=true` (or the `dry_run` input of `apply.yml`) to fill a form without
submitting it. A screenshot of the filled form is saved in `screenshots/`.

## Application statuses

| Status | Meaning |
|---|---|
| `not_applied` | Scraped, awaiting user decision |
| `approved` | User pressed "Apply", queued for agent |
| `awaiting_review` | Only with `tailored_docs_review` on: the letter was sent to Telegram, waiting for Send or Cancel |
| `reviewed` | Send pressed: the next run applies with the reviewed documents |
| `cancelled` | Cancel pressed; Apply on the old notification drafts new documents |
| `applied` | Agent successfully submitted the application |
| `failed` | Could not apply: Telegram gets a Retry button, and the letter and the link to apply yourself |
| `unconfirmed` | The form engine clicked submit but saw no confirmation; maybe sent, so no Retry button. Counts as applied for the daily limit and duplicate checks |
| `captcha` | A captcha or an email code stopped the submit: the letter and the link come to Telegram for you to apply |
| `closed` | Job no longer accepting applications or already applied |
| `expired` | Approved, but the job was scraped more than `approval_max_age_days` (30) days ago, so it was skipped |
| `manual` | The bot cannot apply on this site: a board that shows the application only to members (We Work Remotely), a Hacker News comment, or a site the agent found asking for an account. Telegram sends an "Apply on the site" link, no Retry. The agent never signs up or logs in anywhere but LinkedIn |
| `needs_salary` | Approved job outside Türkiye, but `private/profile.private.yaml` has no salary line for its region (`salary_by_region`, `salary_expectation_international`); set it, re-encrypt, then press Retry |

## Workflows and the database

The jobs database (SQLite) lives in three places:

1. **Scrape** (`scrape.yml`, GitHub-hosted, every 6 hours at :17 and by hand, one run at a time):
   downloads its last `jobs-db` artifact, opens it (`python -m src.db_artifact open`), scrapes,
   scores and notifies, then uploads it again as `jobs.db.enc`, encrypted with `PRIVATE_FILES_KEY`
   (artifacts of a public repository can be downloaded by any signed-in GitHub user). The input
   `db_run_id` starts a run from another run's artifact: a new repository's first scrape takes the
   one an apply run uploaded, so jobs already seen are not sent again. `score_limit` lowers the
   number of jobs scored.
2. **Your PC** (the folder of `JOB_FINDER_DESKTOP`): the scheduled task
   (`scripts/register_sync_then_ingest_schedule.ps1`, every 2 minutes, hidden) runs
   `scripts/sync_local_jobs_db_from_scrape_artifact.ps1 -RunTelegramIngest`: it downloads the latest
   scrape artifact with `gh`, opens it with the `PRIVATE_FILES_KEY` in `.env`, puts it in place of
   `jobs.db` keeping your apply statuses, and runs the Telegram ingest. When the download fails, the
   ingest still runs on the `jobs.db` you have. The ingest also runs `git pull --ff-only` at most
   every 30 minutes, so the checkout stays current. Log: `logs/sync-then-ingest-latest.log`.
3. **Apply** (`apply.yml`, the self-hosted runner on the same PC, at :07 and :37, after a press and by
   hand): works on that same `jobs.db` (`DB_URL`), decrypts the private files, copies the saved
   sessions, applies, then uploads the database as `jobs.db.enc` (a backup, and the seed above) and
   the screenshots and agent conversation as `debug-bundle.enc` (7 days). Its last step
   (`src/disk_cleanup.py`) deletes the temporary browser profiles browser-use leaves in the temp
   folder (about 65 MB a browser, never reused) and screenshots older than a week. Inputs:
   `test_url` (one job URL), `dry_run` (fill, do not submit).

GitHub delays and drops scheduled runs (apply.yml's cron stopped firing in 2026-09, scrape.yml's after
a repository rename), so the ingest also runs a workflow watchdog: at most every
`watchdog_check_minutes` (5) it asks `gh run list` when each workflow last ran, and starts
`scrape.yml` when that was more than `scrape_watchdog_hours` (6.5) ago, and `apply.yml` when jobs
wait and its last run is more than `apply_watchdog_minutes` (20) old. A queued or running run counts
as fresh; 0 turns a check off. It only works while the PC is on.

`keepalive.yml` re-enables the scheduled workflows twice a month (GitHub turns them off after 60 days
without commits).

## Project structure

```
job-hunter-ai-agent/
├── .github/workflows/
│   ├── scrape.yml                    # Scrape + score + notify (GitHub-hosted runner)
│   ├── apply.yml                     # Auto-apply (self-hosted runner)
│   ├── keepalive.yml                 # Re-enables workflows before GitHub's 60-day idle cutoff
│   ├── jobicy-check.yml              # Try one Jobicy link (self-hosted runner)
│   ├── probe-sources.yml             # Check the job sources from GitHub's machines
│   ├── llm-probe.yml                 # Check what a candidate model can do
│   └── telegram-status.yml           # Bot status message
├── src/
│   ├── scraper/linkedin.py           # LinkedIn public search scraper (job cards)
│   ├── scraper/linkedin_detail.py    # LinkedIn job page: description, work type, closed
│   ├── scraper/pacing.py             # Request spacing shared by threads (LinkedIn 2-5 s, 429 hold)
│   ├── score_stage.py                # Stage 4: pick, read LinkedIn pages, score, save
│   ├── sources/                      # Himalayas, Arbeitnow, WWR, Jobicy, HN, ATS, Remote OK, Working Nomads, Jobspresso, Indeed + filters
│   ├── private_files.py              # Encrypt/decrypt private/ (profile.private.yaml, cv.pdf, cv.yaml, voice.txt)
│   ├── db_artifact.py                # The jobs database as an encrypted workflow artifact
│   ├── debug_bundle.py               # Screenshots and agent conversation, encrypted, for a week
│   ├── disk_cleanup.py               # Deletes browser temp profiles and week-old screenshots
│   ├── untrusted_text.py             # Clean employer text, strip lines aimed at a model, tag it as data
│   ├── db/models.py                  # SQLAlchemy Job model
│   ├── db/database.py                # DB engine + session
│   ├── matcher/profile.py            # Profile loader + pre-filter
│   ├── matcher/gemini.py             # Gemini AI scorer
│   ├── matcher/prepare.py            # One job in a scoring thread: page → filter → score
│   ├── notifier/telegram.py          # Telegram bot notifications
│   ├── applicant/
│   │   ├── runner.py                 # Apply orchestrator: letter, adapter, result messages
│   │   ├── base.py                   # Shared types + profile loader
│   │   ├── telegram_ingest.py        # Presses on Telegram (runs on your PC), starts apply.yml
│   │   ├── tailoring/                # Cover letter (and optional tailored CV): drafting, checks, PDF
│   │   ├── adapters/                 # Site-specific adapters
│   │   │   ├── agent_adapter.py      # AI agent (browser-use + custom tools)
│   │   │   ├── agent_secrets.py      # browser-use sensitive_data + untrusted-pages rules for the agent
│   │   │   ├── form_adapter.py       # Generic form engine (Greenhouse, Lever, Ashby, Workable)
│   │   │   └── linkedin_adapter.py   # LinkedIn rule-based adapter
│   │   ├── form_fill/                # Form engine: ats.py, fields.py, answers.py, llm.py, browser.py
│   │   ├── browser/                  # Stealth Playwright + email verification
│   │   └── salary/                   # Exchange rates, salary hint text, salary region per job
│   └── main.py                       # Scrape pipeline orchestrator
├── profile.yaml                      # Your profile & search config
├── examples/profile.private.yaml     # Template for the encrypted personal file
├── scripts/                          # Windows: Telegram ingest, DB sync, scheduled task
├── config.py                         # App settings (reads .env)
├── save_linkedin_session.py          # One-time LinkedIn session saver
└── requirements.txt
```
