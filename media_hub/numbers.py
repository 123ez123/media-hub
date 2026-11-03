"""数字核对。忽略链接里的数字，整数必须整段相等，并认常见中英单位。"""

from __future__ import annotations

import re

LINK_RE = re.compile(r"https?://[^\s<>\]\)\"']+")
NUM_RE = re.compile(r"\d+(?:\.\d+)?")

_WORD_VALUES = [
    ("seventeen", 17),
    ("thirteen", 13),
    ("fourteen", 14),
    ("eighteen", 18),
    ("nineteen", 19),
    ("fifteen", 15),
    ("sixteen", 16),
    ("twelve", 12),
    ("eleven", 11),
    ("twenty", 20),
    ("thirty", 30),
    ("forty", 40),
    ("fifty", 50),
    ("sixty", 60),
    ("seventy", 70),
    ("eighty", 80),
    ("ninety", 90),
    ("three", 3),
    ("eight", 8),
    ("seven", 7),
    ("four", 4),
    ("five", 5),
    ("nine", 9),
    ("one", 1),
    ("two", 2),
    ("six", 6),
    ("ten", 10),
]
_WORD_RE = re.compile(
    r"(?i)\b(" + "|".join(word for word, _value in _WORD_VALUES) + r")(?:[\s-]?fold|[\s-]?times)?\b"
)
_WORD_MAP = {word: value for word, value in _WORD_VALUES}
_SCALES = {
    "亿": 1e8,
    "万": 1e4,
    "千": 1e3,
    "b": 1e9,
    "bn": 1e9,
    "billion": 1e9,
    "m": 1e6,
    "million": 1e6,
    "k": 1e3,
    "thousand": 1e3,
}


class Quantity:
    def __init__(self, raw: float, canonical: float, kind: str, unit: str, display: str):
        self.raw = raw
        self.canonical = canonical
        self.kind = kind
        self.unit = unit
        self.display = display


def mask_urls(text: str) -> str:
    return LINK_RE.sub(lambda match: " " * len(match.group(0)), text or "")


def number_tokens(text: str) -> list[str]:
    return [match.group(0) for match in NUM_RE.finditer(mask_urls(text))]


def number_issues(text: str, corpus: str) -> list[str]:
    """返回对不上资料的数字。链接里的数字不算。17 不能靠 17.5 蒙混过关。"""
    masked = mask_urls(text)
    corpus_masked = mask_urls(corpus)
    allowed = set(number_tokens(corpus_masked))
    known = quantities(corpus_masked)
    bad: list[str] = []
    for match in NUM_RE.finditer(masked):
        token = match.group(0)
        if ignorable_number(masked, match):
            continue
        if token in allowed:
            continue
        qty = quantity_at(masked, match)
        if any(compatible(qty, other) for other in known):
            continue
        bad.append(token)
    for qty in word_quantities(masked):
        if any(compatible(qty, other) for other in known):
            continue
        bad.append(qty.display)
    return bad


def ignorable_number(text: str, match: re.Match) -> bool:
    """列表序号、标题编号、引用里的日期和年份，不当成需要出处的数字。"""
    token = match.group(0)
    line_start = text.rfind("\n", 0, match.start()) + 1
    line_end = text.find("\n", match.end())
    if line_end < 0:
        line_end = len(text)
    prefix = text[line_start : match.start()]
    suffix = text[match.end() : line_end]
    if re.fullmatch(r"[ \t]*", prefix) and re.match(r"[.、．)]([ \t]|$)", suffix):
        return True
    if re.fullmatch(r"[ \t]*#{1,6}[ \t]+", prefix) and re.match(r"([.、．)]|[ \t]|$)", suffix):
        return True
    if _part_of_date(text, match):
        return True
    if len(token) == 4 and re.fullmatch(r"(19|20)\d{2}", token) and not re.match(
        r"\s*(亿|万|千|倍|%|％)", text[match.end() : match.end() + 4]
    ):
        ctx = text[max(0, match.start() - 24) : match.end() + 6]
        if re.search(r"原文|出处|引自|参见|来源|cited|citation", ctx) or re.match(
            r"\s*[)）年]", text[match.end() : match.end() + 2]
        ):
            return True
    return False


def _part_of_date(text: str, match: re.Match) -> bool:
    start = max(0, match.start() - 12)
    window = text[start : match.end() + 12]
    return bool(
        re.search(r"(19|20)\d{2}[-/.年]\d{1,2}", window)
        or re.search(r"\d{1,2}月\d{0,2}", window)
        or re.search(r"\d{4}年", window)
    )


def quantities(text: str) -> list[Quantity]:
    found = [quantity_at(text, match) for match in NUM_RE.finditer(text or "")]
    found.extend(word_quantities(text or ""))
    return found


def quantity_at(text: str, match: re.Match) -> Quantity:
    token = match.group(0)
    prefix = text[max(0, match.start() - 2) : match.start()]
    suffix = text[match.end() : match.end() + 24]
    money = "$" in prefix or "＄" in prefix or "¥" in prefix
    unit = ""
    parsed = re.match(r"\s*(亿|万|千|倍|小时|分钟|%|％|美元|美金|元)", suffix)
    if parsed:
        unit = parsed.group(1)
    else:
        parsed = re.match(r"\s*(bn|billion|million|thousand|fold|times|[BbMmKkXx])\b", suffix)
        if parsed:
            unit = _latin_unit(parsed.group(1))
    raw = float(token)
    kind, canonical = _classify(raw, unit, money or unit in {"美元", "美金"})
    return Quantity(raw, canonical, kind, unit, token)


def word_quantities(text: str) -> list[Quantity]:
    found = []
    for match in _WORD_RE.finditer(text or ""):
        word = match.group(1).lower()
        raw = float(_WORD_MAP[word])
        full = match.group(0).lower()
        if "fold" in full or "times" in full:
            found.append(Quantity(raw, raw, "multiple", "fold", match.group(0)))
        else:
            found.append(Quantity(raw, raw, "number", "", match.group(0)))
    return found


def compatible(left: Quantity, right: Quantity) -> bool:
    if left.kind == "multiple" and right.kind == "multiple":
        return abs(left.raw - right.raw) < 1e-6
    if left.kind == "time" and right.kind == "time" and left.unit == right.unit:
        return abs(left.raw - right.raw) < 1e-6
    if left.kind == "percent" and right.kind == "percent":
        return abs(left.raw - right.raw) < 1e-6
    if left.kind in {"count", "money"} and right.kind in {"count", "money"}:
        scale = max(abs(left.canonical), 1.0)
        return abs(left.canonical - right.canonical) <= scale * 1e-6
    if left.kind == "number" and right.kind == "number":
        return abs(left.raw - right.raw) < 1e-9
    return False


def _latin_unit(token: str) -> str:
    lower = token.lower()
    if token in {"B", "b"}:
        return "b"
    if token in {"M", "m"}:
        return "m"
    if token in {"K", "k"}:
        return "k"
    if token in {"X", "x"}:
        return "x"
    return lower


def _classify(raw: float, unit: str, money: bool) -> tuple[str, float]:
    if unit in {"倍", "x", "fold", "times"}:
        return "multiple", raw
    if unit in {"小时", "分钟"}:
        return "time", raw
    if unit in {"%", "％"}:
        return "percent", raw
    if unit in _SCALES:
        kind = "money" if money else "count"
        return kind, raw * _SCALES[unit]
    if unit in {"美元", "美金", "元"} or money:
        return "money", raw
    return "number", raw
