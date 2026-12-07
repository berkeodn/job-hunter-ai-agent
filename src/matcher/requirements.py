"""Hard requirements the candidate cannot meet, read from the posting text before any scoring call.

Two kinds: a required language other than English or Turkish (the owner, 2026-12-03: "ingilizceden
başka zorunlu bir dil dayatıyorsa ilanı eleyelim"), and a posting that only takes people already
living in, or already allowed to work in, a named country other than Türkiye. A language named as a
plus, and an office city an onsite job names, are not requirements. Sponsorship alone is left to
check_eligibility after scoring: it only matters for jobs that need a visa (remote ones are checked
there for whether they take people in Türkiye).
"""

from __future__ import annotations

import re

from src.matcher.eligibility import support_offered

_LANGUAGES = (
    "German", "Dutch", "French", "Spanish", "Italian", "Portuguese", "Polish", "Swedish", "Danish",
    "Norwegian", "Finnish", "Japanese", "Mandarin", "Chinese", "Cantonese", "Korean", "Arabic",
    "Hebrew", "Russian", "Ukrainian", "Czech", "Hungarian", "Romanian", "Greek",
)
_LANG = r"\b(" + "|".join(_LANGUAGES) + r")\b"
_LEVEL = (r"(fluent|fluently|fluency|native|native[- ]level|mother[- ]tongue|business[- ](?:level|fluent)|"
          r"proficient|proficiency|excellent|very good|c1|c2|b2)")
_REQUIRED = r"(required|mandatory|a must|must|essential|necessary|needed|c1|c2|b2|fluent|fluently)"
# Only words that talk about the language may stand between the level and the language name:
# "excellent written and spoken German", not "excellent relationships with German partners".
_LEVEL_FILLER = (r"(?:(?:written|spoken|verbal|oral|and|or|&|/|command|of|knowledge|skills|in|the|english|"
                 r"level|communication)\W+){0,4}")
_REQUIRED_FILLER = r"(?:(?:is|are|language|skills|knowledge|proficiency|level|at|a|an|\(?[abc][12]\)?)\W+){0,3}"
_ENGLISH_RULES = (
    re.compile(rf"(?i){_LEVEL}\W+{_LEVEL_FILLER}{_LANG}"),         # "Fluent German", "excellent written German"
    re.compile(rf"(?i){_LANG}\W+{_REQUIRED_FILLER}{_REQUIRED}\b"),  # "German (C1) is required", "Dutch fluently"
)
# In a title only: in a description "German-speaking" is usually the market, not the job.
_TITLE_RULE = re.compile(rf"(?i){_LANG}[\s-]speaking\b|\((?:with\s+)?{_LANG}\)")
_NATIVE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("German", re.compile(r"(?i)deutschkenntnisse|\b(sehr gute|fließende|fliessende|verhandlungssichere|"
                          r"exzellente|gute)[nrs]?\s+deutsch|\bdeutsch\s*\(?\s*(c1|c2|b2|fließend|"
                          r"verhandlungssicher|muttersprach)")),
    ("Dutch", re.compile(r"(?i)\b(vloeiend|uitstekend|goed)e?\s+nederlands|\bnederlands\s*\(?\s*(c1|c2|b2|"
                         r"vloeiend)|beheersing van de nederlandse taal|\bnederlandstalig")),
    ("French", re.compile(r"(?i)français courant|maîtrise du français|\bfrancophone\b|"
                          r"\bfrançais\s*\(?\s*(c1|c2|courant|natif)")),
    ("Spanish", re.compile(r"(?i)español fluido|dominio del español|castellano nativo")),
    ("Italian", re.compile(r"(?i)italiano fluente|ottima conoscenza (della lingua )?italian")),
    ("Portuguese", re.compile(r"(?i)português fluente|fluência em português")),
    ("Polish", re.compile(r"(?i)(biegła|bardzo dobra) znajomość (języka )?polskiego")),
    ("Swedish", re.compile(r"(?i)flytande svenska|svenska i tal och skrift")),
)
_PLUS = re.compile(
    r"(?i)\b(plus|nice[- ]to[- ]have|bonus|advantage|advantageous|preferred|desirable|ideally|beneficial|"
    r"a benefit|helpful|optional|not required|not necessary|not mandatory|welcome|appreciated|desired|"
    r"von vorteil|wünschenswert|pluspunkt|een pré|pluspunt|un atout|souhaité|apprécié)\b"
)
# "German or English": English will do, so the other language is not required.
_ENGLISH_WILL_DO = re.compile(r"(?i)\b(?:and/or|or)\s+english\b|\benglish\s+(?:and/or|or)\b")
_SENTENCE_SPLIT = re.compile(r"[.!?;\n]+")


def _sentences(text: str) -> list[str]:
    return [s for s in _SENTENCE_SPLIT.split(text or "") if s.strip()]


def _language_in_sentence(sentence: str) -> str | None:
    if _PLUS.search(sentence) or _ENGLISH_WILL_DO.search(sentence):
        return None
    for rule in _ENGLISH_RULES:
        match = rule.search(sentence)
        if match:
            return next(group.title() for group in match.groups() if group and group.title() in _LANGUAGES)
    return next((language for language, rule in _NATIVE_RULES if rule.search(sentence)), None)


