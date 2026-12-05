# Tailored CV and cover letter per application (2026-12-03)

Status: approved by the owner on 2026-12-03, with the letter always in English.

## Why

The owner wants a better chance of a positive reply. Today every application sends the same
2-page CV, and no application carries a cover letter: the browser agent writes none, and the form
engine only writes an 80-150 word answer when a form asks "why this company". Both documents must
read as written by the owner, not as AI output: the owner's words.

## Goals

1. Each approved job gets a CV tailored to it and a cover letter written for it.
2. Both read like the owner wrote them: the owner's own sentences, plain words, no AI tells.
3. No invented fact ever reaches an employer.
4. The owner sees both documents before they are sent (review mode), and can switch review off
   later with one setting (decided: "C" — review first, automatic once trusted).
5. An Apply press starts work at once instead of waiting for the half-hourly schedule; so does a
   Send press in review mode.

## Non-goals

- Documents for notify-only sources (We Work Remotely, Landing.jobs, Relocate.me, HN), where the
  owner applies by hand. A "make CV + letter" button for those is a possible later step.
- Documents in any language but English: CV and letter are always English (owner's decision).
- A paid model or service. Everything stays on the free tier.
- Redesigning the CV's look.

## Anti-goals (failure even if it "works")

- Any fact in a CV or letter that is not in the owner's CV (employer, title, date, number, tool).
- A letter with stock AI phrasing ("I am excited to apply", "passionate", "leverage", em dashes
  everywhere, three-adjective lists, generic praise of the company).
- A tailored CV whose bullets are all rewritten in one polished tone.
- A CV that looks different from the owner's current one.
- An application silently waiting on a review the owner never saw.
- Generated documents (they hold name, email and phone) in GitHub artifacts, commits or logs.

## Constraints

- Public repo with forks: generated files never leave the Windows machine except to the owner's
  Telegram chat and to the employer's form. Logs carry counts only.
- Applying runs in `apply.yml` on the self-hosted Windows runner, with GitHub secrets. The Telegram
  ingest runs as a Windows scheduled task every 2 minutes from the Desktop checkout
  (`C:/Users/Berke/Desktop/job_finder`), without the Gemini key.
- Gemini free tier: a few calls per application are fine (about 3).
- The current CV was made as HTML and printed to PDF by headless Chrome, in Spectral (SemiBold and
  Regular), 2 pages, about 670 words, 21 bullets. Sections in order: Summary, Professional
  Experience, Skills, Projects, Education, Certifications, Languages.
- Employer text is untrusted: use `src/untrusted_text.py` (prompt-injection work, same day):
  `strip_injection`, `as_data`, `DATA_RULE`.

## Approaches considered

1. **Chosen: the owner's text stays, the model only chooses.** The CV's content lives as structured
   data; per job the model picks and orders bullets, may change a few words in a bullet to use the
   posting's term for something the owner already did, and writes a new 2-3 sentence summary. Code
   checks every change and falls back to the original piece when a check fails. The letter is
   written by the model under a strict style guide, then edited by a second call, then checked by
   code. Reason: the most human CV is the owner's own sentences, chosen for the job.
2. Model rewrites the whole CV each time: more "tailored" on paper, but every bullet gets the same
   AI tone and facts can drift. Rejected: works against why the owner wants this.
3. Leave the CV alone, write only the letter: no risk, but no CV tailoring. Rejected by the owner.

## Design

### Flow

Review mode on (default):

1. Apply press → the ingest marks the job `approved` (as today), then starts `apply.yml`
   (see "Starting at once").
2. The apply run finds an `approved` job with no reviewed documents: it drafts the CV and letter,
   stores them, sends the review message (below), sets `apply_status = awaiting_review`, and does
   not apply.
3. Send press → the ingest sets `reviewed` and a fresh `approved_at`, then starts `apply.yml`.
   Cancel press → `cancelled`, answered "Cancelled.".
4. The apply run applies to `reviewed` jobs with the stored documents. Results reach Telegram as today.

Review mode off: an `approved` job is drafted and applied in the same run, and the documents are
sent to Telegram afterwards as a record of what went out.

Status rules, added to the existing ones:
- Apply pressed on `awaiting_review`: not drafted again; answered "Waiting for your review above.".
- Apply pressed on `cancelled`: a new press (drafted again).
- Send or Cancel pressed when the job is not `awaiting_review`: answered "Nothing to send." / no change.
- `reviewed` keeps the press-age rule (48 h) with `approved_at` set at the Send press.
- Notify-only sources never reach drafting (existing `auto_apply_blocker`).

### CV source: `private/cv.yaml`

Structured copy of the current CV, encrypted like the other private files (`cv.yaml.enc`, added to
`PRIVATE_FILES` in `src/private_files.py`). Shape: header (name, headline, contact items), summary,
experience (company, title, location, dates, bullets each with a stable `id` and `text`), skills
(groups of items), projects (name, text or bullets, link), education, certifications, languages.

Made once from `private/cv.pdf` by the builder on the owner's Mac: a script extracts the text and
writes `private/cv.yaml` directly (nothing printed to a terminal log, nothing uploaded), the builder
fixes the structure by hand, and the owner checks the file. `cv.pdf` stays: it is the fallback
whenever tailoring fails. The CV was written in Word and exported to PDF; if the .docx reaches the Mac, its
styles (fonts, sizes, margins) are the reference, otherwise they are measured from the PDF.

### Template and rendering

An HTML/CSS template in the repo, with Spectral bundled (SIL Open Font License), printed to A4 PDF
by Playwright's Chromium (already installed for the agent). Matching is done on the Mac: both PDFs
rendered to images locally and compared, never uploaded. Acceptance: `cv.yaml` rendered with no
tailoring looks like the current `cv.pdf` side by side, checked once by the owner. A tailored CV
must fit 2 pages: if it overflows, the lowest-ranked bullets are dropped until it fits (page count
read back from the PDF).

The letter uses the same header (name and contact line), then date, greeting, body, sign-off.

### Tailoring the CV (one model call)

Input: `cv.yaml` with bullet ids; the posting (title, company, location, description through
`strip_injection`, wrapped with `as_data`, plus `DATA_RULE`); the style rules.

Output (JSON): new summary; per experience, the ordered list of bullet ids to keep; bullet edits
`{id: new_text}`; skills order; projects order and selection. Companies, titles, dates, education,
certifications and languages are not in the output: the model cannot change them.

Code checks, each falling back to the original piece:
- Ids must exist; each experience keeps at least 2 bullets (all of them when it has fewer).
- An edited bullet must stay close to the original (similarity ratio at least 0.75, length within
  ±30%); otherwise the original bullet is kept.
- New-term check: any technology-like token in an edited bullet or the summary (capitalised words,
  tokens with digits or `+#./`) must already appear somewhere in `cv.yaml`; otherwise the edit (or
  the summary) is dropped.
- Banned-phrase check (shared with the letter) on the summary and edits.
- The call fails or returns bad JSON → the original `cv.pdf` is used, and the review message says so.

### Cover letter (two model calls, then code checks)

Call 1 writes; call 2 edits the draft against the rubric and the banned list and returns the final
text. Inputs: `cv.yaml`; the posting (stripped, wrapped, rule); the candidate situation from
`profile.yaml`; an optional voice sample `private/voice.txt` (something the owner wrote; used for
tone only, never quoted).

Rubric:
- 220-320 words, 3-4 short paragraphs, no lists.
- Opening: the role, and one specific reason tied to something in the posting (the product, the
  team, the problem).
- Middle: one or two concrete things the owner did, from `cv.yaml`; numbers only when they are in
  `cv.yaml`.
- Why this company: a detail from the posting, not general praise.
- Close: one sentence on availability. Visa or relocation only when the posting raises it.
- Greeting "Dear <Company> team," when no person is named; sign-off with the owner's name.
- Plain words, varied sentence length, contractions allowed, no em dashes, no stock openers.
- Language: always English, whatever the posting's language.

Code checks: banned phrases (case-insensitive list, for example: excited, thrilled, passionate,
leverage, spearheaded, delve, dynamic, fast-paced, synergy, cutting-edge, "I am confident",
testament, tapestry, embark, journey, "align with", resonate, "unique opportunity", "great fit",
the em dash); word count; every number must appear in `cv.yaml`; the company name appears; no
placeholder like `[Company]`. On failure, one more edit call listing the failures; still failing →
no letter, and the review message says so (the application goes without a letter).

Outputs: plain text (for text boxes) and a PDF.

### Models

A `writing_models` setting: an ordered list of the strongest models available on the free tier,
with the same fallback-on-busy handling the form engine uses (`form_fill/llm.py` `ask_json`).

### Review message (Telegram)

Telegram cannot put files and buttons in one message, so: the two PDFs as documents first, then one
text message "📝 Review before sending: <title> @ <company>" with a line of what changed ("summary
rewritten · 4 bullets reordered · 2 reworded · skills reordered · letter 268 words", or what fell
back) and buttons ✅ Send (`send:<job_id>`), ❌ Cancel (`cancel:<job_id>`) and 🔗 View Job. Callback data stays under Telegram's 64 bytes (job ids are
at most 56). File names are what the employer will see: `<First>_<Last>_CV.pdf` and
`<First>_<Last>_Cover_Letter.pdf` (no company name in them).

