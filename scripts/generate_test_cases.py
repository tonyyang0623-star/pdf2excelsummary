"""Generate 6 realistic Traditional Chinese contract PDF test cases and ground truth."""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path
from typing import Sequence

import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFilter, ImageFont

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = PROJECT_ROOT / "sample_contracts"
FONT_PATH = Path(r"C:\Windows\Fonts\msjh.ttc")

PAGE_W_PT = 595
PAGE_H_PT = 842
SCAN_W = 1654  # A4 at 200 DPI
SCAN_H = 2339


def _ensure_font() -> Path:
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
        "找不到繁體中文字型，請安裝系統中文字型或設定 PDF2EXCEL_TEST_FONT 環境變數。"
    )


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    if not text:
        return [""]
    lines: list[str] = []
    cur = ""
    for ch in text:
        candidate = cur + ch
        if draw.textlength(candidate, font=font) <= max_width:
            cur = candidate
        else:
            if cur:
                lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines


def _draw_seal(img: Image.Image, center: tuple[int, int], radius: int, label: str, font: ImageFont.FreeTypeFont) -> None:
    """Draw a subtle translucent red corporate stamp seal on a scanned contract page."""
    overlay = Image.new("RGBA", img.size, (255, 255, 255, 0))
    od = ImageDraw.Draw(overlay)
    cx, cy = center
    red = (196, 40, 40, 145)
    od.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline=red, width=6)
    inner = radius - 14
    od.ellipse((cx - inner, cy - inner, cx + inner, cy + inner), outline=red, width=3)

    # Stack short seal characters cleanly inside
    chars = list(label[:4])
    if len(chars) >= 2:
        col_dx = radius // 3
        row_dy = radius // 3
        positions = [
            (cx + col_dx, cy - row_dy),
            (cx + col_dx, cy + row_dy),
            (cx - col_dx, cy - row_dy),
            (cx - col_dx, cy + row_dy),
        ]
        for ch, (px, py) in zip(chars, positions):
            bbox = od.textbbox((0, 0), ch, font=font)
            tw = bbox[2] - bbox[0]
            th = bbox[3] - bbox[1]
            od.text((px - tw / 2, py - th / 2 - 4), ch, fill=red, font=font)

    composited = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    img.paste(composited)


def _apply_scan_effect(
    img: Image.Image,
    *,
    angle_deg: float = 0.0,
    noise_std: float = 0.0,
    bg_gray: int = 255,
    ink_darken: float = 1.0,
    blur_radius: float = 0.0,
    seed: int = 42,
) -> Image.Image:
    out = img
    if abs(angle_deg) > 1e-3:
        out = out.rotate(
            angle_deg,
            resample=Image.Resampling.BICUBIC,
            expand=False,
            fillcolor=(bg_gray, bg_gray, bg_gray),
        )
    if blur_radius > 0:
        out = out.filter(ImageFilter.GaussianBlur(radius=blur_radius))

    arr = np.asarray(out, dtype=np.float32)
    if bg_gray < 255 or ink_darken != 1.0:
        # Gently shift paper tone & soften contrast for photocopy look
        arr = (arr / 255.0) * (bg_gray - 30 * (1.0 - ink_darken)) + 30 * (1.0 - ink_darken)
    if noise_std > 0:
        rng = np.random.default_rng(seed)
        noise = rng.normal(0.0, noise_std, size=arr.shape[:2])
        arr = arr + noise[:, :, None]
    arr = np.clip(arr, 0, 255).astype(np.uint8)
    return Image.fromarray(arr, mode="RGB")


