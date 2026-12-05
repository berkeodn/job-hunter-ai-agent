"""The tailored cover letter in the agent's task, and the letter kept out of the run's logs.

browser-use logs the whole task at INFO and fill_text_field logs what it typed; the runner's
stdout is the Actions log of a public repo. While the agent runs, the task line is replaced (it
holds the CV and the profile), and lines never quote the letter or name the per-job upload folder
(named from the job id). The owner's details are masked by the workflow (src/actions_log.py).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from ...untrusted_text import as_data
from ..base import JobContext

logger = logging.getLogger(__name__)

LETTER_WITHHELD = "[cover letter]"
FOLDER_WITHHELD = "<job folder>"
TASK_WITHHELD = "🎯 Task: [kept out of logs]"
# browser-use logs the whole task once ("🎯 Task: ..."): the CV, the profile and the letter.
_TASK_LINE = "🎯 Task:"
# Sentences shorter than this ("Dear Hiring Team,", "Best regards,") say nothing private.
_MIN_PIECE = 30
# Any run of this many words of the letter is withheld too, so a line cut mid-sentence (browser-use
# logs action text cut at 150 characters) still loses the letter.
_RUN_WORDS = 6
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|\n+")
# The agent may type a plain quote mark where the letter has a typographic one, or the other way round.
_QUOTE_MARKS = {**dict.fromkeys("'\u2018\u2019", "['\u2018\u2019]"), **dict.fromkeys('"\u201c\u201d', '["\u201c\u201d]')}

Rule = Callable[[str], str]


def letter_pdf(context: JobContext | None) -> str:
    """The letter PDF's absolute path when the runner made one and it exists, else ""."""
    raw = (context.cover_letter_path if context else "").strip()
    if not raw:
        return ""
    path = Path(raw).resolve()
    if not path.is_file():
        logger.warning("Agent: the cover letter PDF is missing; the agent gets no letter file")
        return ""
    return str(path)


def letter_file_paths(context: JobContext | None) -> list[str]:
    """Extra files the agent may upload: the letter PDF, when there is one."""
    pdf = letter_pdf(context)
    return [pdf] if pdf else []


def cover_letter_block(context: JobContext | None) -> str:
    """Task text for the cover letter; "" when the job has none (the task is then as before)."""
    text = (context.cover_letter_text if context else "").strip()
    pdf = letter_pdf(context)
    if not text and not pdf:
        return ""
    lines = ["", "COVER LETTER (written for this application):"]
    if text:
        lines += [
            "- A text box for a cover letter (Cover letter, Motivation letter, Anschreiben, Ön yazı): enter the "
            "whole letter inside <cover_letter> below, exactly as written.",
            "- \"Why do you want to join us / this role\" and similar questions: answer with the letter's points "
            "in 2-4 sentences, never the whole letter.",
        ]
    if pdf:
        lines += [
            f"- A file field for a cover letter: upload the file from: {pdf}",
            "- Never put the letter in the CV/resume field, nor the CV in the cover letter field.",
        ]
    if text:
        lines.append(as_data("cover_letter", text))
    return "\n".join(lines) + "\n"


def _flexible(piece: str) -> str:
    """`piece` as a regex that allows any whitespace between words and any kind of quote mark."""
    return r"\s+".join("".join(_QUOTE_MARKS.get(c, re.escape(c)) for c in word) for word in piece.split())


def _letter_pieces(text: str) -> list[str]:
    """The whole letter, its sentences of _MIN_PIECE+ characters and every run of _RUN_WORDS words, longest first."""
    sentences = {p.strip() for p in [text, *_SENTENCE_BREAK.split(text)] if len(p.strip()) >= _MIN_PIECE}
    words = text.split()
    runs = {" ".join(words[i:i + _RUN_WORDS]) for i in range(len(words) - _RUN_WORDS + 1)}
    return sorted(sentences | runs, key=lambda piece: (-len(piece), piece))


