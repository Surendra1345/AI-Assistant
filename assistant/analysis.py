"""Market analysis from real price history: how the market and its big companies have grown, which are rising and
which have dropped, how each sector is doing, and (when asked where to invest) a few candidates to look at with the
reasons and the risks. Draws it all as a chart page and opens it on screen, so the spoken answer can stay short.
Read-only: nothing here buys, sells or places anything."""
import html
import re
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Optional

from . import config, finance
from .tools import tool

# What each watchlist company does, so the analysis can say which parts of the market are leading.
SECTORS = {
    "RELIANCE.NS": "Energy", "TCS.NS": "IT", "HDFCBANK.NS": "Banks", "INFY.NS": "IT", "ICICIBANK.NS": "Banks",
    "SBIN.NS": "Banks", "BHARTIARTL.NS": "Telecom", "ITC.NS": "FMCG", "LT.NS": "Infrastructure",
    "KOTAKBANK.NS": "Banks", "AXISBANK.NS": "Banks", "WIPRO.NS": "IT", "TMPV.NS": "Auto", "ADANIENT.NS": "Conglomerate",
    "MARUTI.NS": "Auto", "SUNPHARMA.NS": "Pharma", "HCLTECH.NS": "IT", "BAJFINANCE.NS": "Finance",
    "TATASTEEL.NS": "Metals", "ETERNAL.NS": "Consumer tech", "HINDUNILVR.NS": "FMCG", "NTPC.NS": "Power",
    "TITAN.NS": "Consumer", "ULTRACEMCO.NS": "Cement",
    "AAPL": "Tech", "MSFT": "Tech", "NVDA": "Chips", "GOOGL": "Tech", "AMZN": "Retail & cloud", "META": "Tech",
    "TSLA": "Auto", "AVGO": "Chips", "AMD": "Chips", "NFLX": "Media", "JPM": "Banks", "V": "Payments",
    "WMT": "Retail", "XOM": "Energy", "LLY": "Pharma", "ORCL": "Software", "CRM": "Software", "INTC": "Chips",
    "ADBE": "Software", "DIS": "Media", "BA": "Industrials", "PYPL": "Payments", "UBER": "Transport",
    "PLTR": "Software",
}
_PERIOD_BARS = {"1m": 21, "3m": 63, "6m": 126, "1y": 252}
_INDEX_NAME = {"^NSEI": "Nifty 50", "^BSESN": "Sensex", "^GSPC": "S&P 500", "^IXIC": "Nasdaq"}
NOT_ADVICE = ("These are ideas to look into from past prices, not advice: past growth doesn't promise future "
              "returns, and you can lose money.")


def _sma(c: list, n: int) -> Optional[float]:
    return sum(c[-n:]) / n if len(c) >= n else None


def metrics(h: dict, period: str = "1y") -> dict:
    """Growth, steadiness and trend for one price history (daily closes, oldest first)."""
    c, p = h["closes"], h["price"]
    n = min(_PERIOD_BARS.get(period, 252), len(c) - 1)
    window = c[-n - 1:]
    start = window[0]
    peak, worst = window[0], 0.0
    for x in window + [p]:
        peak = max(peak, x)
        worst = min(worst, (x / peak - 1) * 100)
    rets = [c[i] / c[i - 1] - 1 for i in range(max(1, len(c) - 126), len(c))]
    mean = sum(rets) / len(rets) if rets else 0.0
    vol = (sum((r - mean) ** 2 for r in rets) / len(rets)) ** 0.5 * math.sqrt(252) * 100 if rets else 0.0
    ma50, ma200 = _sma(c, 50), _sma(c, 200)

    def ret(bars):
        return (p / c[-bars - 1 if len(c) > bars else 0] - 1) * 100
    if ma50 and ma200 and p > ma50 > ma200:
        trend = "uptrend"
    elif ma50 and ma200 and p < ma50 < ma200:
        trend = "downtrend"
    elif ma50:
        trend = "rising" if p > ma50 else "slipping"
    else:
        trend = "mixed"
    return {"symbol": h["symbol"], "name": _INDEX_NAME.get(h["symbol"], h["name"]), "cur": h.get("currency", ""),
            "price": p, "growth": (p / start - 1) * 100, "m1": ret(21), "w1": ret(5), "vol": vol,
            "drop": worst, "above200": (p > ma200) if ma200 else None, "trend": trend,
            "sector": SECTORS.get(h["symbol"], "Other"), "when": finance._when(h),
            "series": window + [p], "stamps": (h.get("stamps") or [])[-n - 1:]}


