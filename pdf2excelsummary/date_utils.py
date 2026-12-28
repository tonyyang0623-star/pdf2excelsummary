"""Date parsing and normalization utilities (ROC/Taiwanese & Gregorian)."""

from __future__ import annotations

import re
from datetime import date

_FULLWIDTH_TRANS = str.maketrans(
    "０１２３４５６７８９／－．（）　：",
    "0123456789/-.() :",
)

_CN_DIGITS: dict[str, int] = {
    "零": 0,
    "〇": 0,
    "○": 0,
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "壹": 1,
    "貳": 2,
    "參": 3,
    "肆": 4,
    "伍": 5,
    "陸": 6,
    "柒": 7,
    "捌": 8,
    "玖": 9,
}

_CN_NUM_CHARS = "零〇○一二三四五六七八九十百壹貳參肆伍陸柒捌玖拾佰"
_MONTH_NAMES = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}

_ROC_CN_RE = re.compile(
    rf"(?:中\s*華\s*民\s*國|民\s*國)?\s*([{_CN_NUM_CHARS}]{{2,6}})\s*年\s*([{_CN_NUM_CHARS}]{{1,3}})\s*月\s*([{_CN_NUM_CHARS}]{{1,3}})\s*日?"
)
_ROC_EXPLICIT_RE = re.compile(
    r"(?:中\s*華\s*民\s*國|民\s*國|ROC|R\.O\.C\.)\s*(\d{2,3})\s*(?:年|[./-])\s*(\d{1,2})\s*(?:月|[./-])\s*(\d{1,2})\s*日?"
)
_GREGORIAN_RE = re.compile(
    r"(?<!\d)(19\d{2}|20\d{2}|21\d{2})\s*(?:年|[./-])\s*(\d{1,2})\s*(?:月|[./-])\s*(\d{1,2})\s*日?"
)
_ROC_NUMERIC_RE = re.compile(
    r"(?<!\d)(\d{2,3})\s*(?:年|[./-])\s*(\d{1,2})\s*(?:月|[./-])\s*(\d{1,2})\s*日?"
)
_EN_DATE_RE = re.compile(
    r"\b([A-Za-z]+)\s+(\d{1,2}),?\s+(19\d{2}|20\d{2}|21\d{2})\b"
)

_SINGLE_DATE_TOKEN_PATTERN = (
    rf"(?:(?:中\s*華\s*民\s*國|民\s*國)\s*)?"
    rf"(?:\d{{2,4}}|[{_CN_NUM_CHARS}]{{2,6}})\s*(?:年|[./-])\s*"
    rf"(?:\d{{1,2}}|[{_CN_NUM_CHARS}]{{1,3}})\s*(?:月|[./-])\s*"
    rf"(?:\d{{1,2}}|[{_CN_NUM_CHARS}]{{1,3}})\s*日?"
)
_DATE_RANGE_RE = re.compile(
    rf"({_SINGLE_DATE_TOKEN_PATTERN})\s*(?:起\s*)?(?:至|到|~|～|—|–|-)\s*({_SINGLE_DATE_TOKEN_PATTERN})(?:\s*止)?"
)


def _normalize_width(text: str) -> str:
    return text.translate(_FULLWIDTH_TRANS).strip()


def _parse_cn_number(token: str) -> int | None:
    s = token.strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)

    # Positional style (e.g., 一一五 -> 115, 二〇二六 -> 2026)
    if "十" not in s and "拾" not in s and "百" not in s and "佰" not in s:
        digits: list[str] = []
        for ch in s:
            val = _CN_DIGITS.get(ch)
            if val is None:
                return None
            digits.append(str(val))
        return int("".join(digits)) if digits else None

    total = 0
    current = 0
    for ch in s:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch in ("百", "佰"):
            total += (current or 1) * 100
            current = 0
        elif ch in ("十", "拾"):
            total += (current or 1) * 10
            current = 0
        else:
            return None
    return total + current


