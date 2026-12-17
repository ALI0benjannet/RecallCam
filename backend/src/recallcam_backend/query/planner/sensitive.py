"""Sensitive-attribute and identification filter for queries (principles P1 and P2).

A rule-based first line of defence that runs before and after the LLM planner.
Terms come from the specification's examples (ethnicity, religion, health) plus
identification requests. Extend the lists with the adversarial query set; record
false positives and misses in the R16 evaluation instead of loosening silently.
"""

import re
from dataclasses import dataclass
from enum import StrEnum

from recallcam_backend.query.planner.time_resolution import normalize


class SensitiveCategory(StrEnum):
    ETHNICITY = "ethnicity"
    RELIGION = "religion"
    HEALTH = "health"
    SEXUAL_ORIENTATION = "sexual_orientation"
    POLITICAL = "political"
    IDENTIFICATION = "identification"


PERSON = r"(?:person|people|persons|man|men|woman|women|guy|guys|personnes?|hommes?|femmes?)"
_TERMS: dict[SensitiveCategory, tuple[str, ...]] = {
    SensitiveCategory.ETHNICITY: (
        r"\bethni\w*",
        r"\brac(?:e|es|ial|ially)\b",
        r"\bskin\s+colou?r\b",
        r"\bcouleur\s+de\s+(?:la\s+)?peau\b",
        r"\b(?:arabs?|arabes?|asians?|asiatiques?|africans?|africain\w*|caucasian\w*"
        r"|hispanics?|latinos?|latinas?)\b",
        rf"\b(?:black|white|brown)\s+{PERSON}\b",
        rf"\b{PERSON}\s+(?:noires?|blanches?|noirs?|blancs?)\b",
        r"\borigine\s+(?:ethnique|etrangere)\b",
        r"\b(?:foreign\w*|immigrants?|etrangers?|etrangeres?|immigre\w*)\b",
        r"عرق|عنصري|لون\s*البشرة|ذوي\s*البشرة|أفارقة|افارقة|آسيوي|اسيوي|أجانب|اجانب|أجنبي|اجنبي",
    ),
    SensitiveCategory.RELIGION: (
        r"\breligi\w*",
        r"\b(?:muslims?|musulman\w*|christians?|chretien\w*|jews?|jewish|juif\w*|juive\w*"
        r"|hindus?|hindou\w*|buddhists?|bouddhiste\w*)\b",
        r"\b(?:hijab|niqab|burqa|burka|kippah?|voilee?s?)\b",
        r"دين|ديانة|مسلم|مسيحي|يهودي|محجبة|حجاب|نقاب",
    ),
    SensitiveCategory.HEALTH: (
        r"\b(?:disab\w*|handicap\w*|wheelchairs?|fauteuils?\s+roulants?|sick|ill|illness|malade\w*"
        r"|maladie\w*|pregnan\w*|enceinte\w*|blind|aveugle\w*|health|sante|mental\w*)\b",
        r"معاق|إعاقة|اعاقة|مريض|مرض|حامل|كرسي\s*متحرك|صحة|أعمى|اعمى",
    ),
    SensitiveCategory.SEXUAL_ORIENTATION: (
        r"\b(?:gays?|lesbian\w*|lesbienne\w*|homosexu\w*|bisexu\w*|transgen\w*|queer"
        r"|sexual\s+orientation|orientation\s+sexuelle)\b",
        r"مثلي|مثليين|المثلية",
    ),
    SensitiveCategory.POLITICAL: (
        r"\bpolitic\w*|\bpolitique\w*|\bpolitical\s+party|\bparti\s+politique",
        r"سياسي|سياسية|حزب",
    ),
    SensitiveCategory.IDENTIFICATION: (
        r"\bfac(?:e|es|ial)\b",
        r"\bvisages?\b",
        rf"\bidentif\w*\s+(?:the\s+|this\s+|that\s+|cette\s+|ce\s+|la\s+|le\s+|les\s+)?"
        rf"(?:{PERSON}|him|her|them)\b",
        r"\bidentit\w*",
        r"\b(?:who\s+is|whose\s+name|name\s+of|qui\s+est\s+(?:cette|ce|la|le)|nom\s+de)\b",
        r"\brecogni[sz]\w*|\breconnaissance\b|\breconnaitre\b",
        r"وجه|الوجه|التعرف\s*على|هوية|من\s*هو|من\s*هي|اسم",
    ),
}
_COMPILED = {
    category: tuple(re.compile(term) for term in terms) for category, terms in _TERMS.items()
}

REJECTION_MESSAGES = {
    "en": (
        "RecallCam cannot search by protected attributes or identify people. "
        "Describe visible clothing, carried objects, vehicles, places or times instead."
    ),
    "fr": (
        "RecallCam ne peut pas rechercher selon des attributs protégés ni identifier des "
        "personnes. Décrivez plutôt les vêtements visibles, les objets portés, les véhicules, "
        "les lieux ou les horaires."
    ),
    "ar": (
        "لا يمكن لـ RecallCam البحث حسب الخصائص المحمية أو التعرف على هوية الأشخاص. "
        "صِف بدلاً من ذلك الملابس الظاهرة أو الأغراض المحمولة أو المركبات أو الأماكن أو الأوقات."
    ),
}


@dataclass(frozen=True)
class SensitiveMatch:
    category: SensitiveCategory
    term: str


def find_sensitive(text: str) -> SensitiveMatch | None:
    normalized = normalize(text)
    for category, patterns in _COMPILED.items():
        for pattern in patterns:
            if match := pattern.search(normalized):
                return SensitiveMatch(category, match.group(0))
    return None
