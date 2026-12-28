"""FastAPI backend server for pdf2excelsummary."""

from __future__ import annotations

import asyncio
import os
import re
import sys
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf
from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from .excel_store import ExcelLockedError, ExcelSummaryStore, archive_pdf
from .extractor import analyze_contract_pdf
from .llm_extractor import get_available_providers, resolve_llm_config
from .pdf_pipeline import detect_ocr_runtime, format_ocr_backend_label
from .models import (
    AnalysisProgress,
    AnalyzeRequest,
    CONTRACT_FIELDS,
    ContractAnalysis,
    DuplicateCheckRequest,
    EXCEL_COLUMNS,
    FileStatus,
    PageExtractResult,
    PageProgressItem,
    SaveContractRequest,
    SaveContractResponse,
)

def _get_runtime_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _get_static_dir() -> Path:
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidate = Path(meipass) / "pdf2excelsummary" / "static"
            if candidate.is_dir():
                return candidate
    return Path(__file__).resolve().parent / "static"


PROJECT_ROOT = _get_runtime_root()
STATIC_DIR = _get_static_dir()

_UNSAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _sanitize_filename(raw_name: str) -> str:
    base = Path(raw_name or "contract.pdf").name
    cleaned = _UNSAFE_FILENAME_RE.sub("_", base).strip(" .")
    if not cleaned:
        cleaned = "contract.pdf"
    if not cleaned.lower().endswith(".pdf"):
        cleaned = f"{cleaned}.pdf"
    return cleaned


@dataclass
class SessionFile:
    file_id: str
    filename: str
    pdf_path: Path
    status: FileStatus = "uploaded"
    total_pages: int = 0
    analysis: ContractAnalysis | None = None
    pages: list[PageExtractResult] = field(default_factory=list)
    error: str | None = None
    saved_row: int | None = None
    archived_filename: str | None = None
    progress: AnalysisProgress | None = None
    progress_started_at: float | None = None
    progress_parsing_started_at: float | None = None
    progress_lock: threading.Lock = field(default_factory=threading.Lock)


def _ensure_page_items(prog: AnalysisProgress, total_pages: int) -> None:
    total = max(0, total_pages)
    if len(prog.pages) != total:
        prog.pages = [PageProgressItem(page_no=i) for i in range(1, total + 1)]
    prog.total_pages = total


def _init_progress(item: SessionFile) -> None:
    now = time.perf_counter()
    with item.progress_lock:
        item.progress_started_at = now
        item.progress_parsing_started_at = None
        item.progress = AnalysisProgress(
            file_id=item.file_id,
            filename=item.filename,
            stage="preparing",
            stage_label="準備解析 PDF…",
            current_page=0,
            total_pages=item.total_pages,
            completed_pages=0,
            percent=2,
            elapsed_sec=0.0,
            eta_sec=None,
            pages=[PageProgressItem(page_no=i) for i in range(1, max(0, item.total_pages) + 1)],
            error=None,
        )


