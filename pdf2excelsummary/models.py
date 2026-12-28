"""Pydantic data models and standard contract field definitions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

PageKind = Literal["text", "ocr", "blank"]
SourceTier = Literal["text", "ocr", "vlm", "blank"]
OcrDevice = Literal["auto", "gpu", "cpu"]
OcrBackend = Literal["cuda", "dml", "cpu"]
ExtractMode = Literal["auto", "local", "llm"]
FileStatus = Literal["uploaded", "analyzing", "ready", "saved", "error"]
SaveMode = Literal["append", "overwrite"]
PageProgressStatus = Literal["pending", "running", "done", "error"]
AnalysisStage = Literal[
    "idle",
    "preparing",
    "loading_ocr",
    "parsing_pages",
    "extracting_fields",
    "done",
    "error",
]


@dataclass(frozen=True)
class FieldSpec:
    """Definition of a single contract column in the Excel summary."""

    key: str
    label: str
    group: str
    kind: Literal["text", "date", "textarea", "readonly"] = "text"
    placeholder: str = ""
    hint: str = ""


CONTRACT_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec(
        key="contract_no",
        label="合約編號",
        group="識別資訊",
        placeholder="例：CTR-2026-001",
    ),
    FieldSpec(
        key="contract_name",
        label="合約名稱",
        group="識別資訊",
        placeholder="例：資訊系統維護服務合約書",
    ),
    FieldSpec(
        key="contract_type",
        label="合約類型",
        group="識別資訊",
        placeholder="例：維護／服務合約",
    ),
    FieldSpec(
        key="party_a_name",
        label="甲方名稱",
        group="締約雙方",
        placeholder="我方／委託方名稱",
    ),
    FieldSpec(
        key="party_a_tax_id",
        label="甲方統編",
        group="締約雙方",
        placeholder="8 碼統一編號",
    ),
    FieldSpec(
        key="party_b_name",
        label="乙方名稱",
        group="締約雙方",
        placeholder="廠商／受託方名稱",
    ),
    FieldSpec(
        key="party_b_tax_id",
        label="乙方統編",
        group="締約雙方",
        placeholder="8 碼統一編號",
    ),
    FieldSpec(
        key="sign_date",
        label="簽約日期",
        group="期間日期",
        kind="date",
        placeholder="YYYY-MM-DD",
        hint="民國年會自動換算為西元 YYYY-MM-DD",
    ),
    FieldSpec(
        key="start_date",
        label="合約起日",
        group="期間日期",
        kind="date",
        placeholder="YYYY-MM-DD",
    ),
    FieldSpec(
        key="end_date",
        label="合約迄日",
        group="期間日期",
        kind="date",
        placeholder="YYYY-MM-DD",
    ),
    FieldSpec(
        key="auto_renewal",
        label="自動續約條款",
        group="期間日期",
        kind="textarea",
        placeholder="是（簡短條件說明）或 否",
    ),
    FieldSpec(
        key="notes",
        label="人工備註",
        group="補充資訊",
        kind="textarea",
        placeholder="可手動填入審核重點或提醒事項",
    ),
)

EDITABLE_FIELD_KEYS: tuple[str, ...] = tuple(f.key for f in CONTRACT_FIELDS)
EXTRACTABLE_FIELD_KEYS: tuple[str, ...] = tuple(
    f.key for f in CONTRACT_FIELDS if f.key != "notes"
)
DATE_FIELD_KEYS: frozenset[str] = frozenset({"sign_date", "start_date", "end_date"})

EXCEL_COLUMNS: tuple[tuple[str, str], ...] = (
    ("contract_no", "合約編號"),
    ("contract_name", "合約名稱"),
    ("contract_type", "合約類型"),
    ("party_a_name", "甲方名稱"),
    ("party_a_tax_id", "甲方統編"),
    ("party_b_name", "乙方名稱"),
    ("party_b_tax_id", "乙方統編"),
    ("sign_date", "簽約日期"),
    ("start_date", "合約起日"),
    ("end_date", "合約迄日"),
    ("auto_renewal", "自動續約條款"),
    ("notes", "人工備註"),
    ("source_filename", "來源 PDF 檔名"),
    ("updated_at", "建檔／更新時間"),
)

FIELD_LABEL_MAP: dict[str, str] = {f.key: f.label for f in CONTRACT_FIELDS}


class NormalizedBBox(BaseModel):
    """Bounding box normalized to [0.0, 1.0] relative to the visible page."""

    page: int
    x0: float
    y0: float
    x1: float
    y1: float


class TextSpan(BaseModel):
    """A line or span of text extracted from a PDF page with normalized bbox."""

    page: int
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    confidence: float = 1.0


class PageExtractResult(BaseModel):
    """Per-page extraction result containing both text and positioned spans."""

    page_no: int
    kind: PageKind
    source_tier: SourceTier
    text: str = ""
    spans: list[TextSpan] = Field(default_factory=list)
    mean_confidence: float = 1.0
    width: float = 0.0
    height: float = 0.0
    vlm_used: bool = False
    ocr_backend: OcrBackend | None = None


class PageSummary(BaseModel):
    """Lightweight page metadata exposed to the frontend viewer."""

    page_no: int
    kind: PageKind
    source_tier: SourceTier
    mean_confidence: float
    width: float
    height: float
    vlm_used: bool = False
    ocr_backend: OcrBackend | None = None
    char_count: int = 0


class PageProgressItem(BaseModel):
    """Per-page progress entry exposed during and after analysis."""

    page_no: int
    status: PageProgressStatus = "pending"
    kind: PageKind | None = None
    source_tier: SourceTier | None = None
    mean_confidence: float | None = None
    vlm_used: bool = False
    ocr_backend: OcrBackend | None = None
    duration_ms: int | None = None
    message: str = ""


class AnalysisProgress(BaseModel):
    """Live progress snapshot for a PDF analysis job."""

    file_id: str
    filename: str
    stage: AnalysisStage = "idle"
    stage_label: str = ""
    current_page: int = 0
    total_pages: int = 0
    completed_pages: int = 0
    percent: int = 0
    elapsed_sec: float = 0.0
    eta_sec: float | None = None
    pages: list[PageProgressItem] = Field(default_factory=list)
    error: str | None = None


class FieldValue(BaseModel):
    """Extracted contract field with source evidence and highlight boxes."""

    key: str
    label: str
    value: str = ""
    raw_value: str = ""
    evidence: str = ""
    page: int | None = None
    bboxes: list[NormalizedBBox] = Field(default_factory=list)
    confidence: float = 0.0
    low_confidence: bool = False
    method: str = "empty"


class ContractAnalysis(BaseModel):
    """Full analysis payload returned for an uploaded contract PDF."""

    file_id: str
    filename: str
    total_pages: int
    pages: list[PageSummary] = Field(default_factory=list)
    fields: dict[str, FieldValue] = Field(default_factory=dict)
    extraction_mode_used: str = "local"
    provider_used: str | None = None
    model_used: str | None = None
    ocr_device_requested: OcrDevice = "auto"
    ocr_backend_used: OcrBackend | None = None
    force_ocr: bool = False
    warnings: list[str] = Field(default_factory=list)
    status: FileStatus = "ready"
    saved_row: int | None = None
    archived_filename: str | None = None


class AnalyzeRequest(BaseModel):
    """Optional parameters for triggering contract analysis."""

    extract_mode: ExtractMode = "auto"
    api_provider: str | None = None
    api_model: str | None = None
    ocr_device: OcrDevice = "auto"
    force_ocr: bool = False
    fallback_vlm: bool = False
    ocr_dpi: int | None = None
    ocr_min_conf: float | None = None


class DuplicateCheckRequest(BaseModel):
    """Payload to check whether a contract already exists in the Excel file."""

    contract_no: str = ""
    source_filename: str = ""


class DuplicateMatch(BaseModel):
    """A matching existing row inside the Excel summary sheet."""

    row_index: int
    matched_by: list[str] = Field(default_factory=list)
    existing_record: dict[str, str] = Field(default_factory=dict)


class SaveContractRequest(BaseModel):
    """Payload submitted when saving a reviewed contract to Excel."""

    file_id: str
    fields: dict[str, str] = Field(default_factory=dict)
    mode: SaveMode = "append"
    overwrite_row: int | None = None


class SaveContractResponse(BaseModel):
    """Result after writing a contract record and archiving the PDF."""

    ok: bool = True
    row_index: int
    mode: SaveMode
    excel_path: str
    archived_path: str | None = None
    archived_filename: str | None = None
    record: dict[str, str] = Field(default_factory=dict)
    total_records: int = 0