# A posting written in another language expects it. Common function words per language; English
# words are counted against them. Danish and Norwegian overlap: either answer means the same here.
_STOPWORDS: dict[str, frozenset[str]] = {
    "English": frozenset("the and to of a is you for with our we are will on as be your this that have or".split()),
    "German": frozenset("der die das und ist du wir mit für ein eine zu auf von sie ich dich dein deine unser "
                        "unsere nicht auch bei im den dem oder werden bist hast uns".split()),
    "Dutch": frozenset("de het een en van je jij wij met voor op zijn ons onze niet ook bij te dat naar".split()),
    "French": frozenset("le la les et des un une vous nous pour avec est dans sur du au votre nos notre pas qui "
                        "que".split()),
    "Spanish": frozenset("el los las y en una para con es por que nuestro nuestra tu su del al de la se como más".split()),
    "Italian": frozenset("il lo gli e di per con è che della nel nostro nostra sono".split()),
    "Portuguese": frozenset("o os e um uma para com é que do da no na nosso nossa você".split()),
    "Polish": frozenset("i w z na do się jest oraz dla nie że jak przez od".split()),
    "Swedish": frozenset("och att det som ett är med för på av vi till har inte om".split()),
    "Danish": frozenset("og at det som et er med for på af vi til har ikke om".split()),
    "Finnish": frozenset("ja on että se ei ovat kanssa sekä tai kun mutta myös meidän sinä".split()),
}
_MIN_WORDS_TO_JUDGE = 60
_MIN_FOREIGN_SHARE = 0.08
_WORD = re.compile(r"[^\W\d_]+")


def _written_in(text: str) -> str | None:
    """The non-English language most of the text is written in, or None (short texts are not judged)."""
    words = _WORD.findall((text or "").lower())
    if len(words) < _MIN_WORDS_TO_JUDGE:
        return None
    counts = {lang: sum(word in stop for word in words) for lang, stop in _STOPWORDS.items()}
    english = counts.pop("English")
    language, best = max(counts.items(), key=lambda item: item[1])
    if best >= _MIN_FOREIGN_SHARE * len(words) and best > 2 * english:
        return language
    return None


def required_language(text: str | None) -> str | None:
    """A language other than English and Turkish that the posting requires, or None."""
    for sentence in _sentences(text or ""):
        language = _language_in_sentence(sentence)
        if language:
            return language
    return _written_in(text or "")


# Abbreviations match in capitals only, so "us" and "eu" in running text do not count.
_COUNTRY = (r"(?:the )?((?-i:US|U\.S\.|USA|UK|U\.K\.|EU|E\.U\.|EEA)|United States|United Kingdom|Britain|"
            r"European Union|Canada|Australia|New Zealand|Germany|Netherlands|Ireland|Switzerland|France|Spain|Sweden|"
            r"Denmark|Norway|Finland|Poland|Portugal|Italy|Austria|Belgium|Singapore|India|Israel|Japan)\b")
_ABROAD_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("{} residents or citizens only",
     re.compile(rf"\b{_COUNTRY}\s+(?:residents?|citizens?|nationals?|persons?)\s+only\b", re.I)),
    ("only candidates in {}",
     re.compile(rf"\bonly\s+(?:candidates|applicants|people|those)\s+(?:who\s+are\s+)?(?:currently\s+)?"
                rf"(?:based|located|residing|living)\s+in\s+{_COUNTRY}", re.I)),
    ("must already live in {}",
     re.compile(rf"\bmust\s+(?:currently\s+|already\s+)?(?:reside|live|be\s+(?:currently\s+)?"
                rf"(?:located|based|residing|living))\s+in\s+{_COUNTRY}", re.I)),
    ("needs the right to work in {}",
     re.compile(rf"\b(?:must|required|requires?|need|needs|only|eligible|hold|have)\b[^.;\n]{{0,40}}"
                rf"(?:right to work|work permit|work authori[sz]ation|authori[sz]ed to work|eligible to work|"
                rf"permission to work)\s+(?:in\s+)?{_COUNTRY}", re.I)),
    ("needs the right to work in {}",
     re.compile(rf"\b(?:must|required|requires?|need|needs|hold|have)\b[^.;\n]{{0,30}}\b{_COUNTRY}\s+"
                rf"(?:work\s+permit|work\s+authori[sz]ation|work\s+visa|right\s+to\s+work)", re.I)),
)


def excludes_applicants_abroad(text: str | None) -> str | None:
    """Why the posting rules out a candidate living in Türkiye, or None. A posting that offers
    sponsorship or relocation help takes people from abroad, whatever else it says."""
    if not text or support_offered(text) is True:
        return None
    for reason, rule in _ABROAD_RULES:
        match = rule.search(text)
        if match:
            return reason.format(match.group(1))
    return None


def _title_language(title: str | None) -> str | None:
    match = _TITLE_RULE.search(title or "")
    return next((group.title() for group in match.groups() if group), None) if match else None


def hard_requirement(title: str | None, description: str | None) -> str | None:
    """The first requirement the candidate cannot meet ("requires German", "US residents or
    citizens only", ...), or None."""
    language = _title_language(title) or required_language(title) or required_language(description)
    if language:
        return f"requires {language}"
    return excludes_applicants_abroad(description)
