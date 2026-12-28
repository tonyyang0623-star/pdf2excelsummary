"""Locate extracted contract values and evidence snippets back to PDF page bboxes."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from .date_utils import build_date_search_variants
from .models import NormalizedBBox, PageExtractResult, TextSpan

_FULLWIDTH_TRANS = str.maketrans(
    "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ：；，。！？／－＿（）「」『』　",
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz:;,.!?/-_()\"\"\"\" ",
)
_STRIP_NOISE_RE = re.compile(r"[\s:：;；,，。！？、()（）「」『』\"'【】\[\]\-–—_./]+")


def _norm(text: str) -> str:
    return text.translate(_FULLWIDTH_TRANS).lower()


def _compact(text: str) -> str:
    return _STRIP_NOISE_RE.sub("", _norm(text))


def _merge_line_bboxes(spans: list[TextSpan]) -> list[NormalizedBBox]:
    """Merge adjacent boxes that lie on roughly the same horizontal baseline."""
    if not spans:
        return []
    ordered = sorted(spans, key=lambda s: (s.page, round(s.y0, 3), s.x0))
    merged: list[NormalizedBBox] = []
    for sp in ordered:
        if merged and merged[-1].page == sp.page:
            prev = merged[-1]
            prev_h = max(1e-4, prev.y1 - prev.y0)
            cur_h = max(1e-4, sp.y1 - sp.y0)
            prev_yc = (prev.y0 + prev.y1) / 2.0
            cur_yc = (sp.y0 + sp.y1) / 2.0
            if abs(cur_yc - prev_yc) <= 0.6 * min(prev_h, cur_h):
                merged[-1] = NormalizedBBox(
                    page=sp.page,
                    x0=min(prev.x0, sp.x0),
                    y0=min(prev.y0, sp.y0),
                    x1=max(prev.x1, sp.x1),
                    y1=max(prev.y1, sp.y1),
                )
                continue
        merged.append(
            NormalizedBBox(page=sp.page, x0=sp.x0, y0=sp.y0, x1=sp.x1, y1=sp.y1)
        )
    return merged


def _search_page_exact(page: PageExtractResult, needle: str) -> list[TextSpan]:
    """Find spans on a page whose text (or 1..3 adjacent joined spans) contains needle."""
    target = _compact(needle)
    if len(target) < 2:
        return []

    spans = page.spans
    if not spans:
        return []

    # 1. Single-span match
    for sp in spans:
        if target in _compact(sp.text):
            return [sp]

    # 2. Adjacent multi-span window (up to 4 lines)
    compacts = [_compact(sp.text) for sp in spans]
    n = len(spans)
    for win in (2, 3, 4):
        for i in range(0, n - win + 1):
            combined = "".join(compacts[i : i + win])
            if target in combined:
                # Trim leading/trailing spans that are not needed
                start = i
                end = i + win
                while start + 1 < end and target in "".join(compacts[start + 1 : end]):
                    start += 1
                while end - 1 > start and target in "".join(compacts[start : end - 1]):
                    end -= 1
                return spans[start:end]

    return []


def _search_page_fuzzy(
    page: PageExtractResult,
    needle: str,
    *,
    min_ratio: float = 0.65,
) -> tuple[list[TextSpan], float]:
    """Fallback fuzzy match against single spans and 2-span pairs."""
    target = _compact(needle)
    if len(target) < 3 or not page.spans:
        return [], 0.0

    best_spans: list[TextSpan] = []
    best_score = 0.0
    compacts = [_compact(sp.text) for sp in page.spans]

    for i, c in enumerate(compacts):
        if not c:
            continue
        if target in c:
            return [page.spans[i]], 1.0
        # Compare whole line or best window matching target length
        if len(c) > len(target) * 1.4:
            # Slide a window roughly the size of target
            win_len = len(target)
            local_best = 0.0
            step = max(1, win_len // 4)
            for pos in range(0, len(c) - win_len + 1, step):
                ratio = SequenceMatcher(None, target, c[pos : pos + win_len]).ratio()
                if ratio > local_best:
                    local_best = ratio
            ratio = local_best
        else:
            ratio = SequenceMatcher(None, target, c).ratio()

        if ratio > best_score:
            best_score = ratio
            best_spans = [page.spans[i]]

    # Also check 2-span concatenations if single span didn't strongly match
    if best_score < 0.8:
        for i in range(len(compacts) - 1):
            pair = compacts[i] + compacts[i + 1]
            if not pair:
                continue
            if target in pair:
                return [page.spans[i], page.spans[i + 1]], 0.95
            ratio = SequenceMatcher(None, target, pair).ratio()
            if ratio > best_score:
                best_score = ratio
                best_spans = [page.spans[i], page.spans[i + 1]]

    if best_score >= min_ratio:
        return best_spans, best_score
    return [], 0.0


def locate_field_bboxes(
    pages: list[PageExtractResult],
    *,
    value: str = "",
    evidence: str = "",
    raw_value: str = "",
    preferred_page: int | None = None,
    is_date: bool = False,
) -> tuple[int | None, list[NormalizedBBox], float]:
    """Locate the best matching page and normalized bounding boxes for a field.

    Returns (page_no, bboxes, span_confidence).
    """
    non_blank_pages = [p for p in pages if p.kind != "blank"]
    if not non_blank_pages:
        return preferred_page, [], 0.0

    ordered_pages: list[PageExtractResult] = []
    if preferred_page is not None:
        ordered_pages.extend(p for p in non_blank_pages if p.page_no == preferred_page)
        ordered_pages.extend(p for p in non_blank_pages if p.page_no != preferred_page)
    else:
        ordered_pages = list(non_blank_pages)

    # Build ordered list of search candidates (most specific first)
    candidates: list[str] = []
    for item in (evidence, raw_value):
        cleaned = (item or "").strip()
        if cleaned and cleaned not in candidates:
            candidates.append(cleaned)

    val_clean = (value or "").strip()
    if val_clean and val_clean not in candidates:
        candidates.append(val_clean)

    if is_date and val_clean:
        for variant in build_date_search_variants(val_clean):
            if variant not in candidates:
                candidates.append(variant)

    # Also allow stripping leading "是（...）" wrapper from auto_renewal when searching
    if val_clean.startswith("是（") and val_clean.endswith("）"):
        inner = val_clean[2:-1].strip()
        if inner and inner not in candidates:
            candidates.insert(1 if evidence else 0, inner)

    # Stage 1: Exact compacted match across ordered pages
    for cand in candidates:
        for page in ordered_pages:
            matched = _search_page_exact(page, cand)
            if matched:
                conf = sum(sp.confidence for sp in matched) / len(matched)
                return page.page_no, _merge_line_bboxes(matched), round(conf, 4)

    # Stage 2: Fuzzy match on evidence, raw_value, and value
    fuzzy_targets = [c for c in (evidence, raw_value, val_clean) if c and len(_compact(c)) >= 3]
    best_page: PageExtractResult | None = None
    best_spans: list[TextSpan] = []
    best_score = 0.0

    for cand in fuzzy_targets:
        for page in ordered_pages:
            spans, score = _search_page_fuzzy(page, cand, min_ratio=0.65)
            # Slight preference for preferred_page on ties
            adj_score = score + (0.03 if preferred_page == page.page_no else 0.0)
            if spans and adj_score > best_score:
                best_score = adj_score
                best_spans = spans
                best_page = page
        if best_page is not None and best_score >= 0.8:
            break

    if best_page is not None and best_spans:
        conf = sum(sp.confidence for sp in best_spans) / len(best_spans)
        return best_page.page_no, _merge_line_bboxes(best_spans), round(conf, 4)

    # Fallback: keep preferred_page so UI can still jump to the right page
    if preferred_page is not None:
        target_page = next((p for p in non_blank_pages if p.page_no == preferred_page), None)
        page_conf = target_page.mean_confidence if target_page else 0.0
        return preferred_page, [], round(page_conf, 4)

    return None, [], 0.0
