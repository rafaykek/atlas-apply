"""Visa sponsorship and relocation signals in job postings.

Each rule is a tight regular expression; positive matches are re-checked for a negation cue inside the same
clause ("no visa sponsorship is available"), and clauses are split on contrastive conjunctions so that
"we do not offer relocation, but visa sponsorship is available" yields relocation=not_offered and
visa=confirmed. Evidence quotes are verbatim sentences from the posting.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.intel.text import clause_end, clause_start, dedupe_evidence, evidence, negated_before, snippet
from app.intel.text import field as get_field
from app.models.enums import RelocationStatus, SponsorshipStatus

_I = re.IGNORECASE
_NOT = r"(?:\s*not|n['’]t|['’]t)"


@dataclass(frozen=True)
class Rule:
    rx: re.Pattern[str]
    kind: str  # pos | possible | neg
    strength: int  # 3 explicit, 2 work-rights requirement / indirect, 1 weak
    check_place: bool = False  # work-rights rule: inspect the place that follows


def _r(pattern: str, kind: str, strength: int = 3, check_place: bool = False) -> Rule:
    return Rule(re.compile(pattern, _I), kind, strength, check_place)


# a perk list item: "- Visa sponsorship and relocation package", "• Visa sponsorship", "Visa sponsorship, 30 days PTO"
_PERK = (r"(?:full\s+|complete\s+)?(?:visa|work\s+permit|immigration)\s+(?:sponsorship|support|assistance)\b"
         r"(?!\s+(?:is\s+|will\s+|may\s+|might\s+|could\s+|can\s+)?(?:not|be\s+considered|possible)\b)"
         r"(?!\s*[:\-–]\s*(?:no|none|n/?a|not|unavailable)\b)")

VISA_RULES: list[Rule] = [
    # --- explicit negatives -------------------------------------------------------------------------
    _r(r"\b(?:unable|not\s+able|not\s+in\s+a\s+position)\s+to\s+(?:offer\s+|provide\s+|support\s+|consider\s+)?"
       r"(?:any\s+)?(?:visa\s+|work\s+permit\s+|immigration\s+)?sponsor(?:ship|ing)?\b", "neg"),
    _r(rf"\b(?:can|do|does|are|is|will|would){_NOT}\s+(?:currently\s+|presently\s+|be\s+)?(?:able\s+to\s+)?"
       r"(?:offer\s+|provide\s+|support\s+|consider\s+|accommodate\s+)?(?:any\s+)?(?:visa\s+|work\s+permit\s+|"
       r"immigration\s+|employment\s+)?sponsor(?:ship|s|ing)?\b", "neg"),
    _r(r"\bcannot\s+sponsor\b|\bcan['’]t\s+sponsor\b|\bwon['’]t\s+sponsor\b|\bnot\s+(?:be\s+)?sponsoring\b", "neg"),
    _r(r"\bno\s+(?:visa\s+|work\s+permit\s+|immigration\s+|h-?1b\s+)?sponsorship\b", "neg"),
    _r(r"\b(?:visa\s+|h-?1b\s+)?sponsorship\s+(?:is\s+|will\s+)?not\s+(?:be\s+)?(?:available|provided|offered|possible|"
       r"supported|an\s+option)\b", "neg"),
    _r(r"\bwithout\s+(?:the\s+need\s+for\s+|requiring\s+|needing\s+|any\s+)?(?:current\s+or\s+future\s+|future\s+|"
       r"employer\s+)?(?:visa\s+|employment\s+visa\s+|work\s+permit\s+|immigration\s+)?sponsorship\b", "neg"),
    _r(r"\bnot\s+eligible\s+for\s+(?:visa\s+)?sponsorship\b", "neg"),
    _r(r"\b(?:applicants|candidates|those|individuals)\s+(?:who\s+(?:will\s+)?(?:now\s+or\s+in\s+the\s+future\s+)?"
       r"require|requiring|in\s+need\s+of|needing)\s+(?:visa\s+|work\s+)?sponsorship[^.\n]{0,40}?"
       r"(?:will\s+not|won['’]t|cannot|can['’]t)\s+be\s+considered\b", "neg"),
    _r(r"\b(?:but|though|however)\s+(?:we\s+)?(?:do\s+|can\s+)?not\s+(?:offer\s+|provide\s+)?(?:visa\s+)?sponsorship\b",
       "neg"),
    _r(r"\b(?:visa\s+)?sponsorship(?:\s+available)?\s*[:\-–]\s*(?:no|none|n/a|not\s+available|unavailable|not\s+offered|"
       r"not\s+provided)\b", "neg"),
    # citizenship / clearance / export control
    _r(r"\b(?:us|u\.s\.|uk|eu|canadian|american|british|australian|german|french|dutch)\s+citizens?(?:hip)?\s+"
       r"(?:only|is\s+required|required)\b", "neg"),
    _r(r"\bcitizens\s+only\b|\bcitizenship\s+(?:is\s+)?required\b", "neg"),
    _r(r"\bmust\s+(?:be|hold)\s+(?:a\s+)?(?:u\.?s\.?|uk|british|canadian|american|eu|german|french|australian)\s+"
       r"(?:citizen|national|person|permanent\s+resident|citizenship)\b", "neg"),
    _r(r"\b(?:active|current|valid|existing|eligible\s+for|ability\s+to\s+obtain|able\s+to\s+obtain|obtain\s+and\s+"
       r"maintain|must\s+hold|must\s+have|requires?|required)\s+(?:an?\s+)?(?:(?:ts|ts/sci|top\s+secret|secret|sc|dv|nv1|"
       r"nv2|baseline|public\s+trust|government|security|federal)\s+)+clearance\b", "neg"),
    _r(r"\b(?:security|sc|dv|ts/sci|top\s+secret|secret)\s+clearance\s+(?:is\s+)?(?:required|needed|mandatory|essential)\b",
       "neg"),
    _r(r"\b(?:itar|ear)\b[^.\n]{0,60}\bu\.?s\.?\s+persons?\b|\bu\.?s\.?\s+persons?\b[^.\n]{0,40}\b(?:itar|export)\b",
       "neg"),
    # work-rights requirements
    _r(r"\b(?:must|need\s+to|needs\s+to|required\s+to|should|will\s+need\s+to|have\s+to)\s+(?:already\s+)?"
       r"(?:have|hold|possess)\s+(?:a\s+|the\s+|an\s+)?(?:valid\s+|existing\s+|current\s+|full\s+|permanent\s+|"
       r"unrestricted\s+|legal\s+)*(?:right\s+to\s+work|work(?:ing)?\s+(?:permit|authori[sz]ation|visa|rights)|"
       r"(?:eu\s+)?work\s+permit|residence\s+permit|green\s+card)\b", "neg", 2, True),
    _r(r"\b(?:must|need\s+to|needs\s+to|required\s+to|should|will\s+need\s+to|have\s+to)\s+(?:be\s+)?(?:legally\s+|"
       r"currently\s+|already\s+|fully\s+)*(?:authori[sz]ed|eligible|entitled|permitted|able)\s+to\s+(?:live\s+and\s+)?"
       r"work\s+(?:in|for|within)\b", "neg", 2, True),
    _r(r"\b(?:the\s+)?(?:full\s+|existing\s+|current\s+|valid\s+|legal\s+|permanent\s+)?(?:right|eligibility|"
       r"authori[sz]ation|permission|entitlement)\s+to\s+work\s+in\s+(?:the\s+)?[A-Z][\w.]*(?:\s+[A-Z][\w.]*)?\s+"
       r"(?:is\s+)?(?:required|essential|mandatory|a\s+must|necessary|needed)\b", "neg", 2, True),
    _r(r"\b(?:you|candidates|applicants)\s+(?:will\s+)?(?:need|require)\s+(?:the\s+|a\s+|full\s+|existing\s+)?(?:right|"
       r"authori[sz]ation|permission)\s+to\s+work\s+in\b", "neg", 2, True),
    _r(r"\b(?:eu\s+|valid\s+|existing\s+)?work\s+permit\s+(?:is\s+)?(?:required|mandatory|needed|a\s+must)\b", "neg", 2,
       True),
    _r(r"\bmust\s+(?:already\s+)?(?:be\s+)?(?:based|located|living|residing|resident)\s+in\b", "neg", 2, True),
    _r(r"\b(?:candidates|applicants)\s+(?:already|currently)\s+(?:based|located|living|residing)\s+in\b", "neg", 2, True),
    _r(r"\blocal\s+candidates\s+only\b|\bonly\s+(?:local|in[- ]country)\s+candidates\b", "neg", 2),
    # --- explicit positives --------------------------------------------------------------------------
    _r(r"\b(?:visa|work\s+permit|immigration)\s+sponsorship\s+(?:is\s+|will\s+be\s+)?(?:available|provided|offered|"
       r"included|supported|on\s+offer)\b", "pos"),
    _r(r"\b(?:we|company|they)\s+(?:also\s+)?(?:offer|offers|provide|provides|include|includes)\s+(?:full\s+|complete\s+|"
       r"comprehensive\s+)?(?:visa|work\s+permit|immigration)\s+(?:sponsorship|support|assistance)\b", "pos"),
    _r(r"\b(?:we|company)\s*(?:can|will|do|are\s+able\s+to|['’]ll|['’]re\s+able\s+to|are\s+happy\s+to|are\s+willing\s+to|"
       r"would\s+be\s+happy\s+to|are\s+open\s+to)\s+sponsor\b", "pos"),
    _r(r"\bwe\s+(?:actively\s+)?sponsor\s+(?:visas|work\s+visas|work\s+permits|blue\s+cards?|h-?1b|skilled\s+worker|"
       r"employment\s+visas?|international\s+(?:candidates|hires|talent))\b", "pos"),
    _r(r"\bsponsor(?:s|ing)\s+(?:your\s+|the\s+)?(?:work\s+)?(?:visa|visas|work\s+permit|blue\s+card|h-?1b|skilled\s+"
       r"worker\s+visa)\b", "pos"),
    _r(r"\b(?:full\s+|complete\s+|comprehensive\s+)?(?:visa|immigration|work\s+permit)\s+(?:support|assistance|help)\s+"
       r"(?:is\s+)?(?:available|provided|offered|included)\b", "pos"),
    _r(r"\b(?:visa|immigration|work\s+permit)\s+(?:and|&)\s+relocation\s+(?:support|assistance|package|help)\b", "pos"),
    _r(r"\brelocation\s+(?:and|&)\s+(?:visa|immigration|work\s+permit)\s+(?:support|assistance|sponsorship|help)\b", "pos"),
    _r(r"\b(?:help|support|assist)(?:\s+you)?\s+(?:with|in\s+obtaining|to\s+obtain)\s+(?:your\s+|the\s+|a\s+)?"
       r"(?:visa|work\s+permit|immigration|blue\s+card|residence\s+permit)\b", "pos"),
    _r(r"\b(?:visa|immigration)\s+(?:costs|fees|expenses)\s+(?:are\s+|will\s+be\s+)?(?:covered|paid|reimbursed)\b", "pos"),
    _r(r"\bwe\s+(?:will\s+)?(?:cover|pay\s+for|handle|take\s+care\s+of)\s+(?:all\s+)?(?:the\s+|your\s+)?"
       r"(?:visa|immigration|work\s+permit)\b", "pos"),
    _r(r"\b(?:we\s+are\s+|we['’]re\s+|is\s+an?\s+|as\s+an?\s+)?(?:an?\s+)?(?:ind[- ])?recogni[sz]ed\s+(?:ind\s+)?sponsor\b",
       "pos"),
    _r(r"\b(?:we\s+are\s+|we['’]re\s+)(?:an?\s+)?(?:uk\s+)?(?:licensed|registered|approved)\s+(?:visa\s+)?sponsor\b",
       "pos"),
    _r(r"\b(?:h-?1b|tn|o-?1|l-?1|skilled\s+worker|tier\s+2|global\s+talent|critical\s+skills|blue\s+card)\s+(?:visa\s+)?"
       r"(?:sponsorship|transfers?)\s+(?:is\s+|are\s+)?(?:available|offered|provided|supported)\b", "pos"),
    _r(r"\b(?:open\s+to|willing\s+to)\s+(?:providing\s+|offering\s+)?(?:visa\s+)?sponsor(?:ship|ing)?\b", "pos"),
    _r(r"\b(?:visa\s+)?sponsorship(?:\s+available)?\s*[:\-–]\s*(?:yes|available|provided|offered)\b", "pos"),
    _r(r"\b(?:support|sponsor)\s+(?:your\s+)?(?:eu\s+)?blue\s+card\b|\bblue\s+card\s+(?:support|sponsorship|eligible|"
       r"application)", "pos"),
    _r(r"\b(?:highly[- ]skilled\s+migrant|kennismigrant|knowledge\s+migrant)\s+(?:visa|permit|scheme|program|route|"
       r"sponsorship|status)\b", "pos", 2),
    _r(r"(?m)^[ \t]*(?:[-*•·▪◦‣–]|\d+[.)])[ \t]*" + _PERK + r"(?=[ \t]*(?:$|[,;&(.]|and\b|\+|for\b|to\b|with\b))",
       "pos"),
    _r(r"(?m)^[ \t]*" + _PERK + r"(?=[ \t]*(?:[,;&(]|and\b|\+|for\b|to\b|with\b))", "pos"),
    # --- possible --------------------------------------------------------------------------------------
    _r(r"\b(?:visa\s+)?sponsorship\s+(?:may|might|could|can)\s+be\s+(?:available|possible|considered|offered|provided|"
       r"discussed)\b", "possible", 2),
    _r(r"\b(?:we\s+)?(?:may|might|could)\s+(?:be\s+able\s+to\s+)?(?:offer\s+|provide\s+)?(?:visa\s+)?sponsor(?:ship)?\b",
       "possible", 2),
    _r(r"\b(?:possib(?:le|ility\s+of)|potential(?:ly)?|optional)\s+(?:visa\s+)?sponsorship\b", "possible", 2),
    _r(r"\bvisa\s+sponsorship\s+(?:is\s+)?possible\b", "possible", 2),
    _r(r"\bsponsorship[^.\n]{0,40}\bcase[- ]by[- ]case\b|\bcase[- ]by[- ]case\b[^.\n]{0,40}\bsponsor", "possible", 2),
    _r(r"\bopen\s+to\s+discuss(?:ing)?\s+(?:visa\s+)?sponsorship\b", "possible", 2),
    _r(r"\bsponsorship\s+for\s+(?:the\s+)?(?:right|exceptional|strong|outstanding)\s+candidates?\b", "possible", 2),
    _r(r"\b(?:eu\s+)?blue\s+card\b", "possible", 1),
    _r(r"\b(?:highly[- ]skilled\s+migrants?|kennismigrant)\b", "possible", 1),
]

RELOCATION_RULES: list[Rule] = [
    # negatives
    _r(r"\bno\s+relocation\b", "neg"),
    _r(r"\brelocation\s+(?:is\s+|will\s+)?not\s+(?:be\s+)?(?:offered|provided|available|supported|possible|covered|"
       r"included|an\s+option)\b", "neg"),
    _r(rf"\b(?:do|does|will|can|are|is){_NOT}\s+(?:able\s+to\s+)?(?:offer|provide|support|cover|pay\s+for|assist\s+with|"
       r"help\s+with)\s+(?:any\s+)?relocation\b", "neg"),
    _r(r"\bcannot\s+(?:offer|provide|support|cover|assist\s+with)\s+(?:any\s+)?relocation\b", "neg"),
    _r(r"\b(?:unable|not\s+able|not\s+in\s+a\s+position)\s+to\s+(?:offer|provide|support|cover|assist\s+with)\s+(?:any\s+)?"
       r"relocation\b", "neg"),
    _r(r"\bwithout\s+relocation\b|\bwe\s+(?:do\s+not|don['’]t|cannot|can['’]t)\s+relocate\b", "neg"),
    _r(r"\brelocation(?:\s+(?:assistance|support|package))?\s*[:\-–]\s*(?:no|none|n/a|not\s+available|not\s+offered|"
       r"not\s+provided)\b", "neg"),
    _r(r"\blocal\s+(?:candidates|applicants)\s+only\b", "neg"),
    _r(r"\bmust\s+(?:already\s+)?(?:live|be\s+based|reside|be\s+located|be\s+living)\s+(?:in|within|near)\b", "neg", 2),
    _r(r"\bwithin\s+(?:a\s+)?(?:reasonable\s+)?commut(?:ing|able)\s+distance\b", "neg", 2),
    # hedged statements first, so "relocation support may be available" is not read as an offer
    _r(r"\brelocation(?:\s+(?:package|support|assistance|help|costs?|bonus|allowance))?\s+(?:may|might|could|can)\s+"
       r"be\s+(?:possible|available|considered|offered|provided|discussed|negotiated|supported|arranged|covered)\b",
       "possible"),
    # positives
    _r(r"\brelocation\s+(?:package|support|assistance|bonus|allowance|budget|stipend|benefits?|aid|help|reimbursement|"
       r"grant|services)\b", "pos"),
    _r(r"\brelocation\s+(?:costs?|expenses)\s+(?:are\s+|is\s+|will\s+be\s+)?(?:covered|paid|reimbursed)\b", "pos"),
    _r(r"\b(?:full|generous|comprehensive|competitive|complete|paid|full[- ]service)\s+relocation\b", "pos"),
    _r(r"\b(?:we|company)\s*(?:['’]ll|will|can|also)?\s*(?:help|assist|support)\s+(?:you\s+)?(?:to\s+)?(?:move|relocate|"
       r"with\s+(?:your\s+)?(?:relocation|move|moving))\b", "pos"),
    _r(r"\bwe\s+help\s+(?:you\s+)?(?:move|relocate)\b", "pos"),
    _r(r"\b(?:cover|covers|pay\s+for|pays\s+for|reimburse|reimburses)\s+(?:your\s+|the\s+|all\s+)?(?:relocation|moving)"
       r"(?:\s+costs|\s+expenses)?\b", "pos"),
    _r(r"\brelocation\s+(?:is\s+|will\s+be\s+)?(?:provided|offered|available|covered|included|supported|paid)\b", "pos"),
    _r(r"\b(?:support|help|assistance|assist)\s+(?:with|for)\s+(?:your\s+|the\s+)?(?:relocation|move|moving)\b", "pos"),
    _r(r"\brelocation(?:\s+(?:assistance|support|package))?\s*[:\-–]\s*(?:yes|available|provided|offered|supported|"
       r"included)\b", "pos"),
    _r(r"\b(?:help|support|assist)(?:ing)?\s+(?:you\s+|candidates\s+|people\s+)?(?:to\s+)?relocate\s+to\b", "pos"),
    _r(r"\bmoving\s+(?:costs|expenses|allowance)\s+(?:are\s+|is\s+)?(?:covered|paid|reimbursed|included)\b", "pos"),
    _r(r"\btemporary\s+(?:housing|accommodation)\s+(?:is\s+)?(?:provided|covered|included)\b", "pos"),
    _r(r"\b(?:we|company)\s+(?:offer|offers|provide|provides)\s+(?:a\s+|full\s+|generous\s+)?relocation\b", "pos"),
    _r(r"\brelocate\s+to\s+[A-Z][\w-]+\s+with\s+(?:our\s+)?(?:full\s+)?(?:support|help|assistance)\b", "pos"),
    # possible
    _r(r"\brelocation\s+(?:is\s+)?(?:negotiable|possible|an\s+option|considered|optional|on\s+a\s+case[- ]by[- ]case)\b",
       "possible"),
    _r(r"\b(?:possible|potential|optional)\s+relocation\b", "possible"),
    _r(r"\b(?:willing|happy|ready|able|open)\s+to\s+relocate\b", "possible", 2),
    _r(r"\brelocation\s+candidates\s+(?:are\s+)?(?:welcome|considered|encouraged)\b", "possible"),
    _r(r"\brelocate\s+to\s+(?:beautiful\s+|sunny\s+)?[A-Z][a-zà-ÿ]+", "possible", 2),
]

FUTURE_RELOCATION_RES = [
    re.compile(r"\b(?:option|opportunity|possibility|chance|path)\s+to\s+(?:later\s+|eventually\s+)?(?:relocate|move)\s+"
               r"to\b", _I),
    re.compile(r"\b(?:start|begin|work)\s+(?:working\s+)?remote(?:ly)?\s+(?:initially|at\s+first|until|while|before)\b", _I),
    re.compile(r"\bremote(?:ly)?\s+(?:initially|at\s+first|to\s+start\s+with|until\s+(?:your|the)\s+(?:visa|relocation|"
               r"work\s+permit))\b", _I),
    re.compile(r"\b(?:later|eventually|after\s+(?:the\s+)?(?:probation(?:ary)?(?:\s+period)?|\d+\s+months?|six\s+months|"
               r"a\s+year|one\s+year|the\s+first\s+year))\b[^.\n]{0,60}\b(?:relocat\w*|move\s+to|visa)\b", _I),
    re.compile(r"\b(?:relocat\w+|move\s+to\s+\w+)\b[^.\n]{0,40}\b(?:later\s+on|eventually|in\s+the\s+future|after\s+"
               r"(?:the\s+)?(?:probation\w*|\d+\s+months?|six\s+months|a\s+year|one\s+year))\b", _I),
    re.compile(r"\bwhile\s+(?:we|your)\s+(?:process|obtain|arrange|sort\s+out)\s+(?:your\s+|the\s+)?(?:visa|work\s+permit)",
               _I),
    re.compile(r"\buntil\s+(?:your\s+|the\s+)?(?:visa|work\s+permit)\s+(?:is|has\s+been)\s+(?:approved|granted|ready|"
               r"issued|processed)\b", _I),
    re.compile(r"\b(?:future|eventual|later)\s+(?:relocation|visa\s+sponsorship|sponsorship)\b", _I),
    re.compile(r"\bremote[- ]to[- ](?:relocation|onsite|office)\b", _I),
]

_RESIDENCE_COUNTRY_RE = re.compile(
    r"^\s*(?:(?:in|within|from)\s+)?(?:(?:the\s+)?(?:country|countries|state|location|jurisdiction)\s+(?:where|"
    r"in\s+which|you)|(?:your|their)\s+(?:country|state|current\s+location|location|place)\s+of\s+residence|"
    r"(?:your|their)\s+(?:home\s+)?(?:country|location)\b)", _I)
_ROLE_SPECIFIC_RE = re.compile(r"\bfor\s+(?:this|the)\s+(?:role|position|job|opening)\b", _I)


@dataclass
class _Hit:
    kind: str
    strength: int
    start: int
    end: int
    quote: str
    role_specific: bool = False


def _place_ok(text: str, end: int, job_countries: list[str]) -> bool:
    """For work-rights rules: False when the requirement is harmless for a Pakistan-based candidate."""
    from app.intel.geo import places_in_text  # local import (geo imports this module lazily)

    frag = text[end : end + 90]
    m = re.search(r"[.;\n]", frag)
    if m:
        frag = frag[: m.start()]
    if _RESIDENCE_COUNTRY_RE.search(frag):
        return False  # "authorised to work in the country where you live" is satisfiable from Pakistan
    countries, regions, _ = places_in_text(frag)
    if "PK" in countries or "south_asia" in regions or "asia" in regions:
        return False
    if not countries and not regions and job_countries == ["PK"]:
        return False
    return True


def _scan(text: str, rules: list[Rule], job_countries: list[str]) -> list[_Hit]:
    hits: list[_Hit] = []
    taken: list[tuple[int, int]] = []
    for rule in rules:
        for m in rule.rx.finditer(text):
            s, e = m.start(), m.end()
            if any(s < te and e > ts for ts, te in taken):
                continue  # already explained by an earlier (more specific) rule
            kind = rule.kind
            if kind in ("pos", "possible") and negated_before(text, s):
                # "no relocation package", "we cannot offer visa sponsorship"
                pre = text[clause_start(text, s):s]
                if re.search(r"\bif\s+you\b|\bwhether\b|\?", pre):
                    continue
                kind = "neg"
            if kind == "neg" and rule.check_place and not _place_ok(text, e, job_countries):
                continue
            # questions in application forms ("Will you require sponsorship?") are not statements
            ce = clause_end(text, e)
            if ce < len(text) and text[ce:ce + 1] == "?" or text[e:ce].rstrip().endswith("?"):
                continue
            sentence = snippet(text, s, e)
            hits.append(_Hit(kind, rule.strength, s, e, sentence, bool(_ROLE_SPECIFIC_RE.search(sentence))))
            taken.append((s, e))
    hits.sort(key=lambda h: h.start)
    return hits


def _aggregate(hits: list[_Hit], confirmed: Any, possible: Any, negative: Any, unknown: Any) -> tuple[Any, list[dict]]:
    pos = [h for h in hits if h.kind == "pos"]
    poss = [h for h in hits if h.kind == "possible"]
    neg = [h for h in hits if h.kind == "neg"]
    strong_pos = [h for h in pos if h.strength >= 3]
    strong_neg = [h for h in neg if h.strength >= 3]

    def ev(hs: list[_Hit]) -> list[dict]:
        return dedupe_evidence((evidence(h.quote, "description") for h in hs), 4)

    if strong_pos and strong_neg:
        if any(h.role_specific for h in strong_neg) and not any(h.role_specific for h in strong_pos):
            return negative, ev(strong_neg + strong_pos)
        if any(h.role_specific for h in strong_pos) and not any(h.role_specific for h in strong_neg):
            return confirmed, ev(strong_pos + strong_neg)
        return possible, ev(strong_pos + strong_neg)  # contradictory posting
    if strong_pos or (pos and not neg):
        return confirmed, ev(pos)
    if strong_neg:
        return negative, ev(strong_neg)
    if neg and not poss:
        return negative, ev(neg)
    if poss and neg:
        strongest_neg = max(h.strength for h in neg)
        strongest_poss = max(h.strength for h in poss)
        if strongest_neg >= strongest_poss:
            return negative, ev(neg + poss)
        return possible, ev(poss + neg)
    if poss:
        return possible, ev(poss)
    return unknown, []


def extract_visa(text: str | None, job: Any = None) -> tuple[SponsorshipStatus, list[dict]]:
    """Visa sponsorship status stated in the posting (``job`` gives location context, may be None)."""
    if not text:
        return SponsorshipStatus.UNKNOWN, []
    countries = list(get_field(job, "countries") or [])
    hits = _scan(text, VISA_RULES, countries)
    return _aggregate(hits, SponsorshipStatus.CONFIRMED, SponsorshipStatus.POSSIBLE, SponsorshipStatus.NOT_OFFERED,
                      SponsorshipStatus.UNKNOWN)


def extract_relocation(text: str | None) -> tuple[RelocationStatus, list[dict]]:
    if not text:
        return RelocationStatus.UNKNOWN, []
    hits = _scan(text, RELOCATION_RULES, [])
    return _aggregate(hits, RelocationStatus.CONFIRMED, RelocationStatus.POSSIBLE, RelocationStatus.NOT_OFFERED,
                      RelocationStatus.UNKNOWN)


def extract_future_relocation(text: str | None) -> list[dict]:
    """Evidence that a remote start may later turn into relocation / sponsorship (remote_to_relocation)."""
    if not text:
        return []
    out = []
    for rx in FUTURE_RELOCATION_RES:
        for m in rx.finditer(text):
            if negated_before(text, m.start(), 30):
                continue
            out.append(evidence(snippet(text, m.start(), m.end()), "description"))
    return dedupe_evidence(out, 3)


def register_adjustment(
    status: SponsorshipStatus,
    ev: list[dict],
    register: dict[str, Any] | None,
    relocation: RelocationStatus,
    country: str,
) -> tuple[SponsorshipStatus, list[dict]]:
    """Combine posting evidence with an official sponsor-register hit for ``country`` (GB/NL).

    licensed + relocation language ⇒ likely; licensed alone ⇒ possible. Explicit posting statements win.
    """
    if not register or not register.get("licensed"):
        return status, ev
    if status not in (SponsorshipStatus.UNKNOWN, SponsorshipStatus.POSSIBLE):
        return status, ev
    name = register.get("matched_name") or ""
    routes = ", ".join(register.get("routes") or [])[:120]
    reg_name = "UK Home Office register of licensed sponsors" if country == "GB" else "IND public register (NL)"
    reg_ev = evidence(f"{name}{' — ' + routes if routes else ''}", f"register:{country}", register.get("source_url"))
    reg_ev["detail"] = f"Listed on the {reg_name}"
    if relocation in (RelocationStatus.CONFIRMED, RelocationStatus.POSSIBLE):
        return SponsorshipStatus.LIKELY, [*ev, reg_ev]
    return SponsorshipStatus.POSSIBLE, [*ev, reg_ev]
