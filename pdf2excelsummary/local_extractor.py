"""Local heuristic rule-based contract field extractor ($0, 100% offline)."""

from __future__ import annotations

import re

from .bbox_locator import locate_field_bboxes
from .date_utils import extract_date_range, normalize_date
from .models import (
    CONTRACT_FIELDS,
    DATE_FIELD_KEYS,
    FIELD_LABEL_MAP,
    FieldValue,
    PageExtractResult,
)

LOW_CONF_THRESHOLD = 0.80

_CONTRACT_TYPE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("保密協議(NDA)", ("保密協議", "保密契約", "保密合約", "non-disclosure", "nda")),
    ("租賃合約", ("租賃", "租約", "承租", "出租", "lease")),
    ("採購合約", ("採購", "買賣", "購置", "訂購", "purchase")),
    ("委外／承攬合約", ("委外", "承攬", "專案開發", "系統建置", "工程合約", "outsourcing")),
    ("維護／服務合約", ("維護", "保養", "技術支援", "顧問服務", "服務合約", "服務契約", "sla", "service agreement")),
    ("經銷／代理合約", ("經銷", "代理", "distribution", "agency")),
    ("勞動／聘僱合約", ("勞動契約", "聘僱", "僱傭", "employment")),
    ("合作協議", ("合作協議", "策略聯盟", "mou", "意向書", "合作備忘錄")),
)

_CONTRACT_NO_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:合約編號|契約編號|合約案號|契約案號|案號|文件編號|Contract\s*No\.?|Agreement\s*No\.?)\s*[：:]\s*([A-Za-z0-9][A-Za-z0-9\-_/.]{2,40})",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:合約編號|契約編號|合約案號|契約案號|案號|Contract\s*No\.?|Agreement\s*No\.?)\s+([A-Za-z0-9][A-Za-z0-9\-_/.]{2,40})",
        re.IGNORECASE,
    ),
    re.compile(r"(?:編號)\s*[：:]\s*([A-Za-z0-9][A-Za-z0-9\-_/.]{3,40})"),
)

_TITLE_KEYWORD_RE = re.compile(
    r"(合約書|契約書|協議書|備忘錄|委託書|租約|合約|契約|Agreement|Contract|NDA)",
    re.IGNORECASE,
)

_PARTY_A_RE = re.compile(
    r"(?:甲方(?:\s*[（(][^）)]{0,12}[）)])?|委託人|定作人|出租人|買方|揭露方)\s*[：:]\s*([^\n]{2,60})"
)
_PARTY_B_RE = re.compile(
    r"(?:乙方(?:\s*[（(][^）)]{0,12}[）)])?|受託人|承攬人|承租人|賣方|收受方)\s*[：:]\s*([^\n]{2,60})"
)
_PARTY_A_INLINE_RE = re.compile(r"立合約書人\s*[：:]?\s*([^\n（(]{2,40}?)\s*[（(]以下簡稱甲方[）)]")
_PARTY_B_INLINE_RE = re.compile(r"(?:與|及|暨)\s*([^\n（(]{2,40}?)\s*[（(]以下簡稱乙方[）)]")

_TAX_ID_LABELED_RE = re.compile(r"(?:統一編號|統編|稅籍編號|Tax\s*ID)\s*[：:]?\s*(\d{8})", re.IGNORECASE)
_SIGN_DATE_RE = re.compile(
    r"(?:簽約日期|立約日期|簽署日期|訂約日期|立合約書日期|Date\s*of\s*Signing)\s*[：:]?\s*([^\n]{6,35})",
    re.IGNORECASE,
)
_DATE_LINE_RE = re.compile(
    r"(?:中\s*華\s*民\s*國|民\s*國)\s*[\d一二三四五六七八九十百零〇○]{2,6}\s*年\s*[\d一二三四五六七八九十零〇○]{1,3}\s*月\s*[\d一二三四五六七八九十零〇○]{1,3}\s*日?"
)
_PERIOD_HINT_RE = re.compile(r"(?:合約期間|契約期間|有效期間|履約期間|租賃期間|合作期間|期間|Term)")
_START_DATE_RE = re.compile(r"(?:起日|起始日|生效日|開始日期)\s*[：:]?\s*([^\n]{6,30})")
_END_DATE_RE = re.compile(r"(?:迄日|終止日|到期日|屆滿日|結束日期)\s*[：:]?\s*([^\n]{6,30})")
_AUTO_RENEWAL_RE = re.compile(r"(自動續約|自動展延|自動延長|自動順延|視同續約|期滿.*續約|屆滿.*續約|期滿.*延|不續約)")