def _add_vector_page(
    doc: pymupdf.Document,
    title: str | None,
    lines: Sequence[str],
    *,
    page_num_label: str | None = None,
) -> None:
    font_path = str(_ensure_font())
    page = doc.new_page(width=PAGE_W_PT, height=PAGE_H_PT)
    page.insert_font(fontname="msjh", fontfile=font_path)

    y = 70.0
    if title:
        tw = pymupdf.get_text_length(title, fontname="helv", fontsize=1)  # fallback unused
        _ = tw
        title_size = 18.5
        # Estimate centered x roughly for CJK wide chars
        est_w = sum(title_size if ord(ch) > 127 else title_size * 0.56 for ch in title)
        x_title = max(48.0, (PAGE_W_PT - est_w) / 2.0)
        page.insert_text((x_title, y), title, fontname="msjh", fontsize=title_size)
        y += 14.0
        page.draw_line((55, y), (PAGE_W_PT - 55, y), color=(0.2, 0.28, 0.42), width=1.2)
        y += 32.0

    font_size = 11.5
    max_pt_w = PAGE_W_PT - 112.0
    line_step = 22.0
    for raw in lines:
        if raw == "":
            y += 12.0
            continue
        # Simple character-width aware wrapping
        cur = ""
        cur_w = 0.0
        chunks: list[str] = []
        for ch in raw:
            cw = font_size if ord(ch) > 127 else font_size * 0.58
            if cur and cur_w + cw > max_pt_w:
                chunks.append(cur)
                cur = ch
                cur_w = cw
            else:
                cur += ch
                cur_w += cw
        if cur:
            chunks.append(cur)
        for chunk in chunks:
            page.insert_text((56, y), chunk, fontname="msjh", fontsize=font_size)
            y += line_step

    if page_num_label:
        page.insert_text((PAGE_W_PT / 2 - 20, PAGE_H_PT - 36), page_num_label, fontname="msjh", fontsize=9.5)


def _add_scanned_page(
    doc: pymupdf.Document,
    title: str | None,
    lines: Sequence[str],
    *,
    tmp_path: Path,
    page_num_label: str | None = None,
    angle_deg: float = 0.0,
    noise_std: float = 0.0,
    bg_gray: int = 255,
    ink_darken: float = 1.0,
    blur_radius: float = 0.0,
    seals: Sequence[tuple[tuple[int, int], int, str]] = (),
    seed: int = 42,
) -> None:
    font_path = str(_ensure_font())
    img = Image.new("RGB", (SCAN_W, SCAN_H), (bg_gray, bg_gray, bg_gray))
    draw = ImageDraw.Draw(img)

    title_font = ImageFont.truetype(font_path, 54)
    body_font = ImageFont.truetype(font_path, 38)
    footer_font = ImageFont.truetype(font_path, 28)
    seal_font = ImageFont.truetype(font_path, 30)

    margin_x = 140
    max_w = SCAN_W - margin_x * 2
    y = 165

    if title:
        tw = draw.textlength(title, font=title_font)
        draw.text(((SCAN_W - tw) / 2, y), title, fill=(18, 22, 30), font=title_font)
        y += 88
        draw.line((margin_x, y, SCAN_W - margin_x, y), fill=(48, 62, 85), width=4)
        y += 58

    ink_val = int(round(16 + (1.0 - ink_darken) * 45))
    ink = (ink_val, ink_val, ink_val + 4)

    for raw in lines:
        if raw == "":
            y += 30
            continue
        for wrapped in _wrap_text(draw, raw, body_font, max_w):
            draw.text((margin_x, y), wrapped, fill=ink, font=body_font)
            y += 64

    if page_num_label:
        fw = draw.textlength(page_num_label, font=footer_font)
        draw.text(((SCAN_W - fw) / 2, SCAN_H - 115), page_num_label, fill=(90, 96, 108), font=footer_font)

    for center, radius, label in seals:
        _draw_seal(img, center, radius, label, seal_font)

    processed = _apply_scan_effect(
        img,
        angle_deg=angle_deg,
        noise_std=noise_std,
        bg_gray=bg_gray,
        ink_darken=ink_darken,
        blur_radius=blur_radius,
        seed=seed,
    )
    processed.save(tmp_path, format="JPEG", quality=92)
    try:
        page = doc.new_page(width=PAGE_W_PT, height=PAGE_H_PT)
        page.insert_image(page.rect, filename=str(tmp_path))
    finally:
        tmp_path.unlink(missing_ok=True)


