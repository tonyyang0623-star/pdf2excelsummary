"""3-tier hybrid PDF parsing pipeline producing text + normalized bounding boxes."""

from __future__ import annotations

import base64
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import numpy as np
import pymupdf

from .classifier import classify_page
from .models import OcrBackend, OcrDevice, PageExtractResult, TextSpan

_FENCE_RE = re.compile(r"^```(?:markdown|md|text)?\s*\n?(.*?)\n?```\s*$", re.DOTALL | re.IGNORECASE)

_VLM_PROVIDER_DEFAULTS: dict[str, tuple[str | None, str, str]] = {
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
    "custom": (
        None,
        "",
        "LLM_API_KEY",
    ),
}

_VLM_SYSTEM_PROMPT = (
    "You are an exact document transcriber. Transcribe all visible content from the page image "
    "into plain text preserving line breaks and Traditional Chinese characters verbatim. "
    "Never convert Traditional Chinese to Simplified Chinese. Output raw text only without code fences."
)


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _is_cjk(ch: str) -> bool:
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0xF900 <= code <= 0xFAFF
        or 0x3000 <= code <= 0x303F
        or 0xFF00 <= code <= 0xFFEF
    )


def _join_cjk_aware(left: str, right: str) -> str:
    ls = left.rstrip()
    rs = right.lstrip()
    if not ls:
        return rs
    if not rs:
        return ls
    if _is_cjk(ls[-1]) or _is_cjk(rs[0]):
        return f"{ls}{rs}"
    return f"{ls} {rs}"


@dataclass(frozen=True)
class _OcrBox:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str
    score: float

    @property
    def y_center(self) -> float:
        return (self.y0 + self.y1) / 2.0

    @property
    def height(self) -> float:
        return max(1e-6, self.y1 - self.y0)


_DLLS_PRELOADED = False
_DLLS_LOCK = threading.Lock()


def _preload_ort_dlls() -> None:
    """Ensure pip-installed CUDA/cuDNN DLLs are registered before ORT creates sessions."""
    global _DLLS_PRELOADED
    if _DLLS_PRELOADED:
        return
    with _DLLS_LOCK:
        if _DLLS_PRELOADED:
            return
        try:
            import onnxruntime as ort

            preload = getattr(ort, "preload_dlls", None)
            if callable(preload):
                preload()
        except Exception:
            pass
        _DLLS_PRELOADED = True


@dataclass(frozen=True)
class OcrRuntimeInfo:
    """Detected GPU hardware and ONNX Runtime execution provider capabilities."""

    gpu_available: bool
    cuda_available: bool
    dml_available: bool
    preferred_gpu_backend: OcrBackend | None
    recommended_device: OcrDevice
    gpu_name: str | None
    gpu_vram_mb: int | None
    available_providers: tuple[str, ...]
    install_hint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["available_providers"] = list(self.available_providers)
        return data


_RUNTIME_INFO_CACHE: OcrRuntimeInfo | None = None
_RUNTIME_INFO_LOCK = threading.Lock()


def _probe_nvidia_gpu() -> tuple[str | None, int | None]:
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if proc.returncode != 0:
            return None, None
        first_line = (proc.stdout or "").strip().splitlines()
        if not first_line:
            return None, None
        parts = [p.strip() for p in first_line[0].split(",")]
        name = parts[0] if parts else None
        vram_mb: int | None = None
        if len(parts) >= 2:
            m = re.search(r"(\d+)", parts[1])
            if m:
                vram_mb = int(m.group(1))
        return name, vram_mb
    except Exception:
        return None, None