### Using the documents when applying

- Agent (`agent_adapter.py`): the tailored CV replaces `cv_path` (and `available_file_paths`); the
  letter PDF is added to `available_file_paths`. Task text: a cover-letter text box gets the letter
  text; a cover-letter file field gets the letter PDF; "why us" questions use the letter's points
  in a shorter form.
- Form engine (`form_fill`): CV uploads use the tailored PDF; a textarea labelled as a cover letter
  (cover letter, motivation, Anschreiben, ön yazı, …) gets the letter text deterministically; a file
  field labelled as a cover letter gets the letter PDF. The short "why" answer stays for other
  questions, with the letter as context.
- No documents (tailoring disabled or failed completely): today's behaviour, original `cv.pdf`.
- Existing pre-checks (notify-only source, salary needed, daily cap) run before drafting, so no
  model calls are spent on a job that would stop there anyway.
- A `reviewed` job that fails and is retried reuses its stored documents for 7 days; an Apply press
  on a `cancelled` job drafts new ones.
- Free quota used up while drafting: in review mode the review message says tailoring failed and
  offers Send with the original CV; with review off, the original CV goes without a letter.

### Storage

`tailored_docs_dir` (set in `apply.yml` like `DB_URL`):
`C:/Users/Berke/Desktop/job_finder/private/generated/<job id made path-safe>/` holding `cv.pdf`,
`cover_letter.pdf`, `cover_letter.txt` and `meta.json` (what changed, model, time). Outside the
runner workspace, so checkout cleaning does not delete it; under `private/`, which is gitignored
(verify). Folders older than 60 days are deleted at the start of each run.