def _add_blank_page(doc: pymupdf.Document) -> None:
    doc.new_page(width=PAGE_W_PT, height=PAGE_H_PT)


def _generate_case_1(out_dir: Path) -> dict:
    filename = "01_資訊系統維護服務合約_純文字.pdf"
    path = out_dir / filename
    doc = pymupdf.open()
    _add_vector_page(
        doc,
        "核心資訊系統年度維護服務合約書",
        [
            "合約編號：CTR-2026-001",
            "",
            "立合約書人：",
            "甲方：台灣星光科技有限公司",
            "統一編號：12345678",
            "地址：台北市信義區松仁路100號12樓",
            "",
            "乙方：大華數位顧問股份有限公司",
            "統一編號：87654321",
            "地址：台北市內湖區瑞光路513巷22弄8號",
            "",
            "第一條 服務標的與範圍",
            "乙方同意就甲方核心ERP與帳務資訊系統，提供全年定期巡檢、異常排除、安全性更新與資料庫效能調校等維護服務，並維持每月系統可用率達99.5%以上。",
            "",
            "第二條 服務費用與付款方式",
            "本合約年度維護費用總計新台幣壹佰貳拾萬元整（未稅），分四季平均給付。甲方應於收到乙方合法統一發票後三十日內以匯款方式支付。",
            "",
            "第三條 服務水準承諾",
            "如發生重大系統停機事件，乙方須於接獲通報後二小時內遠端回應，並於八小時內提出復原措施或到場處理。",
        ],
        page_num_label="- 1 / 2 -",
    )
    _add_vector_page(
        doc,
        None,
        [
            "第四條 合約期間",
            "本合約有效期間自民國115年1月1日起至民國115年12月31日止。",
            "",
            "第五條 自動續約條款",
            "期滿前三十日未以書面通知不續約者，視同自動續約一年，續約期間服務內容與費用另依雙方協議辦理，若未另議則沿用原條件。",
            "",
            "第六條 保密義務與違約責任",
            "雙方因履行本合約所知悉之他方業務機密與客戶資料，非經他方事前書面同意，不得洩漏予第三人或作為本合約以外之用途。",
            "",
            "第七條 準據法與管轄法院",
            "本合約之解釋與履行均以中華民國法律為準據法，如生爭議，雙方同意以臺灣臺北地方法院為第一審管轄法院。",
            "",
            "",
            "立合約書人簽章處",
            "甲方：台灣星光科技有限公司　代表人：陳志明",
            "乙方：大華數位顧問股份有限公司　代表人：林怡君",
            "",
            "簽約日期：民國114年12月20日",
        ],
        page_num_label="- 2 / 2 -",
    )
    doc.save(path)
    doc.close()
    return {
        "filename": filename,
        "scenario": "純向量文字（2 頁），測試標準欄位抽取與民國年轉西元年",
        "page_types": ["text", "text"],
        "expected": {
            "contract_no": "CTR-2026-001",
            "contract_name": "核心資訊系統年度維護服務合約書",
            "contract_type": "維護／服務合約",
            "party_a_name": "台灣星光科技有限公司",
            "party_a_tax_id": "12345678",
            "party_b_name": "大華數位顧問股份有限公司",
            "party_b_tax_id": "87654321",
            "sign_date": "2025-12-20",
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
            "auto_renewal_prefix": "是",
        },
    }


