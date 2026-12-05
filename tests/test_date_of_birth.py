import pytest

from src.date_of_birth import date_of_birth_formats


@pytest.mark.parametrize("raw", ["25/03/1998", "25.03.1998", "25-03-1998", "1998-03-25", "1998/03/25",
                                 "03/25/1998"])
def test_unambiguous_dates_give_every_format(raw: str) -> None:
    formats = date_of_birth_formats(raw)
    assert formats == {"": raw, "iso": "1998-03-25", "dmy": "25/03/1998", "dmy_dots": "25.03.1998",
                       "mdy": "03/25/1998", "long": "25 March 1998"}


def test_ambiguous_day_and_month_are_read_day_first() -> None:
    formats = date_of_birth_formats("05/03/1998")
    assert formats["iso"] == "1998-03-05" and formats["mdy"] == "03/05/1998" and formats["long"] == "5 March 1998"


@pytest.mark.parametrize("raw", ["", "  ", "March 1998", "31/02/1998", "1998", "not a date", None])
def test_unreadable_dates_give_only_the_stored_value(raw: str | None) -> None:
    stored = (raw or "").strip()
    assert date_of_birth_formats(raw) == ({"": stored} if stored else {})


def test_age_on_counts_whole_years() -> None:
    from datetime import date

    from src.date_of_birth import age_on

    assert age_on("15/06/1990", date(2026, 12, 4)) == 36
    assert age_on("1990-06-15", date(2026, 6, 14)) == 35          # the day before the birthday
    assert age_on("15/06/1990", date(2026, 6, 15)) == 36
    assert age_on("", date(2026, 1, 1)) is None and age_on("June 1990", date(2026, 1, 1)) is None
