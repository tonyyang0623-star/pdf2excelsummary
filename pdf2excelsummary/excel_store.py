"""Fixed Excel summary workbook manager and PDF archiving helpers."""

from __future__ import annotations

import shutil
import threading
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .models import DuplicateMatch, EXCEL_COLUMNS, SaveMode

SHEET_NAME = "合約彙整"

_COLUMN_WIDTHS: dict[str, int] = {
    "contract_no": 18,
    "contract_name": 30,
    "contract_type": 18,
    "party_a_name": 26,
    "party_a_tax_id": 14,
    "party_b_name": 26,
    "party_b_tax_id": 14,
    "sign_date": 14,
    "start_date": 14,
    "end_date": 14,
    "auto_renewal": 32,
    "notes": 28,
    "source_filename": 28,
    "updated_at": 20,
}

_HEADER_FILL = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
_HEADER_FONT = Font(name="Microsoft JhengHei", size=11, bold=True, color="FFFFFF")
_BODY_FONT = Font(name="Microsoft JhengHei", size=10, color="1F2937")
_THIN_SIDE = Side(style="thin", color="CBD5E1")
_CELL_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)
_HEADER_ALIGN = Alignment(horizontal="center", vertical="center", wrap_text=True)
_BODY_ALIGN_LEFT = Alignment(horizontal="left", vertical="center", wrap_text=True)
_BODY_ALIGN_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
_CENTER_COLS = frozenset(
    {"contract_no", "contract_type", "party_a_tax_id", "party_b_tax_id", "sign_date", "start_date", "end_date", "updated_at"}
)


class ExcelLockedError(PermissionError):
    """Raised when the target Excel workbook is currently open in another application."""


def _init_workbook(path: Path) -> Workbook:
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_NAME
    ws.freeze_panes = "A2"

    for col_idx, (key, label) in enumerate(EXCEL_COLUMNS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=label)
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = _HEADER_ALIGN
        cell.border = _CELL_BORDER
        col_letter = get_column_letter(col_idx)
        ws.column_dimensions[col_letter].width = _COLUMN_WIDTHS.get(key, 20)

    ws.row_dimensions[1].height = 28
    ws.auto_filter.ref = f"A1:{get_column_letter(len(EXCEL_COLUMNS))}1"
    return wb