def _clean_party_name(raw: str) -> str:
    text = raw.strip()
    # Remove trailing role notes and tax id suffixes on the same line
    text = re.split(r"[（(](?:以下|簡稱|統編|統一編號)", text)[0]
    text = re.split(r"\s+(?:統一編號|統編|代表人|負責人|地址)[：:]?", text)[0]
    text = re.sub(r"[，,；;。]+$", "", text).strip()
    return text


def _iter_lines(pages: list[PageExtractResult]) -> list[tuple[int, str, float]]:
    lines: list[tuple[int, str, float]] = []
    for p in pages:
        if p.kind == "blank":
            continue
        if p.spans:
            for sp in p.spans:
                if sp.text.strip():
                    lines.append((p.page_no, sp.text.strip(), sp.confidence))
        else:
            for raw in p.text.splitlines():
                if raw.strip():
                    lines.append((p.page_no, raw.strip(), p.mean_confidence))
    return lines


def _extract_contract_no(lines: list[tuple[int, str, float]]) -> tuple[str, str, int | None, float]:
    for pat in _CONTRACT_NO_PATTERNS:
        for page_no, line, conf in lines:
            m = pat.search(line)
            if m:
                return m.group(1).strip(), line, page_no, conf
    return "", "", None, 0.0


def _extract_contract_name(pages: list[PageExtractResult]) -> tuple[str, str, int | None, float]:
    first_pages = [p for p in pages if p.kind != "blank"][:2]
    for page in first_pages:
        candidates = [sp.text.strip() for sp in page.spans[:12]] if page.spans else page.text.splitlines()[:12]
        for line in candidates:
            if not line or len(line) < 3 or len(line) > 55:
                continue
            if re.search(r"^(?:編號|合約編號|甲方|乙方|立合約書人)", line):
                continue
            if _TITLE_KEYWORD_RE.search(line):
                conf = page.mean_confidence
                return line, line, page.page_no, conf
    return "", "", None, 0.0


def _infer_contract_type(contract_name: str, full_text: str) -> tuple[str, str, int | None, float]:
    name_l = contract_name.lower()
    for label, keywords in _CONTRACT_TYPE_RULES:
        for kw in keywords:
            if kw in name_l:
                return label, contract_name, 1 if contract_name else None, 0.9

    head_l = full_text[:2000].lower()
    for label, keywords in _CONTRACT_TYPE_RULES:
        for kw in keywords:
            if kw in head_l:
                return label, "", None, 0.72

    if contract_name:
        return "其他合約", "", None, 0.55
    return "", "", None, 0.0


def _extract_parties(
    lines: list[tuple[int, str, float]],
    full_text: str,
) -> tuple[tuple[str, str, int | None, float], tuple[str, str, int | None, float]]:
    party_a = ("", "", None, 0.0)
    party_b = ("", "", None, 0.0)

    # First pass: labeled lines (e.g., 甲方：○○公司)
    for page_no, line, conf in lines:
        if not party_a[0]:
            m = _PARTY_A_RE.search(line)
            if m:
                cleaned = _clean_party_name(m.group(1))
                if cleaned and len(cleaned) >= 2 and "以下" not in cleaned:
                    party_a = (cleaned, line, page_no, conf)
        if not party_b[0]:
            m = _PARTY_B_RE.search(line)
            if m:
                cleaned = _clean_party_name(m.group(1))
                if cleaned and len(cleaned) >= 2 and "以下" not in cleaned:
                    party_b = (cleaned, line, page_no, conf)
        if party_a[0] and party_b[0]:
            break

    # Second pass: inline recital clause (立合約書人：甲公司（以下簡稱甲方）與乙公司（以下簡稱乙方）)
    # Collapse line breaks so wrapped vector/OCR lines still match cleanly.
    compact_text = re.sub(r"\s*\n\s*", "", full_text)
    if not party_a[0]:
        m = _PARTY_A_INLINE_RE.search(compact_text)
        if m:
            cleaned = _clean_party_name(m.group(1))
            if cleaned:
                party_a = (cleaned, m.group(0), None, 0.8)
    if not party_b[0]:
        m = _PARTY_B_INLINE_RE.search(compact_text)
        if m:
            cleaned = _clean_party_name(m.group(1))
            if cleaned:
                party_b = (cleaned, m.group(0), None, 0.8)

    return party_a, party_b


