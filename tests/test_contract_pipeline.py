"""End-to-end test suite for pdf2excelsummary."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pymupdf
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image, ImageDraw, ImageFont

from pdf2excelsummary.bbox_locator import locate_field_bboxes
from pdf2excelsummary.classifier import classify_page
from pdf2excelsummary.date_utils import extract_date_range, normalize_date
from pdf2excelsummary.excel_store import (
    ExcelLockedError,
    ExcelSummaryStore,
    SHEET_NAME,
    archive_pdf,
)
from pdf2excelsummary.extractor import analyze_contract_pdf
from pdf2excelsummary.models import EXCEL_COLUMNS
from pdf2excelsummary.pdf_pipeline import LocalOcrEngine, OcrRuntimeInfo, detect_ocr_runtime
from pdf2excelsummary.server import create_app

FONT_PATH = Path(r"C:\Windows\Fonts\msjh.ttc")


def _resolve_test_font() -> Path:
    candidates: list[Path] = []
    env_font = os.environ.get("PDF2EXCEL_TEST_FONT", "").strip()
    if env_font:
        candidates.append(Path(env_font))
    candidates.extend(
        [
            FONT_PATH,
            Path(r"C:\Windows\Fonts\mingliu.ttc"),
            Path(r"C:\Windows\Fonts\msyh.ttc"),
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "Required Traditional Chinese font not found. "
        "Install a CJK font or set PDF2EXCEL_TEST_FONT."
    )


def _build_contract_pdf(pdf_path: Path) -> None:
    """Create a 2-page hybrid Traditional Chinese contract PDF.

    Page 1: Native vector text (contract number, title, Party A/B & tax IDs).
    Page 2: Scanned image (ROC signing date, period date range, auto-renewal clause).
    """
    font_path = _resolve_test_font()

    doc = pymupdf.open()

    # Page 1 - Native vector text
    p1 = doc.new_page(width=595, height=842)
    p1.insert_font(fontname="msjh", fontfile=str(font_path))
    p1.insert_text((150, 72), "資訊系統維護服務合約書", fontname="msjh", fontsize=20)
    p1.insert_text((60, 120), "合約編號：CTR-2026-088", fontname="msjh", fontsize=12)
    p1.insert_text((60, 165), "立合約書人：", fontname="msjh", fontsize=12)
    p1.insert_text((60, 200), "甲方：台灣星光科技有限公司", fontname="msjh", fontsize=12)
    p1.insert_text((60, 225), "統一編號：12345678", fontname="msjh", fontsize=12)
    p1.insert_text((60, 270), "乙方：大華數位顧問股份有限公司", fontname="msjh", fontsize=12)
    p1.insert_text((60, 295), "統一編號：87654321", fontname="msjh", fontsize=12)
    p1.insert_text(
        (60, 355),
        "第一條 服務範圍：乙方提供甲方核心系統全年維護與技術支援服務。",
        fontname="msjh",
        fontsize=11,
    )

    # Page 2 - Scanned image page (no text layer)
    img_w, img_h = 1654, 2339
    img = Image.new("RGB", (img_w, img_h), "white")
    draw = ImageDraw.Draw(img)
    body_font = ImageFont.truetype(str(font_path), 42)
    draw.text((130, 220), "第二條 合約期間", fill="black", font=body_font)
    draw.text(
        (130, 310),
        "本合約有效期間自民國115年3月1日起至民國116年2月28日止。",
        fill="black",
        font=body_font,
    )
    draw.text((130, 460), "第三條 自動續約條款", fill="black", font=body_font)
    draw.text(
        (130, 550),
        "期滿前三十日未以書面通知不續約者，視同自動續約一年。",
        fill="black",
        font=body_font,
    )
    draw.text(
        (130, 820),
        "簽約日期：中華民國115年2月15日",
        fill="black",
        font=body_font,
    )

    img_tmp = pdf_path.with_suffix(".p2.png")
    img.save(img_tmp, format="PNG")
    try:
        p2 = doc.new_page(width=595, height=842)
        p2.insert_image(p2.rect, filename=str(img_tmp))
    finally:
        img_tmp.unlink(missing_ok=True)

    doc.save(pdf_path)
    doc.close()


class _FakeLlmCompletions:
    def __init__(self, reply_obj: dict | Exception) -> None:
        self._reply_obj = reply_obj
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if isinstance(self._reply_obj, Exception):
            raise self._reply_obj
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=json.dumps(self._reply_obj, ensure_ascii=False))
                )
            ]
        )


def _make_fake_llm_client(reply_obj: dict | Exception):
    return SimpleNamespace(chat=SimpleNamespace(completions=_FakeLlmCompletions(reply_obj)))


class DateUtilsTests(unittest.TestCase):
    def test_roc_and_gregorian_normalization(self) -> None:
        self.assertEqual(normalize_date("中華民國115年3月1日"), "2026-03-01")
        self.assertEqual(normalize_date("民國 115 年 02 月 15 日"), "2026-02-15")
        self.assertEqual(normalize_date("115.03.01"), "2026-03-01")
        self.assertEqual(normalize_date("115/3/1"), "2026-03-01")
        self.assertEqual(normalize_date("一百一十五年三月一日"), "2026-03-01")
        self.assertEqual(normalize_date("2026/02/28"), "2026-02-28")
        self.assertEqual(normalize_date("2026年12月31日"), "2026-12-31")
        self.assertEqual(normalize_date("March 1, 2026"), "2026-03-01")
        self.assertEqual(normalize_date("2026-02-30"), "")

    def test_extract_date_range(self) -> None:
        s, e = extract_date_range("自民國115年3月1日起至民國116年2月28日止")
        self.assertEqual(s, "2026-03-01")
        self.assertEqual(e, "2027-02-28")


class HybridContractPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp_dir = Path(cls._tmp.name)
        cls.sample_pdf = cls.tmp_dir / "sample_contract.pdf"
        _build_contract_pdf(cls.sample_pdf)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_classifier_routes_hybrid_pages(self) -> None:
        with pymupdf.open(self.sample_pdf) as doc:
            self.assertEqual(classify_page(doc[0]).kind, "text")
            self.assertEqual(classify_page(doc[1]).kind, "ocr")

    def test_local_hybrid_extraction_and_bboxes(self) -> None:
        analysis, pages = analyze_contract_pdf(
            self.sample_pdf,
            file_id="test01",
            extract_mode="local",
        )
        self.assertEqual(analysis.total_pages, 2)
        self.assertEqual(analysis.extraction_mode_used, "local")
        self.assertEqual(pages[0].source_tier, "text")
        self.assertEqual(pages[1].source_tier, "ocr")

        fields = analysis.fields
        self.assertEqual(fields["contract_no"].value, "CTR-2026-088")
        self.assertEqual(fields["contract_no"].page, 1)
        self.assertEqual(fields["contract_name"].value, "資訊系統維護服務合約書")
        self.assertEqual(fields["contract_type"].value, "維護／服務合約")
        self.assertEqual(fields["party_a_name"].value, "台灣星光科技有限公司")
        self.assertEqual(fields["party_a_tax_id"].value, "12345678")
        self.assertEqual(fields["party_b_name"].value, "大華數位顧問股份有限公司")
        self.assertEqual(fields["party_b_tax_id"].value, "87654321")

        # Verify page 2 OCR extracted ROC dates & auto-renewal
        self.assertEqual(fields["sign_date"].value, "2026-02-15")
        self.assertEqual(fields["sign_date"].page, 2)
        self.assertEqual(fields["start_date"].value, "2026-03-01")
        self.assertEqual(fields["end_date"].value, "2027-02-28")
        self.assertTrue(fields["auto_renewal"].value.startswith("是"))
        self.assertEqual(fields["auto_renewal"].page, 2)

        # Verify all bounding boxes stay inside normalized [0, 1]
        for key in ("contract_no", "party_a_name", "party_b_tax_id", "sign_date", "auto_renewal"):
            fv = fields[key]
            self.assertTrue(len(fv.bboxes) >= 1, f"Expected bbox for {key}")
            for box in fv.bboxes:
                self.assertTrue(0.0 <= box.x0 < box.x1 <= 1.0)
                self.assertTrue(0.0 <= box.y0 < box.y1 <= 1.0)

    def test_llm_mode_and_bbox_alignment(self) -> None:
        fake_reply = {
            "contract_no": {"value": "CTR-2026-088", "evidence": "合約編號：CTR-2026-088", "page": 1},
            "contract_name": {"value": "資訊系統維護服務合約書", "evidence": "資訊系統維護服務合約書", "page": 1},
            "contract_type": {"value": "維護／服務合約", "evidence": "資訊系統維護服務合約書", "page": 1},
            "party_a_name": {"value": "台灣星光科技有限公司", "evidence": "甲方：台灣星光科技有限公司", "page": 1},
            "party_a_tax_id": {"value": "12345678", "evidence": "統一編號：12345678", "page": 1},
            "party_b_name": {"value": "大華數位顧問股份有限公司", "evidence": "乙方：大華數位顧問股份有限公司", "page": 1},
            "party_b_tax_id": {"value": "87654321", "evidence": "統一編號：87654321", "page": 1},
            "sign_date": {"value": "115年2月15日", "evidence": "中華民國115年2月15日", "page": 2},
            "start_date": {"value": "115年3月1日", "evidence": "民國115年3月1日", "page": 2},
            "end_date": {"value": "116年2月28日", "evidence": "民國116年2月28日", "page": 2},
            "auto_renewal": {"value": "是（期滿前30日未書面通知不續約則自動續約一年）", "evidence": "自動續約一年", "page": 2},
        }
        analysis, pages = analyze_contract_pdf(
            self.sample_pdf,
            file_id="test_llm",
            extract_mode="llm",
            llm_client=_make_fake_llm_client(fake_reply),
        )
        self.assertEqual(analysis.extraction_mode_used, "llm")
        self.assertEqual(analysis.fields["sign_date"].value, "2026-02-15")
        self.assertEqual(analysis.fields["start_date"].value, "2026-03-01")
        self.assertEqual(analysis.fields["end_date"].value, "2027-02-28")
        self.assertTrue(len(analysis.fields["contract_no"].bboxes) >= 1)
        self.assertEqual(analysis.fields["contract_no"].page, 1)

        page_no, bboxes, _ = locate_field_bboxes(
            pages,
            value="CTR-2026-088",
            evidence="CTR-2026-088",
            preferred_page=1,
        )
        self.assertEqual(page_no, 1)
        self.assertTrue(len(bboxes) >= 1)

    def test_auto_mode_falls_back_on_llm_error(self) -> None:
        analysis, _ = analyze_contract_pdf(
            self.sample_pdf,
            file_id="test_fallback",
            extract_mode="auto",
            llm_client=_make_fake_llm_client(RuntimeError("API quota exceeded")),
        )
        self.assertEqual(analysis.extraction_mode_used, "local_fallback")
        self.assertEqual(analysis.fields["contract_no"].value, "CTR-2026-088")
        self.assertTrue(any("降級" in w for w in analysis.warnings))

    def test_analyze_emits_structured_progress_events(self) -> None:
        events: list[dict] = []
        analyze_contract_pdf(
            self.sample_pdf,
            file_id="test_progress",
            extract_mode="local",
            on_event=events.append,
        )
        types = [e["type"] for e in events]
        self.assertEqual(types[0], "init")
        self.assertEqual(events[0]["total_pages"], 2)

        page_starts = [e for e in events if e["type"] == "page_start"]
        page_dones = [e for e in events if e["type"] == "page_done"]
        self.assertEqual([e["page_no"] for e in page_starts], [1, 2])
        self.assertEqual([e["page_no"] for e in page_dones], [1, 2])
        self.assertEqual(page_dones[0]["source_tier"], "text")
        self.assertEqual(page_dones[1]["source_tier"], "ocr")
        self.assertGreaterEqual(page_dones[0]["duration_ms"], 0)
        self.assertGreaterEqual(page_dones[1]["duration_ms"], 0)

        stage_events = [e for e in events if e["type"] == "stage"]
        self.assertTrue(any(e.get("stage") == "extracting_fields" for e in stage_events))


class ExcelStoreTests(unittest.TestCase):
    def test_excel_crud_duplicate_overwrite_lock_and_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            excel_path = root / "output_excel" / "contracts_summary.xlsx"
            completed_dir = root / "completed_pdf"
            store = ExcelSummaryStore(excel_path)

            row1, rec1, total1 = store.save_record(
                {"contract_no": "CTR-001", "contract_name": "測試合約A", "party_a_tax_id": "00123456"},
                source_filename="a.pdf",
                mode="append",
            )
            self.assertEqual(row1, 2)
            self.assertEqual(total1, 1)
            self.assertEqual(rec1["party_a_tax_id"], "00123456")

            # Verify header & sheet name
            wb = load_workbook(excel_path)
            self.assertIn(SHEET_NAME, wb.sheetnames)
            ws = wb[SHEET_NAME]
            headers = [ws.cell(row=1, column=i).value for i in range(1, len(EXCEL_COLUMNS) + 1)]
            self.assertEqual(headers, [label for _, label in EXCEL_COLUMNS])
            self.assertEqual(ws.cell(row=2, column=5).value, "00123456")
            wb.close()

            # Duplicate check
            dups_no = store.check_duplicate("CTR-001", "other.pdf")
            self.assertEqual(len(dups_no), 1)
            self.assertIn("合約編號", dups_no[0].matched_by)

            dups_fn = store.check_duplicate("", "a.pdf")
            self.assertEqual(len(dups_fn), 1)
            self.assertIn("來源 PDF 檔名", dups_fn[0].matched_by)

            # Overwrite existing row
            row_ov, _, total_ov = store.save_record(
                {"contract_no": "CTR-001", "contract_name": "測試合約A（更新）"},
                source_filename="a.pdf",
                mode="overwrite",
                overwrite_row=row1,
            )
            self.assertEqual(row_ov, 2)
            self.assertEqual(total_ov, 1)
            self.assertEqual(store.list_records()[0]["contract_name"], "測試合約A（更新）")

            # PermissionError handling when Excel is locked open
            with patch("openpyxl.workbook.workbook.Workbook.save", side_effect=PermissionError("locked")):
                with self.assertRaises(ExcelLockedError) as ctx:
                    store.save_record({"contract_no": "CTR-002"}, source_filename="b.pdf")
                self.assertIn("請先關閉", str(ctx.exception))

            # Archive PDF with collision-safe timestamp suffix
            src1 = root / "doc.pdf"
            src2 = root / "sub" / "doc.pdf"
            src2.parent.mkdir(parents=True, exist_ok=True)
            src1.write_bytes(b"%PDF-1.4 one")
            src2.write_bytes(b"%PDF-1.4 two")
            moved1 = archive_pdf(src1, completed_dir)
            moved2 = archive_pdf(src2, completed_dir)
            self.assertTrue(moved1.is_file())
            self.assertTrue(moved2.is_file())
            self.assertNotEqual(moved1.name, moved2.name)


class FastApiEndToEndTests(unittest.TestCase):
    def test_upload_analyze_preview_duplicate_save_download(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base_dir = Path(tmp)
            sample_pdf = base_dir / "api_contract.pdf"
            _build_contract_pdf(sample_pdf)

            app = create_app(base_dir=base_dir)
            client = TestClient(app)

            r_index = client.get("/")
            self.assertEqual(r_index.status_code, 200)
            self.assertIn("合約基本資料擷取", r_index.text)

            r_cfg = client.get("/api/config")
            self.assertEqual(r_cfg.status_code, 200)
            self.assertEqual(r_cfg.json()["excel_count"], 0)

            with sample_pdf.open("rb") as fh:
                r_up = client.post("/api/upload", files=[("files", ("api_contract.pdf", fh, "application/pdf"))])
            self.assertEqual(r_up.status_code, 200)
            file_id = r_up.json()["files"][0]["file_id"]

            # Unknown file progress returns 404
            r_prog_missing = client.get("/api/analyze/nonexistent/progress")
            self.assertEqual(r_prog_missing.status_code, 404)

            # Before analysis starts, progress is idle with all pages pending
            r_prog_idle = client.get(f"/api/analyze/{file_id}/progress")
            self.assertEqual(r_prog_idle.status_code, 200)
            idle_data = r_prog_idle.json()
            self.assertEqual(idle_data["stage"], "idle")
            self.assertEqual(idle_data["total_pages"], 2)
            self.assertEqual([p["status"] for p in idle_data["pages"]], ["pending", "pending"])

            r_an = client.post(f"/api/analyze/{file_id}", json={"extract_mode": "local"})
            self.assertEqual(r_an.status_code, 200)
            an_data = r_an.json()
            self.assertEqual(an_data["fields"]["contract_no"]["value"], "CTR-2026-088")

            # After analysis completes, progress snapshot reflects completion and per-page metadata
            r_prog_done = client.get(f"/api/analyze/{file_id}/progress")
            self.assertEqual(r_prog_done.status_code, 200)
            done_data = r_prog_done.json()
            self.assertEqual(done_data["stage"], "done")
            self.assertEqual(done_data["percent"], 100)
            self.assertEqual(done_data["completed_pages"], 2)
            self.assertEqual(done_data["pages"][0]["source_tier"], "text")
            self.assertEqual(done_data["pages"][1]["source_tier"], "ocr")
            self.assertGreaterEqual(done_data["pages"][0]["duration_ms"], 0)
            self.assertGreaterEqual(done_data["pages"][1]["duration_ms"], 0)

            r_img = client.get(f"/api/pdf/{file_id}/page/1?dpi=100")
            self.assertEqual(r_img.status_code, 200)
            self.assertEqual(r_img.headers["content-type"], "image/png")
            self.assertTrue(r_img.content.startswith(b"\x89PNG"))

            # Save record & archive PDF
            fields_payload = {k: v["value"] for k, v in an_data["fields"].items()}
            r_save = client.post(
                "/api/excel/save",
                json={"file_id": file_id, "fields": fields_payload, "mode": "append"},
            )
            self.assertEqual(r_save.status_code, 200)
            save_data = r_save.json()
            self.assertEqual(save_data["row_index"], 2)
            self.assertEqual(save_data["total_records"], 1)
            self.assertTrue(Path(save_data["archived_path"]).is_file())

            # Preview still works after archiving!
            r_img_after = client.get(f"/api/pdf/{file_id}/page/2?dpi=100")
            self.assertEqual(r_img_after.status_code, 200)
            self.assertTrue(r_img_after.content.startswith(b"\x89PNG"))

            # Duplicate check now flags it
            r_dup = client.post(
                "/api/excel/check-duplicate",
                json={"contract_no": "CTR-2026-088", "source_filename": "api_contract.pdf"},
            )
            self.assertEqual(r_dup.status_code, 200)
            self.assertTrue(r_dup.json()["has_duplicate"])

            # Records & download endpoints
            r_rec = client.get("/api/excel/records")
            self.assertEqual(r_rec.status_code, 200)
            self.assertEqual(r_rec.json()["total"], 1)

            r_dl = client.get("/api/excel/download")
            self.assertEqual(r_dl.status_code, 200)
            self.assertTrue(len(r_dl.content) > 1000)


class LocalGpuOcrTests(unittest.TestCase):
    def test_detect_ocr_runtime_and_config_endpoint(self) -> None:
        info = detect_ocr_runtime(refresh=True)
        d = info.to_dict()
        for key in (
            "gpu_available",
            "cuda_available",
            "dml_available",
            "preferred_gpu_backend",
            "recommended_device",
            "gpu_name",
            "gpu_vram_mb",
            "available_providers",
            "install_hint",
        ):
            self.assertIn(key, d)
        self.assertIn(d["recommended_device"], ("gpu", "cpu"))

        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(base_dir=Path(tmp))
            client = TestClient(app)
            cfg = client.get("/api/config").json()
            self.assertIn("ocr_runtime", cfg)
            self.assertIn("default_ocr_device", cfg)
            self.assertIn("default_force_ocr", cfg)

    def test_gpu_mode_raises_clear_error_when_unavailable(self) -> None:
        fake_rt = OcrRuntimeInfo(
            gpu_available=False,
            cuda_available=False,
            dml_available=False,
            preferred_gpu_backend=None,
            recommended_device="cpu",
            gpu_name="NVIDIA Test GPU",
            gpu_vram_mb=4096,
            available_providers=("CPUExecutionProvider",),
            install_hint="請安裝 onnxruntime-gpu[cuda,cudnn] 或 onnxruntime-directml。",
        )
        engine = LocalOcrEngine(device="gpu")
        with patch("pdf2excelsummary.pdf_pipeline.detect_ocr_runtime", return_value=fake_rt):
            with self.assertRaises(RuntimeError) as ctx:
                engine._ensure_engine()
        self.assertIn("GPU", str(ctx.exception))

    def test_force_ocr_cpu_and_gpu_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sample_pdf = Path(tmp) / "force_ocr_sample.pdf"
            _build_contract_pdf(sample_pdf)

            # Force OCR on CPU
            analysis_cpu, pages_cpu = analyze_contract_pdf(
                sample_pdf,
                file_id="force_cpu",
                extract_mode="local",
                ocr_device="cpu",
                force_ocr=True,
            )
            self.assertTrue(analysis_cpu.force_ocr)
            self.assertEqual(analysis_cpu.ocr_device_requested, "cpu")
            self.assertEqual(analysis_cpu.ocr_backend_used, "cpu")
            self.assertTrue(all(p.source_tier == "ocr" for p in pages_cpu))
            self.assertTrue(all(p.ocr_backend == "cpu" for p in pages_cpu))
            self.assertEqual(analysis_cpu.fields["contract_no"].value, "CTR-2026-088")
            self.assertTrue(len(analysis_cpu.fields["contract_no"].bboxes) >= 1)

            # If GPU runtime is available on this host, verify GPU mode activates cuda/dml
            rt = detect_ocr_runtime()
            if rt.gpu_available:
                analysis_gpu, pages_gpu = analyze_contract_pdf(
                    sample_pdf,
                    file_id="force_gpu",
                    extract_mode="local",
                    ocr_device="gpu",
                    force_ocr=True,
                )
                self.assertIn(analysis_gpu.ocr_backend_used, ("cuda", "dml"))
                self.assertTrue(all(p.ocr_backend in ("cuda", "dml") for p in pages_gpu))
                self.assertEqual(analysis_gpu.fields["contract_no"].value, "CTR-2026-088")


class SampleContractsValidationTests(unittest.TestCase):
    def test_generated_sample_contracts_match_expected(self) -> None:
        sample_dir = Path(__file__).resolve().parent.parent / "sample_contracts"
        gt_path = sample_dir / "expected_cases.json"
        if not gt_path.is_file():
            self.skipTest("sample_contracts/expected_cases.json 尚未產生")

        cases = json.loads(gt_path.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(cases), 6)

        if not any((sample_dir / case["filename"]).is_file() for case in cases):
            self.skipTest(
                "sample_contracts/*.pdf 尚未產生，請先執行 python scripts/generate_test_cases.py"
            )

        for case in cases:
            pdf_path = sample_dir / case["filename"]
            self.assertTrue(pdf_path.is_file(), f"缺少測試 PDF：{pdf_path}")
            with self.subTest(case=case["filename"]):
                analysis, pages = analyze_contract_pdf(
                    pdf_path,
                    file_id=case["filename"],
                    extract_mode="local",
                    ocr_device="auto",
                )
                self.assertEqual(
                    [p.kind for p in pages],
                    case["page_types"],
                    f"{case['filename']} 頁面分類不符",
                )
                exp = case["expected"]
                for key in (
                    "contract_no",
                    "contract_name",
                    "contract_type",
                    "party_a_name",
                    "party_a_tax_id",
                    "party_b_name",
                    "party_b_tax_id",
                    "sign_date",
                    "start_date",
                    "end_date",
                ):
                    self.assertEqual(
                        analysis.fields[key].value,
                        exp[key],
                        f"{case['filename']} 欄位 {key} 不符：{analysis.fields[key].value!r} != {exp[key]!r}",
                    )
                prefix = exp["auto_renewal_prefix"]
                if prefix:
                    self.assertTrue(
                        analysis.fields["auto_renewal"].value.startswith(prefix),
                        f"{case['filename']} auto_renewal 不符：{analysis.fields['auto_renewal'].value!r}",
                    )
                else:
                    self.assertEqual(analysis.fields["auto_renewal"].value, "")


if __name__ == "__main__":
    unittest.main()
