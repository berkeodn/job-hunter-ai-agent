"""`sources:` section of profile.yaml, validated."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

# The roles searched for, at any level: AI Engineer and Data Engineer, and since 2026-12-03 data
# analytics and BI (Data Analyst, Analytics Engineer, BI / Business Intelligence developer, engineer
# or analyst). A qualifier may come before ("Senior", "Applied AI", "GenAI", "AI/ML", "Big Data",
# "Power BI"); ML / LLM / MLOps engineers, "AI <something> Engineer", AI developers, data scientists
# and "Data Platform Engineer" do not match. Checked on every source's titles, LinkedIn's included,
# and on jobs left unscored by earlier runs.
DEFAULT_TITLE_PATTERNS: tuple[str, ...] = (
    r"(?<!\w)(?:gen-?)?(?:ai|a\.i\.|ki)(?:\s*(?:/|&|and)?\s*ml)?[\s-]+engineer(?!\w)",
    r"(?<!\w)data[\s-]+engineer(?!\w)",
    r"(?<!\w)veri\s+mühendis",
    r"(?<!\w)yapay\s+zek[aâ]\s+mühendis",
    r"(?<!\w)data[\s-]+analyst(?!\w)",
    r"(?<!\w)(?:data[\s-]+)?analytics[\s-]+(?:engineer|developer)(?!\w)",
    r"(?<!\w)(?:bi|business[\s-]+intelligence)[\s-]+(?:developer|engineer|analyst)(?!\w)",
    r"(?<!\w)veri\s+analist",
    r"(?<!\w)[iİ]ş\s+zekas[ıi]",
)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class HimalayasConfig(_Frozen):
    enabled: bool = True
    queries: tuple[str, ...] = ("data engineer", "ai engineer")
    # Himalayas returns jobs open to this country plus jobs with no country limit.
    country: str = "Turkey"
    # Search pages (up to 20 jobs each) per query, newest first; stops at the first empty page.
    max_pages: int = Field(default=5, ge=1, le=20)


class RemotiveConfig(_Frozen):
    enabled: bool = True
    queries: tuple[str, ...] = ("data engineer", "ai engineer")


class ArbeitnowConfig(_Frozen):
    enabled: bool = True
    pages: int = Field(default=10, ge=1, le=20)


class WeWorkRemotelyConfig(_Frozen):
    enabled: bool = True
    # RSS feeds, one per category: https://weworkremotely.com/categories/<category>.rss
    categories: tuple[str, ...] = (
        "remote-back-end-programming-jobs", "remote-full-stack-programming-jobs",
        "remote-devops-sysadmin-jobs", "all-other-remote-jobs",
    )


class JobicyConfig(_Frozen):
    enabled: bool = True
    tags: tuple[str, ...] = ("data engineer", "ai engineer")
    # Tag searches return mostly US-only jobs: also list these industries in the regions that can
    # hire from Türkiye ("anywhere" = worldwide), all in one search. Slugs: jobicy.com/api/jobs?get=locations
    geos: tuple[str, ...] = ("anywhere", "emea", "europe", "uk", "turkiye")
    industries: tuple[str, ...] = ("data-science", "engineering")
    count: int = Field(default=100, ge=1, le=100)
    # Pages per search (nextCursor); the feed only holds the last 7 days.
    max_pages: int = Field(default=3, ge=1, le=10)


class LandingJobsConfig(_Frozen):
    enabled: bool = True
    # 50 open jobs a page, newest change first.
    pages: int = Field(default=4, ge=1, le=10)


class RelocateMeConfig(_Frozen):
    enabled: bool = True
    # Job pages opened per run: only those whose URL slug reads like a wanted title.
    max_job_pages: int = Field(default=30, ge=1, le=100)
    # Pause between job pages, to stay polite to a small site.
    request_delay_seconds: float = Field(default=1.0, ge=0, le=10)


class WorkingNomadsConfig(_Frozen):
    # One title search per query (workingnomads.com/jobsapi/_search, newest 100 each); the latest
    # jobs list (api/exposed_jobs/) if the search fails.
    enabled: bool = True
    queries: tuple[str, ...] = ("data engineer", "ai engineer")


class JobspressoConfig(_Frozen):
    enabled: bool = True
    # One RSS search per query (jobspresso.co/?feed=job_feed&search_keywords=...).
    queries: tuple[str, ...] = ("data engineer", "ai engineer")


class RemoteOkConfig(_Frozen):
    # The latest ~100 remote jobs, one request (remoteok.com/api). Its terms ask for a link back
    # to the job on Remote OK: the Telegram card links there.
    enabled: bool = True


class JobSpySearch(_Frozen):
    # Indeed searches the posting text: '"data engineer" "visa sponsorship"'.
    term: str
    # Indeed site: uk, germany, netherlands, ireland, united arab emirates, qatar, türkiye, ...
    country: str = ""
    # A city or country inside that site ("London"); Bayt: "UAE", "Qatar", "Dubai, UAE".
    location: str = ""
    remote: bool = False


class JobSpyConfig(_Frozen):
    # Indeed / Bayt through the JobSpy library (github.com/speedyapply/JobSpy, MIT).
    enabled: bool = True
    searches: tuple[JobSpySearch, ...] = ()
    results_wanted: int = Field(default=30, ge=1, le=200)
    hours_old: int = Field(default=72, ge=1, le=720)


class HackerNewsConfig(_Frozen):
    enabled: bool = True


class AtsConfig(_Frozen):
    enabled: bool = True
    greenhouse: tuple[str, ...] = ()
    lever: tuple[str, ...] = ()
    ashby: tuple[str, ...] = ()


class SourcesConfig(_Frozen):
    max_posting_age_days: int = Field(default=14, ge=0)
    max_new_per_source: int = Field(default=40, ge=1)
    title_patterns: tuple[str, ...] = DEFAULT_TITLE_PATTERNS
    # Whole words/phrases in the title only, on top of profile deal_breakers. "staff engineer" and
    # friends, not "staff": "Member of Technical Staff" is a regular engineering title.
    title_deal_breakers: tuple[str, ...] = (
        "staff engineer", "staff data", "staff ml", "staff ai", "staff machine learning", "staff software",
        "staff research", "principal", "director", "head of", "vp", "intern", "internship", "werkstudent",
        "working student", "junior", "manager", "ai trainer",
        # Gig and off-target roles the "role, then AI" pattern lets in ("iOS Engineer - AI Model Evaluator").
        "evaluator", "annotator", "tutor", "ios", "android", "customer success", "sales engineer",
    )
    himalayas: HimalayasConfig = HimalayasConfig()
    remotive: RemotiveConfig = RemotiveConfig()
    arbeitnow: ArbeitnowConfig = ArbeitnowConfig()
    weworkremotely: WeWorkRemotelyConfig = WeWorkRemotelyConfig()
    jobicy: JobicyConfig = JobicyConfig()
    landingjobs: LandingJobsConfig = LandingJobsConfig()
    relocateme: RelocateMeConfig = RelocateMeConfig()
    hn: HackerNewsConfig = HackerNewsConfig()
    ats: AtsConfig = AtsConfig()
    remoteok: RemoteOkConfig = RemoteOkConfig()
    workingnomads: WorkingNomadsConfig = WorkingNomadsConfig()
    jobspresso: JobspressoConfig = JobspressoConfig()
    indeed: JobSpyConfig = JobSpyConfig()
    bayt: JobSpyConfig = JobSpyConfig()


def load_sources_config(raw: dict | None) -> SourcesConfig:
    """Build the config from the YAML mapping; missing keys fall back to defaults."""
    return SourcesConfig.model_validate(raw or {})
