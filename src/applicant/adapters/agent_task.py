"""The apply agent's task text: what to do, the applicant's details, and how to fill fields.

Kept short on purpose (2026-12-04). The task goes to the model on every step (a step was 12-22K prompt
tokens), and the old 22K-character text said most rules two or three times and contradicted itself
("re-select every pre-filled dropdown" next to "do not re-fill"; "never use find_elements" next to
"take a selector from find_elements"). Each rule is said once here, without shouting.

The agent's final message carries the codes agent_adapter parses: APPLICATION_SUBMITTED, JOB_CLOSED:,
LOGIN_REQUIRED:, CAPTCHA_BLOCKED, SUBMITTED_UNCONFIRMED: (agent_outcome.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ...date_of_birth import age_on
from ..base import ApplicantProfile
from .agent_secrets import (
    PHONE_FIELDS_BLOCK,
    SECRETS_NOTE,
    UNTRUSTED_PAGES_BLOCK,
    date_of_birth_line,
    phone_line,
    private_value,
)

# The salary range's maximum, above the expectation (two-box salary fields).
_RANGE_TOP = 1.05

WORK_ORDER = """
ORDER OF WORK:
1. On the job page, look at what is visible first. If a banner clearly says the job is closed or filled ('No longer accepting applications', 'no longer available', 'position has been filled', 'Bu ilan artık aktif değil', 'Başvuru kabul edilmiyor') or that the applicant already applied ('Applied 3 days ago', 'Başvurdunuz'), call done(text='JOB_CLOSED: <what it says>', success=False). JOB_CLOSED is only for this first look, before you fill anything. A normal page with an Apply button is open.
2. Open the application: Easy Apply, or the Apply link to the employer's site.
3. Fill the form from top to bottom with the details below.
4. Submit. If Submit stays disabled or errors appear, read every error: each names its own field (often an empty required box, such as the second salary box). Fix those fields, then submit again.
5. As soon as a confirmation appears ('Thank you', 'Application submitted', 'has been received'), call done(text='APPLICATION_SUBMITTED', success=True).
6. No confirmation after Submit (a blank or unclear page): wait 5 seconds and look again. Never open an address you typed yourself to check: it can show an error page that says nothing about your application. Still no confirmation: done(text='SUBMITTED_UNCONFIRMED: <what you see>', success=False).

