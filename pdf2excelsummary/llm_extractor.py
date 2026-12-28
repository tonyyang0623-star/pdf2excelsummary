"""OpenAI-compatible LLM structured contract field extractor (Gemini/OpenAI/Ollama/Custom)."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

from .bbox_locator import locate_field_bboxes
from .date_utils import normalize_date
from .models import (
    CONTRACT_FIELDS,
    DATE_FIELD_KEYS,
    EXTRACTABLE_FIELD_KEYS,
    FieldValue,
    PageExtractResult,
)

LOW_CONF_THRESHOLD = 0.80
_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```\s*$", re.DOTALL | re.IGNORECASE)
_KEYWORDS_RE = re.compile(
    r"(合約期間|契約期間|有效期間|履約期間|自動續約|自動展延|自動延長|簽約日期|立約日期|簽署日期|統一編號|統編|甲方|乙方)"
)

_PROVIDER_DEFAULTS: dict[str, tuple[str | None, str, str]] = {
    "gemini": (
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "gemini-2.5-flash",
        "GEMINI_API_KEY",
    ),
    "openai": (
        None,
        "gpt-4o-mini",
        "OPENAI_API_KEY",
    ),
    "ollama": (
        "http://localhost:11434/v1",
        "qwen2.5:7b",
        "",
    ),
    "custom": (
        None,
        "",
        "LLM_API_KEY",
    ),
}

_SYSTEM_PROMPT = """你是一位專業的繁體中文商業合約資訊擷取專家。
請從提供的合約文字（每頁以 `--- PAGE N ---` 標記）中，擷取以下欄位並嚴格輸出單一合法 JSON 物件（不要任何多餘說明文字）：

欄位清單：
- contract_no: 合約編號 / 契約編號 / 案號（無則空字串）
- contract_name: 合約完整名稱（繁體中文保留原文）
- contract_type: 合約類型（如：採購合約、委外／承攬合約、租賃合約、保密協議(NDA)、維護／服務合約、經銷／代理合約、勞動／聘僱合約、合作協議、其他合約）
- party_a_name: 甲方名稱（委託方／我方／定作人／出租人／買方，去除「以下簡稱甲方」等註記）
- party_a_tax_id: 甲方統一編號（僅 8 碼數字，無則空字串）
- party_b_name: 乙方名稱（廠商／受託方／承攬人／承租人／賣方）
- party_b_tax_id: 乙方統一編號（僅 8 碼數字，無則空字串）
- sign_date: 簽約日期（請轉為西元 YYYY-MM-DD，民國年需 +1911）
- start_date: 合約起日（轉為西元 YYYY-MM-DD）
- end_date: 合約迄日（轉為西元 YYYY-MM-DD）
- auto_renewal: 自動續約條款（簡短回答「是（簡短條件）」或「否」；合約完全未提及則回傳空字串）

每個欄位的值必須是物件格式：
{"value": "標準化後的欄位值", "evidence": "從合約原文逐字複製的精簡依據片段(建議8-40字，方便座標反查)", "page": 1}

