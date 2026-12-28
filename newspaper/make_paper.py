"""把 Daily Stock Analysis 的分析結果排成繁體中文「股票早報」圖片,可直接傳到 Telegram。

用法(在專案根目錄,跑完 main.py 之後):
    python newspaper/make_paper.py            只產生圖片到 newspaper/out/
    python newspaper/make_paper.py --send     產生後傳到 Telegram
需要: pip install playwright opencc-python-reimplemented,電腦有 Google Chrome。
"""
import argparse
import functools
import html
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from opencc import OpenCC
from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TPE = timezone(timedelta(hours=8))
CC = OpenCC("s2twp")
W, H = 1080, 1440
# 換成台灣的講法
WORDS = [("臺", "台"), ("佈局", "布局"), ("止損", "停損"), ("止盈", "停利"), ("英偉達", "輝達"), ("回撥", "回檔"),
         ("企穩", "止穩"), ("訊息面", "消息面"), ("空倉", "空手"), ("建倉", "進場"), ("減倉", "減碼"), ("加倉", "加碼"), ("持倉", "持股")]
UP, DOWN = "#c22a21", "#1c7a4d"  # 台股習慣:紅漲綠跌


# ---------- 文字 ----------
def zh(s):
    s = str(s or "")
    s = re.sub(r"\[[^\]]*\]\(https?://[^)]*\)", "", s)                 # 拿掉來源連結
    s = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u26A0]", "", s)  # 拿掉表情符號
    s = CC.convert(s)
    for a, b in WORDS:
        s = s.replace(a, b)
    s = re.sub(r"^\s*(空手者|持股者)?(建議|操作)?\s*[:：]\s*", "", s)
    return re.sub(r"^\s*觀察條件\s*\d+\s*[:：]\s*", "", s).strip()


def cut(s, n):
    """留完整的句子,最多約 n 個字;第一句就太長時退到逗號。"""
    s = zh(s)
    if len(s) <= n:
        return s if not s or s[-1] in "。！？!?" else s.rstrip(",，、;；.") + "。"
    out = ""
    for part in re.findall(r"[^。;；!?！？]+[。;；!?！？]?", s):
        if out and len(out) + len(part) > n:
            break
        out += part
        if len(out) >= n:
            break
    if len(out) > n * 1.25:
        short = ""
        for part in re.findall(r"[^,，、。]+[,，、。]?", out):
            if short and len(short) + len(part) > n:
                break
            short += part
        out = short
    return out.rstrip(",，、;；。") + "。"


def esc(s):
    return html.escape(str(s))


def headline(s):
    """標題只在標點後面換行,不把詞切開。"""
    parts = re.findall(r"[^,，、;；。]+[,，、;；。]?", cut(s, 40).rstrip("。"))
    wide = max((sum(.85 if ord(c) < 128 else 1.02 for c in p) for p in parts), default=1)
    size = max(48, min(76, 960 / wide))
    return f'<h2 class=lead style="--fs:{size:.0f}px">' + "".join(f"<span>{esc(p)}</span>" for p in parts) + "</h2>"


def num(v):
    try:
        return float(str(v).replace(",", "").replace("%", ""))
    except (TypeError, ValueError):
        return None


def price_in(text):
    """抓「2130.00 元」「140.15 美元」這種,避開日期和天數。"""
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(?:元|美元|港元|美金|USD|TWD|HKD)", zh(text))
    if m:
        return num(m.group(1))
    m = re.match(r"\D{0,8}(\d[\d,]*(?:\.\d+)?)(?!\s*[月日天%])", zh(text))
    return num(m.group(1)) if m else None


def fmt(v):
    if v is None:
        return "—"
    return f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}"


# ---------- 資料 ----------
def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for wait in (3, 10, 0):                           # 從 GitHub 連過去偶爾會逾時,多試兩次
        try:
            return json.load(urllib.request.urlopen(req, timeout=25))
        except Exception:
            if not wait:
                raise
            time.sleep(wait)