def _extract_tax_ids(
    lines: list[tuple[int, str, float]],
) -> tuple[tuple[str, str, int | None, float], tuple[str, str, int | None, float]]:
    tax_a = ("", "", None, 0.0)
    tax_b = ("", "", None, 0.0)
    current_party: str | None = None
    unassigned: list[tuple[str, str, int, float]] = []

    for page_no, line, conf in lines:
        if re.search(r"甲方|委託人|定作人|出租人|買方|揭露方", line) and not re.search(r"乙方|受託人|承攬人|承租人|賣方|收受方", line):
            current_party = "a"
        elif re.search(r"乙方|受託人|承攬人|承租人|賣方|收受方", line) and not re.search(r"甲方|委託人|定作人|出租人|買方|揭露方", line):
            current_party = "b"

        for m in _TAX_ID_LABELED_RE.finditer(line):
            tax_id = m.group(1)
            # Check same-line party cue first
            prefix = line[: m.start()]
            if re.search(r"甲方|委託人|定作人|出租人|買方|揭露方", prefix) and not re.search(r"乙方|受託人|承攬人|承租人|賣方|收受方", prefix):
                if not tax_a[0]:
                    tax_a = (tax_id, line, page_no, conf)
                    continue
            if re.search(r"乙方|受託人|承攬人|承租人|賣方|收受方", prefix):
                if not tax_b[0]:
                    tax_b = (tax_id, line, page_no, conf)
                    continue

            if current_party == "a" and not tax_a[0]:
                tax_a = (tax_id, line, page_no, conf)
            elif current_party == "b" and not tax_b[0]:
                tax_b = (tax_id, line, page_no, conf)
            else:
                unassigned.append((tax_id, line, page_no, conf))

    for item in unassigned:
        if not tax_a[0]:
            tax_a = item
        elif not tax_b[0]:
            tax_b = item

    return tax_a, tax_b


def _extract_sign_date(lines: list[tuple[int, str, float]]) -> tuple[str, str, str, int | None, float]:
    # 1. Explicit label
    for page_no, line, conf in lines:
        m = _SIGN_DATE_RE.search(line)
        if m:
            raw = m.group(1).strip()
            iso = normalize_date(raw)
            if iso:
                return iso, raw, line, page_no, conf

    # 2. Standalone ROC date near the end of the contract (signature block)
    for page_no, line, conf in reversed(lines[-25:]):
        m = _DATE_LINE_RE.search(line)
        if m and not _PERIOD_HINT_RE.search(line) and "至" not in line:
            raw = m.group(0).strip()
            iso = normalize_date(raw)
            if iso:
                return iso, raw, line, page_no, conf * 0.9

    return "", "", "", None, 0.0


def _extract_contract_period(
    lines: list[tuple[int, str, float]],
) -> tuple[tuple[str, str, str, int | None, float], tuple[str, str, str, int | None, float]]:
    # 1. Lines mentioning period keywords
    for idx, (page_no, line, conf) in enumerate(lines):
        if _PERIOD_HINT_RE.search(line):
            window = line
            if idx + 1 < len(lines) and lines[idx + 1][0] == page_no:
                window = f"{line} {lines[idx + 1][1]}"
            s_iso, e_iso = extract_date_range(window)
            if s_iso and e_iso:
                evidence = line if extract_date_range(line)[0] else window
                return (s_iso, s_iso, evidence, page_no, conf), (e_iso, e_iso, evidence, page_no, conf)

    # 2. Any line containing a date range
    for page_no, line, conf in lines:
        s_iso, e_iso = extract_date_range(line)
        if s_iso and e_iso:
            return (s_iso, s_iso, line, page_no, conf * 0.9), (e_iso, e_iso, line, page_no, conf * 0.9)

    # 3. Separate start/end date labels
    start_res = ("", "", "", None, 0.0)
    end_res = ("", "", "", None, 0.0)
    for page_no, line, conf in lines:
        if not start_res[0]:
            m = _START_DATE_RE.search(line)
            if m:
                iso = normalize_date(m.group(1))
                if iso:
                    start_res = (iso, m.group(1).strip(), line, page_no, conf)
        if not end_res[0]:
            m = _END_DATE_RE.search(line)
            if m:
                iso = normalize_date(m.group(1))
                if iso:
                    end_res = (iso, m.group(1).strip(), line, page_no, conf)
    return start_res, end_res