def detect_ocr_runtime(*, refresh: bool = False) -> OcrRuntimeInfo:
    """Inspect available ONNX Runtime providers and local NVIDIA GPU hardware."""
    global _RUNTIME_INFO_CACHE
    with _RUNTIME_INFO_LOCK:
        if _RUNTIME_INFO_CACHE is not None and not refresh:
            return _RUNTIME_INFO_CACHE

        _preload_ort_dlls()
        providers: list[str] = []
        try:
            import onnxruntime as ort

            providers = list(ort.get_available_providers())
        except Exception:
            providers = []

        cuda_available = "CUDAExecutionProvider" in providers
        dml_available = "DmlExecutionProvider" in providers
        gpu_available = cuda_available or dml_available
        preferred_gpu_backend: OcrBackend | None = (
            "cuda" if cuda_available else ("dml" if dml_available else None)
        )
        recommended_device: OcrDevice = "gpu" if gpu_available else "cpu"
        gpu_name, gpu_vram_mb = _probe_nvidia_gpu()

        install_hint: str | None = None
        if not gpu_available and getattr(sys, "frozen", False):
            install_hint = (
                "此可攜版內建高相容性 CPU 本地 OCR 引擎（免安裝驅動即可於各電腦離線執行）。"
            )
        elif not gpu_available and gpu_name:
            install_hint = (
                f"偵測到 {gpu_name}，但目前為 CPU 版 onnxruntime。"
                "請先執行 pip uninstall -y onnxruntime，再安裝 "
                "onnxruntime-gpu[cuda,cudnn] 或 onnxruntime-directml。"
            )
        elif not gpu_available:
            install_hint = (
                "目前環境未安裝 GPU 版 ONNX Runtime（CUDA / DirectML），將使用 CPU 執行本地 OCR。"
            )

        _RUNTIME_INFO_CACHE = OcrRuntimeInfo(
            gpu_available=gpu_available,
            cuda_available=cuda_available,
            dml_available=dml_available,
            preferred_gpu_backend=preferred_gpu_backend,
            recommended_device=recommended_device,
            gpu_name=gpu_name,
            gpu_vram_mb=gpu_vram_mb,
            available_providers=tuple(providers),
            install_hint=install_hint,
        )
        return _RUNTIME_INFO_CACHE


def format_ocr_backend_label(backend: OcrBackend | None) -> str:
    if backend == "cuda":
        return "GPU·CUDA"
    if backend == "dml":
        return "GPU·DirectML"
    if backend == "cpu":
        return "CPU"
    return "本地"


def _extract_session_providers(model_obj: Any) -> list[str]:
    if model_obj is None:
        return []
    sess_wrapper = getattr(model_obj, "session", None)
    inner = getattr(sess_wrapper, "session", None)
    get_providers = getattr(inner, "get_providers", None)
    if callable(get_providers):
        try:
            return list(get_providers())
        except Exception:
            return []
    return []