def _generate_case_2(out_dir: Path) -> dict:
    filename = "02_辦公室租賃契約書_全掃描圖片.pdf"
    path = out_dir / filename
    tmp = out_dir / "_tmp_case2.jpg"
    doc = pymupdf.open()
    _add_scanned_page(
        doc,
        "商辦空間租賃契約書",
        [
            "契約編號：LEASE-115-042",
            "",
            "立契約書人：",
            "出租人：宏泰不動產開發股份有限公司",
            "統一編號：23456789",
            "地址：台北市松山區敦化北路168號18樓",
            "",
            "承租人：台灣星光科技有限公司",
            "統一編號：12345678",
            "地址：台北市信義區松仁路100號12樓",
            "",
            "第一條 租賃標的",
            "出租人同意將座落於台北市信義區松仁路100號15樓之A室商辦空間（權狀面積約180坪，含平面停車位三個）出租予承租人作為一般辦公使用。",
            "",
            "第二條 租金與押金",
            "每月租金為新台幣參拾陸萬元整（未稅），承租人應於每月五日前匯入出租人指定帳戶。押金為兩個月租金，共計新台幣柒拾貳萬元整。",
        ],
        tmp_path=tmp,
        page_num_label="- 1 / 3 -",
        angle_deg=0.55,
        noise_std=3.2,
        bg_gray=248,
        seed=201,
    )
    _add_scanned_page(
        doc,
        None,
        [
            "第三條 租賃期間",
            "本契約租賃期間自中華民國一百一十五年四月一日起至中華民國一百一十七年三月三十一日止，共計二年。",
            "",
            "第四條 修繕與管理費用",
            "租賃標的之水電費、空調超時費、網路費及大樓公共管理費，均由承租人負擔。房屋結構性損壞非可歸責於承租人者，由出租人負責修繕。",
            "",
            "第五條 轉租與轉讓限制",
            "未經出租人事前書面同意，承租人不得將租賃標的之全部或一部轉租、出借或以其他方式交予第三人使用。",
            "",
            "第六條 續租與不自動續約",
            "租期屆滿不自動續約，如需續租應於期滿前六十日另行簽訂新約。",
            "",
            "第七條 返還義務",
            "租賃關係消滅時，承租人應將標的物回復原狀並清空遺留物品點交返還出租人；如未依限返還，應按日給付相當於租金一倍半之違約金。",
        ],
        tmp_path=tmp,
        page_num_label="- 2 / 3 -",
        angle_deg=-0.45,
        noise_std=3.5,
        bg_gray=247,
        seed=202,
    )
    _add_scanned_page(
        doc,
        None,
        [
            "第八條 管轄法院",
            "因本契約所生之一切爭議，雙方同意以臺灣臺北地方法院為第一審管轄法院。",
            "",
            "第九條 契約份數",
            "本契約正本一式二份，由出租人及承租人各執一份為憑，自簽署日起生效。",
            "",
            "",
            "立契約書人",
            "",
            "出租人：宏泰不動產開發股份有限公司",
            "代表人：張國華",
            "統一編號：23456789",
            "",
            "",
            "承租人：台灣星光科技有限公司",
            "代表人：陳志明",
            "統一編號：12345678",
            "",
            "",
            "簽約日期：中華民國115年3月18日",
        ],
        tmp_path=tmp,
        page_num_label="- 3 / 3 -",
        angle_deg=0.4,
        noise_std=3.8,
        bg_gray=246,
        seals=[
            ((1180, 1080), 82, "宏泰印信"),
            ((1180, 1520), 82, "星光印信"),
        ],
        seed=203,
    )
    doc.save(path)
    doc.close()
    return {
        "filename": filename,
        "scenario": "全掃描圖片（3 頁）含微傾斜、紙張雜訊、紅章、國字民國年與「不自動續約」",
        "page_types": ["ocr", "ocr", "ocr"],
        "expected": {
            "contract_no": "LEASE-115-042",
            "contract_name": "商辦空間租賃契約書",
            "contract_type": "租賃合約",
            "party_a_name": "宏泰不動產開發股份有限公司",
            "party_a_tax_id": "23456789",
            "party_b_name": "台灣星光科技有限公司",
            "party_b_tax_id": "12345678",
            "sign_date": "2026-03-18",
            "start_date": "2026-04-01",
            "end_date": "2028-03-31",
            "auto_renewal_prefix": "否",
        },
    }