def official_tw(codes):
    """證交所、櫃買中心的簡稱和收盤;拿不到就回空的,不影響出報。"""
    out = {}
    wanted = {c.split(".")[0] for c in codes if c.upper().endswith((".TW", ".TWO"))}
    if not wanted:
        return out
    sources = (
        ("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", "Code", "Name", "ClosingPrice"),
        ("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes", "SecuritiesCompanyCode", "CompanyName", "Close"),
    )
    for url, kc, kn, kp in sources:
        try:
            for x in fetch_json(url):
                if x[kc] in wanted:
                    d = x["Date"]
                    out[x[kc]] = {"name": x[kn].strip("* "), "close": num(x[kp]), "change": num(x["Change"]),
                                  "date": f"{int(d[:-4]) + 1911}-{d[-4:-2]}-{d[-2:]}"}
        except Exception as e:
            print(f"官方資料拿不到({type(e).__name__}),改用工具的資料")
    return out


SHORT = {"NVDA": "輝達", "AAPL": "蘋果", "TSLA": "特斯拉", "MSFT": "微軟", "GOOGL": "谷歌", "AMZN": "亞馬遜",
         "META": "Meta", "AMD": "超微", "TSM": "台積電 ADR", "AVGO": "博通", "MU": "美光"}


def load(db, only):
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows, seen = [], set()
    for r in con.execute("select * from analysis_history order by id desc"):
        if r["code"] in seen or (only and r["code"] not in only):
            continue
        seen.add(r["code"])
        rows.append(r)
    if only:
        rows.sort(key=lambda r: only.index(r["code"]))
    else:                                             # 照 STOCK_LIST 的順序送
        order = [x.strip().upper() for x in os.environ.get("STOCK_LIST", "").split(",")]
        rows.sort(key=lambda r: order.index(r["code"].upper()) if r["code"].upper() in order else len(order))
    official = official_tw([r["code"] for r in rows])
    return [build(con, r, official) for r in rows]


def build(con, row, official):
    raw = json.loads(row["raw_result"])
    d = raw.get("dashboard") or {}
    snap = raw.get("market_snapshot") or {}
    phase = ((d.get("phase_decision") or {}).get("phase_context")) or {}
    code = row["code"]
    off = official.get(code.split(".")[0]) or {}
    bars = [dict(b) for b in con.execute(
        "select date,open,high,low,close,volume from stock_daily where code=? order by date", (code,))]
    intraday = bool(phase.get("is_partial_bar"))
    data_date = str(phase.get("session_date") if intraday else phase.get("effective_daily_bar_date") or snap.get("date"))[:10]
    price = num(raw.get("current_price")) or num(snap.get("close"))
    bars = [b for b in bars if str(b["date"])[:10] <= data_date]
    prev = [b for b in bars if str(b["date"])[:10] < data_date]
    # 今天這根還沒寫進日線時,用快照補上
    if bars and str(bars[-1]["date"])[:10] < data_date and all(num(snap.get(k)) for k in ("open", "high", "low", "close")):
        vol = re.match(r"([\d.]+)\s*(万|亿)?", str(snap.get("volume") or ""))
        v = float(vol.group(1)) * {"万": 1e4, "亿": 1e8}.get(vol.group(2), 1) if vol else 0
        bars.append({"date": data_date, "open": num(snap["open"]), "high": num(snap["high"]),
                     "low": num(snap["low"]), "close": num(snap["close"]), "volume": v})
    # 漲跌:官方日期對得上就用官方,否則用前一根日線收盤自己算(工具的快照漲跌幅可能有誤)
    if off.get("date") == data_date and off.get("close"):
        price, chg = off["close"], off["change"]
        base = price - chg
    else:
        base = prev[-1]["close"] if prev else num(snap.get("prev_close"))
        chg = price - base if base else None
    inst = None
    try:
        ctx = json.loads(row["context_snapshot"] or "{}")
        inst = find_institution(ctx)
    except ValueError:
        pass
    if not inst or str(inst.get("date") or "").replace("-", "") != data_date.replace("-", ""):
        inst = twse_institution(code, data_date) or inst
    market = str(phase.get("market") or "")
    return {"code": code, "ticker": code.split(".")[0], "name": off.get("name") or SHORT.get(code) or zh(raw.get("name")),
            "score": int(raw.get("sentiment_score") or 0), "advice": zh(raw.get("operation_advice")),
            "type": raw.get("decision_type") or "hold", "raw": raw, "d": d, "bars": bars, "price": price,
            "chg": chg, "pct": chg / base * 100 if chg is not None and base else None, "date": data_date,
            "intraday": intraday, "inst": inst, "unit": {"tw": "元", "us": "美元", "hk": "港元"}.get(market, ""), "market": market}


