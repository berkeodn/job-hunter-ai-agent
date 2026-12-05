# Hard-requirement filters: foreign language, applicants abroad (2026-12-03)

Status: approved by the owner in chat on 2026-12-03 ("evet uygundur").

## Why

Jobs the owner cannot take still reach Telegram: postings that require a language other than
English (German, Dutch, French, ...), and postings that only accept people already living in, or
already allowed to work in, another country. The owner: "ingilizceden başka zorunlu bir dil
dayatıyorsa ilanı eleyelim, başvurmaya hiç gerek yok" and "Amerika dışından başvuru kabul etmeyen
ilanları da filtreleyelim".

## Today

- Gemini marks "must already be authorized to work there, no sponsorship, citizens only, security
  clearance" as `not_eligible` (score capped at 20, no Telegram message). `check_eligibility`
  backs this up for jobs that need a visa, with `_VISA_NEGATIVE` (US wording only).
- Remote jobs limited to other countries are dropped before scoring (`assess_location`, sources only).
- A required foreign language is not checked anywhere.

## Goals

1. A posting that requires a language other than English and Turkish is never scored or sent.
2. A posting that excludes applicants outside a given country (residents or citizens only, right to
   work there required, no sponsorship) is never scored or sent, unless it offers sponsorship.
3. Both checks are deterministic and run before any Gemini call; Gemini's eligibility rules gain the
   same two cases for wording the patterns miss.
4. Each filtered job keeps a reason (`rejection_reason`) and one log line.

## Non-goals / anti-goals

- Turkish is not a "foreign" language here: Turkish-required jobs stay.
- A language named as a plus ("German is a plus", "nice to have", "advantage", "preferred",
  "bonus", "not required") must not filter the job. False positives here cost real jobs.
- An onsite job abroad is not filtered for naming its office city ("based in our Berlin office"):
  that is relocation, which the owner wants when a visa is offered.

## Design

New module `src/matcher/requirements.py`:

- `required_language(text: str) -> str | None` — the language a posting requires, or None:
  - requirement wording in English: a level word (fluent, fluency, native, mother tongue,
    business-level, proficient, proficiency, excellent, very good, strong, C1, C2, B2) near a
    language name, or a language name followed by required/mandatory/must/a must/C1/C2 — in the
    same sentence and without plus wording (list above) in that sentence;
  - requirement wording in the language itself: German (Deutschkenntnisse, sehr gute / fließende /
    verhandlungssichere Deutsch(kenntnisse), Deutsch C1), Dutch (vloeiend Nederlands, Nederlands C1),
    French (français courant, maîtrise du français), and similar for Spanish, Italian, Portuguese,
    Polish, Swedish, Danish, Norwegian, Finnish where cheap;
  - a posting written in another language: when the description's stopwords are mostly one
    non-English, non-Turkish language (German, Dutch, French, Spanish, Italian, Portuguese, Polish,
    Swedish, Danish, Norwegian, Finnish), that language counts as required. Short descriptions
    (under ~60 words) are not judged this way.
- `excludes_applicants_abroad(text: str) -> str | None` — a short reason, or None:
  residents/citizens/nationals/persons only for a named country; must currently live / be located /
  be based in a named country at the time of applying; must have the right to work / a work permit
  / be authorized to work in a named country (the existing US-only wording generalised to UK, EU,
  Canada, Australia, Germany, Netherlands, Ireland, Switzerland, ...); unable to sponsor. Returns
  None when `support_offered(text)` is True (the posting offers sponsorship or relocation help) or
  when the named country is Türkiye / Turkey.
- `hard_requirement(title: str, description: str) -> str | None` — "requires German",
  "US residents only", ... or None; combines the two.

Wiring:

- `passes_prefilter` stays a bool; the score stage calls `hard_requirement` first. A hit sets
  `passed_prefilter = False` and `rejection_reason = "Filtered: <reason>"`, counts as `filtered`,
  and logs `"Filtered before scoring (<reason>): <title> @ <company>"` (public data only).
  `prepare_and_score`'s `passes` callback becomes `Callable[[str, str], str | None]` returning the
  filter reason (None = passes); `TaskOutcome` gets a `reason: str = ""` field.
- Gemini's `SCORE_PROMPT`: `not_eligible` also covers "requires working proficiency in a language
  other than English or Turkish" and "only accepts people already living in, or already allowed to
  work in, a country other than Turkey, with no sponsorship".
- Jobs already approved or applied are not touched.

## Testing

Positive and negative sentences for each pattern family, including: "Fluent German (C1) required",
"Deutschkenntnisse erforderlich", "German is a plus", "Dutch is nice to have", "based in our Berlin
office", "US residents only", "Must have the right to work in the UK", "Must have the right to work
in the UK; we offer visa sponsorship", "Remote within Turkey", a German-written posting, an English
posting with one German word, a short German line. Score stage: a filtered job gets the reason and
no scoring call; `prepare_and_score` passes the reason through.

## Left to the builder

Exact patterns and language/stopword lists, the "mostly" threshold, the reason wording.