class LocalOcrEngine:
    """Thread-safe lazy-loading RapidOCR engine tuned for Traditional Chinese with GPU support."""

    def __init__(
        self,
        *,
        device: OcrDevice = "auto",
        gpu_device_id: int = 0,
        log_level: str = "warning",
    ) -> None:
        self._device: OcrDevice = device
        self._gpu_device_id = gpu_device_id
        self._log_level = log_level
        self._engine: Any = None
        self._active_backend: OcrBackend = "cpu"
        self._init_warning: str | None = None
        self._lock = threading.Lock()

    @property
    def is_loaded(self) -> bool:
        return self._engine is not None

    @property
    def device(self) -> OcrDevice:
        return self._device

    @property
    def active_backend(self) -> OcrBackend:
        return self._active_backend

    @property
    def init_warning(self) -> str | None:
        return self._init_warning

    def _build_params(self, target: OcrBackend) -> dict[str, Any]:
        from rapidocr import LangRec

        params: dict[str, Any] = {
            "Global.log_level": self._log_level,
            "Rec.lang_type": LangRec.CHINESE_CHT,
        }
        if target == "cuda":
            params["EngineConfig.onnxruntime.use_cuda"] = True
            params["EngineConfig.onnxruntime.use_dml"] = False
            params["EngineConfig.onnxruntime.cuda_ep_cfg"] = {
                "device_id": self._gpu_device_id,
                "arena_extend_strategy": "kNextPowerOfTwo",
                "cudnn_conv_algo_search": "HEURISTIC",
                "do_copy_in_default_stream": True,
            }
        elif target == "dml":
            params["EngineConfig.onnxruntime.use_cuda"] = False
            params["EngineConfig.onnxruntime.use_dml"] = True
            params["EngineConfig.onnxruntime.dml_ep_cfg"] = {
                "device_id": self._gpu_device_id,
            }
        else:
            params["EngineConfig.onnxruntime.use_cuda"] = False
            params["EngineConfig.onnxruntime.use_dml"] = False
        return params

    def _instantiate_and_verify(self, target: OcrBackend) -> Any:
        from rapidocr import RapidOCR

        engine = RapidOCR(params=self._build_params(target))
        det_providers: list[str] = []
        if getattr(engine, "use_det", True):
            det_model = engine._load_det_model()
            det_providers = _extract_session_providers(det_model)
        if getattr(engine, "use_cls", True):
            engine._load_cls_model()
        if getattr(engine, "use_rec", True):
            engine._load_rec_model()

        if target == "cuda":
            if not det_providers or det_providers[0] != "CUDAExecutionProvider":
                raise RuntimeError(
                    f"CUDAExecutionProvider 未成為主要運算後端（實際：{det_providers or '未知'}）。"
                )
        elif target == "dml":
            if not det_providers or det_providers[0] != "DmlExecutionProvider":
                raise RuntimeError(
                    f"DmlExecutionProvider 未成為主要運算後端（實際：{det_providers or '未知'}）。"
                )
        return engine

    def _ensure_engine(self) -> Any:
        if self._engine is None:
            with self._lock:
                if self._engine is None:
                    _preload_ort_dlls()
                    runtime = detect_ocr_runtime()

                    if self._device == "cpu":
                        target: OcrBackend = "cpu"
                    elif self._device == "gpu":
                        if runtime.preferred_gpu_backend is None:
                            hint = (
                                runtime.install_hint
                                or "請先移除 CPU 版 onnxruntime，再安裝 onnxruntime-gpu[cuda,cudnn] 或 onnxruntime-directml。"
                            )
                            raise RuntimeError(
                                f"已選擇本地 GPU OCR，但目前環境無可用的 GPU ONNX Runtime 加速後端。{hint}"
                            )
                        target = runtime.preferred_gpu_backend
                    else:
                        target = runtime.preferred_gpu_backend or "cpu"

                    if target in ("cuda", "dml"):
                        try:
                            self._engine = self._instantiate_and_verify(target)
                            self._active_backend = target
                            self._init_warning = None
                        except Exception as exc:
                            if self._device == "gpu":
                                raise RuntimeError(
                                    f"本地 GPU OCR（{format_ocr_backend_label(target)}）初始化失敗：{exc}"
                                ) from exc
                            self._engine = self._instantiate_and_verify("cpu")
                            self._active_backend = "cpu"
                            self._init_warning = (
                                f"GPU OCR（{format_ocr_backend_label(target)}）初始化失敗，已自動切換為 CPU：{exc}"
                            )
                    else:
                        self._engine = self._instantiate_and_verify("cpu")
                        self._active_backend = "cpu"
                        self._init_warning = None
        return self._engine

    def ocr_page(
        self,
        page: pymupdf.Page,
        *,
        dpi: int = 200,
        on_model_loading: Callable[[], None] | None = None,
        on_model_ready: Callable[[], None] | None = None,
    ) -> tuple[str, list[TextSpan], float]:
        """Render a PDF page and return (text, normalized line spans, mean_confidence)."""
        if not self.is_loaded:
            if on_model_loading:
                on_model_loading()
            engine = self._ensure_engine()
            if on_model_ready:
                on_model_ready()
        else:
            engine = self._ensure_engine()
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)

        with self._lock:
            result = engine(img)

        boxes = getattr(result, "boxes", None)
        txts = getattr(result, "txts", None)
        scores: Iterable[float] | None = getattr(result, "scores", None)

        return ocr_boxes_to_spans(
            page_no=page.number + 1,
            boxes=boxes,
            texts=txts,
            scores=scores,
            img_width=pix.width,
            img_height=pix.height,
        )


