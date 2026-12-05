import pytest

from src.matcher.requirements import excludes_applicants_abroad, hard_requirement, required_language

_GERMAN_POSTING = (
    "Wir suchen einen Data Engineer für unser Team in Berlin. Du entwickelst Datenpipelines mit "
    "Python und Spark und arbeitest eng mit unseren Analysten zusammen. Wir bieten dir ein "
    "modernes Büro, flexible Arbeitszeiten und die Möglichkeit, von zu Hause zu arbeiten. Du hast "
    "mehrere Jahre Erfahrung mit Datenbanken und bist ein Teamplayer. Bewirb dich jetzt und werde "
    "Teil unseres Teams, wir freuen uns auf deine Bewerbung und auf das Gespräch mit dir."
)
_ENGLISH_POSTING = (
    "We are looking for a Data Engineer to join our team in Berlin. You will build data pipelines "
    "with Python and Spark and work closely with our analysts. We offer a modern office, flexible "
    "hours and the option to work from home. You have several years of experience with databases "
    "and enjoy working in a team. Our office is near the Hauptbahnhof and the team speaks English."
)


@pytest.mark.parametrize(("text", "language"), [
    ("Requirements: Fluent German (C1) is required.", "German"),
    ("You speak Dutch fluently and English at a professional level.", "Dutch"),
    ("Native-level French is a must.", "French"),
    ("Business-level Japanese.", "Japanese"),
    ("German: C1 or higher", "German"),
    ("Sehr gute Deutschkenntnisse in Wort und Schrift.", "German"),
    ("Deutschkenntnisse erforderlich", "German"),
    ("Je hebt een vloeiend Nederlands.", "Dutch"),
    ("Vous parlez un français courant.", "French"),
    ("Fluent in Dutch and/or French (mandatory) and English.", "Dutch"),
    (_GERMAN_POSTING, "German"),
])
def test_required_foreign_language_is_found(text: str, language: str) -> None:
    assert required_language(text) == language


@pytest.mark.parametrize("text", [
    "German is a plus.",
    "Fluent English required; Dutch is nice to have.",
    "Knowledge of French would be an advantage.",
    "Spanish preferred but not required.",
    "Bonus: conversational German.",
    "Fluent English and Turkish required.",
    "Join our German engineering team in Munich.",
    "Our office is in Berlin, the team works in English.",
    "Wir freuen uns auf dich.",                      # one short German line is not a German posting
    _ENGLISH_POSTING,
    "You have professional experience with German clients.",
    "Excellent relationships with Dutch partners.",
    "Our customers are mainly in the German-speaking market.",
    "Business fluent German and/or English skills.",
    "Very good English or German.",
    "Native Arabic and French speaker is desired.",
    "",
])
def test_no_required_foreign_language(text: str) -> None:
    assert required_language(text) is None


@pytest.mark.parametrize("text", [
    "This role is open to US residents only.",
    "US citizens only.",
    "Candidates must currently reside in the United States.",
    "You must have the right to work in the UK.",
    "Applicants must be authorized to work in Canada without sponsorship.",
    "Must hold a valid EU work permit.",
    "Only candidates based in Germany will be considered.",
])
def test_applicants_abroad_are_excluded(text: str) -> None:
    assert excludes_applicants_abroad(text)


@pytest.mark.parametrize("text", [
    "You must have the right to work in the UK, or we offer visa sponsorship.",
    "Relocation package and visa sponsorship provided. Must be based in Amsterdam after relocation.",
    "Remote within Turkey.",
    "Candidates must reside in Türkiye.",
    "Based in our Berlin office, with relocation support.",
    "Work from our London office three days a week.",
    # Sponsorship only matters when the job needs a visa: check_eligibility handles that after scoring.
    "Remote across EMEA. We are unable to sponsor visas.",
    "Join us: you must have the drive to work with us in a team.",
    "",
])
def test_applicants_abroad_are_not_excluded(text: str) -> None:
    assert excludes_applicants_abroad(text) is None


def test_hard_requirement_names_the_reason() -> None:
    assert hard_requirement("Data Engineer", "Fluent German (C1) required.") == "requires German"
    reason = hard_requirement("Data Engineer", "This role is open to US residents only.")
    assert reason and "only" in reason.lower()
    assert hard_requirement("Data Engineer", "Python, Spark, Airflow. Visa sponsorship available.") is None
    assert hard_requirement("Data Engineer", None) is None
    assert hard_requirement("Data Engineer (German-speaking)", "Python, Spark.") == "requires German"
    assert hard_requirement("Data Engineer", "Serving the German-speaking market.") is None