def _fetch(sym: str, period: str):
    try:
        return metrics(finance._history(sym, "2y" if period == "1y" else "1y", "1d"), period)
    except Exception as e:
        return e


def candidates(rows: list, k: int = 3) -> list:
    """A few companies worth a closer look: grew over the period, still in an uptrend (above their 200-day
    average), no crash along the way, best growth for the bumpiness. At most one per sector, so it isn't
    three banks. An empty list is a real answer: in a falling market nothing passes."""
    ok = [r for r in rows if r["growth"] > 0 and r["above200"] is not False and r["drop"] > -35]
    ok.sort(key=lambda r: r["growth"] / max(r["vol"], 10.0), reverse=True)
    picked, sectors = [], set()
    for r in ok:
        if r["sector"] in sectors:
            continue
        picked.append(r)
        sectors.add(r["sector"])
        if len(picked) == k:
            break
    return picked


def _reason(r: dict, period: str) -> str:
    steady = "steadier than most" if r["vol"] < 22 else "but it swings a lot" if r["vol"] > 35 else "with average swings"
    trend = {"uptrend": "still in an uptrend", "rising": "trading above its 50-day average"}.get(r["trend"], "")
    return f"up {r['growth']:.0f}% over {period}, {steady}" + (f", {trend}" if trend else "")


def _risk(r: dict) -> str:
    return (f"it fell {abs(r['drop']):.0f}% from a high at its worst in that time, prices swing about "
            f"{r['vol']:.0f}% a year, and it's a single company in {r['sector']}")


def sector_moves(rows: list) -> list:
    by = {}
    for r in rows:
        by.setdefault(r["sector"], []).append(r["growth"])
    return sorted(((s, sum(v) / len(v), len(v)) for s, v in by.items()), key=lambda x: x[1], reverse=True)


# ---------------------------------------------------------------- the chart page

_COLORS = ["#1f6feb", "#2da44e", "#8250df", "#bf8700", "#cf222e", "#e16f24", "#0a7f88"]


def _date(ts) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%b %d %Y").replace(" 0", " ") if ts else ""