WHEN TO STOP (done with success=False):
- A CAPTCHA or Cloudflare check ('Verify you are human', 'Just a moment...'): click its checkbox once and wait 5 seconds, twice at most. Still blocked, or an image/text puzzle: done(text='CAPTCHA_BLOCKED: <what you see>').
- The site wants an account (sign up, log in, 'Sign in with LinkedIn') instead of a form: done(text='LOGIN_REQUIRED: <site>'). Never create one; log in only on LinkedIn.
- LinkedIn asks for an email verification code: call get_linkedin_verification_code and type the code.
"""

FIELD_RULES = """
HOW TO FILL FIELDS:
- Fill every field you can see in one step: one action per field, top to bottom (text boxes, lists, Yes/No answers). An index stays valid within a step. End the step early only after a click that opens a page, reveals new fields or submits. Before typing, check that the label next to the element is the field you mean.
- Text box: input(index=..., text=..., clear=True), or fill_text_field(label=..., value=...).
- List or dropdown with an index (gender, ethnicity, country, nationality, notice period, ...): pick_from_list(index=<the box's index>, option=<the answer as the list words it>). It opens the list, types to filter when needed and clicks the row; if it answers with the rows it saw, call it again with one of them.
- Otherwise (no index, or pick_from_list failed twice): click the list to see the options, or type a short part of the value (e.g. 'turk') to filter; wait 2 seconds, then pick the matching row with click(index=...) or force_click_element(text=<the row's exact text>). Some boxes hide what you type while the list still filters: that worked. If no list appears after typing, the typed text is the answer.
- Native select: native_select(label=..., value=...).
- Radio buttons and checkboxes: click(index=...) when the option has an index; otherwise force_click_element(text=<the option as shown>, question=<its question as shown>). Consent lines: force_click_element(text=<the line>), never click(index=...): the index is often its link, which opens a new tab.
- Use the text the screen shows, in its language ('Evet', not 'Yes', when the form shows Evet).
- A field that depends on another (city after country) shows options only once its parent is chosen. If a child shows none, choose the parent again.
- Never scroll inside an open list to look for an option: it scrolls the whole page. Type to filter.
- A field gets at most 4 actions, the same action at most twice. Then skip it and go on; name skipped required fields in done.
- Once a field shows its value, go to the next one. Do not go back to check filled fields.
- Hidden inputs and sliders: set_form_value(selector=..., value=...).
- See options in the screenshot. Do not use search_page, find_elements or extract: they read hidden page data.
- A modal in the way ('Save this application?'): dismiss it and go on.
"""


@dataclass(frozen=True)
class TaskInputs:
    url: str
    is_linkedin: bool
    login_instructions: str
    salary: str
    cover_letter: str


def _line(label: str, value: object) -> str:
    """'- label: value', or nothing when the profile has no value."""
    text = str(value if value is not None else "").strip()
    return f"- {label}: {text}\n" if text else ""


def applicant_block(profile: ApplicantProfile) -> str:
    """The applicant's details as data, without instructions in between."""
    return "".join([
        "\nAPPLICANT (type these values; do not invent others):\n",
        _line("Full name", profile.full_name),
        _line("First name", profile.first_name),
        _line("Last name", profile.last_name),
        f"- Email: {profile.email} (type it exactly; never asterisks or 'redacted'. A box pre-filled with a "
        "sample address such as example.com must be cleared first.)\n" if profile.email else "",
        phone_line(profile),
        _line("LinkedIn profile", profile.linkedin_url),
        _line("Location", profile.location),
        _line("City / Şehir", profile.city),
        f"- District / İlçe: {private_value(profile, 'district')}\n",
        f"- Address / Adres: {private_value(profile, 'address_line')} (all of it in Address Line 1; leave "
        "Address Line 2 empty)\n",
        f"- Postal code / Posta kodu: {private_value(profile, 'postal_code')}\n",
        _line("Nationality", profile.nationality),
        _line("Gender", profile.gender),
        date_of_birth_line(profile),
        _line("Unspent criminal convictions", profile.criminal_convictions),
        _line("Needs reasonable adjustments in the hiring process", profile.reasonable_adjustments),
        _line("Military status", profile.military_status),
        _line("Education", profile.education),
        _line("University", profile.university),
        _line("Years of experience", profile.experience_years),
        _line("English (pick the closest option, e.g. C1 = Advanced)", profile.english_proficiency),
        _line("Work authorization", profile.work_authorization),
        "- Visa: authorized to work in Turkey without sponsorship; any other country needs visa sponsorship.\n",
        _line("Notice period", profile.notice_period),
        _line("Willing to relocate", profile.willing_to_relocate),
        _line("Work mode preference", profile.work_mode_preference),
        _line("How did you hear about us", profile.hear_about_us),
        f"- CV file to upload (upload_file with the file box's index): {Path(profile.cv_path).resolve()}\n",
        SECRETS_NOTE,
    ])


def diversity_block(profile: ApplicantProfile, today: date | None = None) -> str:
    """Equal-opportunity monitoring answers the owner gave; the age, never the birth date."""
    age = age_on(profile.date_of_birth, today or date.today())
    return "".join([
        "\nDIVERSITY / EQUAL OPPORTUNITIES QUESTIONS (monitoring only):\n",
        _line("Gender identity same as the sex assigned at birth", profile.gender_same_as_birth),
        _line("Sexual orientation", profile.sexual_orientation),
        _line("Disability or long-term health condition", profile.disability),
        _line("Ethnic origin", profile.ethnicity),
        _line("Hispanic or Latino (US forms ask it apart from race)", profile.hispanic_or_latino),
        _line("Religion or belief", profile.religion),
        _line("Age (pick the range that contains it)", age),
        "- Any other such question, or one not answered above: 'Prefer not to say' or its closest option. "
        "Nationality not in the list: 'Other'.\n",
    ])


def salary_block(expectation: str, rates_hint: str, tl_net: float | None) -> str:
    """The expected salary, its other currencies when known, and the two-box rule."""
    if not str(expectation or "").strip():
        return ""
    unit = (" (NET per month in TRY)" if tl_net is not None
            else " (use it as given; convert currency or period only if the form asks for another)")
    lines = [f"\nSALARY: {expectation}{unit}."]
    if rates_hint:
        lines += [rates_hint,
                  "- A field in TRY: net or take-home -> the NET line; gross, brüt or before tax -> the APPROX GROSS "
                  "line. USD or EUR: the matching line, monthly or yearly as the label says."]
    if tl_net is not None:
        lines.append(f"- Two boxes (Min and Max): fill both, minimum={round(tl_net)}, "
                     f"maximum={round(tl_net * _RANGE_TOP)} (TRY per month; convert if the form asks otherwise).")
    else:
        lines.append("- Two boxes (Min and Max): fill both from the figure above; an empty Max keeps Submit disabled.")
    return "\n".join(lines) + "\n"


def _answers(profile: ApplicantProfile) -> str:
    skills = ", ".join(profile.skills)
    return "".join([
        "\nOTHER QUESTIONS: answer briefly and truthfully from this summary; never invent experience.\n",
        "Silence in the summary is not a no: asked about their own games, products or hobbies, write one "
        "line on their interest and related work, without claiming to have used or played it.\n",
        f"{profile.summary}\n",
        f"Skills: {skills}\n" if skills else "",
    ])


def linkedin_typeahead_strings(profile: ApplicantProfile) -> tuple[str | None, str | None]:
    """(what to type, the suggestion row to pick) for LinkedIn's Location typeahead."""
    loc = (profile.location or "").strip()
    city = (profile.city or "").strip()
    if not loc and not city:
        return None, None
    pick = loc or f"{city}, Türkiye"
    prefix = (loc.split(",")[0] if loc else city).strip()
    if len(prefix) < 2:
        prefix = (city or loc)[:24]
    if len(prefix) < 2:
        return None, None
    return prefix[:24], pick


def linkedin_block(profile: ApplicantProfile) -> str:
    """LinkedIn Easy Apply's typeahead fields: typing alone never passes their validation."""
    search, pick = linkedin_typeahead_strings(profile)
    example = (f" For Location (city): fill_linkedin_typeahead(label_substring='Location (city)', "
               f"search_text={search!r}, option_match_text={pick!r})." if search and pick else "")
    return (
        "\nLINKEDIN EASY APPLY: Location, School and Company are typeaheads. Use fill_linkedin_typeahead("
        f"label_substring, search_text, option_match_text): it types, waits and picks the row.{example} "
        "If it fails: type a short part once, wait 2 seconds, then click(index=...) on the suggestion row. "
        "LinkedIn's rows say 'Türkiye', not 'Turkey'. Do not press ArrowDown/Enter yourself.\n"
    )


def build_task(profile: ApplicantProfile, inputs: TaskInputs) -> str:
    """The whole task for one application."""
    goal = ("" if inputs.is_linkedin else f"Go to {inputs.url} and apply to the job there.\n")
    return "".join([
        inputs.login_instructions,
        goal,
        WORK_ORDER,
        applicant_block(profile),
        diversity_block(profile),
        inputs.salary,
        inputs.cover_letter,
        _answers(profile),
        FIELD_RULES,
        PHONE_FIELDS_BLOCK,
        linkedin_block(profile) if inputs.is_linkedin else "",
        "\n",
        UNTRUSTED_PAGES_BLOCK,
    ])