def _extract_auto_renewal(lines: list[tuple[int, str, float]]) -> tuple[str, str, int | None, float]:
    _heading_only_re = re.compile(
        r"^第[一二三四五六七八九十百零\d]+條\s*[^\s，,；;。]{0,14}$"
    )
    fallback_heading: tuple[str, str, int | None, float] | None = None
    for idx, (page_no, line, conf) in enumerate(lines):
        if _AUTO_RENEWAL_RE.search(line):
            text = line.strip()
            if _heading_only_re.match(text):
                # Prefer the clause body immediately following the article heading
                if idx + 1 < len(lines) and lines[idx + 1][0] == page_no:
                    body = lines[idx + 1][1].strip()
                    if body:
                        summary = body[:67] + "…" if len(body) > 70 else body
                        neg = re.search(r"(不自動續約|不得自動續約|不予自動續約|無自動續約|不自動展延)", body)
                        prefix = "否" if neg else "是"
                        return f"{prefix}（{summary}）", body, lines[idx + 1][0], lines[idx + 1][2]
                if fallback_heading is None:
                    summary = text[:67] + "…" if len(text) > 70 else text
                    neg = re.search(r"(不自動續約|不得自動續約|不予自動續約|無自動續約|不自動展延)", text)
                    prefix = "否" if neg else "是"
                    fallback_heading = (f"{prefix}（{summary}）", line, page_no, conf)
                continue
            summary = text[:67] + "…" if len(text) > 70 else text
            neg = re.search(r"(不自動續約|不得自動續約|不予自動續約|無自動續約|不自動展延)", line)
            if neg:
                return f"否（{summary}）", line, page_no, conf
            return f"是（{summary}）", line, page_no, conf
    if fallback_heading is not None:
        return fallback_heading
    return "", "", None, 0.0


def extract_fields_local(pages: list[PageExtractResult]) -> dict[str, FieldValue]:
    """Extract contract fields using offline Traditional Chinese heuristics."""
    lines = _iter_lines(pages)
    full_text = "\n".join(ln for _, ln, _ in lines)

    contract_no, cno_ev, cno_p, cno_c = _extract_contract_no(lines)
    contract_name, cname_ev, cname_p, cname_c = _extract_contract_name(pages)
    contract_type, ctype_ev, ctype_p, ctype_c = _infer_contract_type(contract_name, full_text)
    (pa_name, pa_ev, pa_p, pa_c), (pb_name, pb_ev, pb_p, pb_c) = _extract_parties(lines, full_text)
    (ta_id, ta_ev, ta_p, ta_c), (tb_id, tb_ev, tb_p, tb_c) = _extract_tax_ids(lines)
    sign_iso, sign_raw, sign_ev, sign_p, sign_c = _extract_sign_date(lines)
    (start_iso, start_raw, start_ev, start_p, start_c), (end_iso, end_raw, end_ev, end_p, end_c) = (
        _extract_contract_period(lines)
    )
    renewal_val, renewal_ev, renewal_p, renewal_c = _extract_auto_renewal(lines)

    raw_map: dict[str, tuple[str, str, str, int | None, float]] = {
        "contract_no": (contract_no, contract_no, cno_ev, cno_p, cno_c),
        "contract_name": (contract_name, contract_name, cname_ev, cname_p, cname_c),
        "contract_type": (contract_type, contract_type, ctype_ev, ctype_p, ctype_c),
        "party_a_name": (pa_name, pa_name, pa_ev, pa_p, pa_c),
        "party_a_tax_id": (ta_id, ta_id, ta_ev, ta_p, ta_c),
        "party_b_name": (pb_name, pb_name, pb_ev, pb_p, pb_c),
        "party_b_tax_id": (tb_id, tb_id, tb_ev, tb_p, tb_c),
        "sign_date": (sign_iso, sign_raw, sign_ev, sign_p, sign_c),
        "start_date": (start_iso, start_raw, start_ev, start_p, start_c),
        "end_date": (end_iso, end_raw, end_ev, end_p, end_c),
        "auto_renewal": (renewal_val, renewal_val, renewal_ev, renewal_p, renewal_c),
        "notes": ("", "", "", None, 1.0),
    }

    fields: dict[str, FieldValue] = {}
    for spec in CONTRACT_FIELDS:
        val, raw_val, evidence, pref_page, conf = raw_map[spec.key]
        if spec.key == "notes":
            fields[spec.key] = FieldValue(
                key=spec.key,
                label=FIELD_LABEL_MAP[spec.key],
                value="",
                confidence=1.0,
                low_confidence=False,
                method="manual",
            )
            continue

        if not val:
            fields[spec.key] = FieldValue(
                key=spec.key,
                label=spec.label,
                value="",
                confidence=0.0,
                low_confidence=True,
                method="empty",
            )
            continue

        located_page, bboxes, span_conf = locate_field_bboxes(
            pages,
            value=val,
            evidence=evidence,
            raw_value=raw_val,
            preferred_page=pref_page,
            is_date=(spec.key in DATE_FIELD_KEYS),
        )
        final_conf = round(min(conf or 0.75, span_conf) if span_conf > 0 else (conf or 0.6), 4)
        fields[spec.key] = FieldValue(
            key=spec.key,
            label=spec.label,
            value=val,
            raw_value=raw_val,
            evidence=evidence,
            page=located_page,
            bboxes=bboxes,
            confidence=final_conf,
            low_confidence=(final_conf < LOW_CONF_THRESHOLD),
            method="local_rule",
        )

    return fields