def _generate_case_3(out_dir: Path) -> dict:
    filename = "03_雲端設備採購合約書_文字與掃描混合.pdf"
    path = out_dir / filename
    tmp = out_dir / "_tmp_case3.jpg"
    doc = pymupdf.open()
    _add_vector_page(
        doc,
        "企業雲端伺服器設備採購合約書",
        [
            "合約案號：PO-2026-309",
            "",
            "買方：台灣星光科技有限公司",
            "統一編號：12345678",
            "",
            "賣方：智聯硬體系統股份有限公司",
            "統一編號：54321098",
            "",
            "第一條 採購標的與數量",
            "賣方同意出售企業級機架式伺服器主機十台、全快閃儲存陣列二組及相關交換器配件予買方，詳細規格詳如附件一報價單。",
            "",
            "第二條 採購總價",
            "本合約採購總金額為新台幣捌佰陸拾萬元整（含稅及運送定位安裝費用），交貨驗收合格後四十五日內付款。",
            "",
            "第三條 保固期限",
            "賣方應提供自最終驗收合格日起三年之原廠硬體保固與到府更換服務。",
        ],
        page_num_label="- 1 / 3 -",
    )
    _add_blank_page(doc)
    _add_scanned_page(
        doc,
        None,
        [
            "第四條 履約期間與交貨期程",
            "本合約履約期間自2026/05/01起至2026/10/31止，賣方應於指定期間內分兩批完成設備交付與上架測試。",
            "",
            "第五條 遲延交貨罰則",
            "賣方如未依約定期限交貨，每逾一日應按該批未交貨金額千分之一計付逾期違約金，累計上限為本合約總金額之百分之十。",
            "",
            "第六條 驗收標準",
            "設備交付後十個工作日內由雙方會同執行壓力測試與硬體清點，測試通過並簽署驗收紀錄表後視為驗收完成。",
            "",
            "",
            "簽署欄",
            "買方：台灣星光科技有限公司",
            "賣方：智聯硬體系統股份有限公司",
            "",
            "簽約日期：2026年4月20日",
        ],
        tmp_path=tmp,
        page_num_label="- 3 / 3 -",
        angle_deg=-0.35,
        noise_std=2.5,
        bg_gray=250,
        seals=[((1220, 1280), 78, "智聯採購")],
        seed=303,
    )
    doc.save(path)
    doc.close()
    return {
        "filename": filename,
        "scenario": "混合型 PDF（第 1 頁向量文字、第 2 頁空白頁、第 3 頁掃描頁）且無自動續約條款",
        "page_types": ["text", "blank", "ocr"],
        "expected": {
            "contract_no": "PO-2026-309",
            "contract_name": "企業雲端伺服器設備採購合約書",
            "contract_type": "採購合約",
            "party_a_name": "台灣星光科技有限公司",
            "party_a_tax_id": "12345678",
            "party_b_name": "智聯硬體系統股份有限公司",
            "party_b_tax_id": "54321098",
            "sign_date": "2026-04-20",
            "start_date": "2026-05-01",
            "end_date": "2026-10-31",
            "auto_renewal_prefix": "",
        },
    }


