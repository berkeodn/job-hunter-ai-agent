"""View Job opens LinkedIn jobs in the form the LinkedIn app handles."""

import pytest

from src.notifier.links import job_link


@pytest.mark.parametrize("url, expected", [
    ("https://uk.linkedin.com/jobs/view/lead-data-engineer-at-sony-interactive-entertainment-4478678256",
     "https://www.linkedin.com/jobs/view/4478678256/"),
    ("https://www.linkedin.com/jobs/view/data-engineer-at-acme-123456", "https://www.linkedin.com/jobs/view/123456/"),
    ("https://ae.linkedin.com/jobs/view/123456/?refId=x&trackingId=y", "https://www.linkedin.com/jobs/view/123456/"),
    ("https://linkedin.com/jobs/view/123456", "https://www.linkedin.com/jobs/view/123456/"),
    ("https://www.linkedin.com/company/acme", "https://www.linkedin.com/company/acme"),
    ("https://boards.greenhouse.io/acme/jobs/42", "https://boards.greenhouse.io/acme/jobs/42"),
    ("https://evil.com/?u=linkedin.com/jobs/view/1", "https://evil.com/?u=linkedin.com/jobs/view/1"),
    ("", ""),
])
def test_job_link(url: str, expected: str) -> None:
    assert job_link(url) == expected


def test_both_notifications_use_the_app_link(monkeypatch) -> None:
    from src.notifier import telegram

    sent: list[dict] = []

    class _Resp:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"ok": True}

    monkeypatch.setattr(telegram.settings, "telegram_bot_token", "t")
    monkeypatch.setattr(telegram.settings, "telegram_chat_id", "c")
    monkeypatch.setattr(telegram.httpx, "post", lambda url, json, timeout: sent.append(json) or _Resp())
    url = "https://uk.linkedin.com/jobs/view/lead-data-engineer-at-sony-4478678256"
    telegram.send_job_notification(title="T", company="C", location="L", url=url, score=80, reasons=[],
                                   missing_skills=[])
    telegram.send_rejected_notification(title="T", company="C", location="L", url=url, score=50,
                                        rejection_reason="r", missing_skills=[])
    assert len(sent) == 2
    for payload in sent:
        assert "https://www.linkedin.com/jobs/view/4478678256/" in payload["reply_markup"]
        assert "uk.linkedin.com" not in payload["reply_markup"]



def test_send_alert_can_send_html(monkeypatch) -> None:
    from src.notifier import telegram

    payloads: list[dict] = []
    monkeypatch.setattr(telegram.settings, "telegram_bot_token", "T")
    monkeypatch.setattr(telegram.settings, "telegram_chat_id", "42")
    monkeypatch.setattr(telegram.httpx, "post",
                        lambda url, json, timeout: payloads.append(json) or type("R", (), {"status_code": 200})())
    assert telegram.send_alert("<pre>x</pre>", html=True)
    assert telegram.send_alert("plain")
    assert payloads[0]["parse_mode"] == "HTML" and "parse_mode" not in payloads[1]
