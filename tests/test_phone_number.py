"""The owner's phone number in every spelling a form, a model or a log line may use."""

from src import phone_number as pn


def test_the_national_number_from_every_local_spelling() -> None:
    for raw in ("5550001122", "05550001122", "0555 000 11 22", "+90 555 000 11 22", "+905550001122",
                "905550001122", " 0555-000-11-22 "):
        assert pn.national_number(raw) == "5550001122", raw


def test_the_international_number_has_the_turkish_code() -> None:
    assert pn.international_number("05550001122") == "+90 5550001122"
    assert pn.international_number("") == "" and pn.national_number("  ") == ""


def test_a_foreign_number_stays_as_written() -> None:
    assert pn.national_number("+44 20 7946 0000") == "+44 20 7946 0000"
    assert pn.international_number("+44 20 7946 0000") == "+44 20 7946 0000"


def test_spellings_cover_what_a_model_or_a_form_writes() -> None:
    spellings = pn.spellings("05550001122")
    for expected in ("05550001122", "5550001122", "+90 5550001122", "+905550001122", "905550001122",
                     "555 000 11 22", "0555 000 11 22", "+90 555 000 11 22", "(555) 000 11 22", "555-000-11-22"):
        assert expected in spellings, expected
    assert len(spellings) == len(set(spellings))
    assert pn.spellings("") == []
