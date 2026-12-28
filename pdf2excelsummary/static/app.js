(() => {
  "use strict";

  const state = {
    config: null,
    files: [], // [{ file_id, filename, total_pages, status, analysis, formValues, error, saved_row, archived_filename, progress }]
    activeFileId: null,
    activeFieldKey: null,
    zoom: 1.0,
    currentPage: 1,
    duplicateContext: null,
    excelRecords: [],
    excelColumns: [],
    progressModalOpen: false,
    progressModalFileId: null,
  };

  const progressPolls = new Map();
  const progressSeq = new Map();

  const els = {
    excelPathLabel: document.getElementById("excel-path-label"),
    excelCount: document.getElementById("excel-count"),
    extractMode: document.getElementById("extract-mode-select"),
    providerSelect: document.getElementById("provider-select"),
    providerGroup: document.getElementById("provider-group"),
    ocrDevice: document.getElementById("ocr-device-select"),
    forceOcr: document.getElementById("force-ocr-check"),
    fallbackVlm: document.getElementById("fallback-vlm-check"),
    btnViewExcel: document.getElementById("btn-view-excel"),
    btnDownloadExcel: document.getElementById("btn-download-excel"),
    btnOpenExcel: document.getElementById("btn-open-excel"),

    dropzone: document.getElementById("dropzone"),
    fileInput: document.getElementById("file-input"),
    queueList: document.getElementById("queue-list"),

    btnPrevPage: document.getElementById("btn-prev-page"),
    btnNextPage: document.getElementById("btn-next-page"),
    pageNumberInput: document.getElementById("page-number-input"),
    pageTotalLabel: document.getElementById("page-total-label"),
    pageTierBadge: document.getElementById("page-tier-badge"),
    btnZoomOut: document.getElementById("btn-zoom-out"),
    btnZoomIn: document.getElementById("btn-zoom-in"),
    btnZoomFit: document.getElementById("btn-zoom-fit"),
    zoomLabel: document.getElementById("zoom-label"),
    pdfScroll: document.getElementById("pdf-scroll"),
    pdfEmptyState: document.getElementById("pdf-empty-state"),
    pdfPages: document.getElementById("pdf-pages"),

    splitter: document.getElementById("splitter"),
    pdfPane: document.querySelector(".pdf-pane"),

    activeFilename: document.getElementById("active-filename"),
    activeModeBadge: document.getElementById("active-mode-badge"),
    btnProgressModal: document.getElementById("btn-progress-modal"),
    btnReanalyze: document.getElementById("btn-reanalyze"),
    warningBanner: document.getElementById("warning-banner"),
    formScroll: document.getElementById("form-scroll"),
    formEmptyState: document.getElementById("form-empty-state"),
    progressPanel: document.getElementById("progress-panel"),
    contractForm: document.getElementById("contract-form"),
    sourceFilenameHint: document.getElementById("source-filename-hint"),
    savedStatusHint: document.getElementById("saved-status-hint"),
    btnSaveExcel: document.getElementById("btn-save-excel"),

    dupModal: document.getElementById("duplicate-modal"),
    dupDesc: document.getElementById("dup-desc"),
    dupCompareWrap: document.getElementById("dup-compare-wrap"),
    dupClose: document.getElementById("dup-close"),
    dupCancel: document.getElementById("dup-cancel"),
    dupAppend: document.getElementById("dup-append"),
    dupOverwrite: document.getElementById("dup-overwrite"),

    recordsModal: document.getElementById("records-modal"),
    recPathSub: document.getElementById("rec-path-sub"),
    recordsSearch: document.getElementById("records-search"),
    recordsTable: document.getElementById("records-table"),
    recordsEmpty: document.getElementById("records-empty"),
    recClose: document.getElementById("rec-close"),
    recDone: document.getElementById("rec-done"),
    recDownload: document.getElementById("rec-download"),

    progressModal: document.getElementById("progress-modal"),
    progModalSub: document.getElementById("prog-modal-sub"),
    progFileTabs: document.getElementById("prog-file-tabs"),
    progModalBody: document.getElementById("prog-modal-body"),
    progClose: document.getElementById("prog-close"),
    progDone: document.getElementById("prog-done"),

    toastContainer: document.getElementById("toast-container"),
  };

  function toast(message, kind = "info", duration = 3600) {
    const node = document.createElement("div");
    node.className = `toast ${kind}`;
    node.textContent = message;
    els.toastContainer.appendChild(node);
    setTimeout(() => {
      node.remove();
    }, duration);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function getActiveFile() {
    return state.files.find((f) => f.file_id === state.activeFileId) || null;
  }

  function statusText(status, progress = null) {
    switch (status) {
      case "uploaded":
        return "待辨識";
      case "analyzing": {
        if (progress && progress.total_pages > 0) {
          const pct = Math.max(0, Math.min(100, Math.round(progress.percent || 0)));
          return `辨識中 ${pct}% (${progress.completed_pages || 0}/${progress.total_pages})`;
        }
        return "辨識中…";
      }
      case "ready":
        return "待核對";
      case "saved":
        return "已寫入";
      case "error":
        return "錯誤";
      default:
        return status;
    }
  }

  function formatSec(sec) {
    if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return "—";
    const s = Math.max(0, Math.round(Number(sec)));
    const mm = String(Math.floor(s / 60)).padStart(2, "0");
    const ss = String(s % 60).padStart(2, "0");
    return `${mm}:${ss}`;
  }

  function formatMs(ms) {
    if (ms === null || ms === undefined || Number.isNaN(Number(ms))) return "—";
    return `${(Number(ms) / 1000).toFixed(2)}s`;
  }

  function buildInitialProgress(item) {
    const total = Math.max(0, item.total_pages || 0);
    const isQueued = item.status === "uploaded";
    const pages = [];
    for (let i = 1; i <= total; i += 1) {
      pages.push({
        page_no: i,
        status: "pending",
        kind: null,
        source_tier: null,
        mean_confidence: null,
        vlm_used: false,
        duration_ms: null,
        message: "等待中",
      });
    }
    return {
      file_id: item.file_id,
      filename: item.filename,
      stage: isQueued ? "idle" : "preparing",
      stage_label: isQueued ? "等待排隊辨識…" : "準備解析 PDF…",
      current_page: 0,
      total_pages: total,
      completed_pages: 0,
      percent: isQueued ? 0 : 2,
      elapsed_sec: 0,
      eta_sec: null,
      pages,
      error: null,
    };
  }

  function progressStatusMeta(status) {
    switch (status) {
      case "running":
        return { text: "辨識中", cls: "is-running" };
      case "done":
        return { text: "完成", cls: "is-done" };
      case "error":
        return { text: "失敗", cls: "is-error" };
      default:
        return { text: "等待中", cls: "is-pending" };
    }
  }

  function formatOcrBackend(backend) {
    if (backend === "cuda") return "GPU·CUDA";
    if (backend === "dml") return "GPU·DirectML";
    if (backend === "cpu") return "CPU";
    return "";
  }

  function progressTierLabel(p) {
    const tier = p.source_tier || p.kind;
    if (tier === "vlm") return { text: "VLM 補救", cls: "tier-vlm" };
    if (tier === "ocr") {
      const b = formatOcrBackend(p.ocr_backend);
      return { text: b ? `本地 OCR · ${b}` : "本地 OCR", cls: b.startsWith("GPU") ? "tier-ocr tier-gpu" : "tier-ocr" };
    }
    if (tier === "text") return { text: "向量文字", cls: "tier-text" };
    if (tier === "blank") return { text: "空白頁", cls: "" };
    return { text: "—", cls: "" };
  }

  function renderProgressHtml(item, progress) {
    const prog = progress || buildInitialProgress(item);
    const pages = Array.isArray(prog.pages) ? prog.pages : [];
    const total = prog.total_pages || pages.length || 0;
    const completed = prog.completed_pages || pages.filter((p) => p.status === "done").length;
    const pct = Math.max(0, Math.min(100, Math.round(prog.percent || 0)));
    const isRunning = !["idle", "done", "error"].includes(prog.stage);

    let textCount = 0;
    let ocrCount = 0;
    let vlmCount = 0;
    let blankCount = 0;
    pages.forEach((p) => {
      if (p.status !== "done") return;
      if (p.source_tier === "text") textCount += 1;
      else if (p.source_tier === "vlm") vlmCount += 1;
      else if (p.source_tier === "ocr") ocrCount += 1;
      else if (p.source_tier === "blank") blankCount += 1;
    });

    const etaText =
      prog.stage === "done"
        ? "00:00"
        : prog.eta_sec !== null && prog.eta_sec !== undefined
          ? formatSec(prog.eta_sec)
          : isRunning
            ? "計算中…"
            : "—";

    const rowsHtml =
      pages.length === 0
        ? `<tr><td colspan="6" class="prog-empty-cell">尚無頁面資訊</td></tr>`
        : pages
            .map((p) => {
              const st = progressStatusMeta(p.status);
              const tier = progressTierLabel(p);
              const confText =
                p.status === "done" && p.mean_confidence !== null && p.mean_confidence !== undefined
                  ? p.source_tier === "blank"
                    ? "—"
                    : `${Math.round(p.mean_confidence * 100)}%`
                  : "—";
              const msg = p.message || (p.status === "pending" ? "等待處理" : "");
              return `
                <tr class="prog-row prog-row-${escapeHtml(p.status)}" data-jump-page="${p.page_no}" title="點擊跳至第 ${p.page_no} 頁">
                  <td class="prog-col-page">P.${p.page_no}</td>
                  <td><span class="prog-status-pill ${st.cls}">${escapeHtml(st.text)}</span></td>
                  <td>${tier.text === "—" ? "—" : `<span class="page-tier-badge ${tier.cls}">${escapeHtml(tier.text)}</span>`}</td>
                  <td class="prog-col-num">${escapeHtml(confText)}</td>
                  <td class="prog-col-num">${escapeHtml(formatMs(p.duration_ms))}</td>
                  <td class="prog-col-msg" title="${escapeHtml(msg)}">${escapeHtml(msg)}</td>
                </tr>
              `;
            })
            .join("");

    const errorHtml = prog.error
      ? `<div class="prog-error-box">錯誤：${escapeHtml(prog.error)}</div>`
      : "";

    return `
      <div class="progress-card">
        <div class="progress-card-head">
          <div class="progress-stage-label">${escapeHtml(prog.stage_label || statusText(item.status, prog))}</div>
          <div class="progress-pct">${pct}%</div>
        </div>
        <div class="progress-bar-track">
          <div class="progress-bar-fill${isRunning ? " is-active" : ""}${prog.stage === "error" ? " is-error" : ""}${prog.stage === "done" ? " is-done" : ""}" style="width: ${pct}%"></div>
        </div>
        <div class="progress-metrics">
          <span>進度：<strong>${completed} / ${total}</strong> 頁</span>
          <span>已耗時：<strong>${escapeHtml(formatSec(prog.elapsed_sec))}</strong></span>
          <span>預估剩餘：<strong>${escapeHtml(etaText)}</strong></span>
        </div>
        <div class="progress-tier-summary">
          <span class="tier-chip tier-text">向量文字 ${textCount}</span>
          <span class="tier-chip tier-ocr">本地 OCR ${ocrCount}</span>
          <span class="tier-chip tier-vlm">VLM 補救 ${vlmCount}</span>
          <span class="tier-chip">空白頁 ${blankCount}</span>
          <span class="prog-jump-hint">點擊任一列可跳轉左側預覽</span>
        </div>
        ${errorHtml}
      </div>
      <div class="progress-table-wrap">
        <table class="progress-table">
          <thead>
            <tr>
              <th style="width:56px">頁碼</th>
              <th style="width:74px">狀態</th>
              <th style="width:94px">辨識方式</th>
              <th style="width:66px">信心度</th>
              <th style="width:68px">耗時</th>
              <th>說明</th>
            </tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>
    `;
  }

  function bindProgressRowClicks(container, fileId) {
    container.querySelectorAll("[data-jump-page]").forEach((row) => {
      row.addEventListener("click", () => {
        const pageNo = parseInt(row.dataset.jumpPage, 10);
        if (Number.isNaN(pageNo)) return;
        if (fileId && state.activeFileId !== fileId) {
          state.activeFileId = fileId;
          state.activeFieldKey = null;
          state.currentPage = pageNo;
          renderQueue();
          renderActiveFile();
          scrollToPage(pageNo);
        } else {
          scrollToPage(pageNo);
        }
      });
    });
  }

  function updateProgressButton() {
    els.btnProgressModal.disabled = state.files.length === 0;
  }

  function updateQueueChip(item) {
    const chip = els.queueList.querySelector(`.file-chip[data-file-id="${CSS.escape(item.file_id)}"]`);
    if (!chip) return;
    const dot = chip.querySelector(".status-dot");
    if (dot) dot.className = `status-dot ${item.status}`;
    const st = chip.querySelector(".chip-status");
    if (st) st.textContent = statusText(item.status, item.progress);
  }

  function clearProgressPanel() {
    els.progressPanel.hidden = true;
    els.progressPanel.innerHTML = "";
    delete els.progressPanel.dataset.fileId;
    delete els.progressPanel.dataset.lastCurrentPage;
  }

  function renderProgressPanel(item, scrollToCurrent = false) {
    const prevFileId = els.progressPanel.dataset.fileId || "";
    const prevPage = prevFileId === item.file_id ? els.progressPanel.dataset.lastCurrentPage || "" : "";
    const curPage = String(item.progress?.current_page || 0);
    els.progressPanel.innerHTML = renderProgressHtml(item, item.progress);
    els.progressPanel.dataset.fileId = item.file_id;
    els.progressPanel.dataset.lastCurrentPage = curPage;
    bindProgressRowClicks(els.progressPanel, item.file_id);
    if (scrollToCurrent && curPage !== "0" && curPage !== prevPage) {
      const runningRow = els.progressPanel.querySelector(`.prog-row[data-jump-page="${curPage}"]`);
      if (runningRow) {
        runningRow.scrollIntoView({ block: "nearest" });
      }
    }
  }

  async function fetchProgressSnapshot(fileId) {
    const item = state.files.find((f) => f.file_id === fileId);
    if (!item) return null;
    const seq = (progressSeq.get(fileId) || 0) + 1;
    progressSeq.set(fileId, seq);
    try {
      const res = await fetch(`/api/analyze/${encodeURIComponent(fileId)}/progress`);
      if (!res.ok) return null;
      const snap = await res.json();
      if (progressSeq.get(fileId) !== seq) return null;
      item.progress = snap;
      updateQueueChip(item);
      if (state.activeFileId === fileId && item.status === "analyzing") {
        renderProgressPanel(item, true);
      }
      if (state.progressModalOpen) {
        renderProgressModal();
      }
      return snap;
    } catch {
      return null;
    }
  }

  function startProgressPolling(fileId) {
    stopProgressPolling(fileId);
    fetchProgressSnapshot(fileId);
    const timer = setInterval(() => {
      fetchProgressSnapshot(fileId);
    }, 350);
    progressPolls.set(fileId, timer);
  }

  function stopProgressPolling(fileId) {
    const timer = progressPolls.get(fileId);
    if (timer) {
      clearInterval(timer);
      progressPolls.delete(fileId);
    }
  }

  function openProgressModal(preferredFileId = null) {
    if (state.files.length === 0) return;
    state.progressModalOpen = true;
    state.progressModalFileId = preferredFileId || state.activeFileId || state.files[0].file_id;
    renderProgressModal();
    els.progressModal.hidden = false;
  }

  function closeProgressModal() {
    state.progressModalOpen = false;
    els.progressModal.hidden = true;
  }

  function renderProgressModal() {
    if (state.files.length === 0) {
      els.progModalSub.textContent = "尚未上傳檔案";
      els.progFileTabs.innerHTML = "";
      els.progModalBody.innerHTML = '<div class="table-empty">尚未上傳任何 PDF 檔案。</div>';
      return;
    }

    const totalFiles = state.files.length;
    const doneFiles = state.files.filter((f) => f.status === "ready" || f.status === "saved").length;
    const runningFiles = state.files.filter((f) => f.status === "analyzing").length;
    els.progModalSub.textContent = `共 ${totalFiles} 份檔案 · 已完成 ${doneFiles} 份${runningFiles > 0 ? ` · 辨識中 ${runningFiles} 份` : ""}`;

    let selected = state.files.find((f) => f.file_id === state.progressModalFileId);
    if (!selected) {
      selected = state.files[0];
      state.progressModalFileId = selected.file_id;
    }

    els.progFileTabs.innerHTML = "";
    state.files.forEach((f) => {
      const pct =
        f.status === "ready" || f.status === "saved"
          ? 100
          : Math.max(0, Math.min(100, Math.round(f.progress?.percent || 0)));
      const tab = document.createElement("button");
      tab.type = "button";
      tab.className = `prog-file-tab${f.file_id === selected.file_id ? " active" : ""}`;
      tab.innerHTML = `
        <span class="status-dot ${escapeHtml(f.status)}"></span>
        <span class="prog-tab-name">${escapeHtml(f.filename)}</span>
        <span class="prog-tab-pct">${pct}%</span>
      `;
      tab.addEventListener("click", () => {
        state.progressModalFileId = f.file_id;
        renderProgressModal();
      });
      els.progFileTabs.appendChild(tab);
    });

    els.progModalBody.innerHTML = renderProgressHtml(selected, selected.progress);
    bindProgressRowClicks(els.progModalBody, selected.file_id);
  }

  function modeBadgeLabel(analysis) {
    if (!analysis) return "";
    const m = analysis.extraction_mode_used;
    let base = "純本地規則";
    if (m === "llm") {
      base = `LLM (${analysis.provider_used || ""}${analysis.model_used ? " / " + analysis.model_used : ""})`;
    } else if (m === "local_fallback") {
      base = "本地規則（LLM 降級）";
    }
    const ocrBackend = formatOcrBackend(analysis.ocr_backend_used);
    if (ocrBackend) {
      return `${base} · OCR: ${ocrBackend}`;
    }
    return base;
  }

  function pageTierText(pageMeta) {
    if (!pageMeta) return { text: "", cls: "" };
    if (pageMeta.source_tier === "vlm") {
      return { text: "VLM 補救", cls: "tier-vlm" };
    }
    if (pageMeta.source_tier === "ocr") {
      const pct = Math.round((pageMeta.mean_confidence || 0) * 100);
      const b = formatOcrBackend(pageMeta.ocr_backend);
      const label = b ? `本地 OCR [${b}]（信心度 ${pct}%）` : `本地 OCR（信心度 ${pct}%）`;
      return { text: label, cls: b.startsWith("GPU") ? "tier-ocr tier-gpu" : "tier-ocr" };
    }
    if (pageMeta.source_tier === "blank") {
      return { text: "空白頁", cls: "" };
    }
    return { text: "向量文字", cls: "tier-text" };
  }

  async function init() {
    try {
      const res = await fetch("/api/config");
      state.config = await res.json();
      els.excelPathLabel.textContent = `主檔：${state.config.excel_path}`;
      els.excelCount.textContent = String(state.config.excel_count || 0);
      els.providerSelect.value = state.config.default_provider || "gemini";
      if (state.config.default_ocr_device && els.ocrDevice) {
        els.ocrDevice.value = state.config.default_ocr_device;
      }
      if (els.forceOcr) {
        els.forceOcr.checked = Boolean(state.config.default_force_ocr);
      }
      updateProviderOptions();
      updateOcrDeviceOptions();
    } catch (err) {
      els.excelPathLabel.textContent = "無法連線至本機後端服務";
      toast(`初始化失敗：${err.message}`, "error");
    }

    bindEvents();
  }

  function updateOcrDeviceOptions() {
    const rt = state.config?.ocr_runtime;
    if (!rt || !els.ocrDevice) return;
    const gpuTag = rt.preferred_gpu_backend === "cuda" ? "CUDA" : rt.preferred_gpu_backend === "dml" ? "DirectML" : "";
    const shortGpuName = (rt.gpu_name || "")
      .replace(/^NVIDIA\s+GeForce\s+/i, "")
      .replace(/^NVIDIA\s+/i, "")
      .trim();
    const opts = Array.from(els.ocrDevice.options);
    opts.forEach((opt) => {
      if (opt.value === "auto") {
        opt.textContent = rt.gpu_available
          ? `自動（${gpuTag} ✓）`
          : "自動（目前 CPU）";
      } else if (opt.value === "gpu") {
        if (rt.gpu_available) {
          opt.textContent = shortGpuName
            ? `本地 GPU（${shortGpuName} · ${gpuTag} ✓）`
            : `本地 GPU（${gpuTag} ✓）`;
        } else {
          opt.textContent = "本地 GPU（未安裝加速套件）";
        }
      } else if (opt.value === "cpu") {
        opt.textContent = "本地 CPU";
      }
    });
    if (rt.install_hint) {
      els.ocrDevice.title = rt.install_hint;
    } else if (rt.gpu_available) {
      const vram = rt.gpu_vram_mb ? ` / ${rt.gpu_vram_mb} MB` : "";
      els.ocrDevice.title = `已啟用本地 GPU OCR：${rt.gpu_name || gpuTag}${vram}（${gpuTag}）`;
    }
  }

  function updateProviderOptions() {
    if (!state.config || !state.config.providers) return;
    Array.from(els.providerSelect.options).forEach((opt) => {
      const ready = Boolean(state.config.providers[opt.value]);
      const baseLabel = {
        gemini: "Gemini",
        openai: "OpenAI",
        ollama: "Ollama（本地）",
        custom: "Custom",
      }[opt.value] || opt.value;
      opt.textContent = ready ? `${baseLabel} ✓` : `${baseLabel}（未設定）`;
    });
  }

  function bindEvents() {
    // Upload
    els.dropzone.addEventListener("click", () => els.fileInput.click());
    els.dropzone.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        els.fileInput.click();
      }
    });
    els.fileInput.addEventListener("change", (e) => {
      if (e.target.files && e.target.files.length > 0) {
        handleUpload(Array.from(e.target.files));
        e.target.value = "";
      }
    });
    ["dragenter", "dragover"].forEach((ev) => {
      els.dropzone.addEventListener(ev, (e) => {
        e.preventDefault();
        els.dropzone.classList.add("dragover");
      });
    });
    ["dragleave", "drop"].forEach((ev) => {
      els.dropzone.addEventListener(ev, (e) => {
        e.preventDefault();
        els.dropzone.classList.remove("dragover");
      });
    });
    els.dropzone.addEventListener("drop", (e) => {
      const dropped = Array.from(e.dataTransfer?.files || []);
      if (dropped.length > 0) {
        handleUpload(dropped);
      }
    });

    // Viewer navigation & zoom
    els.btnPrevPage.addEventListener("click", () => scrollToPage(state.currentPage - 1));
    els.btnNextPage.addEventListener("click", () => scrollToPage(state.currentPage + 1));
    els.pageNumberInput.addEventListener("change", () => {
      const num = parseInt(els.pageNumberInput.value, 10);
      if (!Number.isNaN(num)) scrollToPage(num);
    });
    els.btnZoomIn.addEventListener("click", () => setZoom(state.zoom + 0.2));
    els.btnZoomOut.addEventListener("click", () => setZoom(state.zoom - 0.2));
    els.btnZoomFit.addEventListener("click", () => setZoom(1.0));
    els.pdfScroll.addEventListener("scroll", onPdfScroll);

    // Actions
    els.btnProgressModal.addEventListener("click", () => openProgressModal(state.activeFileId));
    els.btnReanalyze.addEventListener("click", () => {
      const item = getActiveFile();
      if (item) analyzeFile(item.file_id);
    });
    els.btnSaveExcel.addEventListener("click", onClickSaveExcel);
    els.btnViewExcel.addEventListener("click", openRecordsModal);
    els.btnDownloadExcel.addEventListener("click", downloadExcel);
    els.btnOpenExcel.addEventListener("click", openExcelLocal);

    // Duplicate modal
    els.dupClose.addEventListener("click", closeDuplicateModal);
    els.dupCancel.addEventListener("click", closeDuplicateModal);
    els.dupAppend.addEventListener("click", () => commitSave("append", null));
    els.dupOverwrite.addEventListener("click", () => {
      const row = state.duplicateContext?.matches?.[0]?.row_index ?? null;
      commitSave("overwrite", row);
    });

    // Records modal
    els.recClose.addEventListener("click", closeRecordsModal);
    els.recDone.addEventListener("click", closeRecordsModal);
    els.recDownload.addEventListener("click", downloadExcel);
    els.recordsSearch.addEventListener("input", renderRecordsTable);

    // Progress modal
    els.progClose.addEventListener("click", closeProgressModal);
    els.progDone.addEventListener("click", closeProgressModal);

    // Splitter drag
    initSplitter();
  }

  function initSplitter() {
    let dragging = false;
    els.splitter.addEventListener("mousedown", (e) => {
      e.preventDefault();
      dragging = true;
      document.body.style.cursor = "col-resize";
    });
    window.addEventListener("mousemove", (e) => {
      if (!dragging) return;
      const wsRect = document.querySelector(".workspace").getBoundingClientRect();
      const pct = ((e.clientX - wsRect.left) / wsRect.width) * 100;
      const clamped = Math.max(28, Math.min(72, pct));
      els.pdfPane.style.width = `${clamped}%`;
    });
    window.addEventListener("mouseup", () => {
      if (!dragging) return;
      dragging = false;
      document.body.style.cursor = "";
    });
  }

  async function handleUpload(fileList) {
    const pdfs = fileList.filter((f) => f.name.toLowerCase().endsWith(".pdf"));
    if (pdfs.length === 0) {
      toast("請上傳 .pdf 格式的合約檔案。", "warn");
      return;
    }

    const formData = new FormData();
    pdfs.forEach((f) => formData.append("files", f));

    try {
      const res = await fetch("/api/upload", { method: "POST", body: formData });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || "上傳失敗");
      }

      if (data.errors && data.errors.length > 0) {
        data.errors.forEach((err) => toast(`${err.filename}：${err.error}`, "warn"));
      }

      const added = data.files || [];
      added.forEach((f) => {
        state.files.push({
          file_id: f.file_id,
          filename: f.filename,
          total_pages: f.total_pages,
          status: "uploaded",
          analysis: null,
          formValues: {},
          error: null,
          saved_row: null,
          archived_filename: null,
          progress: null,
        });
      });

      if (!state.activeFileId && added.length > 0) {
        state.activeFileId = added[0].file_id;
      }

      renderQueue();
      renderActiveFile();

      // Analyze sequentially so local OCR doesn't compete for CPU
      for (const f of added) {
        await analyzeFile(f.file_id);
      }
    } catch (err) {
      toast(`上傳失敗：${err.message}`, "error");
    }
  }

  async function analyzeFile(fileId) {
    const item = state.files.find((f) => f.file_id === fileId);
    if (!item) return;

    item.status = "analyzing";
    item.error = null;
    item.progress = buildInitialProgress(item);
    renderQueue();
    if (state.activeFileId === fileId) {
      renderActiveFile();
    }
    if (state.progressModalOpen) {
      renderProgressModal();
    }
    startProgressPolling(fileId);

    const payload = {
      extract_mode: els.extractMode.value,
      api_provider: els.providerSelect.value,
      ocr_device: els.ocrDevice ? els.ocrDevice.value : "auto",
      force_ocr: els.forceOcr ? els.forceOcr.checked : false,
      fallback_vlm: els.fallbackVlm.checked,
    };

    try {
      const res = await fetch(`/api/analyze/${encodeURIComponent(fileId)}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || "辨識失敗");
      }

      item.analysis = data;
      item.total_pages = data.total_pages;
      item.status = data.status || "ready";
      item.formValues = {};
      Object.entries(data.fields || {}).forEach(([k, fv]) => {
        item.formValues[k] = fv.value || "";
      });

      toast(`已完成辨識：${item.filename}`, "success", 2400);
    } catch (err) {
      item.status = "error";
      item.error = err.message;
      toast(`辨識失敗（${item.filename}）：${err.message}`, "error", 5000);
    } finally {
      stopProgressPolling(fileId);
      await fetchProgressSnapshot(fileId);
    }

    renderQueue();
    if (state.activeFileId === fileId) {
      renderActiveFile();
    }
    if (state.progressModalOpen) {
      renderProgressModal();
    }
  }

  function renderQueue() {
    updateProgressButton();
    if (state.files.length === 0) {
      els.queueList.innerHTML = '<span class="queue-empty">尚未上傳檔案</span>';
      return;
    }

    els.queueList.innerHTML = "";
    state.files.forEach((f) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.dataset.fileId = f.file_id;
      chip.className = `file-chip${f.file_id === state.activeFileId ? " active" : ""}`;
      chip.innerHTML = `
        <span class="status-dot ${escapeHtml(f.status)}"></span>
        <span>${escapeHtml(f.filename)}</span>
        <span class="chip-status">${escapeHtml(statusText(f.status, f.progress))}</span>
      `;
      chip.addEventListener("click", () => {
        state.activeFileId = f.file_id;
        state.activeFieldKey = null;
        state.currentPage = 1;
        if (els.formScroll) els.formScroll.scrollTop = 0;
        renderQueue();
        renderActiveFile();
      });
      els.queueList.appendChild(chip);
    });
  }

  function renderActiveFile() {
    const item = getActiveFile();
    if (!item) {
      els.activeFilename.textContent = "未選取合約";
      els.activeModeBadge.hidden = true;
      els.warningBanner.hidden = true;
      els.btnReanalyze.disabled = true;
      els.btnSaveExcel.disabled = true;
      els.sourceFilenameHint.textContent = "來源檔名：—";
      els.savedStatusHint.hidden = true;
      els.pdfEmptyState.hidden = false;
      els.pdfPages.innerHTML = "";
      els.formEmptyState.hidden = false;
      clearProgressPanel();
      els.contractForm.hidden = true;
      els.pageTotalLabel.textContent = "0";
      els.pageTierBadge.hidden = true;
      return;
    }

    els.activeFilename.textContent = item.filename;
    els.sourceFilenameHint.textContent = `來源檔名：${item.filename}`;
    els.btnReanalyze.disabled = item.status === "analyzing";
    els.btnSaveExcel.disabled = item.status === "analyzing" || !item.analysis;

    if (item.saved_row) {
      els.savedStatusHint.hidden = false;
      els.savedStatusHint.textContent = `已寫入第 ${item.saved_row} 列`;
    } else {
      els.savedStatusHint.hidden = true;
    }

    if (item.analysis) {
      els.activeModeBadge.hidden = false;
      els.activeModeBadge.textContent = modeBadgeLabel(item.analysis);
    } else {
      els.activeModeBadge.hidden = true;
    }

    // Warnings
    const warnings = [];
    if (item.error) warnings.push(`錯誤：${item.error}`);
    if (item.analysis?.warnings?.length) warnings.push(...item.analysis.warnings);
    if (warnings.length > 0) {
      els.warningBanner.hidden = false;
      els.warningBanner.innerHTML = warnings.map((w) => `<div>⚠ ${escapeHtml(w)}</div>`).join("");
    } else {
      els.warningBanner.hidden = true;
    }

    renderPdfPages(item);
    renderForm(item);
  }

  function computeBasePageWidth() {
    const scrollW = els.pdfScroll.clientWidth || 640;
    return Math.max(320, scrollW - 52);
  }

  function renderPdfPages(item) {
    els.pdfEmptyState.hidden = true;
    els.pdfPages.innerHTML = "";
    const total = item.total_pages || item.analysis?.total_pages || 0;
    els.pageTotalLabel.textContent = String(total);
    els.pageNumberInput.max = String(Math.max(1, total));
    els.pageNumberInput.value = String(Math.min(Math.max(1, state.currentPage), Math.max(1, total)));

    const pageWidth = Math.round(computeBasePageWidth() * state.zoom);
    els.zoomLabel.textContent = `${Math.round(state.zoom * 100)}%`;

    for (let p = 1; p <= total; p += 1) {
      const meta = item.analysis?.pages?.find((pm) => pm.page_no === p);
      const wrap = document.createElement("div");
      wrap.className = "pdf-page-wrap";
      wrap.dataset.pageNo = String(p);
      wrap.style.width = `${pageWidth}px`;
      if (meta && meta.width > 0 && meta.height > 0) {
        wrap.style.aspectRatio = `${meta.width} / ${meta.height}`;
      }

      const img = document.createElement("img");
      img.alt = `第 ${p} 頁`;
      img.loading = p <= 2 ? "eager" : "lazy";
      img.src = `/api/pdf/${encodeURIComponent(item.file_id)}/page/${p}?dpi=150`;
      wrap.appendChild(img);

      const tag = document.createElement("div");
      tag.className = "pdf-page-tag";
      const tierInfo = pageTierText(meta);
      tag.textContent = tierInfo.text ? `P.${p} · ${tierInfo.text}` : `P.${p}`;
      wrap.appendChild(tag);

      const overlay = document.createElement("div");
      overlay.className = "highlight-layer";
      overlay.dataset.pageNo = String(p);
      wrap.appendChild(overlay);

      els.pdfPages.appendChild(wrap);
    }

    updateCurrentPageTierBadge(item);
    applyHighlights();
  }

  function updateCurrentPageTierBadge(item) {
    const meta = item?.analysis?.pages?.find((pm) => pm.page_no === state.currentPage);
    if (!meta) {
      els.pageTierBadge.hidden = true;
      return;
    }
    const info = pageTierText(meta);
    els.pageTierBadge.hidden = false;
    els.pageTierBadge.className = `page-tier-badge ${info.cls}`;
    els.pageTierBadge.textContent = info.text;
  }

  function setZoom(nextZoom) {
    const clamped = Math.max(0.5, Math.min(2.0, Math.round(nextZoom * 10) / 10));
    state.zoom = clamped;
    els.zoomLabel.textContent = `${Math.round(clamped * 100)}%`;
    const widthPx = Math.round(computeBasePageWidth() * clamped);
    els.pdfPages.querySelectorAll(".pdf-page-wrap").forEach((wrap) => {
      wrap.style.width = `${widthPx}px`;
    });
  }

  function scrollToPage(pageNo) {
    const item = getActiveFile();
    if (!item) return;
    const total = item.total_pages || 1;
    const targetPage = Math.max(1, Math.min(total, pageNo));
    state.currentPage = targetPage;
    els.pageNumberInput.value = String(targetPage);
    updateCurrentPageTierBadge(item);

    const wrap = els.pdfPages.querySelector(`.pdf-page-wrap[data-page-no="${targetPage}"]`);
    if (wrap) {
      wrap.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  function onPdfScroll() {
    const item = getActiveFile();
    if (!item) return;
    const scrollTop = els.pdfScroll.scrollTop + els.pdfScroll.clientHeight * 0.25;
    let current = 1;
    els.pdfPages.querySelectorAll(".pdf-page-wrap").forEach((wrap) => {
      if (wrap.offsetTop <= scrollTop) {
        current = parseInt(wrap.dataset.pageNo, 10) || current;
      }
    });
    if (current !== state.currentPage) {
      state.currentPage = current;
      els.pageNumberInput.value = String(current);
      updateCurrentPageTierBadge(item);
    }
  }

  function renderForm(item) {
    if (item.status === "analyzing") {
      els.formEmptyState.hidden = true;
      els.contractForm.hidden = true;
      els.progressPanel.hidden = false;
      renderProgressPanel(item, false);
      return;
    }

    clearProgressPanel();

    if (!item.analysis || !state.config?.fields) {
      els.formEmptyState.hidden = false;
      els.formEmptyState.innerHTML = `
        <div class="empty-title">${item.status === "error" ? "辨識失敗" : "等待辨識中"}</div>
        <p>${item.error ? escapeHtml(item.error) : "請點擊右上角「重新辨識」以再試一次。"}</p>
      `;
      els.contractForm.hidden = true;
      return;
    }

    els.formEmptyState.hidden = true;
    els.contractForm.hidden = false;
    els.contractForm.innerHTML = "";

    const groups = [];
    const groupMap = new Map();
    state.config.fields.forEach((spec) => {
      if (!groupMap.has(spec.group)) {
        const list = [];
        groupMap.set(spec.group, list);
        groups.push({ name: spec.group, items: list });
      }
      groupMap.get(spec.group).push(spec);
    });

    groups.forEach((grp) => {
      const section = document.createElement("div");
      section.className = "field-group";
      section.innerHTML = `<div class="field-group-title">${escapeHtml(grp.name)}</div>`;

      grp.items.forEach((spec) => {
        const fv = item.analysis.fields?.[spec.key] || {
          key: spec.key,
          label: spec.label,
          value: "",
          evidence: "",
          page: null,
          bboxes: [],
          confidence: 0,
          low_confidence: false,
          method: "empty",
        };
        const currentVal = item.formValues[spec.key] ?? fv.value ?? "";
        const isWarn = spec.key !== "notes" && (fv.low_confidence || !currentVal);

        const card = document.createElement("div");
        card.className = `field-card${state.activeFieldKey === spec.key ? " active" : ""}${isWarn ? " low-conf" : ""}`;
        card.dataset.fieldKey = spec.key;

        const hasPage = fv.page !== null && fv.page !== undefined;
        const hasBoxes = Array.isArray(fv.bboxes) && fv.bboxes.length > 0;
        const confPct = Math.round((fv.confidence || 0) * 100);

        let badgeHtml = "";
        if (spec.key !== "notes") {
          if (hasPage) {
            badgeHtml += `<button type="button" class="locate-btn${hasBoxes ? "" : " no-box"}" data-locate="${escapeHtml(spec.key)}" title="${hasBoxes ? "跳至來源位置並高亮框選" : "跳至來源頁碼（未精準匹配文字框）"}">P.${fv.page} 定位</button>`;
          }
          if (fv.value) {
            badgeHtml += `<span class="conf-badge ${fv.low_confidence ? "conf-warn" : "conf-ok"}">${fv.low_confidence ? `待確認 ${confPct}%` : `${confPct}%`}</span>`;
          } else {
            badgeHtml += `<span class="conf-badge conf-warn">未找到</span>`;
          }
        }

        const inputHtml =
          spec.kind === "textarea"
            ? `<textarea class="field-textarea" data-key="${escapeHtml(spec.key)}" placeholder="${escapeHtml(spec.placeholder || "")}">${escapeHtml(currentVal)}</textarea>`
            : `<input type="text" class="field-input" data-key="${escapeHtml(spec.key)}" value="${escapeHtml(currentVal)}" placeholder="${escapeHtml(spec.placeholder || "")}" />`;

        const evidenceHtml = fv.evidence
          ? `<div class="field-evidence" title="${escapeHtml(fv.evidence)}">原文依據：${escapeHtml(fv.evidence)}</div>`
          : "";

        card.innerHTML = `
          <div class="field-card-top">
            <label class="field-label">${escapeHtml(spec.label)}</label>
            <div class="field-badges">${badgeHtml}</div>
          </div>
          ${inputHtml}
          ${evidenceHtml}
        `;

        const inputEl = card.querySelector("[data-key]");
        inputEl.addEventListener("input", (e) => {
          item.formValues[spec.key] = e.target.value;
        });
        inputEl.addEventListener("focus", () => focusField(spec.key));

        card.addEventListener("click", (e) => {
          if (e.target.closest("[data-locate]")) {
            e.stopPropagation();
          }
          focusField(spec.key);
        });

        section.appendChild(card);
      });

      els.contractForm.appendChild(section);
    });
  }

  function focusField(fieldKey) {
    const item = getActiveFile();
    if (!item || !item.analysis) return;

    state.activeFieldKey = fieldKey;
    els.contractForm.querySelectorAll(".field-card").forEach((c) => {
      c.classList.toggle("active", c.dataset.fieldKey === fieldKey);
    });

    const fv = item.analysis.fields?.[fieldKey];
    applyHighlights();

    if (!fv || !fv.page) return;

    const targetPage = fv.page;
    state.currentPage = targetPage;
    els.pageNumberInput.value = String(targetPage);
    updateCurrentPageTierBadge(item);

    const wrap = els.pdfPages.querySelector(`.pdf-page-wrap[data-page-no="${targetPage}"]`);
    if (!wrap) return;

    const firstBox = fv.bboxes && fv.bboxes.length > 0 ? fv.bboxes[0] : null;
    if (firstBox) {
      // Wait one frame in case layout is settling
      requestAnimationFrame(() => {
        const boxCenterRatio = (firstBox.y0 + firstBox.y1) / 2;
        const targetY = wrap.offsetTop + wrap.offsetHeight * boxCenterRatio;
        const scrollTo = Math.max(0, targetY - els.pdfScroll.clientHeight * 0.42);
        els.pdfScroll.scrollTo({ top: scrollTo, behavior: "smooth" });
      });
    } else {
      wrap.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  function applyHighlights() {
    els.pdfPages.querySelectorAll(".highlight-layer").forEach((layer) => {
      layer.innerHTML = "";
    });

    const item = getActiveFile();
    if (!item?.analysis || !state.activeFieldKey) return;

    const fv = item.analysis.fields?.[state.activeFieldKey];
    if (!fv || !Array.isArray(fv.bboxes) || fv.bboxes.length === 0) return;

    fv.bboxes.forEach((box, idx) => {
      const layer = els.pdfPages.querySelector(`.highlight-layer[data-page-no="${box.page}"]`);
      if (!layer) return;

      const padX = 0.004;
      const padY = 0.003;
      const left = Math.max(0, (box.x0 - padX) * 100);
      const top = Math.max(0, (box.y0 - padY) * 100);
      const right = Math.min(100, (box.x1 + padX) * 100);
      const bottom = Math.min(100, (box.y1 + padY) * 100);

      const div = document.createElement("div");
      div.className = "bbox-highlight";
      div.style.left = `${left}%`;
      div.style.top = `${top}%`;
      div.style.width = `${Math.max(1.2, right - left)}%`;
      div.style.height = `${Math.max(1.2, bottom - top)}%`;

      if (idx === 0) {
        const lbl = document.createElement("div");
        lbl.className = "bbox-label";
        lbl.textContent = fv.label;
        div.appendChild(lbl);
      }
      layer.appendChild(div);
    });
  }

  async function onClickSaveExcel() {
    const item = getActiveFile();
    if (!item || !item.analysis) return;

    const contractNo = (item.formValues.contract_no || "").trim();
    try {
      const res = await fetch("/api/excel/check-duplicate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          contract_no: contractNo,
          source_filename: item.filename,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "檢查重複失敗");

      if (data.has_duplicate && data.matches?.length > 0) {
        openDuplicateModal(item, data.matches);
        return;
      }
      await commitSave("append", null);
    } catch (err) {
      toast(`儲存前檢查失敗：${err.message}`, "error");
    }
  }

  function openDuplicateModal(item, matches) {
    state.duplicateContext = { item, matches };
    const first = matches[0];
    const reasons = first.matched_by.join("、");
    els.dupDesc.textContent = `Excel 第 ${first.row_index} 列已有相符紀錄（比對條件：${reasons}）。請確認要更新覆蓋該列，還是另行新增一列：`;

    const fields = state.config?.fields || [];
    const rowsHtml = fields
      .map((spec) => {
        const oldVal = first.existing_record?.[spec.key] || "";
        const newVal = item.formValues?.[spec.key] || "";
        const diff = oldVal.trim() !== newVal.trim();
        return `
          <tr class="${diff ? "dup-row-diff" : ""}">
            <th>${escapeHtml(spec.label)}</th>
            <td>${escapeHtml(oldVal || "—")}</td>
            <td>${escapeHtml(newVal || "—")}</td>
          </tr>
        `;
      })
      .join("");

    els.dupCompareWrap.innerHTML = `
      <table class="dup-table">
        <thead>
          <tr>
            <th style="width:130px">欄位</th>
            <th>Excel 既有資料（第 ${first.row_index} 列）</th>
            <th>本次核對資料</th>
          </tr>
        </thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    `;
    els.dupOverwrite.textContent = `更新覆蓋原列（第 ${first.row_index} 列）`;
    els.dupModal.hidden = false;
  }

  function closeDuplicateModal() {
    els.dupModal.hidden = true;
    state.duplicateContext = null;
  }

  async function commitSave(mode, overwriteRow) {
    const item = state.duplicateContext?.item || getActiveFile();
    if (!item) return;

    closeDuplicateModal();
    els.btnSaveExcel.disabled = true;

    try {
      const res = await fetch("/api/excel/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          file_id: item.file_id,
          fields: item.formValues,
          mode,
          overwrite_row: overwriteRow,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || "寫入失敗");
      }

      item.status = "saved";
      item.saved_row = data.row_index;
      item.archived_filename = data.archived_filename;
      if (item.analysis) {
        item.analysis.status = "saved";
        item.analysis.saved_row = data.row_index;
      }

      els.excelCount.textContent = String(data.total_records);
      renderQueue();
      renderActiveFile();

      const actionLabel = mode === "overwrite" ? `已覆蓋第 ${data.row_index} 列` : `已新增至第 ${data.row_index} 列`;
      toast(`${actionLabel}，並已歸檔至 completed_pdf/`, "success", 3800);
    } catch (err) {
      toast(err.message, "error", 5500);
    } finally {
      els.btnSaveExcel.disabled = !getActiveFile()?.analysis;
    }
  }

  async function openRecordsModal() {
    try {
      const res = await fetch("/api/excel/records");
      const data = await res.json();
      state.excelColumns = data.columns || [];
      state.excelRecords = data.records || [];
      els.recPathSub.textContent = `${data.excel_path}（共 ${data.total} 筆）`;
      els.excelCount.textContent = String(data.total || 0);
      els.recordsSearch.value = "";
      renderRecordsTable();
      els.recordsModal.hidden = false;
    } catch (err) {
      toast(`讀取 Excel 失敗：${err.message}`, "error");
    }
  }

  function closeRecordsModal() {
    els.recordsModal.hidden = true;
  }

  function renderRecordsTable() {
    const kw = (els.recordsSearch.value || "").trim().toLowerCase();
    const filtered = !kw
      ? state.excelRecords
      : state.excelRecords.filter((rec) =>
          Object.values(rec).some((v) => String(v || "").toLowerCase().includes(kw))
        );

    const thead = els.recordsTable.querySelector("thead");
    const tbody = els.recordsTable.querySelector("tbody");

    thead.innerHTML = `<tr><th>列號</th>${state.excelColumns
      .map((c) => `<th>${escapeHtml(c.label)}</th>`)
      .join("")}</tr>`;

    if (filtered.length === 0) {
      tbody.innerHTML = "";
      els.recordsEmpty.hidden = false;
      return;
    }

    els.recordsEmpty.hidden = true;
    tbody.innerHTML = filtered
      .map(
        (rec) => `<tr>
          <td>${escapeHtml(rec.row_index)}</td>
          ${state.excelColumns
            .map((c) => {
              const v = rec[c.key] || "";
              return `<td title="${escapeHtml(v)}">${escapeHtml(v)}</td>`;
            })
            .join("")}
        </tr>`
      )
      .join("");
  }

  function downloadExcel() {
    window.location.href = "/api/excel/download";
  }

  async function openExcelLocal() {
    try {
      const res = await fetch("/api/excel/open", { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "開啟失敗");
      toast(`已於本機開啟：${data.path}`, "success", 2500);
    } catch (err) {
      toast(err.message, "error");
    }
  }

  init();
})();