def ocr_boxes_to_spans(
    *,
    page_no: int,
    boxes: Sequence[Sequence[Sequence[float]]] | np.ndarray | None,
    texts: Sequence[str] | None,
    scores: Iterable[float] | None,
    img_width: float,
    img_height: float,
) -> tuple[str, list[TextSpan], float]:
    """Group OCR boxes into reading-order lines with normalized [0, 1] bounding boxes."""
    if boxes is None or texts is None or img_width <= 0 or img_height <= 0:
        return "", [], 0.0

    score_list = [float(s) for s in scores] if scores is not None else []
    raw_items: list[_OcrBox] = []
    for idx, (box, raw_text) in enumerate(zip(boxes, texts)):
        text = str(raw_text).strip()
        if not text:
            continue
        xs = [float(pt[0]) for pt in box]
        ys = [float(pt[1]) for pt in box]
        conf = score_list[idx] if idx < len(score_list) else 0.8
        raw_items.append(
            _OcrBox(
                x0=_clamp01(min(xs) / img_width),
                y0=_clamp01(min(ys) / img_height),
                x1=_clamp01(max(xs) / img_width),
                y1=_clamp01(max(ys) / img_height),
                text=text,
                score=conf,
            )
        )

    if not raw_items:
        return "", [], 0.0

    # Group OCR fragments on the same horizontal visual baseline
    ordered = sorted(raw_items, key=lambda b: (b.y_center, b.x0))
    groups: list[list[_OcrBox]] = []
    for item in ordered:
        placed = False
        for group in groups:
            avg_y = sum(g.y_center for g in group) / len(group)
            avg_h = sum(g.height for g in group) / len(group)
            if abs(item.y_center - avg_y) <= 0.6 * min(item.height, avg_h):
                group.append(item)
                placed = True
                break
        if not placed:
            groups.append([item])

    spans: list[TextSpan] = []
    lines_text: list[str] = []
    for group in groups:
        group.sort(key=lambda b: b.x0)
        line_text = group[0].text
        for frag in group[1:]:
            line_text = _join_cjk_aware(line_text, frag.text)
        line_text = line_text.strip()
        if not line_text:
            continue
        avg_conf = sum(g.score for g in group) / len(group)
        spans.append(
            TextSpan(
                page=page_no,
                text=line_text,
                x0=min(g.x0 for g in group),
                y0=min(g.y0 for g in group),
                x1=max(g.x1 for g in group),
                y1=max(g.y1 for g in group),
                confidence=round(avg_conf, 4),
            )
        )

    spans.sort(key=lambda sp: (sp.y0, sp.x0))
    lines_text = [sp.text for sp in spans]
    all_scores = [it.score for it in raw_items]
    mean_conf = sum(all_scores) / len(all_scores) if all_scores else 0.0
    return "\n".join(lines_text), spans, round(mean_conf, 4)


def extract_native_page_spans(page: pymupdf.Page) -> tuple[str, list[TextSpan]]:
    """Extract native vector text lines and normalized bounding boxes from a PDF page."""
    page_no = page.number + 1
    rect = page.rect
    w = float(rect.width) if rect.width > 0 else 1.0
    h = float(rect.height) if rect.height > 0 else 1.0

    data = page.get_text("dict")
    spans: list[TextSpan] = []

    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            parts: list[str] = []
            for seg in line.get("spans", []):
                txt = seg.get("text", "")
                if txt:
                    parts.append(txt)
            line_text = "".join(parts).strip()
            if not line_text:
                continue
            bbox = line.get("bbox")
            if not bbox or len(bbox) != 4:
                continue
            x0 = _clamp01((bbox[0] - rect.x0) / w)
            y0 = _clamp01((bbox[1] - rect.y0) / h)
            x1 = _clamp01((bbox[2] - rect.x0) / w)
            y1 = _clamp01((bbox[3] - rect.y0) / h)
            if x1 <= x0 or y1 <= y0:
                continue
            spans.append(
                TextSpan(
                    page=page_no,
                    text=line_text,
                    x0=x0,
                    y0=y0,
                    x1=x1,
                    y1=y1,
                    confidence=1.0,
                )
            )

    spans.sort(key=lambda sp: (round(sp.y0, 3), sp.x0))
    text = "\n".join(sp.text for sp in spans)
    return text, spans