def _apply_progress_event(item: SessionFile, event: dict[str, Any]) -> None:
    ev_type = event.get("type")
    log_line: str | None = None
    now = time.perf_counter()

    with item.progress_lock:
        if item.progress is None:
            _init_progress_unlocked = AnalysisProgress(
                file_id=item.file_id,
                filename=item.filename,
                total_pages=item.total_pages,
                pages=[PageProgressItem(page_no=i) for i in range(1, max(0, item.total_pages) + 1)],
            )
            item.progress = _init_progress_unlocked
            item.progress_started_at = now

        prog = item.progress
        if item.progress_started_at is not None:
            prog.elapsed_sec = round(max(0.0, now - item.progress_started_at), 1)

        if ev_type == "init":
            total = int(event.get("total_pages") or item.total_pages or 0)
            _ensure_page_items(prog, total)
            prog.stage = "parsing_pages"
            prog.stage_label = f"開始逐頁解析（共 {total} 頁）…"
            prog.percent = 5
            item.progress_parsing_started_at = now
        elif ev_type == "loading_ocr":
            page_no = int(event.get("page_no") or 0)
            total = int(event.get("total_pages") or prog.total_pages or 0)
            _ensure_page_items(prog, total)
            prog.stage = "loading_ocr"
            prog.stage_label = "首次載入 RapidOCR（繁體中文）模型中，請稍候…"
            prog.current_page = page_no
            if 1 <= page_no <= len(prog.pages):
                p = prog.pages[page_no - 1]
                p.status = "running"
                p.kind = "ocr"
                p.message = "載入 OCR 模型中…"
        elif ev_type == "ocr_ready":
            page_no = int(event.get("page_no") or 0)
            total = int(event.get("total_pages") or prog.total_pages or 0)
            _ensure_page_items(prog, total)
            backend = event.get("ocr_backend")
            backend_tag = f" [{format_ocr_backend_label(backend)}]" if backend else ""
            prog.stage = "parsing_pages"
            prog.stage_label = f"正在進行第 {page_no}/{total} 頁本地 OCR{backend_tag}辨識…"
            prog.current_page = page_no
            if 1 <= page_no <= len(prog.pages):
                p = prog.pages[page_no - 1]
                p.status = "running"
                p.kind = "ocr"
                if backend:
                    p.ocr_backend = backend
                p.message = f"本地 OCR{backend_tag} 辨識中…"
        elif ev_type == "page_start":
            page_no = int(event.get("page_no") or 0)
            total = int(event.get("total_pages") or prog.total_pages or 0)
            _ensure_page_items(prog, total)
            msg = str(event.get("message") or "解析中…")
            prog.stage = "parsing_pages"
            prog.current_page = page_no
            prog.stage_label = f"正在解析第 {page_no}/{total} 頁（{msg}）"
            if 1 <= page_no <= len(prog.pages):
                p = prog.pages[page_no - 1]
                p.status = "running"
                p.kind = event.get("kind")
                if event.get("ocr_backend"):
                    p.ocr_backend = event.get("ocr_backend")
                p.message = msg
        elif ev_type == "vlm_start":
            page_no = int(event.get("page_no") or 0)
            total = int(event.get("total_pages") or prog.total_pages or 0)
            _ensure_page_items(prog, total)
            msg = str(event.get("message") or "VLM 補救中…")
            prog.stage = "parsing_pages"
            prog.current_page = page_no
            prog.stage_label = f"第 {page_no}/{total} 頁 VLM 補救中…"
            if 1 <= page_no <= len(prog.pages):
                p = prog.pages[page_no - 1]
                p.status = "running"
                if event.get("ocr_backend"):
                    p.ocr_backend = event.get("ocr_backend")
                p.message = msg
        elif ev_type == "page_done":
            page_no = int(event.get("page_no") or 0)
            total = int(event.get("total_pages") or prog.total_pages or 0)
            _ensure_page_items(prog, total)
            msg = str(event.get("message") or "完成")
            duration_ms = int(event.get("duration_ms") or 0)
            if 1 <= page_no <= len(prog.pages):
                p = prog.pages[page_no - 1]
                p.status = "done"
                p.kind = event.get("kind")
                p.source_tier = event.get("source_tier")
                p.mean_confidence = event.get("mean_confidence")
                p.vlm_used = bool(event.get("vlm_used"))
                if event.get("ocr_backend"):
                    p.ocr_backend = event.get("ocr_backend")
                p.duration_ms = duration_ms
                p.message = msg

            completed = sum(1 for p in prog.pages if p.status == "done")
            prog.completed_pages = completed
            prog.current_page = page_no
            prog.stage = "parsing_pages"
            if total > 0:
                prog.percent = min(90, 5 + int(round((completed / total) * 85)))
            else:
                prog.percent = 90

            if (
                0 < completed < total
                and item.progress_parsing_started_at is not None
            ):
                elapsed_parsing = max(0.0, now - item.progress_parsing_started_at)
                prog.eta_sec = round((elapsed_parsing / completed) * (total - completed), 1)
            elif completed >= total:
                prog.eta_sec = None

            prog.stage_label = f"已完成 {completed}/{total} 頁（最新：第 {page_no} 頁 {msg}）"
            log_line = f"[辨識] {item.filename} 第 {page_no}/{total} 頁：{msg}（{duration_ms / 1000.0:.2f}s）"
        elif ev_type == "stage":
            stage = event.get("stage")
            if stage in ("preparing", "loading_ocr", "parsing_pages", "extracting_fields", "done", "error", "idle"):
                prog.stage = stage
            prog.stage_label = str(event.get("stage_label") or prog.stage_label)
            if stage == "extracting_fields":
                prog.percent = max(prog.percent, 92)
                prog.eta_sec = None

    if log_line:
        print(log_line, flush=True)


