from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    gemini_api_key: str = ""
    # NVIDIA's free API (build.nvidia.com) for the apply agent; without it the agent uses Gemini only.
    nvidia_api_key: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    db_url: str = "sqlite:///jobs.db"

    # Job scoring: Gemma 4 26B via Gemini API (free tier)
    gemini_model: str = "gemma-4-26b-a4b-it"
    # More scoring models (comma-separated), each with its own free quota. Parallel scoring
    # sends each job to the one free soonest; they also take over when one is busy or out of
    # daily quota.
    gemini_fallback_models: str = "gemma-4-31b-it"
    # Asked only when every scoring model above is busy (503 high demand) or out of quota, so
    # its scores stay rare and the apply agent keeps most of this model's free quota.
    gemini_reserve_models: str = "gemini-3.1-flash-lite"
    # One scoring call gives up after this long (a normal one takes 5-20 s) and the next model takes it.
    scoring_request_timeout_s: float = 90

    # Apply agent: free models, tried in order. The next one takes over a step when the current
    # one is rate limited, overloaded, out of daily quota or its API key is not set; one that timed
    # out or was overloaded is asked last for agent_model_cooldown_s. Order from the 2026-12-04 probe
    # of every NVIDIA chat model (src/llm_probe.py, three synthetic agent steps each):
    # nemotron-3.5-super-vl picked the right radio 3/3 in 6-10 s, the only fast and right one. Then
    # the two Gemini flash-lite models (500 a day each), then nemotron-3-nano-omni (2/3, 12-19 s) as
    # the NVIDIA stand-in when Gemini answers 503, then the Gemini flash models (20 a day each).
    # Left out: glm-5.3-flash and minimax (34-48 s a step, over the NVIDIA timeout), inkling-2-small
    # (23-56 s), step-5, mistral-large-4 (65-99 s), kimi (overloaded), nemotron-3.5-bolt (clicked the
    # wrong radio), nemotron-3.5-lightning, laguna and nemotron-3-ultra (no image input), gemma-3 and
    # cosmos (404 for this account). Gemma on Gemini's API is left out on purpose: its free tier allows
    # 16K tokens per minute and one agent step is 15-25K tokens. Free-tier prompts may be used by
    # Google to improve its products and are logged by NVIDIA. The form engine uses only the Gemini
    # models of this list.
    agent_models: str = (
        "nvidia/nemotron-3.5-super-vl-120b-a12b,gemini-3.5-flash-lite,gemini-3.1-flash-lite,"
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning,gemini-3.8-flash,gemini-4-hydrogen,gemini-3.6-flash"
    )

    # Free-tier limits per model, from this project's AI Studio rate-limit page (2026-12-02).
    # Calls are paced to 90% of rpm / tpm (input tokens per minute) and a process stops using a
    # model at 90% of rpd. Google changes these without notice: aistudio.google.com/rate-limit
    model_rate_limits: dict[str, dict[str, int]] = {
        "gemma-4-26b-a4b-it": {"rpm": 30, "tpm": 16_000, "rpd": 14_400},
        "gemma-4-31b-it": {"rpm": 30, "tpm": 16_000, "rpd": 14_400},
        "gemini-3.5-flash-lite": {"rpm": 15, "tpm": 250_000, "rpd": 500},
        "gemini-3.1-flash-lite": {"rpm": 15, "tpm": 250_000, "rpd": 500},
        "gemini-3.8-flash": {"rpm": 5, "tpm": 250_000, "rpd": 20},
        "gemini-3.6-flash": {"rpm": 5, "tpm": 250_000, "rpd": 20},
        "gemini-4-hydrogen": {"rpm": 5, "tpm": 250_000, "rpd": 20},
        # NVIDIA's free API: about 40 requests a minute per account (not published by NVIDIA;
        # 2026-12), no token limit seen. The daily figure (~10,000 per account) is unverified:
        # half of it each, so the two together stay under it.
        "nvidia/nemotron-3.5-super-vl-120b-a12b": {"rpm": 40, "rpd": 5_000},
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning": {"rpm": 40, "rpd": 5_000},
    }
    # Any model not in the table gets the strictest common free tier.
    default_rate_limit: dict[str, int] = {"rpm": 5, "tpm": 250_000, "rpd": 20}

    # Scoring calls per run; a manual scrape run can lower it with the score_limit input. Measured
    # 2026-12-02/03: ~3.4 jobs/min, so 500 ran for almost 3 hours; 200 take about an hour. 200 (owner,
    # 2026-12-05; was 100): about 6% of scored jobs are matches the owner can take, so 100 a run gave
    # ~6 of the ~50 a day the per-country goals ask for.
    gemini_max_per_run: int = 200
    # Per country (priority.country_of): scoring stops once this many matches (score >=
    # score_threshold) were scored in the last 24 hours; 0 = no goal. 20 (owner, 2026-12-05; was 5):
    # no country reached 5 a day, and wider searches should not stop a country at 5.
    matches_per_country_day: int = 20
    # Per country and run: at most this many scoring calls, the countries taking turns so the US and
    # the UK cannot use up the run. 0 = no country limit (and no daily goal). 100 (owner, 2026-12-05; was
    # 20, before that 10): the US and the UK queue hundreds of jobs and 20 a run left most of them
    # unscored; the other countries still go first in every round, and gemini_max_per_run caps the run.
    scoring_per_country: int = 100
    # The score stage (reading pages before ranking included) starts no scoring call after this
    # long (seconds); 0 = no limit. 75 minutes leaves the scrape step (LinkedIn ~8 min before it,
    # Telegram after it) inside its 120-minute timeout.
    scoring_time_budget_s: float = 4500
    # Rank UK jobs at a licensed Skilled Worker sponsor (gov.uk register, ~10 MB CSV, read only
    # when a UK job waits) like jobs that offer a visa (src/matcher/uk_sponsors.py).
    uk_sponsor_register: bool = True
    # Scoring calls in flight at once. The scoring model and its fallbacks share the work, each
    # paced to its own 16K tokens/minute; more threads only overlap Gemma's ~25 s answer time.
    scoring_concurrency: int = 4
    # LinkedIn descriptions are read only for jobs picked for scoring, and some then fail the
    # description pre-filter: the stage picks this share more and stops at gemini_max_per_run.
    scoring_overshoot: float = 0.15
    # When every scoring model is busy (Google's "high demand" 503 passes in minutes), a job waits
    # this long before each new try; the run stops scoring only when they are still busy after it.
    scoring_outage_waits_s: tuple[float, ...] = (60.0, 120.0, 240.0)
    # No source gets more than this share of a run's scoring calls while others wait (priority.py).
    scoring_source_share: float = 0.4
    # Jobs still unscored this many days after they were found are dropped. 0 = keep forever.
    unscored_max_age_days: int = 7

    # Only notify if match score >= this value
    score_threshold: int = 60
    # Below the threshold, still send the job (with an Apply button) if it scored at least
    # this much and is not `not_eligible`; the rest only show up as a count in the summary.
    rejected_notify_min_score: int = 40
    # Per country and run, at most this many jobs go to Telegram: matches first (best score first),
    # then eliminated ones in the slots left. 0 = no limit (owner's choice 2026-12-03: scoring is
    # limited per country instead, and what a run finds goes out at once).
    notify_per_country: int = 0
    # Matches held back by notify_per_country (or a cancelled run) go out in later runs while they
    # were found in the last this many days.
    notify_carry_over_days: int = 2
    # Matches abroad whose posting says nothing about a visa ("relocation_unclear") go to Telegram
    # too, but at most this many per country in 24 hours, best score first (0 = no limit). They do
    # not count toward matches_per_country_day; held ones come back while carried over.
    notify_unclear_per_country_day: int = 5

    # Content dedup: ignore duplicates only within this window (days).
    # If the same title+company was notified more than N days ago, treat as new.
    dedup_days: int = 7

    # Scraping settings
    scrape_delay_min: float = 2.0
    scrape_delay_max: float = 5.0
    # LinkedIn answers 429 when it throttles: wait a random time in this range and send the same
    # request again, at most linkedin_retries times; then that search (or job page) is given up.
    linkedin_retry_wait_s: tuple[float, float] = (3.0, 5.0)
    linkedin_retries: int = 2
    # Each search reads postings from the last LinkedIn scrape on (plus this margin, at least
    # linkedin_window_min_s), not its whole time_posted window: runs come every 6 h and a 24 h
    # window was 3/4 repeats. A skipped run widens the next window, up to time_posted.
    linkedin_window_margin_s: int = 7200
    linkedin_window_min_s: int = 14400
    # Pages per search at most: the first holds ~60 cards, each next one 10 (10 pages = ~150).
    # A run scores at most scoring_per_country jobs a country, so more pages only add wait: on
    # 2026-12-03 40 pages read 2,690 cards in 22 min for 241 title matches and ~100 scored.
    linkedin_max_pages: int = 10

    # Auto-apply settings
    linkedin_email: str = ""
    linkedin_password: str = ""
    applicant_email: str = ""
    applicant_phone: str = ""
    # Decrypted from private/cv.pdf.enc by `python -m src.private_files decrypt`
    cv_path: str = "private/cv.pdf"
    # Browser that prints the tailored CV and letter to PDF: "" = Playwright's Chromium (the runner),
    # "chrome" = the installed Google Chrome (a Mac without Playwright browsers).
    pdf_browser_channel: str = ""
    # Tailored CV + cover letter per application (src/applicant/tailoring). Review sends both to
    # Telegram with Send / Cancel before applying; off = drafted and applied in one run, and the letter
    # comes to Telegram after the application. Off since 2026-12-05: the owner finds the letters good.
    tailored_docs_enabled: bool = True
    tailored_docs_review: bool = False
    # One folder per job (cv.pdf, cover_letter.pdf/.txt, meta.json); apply.yml points it outside the workspace.
    tailored_docs_dir: str = "private/generated"
    # Models for the CV plan and the letter, strongest first; same free-tier limiters as the agent.
    writing_models: str = "gemini-3.8-flash,gemini-4-hydrogen,gemini-3.6-flash,gemini-3.5-flash-lite"
    # The cover letter's models, strongest first. Flash-lite is the last resort when the others are busy
    # (503). Chosen while the owner read every letter in review (2026-12-03); review is off since 2026-12-05.
    letter_models: str = "gemini-3.8-flash,gemini-4-hydrogen,gemini-3.6-flash,gemini-3.5-flash-lite"
    # Tailor the CV to each job (pick, order and lightly edit bullets). Off: the usual cv.pdf goes untouched
    # and only the cover letter is written (the owner's choice, 2026-12-03).
    tailor_cv: bool = False
    # When every model is busy (503), a writing call tries the list again this many times, waiting
    # writing_retry_wait_s, then twice that, ...
    writing_retries: int = 2
    writing_retry_wait_s: float = 30
    # One writing call (retries and rate-limit waits included) gives up after this many seconds.
    writing_call_timeout_s: float = 300
    # One model's answer to a writing or form call: longer, the next model is asked. Answers took 12-16 s;
    # gemini-3.8-flash once gave none for the whole 300 s writing call and the other models were never asked.
    model_answer_timeout_s: float = 90
    # Printing one PDF (CV or letter) gives up after this many seconds; it takes a few. A letter without
    # its PDF still goes into text boxes.
    pdf_print_timeout_s: float = 60
    # Drafting one job's documents gives up after this many seconds, then the job goes with the usual CV
    # and no letter: three writing calls at their limit (write, edit, one more edit) plus printing.
    tailored_docs_timeout_s: float = 960
    # A letter no model could write (all busy) is tried again on later runs for this many hours after
    # the Apply press; after that the documents go without a letter.
    letter_wait_hours: int = 6
    # Every model busy (503 high demand, per-minute 429) while finding the Jobicy link or filling the
    # form: wait busy_retry_wait_s (per-minute quotas reset in a minute) and try again, this many times,
    # within the run. Still busy: the job waits for a later run, for letter_wait_hours after the press.
    busy_retries: int = 3
    busy_retry_wait_s: float = 60
    # Fernet key for private/*.enc (GitHub secret PRIVATE_FILES_KEY, local .env)
    private_files_key: str = ""
    # Applications sent per UTC day (owner, 2026-12-05: 50). One takes about 6 minutes of the runner,
    # ~18 NVIDIA and ~7 Gemini calls; past ~20 letters a day the flash models' 20 a day are used up
    # and flash-lite writes the rest.
    max_daily_applications: int = 50
    # Form engine (Greenhouse / Lever / Ashby / Workable): fill the form but do not submit.
    # For a first test run; the job is marked failed with a "dry_run" message.
    form_fill_dry_run: bool = False
    # Approved jobs scraped more than this many days ago are marked `expired`
    # instead of applied (approvals left over while the runner was off). 0 = never.
    approval_max_age_days: int = 30
    # An Apply press older than this many hours (or from before press times were kept) is
    # marked `expired` and the user is asked to press again. 0 = never.
    approval_max_age_hours: int = 48
    # The Telegram ingest starts apply.yml (gh workflow run) right after an Apply or Send press.
    trigger_apply_on_press: bool = True
    # The runner sends review messages only when the ingest wrote ingest_features.json within this
    # many minutes (it rewrites it every run, every 2 minutes).
    ingest_stale_minutes: int = 30
    # GitHub repo (owner/name) whose apply.yml / scrape.yml the ingest starts.
    apply_workflow_repo: str = "berkeodn/job-hunter-ai-agent"
    # GitHub drops scheduled runs, so the ingest starts them itself (workflow_watchdog.py):
    # scrape.yml when its last run is older than this many hours (0 = never) ...
    scrape_watchdog_hours: float = 6.5
    # ... apply.yml when jobs wait and its last run is older than this many minutes (0 = never):
    # 20, so a cover letter no model could write (all busy) is tried again within about 25 minutes,
    apply_watchdog_minutes: int = 20
    # asking gh at most this often.
    watchdog_check_minutes: int = 5
    headless: bool = True

    # browser-use BrowserProfile (see browser_use.browser.profile.BrowserProfile model_fields)
    browser_use_cross_origin_iframes: bool = True
    browser_use_max_iframes: int = 120
    browser_use_max_iframe_depth: int = 8
    browser_use_min_wait_page_load_time: float = 0.35
    browser_use_wait_network_idle_page_load_time: float = 0.75
    browser_use_wait_between_actions: float = 0.15
    browser_use_accept_downloads: bool = True

    # browser-use Agent: local loop fingerprint (hard-stop) + optional mid-run loop prompt
    agent_loop_watchdog_enabled: bool = True
    agent_loop_window_actions: int = 24
    agent_loop_max_identical_in_window: int = 6
    agent_loop_max_consecutive_identical: int = 5
    # If True, register_should_stop_callback stops the run when thresholds hit (aggressive).
    # If False, rely on browser-use loop_detection nudges + optional mid-run prompt below.
    agent_loop_hard_stop: bool = False
    # When ActionLoopDetector.get_nudge_message() is non-empty (same as browser-use loop nudge),
    # append our extra UserMessage once per agent run. Env: AGENT_LOOP_MID_RUN_PROMPT_ENABLED
    agent_loop_mid_run_prompt_enabled: bool = True
    # Steps in a row that only scroll or wait (any amount): a reminder at the first number, the run
    # stops (failed, with Retry) at the second; 0 turns either off.
    agent_idle_steps_nudge: int = 5
    agent_idle_steps_stop: int = 10
    # Steps that used an element index not on the page (browser-use only notes it, the model often
    # clicks it again): a reminder to click by visible text, then the run stops...
    agent_missing_index_nudge: int = 2
    agent_missing_index_stop: int = 5
    # ...counted over this many recent steps (other steps in between do not reset the count).
    agent_missing_index_window: int = 8
    # The same form action (typing, selecting) with the same parameters runs at most this many times in
    # a row; the next one is refused with a message to go on. Clicks are not limited. 0 turns it off.
    agent_repeat_action_limit: int = 3
    # A model that timed out or was overloaded is asked last for this many seconds, so the next steps
    # do not wait on it again (run 47314337259 waited 25 s on a timed-out model 8 times). 0 = never.
    agent_model_cooldown_s: int = 120
    # One model gets this long to answer a step; longer, the step goes to the next model and this one rests.
    # Run 47351806707: gemini-3.1-flash-lite neither answered nor failed and used up a step's time 3 times.
    agent_model_answer_timeout_s: float = 35
    # The whole chain gets this long per step (browser-use's llm_timeout, 75 s by default): room for a
    # model that timed out, a refusal and two more answers. A step that runs out is lost.
    agent_step_timeout_s: int = 110
    # The whole application. Run 47351806707 lost ~7 of its 17 minutes to busy models and stopped at the
    # last required field.
    agent_timeout_s: int = 1500
    # Actions the model may send in one step (browser-use's default is 5). A step re-reads the whole page
    # (12-16K tokens); run 47351806707 took 55 steps for 57 actions, one field per step.
    agent_max_actions_per_step: int = 8

    # IMAP settings for LinkedIn email verification code
    imap_server: str = "imap.gmail.com"
    imap_email: str = ""  # defaults to linkedin_email if empty
    imap_password: str = ""  # Gmail App Password

    # Fallback only if TCMB + backup FX API both fail (TRY per 1 USD / 1 EUR)
    try_usd_rate_fallback: float = 44.5959
    try_eur_rate_fallback: float = 52.1683

    # Rough net→gross for Turkey when forms ask brüt/gross (exact depends on tax bracket)
    salary_net_to_gross_multiplier: float = 1.47

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore", "env_ignore_empty": True}


settings = Settings()
