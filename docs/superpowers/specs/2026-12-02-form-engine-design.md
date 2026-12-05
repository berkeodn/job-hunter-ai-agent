# Generic form engine for ATS applications (2026-12-02)

## Why

Applications through the browser-use agent failed too often on the free Gemini models: the
agent sends the whole page each step (15-25K tokens), runs 20-40 steps per form, and a small
model loses track. Paid models are out (personal project, free tier only).

## Goals

- Apply to Greenhouse, Lever, Ashby and Workable forms with one model call per form.
- No per-site filling code: one engine, plus a few lines of URL rules per ATS.
- Keep the agent for everything else, and as the fallback when the engine cannot finish.
- Never apply twice to the same job.
- Keep address, postal code, district and date of birth out of model prompts.

Non-goals: multi-page flows (Workday, iCIMS, SuccessFactors), login walls, solving captchas,
tailored CVs (later).

## Approaches considered

1. **Official ATS apply APIs** (Greenhouse Job Board API POST, Lever postings apply, Ashby
   applicationForm.submit): need the employer's API key. Not possible.
2. **Per-ATS adapters with hand-written selectors** (what `greenhouse_adapter.py` /
   `lever_adapter.py` did): breaks on custom questions, which every company adds.
3. **Generic engine (chosen)**: read the form's controls in the page, answer them all in one
   JSON call, fill with Playwright. Custom questions are just more fields.

## Design

- `form_fill/ats.py`: host → ATS, and the form page URL (Lever `/apply`, Ashby `/application`,
  Workable `/apply/`, Greenhouse embed from `greenhouse:<board>:<id>` job ids).
- `form_fill/fields.py`: in-page JS reads every control (page or iframe), tags it with
  `data-jf-key`, groups radios / checkboxes / aria-pressed toggle buttons, skips hidden validation
  twins and captcha fields. Rows are validated in Python (untrusted page data). Option lists over
  60 entries become "type to search" fields.
- `form_fill/answers.py`: identity fields come from the profile; the rest go to the model with
  the job posting, wrapped in XML tags as data. Private facts are tokens (`{{postal_code}}`)
  replaced after the answer. Each answer is checked against its field.
- `form_fill/llm.py`: the apply-agent model chain (Flash-Lite first), sharing the agent's
  per-model limiters; a daily-quota 429 retires a model for every user of the limiter.
- `form_fill/browser.py`: fill, upload the CV only to the resume field, submit, read the outcome.
- Outcomes: confirmation text or a new thank-you path in the URL → applied; visible captcha
  challenge → captcha; the form still present with errors that were not there before the click →
  `fallback:` (agent). Anything else once submit was clicked, an exception included, is
  `unconfirmed` (own status, no Retry button), never a fallback.
- Only the `<form>` holding most controls is read and submitted (not newsletter or search forms).
- Choice options are numbered after unlabelled members are dropped, so the option index the model
  picks is the box that gets ticked.
- `FORM_FILL_DRY_RUN` / `apply.yml` `dry_run`: fill without submitting, for the first runs.

## Checked

- Local real-browser tests against a fixture form (iframe embed, custom combobox, hidden file
  input, checkbox groups, consent box).
- Read-only field extraction on live Greenhouse (Datadog), Lever (Palantir) and Ashby (Supabase,
  n8n) forms. Filling and submitting live forms is left to the owner's dry run.

## Left open

- Greenhouse phone fields with a country picker get `+90 …`; a picker-specific format may be
  needed if a site rejects it.
- Multi-page ATS stay with the agent.
