"""Site-specific apply adapters (LinkedIn, generic ATS form engine, browser-use agent)."""

from .agent_adapter import AgentAdapter
from .form_adapter import FormAdapter
from .linkedin_adapter import LinkedInAdapter

__all__ = [
    "AgentAdapter",
    "FormAdapter",
    "LinkedInAdapter",
]
