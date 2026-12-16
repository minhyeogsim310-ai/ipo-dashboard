# -*- coding: utf-8 -*-
"""
KIND 상장심사 + DART 수요예측 현황 스크래퍼
"""
import re
import json
import ssl
import time
import warnings
import requests
import urllib3
from requests.adapters import HTTPAdapter
from bs4 import BeautifulSoup
from datetime import datetime, timedelta
from pathlib import Path

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# 38.co.kr 등 구형 TLS 서버 대응용 어댑터
class _LegacyTLSAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.set_ciphers("DEFAULT@SECLEVEL=1")
        ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0)
        kwargs["ssl_context"] = ctx
        super().init_poolmanager(*args, **kwargs)

_S38_SESSION = requests.Session()
_S38_SESSION.mount("https://", _LegacyTLSAdapter())

DART_API_KEY = "6c480b257b73754981983d3a08b708256145b021"
DART_BASE    = "https://opendart.fss.or.kr/api"

BASE     = "https://kind.krx.co.kr"
LIST_URL = BASE + "/listinvstg/listinvstgcom.do"
MAIN_URL = LIST_URL + "?method=searchListInvstgCorpMain"

S38_BASE    = "https://www.38.co.kr/html/fund/index.htm"
S38_RESULT  = S38_BASE + "?o=r1"   # 수요예측결과
S38_SCHED   = S38_BASE + "?o=r"    # 수요예측일정

ROOT      = Path(__file__).parent
DATA_FILE = ROOT / "data" / "listings.json"
BB_FILE   = ROOT / "data" / "bookbuilds.json"
S38_FILE  = ROOT / "data" / "bookbuilds38.json"
HTML_FILE = ROOT / "index.html"

MARKET_MAP = {
    "icn_t_ko.gif": "코스닥",
    "icn_t_st.gif": "코스피",
    "icn_t_kn.gif": "코넥스",
}

STATUS_CATEGORY = {
    "청구서 접수": "진행중",
    "심사 진행":   "진행중",
    "서류 심사":   "진행중",
    "현장 심사":   "진행중",
    "심사위원회":  "진행중",
    "심사 완료":   "승인",
    "심사 승인":   "승인",
    "승인 완료":   "승인",
    "상장 승인":   "승인",
    "심사 철회":   "철회",
    "청구 취하":   "철회",
    "심사 취하":   "철회",
    "상장 취소":   "철회",
    "취하":        "철회",
    "취소":        "철회",
    "철회":        "철회",
    "미승인":      "미승인",
}


def get_category(status_text):
    s = " ".join(status_text.split())
    for key, cat in STATUS_CATEGORY.items():
        if key in s:
            return cat
    return "기타"


# ── 스크래핑 ────────────────────────────────────────────

session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": MAIN_URL,
    "Content-Type": "application/x-www-form-urlencoded",
})


def fetch_page(from_date, to_date, page=1, page_size=200):
    params = [
        ("method", "searchListInvstgCorpSub"),
        ("forward", "listinvstgcom_sub"),
        ("currentPageSize", str(page_size)),
        ("pageIndex", str(page)),
        ("orderMode", "0"), ("orderStat", "D"),
        ("bizProcNo", ""), ("listClssCd", ""), ("comAbbrv", ""),
        ("listTypeArrStr", ""), ("invstgRsltArrStr", ""),
        ("seq", "0"), ("searchMode", ""), ("searchCodeType", ""),
        ("searchCorpName", ""), ("isurCd", ""), ("repIsuSrtCd", ""),
        ("marketType", "1"), ("marketType", "2"), ("searchCorpNameTmp", ""),
        ("listTypeArr", "01"), ("listTypeArr", "02"),
        ("listTypeArr", "03|04|05"), ("listTypeArr", "06"), ("listTypeArr", "07"),
        ("invstgRsltArr", "01"), ("invstgRsltArr", "02"), ("invstgRsltArr", "03"),
        ("invstgRsltArr", "04"), ("invstgRsltArr", "05"), ("invstgRsltArr", "08"),
        ("invstgRsltArr", "07"), ("invstgRsltArr", "06"),
        ("fromDate", from_date), ("toDate", to_date),
    ]
    r = session.post(LIST_URL, data=params, timeout=30)
    return r.content


def parse_rows(content):
    soup = BeautifulSoup(content, "html.parser", from_encoding="euc-kr")
    tbody = soup.find("tbody")
    if not tbody:
        return []

    rows = []
    for tr in tbody.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 5:
            continue

        first_td = tds[0]
        img = first_td.find("img")
        market = "코스닥"
        if img:
            src = img.get("src", "")
            for fname, mkt in MARKET_MAP.items():
                if fname in src:
                    market = mkt
                    break

        company     = first_td.get("title", "").strip() or first_td.get_text(strip=True)
        apply_date  = tds[2].get_text(strip=True)
        result_date = tds[3].get_text(strip=True)
        status_raw  = tds[4].get_text(strip=True)
        underwriter = tds[5].get_text(strip=True) if len(tds) > 5 else ""
        underwriter = re.sub(r'주식회사|㈜|\(주\)', '', underwriter).strip()

        rows.append({
            "회사명":      company,
            "시장":        market,
            "청구일":      apply_date,
            "결과확정일":  result_date,
            "심사결과":    status_raw,
            "분류":        get_category(status_raw),
            "상장주선인":  underwriter,
        })
    return rows


def scrape(year=None):
    y = year or datetime.now().year
    from_date = f"{y}0101"
    to_date   = datetime.now().strftime("%Y%m%d")

    print(f"KIND 세션 수립 ({from_date} ~ {to_date})")
    session.get(MAIN_URL, timeout=30)

    all_rows, page = [], 1
    while True:
        print(f"  페이지 {page} 수집 중...")
        content = fetch_page(from_date, to_date, page=page)
        rows    = parse_rows(content)
        if not rows:
            break
        all_rows.extend(rows)
        if len(rows) < 200:
            break
        page += 1
        time.sleep(0.5)

    print(f"총 {len(all_rows)}건 수집")
    return all_rows


# ── 변경 감지 ────────────────────────────────────────────

def load_previous():
    if DATA_FILE.exists():
        return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    return []