@functools.lru_cache(maxsize=None)
def twse_t86(ymd):
    """整天的三大法人表只拿一次;證交所擋太密的連線,失敗就隔幾秒再試。"""
    for wait in (0, 6, 12):
        time.sleep(wait)
        try:
            d = fetch_json(f"https://www.twse.com.tw/rwd/zh/fund/T86?response=json&date={ymd}&selectType=ALLBUT0999")
            if d.get("data"):
                return d
        except Exception as e:
            print(f"三大法人這次拿不到({type(e).__name__})")
    return {}


def twse_institution(code, date):
    """上市股票當天三大法人買賣超(證交所 T86),單位:股。"""
    if not code.upper().endswith(".TW"):
        return None
    d = twse_t86(date.replace("-", ""))
    for x in d.get("data") or []:
        if x[0].strip() == code.split(".")[0]:
            v = {k.replace(" ", ""): num(y) for k, y in zip(d["fields"], x)}
            foreign = sum(y or 0 for k, y in v.items() if k.startswith("外") and "買賣超" in k)
            return {"foreign_net": foreign, "trust_net": v.get("投信買賣超股數"), "dealer_net": v.get("自營商買賣超股數"),
                    "total_net": v.get("三大法人買賣超股數"), "date": date.replace("-", "")}
    return None


def find_institution(o):
    if isinstance(o, dict):
        i = o.get("institution")
        if isinstance(i, dict) and isinstance(i.get("data"), dict) and i["data"].get("total_net") is not None:
            return i["data"]
        for v in o.values():
            r = find_institution(v)
            if r:
                return r
    elif isinstance(o, list):
        for v in o:
            r = find_institution(v)
            if r:
                return r
    return None


# ---------- 圖 ----------
def kline_svg(s, w=968, h=500):
    bars = s["bars"][-42:]
    if len(bars) < 5:
        return "<p class=muted>今天沒有拿到 K 線資料</p>"
    closes = [b["close"] for b in s["bars"]]
    off = len(s["bars"]) - len(bars)

    def ma(n):
        return [sum(closes[i + off - n + 1:i + off + 1]) / n if i + off - n + 1 >= 0 else None for i in range(len(bars))]
    mas = {5: ("#1b1815", "", ma(5)), 10: ("#8a5a12", "9 5", ma(10)), 20: ("#2c5a8c", "", ma(20))}
    lo = min(b["low"] for b in bars)
    hi = max(b["high"] for b in bars)
    pad = (hi - lo) * .05
    lo, hi = lo - pad, hi + pad
    ph, vt, vh, rw = h * .74, h * .79, h * .21, 84
    step = (w - rw) / len(bars)

    def y(v):
        return (hi - v) / (hi - lo) * ph
    vm = max(b["volume"] or 0 for b in bars) or 1
    o = [f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}">']
    for k in range(5):
        v = lo + (hi - lo) * (k + .5) / 5
        o.append(f'<line x1=0 x2={w - rw} y1={y(v):.1f} y2={y(v):.1f} stroke="#1b1815" stroke-opacity=".14"/>')
        if abs(y(v) - y(bars[-1]["close"])) > 34:     # 不跟現價的黑底標籤疊在一起
            o.append(f'<text x={w - rw + 10} y={y(v) + 7:.1f} class=ax>{v:,.0f}</text>')
    for i, b in enumerate(bars):
        x, c = (i + .5) * step, UP if b["close"] >= b["open"] else DOWN
        t, bt = y(max(b["open"], b["close"])), y(min(b["open"], b["close"]))
        o.append(f'<line x1={x:.1f} x2={x:.1f} y1={y(b["high"]):.1f} y2={y(b["low"]):.1f} stroke="{c}" stroke-width=2 />'
                 f'<rect x={x - step * .34:.1f} y={t:.1f} width={step * .68:.1f} height={max(2, bt - t):.1f} fill="{c}"/>')
        bh = (b["volume"] or 0) / vm * vh
        o.append(f'<rect x={x - step * .34:.1f} y={vt + vh - bh:.1f} width={step * .68:.1f} height={bh:.1f} fill="{c}" fill-opacity=".55"/>')
    for n, (c, dash, vals) in mas.items():
        pts = " ".join(f"{(i + .5) * step:.1f},{y(v):.1f}" for i, v in enumerate(vals) if v is not None)
        o.append(f'<polyline points="{pts}" fill=none stroke="{c}" stroke-width=3 stroke-dasharray="{dash}" stroke-linejoin=round />')
    last = bars[-1]["close"]
    o.append(f'<rect x={w - rw + 2} y={y(last) - 17:.1f} width={rw - 2} height=34 fill="#1b1815"/>'
             f'<text x={w - rw + 10} y={y(last) + 8:.1f} class=ax style="fill:#fff;font-weight:700">{fmt(last)}</text></svg>')
    legend = "".join(f'<span><i style="border-top:4px {"dashed" if da else "solid"} {c}"></i>{n} 日均線</span>'
                     for n, (c, da, _) in mas.items())
    return f'<div class=legend>{legend}</div>' + "".join(o)