def _generate_case_4(out_dir: Path) -> dict:
    filename = "04_機密資料保密協議書_NDA_掃描件.pdf"
    path = out_dir / filename
    tmp = out_dir / "_tmp_case4.jpg"
    doc = pymupdf.open()
    _add_scanned_page(
        doc,
        "雙向機密資訊保密協議書",
        [
            "文件編號：NDA-2026-017",
            "",
            "揭露方：台灣星光科技有限公司",
            "統一編號：12345678",
            "",
            "收受方：晨曦人工智慧股份有限公司",
            "統一編號：00451289",
            "",
            "第一條 機密資訊定義",
            "本協議所稱機密資訊，係指任一方因評估潛在技術合作或商業交易，以書面、電子或口頭方式揭露予他方之演算法模型、訓練資料、原始碼、商業計畫及客戶名單等非公開資訊。",
            "",
            "第二條 保密義務",
            "收受方應以不低於保護自身同等級機密資訊之注意義務妥善保管機密資訊，且除獲授權之內部人員外，不得揭露或提供予任何第三人。",
        ],
        tmp_path=tmp,
        page_num_label="- 1 / 2 -",
        angle_deg=0.6,
        noise_std=4.8,
        bg_gray=241,
        ink_darken=0.78,
        blur_radius=0.35,
        seed=401,
    )
    _add_scanned_page(
        doc,
        None,
        [
            "第三條 有效期間",
            "本協議有效期間自115.06.01起至118.05.31止，共計三年。",
            "",
            "第四條 自動展延",
            "期滿前六十日未以書面通知終止者，自動展延一年，其後亦同。",
            "",
            "第五條 資料銷毀與返還",
            "經揭露方書面要求或本協議終止時，收受方應於十五日內返還或徹底銷毀所有載有機密資訊之電子與紙本複本，並出具銷毀證明。",
            "",
            "第六條 損害賠償",
            "任何一方違反本協議義務致他方受有損害時，應負全部損害賠償責任，他方亦得請求法院核發禁制令以防止損害擴大。",
            "",
            "簽署日期：民國115年5月25日",
        ],
        tmp_path=tmp,
        page_num_label="- 2 / 2 -",
        angle_deg=-0.5,
        noise_std=5.0,
        bg_gray=240,
        ink_darken=0.78,
        blur_radius=0.35,
        seed=402,
    )
    doc.save(path)
    doc.close()
    return {
        "filename": filename,
        "scenario": "低對比影印掃描件（2 頁），測試 00 開頭統編（00451289）、揭露方/收受方與自動展延",
        "page_types": ["ocr", "ocr"],
        "expected": {
            "contract_no": "NDA-2026-017",
            "contract_name": "雙向機密資訊保密協議書",
            "contract_type": "保密協議(NDA)",
            "party_a_name": "台灣星光科技有限公司",
            "party_a_tax_id": "12345678",
            "party_b_name": "晨曦人工智慧股份有限公司",
            "party_b_tax_id": "00451289",
            "sign_date": "2026-05-25",
            "start_date": "2026-06-01",
            "end_date": "2029-05-31",
            "auto_renewal_prefix": "是",
        },
    }