### Starting at once

- The Windows ingest, after a drain that queued a job or took a Send press, runs
  `gh workflow run apply.yml -R berkeodn/job-hunter-ai-agent` (list arguments, no shell, timeout;
  `gh` is already logged in there for artifact downloads). Failure is logged and never stops the
  ingest; the half-hourly schedule stays as the fallback. `apply.yml`'s concurrency group already
  queues a run behind one in progress.
- The ingest runs from the Desktop checkout, which does not update itself. The scheduled task
  (it runs as the owner, with the owner's git and `gh` login) runs `git pull --ff-only` before the
  ingest, at most every 30 minutes (a timestamp file); failure is logged and the ingest still runs.
  The runner may run as another account or with another remote, so it does not pull.
- Old ingest code acks and drops every callback that is not `apply:`, so a Send press reaching it
  would be lost. Guard: the new ingest writes `ingest_features.json` next to `jobs.db`
  (`{"review_buttons": true, "commit": "<sha>"}`). The runner sends review messages only when that
  file says so; otherwise it leaves the job `approved`, sends one alert "update the Desktop
  checkout (git pull) to review CVs", and does not draft.
- Rollout: one manual `git pull` on the Desktop checkout (it also brings the re-press fix); the
  scheduled task keeps it current after that.

### Settings (config.py)

`tailored_docs_enabled` (True), `tailored_docs_review` (True), `tailored_docs_dir`,
`writing_models`, `trigger_apply_on_press` (True), `apply_workflow_repo`
("berkeodn/job-hunter-ai-agent").

## Testing

No real model calls in tests (fake the `ask_json` layer).
- CV checks: similarity and length limits, new-term check, banned phrases, minimum bullets, each
  fallback, total fallback to `cv.pdf`.
- Letter checks: each rubric check, one retry then no letter.
- Rendering: a fake `cv.yaml` renders to a 1-2 page PDF with every section heading; overflow drops
  bullets until 2 pages.
- Flow: ingest Send/Cancel/Apply on each status; runner drafts in review mode and does not apply;
  applies `reviewed` jobs with stored files; review off drafts and applies in one run.
- Trigger: `gh` called with list arguments after a queueing drain, not after an empty one; failure
  logged, ingest result unchanged.
- Adapters: tailored paths reach the agent and the form engine; the letter goes to labelled fields.

Manual acceptance: the untailored render next to the current CV; the owner reads the first three
reviewed applications.

## Left to the builder

Exact banned list and thresholds within the ranges above, prompt wording, the default
`writing_models`, template CSS details, Telegram wording, the path-safe job id scheme.