class ExcelSummaryStore:
    """Thread-safe wrapper around the single fixed contracts_summary.xlsx workbook."""

    def __init__(self, excel_path: Path) -> None:
        self.excel_path = excel_path
        self._lock = threading.Lock()

    def ensure_exists(self) -> Path:
        with self._lock:
            if not self.excel_path.exists():
                wb = _init_workbook(self.excel_path)
                self._save_workbook(wb)
            return self.excel_path

    def _save_workbook(self, wb: Workbook) -> None:
        self.excel_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            wb.save(self.excel_path)
        except PermissionError as exc:
            raise ExcelLockedError(
                f"Excel 檔案目前正被其他程式開啟（例如 Microsoft Excel），請先關閉 {self.excel_path.name} 後再重試。"
            ) from exc

    def _load_or_create(self) -> Workbook:
        if not self.excel_path.exists():
            return _init_workbook(self.excel_path)
        wb = load_workbook(self.excel_path)
        if SHEET_NAME not in wb.sheetnames:
            ws = wb.active
            ws.title = SHEET_NAME
        return wb

    def list_records(self) -> list[dict[str, object]]:
        """Read all stored contract rows with their 1-based Excel row index."""
        with self._lock:
            if not self.excel_path.exists():
                return []
            wb = load_workbook(self.excel_path, read_only=True, data_only=True)
            try:
                ws = wb[SHEET_NAME] if SHEET_NAME in wb.sheetnames else wb.active
                records: list[dict[str, object]] = []
                for row_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
                    if not row or all(v is None or str(v).strip() == "" for v in row):
                        continue
                    rec: dict[str, object] = {"row_index": row_idx}
                    for col_idx, (key, _) in enumerate(EXCEL_COLUMNS):
                        val = row[col_idx] if col_idx < len(row) else ""
                        rec[key] = "" if val is None else str(val).strip()
                    records.append(rec)
                return records
            finally:
                wb.close()

    def count(self) -> int:
        return len(self.list_records())

    def check_duplicate(self, contract_no: str, source_filename: str) -> list[DuplicateMatch]:
        """Find existing rows matching non-empty contract_no or source_filename."""
        cno = (contract_no or "").strip().lower()
        fname = (source_filename or "").strip().lower()
        matches: list[DuplicateMatch] = []

        for rec in self.list_records():
            reasons: list[str] = []
            existing_cno = str(rec.get("contract_no", "")).strip().lower()
            existing_fname = str(rec.get("source_filename", "")).strip().lower()
            if cno and existing_cno and cno == existing_cno:
                reasons.append("合約編號")
            if fname and existing_fname and fname == existing_fname:
                reasons.append("來源 PDF 檔名")
            if reasons:
                row_index = int(rec["row_index"])  # type: ignore[arg-type]
                str_rec = {k: str(v) for k, v in rec.items() if k != "row_index"}
                matches.append(
                    DuplicateMatch(
                        row_index=row_index,
                        matched_by=reasons,
                        existing_record=str_rec,
                    )
                )
        return matches

    def save_record(
        self,
        fields: dict[str, str],
        *,
        source_filename: str,
        mode: SaveMode = "append",
        overwrite_row: int | None = None,
    ) -> tuple[int, dict[str, str], int]:
        """Append or overwrite a row in contracts_summary.xlsx.

        Returns (saved_row_index, saved_record_dict, total_records).
        """
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        record: dict[str, str] = {}
        for key, _ in EXCEL_COLUMNS:
            if key == "source_filename":
                record[key] = source_filename.strip()
            elif key == "updated_at":
                record[key] = now_str
            else:
                record[key] = str(fields.get(key, "") or "").strip()

        with self._lock:
            wb = self._load_or_create()
            ws = wb[SHEET_NAME]

            if mode == "overwrite" and overwrite_row is not None and overwrite_row >= 2:
                target_row = overwrite_row
            else:
                target_row = max(2, ws.max_row + 1)

            for col_idx, (key, _) in enumerate(EXCEL_COLUMNS, start=1):
                cell = ws.cell(row=target_row, column=col_idx, value=record[key])
                cell.font = _BODY_FONT
                cell.border = _CELL_BORDER
                cell.alignment = _BODY_ALIGN_CENTER if key in _CENTER_COLS else _BODY_ALIGN_LEFT
                # Force text format for IDs and dates so Excel won't drop leading zeros
                if key in ("party_a_tax_id", "party_b_tax_id", "contract_no", "sign_date", "start_date", "end_date"):
                    cell.number_format = "@"

            ws.row_dimensions[target_row].height = 24
            last_col = get_column_letter(len(EXCEL_COLUMNS))
            ws.auto_filter.ref = f"A1:{last_col}{max(1, ws.max_row)}"
            self._save_workbook(wb)

            total_rows = 0
            for row in ws.iter_rows(min_row=2, values_only=True):
                if row and any(v is not None and str(v).strip() != "" for v in row):
                    total_rows += 1

        return target_row, record, total_rows


def archive_pdf(src_pdf: Path, completed_dir: Path, *, original_filename: str | None = None) -> Path:
    """Move a saved PDF into completed_dir without overwriting existing files."""
    completed_dir.mkdir(parents=True, exist_ok=True)
    base_name = original_filename or src_pdf.name
    base_path = Path(base_name)
    target = completed_dir / base_path.name
    if target.resolve() == src_pdf.resolve():
        return target
    if target.exists():
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        candidate = completed_dir / f"{base_path.stem}_{stamp}{base_path.suffix}"
        counter = 1
        while candidate.exists():
            candidate = completed_dir / f"{base_path.stem}_{stamp}_{counter}{base_path.suffix}"
            counter += 1
        target = candidate
    shutil.move(str(src_pdf), str(target))
    return target