def _line_chart(series: list, w: int = 760, h: int = 300) -> str:
    """Growth of 100 invested at the start, one line per name."""
    pad_l, pad_b, pad_t, pad_r = 48, 28, 12, 150
    lines = [(r, [x / r["series"][0] * 100 for x in r["series"]]) for r in series if len(r["series"]) > 1]
    if not lines:
        return ""
    lo = min(min(v) for _, v in lines)
    hi = max(max(v) for _, v in lines)
    lo, hi = math.floor(min(lo, 100) / 5) * 5, math.ceil(max(hi, 100) / 5) * 5
    hi = hi if hi > lo else lo + 5
    pw, ph = w - pad_l - pad_r, h - pad_t - pad_b

    def y(v):
        return pad_t + ph * (1 - (v - lo) / (hi - lo))
    out = [f'<svg viewBox="0 0 {w} {h}" width="100%" role="img" aria-label="Growth of 100 invested">']
    for g in range(5):
        v = lo + (hi - lo) * g / 4
        out.append(f'<line x1="{pad_l}" x2="{pad_l + pw}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="grid"/>'
                   f'<text x="{pad_l - 6}" y="{y(v) + 4:.1f}" class="ax" text-anchor="end">{v:.0f}</text>')
    out.append(f'<line x1="{pad_l}" x2="{pad_l + pw}" y1="{y(100):.1f}" y2="{y(100):.1f}" class="base"/>')
    stamps = series[0].get("stamps") or []
    if len(stamps) > 1:
        for frac, anchor in ((0, "start"), (0.5, "middle"), (1, "end")):
            t = stamps[min(len(stamps) - 1, int(frac * (len(stamps) - 1)))]
            out.append(f'<text x="{pad_l + pw * frac:.1f}" y="{h - 8}" class="ax" text-anchor="{anchor}">{_date(t)}</text>')
    labels = []
    for i, (r, v) in enumerate(lines):
        col = _COLORS[i % len(_COLORS)]
        n = len(v) - 1
        pts = " ".join(f"{pad_l + pw * j / n:.1f},{y(x):.1f}" for j, x in enumerate(v))
        width = 3 if i == 0 else 1.8
        out.append(f'<polyline points="{pts}" fill="none" stroke="{col}" stroke-width="{width}"/>')
        labels.append([y(v[-1]), col, f"{html.escape(r['name'][:18])} {v[-1] - 100:+.0f}%"])
    labels.sort()
    for i in range(1, len(labels)):                       # keep end labels from sitting on top of each other
        labels[i][0] = max(labels[i][0], labels[i - 1][0] + 14)
    for ly, col, text in labels:
        out.append(f'<text x="{pad_l + pw + 6}" y="{ly + 4:.1f}" fill="{col}" class="lbl">{text}</text>')
    out.append("</svg>")
    return "".join(out)


def _bar_chart(items: list, w: int = 760) -> str:
    """(label, percent) bars, green up and red down, around a zero line."""
    if not items:
        return ""
    row, pad_l = 22, 170
    h = row * len(items) + 10
    m = max(abs(v) for _, v in items) or 1
    half = (w - pad_l - 60) / 2
    zero = pad_l + half
    out = [f'<svg viewBox="0 0 {w} {h}" width="100%" role="img" aria-label="Change over the period">',
           f'<line x1="{zero}" x2="{zero}" y1="0" y2="{h}" class="base"/>']
    for i, (label, v) in enumerate(items):
        y0 = 5 + i * row
        bw = half * abs(v) / m
        x = zero if v >= 0 else zero - bw
        cls = "up" if v >= 0 else "down"
        out.append(f'<text x="{pad_l - 8}" y="{y0 + 14}" class="ax" text-anchor="end">{html.escape(label[:24])}</text>'
                   f'<rect x="{x:.1f}" y="{y0 + 3}" width="{max(bw, 1):.1f}" height="{row - 8}" class="{cls}"/>'
                   f'<text x="{(zero + bw + 4) if v >= 0 else (zero - bw - 4):.1f}" y="{y0 + 14}" class="ax" '
                   f'text-anchor="{"start" if v >= 0 else "end"}">{v:+.1f}%</text>')
    out.append("</svg>")
    return "".join(out)