def _safe_iso_date(year: int, month: int, day: int) -> str:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return ""


def normalize_date(raw: str) -> str:
    """Convert a Taiwanese ROC or Gregorian date string into ISO YYYY-MM-DD.

    Returns an empty string when no valid date can be parsed.
    """
    if not raw:
        return ""
    text = _normalize_width(str(raw))
    if not text:
        return ""

    # Already ISO YYYY-MM-DD
    m = re.fullmatch(r"(19\d{2}|20\d{2}|21\d{2})-(\d{2})-(\d{2})", text)
    if m:
        return _safe_iso_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    # Explicit ROC prefix with Arabic digits
    m = _ROC_EXPLICIT_RE.search(text)
    if m:
        roc_y, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= roc_y <= 300:
            iso = _safe_iso_date(roc_y + 1911, month, day)
            if iso:
                return iso

    # Gregorian Arabic digits (check before generic ROC numeric so 2026 doesn't match 026)
    m = _GREGORIAN_RE.search(text)
    if m:
        iso = _safe_iso_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if iso:
            return iso

    # ROC or Gregorian Chinese-numeral date (e.g., 一百一十五年三月一日 / 二〇二六年三月一日)
    m = _ROC_CN_RE.search(text)
    if m:
        y = _parse_cn_number(m.group(1))
        mo = _parse_cn_number(m.group(2))
        d = _parse_cn_number(m.group(3))
        if y is not None and mo is not None and d is not None:
            if 1 <= y <= 300:
                iso = _safe_iso_date(y + 1911, mo, d)
                if iso:
                    return iso
            elif 1900 <= y <= 2199:
                iso = _safe_iso_date(y, mo, d)
                if iso:
                    return iso

    # Generic 2-3 digit ROC numeric date (e.g., 115年3月1日 or 115/03/01)
    m = _ROC_NUMERIC_RE.search(text)
    if m:
        roc_y, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 50 <= roc_y <= 250:
            iso = _safe_iso_date(roc_y + 1911, month, day)
            if iso:
                return iso

    # English format (e.g., March 1, 2026)
    m = _EN_DATE_RE.search(text)
    if m:
        month_num = _MONTH_NAMES.get(m.group(1).lower())
        if month_num:
            iso = _safe_iso_date(int(m.group(3)), month_num, int(m.group(2)))
            if iso:
                return iso

    return ""


def extract_date_range(text: str) -> tuple[str, str]:
    """Extract (start_iso, end_iso) from a text snippet containing a date range."""
    if not text:
        return "", ""
    norm = _normalize_width(text)
    for match in _DATE_RANGE_RE.finditer(norm):
        start_iso = normalize_date(match.group(1))
        end_iso = normalize_date(match.group(2))
        if start_iso and end_iso:
            return start_iso, end_iso
    return "", ""


def build_date_search_variants(iso_date: str) -> list[str]:
    """Generate common ROC and Gregorian surface strings for locating an ISO date in PDF text."""
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", iso_date.strip())
    if not m:
        return [iso_date] if iso_date.strip() else []
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    roc_y = y - 1911
    variants = [
        f"{y}-{mo:02d}-{d:02d}",
        f"{y}/{mo:02d}/{d:02d}",
        f"{y}/{mo}/{d}",
        f"{y}.{mo:02d}.{d:02d}",
        f"{y}.{mo}.{d}",
        f"{y}年{mo}月{d}日",
        f"{y}年{mo:02d}月{d:02d}日",
    ]
    if 1 <= roc_y <= 300:
        variants.extend(
            [
                f"{roc_y}年{mo}月{d}日",
                f"{roc_y}年{mo:02d}月{d:02d}日",
                f"{roc_y}/{mo:02d}/{d:02d}",
                f"{roc_y}/{mo}/{d}",
                f"{roc_y}.{mo:02d}.{d:02d}",
                f"{roc_y}.{mo}.{d}",
                f"{roc_y}-{mo:02d}-{d:02d}",
            ]
        )
    return variants