def ma_text(s):
    c = [b["close"] for b in s["bars"]]
    if len(c) < 20 or not s["price"]:
        return None
    m = {n: sum(c[-n:]) / n for n in (5, 10, 20)}
    above = [n for n in m if s["price"] >= m[n]]
    below = [n for n in m if s["price"] < m[n]]

    def names(ns):
        return "、".join(f"{n} 日線({m[n]:,.0f})" if m[n] >= 1000 else f"{n} 日線({m[n]:,.1f})" for n in ns).replace("(", "（").replace(")", "）")
    a = "、".join(filter(None, ["在 " + names(above) + "上面" if above else "", "在 " + names(below) + "下面" if below else ""])).replace("）、在 ", "），在 ")
    line = "三條線由短到長往上排，是多頭排列" if m[5] > m[10] > m[20] else "三條線由短到長往下排，是空頭排列" if m[5] < m[10] < m[20] else "三條線還沒排成同一個方向"
    return f"股價{a}。{line}。"


def vol_text(s):
    v = [b["volume"] or 0 for b in s["bars"]]
    if s["intraday"] or len(v) < 6 or not v[-1] or not sum(v[-6:-1]):
        return None
    k = v[-1] / (sum(v[-6:-1]) / 5) * 100
    w = "量縮，追的人不多" if k < 80 else "量增，交易變熱" if k > 120 else "跟平常差不多"
    up = (s["chg"] or 0) >= 0
    size = f"{'零一二三四五六七八九'[int(k // 10)]}成{'多' if k % 10 >= 1 else ''}" if 10 <= k < 100 else f" {k / 100:.1f} 倍"
    return f"成交量大約是前五天平均的{size}，{w}。" + (f"股價{'漲' if up else '跌'}了，但量沒有跟上，要再觀察。" if k < 80 else "")