def chart_page(market: str, period: str, index_rows: list, rows: list, picks: list, sectors: list) -> str:
    ranked = sorted(rows, key=lambda r: r["growth"], reverse=True)
    lines = index_rows[:1] + ranked[:3] + ranked[-2:]
    when = (index_rows or rows)[0]["when"] if (index_rows or rows) else ""
    idx = "".join(f"<li><b>{html.escape(r['name'])}</b> {r['growth']:+.1f}% over {period}, "
                  f"{r['m1']:+.1f}% in the last month, {r['trend']}</li>" for r in index_rows)
    pick_html = "".join(f"<li><b>{html.escape(r['name'])}</b> ({html.escape(r['sector'])}): {html.escape(_reason(r, period))}."
                        f"<br><span class=risk>Risk: {html.escape(_risk(r))}.</span></li>" for r in picks)
    if not pick_html:
        pick_html = "<li>Nothing on the watchlist is both growing and in an uptrend right now.</li>"
    title = f"{'India' if market == 'india' else 'US'} market, last {period}"
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{title}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{{font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;margin:24px auto;max-width:820px;padding:0 16px;color:#1f2328;background:#fff}}
h1{{font-size:22px;margin:0 0 4px}} h2{{font-size:17px;margin:28px 0 8px}} .sub{{color:#59636e;margin:0 0 12px}}
.grid{{stroke:#eaeef2}} .base{{stroke:#8c959f;stroke-dasharray:3 3}} .ax{{font-size:11px;fill:#59636e}} .lbl{{font-size:12px;font-weight:600}}
.up{{fill:#2da44e}} .down{{fill:#cf222e}} .risk{{color:#59636e}} .note{{color:#59636e;font-size:13px;margin-top:24px}}
li{{margin:4px 0}}
@media (prefers-color-scheme:dark){{body{{background:#0d1117;color:#e6edf3}} .grid{{stroke:#21262d}} .ax,.risk,.note,.sub{{fill:#9198a1;color:#9198a1}}}}
</style></head><body>
<h1>{title}</h1><p class="sub">Real closing prices{(" · " + html.escape(when)) if when else ""}</p>
<ul>{idx}</ul>
<h2>How 100 invested at the start would have grown</h2>{_line_chart(lines)}
<h2>Every company on the watchlist, last {period}</h2>{_bar_chart([(r['name'], r['growth']) for r in ranked])}
<h2>By sector</h2>{_bar_chart([(f"{s} ({n})", g) for s, g, n in sectors])}
<h2>Worth a closer look</h2><ul>{pick_html}</ul>
<p class="note">{html.escape(NOT_ADVICE)} Only a watchlist of {len(rows)} large companies is analysed, not the whole market.
A low-cost index fund on the {html.escape(index_rows[0]['name'] if index_rows else 'main index')} spreads the risk across the whole market.</p>
</body></html>"""


def _save_and_open(page: str, market: str, prefix: str = "market") -> str:
    folder = config.HOME / "charts"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{prefix}-{market}-{time.strftime('%Y%m%d-%H%M%S')}.html"
    path.write_text(page, encoding="utf-8")
    for old in sorted(folder.glob(f"{prefix}-*.html"))[:-20]:     # keep the last 20
        try:
            old.unlink()
        except OSError:
            pass
    if getattr(config, "OPEN_CHARTS", "1") not in ("0", "false", "off"):
        from . import macos
        if macos.IS_MAC:
            import subprocess
            try:
                subprocess.Popen(["open", str(path)])
            except OSError:
                pass
    return str(path)


def _plain_chart(labels: list, series: dict, kind: str, w: int = 760, h: int = 320) -> str:
    """A chart of plain numbers: grouped bars or lines, one colour per series, with a legend."""
    pad_l, pad_b, pad_t, pad_r = 60, 46, 12, 16
    vals = [v for s in series.values() for v in s]
    lo, hi = min(0.0, min(vals)), max(0.0, max(vals))
    hi = hi if hi > lo else lo + 1
    pw, ph = w - pad_l - pad_r, h - pad_t - pad_b
    n = len(labels)

    def y(v):
        return pad_t + ph * (1 - (v - lo) / (hi - lo))

    def num(v):
        a = abs(v)
        return f"{v / 1e6:.1f}M" if a >= 1e6 else f"{v / 1e3:.1f}k" if a >= 1e4 else f"{v:g}" if v == int(v) else f"{v:.1f}"
    out = [f'<svg viewBox="0 0 {w} {h}" width="100%" role="img">']
    for g in range(5):
        v = lo + (hi - lo) * g / 4
        out.append(f'<line x1="{pad_l}" x2="{pad_l + pw}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="grid"/>'
                   f'<text x="{pad_l - 6}" y="{y(v) + 4:.1f}" class="ax" text-anchor="end">{num(v)}</text>')
    step = max(1, n // 12)
    slot = pw / n
    for i, lab in enumerate(labels):
        if i % step == 0:
            out.append(f'<text x="{pad_l + slot * (i + 0.5):.1f}" y="{h - pad_b + 16}" class="ax" text-anchor="middle">'
                       f'{html.escape(str(lab)[:12])}</text>')
    names = list(series)
    for k, name in enumerate(names):
        col = _COLORS[k % len(_COLORS)]
        v = series[name]
        if kind == "line":
            pts = " ".join(f"{pad_l + slot * (i + 0.5):.1f},{y(x):.1f}" for i, x in enumerate(v))
            out.append(f'<polyline points="{pts}" fill="none" stroke="{col}" stroke-width="2.5"/>')
        else:
            bw = slot * 0.8 / len(names)
            for i, x in enumerate(v):
                x0 = pad_l + slot * i + slot * 0.1 + bw * k
                top, bot = sorted((y(x), y(0)))
                out.append(f'<rect x="{x0:.1f}" y="{top:.1f}" width="{bw:.1f}" height="{max(bot - top, 1):.1f}" fill="{col}"/>')
    for k, name in enumerate(names if len(names) > 1 else []):
        out.append(f'<text x="{pad_l + 140 * k}" y="{h - 6}" class="lbl" fill="{_COLORS[k % len(_COLORS)]}">'
                   f'{html.escape(name[:18])}</text>')
    out.append("</svg>")
    return "".join(out)


def chart_from_data(title: str, labels: list, series: dict, kind: str = "bar") -> str:
    """Draw any numbers as a chart page, save it and open it. Returns a short spoken summary."""
    kind = "line" if kind == "line" else "bar"
    rows = "".join(f"<tr><td>{html.escape(str(lab))}</td>" + "".join(f"<td>{series[s][i]:g}</td>" for s in series)
                   + "</tr>" for i, lab in enumerate(labels))
    head = "".join(f"<th>{html.escape(s)}</th>" for s in series)
    page = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{{font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;margin:24px auto;max-width:820px;padding:0 16px;color:#1f2328;background:#fff}}
h1{{font-size:22px}} .grid{{stroke:#eaeef2}} .ax{{font-size:11px;fill:#59636e}} .lbl{{font-size:12px;font-weight:600}}
table{{border-collapse:collapse;margin-top:20px}} td,th{{padding:3px 12px;text-align:right;border-bottom:1px solid #eaeef2}} td:first-child,th:first-child{{text-align:left}}
@media (prefers-color-scheme:dark){{body{{background:#0d1117;color:#e6edf3}} .grid{{stroke:#21262d}} .ax{{fill:#9198a1}} td,th{{border-color:#21262d}}}}
</style></head><body><h1>{html.escape(title)}</h1>{_plain_chart(labels, series, kind)}
<table><tr><th></th>{head}</tr>{rows}</table></body></html>"""
    _save_and_open(page, re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "chart", prefix="chart")
    bits = []
    for name, v in series.items():
        hi_i, lo_i = max(range(len(v)), key=v.__getitem__), min(range(len(v)), key=v.__getitem__)
        bits.append(f"{name}: highest {labels[hi_i]} ({v[hi_i]:g}), lowest {labels[lo_i]} ({v[lo_i]:g}), total {sum(v):g}")
    return f"Chart of {title} is on screen. " + "; ".join(bits) + "."


@tool("market_analysis",
      "Analyse the stock market from real price history and show it as charts on screen: the index trend, which big "
      "companies are rising and which have dropped, sectors, and how much each has grown. Use for 'how is the stock "
      "market', 'analyse the market', 'which companies are growing', 'show me a chart', and for 'where/which should "
      "I invest' (focus='invest': adds a few candidates with reasons and risks). market 'india' or 'us', leave it "
      "out for the user's own market.",
      {"market": {"type": "string", "enum": ["india", "us"]},
       "period": {"type": "string", "enum": ["1m", "3m", "6m", "1y"], "description": "default 1y"},
       "focus": {"type": "string", "enum": ["overview", "invest"], "description": "default overview"}})
def market_analysis(market: Optional[str] = None, period: str = "1y", focus: str = "overview") -> str:
    market = "india" if (market or finance._market()).lower().startswith("in") else "us"
    period = period if period in _PERIOD_BARS else "1y"
    syms = finance.INDIA_WATCH if market == "india" else finance.US_WATCH
    idx_syms = finance.INDIA_INDEX if market == "india" else finance.US_INDEX
    with ThreadPoolExecutor(8) as ex:
        got = list(ex.map(lambda s: _fetch(s, period), syms))
        idx_got = list(ex.map(lambda s: _fetch(s, period), idx_syms))
    rows = [r for r in got if isinstance(r, dict)]
    index_rows = [r for r in idx_got if isinstance(r, dict)]
    if not rows:
        why = next((str(r) for r in got + idx_got if isinstance(r, Exception)), "no answer")
        return f"ERROR: couldn't get market history right now ({why[:120]}). {finance._NO_DATA}"
    ranked = sorted(rows, key=lambda r: r["growth"], reverse=True)
    sectors = sector_moves(rows)
    picks = candidates(rows)
    try:
        path = _save_and_open(chart_page(market, period, index_rows, rows, picks, sectors), market)
        shown = f"Chart page opened on screen ({path})."
    except Exception as e:
        shown = f"(Couldn't draw the chart: {e})"
    up = sum(1 for r in rows if r["growth"] > 0)
    out = [f"{market.upper()} market analysis, last {period} [{(index_rows or rows)[0]['when']}]"]
    for r in index_rows:
        out.append(f"{r['name']}: {r['growth']:+.1f}% over {period}, {r['m1']:+.1f}% last month, "
                   f"{r['w1']:+.1f}% last week, {r['trend']}, worst drop {r['drop']:.0f}%")
    out.append(f"{up} of {len(rows)} large companies are up over {period}.")
    out.append("Grew most: " + "; ".join(f"{r['name']} {r['growth']:+.0f}%" for r in ranked[:4]))
    fell = [r for r in ranked[::-1] if r["growth"] < 0][:3]
    out.append(("Dropped most: " + "; ".join(f"{r['name']} {r['growth']:+.0f}%" for r in fell)) if fell else
               "None dropped over the period; weakest: " + "; ".join(f"{r['name']} {r['growth']:+.0f}%" for r in ranked[::-1][:2]))
    out.append("Sectors best to worst: " + ", ".join(f"{s} {g:+.0f}%" for s, g, _ in sectors))
    month = sorted(rows, key=lambda r: r["m1"] or 0, reverse=True)
    out.append("Last month's momentum: " + ", ".join(f"{r['name']} {r['m1']:+.0f}%" for r in month[:3]) +
               "; weakest " + ", ".join(f"{r['name']} {r['m1']:+.0f}%" for r in month[-2:]))
    if focus == "invest":
        if picks:
            out.append("Candidates to look at (growing, still in an uptrend, no crash, best growth for the bumpiness):")
            out += [f"- {r['name']} ({r['sector']}): {_reason(r, period)}. Risk: {_risk(r)}." for r in picks]
        else:
            out.append("No company on the watchlist is both growing and in an uptrend right now: say so, and suggest waiting or an index fund.")
        name = index_rows[0]["name"] if index_rows else "main index"
        out.append(f"Lowest-risk option: a low-cost {name} index fund, which owns the whole market rather than one company.")
        out.append(NOT_ADVICE)
    out.append(shown)
    return "\n".join(out)
