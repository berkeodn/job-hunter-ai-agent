"""save_site_session.py: which site, what is saved, and nothing saved without the site's cookies."""

import json

import save_site_session as sss

STATE = {
    "cookies": [
        {"name": "sid", "domain": ".jobicy.com", "value": "x", "partitionKey": "p", "_crHasCrossSiteAncestor": False},
        {"name": "ga", "domain": "google.com", "value": "y"},
    ],
    "origins": [{"origin": "https://jobicy.com", "localStorage": []}],
}


def test_sites_name_their_file_and_domain() -> None:
    assert sss.SITES["jobicy"].file == "jobicy_session.json" and sss.SITES["jobicy"].domain == "jobicy.com"
    assert sss.SITES["linkedin"].file == "linkedin_session.json"


def test_site_is_picked_from_one_argument() -> None:
    assert sss.pick_site(["save_site_session.py", "Jobicy"]) is sss.SITES["jobicy"]
    assert sss.pick_site(["save_site_session.py"]) is None
    assert sss.pick_site(["save_site_session.py", "indeed"]) is None
    assert sss.pick_site(["save_site_session.py", "jobicy", "extra"]) is None


def test_clean_state_drops_fields_cdp_cannot_load_without_touching_the_input() -> None:
    cleaned = sss.clean_state(STATE)
    assert "partitionKey" not in cleaned["cookies"][0] and "_crHasCrossSiteAncestor" not in cleaned["cookies"][0]
    assert "partitionKey" in STATE["cookies"][0]
    assert cleaned["origins"] == STATE["origins"]


def test_cookies_are_counted_per_site() -> None:
    assert sss.site_cookie_count(STATE, "jobicy.com") == 1
    assert sss.site_cookie_count(STATE, "linkedin.com") == 0


def test_unknown_site_prints_usage(capsys) -> None:
    assert sss.main(["save_site_session.py"]) == 2
    assert "jobicy" in capsys.readouterr().out


def test_session_is_saved_only_with_the_sites_cookies(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)

    async def signed_in(site):
        return STATE

    async def signed_out(site):
        return {"cookies": [{"name": "ga", "domain": "google.com"}], "origins": []}

    monkeypatch.setattr(sss, "_capture", signed_out)
    assert sss.main(["x", "jobicy"]) == 1 and not (tmp_path / "jobicy_session.json").exists()
    monkeypatch.setattr(sss, "_capture", signed_in)
    assert sss.main(["x", "jobicy"]) == 0
    saved = json.loads((tmp_path / "jobicy_session.json").read_text(encoding="utf-8"))
    assert saved["cookies"][0]["name"] == "sid" and "partitionKey" not in saved["cookies"][0]