def _finish_progress(item: SessionFile, *, error: str | None = None) -> None:
    now = time.perf_counter()
    with item.progress_lock:
        if item.progress is None:
            item.progress = AnalysisProgress(
                file_id=item.file_id,
                filename=item.filename,
                total_pages=item.total_pages,
                pages=[PageProgressItem(page_no=i) for i in range(1, max(0, item.total_pages) + 1)],
            )
        prog = item.progress
        if item.progress_started_at is not None:
            prog.elapsed_sec = round(max(0.0, now - item.progress_started_at), 1)
        if error is None:
            prog.stage = "done"
            prog.stage_label = "辨識與欄位抽取完成"
            prog.completed_pages = sum(1 for p in prog.pages if p.status == "done")
            prog.percent = 100
            prog.eta_sec = 0.0
            prog.error = None
        else:
            prog.stage = "error"
            prog.stage_label = "辨識失敗"
            prog.eta_sec = None
            prog.error = error
            for p in prog.pages:
                if p.status == "running":
                    p.status = "error"
                    p.message = "辨識中斷"


def _snapshot_progress(item: SessionFile) -> AnalysisProgress:
    now = time.perf_counter()
    with item.progress_lock:
        if item.progress is None:
            return AnalysisProgress(
                file_id=item.file_id,
                filename=item.filename,
                stage="idle",
                stage_label="尚未開始辨識",
                current_page=0,
                total_pages=item.total_pages,
                completed_pages=0,
                percent=0,
                elapsed_sec=0.0,
                eta_sec=None,
                pages=[PageProgressItem(page_no=i) for i in range(1, max(0, item.total_pages) + 1)],
                error=item.error,
            )
        snap = item.progress.model_copy(deep=True)
        if snap.stage not in ("idle", "done", "error") and item.progress_started_at is not None:
            snap.elapsed_sec = round(max(0.0, now - item.progress_started_at), 1)
        return snap


class SessionStore:
    """In-memory session registry and bounded LRU cache for rendered PDF page PNGs."""

    def __init__(self, *, max_cached_pages: int = 60) -> None:
        self._files: dict[str, SessionFile] = {}
        self._page_cache: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()
        self._max_cached_pages = max_cached_pages
        self._lock = threading.Lock()

    def add_file(self, item: SessionFile) -> None:
        with self._lock:
            self._files[item.file_id] = item

    def get_file(self, file_id: str) -> SessionFile | None:
        with self._lock:
            return self._files.get(file_id)

    def get_cached_page(self, file_id: str, page_no: int, dpi: int) -> bytes | None:
        key = (file_id, page_no, dpi)
        with self._lock:
            data = self._page_cache.get(key)
            if data is not None:
                self._page_cache.move_to_end(key)
            return data

    def put_cached_page(self, file_id: str, page_no: int, dpi: int, png_bytes: bytes) -> None:
        key = (file_id, page_no, dpi)
        with self._lock:
            self._page_cache[key] = png_bytes
            self._page_cache.move_to_end(key)
            while len(self._page_cache) > self._max_cached_pages:
                self._page_cache.popitem(last=False)