def save_current(rows):
    DATA_FILE.parent.mkdir(exist_ok=True)
    DATA_FILE.write_text(
        json.dumps(rows, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def detect_changes(old, new):
    """변경사항 감지 — 새 종목 추가 or 심사결과 변경"""
    old_map = {r["회사명"]: r for r in old}
    new_map = {r["회사명"]: r for r in new}

    added   = [r for name, r in new_map.items() if name not in old_map]
    removed = [r for name, r in old_map.items() if name not in new_map]
    changed = [
        {"before": old_map[name], "after": r}
        for name, r in new_map.items()
        if name in old_map and old_map[name]["심사결과"] != r["심사결과"]
    ]
    return added, removed, changed


# ── HTML 생성 ────────────────────────────────────────────

def build_html(rows, bb_tbody="", bb_total=0):
    today_str = datetime.now().strftime("%Y.%m.%d")
    now_str   = datetime.now().strftime("%Y-%m-%d %H:%M")
    year      = datetime.now().year

    total      = len(rows)
    approved   = sum(1 for r in rows if r["분류"] == "승인")
    in_prog    = sum(1 for r in rows if r["분류"] == "진행중")
    withdrawn  = sum(1 for r in rows if r["분류"] == "철회")

    pct_ok  = round(approved  / total * 100, 1) if total else 0
    pct_pr  = round(in_prog   / total * 100, 1) if total else 0
    pct_out = round(withdrawn / total * 100, 1) if total else 0

    CAT_CSS = {
        "승인":  ("row-ok",   "sts-ok",   "심사 승인"),
        "진행중":("row-prog", "sts-prog", "청구서 접수"),
        "철회":  ("row-out",  "sts-out",  "심사 철회"),
    }

    rows = sorted(rows, key=lambda r: r["청구일"], reverse=True)

    tbody_html = ""
    for i, r in enumerate(rows, 1):
        cat = r["분류"]
        row_cls, sts_cls, sts_label = CAT_CSS.get(cat, ("", "sts-other", r["심사결과"]))
        # 원문이 "상장 승인"이면 그대로 표기
        if r["심사결과"] in ("상장 승인", "심사 승인"):
            sts_label = r["심사결과"]
        elif r["심사결과"] in ("심사 철회",):
            sts_label = "심사 철회"

        mkt_cls = "mkt-kosdaq" if r["시장"] == "코스닥" else "mkt-kospi" if r["시장"] == "코스피" else "mkt-konex"
        rd = r["결과확정일"] if r["결과확정일"] else "—"
        rd_cls = "" if r["결과확정일"] else " empty"

        tbody_html += f"""    <tr class="{row_cls}" data-cat="{cat}" data-mkt="{r['시장']}">
      <td class="td-no">{i}</td>
      <td class="td-name">{r['회사명']}</td>
      <td><span class="mkt {mkt_cls}">{r['시장']}</span></td>
      <td class="td-date">{r['청구일']}</td>
      <td class="td-date{rd_cls}">{rd}</td>
      <td><span class="sts {sts_cls}">{sts_label}</span></td>
      <td class="td-uw">{r['상장주선인']}</td>
    </tr>\n"""

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{year} IPO 대시보드</title>
<style>
*,*::before,*::after{{box-sizing:border-box;margin:0;padding:0}}
:root{{
  --bg:#0C1220;--surface:#111B2D;--border:#1D2E45;--border2:#243650;
  --tx1:#E8EFF6;--tx2:#8AAAC4;--tx3:#4D6880;
  --green:#10B981;--green-dim:#0A2A1E;--green-mid:#0F4030;
  --blue:#3B82F6;--blue-dim:#0A1628;--blue-mid:#0D2248;
  --red:#EF4444;--red-dim:#1F0B0B;--red-mid:#3D1212;
  --amber:#F59E0B;--amber-dim:#1C1200;--amber-mid:#3D2800;
  --purple:#A78BFA;--purple-dim:#1A0F3A;--purple-mid:#2D1A6E;
  --font:'Apple SD Gothic Neo','Malgun Gothic','Noto Sans KR',system-ui,sans-serif;
}}
html{{font-size:14px}}
body{{font-family:var(--font);background:var(--bg);color:var(--tx1);min-height:100vh}}
/* 헤더 */
.hd{{display:flex;align-items:flex-end;justify-content:space-between;padding:22px 32px 18px;border-bottom:1px solid var(--border)}}
.hd-eyebrow{{font-size:10px;letter-spacing:.12em;text-transform:uppercase;color:var(--tx3);margin-bottom:5px}}
.hd-title{{font-size:22px;font-weight:700;letter-spacing:-.01em}}
.hd-title em{{font-style:normal;color:var(--blue)}}
.hd-right{{text-align:right}}
.hd-right-label{{font-size:10px;letter-spacing:.1em;color:var(--tx3);margin-bottom:3px}}
.hd-right-val{{font-size:13px;color:var(--tx2);font-variant-numeric:tabular-nums}}
/* KPI */
.kpi-bar{{display:grid;grid-template-columns:repeat(4,1fr);border-bottom:1px solid var(--border)}}
.kpi{{padding:20px 28px 18px;border-right:1px solid var(--border);display:flex;flex-direction:column;gap:6px}}
.kpi:last-child{{border-right:none}}
.kpi-label{{font-size:10px;letter-spacing:.1em;text-transform:uppercase;color:var(--tx3)}}
.kpi-num{{font-size:40px;font-weight:700;line-height:1;font-variant-numeric:tabular-nums;letter-spacing:-.02em}}
.kpi-unit{{font-size:16px;font-weight:400;margin-left:2px}}
.kpi-sub{{font-size:11px;color:var(--tx3);font-variant-numeric:tabular-nums}}
.kpi-track{{height:2px;background:var(--border);border-radius:1px;margin-top:4px;overflow:hidden}}
.kpi-fill{{height:100%;border-radius:1px}}
.kpi-total .kpi-num{{color:var(--tx1)}}.kpi-total .kpi-fill{{background:var(--border2)}}
.kpi-ok .kpi-num{{color:var(--green)}}.kpi-ok .kpi-fill{{background:var(--green)}}
.kpi-prog .kpi-num{{color:var(--blue)}}.kpi-prog .kpi-fill{{background:var(--blue)}}
.kpi-out .kpi-num{{color:var(--red)}}.kpi-out .kpi-fill{{background:var(--red)}}
/* 탭 */
.tabs{{display:flex;gap:0;border-bottom:1px solid var(--border);padding:0 32px}}
.tab-btn{{padding:12px 20px;font-size:13px;font-weight:600;color:var(--tx3);cursor:pointer;border:none;background:none;border-bottom:2px solid transparent;margin-bottom:-1px;font-family:var(--font);transition:color .15s}}
.tab-btn.active{{color:var(--blue);border-bottom-color:var(--blue)}}
.tab-btn:hover{{color:var(--tx1)}}
.tab-panel{{display:none}}.tab-panel.active{{display:block}}
/* 툴바 */
.toolbar{{display:flex;align-items:center;gap:10px;padding:10px 32px;border-bottom:1px solid var(--border)}}
.toolbar label{{font-size:10px;letter-spacing:.1em;text-transform:uppercase;color:var(--tx3);flex-shrink:0}}
.toolbar input,.toolbar select{{background:var(--surface);border:1px solid var(--border2);color:var(--tx1);padding:6px 12px;border-radius:3px;font-size:12px;font-family:var(--font);outline:none}}
.toolbar input{{width:200px}}.toolbar input::placeholder{{color:var(--tx3)}}
.toolbar select{{cursor:pointer}}
.toolbar input:focus,.toolbar select:focus{{border-color:var(--blue)}}
.toolbar-count{{margin-left:auto;font-size:11px;color:var(--tx3);font-variant-numeric:tabular-nums;flex-shrink:0}}
.toolbar-count strong{{color:var(--blue);font-weight:600}}
/* 테이블 공통 */
.tbl-wrap{{overflow-x:auto}}
table{{width:100%;border-collapse:collapse;font-size:12.5px}}
thead th{{padding:10px 14px;text-align:left;font-size:10px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:var(--tx3);background:var(--bg);border-bottom:1px solid var(--border);white-space:nowrap}}
.th-c{{text-align:center}}
tbody tr{{border-bottom:1px solid var(--border);transition:background .1s}}
tbody tr:hover{{background:var(--surface)}}
tbody td{{padding:9px 14px;color:var(--tx2);vertical-align:middle}}
tbody tr td:first-child{{padding-left:4px;position:relative}}
/* 상장심사 행 색상 */
tbody tr.row-ok td:first-child::before,tbody tr.row-prog td:first-child::before,tbody tr.row-out td:first-child::before{{content:'';position:absolute;left:0;top:0;bottom:0;width:2px}}
tbody tr.row-ok td:first-child::before{{background:var(--green)}}
tbody tr.row-prog td:first-child::before{{background:var(--blue)}}
tbody tr.row-out td:first-child::before{{background:var(--red)}}
/* 셀 */
.td-no{{text-align:center;color:var(--tx3);font-size:11px;font-variant-numeric:tabular-nums;width:44px}}
.td-name{{font-weight:600;color:var(--tx1);white-space:nowrap}}
.td-date{{font-variant-numeric:tabular-nums;white-space:nowrap;font-size:12px}}
.td-date.empty{{color:var(--tx3)}}
.td-uw{{color:var(--tx3);font-size:11.5px}}
.td-price{{font-variant-numeric:tabular-nums;font-size:12px;white-space:nowrap}}
.td-amt{{font-variant-numeric:tabular-nums;font-size:12px;white-space:nowrap}}
/* 시장 뱃지 */
.mkt{{display:inline-flex;align-items:center;padding:1px 7px;border-radius:2px;font-size:10px;font-weight:700;letter-spacing:.04em;white-space:nowrap}}
.mkt-kosdaq{{background:#0E2040;color:#5BA4F5}}.mkt-kospi{{background:#0A2018;color:#34D399}}.mkt-konex{{background:#1A100A;color:#F59E0B}}
/* 상장심사 상태 */
.sts{{display:inline-flex;align-items:center;gap:5px;padding:3px 10px;border-radius:12px;font-size:11px;font-weight:600;white-space:nowrap}}
.sts::before{{content:'';width:5px;height:5px;border-radius:50%;flex-shrink:0}}
.sts-ok{{background:var(--green-dim);color:var(--green);border:1px solid var(--green-mid)}}.sts-ok::before{{background:var(--green)}}
.sts-prog{{background:var(--blue-dim);color:var(--blue);border:1px solid var(--blue-mid)}}.sts-prog::before{{background:var(--blue)}}
.sts-out{{background:var(--red-dim);color:var(--red);border:1px solid var(--red-mid)}}.sts-out::before{{background:var(--red)}}
/* 수요예측 결과 뱃지 */
.s38-sts{{display:inline-flex;align-items:center;gap:5px;padding:3px 10px;border-radius:12px;font-size:11px;font-weight:600;white-space:nowrap}}
.s38-sts::before{{content:'';width:5px;height:5px;border-radius:50%;flex-shrink:0}}
.s38-top{{background:var(--green-dim);color:var(--green);border:1px solid var(--green-mid)}}.s38-top::before{{background:var(--green)}}
.s38-mid{{background:var(--amber-dim);color:var(--amber);border:1px solid var(--amber-mid)}}.s38-mid::before{{background:var(--amber)}}
.s38-semi{{background:#1A1200;color:#FBBF24;border:1px solid #3D2800}}.s38-semi::before{{background:#FBBF24}}
.s38-chal{{background:var(--red-dim);color:var(--red);border:1px solid var(--red-mid)}}.s38-chal::before{{background:var(--red)}}
.s38-out{{background:#1A0A0A;color:#F87171;border:1px solid #4D1515}}.s38-out::before{{background:#F87171}}
.s38-plan{{background:var(--purple-dim);color:var(--purple);border:1px solid var(--purple-mid)}}.s38-plan::before{{background:var(--purple)}}
.s38-prog{{background:var(--blue-dim);color:var(--blue);border:1px solid var(--blue-mid)}}.s38-prog::before{{background:var(--blue)}}
.td-comp{{font-variant-numeric:tabular-nums;font-size:12px;white-space:nowrap}}
.td-conf{{font-size:12px;white-space:nowrap}}
.td-remark{{white-space:nowrap}}
.td-result{{white-space:nowrap}}
.td-pay{{font-size:12px;white-space:nowrap;color:var(--tx2)}}
.td-list{{font-size:12px;white-space:nowrap;font-weight:600}}
.lock-icon{{font-size:14px;opacity:.4}}
/* 비고 뱃지 */
.s38-badge{{display:inline-flex;padding:2px 8px;border-radius:4px;font-size:10px;font-weight:700;letter-spacing:.02em;white-space:nowrap}}
.s38-chal-badge{{background:#3D1212;color:#FCA5A5}}
.s38-semi-badge{{background:#3D2800;color:#FCD34D}}
.no-result{{text-align:center;padding:48px;color:var(--tx3);font-size:13px;display:none}}
.ft{{padding:10px 32px;font-size:10px;color:var(--tx3);letter-spacing:.04em;border-top:1px solid var(--border)}}
</style>
</head>
<body>
<div class="hd">
  <div>
    <div class="hd-eyebrow">KRX KIND · DART OPEN API</div>
    <h1 class="hd-title">{year} <em>IPO</em> 대시보드</h1>
  </div>
  <div class="hd-right">
    <div class="hd-right-label">기준일</div>
    <div class="hd-right-val">{today_str}</div>
  </div>
</div>
<div class="kpi-bar">
  <div class="kpi kpi-total">
    <div class="kpi-label">예비심사 청구건수</div>
    <div class="kpi-num">{total}<span class="kpi-unit">건</span></div>
    <div class="kpi-sub">{year}년 1월 ~ 현재</div>
    <div class="kpi-track"><div class="kpi-fill" style="width:100%"></div></div>
  </div>
  <div class="kpi kpi-ok">
    <div class="kpi-label">심사 승인</div>
    <div class="kpi-num">{approved}<span class="kpi-unit">건</span></div>
    <div class="kpi-sub">전체의 {pct_ok}%</div>
    <div class="kpi-track"><div class="kpi-fill" style="width:{pct_ok}%"></div></div>
  </div>
  <div class="kpi kpi-prog">
    <div class="kpi-label">심사 진행중</div>
    <div class="kpi-num">{in_prog}<span class="kpi-unit">건</span></div>
    <div class="kpi-sub">전체의 {pct_pr}%</div>
    <div class="kpi-track"><div class="kpi-fill" style="width:{pct_pr}%"></div></div>
  </div>
  <div class="kpi kpi-out">
    <div class="kpi-label">심사 철회</div>
    <div class="kpi-num">{withdrawn}<span class="kpi-unit">건</span></div>
    <div class="kpi-sub">전체의 {pct_out}%</div>
    <div class="kpi-track"><div class="kpi-fill" style="width:{pct_out}%"></div></div>
  </div>
</div>
<div class="tabs">
  <button class="tab-btn active" onclick="switchTab('listing',this)">상장심사 현황 <span style="color:var(--tx3);font-weight:400;font-size:11px">({total})</span></button>
  <button class="tab-btn" onclick="switchTab('bookbuild',this)">수요예측 현황 <span style="color:var(--tx3);font-weight:400;font-size:11px">({bb_total})</span></button>
</div>

<!-- 탭1: 상장심사 -->
<div id="tab-listing" class="tab-panel active">
<div class="toolbar">
  <label>검색</label>
  <input type="text" id="q" placeholder="회사명, 상장주선인...">
  <select id="mkt-f">
    <option value="">전체 시장</option>
    <option value="코스닥">코스닥</option>
    <option value="코스피">코스피</option>
  </select>
  <select id="sts-f">
    <option value="">전체 결과</option>
    <option value="승인">심사 승인</option>
    <option value="진행중">심사 진행중</option>
    <option value="철회">심사 철회</option>
  </select>
  <span class="toolbar-count">표시 <strong id="cnt">{total}</strong> / {total}건</span>
</div>
<div class="tbl-wrap">
  <table>
    <thead>
      <tr>
        <th class="th-c">No</th><th>회사명</th><th>시장</th>
        <th>청구일</th><th>결과확정일</th><th>심사결과</th><th>상장주선인</th>
      </tr>
    </thead>
    <tbody id="tbody">
{tbody_html}    </tbody>
  </table>
  <div class="no-result" id="no-result">검색 결과가 없습니다.</div>
</div>
</div>

<!-- 탭2: 수요예측 -->
<div id="tab-bookbuild" class="tab-panel">
<div class="toolbar">
  <label>검색</label>
  <input type="text" id="bbq" placeholder="회사명, 주선인...">
  <select id="bb-sts-f">
    <option value="">전체 결과</option>
    <option value="예정">예정</option>
    <option value="상단">상단</option>
    <option value="밴드내">밴드내</option>
    <option value="Semi-Challenging">Semi-Challenging</option>
    <option value="Challenging">Challenging</option>
    <option value="철회">철회</option>
  </select>
  <span class="toolbar-count">표시 <strong id="bb-cnt">{bb_total}</strong> / {bb_total}건</span>
</div>
<div class="tbl-wrap">
  <table>
    <thead>
      <tr>
        <th class="th-c">No</th>
        <th>수요예측일정</th>
        <th>종목명</th>
        <th>희망공모가 (원)</th>
        <th>공모금액 (억원)</th>
        <th>납입일</th>
        <th>상장예정일</th>
        <th>상장주선인</th>
        <th>비고</th>
        <th>결과</th>
      </tr>
    </thead>
    <tbody id="bb-tbody">
{bb_tbody}    </tbody>
  </table>
  <div class="no-result" id="bb-no-result">검색 결과가 없습니다.</div>
</div>
</div>

<div class="ft">출처: 한국거래소 KIND · 금융감독원 DART &nbsp;·&nbsp; 수집일시: {now_str} (KST)</div>
<script>
function switchTab(id,btn){{
  document.querySelectorAll('.tab-panel').forEach(p=>p.classList.remove('active'));
  document.querySelectorAll('.tab-btn').forEach(b=>b.classList.remove('active'));
  document.getElementById('tab-'+id).classList.add('active');
  btn.classList.add('active');
}}
// 상장심사 필터
const rows=Array.from(document.querySelectorAll('#tbody tr'));
const cntEl=document.getElementById('cnt');
const noRes=document.getElementById('no-result');
function filter(){{
  const q=document.getElementById('q').value.toLowerCase();
  const mkt=document.getElementById('mkt-f').value;
  const sts=document.getElementById('sts-f').value;
  let n=0;
  rows.forEach(tr=>{{
    const ok=(!q||tr.querySelector('.td-name').textContent.toLowerCase().includes(q)||tr.querySelector('.td-uw').textContent.toLowerCase().includes(q))&&(!mkt||tr.dataset.mkt===mkt)&&(!sts||tr.dataset.cat===sts);
    tr.style.display=ok?'':'none';
    if(ok)n++;
  }});
  cntEl.textContent=n;
  noRes.style.display=n===0?'block':'none';
}}
document.getElementById('q').addEventListener('input',filter);
document.getElementById('mkt-f').addEventListener('change',filter);
document.getElementById('sts-f').addEventListener('change',filter);
// 수요예측 필터
const bbRows=Array.from(document.querySelectorAll('#bb-tbody tr'));
const bbCntEl=document.getElementById('bb-cnt');
const bbNoRes=document.getElementById('bb-no-result');
function bbFilter(){{
  const q=(document.getElementById('bbq').value||'').toLowerCase().trim();
  const sts=document.getElementById('bb-sts-f').value;
  let n=0;
  bbRows.forEach(tr=>{{
    const nm=tr.querySelector('.td-name');
    const uw=tr.querySelector('.td-uw');
    const nameOk=!q||(nm&&nm.textContent.toLowerCase().includes(q))||(uw&&uw.textContent.toLowerCase().includes(q));
    const grade=tr.dataset.grade||'';
    const stsOk=!sts||grade===sts;
    const ok=nameOk&&stsOk;
    tr.style.display=ok?'':'none';
    if(ok)n++;
  }});
  bbCntEl.textContent=n;
  bbNoRes.style.display=n===0?'block':'none';
}}
document.getElementById('bbq').addEventListener('input',bbFilter);
document.getElementById('bb-sts-f').addEventListener('change',bbFilter);
</script>
</body>
</html>"""


# ── 수요예측 (38커뮤니케이션) ────────────────────────────────

S38_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://www.38.co.kr/",
}

def _s38_get(url, page=1):
    """38커뮤니케이션 페이지 GET → BeautifulSoup"""
    full_url = f"{url}&page={page}" if "?" in url else f"{url}?page={page}"
    r = _S38_SESSION.get(full_url, headers=S38_HEADERS, timeout=20)
    r.encoding = "euc-kr"
    return BeautifulSoup(r.text, "html.parser")


def _s38_find_data_table(soup, header_keywords):
    """헤더(th)에 keywords가 모두 포함된 테이블 반환 (직접 자식 th만 체크)"""
    for tbl in soup.find_all("table"):
        # 직접 자식 tr > th만 수집 (중첩 테이블 내부 th 무시)
        direct_ths = []
        for tr in tbl.find_all("tr", recursive=False):
            direct_ths += [th.get_text(strip=True) for th in tr.find_all("th", recursive=False)]
        for tbody in tbl.find_all(["tbody", "thead"], recursive=False):
            for tr in tbody.find_all("tr", recursive=False):
                direct_ths += [th.get_text(strip=True) for th in tr.find_all("th", recursive=False)]
        if direct_ths and all(any(kw in t for t in direct_ths) for kw in header_keywords):
            return tbl
    return None


def _s38_parse_sched(soup):
    """수요예측일정 테이블 파싱 → {종목명: {수요예측시작, 수요예측종료}}"""
    result = {}
    tbl = _s38_find_data_table(soup, ["종목명", "수요예측일"])
    if tbl is None:
        return result
    for tr in tbl.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 3:
            continue
        name   = tds[0].get_text(strip=True)
        period = tds[1].get_text(strip=True)   # "2027.01.15~01.21"
        if not name or "종목명" in name or not period or "~" not in period:
            continue
        parts = period.split("~")
        if len(parts) != 2:
            continue
        start_raw = parts[0].strip()
        end_raw   = parts[1].strip()
        year = start_raw.split(".")[0] if "." in start_raw else ""
        start_d = start_raw.replace(".", "")
        end_d   = (year + end_raw.replace(".", "")) if len(end_raw) <= 5 else end_raw.replace(".", "")
        result[name] = {"수요예측시작": start_d, "수요예측종료": end_d}
    return result


def _s38_parse_result(soup):
    """수요예측결과 테이블 파싱 → list of dict (링크번호 포함)"""
    rows_out = []
    tbl = _s38_find_data_table(soup, ["기업명", "예측일", "공모희망가"])
    if tbl is None:
        return rows_out
    for tr in tbl.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 7:
            continue
        name   = tds[0].get_text(strip=True)
        dt     = tds[1].get_text(strip=True)
        band   = tds[2].get_text(strip=True)
        fix    = tds[3].get_text(strip=True)
        amt    = tds[4].get_text(strip=True)
        comp   = tds[5].get_text(strip=True)
        conf   = tds[6].get_text(strip=True)
        uw     = tds[7].get_text(strip=True) if len(tds) > 7 else ""
        if not name or "기업명" in name or not band or "공모희망가" in band:
            continue
        # 링크 번호 추출
        a = tds[0].find("a") or tr.find("a")
        no = ""
        if a and a.get("href"):
            import re as _re
            m = _re.search(r"no=(\d+)", a["href"])
            if m:
                no = m.group(1)
        rows_out.append({
            "no":       no,
            "종목명":   name,
            "예측일":   dt,
            "희망공모가": band,
            "확정공모가": fix,
            "공모금액":  amt,
            "기관경쟁률": comp,
            "의무보유확약": conf,
            "주간사":   uw,
        })
    return rows_out


def _s38_detail(no):
    """종목 상세 페이지에서 납입일, 상장일 파싱"""
    if not no:
        return "", ""
    try:
        url = f"https://www.38.co.kr/html/fund/index.htm?o=v&no={no}"
        soup = _s38_get(url)
        납입일 = ""
        상장일 = ""
        for tr in soup.find_all("tr"):
            tds = tr.find_all("td")
            for i, td in enumerate(tds):
                t = td.get_text(strip=True)
                if t == "납입일" and i + 1 < len(tds):
                    납입일 = tds[i + 1].get_text(strip=True)
                elif t in ("상장일", "신규상장일") and i + 1 < len(tds):
                    상장일 = tds[i + 1].get_text(strip=True)
        return 납입일, 상장일
    except Exception:
        return "", ""


def _classify(band, fix):
    """
    희망밴드 / 확정가 → 결과 분류
    - 상단:            fix >= band_hi
    - 밴드내:          band_lo < fix < band_hi
    - Semi-Challenging: fix == band_lo  (하단 정확히)
    - Challenging:     fix < band_lo   (하단 미만)
    - 철회:            fix 없음
    """
    fix_clean = fix.replace(",", "").strip()
    if not fix_clean or fix_clean == "-":
        return "철회"
    try:
        fix_v = int(fix_clean)
    except ValueError:
        return "철회"
    band_clean = band.replace(",", "").replace(" ", "")
    m = re.match(r"(\d+)~(\d+)", band_clean)
    if not m:
        return "—"
    lo, hi = int(m.group(1)), int(m.group(2))
    if fix_v >= hi:
        return "상단"
    elif fix_v > lo:
        return "밴드내"
    elif fix_v == lo:
        return "Semi-Challenging"
    else:
        return "Challenging"


def fetch_s38(max_pages=5):
    """38커뮤니케이션 수요예측 일정+결과 수집"""
    # ① 수요예측일정 (1페이지만 — 주로 예정 종목)
    print("  38com 수요예측일정 수집...")
    sched_map = {}
    for pg in range(1, 3):
        soup = _s38_get(S38_SCHED, pg)
        part = _s38_parse_sched(soup)
        if not part:
            break
        sched_map.update(part)
        time.sleep(0.3)

    # ② 수요예측결과 (여러 페이지)
    print("  38com 수요예측결과 수집...")
    all_results = []
    for pg in range(1, max_pages + 1):
        soup = _s38_get(S38_RESULT, pg)
        rows = _s38_parse_result(soup)
        if not rows:
            break
        all_results.extend(rows)
        time.sleep(0.3)

    # ③ 기존 JSON에서 납입일/상장일 캐시 로드
    detail_cache = {}
    if S38_FILE.exists():
        try:
            old = json.loads(S38_FILE.read_text(encoding="utf-8"))
            for item in old:
                no = item.get("no", "")
                if no and (item.get("납입일") or item.get("상장일")):
                    detail_cache[no] = {
                        "납입일": item.get("납입일", ""),
                        "상장일": item.get("상장일", ""),
                    }
        except Exception:
            pass

    # ④ 상세 페이지에서 납입일/상장일 병렬 수집 (캐시 미스만)
    nos_needed = [r["no"] for r in all_results if r.get("no") and r["no"] not in detail_cache]
    if nos_needed:
        print(f"  상세페이지 {len(nos_needed)}건 수집...")
        from concurrent.futures import ThreadPoolExecutor, as_completed
        def _fetch_detail(no):
            time.sleep(0.1)
            납입일, 상장일 = _s38_detail(no)
            return no, 납입일, 상장일
        with ThreadPoolExecutor(max_workers=5) as ex:
            futures = {ex.submit(_fetch_detail, no): no for no in nos_needed}
            for fut in as_completed(futures):
                no, 납입일, 상장일 = fut.result()
                detail_cache[no] = {"납입일": 납입일, "상장일": 상장일}

    # ⑤ 결과 + 일정 병합 & 분류
    rows_out = []
    for r in all_results:
        name = r["종목명"]
        no   = r.get("no", "")
        sched = sched_map.get(name, {})
        grade = _classify(r["희망공모가"], r["확정공모가"])
        dt_raw = r["예측일"].replace(".", "")
        detail = detail_cache.get(no, {})
        rows_out.append({
            "no":           no,
            "종목명":       name,
            "수요예측시작":  sched.get("수요예측시작", dt_raw),
            "수요예측종료":  sched.get("수요예측종료", dt_raw),
            "희망공모가":    r["희망공모가"],
            "확정공모가":    r["확정공모가"],
            "공모금액억":    _to_억(r["공모금액"]),
            "기관경쟁률":    r["기관경쟁률"].replace(":1", "").strip(),
            "의무보유확약":  r["의무보유확약"],
            "주간사":        r["주간사"],
            "납입일":        detail.get("납입일", ""),
            "상장일":        detail.get("상장일", ""),
            "결과":          grade,
        })

    # ⑥ 예정 종목 (결과 없는 일정 항목) 추가
    result_names = {r["종목명"] for r in rows_out}
    for name, sched in sched_map.items():
        if name not in result_names:
            rows_out.append({
                "no":           "",
                "종목명":       name,
                "수요예측시작":  sched.get("수요예측시작", ""),
                "수요예측종료":  sched.get("수요예측종료", ""),
                "희망공모가":    "",
                "확정공모가":    "-",
                "공모금액억":    "",
                "기관경쟁률":    "",
                "의무보유확약":  "",
                "주간사":        "",
                "납입일":        "",
                "상장일":        "",
                "결과":          "예정",
            })

    rows_out.sort(key=lambda x: x["수요예측시작"] or "0", reverse=True)
    print(f"  수요예측 {len(rows_out)}건 (결과 {len(all_results)}건 + 예정 {len(rows_out)-len(all_results)}건)")
    return rows_out


def _to_억(s):
    """공모금액 백만원 → 억원 문자열"""
    try:
        v = int(s.replace(",", "").strip())
        return f"{v // 100:,}"
    except Exception:
        return s


def build_s38_html(rows):
    """수요예측 현황 테이블 HTML 생성 (이미지 레이아웃)"""
    today = datetime.now().strftime("%Y%m%d")
    # (row_css, 결과뱃지css, 결과뱃지텍스트)
    GRADE = {
        "상단":             ("s38-top",  "s38-top",  "상단"),
        "밴드내":           ("",         "s38-mid",  "밴드내"),
        "Semi-Challenging": ("s38-semi", "s38-semi", "하단"),
        "Challenging":      ("s38-chal", "s38-chal", "Challenging"),
        "철회":             ("s38-out",  "s38-out",  "철회"),
        "예정":             ("s38-plan", "s38-plan", "예정"),
    }
    # 비고 뱃지 (결과 기반 자동)
    REMARK = {
        "Challenging":      ("s38-chal-badge", "Challenging Deal"),
        "Semi-Challenging": ("s38-semi-badge", "Semi-Challenging Deal"),
    }

    def fmt_d(d):
        return f"{d[4:6]}.{d[6:8]}" if len(d) == 8 else d

    def fmt_date(d):
        """2026.12.17 → 12.17 (금) 형식으로"""
        d = d.strip()
        if not d:
            return ""
        # 날짜 파싱
        try:
            from datetime import date as _date
            import re as _re
            m = _re.match(r"(\d{4})\.(\d{2})\.(\d{2})", d)
            if m:
                dt = _date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                day_ko = ["월", "화", "수", "목", "금", "토", "일"][dt.weekday()]
                return f"{m.group(2)}.{m.group(3)} ({day_ko})"
        except Exception:
            pass
        return d

    tbody = ""
    for i, r in enumerate(rows, 1):
        s, e  = r.get("수요예측시작", ""), r.get("수요예측종료", "")
        grade = r.get("결과", "")

        row_css, res_css, res_lbl = GRADE.get(grade, ("", "", grade))

        # 예정 → 진행중/결과미정 오버라이드
        if grade == "예정":
            if s and e and s <= today <= e:
                row_css, res_css, res_lbl = "s38-prog", "s38-prog", "진행중"
            elif s and e and today > e:
                row_css, res_css, res_lbl = "", "s38-mid", "결과미정"

        sd = fmt_d(s)
        ed = fmt_d(e)
        period = f"{sd}~{ed}" if sd and ed and sd != ed else sd or "—"

        fix  = r.get("확정공모가", "")
        uw   = r.get("주간사", "")
        band = r.get("희망공모가", "")
        amt  = r.get("공모금액억", "")
        납입일 = fmt_date(r.get("납입일", ""))
        상장일 = fmt_date(r.get("상장일", ""))

        # 결과 셀
        is_future = (grade == "예정" and res_lbl in ("예정", "진행중"))
        if is_future:
            result_cell = f'<span class="lock-icon">🔒</span>'
        elif grade == "상단":
            result_cell = f'<span class="s38-sts s38-top">상단</span>'
        elif grade == "밴드내":
            result_cell = f'<span class="s38-sts s38-mid">밴드내</span>'
        elif grade == "Semi-Challenging":
            result_cell = f'<span class="s38-sts s38-semi">하단</span>'
        elif grade == "Challenging" and fix and fix not in ("-", ""):
            result_cell = f'<b style="color:var(--red)">{fix}원</b>'
        elif grade == "철회":
            result_cell = f'<span class="s38-sts s38-out">철회</span>'
        elif grade == "결과미정":
            result_cell = f'<span class="s38-sts s38-mid">미정</span>'
        else:
            result_cell = f'<span class="s38-sts {res_css}">{res_lbl}</span>'

        # 비고 셀
        rmk_cls, rmk_txt = REMARK.get(grade, ("", ""))
        if is_future:
            remark_cell = ""
        else:
            remark_cell = f'<span class="s38-badge {rmk_cls}">{rmk_txt}</span>' if rmk_txt else ""

        # 납입일/상장일 셀 (미래 종목은 🔒)
        if is_future:
            pay_cell  = '<span class="lock-icon">🔒</span>' if not 납입일 else 납입일
            list_cell = '<span class="lock-icon">🔒</span>' if not 상장일 else f'<b>{상장일}</b>'
        else:
            pay_cell  = 납입일 or "—"
            list_cell = f'<b>{상장일}</b>' if 상장일 else "—"

        tbody += f"""    <tr data-s38cat="{row_css}" data-grade="{grade}">
      <td class="td-no">{i}</td>
      <td class="td-date">{period}</td>
      <td class="td-name">{r['종목명']}</td>
      <td class="td-price">{band or '—'}</td>
      <td class="td-amt">{amt+'억' if amt else '—'}</td>
      <td class="td-pay">{pay_cell}</td>
      <td class="td-list">{list_cell}</td>
      <td class="td-uw">{uw or '—'}</td>
      <td class="td-remark">{remark_cell}</td>
      <td class="td-result">{result_cell}</td>
    </tr>\n"""
    return tbody


# ── 수요예측 (DART) ──────────────────────────────────────

def _dart_list_ipo(bgn_de, end_de):
    """DART에서 증권신고서(지분증권) 목록 조회"""
    url = f"{DART_BASE}/list.json"
    params = {
        "crtfc_key":        DART_API_KEY,
        "pblntf_ty":        "C",
        "bgn_de":           bgn_de,
        "end_de":           end_de,
        "page_no":          "1",
        "page_count":       "100",
    }
    r = requests.get(url, params=params, timeout=30)
    data = r.json()
    if data.get("status") != "000":
        return []
    # 증권신고서(지분증권)만 필터
    return [it for it in data.get("list", [])
            if re.search(r"증권신고서\(지분", it.get("report_nm", ""))]


def _dart_estk(corp_code, bgn_de, end_de):
    """estkRs API로 공모 세부 정보 조회"""
    url = f"{DART_BASE}/estkRs.json"
    params = {
        "crtfc_key": DART_API_KEY,
        "corp_code": corp_code,
        "bgn_de":    bgn_de,
        "end_de":    end_de,
    }
    r = requests.get(url, params=params, timeout=30)
    data = r.json()
    if data.get("status") != "000":
        return {}
    result = {}
    for grp in data.get("group", []):
        title = grp.get("title", "")
        lst   = grp.get("list", [])
        if not lst:
            continue
        if title == "일반사항":
            result["일반"] = lst[0]
        elif title == "증권의종류":
            # 보통주만
            for it in lst:
                if "보통주" in it.get("stksen", ""):
                    result["증권"] = it
                    break
            if "증권" not in result:
                result["증권"] = lst[0]
        elif title == "인수인정보":
            for it in lst:
                if "대표" in it.get("actsen", ""):
                    result["주선인"] = it.get("actnmn", "")
                    break
            if "주선인" not in result and lst:
                result["주선인"] = lst[0].get("actnmn", "")
    return result


def fetch_bookbuilds():
    """DART 증권신고서(지분증권) 기반 공모청약 현황 수집"""
    now = datetime.now()
    # DART API: corp_code 없이 최대 3개월 범위
    end = now.strftime("%Y%m%d")
    bgn = (now - timedelta(days=89)).strftime("%Y%m%d")

    ipo_list = _dart_list_ipo(bgn, end)
    print(f"  IPO 증권신고서 {len(ipo_list)}건 발견")

    rows = []
    seen = set()
    for it in ipo_list:
        corp_code = it.get("corp_code", "")
        corp_name = it.get("corp_name", "").strip()
        if corp_code in seen:
            continue
        seen.add(corp_code)
        time.sleep(0.3)
        detail = _dart_estk(corp_code, bgn, end)
        gen  = detail.get("일반", {})
        sec  = detail.get("증권", {})
        uw   = detail.get("주선인", "")

        sbd_raw = gen.get("sbd", "")  # "2027년 01월 26일 ~ 2027년 01월 27일"
        pymd    = gen.get("pymd", "")  # "2027년 01월 29일"
        slprc   = sec.get("slprc", "")
        slta    = sec.get("slta", "")

        # 날짜 파싱
        def parse_kr_date(s):
            m = re.search(r"(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일", s)
            return f"{m.group(1)}{int(m.group(2)):02d}{int(m.group(3)):02d}" if m else ""

        sbd_parts = sbd_raw.split("~") if sbd_raw else []
        sbd_start = parse_kr_date(sbd_parts[0]) if len(sbd_parts) >= 1 else ""
        sbd_end   = parse_kr_date(sbd_parts[1]) if len(sbd_parts) >= 2 else sbd_start
        pay_de    = parse_kr_date(pymd)

        # 공모금액(억원)
        try:
            amt_v = int(slta.replace(",", "")) // 100000000
            amt_txt = f"{amt_v:,}억"
        except Exception:
            amt_txt = slta

        rows.append({
            "회사명":    corp_name,
            "청약시작":  sbd_start,
            "청약종료":  sbd_end,
            "공모가":    slprc,
            "공모금액":  amt_txt,
            "납입일":    pay_de,
            "상장주선인": uw,
            "corp_code": corp_code,
            "rcept_dt":  it.get("rcept_dt", ""),
        })

    rows.sort(key=lambda r: r["청약시작"] or r["rcept_dt"], reverse=True)
    print(f"  공모청약 현황 {len(rows)}건 수집")
    return rows


def parse_bookbuilds(items):
    """이미 parse된 rows 그대로 반환 (fetch에서 직접 파싱)"""
    return items


def _fmt_date(d):
    """YYYYMMDD → MM.DD(요일)"""
    if len(d) != 8:
        return "—"
    try:
        dow = "월화수목금토일"[datetime.strptime(d, "%Y%m%d").weekday()]
        return f"{d[4:6]}.{d[6:8]}({dow})"
    except Exception:
        return d


def build_bb_html(rows):
    """공모청약 현황 테이블 HTML 생성"""
    today = datetime.now().strftime("%Y%m%d")
    tbody = ""
    for i, r in enumerate(rows, 1):
        s, e = r.get("청약시작", ""), r.get("청약종료", "")
        if s and e and s <= today <= e:
            status_cls, status_txt = "bb-prog", "청약중"
        elif s and today < s:
            status_cls, status_txt = "bb-upcoming", "예정"
        elif s and today > e:
            status_cls, status_txt = "bb-done", "청약완료"
        else:
            status_cls, status_txt = "bb-done", "—"

        sd = f"{s[4:6]}.{s[6:8]}" if len(s) == 8 else "—"
        ed = f"{e[4:6]}.{e[6:8]}" if len(e) == 8 else "—"
        pay_fmt  = _fmt_date(r.get("납입일", ""))
        prc_txt  = r.get("공모가", "—")
        amt_txt  = r.get("공모금액", "—")
        uw_txt   = r.get("상장주선인", "—")

        tbody += f"""    <tr data-bbcat="{status_cls}">
      <td class="td-no">{i}</td>
      <td class="td-date">{sd} ~ {ed}</td>
      <td class="td-name">{r['회사명']}</td>
      <td class="td-price">{prc_txt}원</td>
      <td class="td-amt">{amt_txt}</td>
      <td class="td-date">{pay_fmt}</td>
      <td class="td-uw">{uw_txt}</td>
      <td><span class="bb-sts {status_cls}">{status_txt}</span></td>
    </tr>\n"""
    return tbody


# ── 메인 ────────────────────────────────────────────────

def main():
    # ── 상장심사 ──
    new_rows = scrape()
    old_rows = load_previous()
    added, removed, changed = detect_changes(old_rows, new_rows)

    # ── 38커뮤니케이션 수요예측 ──
    print("\n38커뮤니케이션 수요예측 수집 중...")
    s38_rows = fetch_s38(max_pages=5)
    s38_old  = json.loads(S38_FILE.read_text(encoding="utf-8")) if S38_FILE.exists() else []
    s38_changed = json.dumps(s38_rows, ensure_ascii=False, sort_keys=True) != \
                  json.dumps(s38_old,  ensure_ascii=False, sort_keys=True)

    # ── HTML 재생성 (항상) ──
    s38_tbody = build_s38_html(s38_rows)
    html = build_html(new_rows, s38_tbody, len(s38_rows))
    HTML_FILE.write_text(html, encoding="utf-8")

    if added or removed or changed:
        print(f"\n상장심사 변경 감지:")
        for r in added:   print(f"  [신규] {r['회사명']} ({r['시장']}) - {r['심사결과']}")
        for r in removed: print(f"  [삭제] {r['회사명']}")
        for c in changed: print(f"  [변경] {c['before']['회사명']}: {c['before']['심사결과']} → {c['after']['심사결과']}")
        save_current(new_rows)

    if s38_changed:
        print(f"\n수요예측 변경 감지 ({len(s38_rows)}건)")
        S38_FILE.parent.mkdir(exist_ok=True)
        S38_FILE.write_text(json.dumps(s38_rows, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\nindex.html 업데이트 완료 (상장심사 {len(new_rows)}건 / 수요예측 {len(s38_rows)}건)")
    print("CHANGED=true")


if __name__ == "__main__":
    main()