def ladder_svg(s, w=968, h=560):
    sp = (s["d"].get("battle_plan") or {}).get("sniper_points") or {}
    pp = (s["d"].get("data_perspective") or {}).get("price_position") or {}
    u = s["unit"]
    pts = [("第一目標", price_in(sp.get("take_profit")), UP, 1), ("上面的壓力", num(pp.get("resistance_level")), "#6b6055", 0),
           ("等條件成立才看的買點", price_in(sp.get("ideal_buy")), "#2c5a8c", 1), ("現在價格", s["price"], "#1b1815", 2),
           ("第二買點", price_in(sp.get("secondary_buy")), "#2c5a8c", 0), ("停損", price_in(sp.get("stop_loss")), DOWN, 1)]
    val = {p[0]: p[1] for p in pts}
    stop, buy, goal = val["停損"], val["等條件成立才看的買點"], val["第一目標"]

    def keep(p):
        if not p[1]:
            return False
        if p[0] == "第二買點":                          # 要介於停損和第一買點之間才合理
            return (not stop or p[1] > stop) and (not buy or p[1] < buy)
        if p[0] == "上面的壓力":                        # 跟目標幾乎一樣、或已經在現價下面就不重複印
            return p[1] > s["price"] and (not goal or abs(p[1] - goal) / goal > .003)
        return True
    pts = [p for p in pts if keep(p)]
    if len(pts) < 2:
        return "<p class=muted>今天的報告沒有給價位</p>"
    pts.sort(key=lambda p: -p[1])
    hi, lo = pts[0][1], pts[-1][1]
    top, bot, gap = 40, h - 40, 76

    def y(v):
        return top + (hi - v) / ((hi - lo) or 1) * (bot - top)
    ys = [y(p[1]) for p in pts]
    for i in range(1, len(ys)):                       # 標籤不要疊在一起,連線仍指到真正的價位
        ys[i] = max(ys[i], ys[i - 1] + gap)
    if ys[-1] > bot:
        ys[-1] = bot
        for i in range(len(ys) - 2, -1, -1):
            ys[i] = min(ys[i], ys[i + 1] - gap)
    o = [f'<svg viewBox="0 0 {w} {h}" width="{w}" height="{h}"><line x1=60 x2=60 y1={top} y2={bot} stroke="#1b1815" stroke-width=6 />']
    for (lab, v, c, k), yy in zip(pts, ys):
        ty = y(v)
        o.append(f'<circle cx=60 cy={ty:.1f} r={13 if k == 2 else 9} fill="{c}" stroke="#f7e3d5" stroke-width=4 />'
                 f'<polyline points="74,{ty:.1f} 150,{yy:.1f} 180,{yy:.1f}" fill=none stroke="{c}" stroke-width=3 />')
        if k == 2:
            o.append(f'<rect x=180 y={yy - 33:.1f} width={w - 180} height=66 fill="{c}"/>')
        o.append(f'<text x=204 y={yy + 13:.1f} class=pl style="fill:{"#fff" if k == 2 else c}">{lab}</text>'
                 f'<text x={w - 24} y={yy + 15:.1f} class=pv style="fill:{"#fff" if k == 2 else c}" text-anchor=end>{fmt(v)} {u}</text>')
        if k != 2:
            o.append(f'<line x1=180 x2={w} y1={yy + 34:.1f} y2={yy + 34:.1f} stroke="#1b1815" stroke-opacity=".2"/>')
    return "".join(o) + "</svg>"


# ---------- 版面 ----------
def css():
    return (HERE / "paper.css").read_text(encoding="utf-8")


def head(s, page, title, today):
    wk = "一二三四五六日"[today.weekday()]
    if page == 1:
        return (f'<header class=mast><div class=ear>第 {page} 版<br>頭版</div><h1>股票早報</h1>'
                f'<div class="ear r">{today.year} 年<br>{today.month} 月 {today.day} 日<br>星期{wk}</div></header>'
                f'<div class=strip><span>每天早上送到</span><span>AI 記者撰稿</span><span>只寫你選的股票</span></div>')
    return (f'<header class=folio><b>股票早報</b><span>{esc(s["name"])} {esc(s["ticker"])}</span>'
            f'<span>{today.month} 月 {today.day} 日　第 {page} 版</span></header><h2 class=sec>{title}</h2>')


def foot(s):
    when = f"資料日 {s['date'].replace('-', '/')}" + ("（盤中，還沒收盤）" if s["intraday"] else " 收盤")
    return f'<footer><span>{when}</span><span>AI 產生，可能會錯，非投資建議</span></footer>'