def create_app(
    *,
    base_dir: Path | None = None,
) -> FastAPI:
    root = (base_dir or PROJECT_ROOT).resolve()
    load_dotenv(root / ".env", override=False)

    uploads_dir = root / "uploads"
    output_excel_dir = root / "output_excel"
    completed_dir = root / "completed_pdf"
    excel_path = output_excel_dir / "contracts_summary.xlsx"

    for d in (uploads_dir, output_excel_dir, completed_dir):
        d.mkdir(parents=True, exist_ok=True)

    excel_store = ExcelSummaryStore(excel_path)
    sessions = SessionStore()

    app = FastAPI(title="pdf2excelsummary", version="0.1.0")
    app.state.excel_store = excel_store
    app.state.sessions = sessions
    app.state.uploads_dir = uploads_dir
    app.state.completed_dir = completed_dir

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        html_path = STATIC_DIR / "index.html"
        if not html_path.is_file():
            return HTMLResponse("<h1>pdf2excelsummary</h1><p>Static UI not found.</p>")
        return HTMLResponse(html_path.read_text(encoding="utf-8"))

    @app.get("/api/config")
    async def get_config() -> dict:
        providers = get_available_providers()
        default_provider = (os.getenv("DEFAULT_PROVIDER") or "gemini").strip().lower()
        llm_ready_any = any(providers.values())
        resolved_default = resolve_llm_config(default_provider)
        raw_ocr_device = (os.getenv("OCR_DEVICE") or "auto").strip().lower()
        default_ocr_device = raw_ocr_device if raw_ocr_device in ("auto", "gpu", "cpu") else "auto"
        default_force_ocr = (os.getenv("OCR_FORCE_LOCAL") or "").strip().lower() in ("1", "true", "yes", "on")
        ocr_runtime = detect_ocr_runtime().to_dict()
        return {
            "excel_path": str(excel_path),
            "excel_filename": excel_path.name,
            "excel_count": excel_store.count(),
            "completed_dir": str(completed_dir),
            "default_provider": default_provider,
            "default_provider_ready": resolved_default.is_ready,
            "providers": providers,
            "llm_ready_any": llm_ready_any,
            "default_ocr_device": default_ocr_device,
            "default_force_ocr": default_force_ocr,
            "ocr_runtime": ocr_runtime,
            "ocr_dpi": int(os.getenv("OCR_DPI") or 200),
            "ocr_min_conf": float(os.getenv("OCR_MIN_CONF") or 0.78),
            "fields": [
                {
                    "key": f.key,
                    "label": f.label,
                    "group": f.group,
                    "kind": f.kind,
                    "placeholder": f.placeholder,
                    "hint": f.hint,
                }
                for f in CONTRACT_FIELDS
            ],
            "excel_columns": [{"key": k, "label": label} for k, label in EXCEL_COLUMNS],
        }

    @app.post("/api/upload")
    async def upload_pdfs(files: list[UploadFile] = File(...)) -> dict:
        if not files:
            raise HTTPException(status_code=400, detail="請至少選擇一個 PDF 檔案。")

        uploaded: list[dict] = []
        errors: list[dict] = []

        for upload in files:
            orig_name = upload.filename or "contract.pdf"
            safe_name = _sanitize_filename(orig_name)
            if not orig_name.lower().endswith(".pdf"):
                errors.append({"filename": orig_name, "error": "僅支援 .pdf 檔案。"})
                continue

            data = await upload.read()
            if not data or not data.startswith(b"%PDF"):
                errors.append({"filename": orig_name, "error": "檔案內容不是有效的 PDF。"})
                continue

            file_id = uuid.uuid4().hex[:12]
            file_dir = uploads_dir / file_id
            file_dir.mkdir(parents=True, exist_ok=True)
            pdf_path = file_dir / safe_name
            pdf_path.write_bytes(data)

            try:
                with pymupdf.open(pdf_path) as doc:
                    total_pages = len(doc)
            except Exception as exc:
                pdf_path.unlink(missing_ok=True)
                errors.append({"filename": orig_name, "error": f"PDF 無法開啟：{exc}"})
                continue

            item = SessionFile(
                file_id=file_id,
                filename=safe_name,
                pdf_path=pdf_path,
                status="uploaded",
                total_pages=total_pages,
            )
            sessions.add_file(item)
            uploaded.append(
                {
                    "file_id": file_id,
                    "filename": safe_name,
                    "total_pages": total_pages,
                    "status": "uploaded",
                }
            )

        if not uploaded and errors:
            raise HTTPException(status_code=400, detail=errors[0]["error"])

        return {"files": uploaded, "errors": errors}

    @app.get("/api/analyze/{file_id}/progress", response_model=AnalysisProgress)
    async def analyze_progress(file_id: str) -> AnalysisProgress:
        item = sessions.get_file(file_id)
        if item is None:
            raise HTTPException(status_code=404, detail="找不到指定的上傳檔案。")
        return _snapshot_progress(item)

    @app.post("/api/analyze/{file_id}")
    async def analyze_file(file_id: str, req: AnalyzeRequest | None = None) -> ContractAnalysis:
        item = sessions.get_file(file_id)
        if item is None or not item.pdf_path.is_file():
            raise HTTPException(status_code=404, detail="找不到指定的上傳檔案。")

        params = req or AnalyzeRequest()
        item.status = "analyzing"
        item.error = None
        _init_progress(item)

        try:
            analysis, pages = await asyncio.to_thread(
                analyze_contract_pdf,
                item.pdf_path,
                file_id=item.file_id,
                display_filename=item.filename,
                extract_mode=params.extract_mode,
                api_provider=params.api_provider,
                api_model=params.api_model,
                ocr_device=params.ocr_device,
                force_ocr=params.force_ocr,
                fallback_vlm=params.fallback_vlm,
                ocr_dpi=params.ocr_dpi,
                ocr_min_conf=params.ocr_min_conf,
                on_event=lambda ev: _apply_progress_event(item, ev),
            )
        except Exception as exc:
            item.status = "error"
            item.error = str(exc)
            _finish_progress(item, error=str(exc))
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        _finish_progress(item)

        if item.saved_row is not None:
            analysis.status = "saved"
            analysis.saved_row = item.saved_row
            analysis.archived_filename = item.archived_filename
            item.status = "saved"
        else:
            item.status = "ready"

        item.analysis = analysis
        item.pages = pages
        item.total_pages = analysis.total_pages
        return analysis

    @app.get("/api/pdf/{file_id}/info")
    async def pdf_info(file_id: str) -> dict:
        item = sessions.get_file(file_id)
        if item is None or not item.pdf_path.is_file():
            raise HTTPException(status_code=404, detail="找不到指定的 PDF 檔案。")

        pages_meta: list[dict] = []
        if item.analysis is not None:
            pages_meta = [p.model_dump() for p in item.analysis.pages]
        else:
            with pymupdf.open(item.pdf_path) as doc:
                for i in range(len(doc)):
                    r = doc[i].rect
                    pages_meta.append(
                        {
                            "page_no": i + 1,
                            "kind": "text",
                            "source_tier": "text",
                            "mean_confidence": 1.0,
                            "width": float(r.width),
                            "height": float(r.height),
                            "vlm_used": False,
                            "char_count": 0,
                        }
                    )

        return {
            "file_id": item.file_id,
            "filename": item.filename,
            "total_pages": len(pages_meta),
            "status": item.status,
            "pages": pages_meta,
        }

    @app.get("/api/pdf/{file_id}/page/{page_no}")
    async def pdf_page_image(
        file_id: str,
        page_no: int,
        dpi: int = Query(default=150, ge=72, le=250),
    ) -> Response:
        item = sessions.get_file(file_id)
        if item is None or not item.pdf_path.is_file():
            raise HTTPException(status_code=404, detail="找不到指定的 PDF 檔案。")

        cached = sessions.get_cached_page(file_id, page_no, dpi)
        if cached is not None:
            return Response(
                content=cached,
                media_type="image/png",
                headers={"Cache-Control": "private, max-age=300"},
            )

        def _render() -> bytes:
            with pymupdf.open(item.pdf_path) as doc:
                if page_no < 1 or page_no > len(doc):
                    raise IndexError("頁碼超出範圍。")
                pix = doc[page_no - 1].get_pixmap(dpi=dpi, alpha=False)
                return pix.tobytes("png")

        try:
            png_bytes = await asyncio.to_thread(_render)
        except IndexError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        sessions.put_cached_page(file_id, page_no, dpi, png_bytes)
        return Response(
            content=png_bytes,
            media_type="image/png",
            headers={"Cache-Control": "private, max-age=300"},
        )

    @app.post("/api/excel/check-duplicate")
    async def check_duplicate(req: DuplicateCheckRequest) -> dict:
        matches = excel_store.check_duplicate(req.contract_no, req.source_filename)
        return {
            "has_duplicate": len(matches) > 0,
            "matches": [m.model_dump() for m in matches],
        }

    @app.post("/api/excel/save", response_model=SaveContractResponse)
    async def save_contract(req: SaveContractRequest) -> SaveContractResponse:
        item = sessions.get_file(req.file_id)
        if item is None:
            raise HTTPException(status_code=404, detail="找不到指定的檔案工作階段。")

        try:
            row_index, saved_record, total_records = excel_store.save_record(
                req.fields,
                source_filename=item.filename,
                mode=req.mode,
                overwrite_row=req.overwrite_row,
            )
        except ExcelLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"寫入 Excel 失敗：{exc}") from exc

        archived_path_str: str | None = None
        archived_filename: str | None = item.archived_filename
        if item.pdf_path.is_file():
            try:
                moved_to = archive_pdf(
                    item.pdf_path,
                    completed_dir,
                    original_filename=item.filename,
                )
                item.pdf_path = moved_to
                archived_path_str = str(moved_to)
                archived_filename = moved_to.name
                item.archived_filename = archived_filename
                # Remove empty upload temp dir if possible
                try:
                    parent = uploads_dir / item.file_id
                    if parent.is_dir() and not any(parent.iterdir()):
                        parent.rmdir()
                except OSError:
                    pass
            except Exception:
                archived_path_str = str(item.pdf_path)

        item.status = "saved"
        item.saved_row = row_index
        if item.analysis is not None:
            item.analysis.status = "saved"
            item.analysis.saved_row = row_index
            item.analysis.archived_filename = archived_filename

        return SaveContractResponse(
            ok=True,
            row_index=row_index,
            mode=req.mode,
            excel_path=str(excel_path),
            archived_path=archived_path_str,
            archived_filename=archived_filename,
            record=saved_record,
            total_records=total_records,
        )

    @app.get("/api/excel/records")
    async def list_excel_records() -> dict:
        records = excel_store.list_records()
        return {
            "excel_path": str(excel_path),
            "total": len(records),
            "columns": [{"key": k, "label": label} for k, label in EXCEL_COLUMNS],
            "records": records,
        }

    @app.get("/api/excel/download")
    async def download_excel() -> FileResponse:
        target = excel_store.ensure_exists()
        return FileResponse(
            path=str(target),
            filename=target.name,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    @app.post("/api/excel/open")
    async def open_excel_local() -> dict:
        target = excel_store.ensure_exists()
        if os.name == "nt":
            try:
                os.startfile(str(target))  # type: ignore[attr-defined]
                return {"ok": True, "path": str(target)}
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"無法在本機開啟檔案：{exc}") from exc
        raise HTTPException(status_code=501, detail="目前僅支援於 Windows 本機直接開啟 Excel 檔案。")

    return app


app = create_app()