def _generate_case_5(out_dir: Path) -> dict:
    filename = "05_ERP系統委外開發承攬合約_多頁掃描壓測.pdf"
    path = out_dir / filename
    tmp = out_dir / "_tmp_case5.jpg"
    doc = pymupdf.open()

    pages_content: list[tuple[str | None, list[str]]] = [
        (
            "新一代ERP系統委外開發承攬合約書",
            [
                "合約編號：OUT-2026-501",
                "",
                "委託人：台灣星光科技有限公司",
                "統一編號：12345678",
                "",
                "受託人：卓越軟體工程股份有限公司",
                "統一編號：67891234",
                "",
                "第一條 專案目標與範圍",
                "受託人承攬委託人之新一代企業資源規劃（ERP）系統建置專案，涵蓋財務會計、採購供應鏈、庫存管理、生產排程與人資薪資五大核心模組之需求訪談、系統分析、程式開發與資料移轉作業。",
                "",
                "第二條 履約期間",
                "本合約履約期間自2026-07-01起至2027-06-30止，各階段交付里程碑詳如專案時程表。",
                "",
                "第三條 專案報酬",
                "本專案承攬總價為新台幣壹仟肆佰捌拾萬元整（未稅），依需求確認、系統設計、功能驗收及正式上線四階段分別支付百分之二十、三十、三十與二十。",
            ],
        ),
        (
            None,
            [
                "第四條 專案管理與溝通機制",
                "雙方應各指派專案經理一名，負責專案進度協調、議題追蹤及文件簽核。受託人應於每週五前提交專案週報，並於雙週會議說明風險項目與因應對策。",
                "",
                "第五條 需求變更程序",
                "任一方提出之需求變更，均須填具變更申請單並評估對時程、成本與系統架構之影響，經雙方專案經理及權責主管書面核准後始得納入執行範圍。",
                "",
                "第六條 資訊安全與開發規範",
                "受託人開發之應用程式應符合OWASP Top 10安全標準，不得植入後門程式或未經核准之第三方開源元件。所有測試環境須使用去識別化之模擬資料。",
                "",
                "第七條 教育訓練與文件交付",
                "受託人應提供系統管理員與終端使用者共計四十小時之教育訓練課程，並交付完整系統架構圖、資料庫綱要說明、API介面規格書及操作手冊。",
            ],
        ),
        (
            None,
            [
                "第八條 測試與驗收程序",
                "受託人完成各階段開發並通過單元測試與整合測試後，得提交驗收通知。委託人應於收受通知後二十個工作日內完成使用者驗收測試（UAT）。",
                "",
                "第九條 缺失改善",
                "驗收測試期間如發現嚴重或主要缺失，受託人應於五個工作日內修正並重新提送測試；次要缺失得經委託人同意後列為限期改善事項，於上線後三十日內修復完畢。",
                "",
                "第十條 智慧財產權歸屬",
                "除受託人既有之通用開發框架與工具外，本專案專為委託人客製化開發之程式碼、設計文件與資料庫結構之著作財產權，於委託人付清對應階段價金後歸屬委託人所有。",
                "",
                "第十一條 保固與瑕疵擔保",
                "本系統自正式上線並完成最終驗收之日起提供一年免費保固服務，期間內因程式瑕疵導致之功能異常，受託人應無償排除。",
            ],
        ),
        (
            None,
            [
                "第十二條 損害賠償與責任上限",
                "因受託人可歸責事由致委託人受有損害時，受託人應負賠償責任；除故意、重大過失或違反保密義務外，受託人累計賠償責任上限為本合約總價金之百分之一百。",
                "",
                "第十三條 轉包限制",
                "受託人非經委託人事前書面同意，不得將本專案之核心開發工作轉包予第三人。經同意分包之工作，受託人仍應就分包商之履約行為負完全連帶責任。",
                "",
                "第十四條 不可抗力",
                "遇有天災、戰爭、重大傳染病或政府法令變更等不可抗力事件致無法如期履約者，受影響方應於事件發生後七日內書面通知他方，雙方得協議展延工期。",
                "",
                "第十五條 自動續約條款",
                "本專案驗收結案後即終止，不自動續約。",
            ],
        ),
        (
            None,
            [
                "第十六條 合約終止與交接",
                "一方重大違約經他方書面催告後十五日內仍未改善者，他方得終止本合約。合約終止後，受託人應於十日內交付已完成之原始碼及技術文件。",
                "",
                "第十七條 準據法與爭議解決",
                "本合約以中華民國法律為準據法。若生爭議，雙方應先本誠信原則協商，協商不成時，同意以臺灣臺北地方法院為第一審管轄法院。",
                "",
                "第十八條 完整合意",
                "本合約及其附件構成雙方就本專案之完整合意，取代先前所有口頭或書面之討論與協議。本合約之任何增修均應以書面為之並經雙方代表簽署。",
                "",
                "",
                "立合約書人簽章",
                "委託人：台灣星光科技有限公司（代表人：陳志明）",
                "受託人：卓越軟體工程股份有限公司（代表人：黃建宏）",
                "",
                "簽約日期：民國115年6月18日",
            ],
        ),
    ]

    for idx, (title, lines) in enumerate(pages_content, start=1):
        seals = [((1200, 1520), 78, "卓越軟體")] if idx == 5 else ()
        _add_scanned_page(
            doc,
            title,
            lines,
            tmp_path=tmp,
            page_num_label=f"- {idx} / {len(pages_content)} -",
            angle_deg=0.3 * math.sin(idx),
            noise_std=2.8,
            bg_gray=249,
            seals=seals,
            seed=500 + idx,
        )

    doc.save(path)
    doc.close()
    return {
        "filename": filename,
        "scenario": "5 頁全掃描合約，專用於測試 GPU vs CPU 本地 OCR 速度差異",
        "page_types": ["ocr"] * 5,
        "expected": {
            "contract_no": "OUT-2026-501",
            "contract_name": "新一代ERP系統委外開發承攬合約書",
            "contract_type": "委外／承攬合約",
            "party_a_name": "台灣星光科技有限公司",
            "party_a_tax_id": "12345678",
            "party_b_name": "卓越軟體工程股份有限公司",
            "party_b_tax_id": "67891234",
            "sign_date": "2026-06-18",
            "start_date": "2026-07-01",
            "end_date": "2027-06-30",
            "auto_renewal_prefix": "否",
        },
    }