class VlmOcrClient:
    """Optional OpenAI-compatible Vision LLM fallback for low-confidence OCR pages."""

    def __init__(
        self,
        *,
        provider: str = "gemini",
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        client: Any = None,
    ) -> None:
        preset_url, preset_model, env_key = _VLM_PROVIDER_DEFAULTS.get(
            provider, _VLM_PROVIDER_DEFAULTS["custom"]
        )
        self.provider = provider
        self.base_url = base_url or (
            os.getenv("LLM_BASE_URL") or os.getenv("VLM_BASE_URL")
            if provider == "custom"
            else preset_url
        )
        self.model = model or (
            os.getenv("LLM_MODEL") or os.getenv("VLM_MODEL")
            if provider == "custom"
            else preset_model
        )
        self.api_key = (
            api_key
            or os.getenv(env_key)
            or os.getenv("LLM_API_KEY")
            or os.getenv("VLM_API_KEY")
        )
        self._client = client

    def is_available(self) -> bool:
        return bool(self._client is not None or (self.api_key and self.model))

    def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self.api_key or not self.model:
            raise RuntimeError(
                f"VLM fallback ({self.provider}) 缺少 API Key 或模型設定。"
            )
        from openai import OpenAI

        kwargs: dict[str, Any] = {"api_key": self.api_key}
        if self.base_url:
            kwargs["base_url"] = self.base_url
        self._client = OpenAI(**kwargs)
        return self._client

    def transcribe_page(self, page: pymupdf.Page, *, dpi: int = 200) -> str:
        client = self._ensure_client()
        png_bytes = page.get_pixmap(dpi=dpi, alpha=False).tobytes("png")
        b64_img = base64.b64encode(png_bytes).decode("ascii")
        resp = client.chat.completions.create(
            model=self.model,
            temperature=0.0,
            messages=[
                {"role": "system", "content": _VLM_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Transcribe this page to plain text."},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{b64_img}"},
                        },
                    ],
                },
            ],
        )
        content = (resp.choices[0].message.content or "").strip()
        match = _FENCE_RE.match(content)
        return match.group(1).strip() if match else content


_OCR_ENGINE_CACHE: dict[OcrDevice, LocalOcrEngine] = {}
_OCR_ENGINE_CACHE_LOCK = threading.Lock()


def get_ocr_engine(device: OcrDevice = "auto") -> LocalOcrEngine:
    """Return a cached LocalOcrEngine instance for the requested device mode."""
    with _OCR_ENGINE_CACHE_LOCK:
        engine = _OCR_ENGINE_CACHE.get(device)
        if engine is None:
            engine = LocalOcrEngine(device=device)
            _OCR_ENGINE_CACHE[device] = engine
        return engine


_DEFAULT_OCR_ENGINE = get_ocr_engine("auto")