若找不到某欄位，請回傳 {"value": "", "evidence": "", "page": null}。
"""


@dataclass(frozen=True)
class LlmConfig:
    """Resolved connection configuration for an OpenAI-compatible LLM provider."""

    provider: str
    base_url: str | None
    model: str | None
    api_key: str | None

    @property
    def is_ready(self) -> bool:
        if not self.model:
            return False
        if self.provider == "ollama":
            return bool(self.base_url and os.getenv("OLLAMA_MODEL"))
        return bool(self.api_key)


def resolve_llm_config(provider: str | None = None, model: str | None = None) -> LlmConfig:
    """Resolve provider settings from environment variables."""
    chosen = (provider or os.getenv("DEFAULT_PROVIDER") or "gemini").strip().lower()
    if chosen not in _PROVIDER_DEFAULTS:
        chosen = "custom"

    preset_url, preset_model, env_key = _PROVIDER_DEFAULTS[chosen]
    if chosen == "ollama":
        base_url = os.getenv("OLLAMA_BASE_URL") or preset_url
        resolved_model = model or os.getenv("OLLAMA_MODEL") or ""
        api_key = os.getenv("OLLAMA_API_KEY") or "ollama"
    elif chosen == "custom":
        base_url = os.getenv("LLM_BASE_URL") or os.getenv("VLM_BASE_URL")
        resolved_model = model or os.getenv("LLM_MODEL") or os.getenv("VLM_MODEL") or ""
        api_key = os.getenv("LLM_API_KEY") or os.getenv("VLM_API_KEY")
    else:
        base_url = preset_url
        resolved_model = model or os.getenv("LLM_MODEL") or preset_model
        api_key = os.getenv(env_key) or os.getenv("LLM_API_KEY")

    return LlmConfig(
        provider=chosen,
        base_url=base_url or None,
        model=resolved_model or None,
        api_key=api_key or None,
    )


def get_available_providers() -> dict[str, bool]:
    """Report which LLM providers are currently configured in the environment."""
    return {name: resolve_llm_config(name).is_ready for name in ("gemini", "openai", "ollama", "custom")}


def build_contract_context(pages: list[PageExtractResult], *, max_chars: int = 24000) -> str:
    """Assemble contract page text with PAGE markers, smartly truncating very long PDFs."""
    non_blank = [p for p in pages if p.kind != "blank" and p.text.strip()]
    if not non_blank:
        return ""

    blocks = [f"--- PAGE {p.page_no} ---\n{p.text.strip()}" for p in non_blank]
    joined = "\n\n".join(blocks)
    if len(joined) <= max_chars:
        return joined

    # Keep first 3 pages, last 2 pages, and any page matching key contract terms
    selected_indices: set[int] = set()
    for i in range(min(3, len(non_blank))):
        selected_indices.add(i)
    for i in range(max(0, len(non_blank) - 2), len(non_blank)):
        selected_indices.add(i)
    for i, p in enumerate(non_blank):
        if _KEYWORDS_RE.search(p.text):
            selected_indices.add(i)

    picked: list[str] = []
    used = 0
    for i in sorted(selected_indices):
        block = blocks[i]
        if used + len(block) > max_chars and picked:
            continue
        picked.append(block)
        used += len(block)
    return "\n\n".join(picked)


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = raw_text.strip()
    m = _JSON_FENCE_RE.match(cleaned)
    if m:
        cleaned = m.group(1).strip()
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        data = json.loads(cleaned[start : end + 1])
        if isinstance(data, dict):
            return data
    raise ValueError("LLM 回傳內容無法解析為合法 JSON。")


class LlmContractExtractor:
    """Calls an OpenAI-compatible chat model to extract contract metadata with evidence."""

    def __init__(self, config: LlmConfig, *, client: Any = None) -> None:
        self.config = config
        self._client = client

    def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self.config.model:
            raise RuntimeError(f"提供者 '{self.config.provider}' 尚未設定模型名稱。")
        if self.config.provider != "ollama" and not self.config.api_key:
            raise RuntimeError(f"提供者 '{self.config.provider}' 缺少 API Key。")

        from openai import OpenAI

        kwargs: dict[str, Any] = {"api_key": self.config.api_key or "ollama"}
        if self.config.base_url:
            kwargs["base_url"] = self.config.base_url
        self._client = OpenAI(**kwargs)
        return self._client

    def extract_fields(
        self,
        pages: list[PageExtractResult],
    ) -> tuple[dict[str, FieldValue], list[str]]:
        context = build_contract_context(pages)
        if not context:
            raise ValueError("PDF 無可供抽取的文字內容。")

        client = self._ensure_client()
        kwargs: dict[str, Any] = {
            "model": self.config.model,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": context},
            ],
        }
        try:
            kwargs["response_format"] = {"type": "json_object"}
            resp = client.chat.completions.create(**kwargs)
        except Exception as exc:
            # Retry once without response_format if the endpoint rejects it
            msg = str(exc).lower()
            if "response_format" in msg or "json_object" in msg:
                kwargs.pop("response_format", None)
                resp = client.chat.completions.create(**kwargs)
            else:
                raise

        raw_content = resp.choices[0].message.content or ""
        payload = _extract_json_object(raw_content)

        warnings: list[str] = []
        fields: dict[str, FieldValue] = {}
        for spec in CONTRACT_FIELDS:
            if spec.key == "notes":
                fields[spec.key] = FieldValue(
                    key=spec.key,
                    label=spec.label,
                    value="",
                    confidence=1.0,
                    low_confidence=False,
                    method="manual",
                )
                continue

            entry = payload.get(spec.key)
            if isinstance(entry, dict):
                raw_val = str(entry.get("value") or "").strip()
                evidence = str(entry.get("evidence") or "").strip()
                raw_page = entry.get("page")
                try:
                    pref_page = int(raw_page) if raw_page is not None and str(raw_page).strip() != "" else None
                except (TypeError, ValueError):
                    pref_page = None
            elif isinstance(entry, str):
                raw_val = entry.strip()
                evidence = raw_val
                pref_page = None
            else:
                raw_val = ""
                evidence = ""
                pref_page = None

            value = raw_val
            if spec.key in DATE_FIELD_KEYS and raw_val:
                iso = normalize_date(raw_val)
                if iso:
                    value = iso
                else:
                    warnings.append(f"欄位「{spec.label}」日期格式無法自動換算：{raw_val}，請人工確認。")

            if spec.key in ("party_a_tax_id", "party_b_tax_id") and value:
                digits = re.sub(r"\D", "", value)
                if len(digits) == 8:
                    value = digits

            if not value:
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
                value=value,
                evidence=evidence,
                raw_value=raw_val,
                preferred_page=pref_page,
                is_date=(spec.key in DATE_FIELD_KEYS),
            )
            if bboxes:
                conf = round(min(0.95, max(0.55, span_conf)), 4)
            elif located_page is not None:
                conf = 0.72
            else:
                conf = 0.65

            fields[spec.key] = FieldValue(
                key=spec.key,
                label=spec.label,
                value=value,
                raw_value=raw_val,
                evidence=evidence,
                page=located_page,
                bboxes=bboxes,
                confidence=conf,
                low_confidence=(conf < LOW_CONF_THRESHOLD),
                method=f"llm:{self.config.provider}",
            )

        return fields, warnings
