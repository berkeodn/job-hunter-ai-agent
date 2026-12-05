# Job Hunter AI Agent

Automated LinkedIn job scraping pipeline with AI-powered matching, Telegram notifications, and autonomous job application via an AI agent.

```
LinkedIn search → SQLite → Pre-filter → Gemini AI scoring → Telegram alert → Apply/Reject → AI Agent auto-apply
```

## Setup

### 1. Install dependencies

```bash
python -m venv .venv
source .venv/bin/activate  # Linux/Mac
# .venv\Scripts\activate   # Windows
pip install -r requirements.txt
playwright install chromium
```

### 2. Configure API keys

Copy the example env file and fill in your keys:

```bash
cp .env.example .env
```

| Variable | How to get it |
|---|---|
| `GEMINI_API_KEY` | [Google AI Studio](https://aistudio.google.com/apikey) — free |
| `NVIDIA_API_KEY` | Optional, for the apply agent: [build.nvidia.com](https://build.nvidia.com/settings/api-keys) → Generate API Key — free |
| `TELEGRAM_BOT_TOKEN` | Message [@BotFather](https://t.me/BotFather) on Telegram → `/newbot` |
| `TELEGRAM_CHAT_ID` | Message [@userinfobot](https://t.me/userinfobot) on Telegram to get your chat ID |
| `LINKEDIN_EMAIL` | Your LinkedIn login email |
| `LINKEDIN_PASSWORD` | Your LinkedIn login password |
| `IMAP_EMAIL` | Email for LinkedIn 2FA code fetching (IMAP) |
| `IMAP_PASSWORD` | App Password for the IMAP email account |

### 3. Edit your profile

Open `profile.yaml` and customize:

- **summary** — describe yourself (used by the AI scorer)
- **skills** — your tech stack
- **searches** — LinkedIn search queries to run
- **must_have_any / deal_breakers** — fast keyword pre-filter rules
- **english_proficiency** — used by the AI agent when filling forms

### 3b. Personal details and CV (kept encrypted)

The repo is public, so personal details and the CV never go in as plaintext:

| File (gitignored) | Committed as | Holds |
|---|---|---|
| `private/profile.private.yaml` | `private/profile.private.yaml.enc` | `personal:` block (name, address, date of birth, work authorization, ...), `salary_expectation` (TL net/month) and `salary_by_region` |
| `private/cv.pdf` | `private/cv.pdf.enc` | CV uploaded by the agent, and the fallback when tailoring fails |
| `private/cv.yaml` (optional) | `private/cv.yaml.enc` | The same CV as data (bullets with ids) for the tailored CV and cover letter |
| `private/voice.txt` (optional) | `private/voice.txt.enc` | Something you wrote yourself; sets the cover letter's tone, never quoted |

```bash
python -m src.private_files new-key      # once; put it in .env as PRIVATE_FILES_KEY
python -m src.private_files encrypt      # after editing either plaintext file
python -m src.private_files decrypt      # recreate the plaintext files from *.enc
```

Workflows decrypt with the `PRIVATE_FILES_KEY` secret and mask the address, date of birth
and salary in their logs. The runner stops with a Telegram alert if either file is missing.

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

### 4. Save LinkedIn session (recommended)

Run once to save login cookies and avoid repeated CAPTCHA challenges:

```bash
python save_linkedin_session.py
```

This creates `linkedin_session.json` which the agent reuses for subsequent runs.

`python save_site_session.py jobicy` saves a Jobicy session the same way (`jobicy_session.json`,
in the Desktop folder): Jobicy shows the employer's application only to signed-in members.

### 5. Run locally

```bash
# Scrape + score + notify
python -m src.main

# Auto-apply to approved jobs
python -m src.applicant.runner
```

### 6. Deploy to GitHub Actions

1. Push this repo to GitHub
2. Go to **Settings → Secrets and variables → Actions**
3. Add secrets: `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `LINKEDIN_EMAIL`, `LINKEDIN_PASSWORD`, `IMAP_EMAIL`, `IMAP_PASSWORD`, `APPLICANT_EMAIL`, `APPLICANT_PHONE`, `PRIVATE_FILES_KEY`
4. **Scrape workflow** runs on GitHub Actions every 6 hours
5. **Apply workflow** runs on a self-hosted runner (residential IP for anti-detection)
6. **Keepalive workflow** re-enables the scheduled workflows twice a month (GitHub disables them after 60 days without commits)
7. Because a self-hosted runner is attached, set **Settings → Actions → General → Approval for running fork pull request workflows** to *all external contributors*

## How it works

### Scrape pipeline

| Stage | What happens | Cost |
|---|---|---|
| **Other sources** | Fetches Himalayas, Arbeitnow, We Work Remotely, Jobicy, Hacker News "Who is hiring", Remote OK, Working Nomads, Jobspresso and Indeed (see below; Remotive, Landing.jobs, Relocate.me, Bayt and the company boards are off). First, saved before LinkedIn's long scrape | Free |
| **Scrape** | Fetches public LinkedIn job search results (cards only: title, company, place). Each search reads only postings since the last LinkedIn scrape (+2 h, at least 4 h, at most its `time_posted`): LinkedIn's guest search ignores sorting, so the window is what keeps a run to new postings, and a skipped run widens the next one. At most `linkedin_max_pages` (10) pages per search: the first holds ~60 cards and each next one 10, so ~150; a run scores only ~10 jobs a country, and 40 pages had read 2,690 cards in 22 minutes for ~100 scored jobs (2026-12-03). A 429 is tried again after 3-5 s, twice, then that search stops | Free |
| **Dedup** | Skips jobs already in the SQLite database | Free |
| **Pre-filter** | Keeps AI Engineer / Data Engineer titles only, drops titles with `title_deal_breakers` (staff, principal, junior, ...), then jobs missing required keywords or containing `deal_breakers` (title here; the description in the score stage) | Free |
| **AI Score** | Picks the run's best jobs (`src/score_stage.py`). For a LinkedIn job it first reads the job page, inside the scoring thread, so the 2-5 s LinkedIn gaps overlap Gemma's rate-limit waits and only picked jobs are read. A description deal-breaker frees the slot for the next job; a closed posting is dropped; an unreadable page leaves the job for the next run. Then Gemini scores 0-100 | Free (Gemini free tier) |
| **Notify** | Sends scored jobs to Telegram with Apply/Reject buttons | Free |

### Job sources beyond LinkedIn

Configured under `sources:` in `profile.yaml`. All are free and need no key: public APIs and feeds,
plus Indeed and Bayt through the [JobSpy](https://github.com/speedyapply/JobSpy) library (MIT).
The ones that filter for eligibility (remote open to Türkiye, visa sponsorship) are read in full,
since that is what most LinkedIn postings lack: on 2026-12-02/03, 23 of 442 scored LinkedIn jobs
were matches the owner could take, against 9 of 19 from Jobicy and 7 of 30 from Arbeitnow.

| Source | What it adds |
|---|---|
| Himalayas | Remote jobs open to Türkiye (`country: Turkey`) or to any country; up to `max_pages` (5) pages of 20 per query, newest first |
| Remotive | Remote jobs, with the region each one is limited to. **Off since 2026-12-03** (`enabled: false` in `profile.yaml`): no job kept in two days. |
| Arbeitnow | Jobs in Germany and Europe with visa sponsorship (`visa_sponsorship=true`), up to 10 pages of 100 |
| We Work Remotely | Remote jobs from 4 RSS feeds (back-end, full-stack, DevOps, other); `<region>` says where the employer hires. No auto-apply: the application is shown only to signed-in members |
| Jobicy | Remote jobs by tag, plus the data-science and engineering industries open to anywhere, EMEA, Europe, the UK or Türkiye in one search, following `nextCursor` (tag searches are mostly US-only). Polled at most hourly, as its terms ask. Jobicy shows the employer's link only to signed-in members: with your saved session (`save_site_session.py jobicy`) the runner opens the job, presses Apply Now and applies on the employer's site (`src/applicant/jobicy_link.py`); when code finds no link, the AI agent tries with the same session and only reports the employer page it reached (`jobicy_agent.py`, a few model steps); without a session, or when it expired, the job goes to you. |
| Landing.jobs | Tech jobs in Europe, mostly Portugal, many with relocation paid; also remote. Asked with browser headers: its firewall answered 403 to the bot User-Agent. Salary range and relocation go into the description. No auto-apply: Landing.jobs asks you to sign up first. **Off since 2026-12-03** (`enabled: false` in `profile.yaml`): 403 from GitHub even with browser headers. |
| Relocate.me | Tech jobs abroad that come with a relocation package (about 25 open at a time). The jobs sitemap lists them all; only pages whose URL reads like a wanted title are opened, one per second. The package (flight, housing, visa help) goes into the description, and a package with visa help counts as a visa offer. No auto-apply: Relocate.me asks you to sign in first. **Off since 2026-12-03** (`enabled: false` in `profile.yaml`): no job kept in two days. |
| Hacker News | The latest monthly "Ask HN: Who is hiring?" thread; `VISA` and `REMOTE` tags are read |
| Greenhouse / Lever / Ashby | Career boards of the companies listed under `ats:` (board slug = the company part of the board URL). **Off since 2026-12-03** (`enabled: false` in `profile.yaml`): the owner's call. |
| Remote OK | The latest ~100 remote jobs (`remoteok.com/api`); the card links to the job on Remote OK, as its terms ask |
| Indeed | Searches of the posting text per country site: `"data engineer" "visa sponsorship"` in the UK, Ireland, the Netherlands and Germany; data / AI engineer in the UAE, Qatar and Türkiye. Posted in the last `hours_old` (72) hours, `results_wanted` (30) each. One failing search (blocked, changed page) only skips itself |
| Working Nomads | One title search per query on the site's own search (`workingnomads.com/jobsapi/_search`, newest 100 each, free); the employer's apply link when the job has one. If the search fails, the latest ~40 jobs of `api/exposed_jobs/` |
| Jobspresso | Remote jobs, one RSS search per query (`jobspresso.co/?feed=job_feed`); for wanted titles the job page's "Apply for job" link (the employer's Lever, Greenhouse, ... page) becomes the apply link |
| Bayt | The Gulf's main board, data / AI engineer in the UAE and Qatar, where the employer arranges the work visa. No auto-apply: Bayt asks you to sign in first. **Off since 2026-12-03** (`enabled: false` in `profile.yaml`): 403 from GitHub (it asks for a proxy). |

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

- **Title**: must be an AI Engineer or Data Engineer title (`title_patterns`, the same rule as LinkedIn); titles with `title_deal_breakers` (staff, principal, manager, intern, junior, ...) are dropped.
- **Age**: older than `max_posting_age_days` (14) is dropped. Landing.jobs and Relocate.me postings carry no date (both list open jobs only, and a job can stay open for months), so they skip this check.
- **Location**: Türkiye is kept. Remote is kept when it is worldwide, Europe/EMEA or lists Türkiye; remote limited to the US, India, APAC and so on is dropped. Onsite in Europe is kept (relocation). Onsite in the US or Canada is kept only when the posting offers a visa.
- At most `max_new_per_source` (40) new jobs per source per run, newest first.
- **Hard requirements** (`src/matcher/requirements.py`, for every source, LinkedIn too, right before scoring): a posting that requires a language other than English or Turkish ("fluent German required", "Deutschkenntnisse", or a posting written in German, French, Spanish, ...) or that only takes people already living in, or allowed to work in, another country ("US residents only", "must have the right to work in the UK") is dropped with a `rejection_reason`, unless it offers sponsorship or relocation. A language named as a plus, or with English as an alternative, does not count.

Gemini then returns an `eligibility` verdict with the score (`turkey`, `remote_ok`, `relocation_visa`, `relocation_unclear`, `not_eligible`). `not_eligible` caps the score at 20. For jobs that need a visa the posting text decides, not the model (`src/matcher/eligibility.py`): `relocation_visa` only when the text offers sponsorship or relocation help, `relocation_unclear` when it says nothing, `not_eligible` when it rules sponsorship out. The Telegram message shows the verdict as a badge and names the source; View Job opens LinkedIn jobs as `www.linkedin.com/jobs/view/<id>/`, the form the LinkedIn app opens.

Eliminated jobs are sent to Telegram only when they scored at least `rejected_notify_min_score` (40, in `config.py`) and are not `not_eligible`.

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
| `remote` | jobs scored `remote_ok` (hired from Türkiye), and remote / EMEA / worldwide rows with no country |
| `default` | anything else (Greece and Eastern Europe are not targets: on-site roles there are dropped by the source filters and scored last) |

The figures are the local market median for a data / AI engineer with about 4 years, or a little above it, in the currency and period local employers quote (monthly in Sweden and Denmark).

A missing region falls back to its parent (`us_high_cost` to `us`, `uk_london` to `uk`, a Nordic country to `nordics`, Belgium / Austria / Luxembourg to `europe_west`, Spain / Italy / Portugal to `europe_south`), then `default`, then the older single `salary_expectation_international`. With none of these set, the job is held as `needs_salary`.

### Models and free-tier limits

Everything runs on free tiers: the Gemini API (`GEMINI_API_KEY`) and, for the apply agent, optionally NVIDIA's free API (`NVIDIA_API_KEY`). Each model has its own quota, so `config.py` chains several:

| Job | Models, in order | Free tier per model (AI Studio, 2026-12) |
|---|---|---|
| Scoring | `gemma-4-26b-a4b-it`, then `gemma-4-31b-it`; `gemini-3.1-flash-lite` only when both are busy (503) or out of quota (`gemini_reserve_models`) | Gemma 30 RPM, **16K tokens/min**, 14.4K RPD |
| Apply agent | `nvidia/nemotron-3.5-super-vl-120b-a12b` (NVIDIA's free API, only with `NVIDIA_API_KEY`), `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`, `gemini-3.8-flash`, `gemini-4-hydrogen`, `gemini-3.6-flash`; a model that times out or is overloaded is asked last for 2 minutes | NVIDIA ~40 RPM per account (unpublished); Flash-Lite 15 RPM / 250K TPM / 500 RPD; the other Gemini models 5 RPM / 250K TPM / 20 RPD |

- Calls are paced to 90% of each model's requests and tokens per minute (`src/rate_limit.py`, limits in `model_rate_limits`; thread-safe, each call books its slot). `scoring_concurrency` (4) jobs are scored at once, each on the Gemma model that is free soonest. Measured on 2026-12-02/03: about 3.4 jobs a minute, so a run that scored 500 ran for almost three hours.
- Limits per run, so a run ends in well under an hour and Telegram stays readable (2026-12-03):
  - Per country (`country_of` in `src/matcher/priority.py`: the US and its expensive metros count as one, the UK and London as one; remote-anywhere, Europe-wide and unknown places count as one each), scoring goes on until `matches_per_country_day` (5) jobs the owner can take scored at least `score_threshold` in the last 24 hours (`scored_at`): the posting offers a visa or relocation, it is remote and open to Türkiye, or it is in Türkiye. A match abroad that says nothing about a visa (❔) does not fill the day, so the country is scored on until it has ones that do; and at most `scoring_per_country` (10) calls per run. A country whose day is full is not scored, its pages are not read; fewer than 5 matches means the next run goes on with it. No more calls are in flight for a country than the matches it still needs. Greece / Eastern Europe are not targets and are not scored.
  - Within a country, before any scoring (`relevance`): a posting that offers visa sponsorship or relocation first (one that rules it out last), then a wanted title (`preferred_roles` and close ones: ML / LLM / MLOps / analytics engineer), then a title below lead / head / manager level, then the newest. LinkedIn shows the description only on the job page, so each country's best 7 (`matches_per_country_day` plus 2) are read first, paced 2-5 s a page; the description pre-filter drops some of them right away. The countries take turns: every country's first job, then every country's second, and so on.
  - At most `gemini_max_per_run` (100) scoring calls in all, and none started after `scoring_time_budget_s` (2700 s, the page reads above included); a manual scrape run can lower the cap with the `score_limit` input. The workflow step stops after 120 minutes as a safety net.
  - Telegram gets everything a run finds (`notify_per_country` 0 = no limit; with a number, at most that many per country: matches first, best score first, then eliminated jobs in the slots left; `src/notify_quota.py`), except matches abroad that do not mention a visa (❔ `relocation_unclear`): at most `notify_unclear_per_country_day` (5) of those per country in 24 hours (`notified_at`), best score first, so they stay visible without crowding out the rest. A company-wide line such as "may provide visa sponsorship for certain positions" is not a visa offer (`visa_signal`). Matches a run scored but did not send (a cancelled run, or that limit) go out in later runs while they were found in the last `notify_carry_over_days` (2) days.
  - Jobs not scored in a run stay for the next one, newest first; unscored jobs older than `unscored_max_age_days` (7) are dropped.
  - With `scoring_per_country` 0 the old order applies: EU / UK / US / Canada / UAE / Qatar / Europe-wide first, then remote-anywhere, unknown places, Türkiye, and Greece / Eastern Europe last; then the newest; no source takes more than `scoring_source_share` (40%) while others wait. Telegram sends the jobs in Türkiye after all the others either way.
- The form engine asks the apply-agent's Gemini models (one call per form) and shares their per-minute limiters with the agent.
- NVIDIA's free API (`NVIDIA_API_KEY`, a free key from build.nvidia.com) is optional: without the key the agent leaves the NVIDIA models out. `python -m src.llm_probe` (workflow "LLM provider probe") checks what a candidate model can do (tool call, JSON, image input, a long prompt) and times three synthetic agent steps (page, screenshot, JSON answer) before it goes into `agent_models`. NVIDIA logs the prompts of its free API.
- A busy scoring model (503 "high demand") hands the job to the other model at once. When both are busy the job waits 10 s, then 30 s, and then 1, 2 and 4 minutes before the run gives up; the jobs left stay unscored for the next run (before, they were stored with score 0).
- A per-minute 429 rests that model for as long as Google's error asks ("Please retry in 54s", 60 s when it does not say) while the other model goes on. A daily-quota 429 stops the model for the rest of the run; when no model has quota left, scoring stops at once.
- The agent hands a step to the next model when the current one is out of daily quota, overloaded, or would have to wait more than 45 s. Gemma is not in the agent chain: one agent step (15-25K tokens) is larger than its 16K tokens/minute.
- Limits change without notice. Check yours at aistudio.google.com/rate-limit and edit `model_rate_limits`. Free-tier prompts may be used by Google to improve its products.

### Auto-apply pipeline

| Stage | What happens |
|---|---|
| **Telegram callback** | User presses "Apply" on a job notification |
| **DB lookup** | Runner fetches job URL from SQLite by job_id |
| **Adapter selection** | Greenhouse, Lever, Ashby and Workable → form engine; LinkedIn and every other site → AI agent |
| **Form engine** | Reads every field of the form, answers them all with one model call, fills them with Playwright, submits (details below) |
| **AI Agent** | Browser-use agent navigates the form, fills fields from `profile.yaml`, submits; also takes over when the form engine cannot finish |
| **Result notification** | Telegram message with result (success / fail with Retry button / captcha / closed) |

### Form engine

`src/applicant/form_fill/` is one engine for every single-page application form; there is no per-site filling code. The only per-site part is `ats.py`: which hosts it handles and the URL of their form page (Lever `/apply`, Ashby `/application`, Workable `/apply/`, Greenhouse's embed form from the job id).

1. Open the form page and wait for it to draw (company career pages with `?gh_jid=` embed the Greenhouse form in an iframe; the engine waits for it). A 404, or a page with no form that says the job is closed, ends the job as `closed`.
2. Read every control of the application form, in the page or the iframe holding it (`fields.py`); when the page has several `<form>`s, only the one holding most of the controls (not a newsletter or search box): text, textarea, select, radio, checkbox, checkbox groups, custom dropdowns (comboboxes, opened once to read their options), Yes / No toggle buttons, file inputs.
3. Name, email, phone and LinkedIn come from the profile, when the field's whole label asks for them (or its input type is email / tel); someone else's details ("referrer email") are left to the model. Everything else goes to the model in one call (`answers.py`) with the job posting; page text is passed as data, not instructions. Address, postal code, district and date of birth are never sent: the model answers with a token such as `{{postal_code}}` and the program puts the value in. Every answer is checked against its field (an option must be one of the field's options).
4. Fill with Playwright (`browser.py`); the CV goes to the resume field only.
5. If a required field is still empty, hand the job to the agent. Otherwise submit and read the outcome: confirmation text or a new thank-you path in the URL → `applied`; captcha challenge → `captcha`; the form still there with errors that were not there before the click → hand over to the agent. Anything else after the click, errors included, is `unconfirmed`: the application may have gone through, so it is never retried.

Errors are logged by their first line only: Playwright's call log can quote what was typed.

### Tailored CV and cover letter

Every approved job gets an English cover letter written for it (`src/applicant/tailoring/`); the CV
goes as your own `cv.pdf`, untouched. The letter is written by one call, edited by a second and
checked by code (asked for 220-320 words, kept from 150, 3-4 paragraphs, numbers only from
`private/cv.yaml` and your situation, the company named, a banned-phrase list); one more edit fixes
what failed, and after that the application goes without a letter. The stronger models write it
(`letter_models`), with flash-lite last, only when they are all busy. When every model is busy
(503), a call tries again after 30 s and 60 s; if it still gets no answer, the job waits and later
runs try again for `letter_wait_hours` (6) after the Apply press. The letter is printed to PDF in
the CV's layout (Spectral, bundled under the SIL OFL) by Playwright.

The same holds after Send: when every model is busy (503, or a per-minute 429) while the agent looks
for the Jobicy employer link or the form engine answers the form, it waits a minute (per-minute
quotas reset) and tries again, up to 3 times (`busy_retries`, `busy_retry_wait_s`). Still busy: the
job keeps its status, with no "failed" message, and later runs try again for `letter_wait_hours`
after the press. A model out of its daily quota is not waited for.

Tailoring the CV itself is off (`tailor_cv`, turned off 2026-12-03: a weak model dropped too many
bullets for too little gain). When on, one model call picks and orders the bullets of `cv.yaml`, may
swap a few words for the posting's term for something you already did, writes a 2-3 sentence summary
and orders skills and projects; code checks every change and keeps the original piece when a check
fails.

With `tailored_docs_review` on (default), the apply run sends the letter PDF (and the CV, when it was
tailored) to Telegram with ✅ Send and ❌ Cancel and applies only after Send; with it off, it drafts and applies in one run and sends the
files afterwards as a record. Files are named `First_Last_CV.pdf` and `First_Last_Cover_Letter.pdf`
and stay on the runner machine (`TAILORED_DOCS_DIR`, under the gitignored `private/`); they never go
to artifacts, commits or logs. Folders older than 60 days are deleted. When `cv.yaml` is missing or
no free model answers, the usual `cv.pdf` goes without a letter, and the review message says so.
Drafting that crashes or takes longer than `tailored_docs_timeout_s` (900) still ends in a review
message, offering the usual CV: with review on, nothing is applied without Send. A review message
that does not go out is sent again on the next run (for 24 hours) without drafting again. Review
messages go only while the Telegram ingest is alive (`ingest_features.json` under
`ingest_stale_minutes`, 30, old); otherwise the job waits and Telegram says to check the ingest.
While the browser agent runs with a letter or a tailored CV, log lines that quote the letter or name
the job's document folder are rewritten (`[cover letter]`, `<job folder>`).

Pressing Apply or Send starts `apply.yml` at once (`gh workflow run` from the Telegram ingest); the
ingest's workflow watchdog (below) is the fallback. Settings: `tailored_docs_enabled`, `tailored_docs_review`,
`tailor_cv`, `writing_models`, `letter_models`, `writing_retries`, `writing_retry_wait_s`,
`letter_wait_hours`, `writing_call_timeout_s`, `tailored_docs_timeout_s`, `trigger_apply_on_press`,
`ingest_stale_minutes`, `pdf_browser_channel` (`chrome` on a Mac without Playwright's browsers).

Set `FORM_FILL_DRY_RUN=true` (or the `dry_run` input of `apply.yml`) to fill a form without submitting it. A screenshot of the filled form is saved in `screenshots/`.

### Application statuses

| Status | Meaning |
|---|---|
| `not_applied` | Scraped, awaiting user decision |
| `approved` | User pressed "Apply", queued for agent |
| `awaiting_review` | Tailored CV and letter sent to Telegram; waiting for Send or Cancel |
| `reviewed` | Send pressed: the next run applies with the reviewed documents |
| `cancelled` | Cancel pressed; Apply on the old notification drafts new documents |
| `applied` | Agent successfully submitted the application |
| `failed` | Agent failed — Retry button available in Telegram |
| `unconfirmed` | The form engine clicked submit but saw no confirmation; maybe sent, so no Retry button. Counts as applied for the daily limit and duplicate checks |
| `captcha` | CAPTCHA blocked — manual apply needed |
| `closed` | Job no longer accepting applications or already applied |
| `expired` | Approved, but the job was scraped more than `approval_max_age_days` (30) days ago, so it was skipped |
| `manual` | The bot cannot apply on this site: a board that shows the application only to members (We Work Remotely, Landing.jobs, Relocate.me, Bayt), a Hacker News comment, or a site the agent found asking for an account. Telegram sends an "Apply on the site" link, no Retry. The agent never signs up or logs in anywhere but LinkedIn |
| `needs_salary` | Approved job outside Türkiye, but `private/profile.private.yaml` has no salary line for its region (`salary_by_region`, `salary_expectation_international`); set it, re-encrypt, then press Retry |

### Key features

- **Anti-detection**: Random delays between applications, daily limit (configurable), realistic browser fingerprint, LinkedIn session reuse
- **CAPTCHA handling**: Detected across all adapters, user notified via Telegram with manual apply link
- **Retry mechanism**: Failed applications get a Retry button in Telegram, deduplicated to prevent double-apply
- **LinkedIn 2FA**: Automatic email verification code fetching via IMAP
- **DB synchronization**: Apply results preserved across scrape/apply workflow runs via backup-restore mechanism
- **Custom form tools**: CDP-based typing, force click, autocomplete handling for dynamic forms (Workday, etc.)

## Project structure

```
job-hunter-ai-agent/
├── .github/workflows/
│   ├── scrape.yml                    # Scrape + score + notify (GitHub Actions)
│   ├── apply.yml                     # Auto-apply (self-hosted runner)
│   └── keepalive.yml                 # Re-enables workflows before GitHub's 60-day idle cutoff
├── src/
│   ├── scraper/linkedin.py           # LinkedIn public search scraper (job cards)
│   ├── scraper/linkedin_detail.py    # LinkedIn job page: description, work type, closed
│   ├── scraper/pacing.py             # Request spacing shared by threads (LinkedIn 2-5 s, 429 hold)
│   ├── score_stage.py                # Stage 4: pick, read LinkedIn pages, score, save
│   ├── sources/                      # Himalayas, Remotive, Arbeitnow, WWR, Jobicy, Landing.jobs, Relocate.me, HN, ATS, Remote OK, Working Nomads, Jobspresso, Indeed/Bayt + filters
│   ├── private_files.py              # Encrypt/decrypt private/ (profile.private.yaml, cv.pdf)
│   ├── untrusted_text.py             # Clean employer text, strip lines aimed at a model, tag it as data
│   ├── db/models.py                  # SQLAlchemy Job model
│   ├── db/database.py                # DB engine + session
│   ├── matcher/profile.py            # Profile loader + pre-filter
│   ├── matcher/gemini.py             # Gemini AI scorer
│   ├── matcher/prepare.py            # One job in a scoring thread: page → filter → score
│   ├── notifier/telegram.py          # Telegram bot notifications
│   ├── applicant/
│   │   ├── runner.py                 # Apply orchestrator (polls Telegram, picks adapter)
│   │   ├── base.py                   # Shared types + profile loader
│   │   ├── telegram_poll.py          # Telegram callback polling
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
├── config.py                         # App settings (reads .env)
├── save_linkedin_session.py          # One-time LinkedIn session saver
└── requirements.txt
```

## Workflows

### Scrape (`scrape.yml`)
- **Runs on**: GitHub Actions (schedule: every 6 hours at :17 past + manual; one run at a time). GitHub may still delay or skip a scheduled run under load
- **Does**: Scrape → Score → Notify via Telegram
- **Artifact**: Uploads `jobs.db` for the apply workflow

### Apply (`apply.yml`)
- **Runs on**: Self-hosted runner (schedule: :07 and :37 past + manual; started by the Telegram ingest after a press)
- **Inputs**: `test_url` — optional direct job URL for testing; `dry_run` — the form engine fills the form but does not submit
- **Does**: Downloads scrape DB → Restores local apply statuses → Processes approved/retried jobs → Uploads updated DB
- **DB sync**: Backs up local `apply_status` before downloading scrape DB, then merges back to preserve apply results

### Local machine: latest scrape DB + Telegram (no full apply here)

GitHub does not push the scrape `jobs-db` artifact to your PC automatically. On your machine you only:

1. **`scripts/sync_local_jobs_db_from_scrape_artifact.ps1`** — pull the latest successful scrape artifact, replace `jobs.db`, merge your existing `apply_status` rows back (`_local_sync_apply_backup.json`). Use `-SkipDownload` if `jobs.db.scrape-artifact` is already fresh.
2. **Telegram ingest** — either run **`scripts/run_telegram_ingest.ps1`** afterward, or pass **`-RunTelegramIngest`** on the sync script so ingest runs immediately after sync. Add **`-AlsoRun`** with `-RunTelegramIngest` if you also want `src.applicant.runner` after ingest.

**Scheduled task:** **`scripts/register_sync_then_ingest_schedule.ps1`** — every tick downloads the **latest** scrape `jobs-db` artifact (`gh`), merges into `jobs.db`, then runs Telegram ingest (hidden: **`sync_then_ingest_silent.vbs`**). Requires **`gh auth login`**. If you still have the legacy task **`job_finder-telegram-ingest`**, remove it: `Unregister-ScheduledTask -TaskName 'job_finder-telegram-ingest' -Confirm:$false`.

That is the end of the local “sync + queue” step. You do **not** run Auto Apply just to upload an artifact.

The ingest also keeps this checkout current: `run_telegram_ingest.ps1` runs `git pull --ff-only` at most
every 30 minutes, writes `ingest_features.json` next to `jobs.db` (the runner sends review messages
only when it is there), and after a press that queued a job or sent a reviewed one, starts `apply.yml`
with `gh workflow run`. Rollout of new ingest code needs one manual `git pull --ff-only` here; the
scheduled task keeps it current after that.

GitHub delays and drops scheduled runs (apply.yml's cron stopped firing in 2026-09, scrape.yml's after
the repo rename), so the ingest also runs a workflow watchdog: at most every `watchdog_check_minutes`
(5) it asks `gh run list` when each workflow last ran, and starts `scrape.yml` when that was more than
`scrape_watchdog_hours` (6.5) ago, and `apply.yml` when jobs wait and its last run is more than
`apply_watchdog_minutes` (20) old. A queued or running run counts as fresh; 0 turns a check off.
An `apply.yml` run you cancelled is not started again: its job keeps waiting until a press, Retry or
the next scheduled run.
It only works while the Desktop is on; GitHub's own schedule stays in place.

### Auto Apply Runner (self-hosted) — applies + uploads

**`apply.yml`** on the self-hosted runner (scheduled every ~30 minutes) downloads the latest `jobs-db` artifact, merges apply statuses from **that** machine’s `jobs.db`, runs the LinkedIn applicant, then uploads the updated `jobs-db` artifact. So: **artifact refresh + approvals + applications + upload** happen in that job.

If your dev PC and the self-hosted runner are **not** the same machine, `approved` must exist on the runner’s `jobs.db` (copy DB, or run Telegram ingest on the runner, or rely on the merge step in `apply.yml` if you already sync files).

Inspect any SQLite copy: `python -m src.applicant.inspect_jobs_db` or `--db path/to/jobs.db`.