def parse_pdf_pages(
    pdf_path: Path,
    *,
    ocr_engine: LocalOcrEngine | None = None,
    ocr_device: OcrDevice = "auto",
    force_ocr: bool = False,
    vlm_client: VlmOcrClient | None = None,
    fallback_vlm: bool = False,
    vlm_provider: str = "gemini",
    ocr_dpi: int = 200,
    ocr_min_conf: float = 0.78,
    progress: Callable[[str], None] | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[list[PageExtractResult], list[str]]:
    """Run the 3-tier hybrid pipeline across all pages of a PDF file."""
    engine = ocr_engine or get_ocr_engine(ocr_device)
    active_vlm = vlm_client
    warnings: list[str] = []
    warned_engine_fallback = False
    results: list[PageExtractResult] = []

    def _emit(event: dict[str, Any]) -> None:
        if on_event:
            on_event(event)

    with pymupdf.open(pdf_path) as doc:
        total = len(doc)
        _emit({"type": "init", "total_pages": total})
        for idx in range(total):
            page = doc[idx]
            page_no = idx + 1
            rect = page.rect
            page_t0 = time.perf_counter()
            analysis = classify_page(page)

            if analysis.kind == "blank":
                duration_ms = int(round((time.perf_counter() - page_t0) * 1000))
                results.append(
                    PageExtractResult(
                        page_no=page_no,
                        kind="blank",
                        source_tier="blank",
                        text="",
                        spans=[],
                        mean_confidence=1.0,
                        width=float(rect.width),
                        height=float(rect.height),
                    )
                )
                _emit(
                    {
                        "type": "page_done",
                        "page_no": page_no,
                        "total_pages": total,
                        "kind": "blank",
                        "source_tier": "blank",
                        "mean_confidence": 1.0,
                        "vlm_used": False,
                        "duration_ms": duration_ms,
                        "message": "空白頁",
                    }
                )
                if progress:
                    progress(f"第 {page_no}/{total} 頁：空白頁")
                continue

            if analysis.kind == "text" and not force_ocr:
                _emit(
                    {
                        "type": "page_start",
                        "page_no": page_no,
                        "total_pages": total,
                        "kind": "text",
                        "message": "讀取向量文字中…",
                    }
                )
                text, spans = extract_native_page_spans(page)
                if text.strip():
                    duration_ms = int(round((time.perf_counter() - page_t0) * 1000))
                    results.append(
                        PageExtractResult(
                            page_no=page_no,
                            kind="text",
                            source_tier="text",
                            text=text,
                            spans=spans,
                            mean_confidence=1.0,
                            width=float(rect.width),
                            height=float(rect.height),
                        )
                    )
                    _emit(
                        {
                            "type": "page_done",
                            "page_no": page_no,
                            "total_pages": total,
                            "kind": "text",
                            "source_tier": "text",
                            "mean_confidence": 1.0,
                            "vlm_used": False,
                            "duration_ms": duration_ms,
                            "message": "向量文字",
                        }
                    )
                    if progress:
                        progress(f"第 {page_no}/{total} 頁：向量文字")
                    continue

            # Tier 2: Local RapidOCR
            pre_backend = engine.active_backend if engine.is_loaded else None
            start_msg = (
                f"本地 OCR [{format_ocr_backend_label(pre_backend)}] 辨識中…"
                if pre_backend
                else "本地 OCR 辨識中…"
            )
            _emit(
                {
                    "type": "page_start",
                    "page_no": page_no,
                    "total_pages": total,
                    "kind": "ocr",
                    "ocr_backend": pre_backend,
                    "message": start_msg,
                }
            )
            ocr_text, ocr_spans, mean_conf = engine.ocr_page(
                page,
                dpi=ocr_dpi,
                on_model_loading=lambda pno=page_no, tot=total: _emit(
                    {"type": "loading_ocr", "page_no": pno, "total_pages": tot}
                ),
                on_model_ready=lambda pno=page_no, tot=total: _emit(
                    {
                        "type": "ocr_ready",
                        "page_no": pno,
                        "total_pages": tot,
                        "ocr_backend": engine.active_backend,
                    }
                ),
            )
            active_backend = engine.active_backend
            if engine.init_warning and not warned_engine_fallback:
                warnings.append(engine.init_warning)
                warned_engine_fallback = True
            backend_label = format_ocr_backend_label(active_backend)
            source_tier = "ocr"
            final_text = ocr_text
            vlm_used = False

            # Tier 3: Optional VLM fallback (keep OCR spans so bbox highlights still work)
            if fallback_vlm and (mean_conf < ocr_min_conf or not ocr_text.strip()):
                _emit(
                    {
                        "type": "vlm_start",
                        "page_no": page_no,
                        "total_pages": total,
                        "ocr_backend": active_backend,
                        "message": f"OCR 信心度 {mean_conf:.0%} 偏低，VLM 補救中…",
                    }
                )
                try:
                    if active_vlm is None:
                        active_vlm = VlmOcrClient(provider=vlm_provider)
                    if active_vlm.is_available():
                        vlm_text = active_vlm.transcribe_page(page, dpi=ocr_dpi)
                        if vlm_text.strip():
                            final_text = vlm_text
                            source_tier = "vlm"
                            vlm_used = True
                    else:
                        warnings.append(
                            f"第 {page_no} 頁 OCR 信心度較低（{mean_conf:.0%}），但未設定 VLM 金鑰，保留本地 OCR 結果。"
                        )
                except Exception as exc:
                    warnings.append(
                        f"第 {page_no} 頁 VLM 補救失敗，已保留本地 OCR 結果：{exc}"
                    )

            duration_ms = int(round((time.perf_counter() - page_t0) * 1000))
            results.append(
                PageExtractResult(
                    page_no=page_no,
                    kind="ocr",
                    source_tier=source_tier,
                    text=final_text,
                    spans=ocr_spans,
                    mean_confidence=mean_conf,
                    width=float(rect.width),
                    height=float(rect.height),
                    vlm_used=vlm_used,
                    ocr_backend=active_backend,
                )
            )
            label = (
                "VLM 補救完成"
                if vlm_used
                else f"本地 OCR [{backend_label}]（信心度 {mean_conf:.0%}）"
            )
            _emit(
                {
                    "type": "page_done",
                    "page_no": page_no,
                    "total_pages": total,
                    "kind": "ocr",
                    "source_tier": source_tier,
                    "mean_confidence": mean_conf,
                    "vlm_used": vlm_used,
                    "ocr_backend": active_backend,
                    "duration_ms": duration_ms,
                    "message": label,
                }
            )
            if progress:
                old_label = (
                    "VLM 補救"
                    if vlm_used
                    else f"本地 OCR [{backend_label}] ({mean_conf:.0%})"
                )
                progress(f"第 {page_no}/{total} 頁：{old_label}")

    return results, warnings
