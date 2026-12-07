import json
import logging
from pathlib import Path

import httpx

from config import settings
from src.notifier.links import job_link

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"
TELEGRAM_DOCUMENT_API = "https://api.telegram.org/bot{token}/sendDocument"

_MD2_SPECIAL = r"\_*[]()~`>#+-=|{}.!"

_ELIGIBILITY_BADGES = {
    "turkey": "🇹🇷 Türkiye",
    "remote_ok": "🌍 Remote OK from Türkiye",
    "remote_unclear": "❔ Remote, Türkiye not stated",
    "relocation_visa": "✈️ Relocation + visa",
    "relocation_unclear": "❔ Abroad, visa not mentioned",
    "not_eligible": "⛔ Not eligible",
}


def eligibility_badge(eligibility: str | None) -> str:
    """Short label for the AI's eligibility verdict ("" when unknown)."""
    return _ELIGIBILITY_BADGES.get((eligibility or "").strip(), "")


def _escape_md(text: str) -> str:
    """Escape ALL Telegram MarkdownV2 special chars."""
    for ch in _MD2_SPECIAL:
        text = text.replace(ch, f"\\{ch}")
    return text


def _format_message(
    title: str,
    company: str,
    location: str,
    url: str,
    score: int,
    reasons: list[str],
    missing_skills: list[str],
    posted_time: str = "",
    work_type: str = "",
    badge: str = "",
    source: str = "",
) -> str:
    reasons_text = "\n".join(f"  \\- {_escape_md(r)}" for r in reasons)
    missing_text = ", ".join(_escape_md(s) for s in missing_skills) if missing_skills else "None"
    esc_title = _escape_md(title)
    esc_company = _escape_md(company)
    esc_location = _escape_md(location)
    esc_score = _escape_md(str(score))

    meta_line = f"📍 {esc_location}"
    if work_type:
        meta_line += f"  \\|  🏠 {_escape_md(work_type)}"
    if posted_time:
        meta_line += f"  \\|  🕐 {_escape_md(posted_time)}"

    extra = "  \\|  ".join(_escape_md(x) for x in (badge, f"via {source}" if source else "") if x)
    extra_line = f"{extra}\n" if extra else ""

    return (
        f"🎯 *Match Score: {esc_score}/100*\n\n"
        f"*{esc_title}*\n"
        f"🏢 {esc_company}\n"
        f"{meta_line}\n"
        f"{extra_line}\n"
        f"*Why it matches:*\n{reasons_text}\n\n"
        f"*Missing skills:* {missing_text}"
    )


def _format_rejected_message(
    title: str,
    company: str,
    location: str,
    score: int,
    rejection_reason: str,
    missing_skills: list[str],
    posted_time: str = "",
    work_type: str = "",
) -> str:
    esc_title = _escape_md(title)
    esc_company = _escape_md(company)
    esc_location = _escape_md(location)
    esc_score = _escape_md(str(score))
    esc_reason = _escape_md(rejection_reason) if rejection_reason else "\\-"
    missing_text = ", ".join(_escape_md(s) for s in missing_skills) if missing_skills else "None"

    meta_line = f"📍 {esc_location}"
    if work_type:
        meta_line += f"  \\|  🏠 {_escape_md(work_type)}"
    if posted_time:
        meta_line += f"  \\|  🕐 {_escape_md(posted_time)}"

    return (
        f"🚫 *Score: {esc_score}/100*\n\n"
        f"*{esc_title}*\n"
        f"🏢 {esc_company}\n"
        f"{meta_line}\n\n"
        f"*Why rejected:* {esc_reason}\n\n"
        f"*Missing skills:* {missing_text}"
    )


def send_alert(message: str, buttons: list[list[dict]] | None = None, html: bool = False) -> bool:
    """Send an alert with optional inline keyboard buttons: plain text, or Telegram HTML when `html`
    (the caller escapes what it did not write)."""
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        return False

    api_url = TELEGRAM_API.format(token=settings.telegram_bot_token)
    payload: dict = {
        "chat_id": settings.telegram_chat_id,
        "text": message,
        "disable_web_page_preview": True,
    }
    if buttons:
        payload["reply_markup"] = json.dumps({"inline_keyboard": buttons})
    if html:
        payload["parse_mode"] = "HTML"

    try:
        resp = httpx.post(api_url, json=payload, timeout=15)
        if resp.status_code == 200:
            return True
        logger.error("Telegram alert error %d: %s", resp.status_code, resp.text)
        return False
    except Exception:
        return False