def _letter_pattern(text: str) -> re.Pattern[str] | None:
    """A lookahead that finds the longest piece of the letter starting at each position, so that
    overlapping pieces are all found (a plain match would skip the words a 6-word run overlaps)."""
    pieces = _letter_pieces(text)
    return re.compile("(?=(" + "|".join(_flexible(p) for p in pieces) + "))") if pieces else None


def _letter_spans(pattern: re.Pattern[str], message: str) -> list[tuple[int, int]]:
    """Where `message` quotes the letter; spans that overlap or only whitespace separates are merged."""
    spans: list[tuple[int, int]] = []
    for match in pattern.finditer(message):
        start, end = match.span(1)
        if spans and not message[spans[-1][1]:start].strip():
            spans[-1] = (spans[-1][0], max(spans[-1][1], end))
        else:
            spans.append((start, end))
    return spans


def _withhold_letter(pattern: re.Pattern[str], message: str) -> str:
    """`message` with each quoted stretch of the letter replaced by one LETTER_WITHHELD."""
    spans = _letter_spans(pattern, message)
    if not spans:
        return message
    # The text between spans, from the start of the message to its end, joined by the label.
    gaps = zip([0] + [end for _, end in spans], [start for start, _ in spans] + [len(message)])
    return LETTER_WITHHELD.join(message[start:end] for start, end in gaps)


def _replace_all(pattern: re.Pattern[str], label: str, message: str) -> str:
    return pattern.sub(label, message)


def _folder_pattern(files: list[str]) -> re.Pattern[str] | None:
    folders = {folder for f in files for folder in (Path(f).parent, Path(f).resolve().parent)
               if folder != Path(folder.anchor)}   # never "/" or "." itself: that would rewrite every path
    spellings = {s for folder in folders for s in (str(folder), folder.as_posix(), str(folder).replace("\\", "\\\\"))}
    ordered = sorted(spellings, key=len, reverse=True)
    return re.compile("|".join(re.escape(s) for s in ordered)) if ordered else None


class _Redactor(logging.Filter):
    """Rewrites a record whose message is the task, quotes the letter or names the job folder."""

    def __init__(self, rules: list[Rule]) -> None:
        super().__init__()
        self._rules = rules

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # an unformattable record would be printed raw by handleError: drop it
            return False
        redacted = message
        for rule in self._rules:
            redacted = rule(redacted)
        if redacted != message:
            # Changed in place: a filter that returns a new record is honoured only from Python 3.12.
            record.msg, record.args = redacted, None
        return True


def _withhold_task(message: str) -> str:
    return TASK_WITHHELD if _TASK_LINE in message else message


def _rules(context: JobContext | None, cv_path: str, default_cv_path: str) -> list[Rule]:
    text = (context.cover_letter_text if context else "").strip()
    letter_path = (context.cover_letter_path if context else "").strip()
    per_job_cv = bool(cv_path) and Path(cv_path).resolve() != Path(default_cv_path or "").resolve()
    files = [p for p in (letter_path, cv_path if per_job_cv else "") if p]
    letter, folder = _letter_pattern(text), _folder_pattern(files)
    letter_rules: list[Rule] = [partial(_withhold_letter, letter)] if letter else []
    folder_rules: list[Rule] = [partial(_replace_all, folder, FOLDER_WITHHELD)] if folder else []
    return [_withhold_task, *letter_rules, *folder_rules]


def _handlers() -> list[logging.Handler]:
    # browser-use logs through its own handler (propagate=False) or, when the runner configured
    # logging first, through the root logger's.
    owners = (logging.getLogger(), logging.getLogger("browser_use"))
    return list(dict.fromkeys(h for owner in owners for h in owner.handlers))


@contextmanager
def documents_kept_out_of_logs(context: JobContext | None, cv_path: str, default_cv_path: str) -> Iterator[None]:
    """While inside, log lines never show the agent's task, quote the letter or name the folder of a
    per-job CV or letter. A CV other than `default_cv_path` (the configured one) is a per-job file."""
    redactor, handlers = _Redactor(_rules(context, cv_path, default_cv_path)), _handlers()
    for handler in handlers:
        handler.addFilter(redactor)
    try:
        yield
    finally:
        for handler in handlers:
            handler.removeFilter(redactor)
