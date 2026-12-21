"""Seniority (title first, description fallback), years-of-experience requirements and education requirements."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.intel.text import clause_start, sentence_bounds, snippet
from app.models.enums import Seniority

_I = re.IGNORECASE

# ordered: first match wins (most specific first)
_TITLE_RULES: list[tuple[Seniority, re.Pattern[str]]] = [
    (Seniority.MANAGER, re.compile(r"\b(?:head\s+of|director|vp|vice\s+president|chief|cto|cio|cpo|"
                                   r"(?:engineering|software|technical|development|r&d|ai|ml|data)\s+manager|"
                                   r"manager,?\s+(?:engineering|software|ai|ml|data))\b", _I)),
    (Seniority.PRINCIPAL, re.compile(r"\b(?:principal|distinguished|fellow|chief\s+architect)\b", _I)),
    (Seniority.STAFF, re.compile(r"\b(?:senior\s+staff|staff)\b", _I)),
    (Seniority.LEAD, re.compile(r"\b(?:lead|tech\s+lead|team\s+lead|leader)\b", _I)),
    (Seniority.INTERN, re.compile(r"\b(?:intern|internship|werkstudent|working\s+student|apprentice|co-?op|trainee)\b", _I)),
    (Seniority.SENIOR, re.compile(r"\b(?:senior|sr\.?|snr|iii|iv|l5|l6|level\s+(?:3|iii))\b", _I)),
    (Seniority.JUNIOR, re.compile(r"\b(?:junior|jr\.?|entry[- ]level|graduate|new\s+grad|associate|i|l3|level\s+(?:1|i))\b"
                                  r"(?!\s*/)", _I)),
    (Seniority.MID, re.compile(r"\b(?:mid(?:[- ]level)?|intermediate|ii|l4|level\s+(?:2|ii)|experienced)\b", _I)),
]
_DESC_RULES: list[tuple[Seniority, re.Pattern[str]]] = [
    (Seniority.SENIOR, re.compile(r"\b(?:senior[- ]level|as\s+a\s+senior\s+\w+|seniority\s*:\s*senior)\b", _I)),
    (Seniority.MID, re.compile(r"\b(?:mid[- ]level|seniority\s*:\s*mid|intermediate[- ]level)\b", _I)),
    (Seniority.JUNIOR, re.compile(r"\b(?:entry[- ]level|junior[- ]level|seniority\s*:\s*(?:junior|entry))\b", _I)),
    (Seniority.STAFF, re.compile(r"\bstaff[- ]level\b", _I)),
]


def seniority_from_title(title: str | None) -> Seniority:
    if not title:
        return Seniority.UNKNOWN
    t = title.replace("Sr.", "Senior ").replace("Jr.", "Junior ")
    # "Associate Director" is a manager; "Software Engineer I" is junior; "AI/ML" must not read as "I"
    for level, rx in _TITLE_RULES:
        for m in rx.finditer(t):
            word = m.group(0)
            if word.lower() == "i" and (not word.isupper() or not re.search(r"(?i:engineer|developer|scientist|sde|"
                                                                            r"analyst)\s+I\s*$|\bI\s*[,(-]", t)):
                continue
            if word.lower() in ("ii", "iii", "iv") and not word.isupper():
                continue
            if level == Seniority.LEAD and re.search(r"\blead(?:s|ing)?\s+(?:generation|gen)\b", t, _I):
                continue
            return level
    return Seniority.UNKNOWN


def detect_seniority(title: str | None, description: str | None = None,
                     years_min: float | None = None) -> Seniority:
    level = seniority_from_title(title)
    if level != Seniority.UNKNOWN:
        return level
    desc = description or ""
    for lvl, rx in _DESC_RULES:
        if rx.search(desc):
            return lvl
    if years_min is not None:
        if years_min <= 1:
            return Seniority.JUNIOR
        if years_min <= 4:
            return Seniority.MID
        if years_min <= 7:
            return Seniority.SENIOR
        return Seniority.STAFF
    return Seniority.UNKNOWN


# ---------------------------------------------------------------------------------------------
# years of experience
# ---------------------------------------------------------------------------------------------

_WORDNUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
            "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "a couple of": 2, "couple of": 2}
_N = r"(?:\d{1,2}(?:\.\d)?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|a\s+couple\s+of)"
_YEARS = r"(?:\+\s*)?(?:years?|yrs?|yoe)\b"
_EXP_CTX = re.compile(r"^[^.\n;]{0,70}?\b(?:experience|exp\b|working|work|engineering|development|developing|building|"
                      r"industry|professional|hands[- ]on|commercial|production|programming|coding|in\s+(?:a|an|the)?\s*"
                      r"\w+|with\s+\w+|as\s+an?\b|of\s+(?:relevant|professional|industry|software|backend|ml|ai))",
                      _I)
_EXP_BEFORE = re.compile(r"\b(?:experience|exp)\s*(?:of|:|-|–|required\s*:?)?\s*$", _I)
_NOT_EXP = re.compile(r"\b(?:ago|old|founded|history|track\s+record|in\s+business|since|company|we['’]ve\s+been|"
                      r"we\s+have\s+been|existence|anniversary|vesting|vest|contract|warranty|growth|journey|"
                      r"next|past|last|within|runway|cliff|term)\b", _I)
_PREFERRED = re.compile(r"\b(?:preferred|nice\s+to\s+have|a\s+plus|bonus|ideally|desirable|advantage|is\s+a\s+plus)\b",
                        _I)
_RANGE_RE = re.compile(rf"\b(?P<a>{_N})\s*(?:-|–|—|to)\s*(?P<b>{_N})\s*{_YEARS}", _I)
_PLUS_RE = re.compile(rf"\b(?P<a>{_N})\s*(?:\(\s*\d{{1,2}}\s*\)\s*)?(?P<plus>\+|\s*or\s+more|\s*plus)?\s*{_YEARS}", _I)
_MIN_PREFIX = re.compile(r"\b(?:at\s+least|minimum\s+(?:of\s+)?|min\.?\s+|a\s+minimum\s+of|no\s+less\s+than|"
                         r"more\s+than|over|in\s+excess\s+of|upwards\s+of)\s*$", _I)


@dataclass
class YearsReq:
    min: float | None
    max: float | None
    quote: str | None
    preferred_min: float | None = None


def _num(tok: str) -> float:
    t = re.sub(r"\s+", " ", tok.lower().strip())
    if t in _WORDNUM:
        return float(_WORDNUM[t])
    return float(t)


def extract_years_experience(text: str | None) -> YearsReq:
    """Required years of experience: "3+ years", "5-7 years", "at least 4 years", "minimum of 6 years".

    Ignores unrelated "years" (company age, vesting, contract length). Preferred-only mentions don't raise the
    minimum. With several requirements the binding (largest) required minimum is returned.
    """
    if not text:
        return YearsReq(None, None, None)
    found: list[tuple[float, float | None, bool, str]] = []
    taken: list[tuple[int, int]] = []
    for rx, is_range in ((_RANGE_RE, True), (_PLUS_RE, False)):
        for m in rx.finditer(text):
            s, e = m.start(), m.end()
            if any(s < te and e > ts for ts, te in taken):
                continue
            after = text[e : e + 90]
            before = text[max(clause_start(text, s, 60), s - 60) : s]
            if not (_EXP_CTX.match(after) or _EXP_BEFORE.search(before)):
                continue
            window = before[-40:] + text[s:e] + after[:40]
            if _NOT_EXP.search(window) and not re.search(r"\bexperience\b", text[s : e + 40], _I):
                continue
            try:
                a = _num(m.group("a"))
                b = _num(m.group("b")) if is_range else None
            except ValueError:
                continue
            if a > 25 or (b is not None and (b > 30 or b < a)):
                continue
            sb, se = sentence_bounds(text, s, e)
            preferred = bool(_PREFERRED.search(text[sb:se]))
            found.append((a, b, preferred, snippet(text, s, e)))
            taken.append((s, e))
    if not found:
        return YearsReq(None, None, None)
    required = [f for f in found if not f[2]]
    pref = [f for f in found if f[2]]
    if required:
        best = max(required, key=lambda f: f[0])
        return YearsReq(best[0], best[1], best[3], max((p[0] for p in pref), default=None))
    best = min(pref, key=lambda f: f[0])
    return YearsReq(None, None, best[3], best[0])


# ---------------------------------------------------------------------------------------------
# education
# ---------------------------------------------------------------------------------------------

_EDU_LEVELS = [
    ("phd", re.compile(r"\b(?:ph\.?\s?d\.?|doctorate|doctoral\s+degree|dphil)\b", _I)),
    ("masters", re.compile(r"\b(?:master['’]?s?(?:\s+degree)?|m\.?\s?sc\.?|m\.?s\.?\s+(?:in|degree)|msc|meng|mba|"
                           r"graduate\s+degree)\b", _I)),
    ("bachelors", re.compile(r"\b(?:bachelor['’]?s?(?:\s+degree)?|b\.?\s?sc\.?|b\.?s\.?\s+(?:in|degree)|bsc|beng|"
                             r"b\.?tech|B\.?S\.?c?(?=\s*[,/]|\s+or\b)|undergraduate\s+degree|university\s+degree|college\s+degree|degree\s+in\s+"
                             r"(?:computer|software|engineering|mathematics|math|ai|artificial|data|statistics|physics))\b",
                             _I)),
]
_EDU_OPTIONAL = re.compile(r"\b(?:preferred|or\s+equivalent(?:\s+(?:practical\s+)?experience)?|a\s+plus|nice\s+to\s+have|"
                           r"bonus|ideally|not\s+required|desirable|advantage|or\s+similar\s+experience)\b", _I)


@dataclass
class EducationReq:
    level: str | None  # phd | masters | bachelors | None
    required: bool
    quote: str | None

    @property
    def label(self) -> str | None:
        if not self.level:
            return None
        name = {"phd": "PhD", "masters": "Master's degree", "bachelors": "Bachelor's degree"}[self.level]
        return f"{name} ({'required' if self.required else 'preferred'})"


def extract_education(text: str | None) -> EducationReq:
    """Highest *required* degree (a required PhD outranks a preferred one)."""
    if not text:
        return EducationReq(None, False, None)
    results: list[EducationReq] = []
    for level, rx in _EDU_LEVELS:
        for m in rx.finditer(text):
            sb, se = sentence_bounds(text, m.start(), m.end())
            sentence = text[sb:se]
            if level == "masters" and re.search(r"\bmaster\s+(?:data|branch|node|plan|class)\b", sentence, _I):
                continue
            optional = bool(_EDU_OPTIONAL.search(sentence))
            # "BS, MS or PhD" → the lowest listed degree is the requirement
            if level in ("phd", "masters") and re.search(r"\b(?:bachelor|b\.?s\.?c?|bsc)\b[^.\n]{0,40}\bor\b", sentence, _I):
                optional = True
            results.append(EducationReq(level, not optional, snippet(text, m.start(), m.end())))
            break
    if not results:
        return EducationReq(None, False, None)
    order = {"phd": 3, "masters": 2, "bachelors": 1}
    required = [r for r in results if r.required]
    if required:
        return max(required, key=lambda r: order[r.level or ""])
    return max(results, key=lambda r: order[r.level or ""])