def send_document(path: Path, file_name: str) -> bool:
    """Send a file to the owner's chat under `file_name` (what the employer sees too)."""
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        return False
    try:
        content = path.read_bytes()
    except OSError as exc:
        logger.error("Telegram document not sent: cannot read the file (%s)", exc.__class__.__name__)
        return False
    try:
        resp = httpx.post(TELEGRAM_DOCUMENT_API.format(token=settings.telegram_bot_token),
                          data={"chat_id": settings.telegram_chat_id},
                          files={"document": (file_name, content, "application/pdf")}, timeout=60)
    except httpx.HTTPError as exc:
        # Type only: httpx errors can quote the URL, which holds the bot token.
        logger.error("Telegram document not sent: %s", exc.__class__.__name__)
        return False
    if resp.status_code != 200:
        logger.error("Telegram document error %d", resp.status_code)
        return False
    return True


def send_rejected_notification(
    title: str,
    company: str,
    location: str,
    url: str,
    score: int,
    rejection_reason: str,
    missing_skills: list[str],
    posted_time: str = "",
    work_type: str = "",
    job_id: str = "",
) -> bool:
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        return False

    message = _format_rejected_message(
        title, company, location, score, rejection_reason, missing_skills,
        posted_time=posted_time, work_type=work_type,
    )
    api_url = TELEGRAM_API.format(token=settings.telegram_bot_token)
    inline_keyboard: list[list[dict]] = []
    if job_id:
        inline_keyboard.append([{"text": "\U0001f4e8 Apply", "callback_data": f"apply:{job_id}"}])
    inline_keyboard.append([{"text": "\U0001f517 View Job", "url": job_link(url)}])

    try:
        resp = httpx.post(
            api_url,
            json={
                "chat_id": settings.telegram_chat_id,
                "text": message,
                "parse_mode": "MarkdownV2",
                "disable_web_page_preview": True,
                "reply_markup": json.dumps({"inline_keyboard": inline_keyboard}),
            },
            timeout=15,
        )
        if resp.status_code == 200:
            return True
        logger.error("Telegram rejected notification error %d: %s", resp.status_code, resp.text)
        return False
    except Exception:
        return False


def send_job_notification(
    title: str,
    company: str,
    location: str,
    url: str,
    score: int,
    reasons: list[str],
    missing_skills: list[str],
    posted_time: str = "",
    work_type: str = "",
    job_id: str = "",
    badge: str = "",
    source: str = "",
) -> bool:
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        logger.warning("Telegram credentials not configured, skipping notification")
        return False

    message = _format_message(
        title, company, location, url, score, reasons, missing_skills,
        posted_time=posted_time, work_type=work_type, badge=badge, source=source,
    )
    api_url = TELEGRAM_API.format(token=settings.telegram_bot_token)

    inline_keyboard: list[list[dict]] = []
    if job_id:
        inline_keyboard.append(
            [{"text": "\U0001f4e8 Apply", "callback_data": f"apply:{job_id}"}]
        )
    inline_keyboard.append([{"text": "\U0001f517 View Job", "url": job_link(url)}])

    try:
        resp = httpx.post(
            api_url,
            json={
                "chat_id": settings.telegram_chat_id,
                "text": message,
                "parse_mode": "MarkdownV2",
                "disable_web_page_preview": True,
                "reply_markup": json.dumps({"inline_keyboard": inline_keyboard}),
            },
            timeout=15,
        )
        if resp.status_code == 200:
            logger.info("Telegram notification sent for: %s", title)
            return True
        else:
            logger.error("Telegram API error %d: %s", resp.status_code, resp.text)
            return False
    except Exception as e:
        logger.error("Failed to send Telegram message: %s", e)
        return False
