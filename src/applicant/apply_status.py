"""Apply statuses the runner and the Desktop ingest both use. No imports: the ingest runs from an old venv."""

APPROVED = "approved"
AWAITING_REVIEW = "awaiting_review"
REVIEWED = "reviewed"
# What the runner applies to: Apply pressed, or Send pressed on reviewed documents.
PENDING_STATUSES = (APPROVED, REVIEWED)
