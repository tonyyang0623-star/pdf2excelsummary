"""Unified contract analysis orchestrator (hybrid PDF pipeline + dual-mode extractor)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from .llm_extractor import (
    LlmContractExtractor,
    get_available_providers,
    resolve_llm_config,
)
from .local_extractor import extract_fields_local
from .models import ContractAnalysis, ExtractMode, OcrDevice, PageExtractResult, PageSummary
from .pdf_pipeline import LocalOcrEngine, VlmOcrClient, parse_pdf_pages


def _normalize_ocr_device(raw: str | None) -> OcrDevice:
    val = (raw or "auto").strip().lower()
    if val in ("auto", "gpu", "cpu"):
        return val  # type: ignore[return-value]
    return "auto"


def _build_page_summaries(pages: list[PageExtractResult]) -> list[PageSummary]:
    return [
        PageSummary(
            page_no=p.page_no,
            kind=p.kind,
            source_tier=p.source_tier,
            mean_confidence=p.mean_confidence,
            width=p.width,
            height=p.height,
            vlm_used=p.vlm_used,
            ocr_backend=p.ocr_backend,
            char_count=len(p.text),
        )
        for p in pages
    ]


def analyze_contract_pdf(
    pdf_path: Path,
    *,
    file_id: str,
    display_filename: str | None = None,
    extract_mode: ExtractMode = "auto",
    api_provider: str | None = None,
    api_model: str | None = None,
    ocr_device: OcrDevice | None = None,
    force_ocr: bool = False,
    fallback_vlm: bool = False,
    ocr_dpi: int | None = None,
    ocr_min_conf: float | None = None,
    ocr_engine: LocalOcrEngine | None = None,
    vlm_client: VlmOcrClient | None = None,
    llm_client: Any = None,
    progress: Callable[[str], None] | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[ContractAnalysis, list[PageExtractResult]]:
    """Parse a PDF contract and extract structured metadata with source coordinates."""
    dpi = ocr_dpi or int(os.getenv("OCR_DPI") or 200)
    min_conf = ocr_min_conf if ocr_min_conf is not None else float(os.getenv("OCR_MIN_CONF") or 0.78)
    resolved_ocr_device = _normalize_ocr_device(ocr_device or os.getenv("OCR_DEVICE"))
    filename = display_filename or pdf_path.name

    llm_cfg = resolve_llm_config(api_provider, api_model)
    vlm_provider = llm_cfg.provider if llm_cfg.provider in ("gemini", "openai", "custom") else "gemini"

    pages, warnings = parse_pdf_pages(
        pdf_path,
        ocr_engine=ocr_engine,
        ocr_device=resolved_ocr_device,
        force_ocr=force_ocr,
        vlm_client=vlm_client,
        fallback_vlm=fallback_vlm,
        vlm_provider=vlm_provider,
        ocr_dpi=dpi,
        ocr_min_conf=min_conf,
        progress=progress,
        on_event=on_event,
    )
    ocr_backend_used = next((p.ocr_backend for p in pages if p.ocr_backend is not None), None)

    extraction_mode_used = "local"
    provider_used: str | None = None
    model_used: str | None = None

    use_llm = False
    if extract_mode == "llm":
        if llm_client is None and not llm_cfg.is_ready:
            raise RuntimeError(
                f"已選擇 LLM 抽取模式，但提供者「{llm_cfg.provider}」尚未在 .env 設定 API Key 或模型名稱。"
            )
        use_llm = True
    elif extract_mode == "auto":
        if llm_client is not None or llm_cfg.is_ready:
            use_llm = True
        else:
            # If default provider isn't ready, check any other configured provider
            avail = get_available_providers()
            fallback_provider = next((p for p, ok in avail.items() if ok), None)
            if fallback_provider:
                llm_cfg = resolve_llm_config(fallback_provider, api_model)
                use_llm = True
            else:
                warnings.append(
                    "尚未設定 LLM API Key 或 Ollama 模型，已自動切換為純本地規則抽取（建議於右側人工核對）。"
                )

    if use_llm:
        if on_event:
            on_event(
                {
                    "type": "stage",
                    "stage": "extracting_fields",
                    "stage_label": f"正在使用 LLM（{llm_cfg.provider} / {llm_cfg.model}）抽取合約欄位…",
                }
            )
        try:
            extractor = LlmContractExtractor(llm_cfg, client=llm_client)
            fields, llm_warnings = extractor.extract_fields(pages)
            warnings.extend(llm_warnings)
            extraction_mode_used = "llm"
            provider_used = llm_cfg.provider
            model_used = llm_cfg.model
        except Exception as exc:
            if extract_mode == "llm":
                raise
            warnings.append(f"LLM 抽取失敗（{exc}），已自動降級為純本地規則抽取。")
            if on_event:
                on_event(
                    {
                        "type": "stage",
                        "stage": "extracting_fields",
                        "stage_label": "LLM 呼叫失敗，改用本地規則抽取合約欄位…",
                    }
                )
            fields = extract_fields_local(pages)
            extraction_mode_used = "local_fallback"
    else:
        if on_event:
            on_event(
                {
                    "type": "stage",
                    "stage": "extracting_fields",
                    "stage_label": "正在使用本地規則抽取合約欄位…",
                }
            )
        fields = extract_fields_local(pages)
        extraction_mode_used = "local"

    analysis = ContractAnalysis(
        file_id=file_id,
        filename=filename,
        total_pages=len(pages),
        pages=_build_page_summaries(pages),
        fields=fields,
        extraction_mode_used=extraction_mode_used,
        provider_used=provider_used,
        model_used=model_used,
        ocr_device_requested=resolved_ocr_device,
        ocr_backend_used=ocr_backend_used,
        force_ocr=force_ocr,
        warnings=warnings,
        status="ready",
    )
    return analysis, pages
