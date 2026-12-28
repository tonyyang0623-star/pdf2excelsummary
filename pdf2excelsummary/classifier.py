"""Per-page classifier for hybrid PDF routing (native text vs OCR vs blank)."""

from __future__ import annotations

from dataclasses import dataclass

import pymupdf

from .models import PageKind


@dataclass(frozen=True)
class PageAnalysis:
    """Result of inspecting a single PDF page's text layer and visual content."""

    page_index: int
    kind: PageKind
    reason: str
    char_count: int
    bad_char_ratio: float
    image_coverage: float


def _is_bad_char(ch: str) -> bool:
    code = ord(ch)
    if ch == "\ufffd":
        return True
    if code < 32 and ch not in "\n\r\t":
        return True
    if 0xE000 <= code <= 0xF8FF:
        return True
    return False


def _compute_image_coverage(page: pymupdf.Page) -> float:
    page_rect = page.rect
    page_area = page_rect.get_area()
    if page_area <= 0:
        return 0.0

    total_img_area = 0.0
    for info in page.get_image_info(xrefs=False):
        bbox = info.get("bbox")
        if not bbox:
            continue
        clipped = pymupdf.Rect(bbox) & page_rect
        if not clipped.is_empty:
            total_img_area += clipped.get_area()

    return min(1.0, total_img_area / page_area)


def classify_page(
    page: pymupdf.Page,
    *,
    min_chars: int = 30,
    bad_char_ratio: float = 0.05,
    image_cover_ratio: float = 0.75,
) -> PageAnalysis:
    """Classify a PDF page into 'text', 'ocr', or 'blank'."""
    text = page.get_text("text").strip()
    char_count = len(text)
    image_coverage = _compute_image_coverage(page)

    if char_count == 0:
        bad_ratio = 0.0
    else:
        bad_count = sum(1 for ch in text if _is_bad_char(ch))
        bad_ratio = bad_count / char_count

    if char_count < min_chars:
        if image_coverage > 0.02 or len(page.get_drawings()) > 5:
            return PageAnalysis(
                page_index=page.number,
                kind="ocr",
                reason="low_text_with_visuals",
                char_count=char_count,
                bad_char_ratio=bad_ratio,
                image_coverage=image_coverage,
            )
        return PageAnalysis(
            page_index=page.number,
            kind="blank",
            reason="empty_page",
            char_count=char_count,
            bad_char_ratio=bad_ratio,
            image_coverage=image_coverage,
        )

    if bad_ratio > bad_char_ratio:
        return PageAnalysis(
            page_index=page.number,
            kind="ocr",
            reason="corrupted_text_layer",
            char_count=char_count,
            bad_char_ratio=bad_ratio,
            image_coverage=image_coverage,
        )

    if image_coverage > image_cover_ratio and char_count < 150:
        return PageAnalysis(
            page_index=page.number,
            kind="ocr",
            reason="scanned_image_dominant",
            char_count=char_count,
            bad_char_ratio=bad_ratio,
            image_coverage=image_coverage,
        )

    return PageAnalysis(
        page_index=page.number,
        kind="text",
        reason="native_text",
        char_count=char_count,
        bad_char_ratio=bad_ratio,
        image_coverage=image_coverage,
    )