def pages(s, today):
    d, raw = s["d"], s["raw"]
    core = d.get("core_conclusion") or {}
    sig = d.get("signal_attribution") or {}
    dp = d.get("data_perspective") or {}
    intel = d.get("intelligence") or {}
    up = (s["chg"] or 0) >= 0
    col = UP if up else DOWN
    chg = "" if s["chg"] is None else f'{"▲" if up else "▼"} {fmt(abs(round(s["chg"], 2)))}　{abs(s["pct"]):.2f}%'
    opts = "".join(f'<span class="{"on" if s["type"] == k else ""}">{t}</span>' for k, t in (("buy", "買進"), ("hold", "觀望"), ("sell", "賣出")))
    p1 = f'''{head(s, 1, "", today)}
<div class=kick><b>{esc(s["name"])}</b><i>{esc(s["ticker"])}</i><em style="color:{col}">{fmt(s["price"])} {s["unit"]}<small>{chg}</small></em></div>
{headline(core.get("one_sentence"))}
<div class=verdict><div class=score><small>AI 評分</small><strong>{s["score"]}</strong><small>滿分 100</small></div>
<div class=vr><div class=opts>{opts}</div><div class=ruler><u style="left:{s["score"]}%"></u></div><div class=rl><span>0 偏空</span><span>50</span><span>偏多 100</span></div>
<p>{esc(cut(raw.get("analysis_summary"), 120))}</p></div><div class=stamp>{esc(s["advice"][:2])}</div></div>
<div class=two><section><h3 style="color:{UP}">好的地方</h3><p>{esc(cut(sig.get("strongest_bullish_signal") or (intel.get("positive_catalysts") or [""])[0], 60))}</p></section>
<section><h3 style="color:{DOWN}">要小心的地方</h3><p>{esc(cut(sig.get("strongest_bearish_signal") or (intel.get("risk_alerts") or [""])[0], 60))}</p></section></div>'''
    if s["inst"]:
        def net(v):
            v = (v or 0) / 1000
            return f'<td style="color:{UP if v >= 0 else DOWN}">{"買超" if v >= 0 else "賣超"} {abs(v):,.0f} 張</td>'
        i = s["inst"]
        idate = str(i.get("date") or "")
        block = (f'<h3>三大法人買還是賣<small>{idate[4:6]}/{idate[6:]} 證交所</small></h3><table><tr><th>外資</th><th>投信</th><th>自營商</th><th>合計</th></tr><tr>'
                 + net(i.get("foreign_net")) + net(i.get("trust_net")) + net(i.get("dealer_net")) + net(i.get("total_net")) + "</tr></table>")
    else:
        news = zh(intel.get("latest_news") or raw.get("news_summary"))
        if len(news) < 12 or re.search(r"未(檢索|搜尋|搜索|查|發現)|缺失|無法判斷", news[:30]):
            block = f'<h3>接下來幾天怎麼看</h3><p>{esc(cut(raw.get("short_term_outlook"), 110))}</p>'
        else:
            block = f'<h3>最近的消息</h3><p>{esc(cut(news, 95))}</p>'
    va = dp.get("volume_analysis") or {}
    p2 = f'''{head(s, 2, "為什麼給這個分數", today)}{kline_svg(s)}
<div class=two><section><h3>均線怎麼看</h3><p>{esc(ma_text(s) or cut((dp.get("trend_status") or {}).get("ma_alignment"), 84))}</p></section>
<section><h3>成交量怎麼看</h3><p>{esc(vol_text(s) or cut(va.get("volume_meaning"), 84))}</p></section></div><div class=blk>{block}</div>'''
    pa = core.get("position_advice") or {}
    p3 = f'''{head(s, 3, "作戰計畫", today)}{ladder_svg(s)}
<div class="two plan"><section><h3>手上還沒有</h3><p>{esc(cut(pa.get("no_position"), 110))}</p></section>
<section><h3>手上已經有</h3><p>{esc(cut(pa.get("has_position"), 110))}</p></section></div>
<div class=blk><h3>接下來看什麼</h3><ol>{"".join(f"<li>{esc(cut(x, 52))}</li>" for x in ((d.get("phase_decision") or {}).get("watch_conditions") or [])[:3])}</ol></div>'''
    return [f"<!doctype html><meta charset=utf-8><style>{css()}</style><main>{p}{foot(s)}</main>" for p in (p1, p2, p3)]


