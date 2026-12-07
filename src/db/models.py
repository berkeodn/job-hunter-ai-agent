from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(256))
    company: Mapped[str] = mapped_column(String(256))
    location: Mapped[str] = mapped_column(String(256), default="")
    url: Mapped[str] = mapped_column(String(512))
    description: Mapped[str] = mapped_column(Text, default="")
    posted_time: Mapped[str] = mapped_column(String(128), default="")
    work_type: Mapped[str] = mapped_column(String(64), default="")

    # Pre-filter
    passed_prefilter: Mapped[bool] = mapped_column(Boolean, default=False)

    # AI scoring
    match_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    match_reasons: Mapped[str | None] = mapped_column(Text, nullable=True)
    missing_skills: Mapped[str | None] = mapped_column(Text, nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Notification
    notified: Mapped[bool] = mapped_column(Boolean, default=False)

    # Where the posting came from (linkedin, himalayas, greenhouse, ...) and where to apply
    source: Mapped[str] = mapped_column(String(32), default="linkedin")
    apply_url: Mapped[str] = mapped_column(String(512), default="")
    # AI verdict on whether the owner can take the job: turkey | remote_ok | relocation_visa |
    # relocation_unclear | not_eligible, checked against the posting (remote_unclear: remote, Türkiye
    # not stated) ("" / NULL = not scored with eligibility)
    eligibility: Mapped[str | None] = mapped_column(String(32), nullable=True)

    # Auto-apply
    apply_status: Mapped[str] = mapped_column(String(32), default="not_applied")
    applied_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # When Apply was pressed in Telegram (UTC). Old presses expire: see approval_max_age_hours.
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # When the AI scorer gave match_score (UTC): a country's matches of the last 24 hours count
    # against matches_per_country_day.
    scored_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # When the match went to Telegram (caps on matches without a visa word count from it).
    notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )

    def __repr__(self) -> str:
        return f"<Job {self.title} @ {self.company} (score={self.match_score})>"
