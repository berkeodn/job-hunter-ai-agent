# Global sources: remote and relocation jobs beyond LinkedIn Türkiye

Date: 2026-12-02. Status: written while the owner was away ("ask as little as possible");
decisions marked *(call)* are mine and open to change.

## Why

LinkedIn alone has become a thin channel, and the search only covers Türkiye. The owner
now wants roles in Europe and the US too, both **fully remote (hiring from Türkiye)** and
**relocation with visa sponsorship**, from any platform, not only LinkedIn.

## Goals

- Pull postings from public job APIs and company career boards, next to the LinkedIn scrape.
- Keep only postings the owner can actually take: Türkiye, remote open to Türkiye/EMEA/
  worldwide, or abroad with visa/relocation support.
- Show each match's source and eligibility in the Telegram alert.
- Stay inside the Gemini free tier and keep Telegram readable.

## Non-goals (this step)

- Applying from the cloud for non-LinkedIn jobs (step 2b: needs a shared database and an
  always-on Telegram receiver; see "Next").
- Per-job tailored CVs (step 3).
- Sites without an API or that need a login (Relocate.me, Jobgether, Wellfound,
  Welcome to the Jungle).

## Anti-goals

- US-only remote roles or US onsite roles without sponsorship flooding the alerts.
- Hundreds of Telegram messages on the first run (backlog of old postings).
- Breaking the existing LinkedIn flow or the apply runner.

## Sources (all free, no key)

| Source | Endpoint | What we keep |
|---|---|---|
| Himalayas | `himalayas.app/jobs/api/search?q=…&country=Turkey` | remote jobs open to Türkiye or worldwide |
| Remotive | `remotive.com/api/remote-jobs?search=…` | `candidate_required_location` worldwide/Europe/EMEA/Türkiye |
| Arbeitnow | `arbeitnow.com/api/job-board-api?visa_sponsorship=true` | Germany/EU jobs with visa sponsorship |
| We Work Remotely | `weworkremotely.com/categories/<category>.rss` (4 feeds) | `<region>` worldwide/Europe/EMEA/Türkiye |
| Jobicy | `jobicy.com/api/v2/remote-jobs?tag=…` and `?geo=europe|uk&industry=data-science|dev` | `jobGeo` worldwide/Europe/EMEA/Türkiye |
| Landing.jobs | `landing.jobs/api/v1/jobs?limit=50&offset=…` | Europe (mostly Portugal) on-site with relocation, or remote |
| HN "Who is hiring" | Algolia `search_by_date` + `items/{id}` | comments with REMOTE or VISA, monthly thread |
| Greenhouse / Lever / Ashby | public board APIs per company | company list in `profile.yaml` (49 verified boards) |

Added 2026-12-03: We Work Remotely, Jobicy and Landing.jobs. Jobicy was dropped at first (its
v2 endpoint looked deprecated) but it still answers; its tag searches return mostly US-only jobs,
so it also lists the data-science and dev industries limited to Europe and the UK. Landing.jobs
lists open jobs only and its publish date can be months old, so its postings carry no date (the age
check skips them). Working Nomads was left out: it did not answer from the test machine.

## Design

- `src/sources/`: one module per source; each returns `Posting` records (frozen
  dataclass: source, external_id, title, company, location, url, apply_url, description,
  posted_at, remote, visa hint). `job_id = "<source>:<external_id>"` so ids never collide
  with LinkedIn's numeric ids.
- `src/sources/filters.py`, cheap checks before any LLM call:
  - title must match a role pattern (word boundaries; AI/LLM/ML/data roles), plus the
    existing deal-breakers and max-years rule;
  - posting age ≤ `max_posting_age_days` (14) *(call)*: no backlog flood;
  - location check: Türkiye → keep; remote + (worldwide/EMEA/Europe/Türkiye) → keep;
    remote + US/Canada-only → drop; onsite/hybrid in Europe/UK → keep (relocation, the LLM
    judges sponsorship); onsite US → keep only if the text offers visa sponsorship.
  - at most `max_new_per_source` (40) new postings per source per run *(call)*.
- `src/sources/pipeline.py: collect_from_sources()` stores new postings as `Job` rows with
  `passed_prefilter` set; `main.run()` adds them to the candidates. Dedup, scoring and
  notifications stay as they are.
- `Job` gets `source`, `eligibility`, `apply_url` columns (auto-migrated).
- Scoring prompt gets the owner's situation (lives in Türkiye, Turkish citizen, needs
  sponsorship abroad, open to remote and relocation) and returns `eligibility`:
  `turkey | remote_ok | relocation_visa | relocation_unclear | not_eligible`.
  `not_eligible` caps the score at 20.
- Telegram: alert shows a badge (🇹🇷 / 🌍 remote OK / ✈️ visa / ❔ visa unclear) and the source.
  Eliminated jobs are sent one by one only if score ≥ `rejected_notify_min_score` (40) and
  not `not_eligible` *(call)*; the rest are counted in the summary.
- LinkedIn: remote searches for the EU and worldwide are added; the Türkiye-only location
  post-filter now applies per search (`location_postfilter: false` on the new ones).
- Apply: unchanged. The runner already routes Greenhouse/Lever URLs to rule-based adapters
  and everything else to the agent. **Salary**: the profile figure is TL net/month; for
  jobs abroad the agent would convert it to EUR/USD and undersell. A private
  `salary_expectation_international` is used for non-Türkiye jobs; if it is empty the
  runner holds those jobs back (status `needs_salary`) and says so on Telegram.

## Next (2b, not in this step)

Cloud apply for non-LinkedIn jobs: move jobs.db to a free hosted database (one source of
truth instead of the artifact/desktop/JSON merges), receive Telegram button presses with
a webhook on a free worker (no 24 h loss while the PC is off), and run non-LinkedIn
applications on GitHub-hosted runners. LinkedIn stays on the PC.

## Left to the owner

- `salary_expectation_international` (e.g. yearly gross EUR/USD) in
  `private/profile.private.yaml`.
- Which countries count for relocation (default: EU/EEA, UK, Switzerland, US, Canada).
- Trimming or extending the company list.