def render(stocks, out, today):
    out.mkdir(parents=True, exist_ok=True)
    done = []
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome")
        pg = b.new_page(viewport={"width": W, "height": H})
        for s in stocks:
            files = []
            for n, doc in enumerate(pages(s, today), 1):
                pg.set_content(doc)
                pg.evaluate("document.fonts.ready")
                # 字從大往小試,放得下為止,不讓字被切掉
                scale = 1.18                           # 有空位就放大,最大 1.18 倍
                pg.evaluate("s=>document.documentElement.style.setProperty('--k',s)", scale)
                while scale > .7 and pg.evaluate("document.querySelector('main').scrollHeight") > H:
                    scale -= .03
                    pg.evaluate("s=>document.documentElement.style.setProperty('--k',s)", scale)
                if pg.evaluate("document.querySelector('main').scrollHeight") > H:
                    print(f"注意:{s['name']} 第 {n} 版內容太多")
                f = out / f"{s['ticker']}_{n}.png"
                pg.screenshot(path=str(f))
                files.append(f)
            done.append((s, files))
            note = "" if s["market"] != "tw" else ",法人資料" + ("有" if s["inst"] else "沒拿到")
            print(f"{s['name']} {s['score']} 分 {s['advice']},{len(files)} 版{note}")
        b.close()
    return done


# ---------- 傳送 ----------
def telegram(files, caption):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        sys.exit("沒有設定 TELEGRAM_BOT_TOKEN 或 TELEGRAM_CHAT_ID")
    media = [{"type": "photo", "media": f"attach://p{i}", **({"caption": caption} if i == 0 else {})} for i in range(len(files))]
    bd = uuid.uuid4().hex
    body = b""
    for k, v in (("chat_id", chat), ("media", json.dumps(media, ensure_ascii=False))):
        body += f'--{bd}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for i, f in enumerate(files):
        body += f'--{bd}\r\nContent-Disposition: form-data; name="p{i}"; filename="p{i}.png"\r\nContent-Type: image/png\r\n\r\n'.encode() + f.read_bytes() + b"\r\n"
    body += f"--{bd}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMediaGroup", body,
                                 {"Content-Type": f"multipart/form-data; boundary={bd}"})
    try:
        ok = json.load(urllib.request.urlopen(req, timeout=60)).get("ok")
    except Exception as e:  # 不印網址,網址裡有金鑰
        sys.exit(f"Telegram 傳送失敗({getattr(e, 'code', type(e).__name__)})")
    print("已傳到 Telegram:" + caption if ok else "Telegram 傳送失敗")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--send", action="store_true", help="傳到 Telegram")
    ap.add_argument("--db", help="分析資料庫,預設 data/stock_analysis.db")
    ap.add_argument("--stocks", help="只出這幾檔,逗號分隔")
    ap.add_argument("--date", help="報頭日期 YYYY-MM-DD,預設今天(台灣時間)")
    a = ap.parse_args()
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*(TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID|DATABASE_PATH|STOCK_LIST)\s*=\s*(.+?)\s*$", line)
            if m:
                os.environ.setdefault(m.group(1), m.group(2))
    db = Path(a.db or os.environ.get("DATABASE_PATH") or "data/stock_analysis.db")
    db = db if db.is_absolute() else ROOT / db
    if not db.exists():
        sys.exit(f"找不到分析資料 {db},請先跑 main.py")
    stocks = load(db, [x.strip() for x in a.stocks.split(",")] if a.stocks else None)
    if not stocks:
        # 休市那天不會有分析結果,不算錯;在 GitHub 上留一個提醒,方便分辨是休市還是分析失敗
        print("::warning::今天沒有分析結果,不出報(休市,或上一步的分析失敗)")
        return
    today = datetime.strptime(a.date, "%Y-%m-%d") if a.date else datetime.now(TPE)
    for s, files in render(stocks, HERE / "out", today):
        if a.send:
            telegram(files, f"{s['name']} {s['score']} 分,{s['advice']}")


if __name__ == "__main__":
    main()
