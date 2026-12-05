"""Private values go only into a field meant for them.

In run 47314337259 (2026-12-04) the agent typed the district, address and postal code placeholders
into a Nationality box after the page's indices moved. Each private placeholder has words its field's
label, name, id, placeholder, autocomplete or accessible name carries. A form action that would type one
into a field showing none of them, and showing what the field is for instead (Nationality, City, a
phone field, ...), is refused with a message naming the field. A field that says nothing useful about
itself (name="answers[3]", a label not linked to it) is let through: many forms look like that.
"""

from __future__ import annotations

import json
import re
from typing import Any

PREFIX = "private_"
_PLACEHOLDER = re.compile(r"<secret>(" + PREFIX + r"[a-z_]+)</secret>")
_MAX_SHOWN = 60

# Private value kind -> words one of its fields shows (lower case, matched as substrings).
FIELD_WORDS: dict[str, tuple[str, ...]] = {
    "address_line": ("address", "adres", "street", "sokak", "cadde", "mahalle", "addr", "line 1", "line1"),
    "district": ("district", "ilçe", "ilce", "county", "borough", "region", "locality", "semt", "town",
                 "address", "adres", "addr", "line 2", "line2"),
    "postal_code": ("postal", "postcode", "post code", "zip", "posta", "pin code"),
    "date_of_birth": ("birth", "doğum", "dogum", "dob", "bday"),
    "phone": ("phone", "telefon", "mobile", "cep", "gsm", "tel"),
    "linkedin_password": ("password", "şifre", "sifre", "parola"),
}
# Fields that are clearly for something else (besides the other private kinds' fields).
OTHER_FIELD_WORDS = (
    "nationality", "uyruk", "citizenship", "country", "ülke", "city", "şehir", "sehir", "first name",
    "last name", "full name", "surname", "email", "e-posta", "salary", "maaş", "maas", "company", "employer",
    "school", "university", "üniversite", "linkedin", "website", "portfolio", "url", "job title", "position",
    "experience", "gender", "cinsiyet", "language", "notice", "summary", "cover", "message", "comment",
    "reason", "why", "visa", "sponsor", "referral", "referred", "hear about", "search",
)
# Words that settle what a field is for even next to an address word ("Email address", "E-posta" holds
# "posta"). Never a part of an address: "Full address (street, city, country)" is an address field, so
# city and country are not here. They decide only for the address kinds.
DECISIVE_WORDS = ("email", "e-posta", "nationality", "uyruk", "citizenship", "website", "url", "linkedin")
_ADDRESS_KINDS = frozenset({"address_line", "district", "postal_code"})
# Words this short are matched as whole words ("tel" is in "hotel").
_SHORT_WORD = 4
# Field text read from these element attributes, besides the accessible name.
_ATTRIBUTES = ("name", "id", "placeholder", "aria-label", "autocomplete", "title", "type", "data-testid")
# Where a form action names its field when it has no index.
_TARGET_PARAMS = ("label", "label_substring", "selector", "name")


def secret_kind(placeholder: str) -> str | None:
    """'private_date_of_birth_iso' -> 'date_of_birth'; None for a name with no field words."""
    name = placeholder.removeprefix(PREFIX)
    if name.startswith("phone"):
        return "phone"
    return next((kind for kind in FIELD_WORDS if name == kind or name.startswith(kind + "_")), None)


def placeholders_in(params: dict[str, Any]) -> list[str]:
    """The private placeholder names an action's parameters type."""
    return _PLACEHOLDER.findall(json.dumps(params, ensure_ascii=False))


def node_text(node: Any) -> str:
    """What an element says about itself: its attributes and accessible name (browser-use's DOM node)."""
    if node is None:
        return ""
    attributes = getattr(node, "attributes", None) or {}
    parts = [str(attributes.get(a, "")) for a in _ATTRIBUTES]
    ax_node = getattr(node, "ax_node", None)
    parts.append(str(getattr(ax_node, "name", "") or ""))
    return " ".join(p for p in parts if p).strip()


def params_target_text(params: dict[str, Any]) -> str:
    """The field an action names by label or selector, when it has no index."""
    return " ".join(str(params.get(p, "")) for p in _TARGET_PARAMS if params.get(p)).strip()


def _normalized(text: str) -> str:
    return re.sub(r"[_\-\[\]]+", " ", text.lower())


def _first(text: str, words: tuple[str, ...] | list[str]) -> str | None:
    """The first of `words` in `text` (both normalized; short words as whole words), or None."""
    for word in words:
        w = _normalized(word)
        hit = (re.search(rf"\b{re.escape(w)}\b", text) is not None) if len(w) <= _SHORT_WORD else w in text
        if hit:
            return word
    return None


def _meant_for_other(text: str, kind: str) -> str | None:
    """A word showing the field is for something other than `kind`, or None."""
    decisive = _first(text, DECISIVE_WORDS) if kind in _ADDRESS_KINDS else None
    if decisive or _first(text, FIELD_WORDS[kind]):
        return decisive
    others = [w for k, words in FIELD_WORDS.items() if k != kind for w in words] + list(OTHER_FIELD_WORDS)
    return _first(text, others)


def mismatch(placeholders: list[str], field_text: str) -> str | None:
    """Why typing these placeholders into a field showing `field_text` is refused, or None."""
    text = _normalized(field_text)
    for placeholder in placeholders:
        kind = secret_kind(placeholder)
        if kind is not None and _meant_for_other(text, kind):
            shown = " ".join(field_text.split())[:_MAX_SHOWN]
            return (f"Not typed: this field ('{shown}') is not a {kind.replace('_', ' ')} field. "
                    f"<secret>{placeholder}</secret> goes only into its own field: take the index next to "
                    "that field's label in the current element list.")
    return None
