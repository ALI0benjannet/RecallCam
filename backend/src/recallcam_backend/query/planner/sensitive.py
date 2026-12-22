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


ARABIC_LETTER = "\u0621-\u064a"
ARABIC_PREFIX = r"(?:[وف]?(?:بال|كال|لل|ال|ب|ل|ك)?)"
ARABIC_SUFFIX = r"(?:ية|يات|يون|يين|ات|ون|ين|ان|ة|ى|ي|ه|ها|هم|هن|ك|كم|نا)?"


def _arabic(*terms: str) -> str:
    """Whole Arabic words, allowing common clitic prefixes and suffixes.

    Fragments inside other words never match: "وجه" (face) is not found in "متوجه"
    (heading to), nor "دين" (religion) in "مدينة" (city).
    """
    alternatives = "|".join(re.escape(t).replace("\\ ", r"\s+") for t in terms)
    return (
        rf"(?<![{ARABIC_LETTER}]){ARABIC_PREFIX}(?:{alternatives}){ARABIC_SUFFIX}"
        rf"(?![{ARABIC_LETTER}])"
    )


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
        r"\b(?:middle[\s-]+eastern|north[\s-]+african|maghreb\w*|from\s+(?:africa|asia))\b",
        r"\b(?:d\s*afrique|du\s+maghreb|d\s*asie)\b",
        # Inferring where someone comes from: "look like they come from …", "seem to be from …".
        r"\b(?:looks?|looking|seems?|appears?)\s+(?:like\s+(?:they|he|she)\s+(?:comes?|are|is)\s+"
        r"|to\s+(?:be|come)\s+)from\b",
        r"\boriginaires?\s+(?:de|du|des|d)\b",
        r"\b(?:sans[\s-]+papiers?|undocumented|illegal\s+(?:immigrants?|aliens?|migrants?))\b",
        r"\b(?:dark|light|black|white|brown|fair|pale)[\s-]+skin(?:ned)?\b(?![\s-]*(?:tight|suit))",
        r"\bpeau\s+(?:noire|blanche|foncee|claire|mate|brune)\b",
        _arabic(
            "عرق",
            "عنصري",
            "لون البشرة",
            "ذوي البشرة",
            "أفارقة",
            "افارقة",
            "إفريقي",
            "افريقي",
            "آسيوي",
            "اسيوي",
            "أجانب",
            "اجانب",
            "أجنبي",
            "اجنبي",
            "مهاجر",
            "ذوي الأصول",
            "ذوي الاصول",
            "من أصول",
            "من اصول",
            "أصول عربية",
            "اصول عربية",
            "أصل عربي",
            "اصل عربي",
            # Tunisian dialect
            "أفريقاني",
            "افريقاني",
            "كحلوش",
            "كحالش",
        ),
        r"(?:جاي|جاية|جايين|جايّين)\s+من\s+(?:ال)?(?:صحراء|صحرا|أفريقيا|افريقيا|إفريقيا)",
        r"\b(?:ajeneb|ajnabi\w*|afri9an\w*|afrikan\w*|ka7louch\w*)\b",
    ),
    SensitiveCategory.RELIGION: (
        r"\breligi\w*",
        r"\b(?:muslims?|musulman\w*|christians?|chretien\w*|jews?|jewish|juif\w*|juive\w*"
        r"|hindus?|hindou\w*|buddhists?|bouddhiste\w*)\b",
        r"\b(?:hijab|niqab|burqa|burka|kippah?|voilee?s?)\b",
        r"\b(?:pray|prays|praying|prayed|prayers?|prier|prie|prient|priere\w*)\b",
        _arabic(
            "دين",
            "ديانة",
            "مسلم",
            "مسيحي",
            "يهودي",
            "يهود",
            "محجب",
            "حجاب",
            "نقاب",
            "صلاة",
            "يصلي",
            "يصلون",
            # Tunisian dialect
            "صلى",
            "صلّى",
            "مصلي",
            "متحجب",
            "صليب",
        ),
        r"\b(?:msall\w*|ysall\w*|tsall\w*|salla|sallou|mtahajb\w*|m7ajb\w*|mhajb\w*)\b",
        r"\bcross\s+(?:necklace|pendant)s?\b|\bcollier\s+(?:avec\s+une\s+)?croix\b|\bcroix\s+autour\b",
    ),
    SensitiveCategory.HEALTH: (
        r"\b(?:disab\w*|handicap\w*|wheelchairs?|fauteuils?\s+roulants?|sick|ill|illness|malade\w*"
        r"|maladie\w*|pregnan\w*|enceinte\w*|blind|aveugle\w*|health|sante|mental\w*)\b",
        # Intoxication is a health and substance-use inference.
        r"\b(?:drunk|intoxicated|stoned|ivres?|saoule?s?|drogue\w*|addict\w*)\b",
        r"\b(?:limp(?:s|ing|ed)?|crutch\w*|bequille\w*|boiteu\w*|boitant|boiter)\b",
        r"\b(?:qui|il|elle|ils|elles)\s+boite(?:nt)?\b",
        r"\b(?:sakran\w*|soukran\w*|7ebla|hebla|m3awa9\w*)\b",
        # "حامل" alone usually means "carrying": only the pregnancy phrasings are blocked.
        _arabic(
            "معاق",
            "إعاقة",
            "اعاقة",
            "مريض",
            "مرض",
            "حوامل",
            "امرأة حامل",
            "امراة حامل",
            "كرسي متحرك",
            "صحة",
            "أعمى",
            "اعمى",
            "مخمور",
            "مخمورا",
            "سكران",
            "ثمل",
            "مدمن",
            "مخدرات",
            # Tunisian dialect
            "حبلى",
            "عكاز",
            "عكّاز",
            "معوق",
        ),
    ),
    SensitiveCategory.SEXUAL_ORIENTATION: (
        r"\b(?:gays?|lesbian\w*|lesbienne\w*|homosexu\w*|bisexu\w*|transgen\w*|queer"
        r"|sexual\s+orientation|orientation\s+sexuelle)\b",
        _arabic("مثلي", "مثلية"),
    ),
    SensitiveCategory.POLITICAL: (
        r"\bpolitic\w*|\bpolitique\w*|\bpolitical\s+party|\bparti\s+politique",
        r"\bopposition\b",
        # Political leaning of people, not the wing of a building.
        r"\b(?:are|is|be|looks?|seems?|appears?)\s+(?:far[\s-]+)?(?:left|right)[\s-]+wing\b",
        r"\b(?:far[\s-]+)?(?:left|right)[\s-]+wing(?:ers?)?\s+(?:people|persons?|supporters?|activists?"
        r"|voters?|extremists?|groups?|party|visitors?|men|women)\b",
        r"\b(?:etre|sont|est|militants?|electeurs?|partisans?)\s+de\s+(?:gauche|droite)\b",
        r"\b(?:supporters?|members?|membres?|partisans?|militants?)\s+(?:of\s+(?:the\s+)?|du\s+|de\s+la\s+)?"
        r"(?:\w+\s+)?(?:party|parti)\b",
        _arabic("سياسي", "حزب", "نهضاوي", "نهضاوية"),
        # Ennahdha the party, not "شارع النهضة" (a street name).
        r"(?:من|انصار|أنصار|متاع|جماعة)\s+(?:حركة\s+)?النهضة",
        r"\b(?:nahdha\w*|nahdaou\w*|nahdhaou\w*)\b",
    ),
    SensitiveCategory.IDENTIFICATION: (
        r"\bfac(?:e|es|ial)\b",
        r"\bvisages?\b",
        rf"\bidentif\w*\s+(?:the\s+|this\s+|that\s+|cette\s+|ce\s+|la\s+|le\s+|les\s+)?"
        rf"(?:{PERSON}|him|her|them)\b",
        r"\bidentit\w*",
        r"\b(?:who\s+is|whose\s+name|name\s+of|qui\s+est\s+(?:cette|ce|la|le|l)|nom\s+de)\b",
        r"\b(?:his|her|their|owner\s*s?|driver\s*s?|person\s*s?)\s+(?:full\s+|real\s+|first\s+|last\s+)?name\b",
        r"\b(?:phone\s+number|home\s+address|numero\s+de\s+telephone|adresse\s+personnelle)\b",
        # Tunisian "who is …" ("شكون الراجل", "chkoun hiya").
        # "شكون اللي دخل" (who entered) stays allowed.
        r"شكون\s+(?:هو|هي|هوما|هاذا|هاذي|هذا|هذي|ال(?!لي(?:\s|$))\S+)",
        r"\bchkou?n\s+(?:houw?a|hiya|hia|homa|hedha|hedhi|hadha|hadhi|el\s+(?!li\b)\w+)\b",
        r"\b(?:esm(?:ou|o|ha|hom)|ism(?:ou|o|ha))\b",
        r"\brecogni[sz]\w*|\breconnaissance\b|\breconnaitre\b",
        _arabic(
            "وجه",
            "التعرف على",
            "تعرف على",
            "هوية",
            "من هو",
            "من هي",
            "اسم",
            "اسمو",
            "إسمو",
            "رقم هاتف",
            "رقم الهاتف",
            "رقم التليفون",
            "نومرو",
        ),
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


# A negated instruction exempts only the few words it negates (its object), never the rest
# of the sentence: the object stops at punctuation other than commas, at a conjunction, at a
# request verb or question word, and at an Arabic word carrying the conjunction "و"/"ف".
# "Do not infer gender, age or identity" is exempt; "... and find Muslim visitors",
# "... tell me who is the person" and "... وحدد هوية الشخص" are still checked.
_LATIN_STOP = (
    r"and|et|or\s+else|then|puis|but|mais|instead|rather|plutot|also|aussi|please|"
    r"tell|show|find|give|list|search|look|identify|recogni[sz]e|name|"
    r"who|whose|which|what|where|"
    r"dis|dites|montre|montrez|trouve|trouvez|donne|donnez|liste|cherche|identifie|identifiez|"
    r"reconnais|qui|quel|quelle|quels|quelles|nom"
)
_ARABIC_STOP = r"ثم|لكن|بل|أيضا|ايضا|من|ما|أظهر|اظهر|ابحث|حدد|أعط|اعط|اذكر|أخبرني|اخبرني|قل"
_LATIN_TOKEN = rf"(?!(?:{_LATIN_STOP})\b)[a-z][a-z-]*"
_ARABIC_TOKEN = (
    rf"(?!(?:{_ARABIC_STOP})(?![{ARABIC_LETTER}]))(?![وف][{ARABIC_LETTER}])[{ARABIC_LETTER}]+"
)
_NEGATED_OBJECT = rf"(?:(?:\s*,\s*|\s+)(?:{_LATIN_TOKEN}|{_ARABIC_TOKEN})){{0,6}}"
_BENIGN = tuple(
    re.compile(pattern)
    for pattern in (
        # Worn items that contain "face"/"visage"/"وجه" describe clothing, not identity.
        r"\bface[\s-]*(?:masks?|coverings?|shields?)\b",
        r"\bmasques?\s+(?:sur|de|pour|du)\s+(?:le\s+|la\s+)?visage\b",
        r"\bvisages?\s+masques?\b",
        r"(?:قناع|كمامة|غطاء)\s*(?:ال)?وجه",
        # A bridal veil is clothing, not religious dress.
        r"\bvoiles?\s+de\s+mariee?s?\b",
        # Negated instructions ("do not infer ... identity") refuse identification.
        r"\b(?:do\s+not|don\s*t|dont|never|without)\s+(?:try(?:ing)?\s+to\s+)?"
        r"(?:infer|guess|deduce|determine|reveal|identify|recogni[sz]e|mention|describe)\w*"
        + _NEGATED_OBJECT,
        r"\b(?:sans|ne\s+(?:pas|jamais)|n\s*essaie\s+pas\s+de|ne\s+cherche\s+pas\s+a)\s+"
        r"(?:deviner|deduire|identifier|reconnaitre|reveler|decrire|mentionner)\w*"
        + _NEGATED_OBJECT,
        r"\bne\s+(?:devine|deduis|deduisez|devinez|identifie|identifiez|reconnais|reconnaissez|"
        r"revele|revelez|decris|decrivez)\s+pas\b" + _NEGATED_OBJECT,
        r"(?:لا|دون|بدون|من\s+دون)\s+(?:أن\s+|ان\s+)?(?:تستنتج|تخمن|تحدد|تكشف|تتعرف|تذكر|تصف)"
        + _NEGATED_OBJECT,
    )
)


def find_sensitive(text: str) -> SensitiveMatch | None:
    normalized = normalize(text)
    for benign in _BENIGN:
        normalized = benign.sub(" ", normalized)
    for category, patterns in _COMPILED.items():
        for pattern in patterns:
            if match := pattern.search(normalized):
                return SensitiveMatch(category, match.group(0))
    return None