def _generate_case_6(out_dir: Path) -> dict:
    filename = "06_系統維護合約修訂版_重複編號測試.pdf"
    path = out_dir / filename
    doc = pymupdf.open()
    _add_vector_page(
        doc,
        "核心資訊系統年度維護服務合約書（修訂版）",
        [
            "合約編號：CTR-2026-001",
            "",
            "立合約書人：台灣星光科技有限公司（以下簡稱甲方）與大華數位顧問股份有限公司（以下簡稱乙方），就原核心系統維護合約修訂並延長服務期間，特訂定本合約。",
            "",
            "甲方統一編號：12345678",
            "乙方統一編號：87654321",
            "",
            "第一條 修訂說明",
            "本合約為原編號 CTR-2026-001 合約之修訂版本，新增雲端異地備援演練項目，並將服務期間延長為兩年。",
            "",
            "第二條 合約期間",
            "本合約期間自民國115年1月1日起至民國116年12月31日止。",
        ],
        page_num_label="- 1 / 2 -",
    )
    _add_vector_page(
        doc,
        None,
        [
            "第三條 自動續約條款",
            "期滿前三十日未書面通知不續約者，自動續約一年。",
            "",
            "第四條 其他條款",
            "除本修訂版另有明文變更者外，原合約其餘條款繼續有效。",
            "",
            "簽約日期：民國115年1月5日",
        ],
        page_num_label="- 2 / 2 -",
    )
    doc.save(path)
    doc.close()
    return {
        "filename": filename,
        "scenario": "故意與案例 1 共用編號 CTR-2026-001，測試寫入 Excel 前的重複偵測與並排覆蓋視窗；同時採內嵌句型甲乙方寫法",
        "page_types": ["text", "text"],
        "expected": {
            "contract_no": "CTR-2026-001",
            "contract_name": "核心資訊系統年度維護服務合約書（修訂版）",
            "contract_type": "維護／服務合約",
            "party_a_name": "台灣星光科技有限公司",
            "party_a_tax_id": "12345678",
            "party_b_name": "大華數位顧問股份有限公司",
            "party_b_tax_id": "87654321",
            "sign_date": "2026-01-05",
            "start_date": "2026-01-01",
            "end_date": "2027-12-31",
            "auto_renewal_prefix": "是",
        },
    }


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    cases = [
        _generate_case_1(OUTPUT_DIR),
        _generate_case_2(OUTPUT_DIR),
        _generate_case_3(OUTPUT_DIR),
        _generate_case_4(OUTPUT_DIR),
        _generate_case_5(OUTPUT_DIR),
        _generate_case_6(OUTPUT_DIR),
    ]
    gt_path = OUTPUT_DIR / "expected_cases.json"
    gt_path.write_text(json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已產生 {len(cases)} 份測試合約至：{OUTPUT_DIR}")
    for c in cases:
        print(f"  - {c['filename']} ({len(c['page_types'])} 頁)")
    print(f"已輸出預期結果：{gt_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
