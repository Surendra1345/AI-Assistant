"""Live market data and calculator tools: calculate, stock_quote, market_movers, investment_scenario, news_search.
Prices come from Yahoo Finance's public chart endpoint (no key). Everything is data, not advice."""
import ast
import math
import operator
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from .tools import http_get_with_retry, tool

DISCLAIMER = "Data only, not financial advice: past moves don't guarantee future returns and you can lose money."

# ---------------------------------------------------------------- calculator

_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}
_UN = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS = {"sqrt": math.sqrt, "log": math.log, "ln": math.log, "log10": math.log10, "log2": math.log2, "exp": math.exp,
          "sin": math.sin, "cos": math.cos, "tan": math.tan, "abs": abs, "round": round, "min": min, "max": max,
          "floor": math.floor, "ceil": math.ceil, "factorial": math.factorial}
_CONST = {"pi": math.pi, "e": math.e}


def _eval(n):
    if isinstance(n, ast.Expression):
        return _eval(n.body)
    if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool):
        return n.value
    if isinstance(n, ast.Name) and n.id in _CONST:
        return _CONST[n.id]
    if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
        a, b = _eval(n.left), _eval(n.right)
        if isinstance(n.op, ast.Pow) and (abs(b) > 1000 or abs(a) > 1e12):
            raise ValueError("That power is too large.")
        return _BIN[type(n.op)](a, b)
    if isinstance(n, ast.UnaryOp) and type(n.op) in _UN:
        return _UN[type(n.op)](_eval(n.operand))
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS and not n.keywords:
        args = [_eval(a) for a in n.args]
        if n.func.id == "factorial" and args and args[0] > 500:
            raise ValueError("Too large.")
        return _FUNCS[n.func.id](*args)
    raise ValueError("Unsupported expression.")


def safe_calc(expr: str):
    expr = expr.replace(",", "").replace("^", "**").replace("×", "*").replace("÷", "/")
    expr = re.sub(r"(\d+(?:\.\d+)?)\s*%\s*of\s*", r"(\1/100)*", expr, flags=re.I)   # "15% of 2000"
    expr = re.sub(r"(\d+(?:\.\d+)?)\s*%", r"(\1/100)", expr)
    return _eval(ast.parse(expr.strip(), mode="eval"))


@tool("calculate", "Exact calculator. Pass a math expression such as '15% of 2400', '(1+0.08)**10 * 50000', 'sqrt(144)'. "
                   "Always use this for arithmetic instead of computing in your head.",
      {"expression": {"type": "string"}}, ["expression"])
def calculate(expression: str) -> str:
    try:
        v = safe_calc(expression)
    except ZeroDivisionError:
        return "Can't divide by zero."
    except (ValueError, SyntaxError, TypeError, OverflowError) as e:
        return f"ERROR: couldn't evaluate that ({e}). Rewrite it as a plain math expression."
    if isinstance(v, float):
        v = round(v, 6)
        if v == int(v) and abs(v) < 1e15:
            v = int(v)
    return f"{expression} = {v:,}" if isinstance(v, (int, float)) else f"{expression} = {v}"


# ---------------------------------------------------------------- market data

# A plain browser User-Agent: Yahoo answers odd ones with 429 "Too Many Requests" far more often.
_HDR = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/124.0 Safari/537.36", "Accept": "application/json"}
_HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")   # the second is tried when the first refuses
US_WATCH = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "AVGO", "AMD", "NFLX", "JPM", "V", "WMT",
            "XOM", "LLY", "ORCL", "CRM", "INTC", "ADBE", "DIS", "BA", "PYPL", "UBER", "PLTR"]
INDIA_WATCH = ["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "INFY.NS", "ICICIBANK.NS", "SBIN.NS", "BHARTIARTL.NS", "ITC.NS",
               "LT.NS", "KOTAKBANK.NS", "AXISBANK.NS", "WIPRO.NS", "TMPV.NS", "ADANIENT.NS", "MARUTI.NS",
               "SUNPHARMA.NS", "HCLTECH.NS", "BAJFINANCE.NS", "TATASTEEL.NS", "ETERNAL.NS"]
# Tickers that changed: Tata Motors' passenger-car business trades as TMPV since the 2025 demerger, Zomato as ETERNAL.
_RENAMED = {"TATAMOTORS.NS": "TMPV.NS", "TATAMOTORS.BO": "TMPV.BO", "TATAMOTORS": "TMPV.NS",
            "ZOMATO.NS": "ETERNAL.NS", "ZOMATO.BO": "ETERNAL.BO", "ZOMATO": "ETERNAL.NS"}
# Spoken names Yahoo's search gets wrong or slowly ("nifty" alone can come back as some fund).
_ALIASES = {"s&p 500": "^GSPC", "s and p 500": "^GSPC", "s&p": "^GSPC", "sp500": "^GSPC", "s&p500": "^GSPC",
            "nasdaq": "^IXIC", "nasdaq composite": "^IXIC", "dow": "^DJI", "dow jones": "^DJI",
            "nifty": "^NSEI", "nifty 50": "^NSEI", "nifty fifty": "^NSEI", "sensex": "^BSESN", "bse sensex": "^BSESN",
            "bank nifty": "^NSEBANK", "nifty bank": "^NSEBANK", "india vix": "^INDIAVIX",
            "bitcoin": "BTC-USD", "ethereum": "ETH-USD", "gold": "GC=F", "silver": "SI=F", "crude oil": "CL=F",
            "oil": "CL=F", "dollar to rupee": "INR=X", "usd inr": "INR=X", "rupee": "INR=X",
            "tata motors": "TMPV.NS", "zomato": "ETERNAL.NS", "eternal": "ETERNAL.NS"}
_RANGES = {"1d": ("5d", "1d"), "1w": ("1mo", "1d"), "1m": ("1mo", "1d"), "3m": ("3mo", "1d"), "6m": ("6mo", "1d"),
           "1y": ("1y", "1d"), "5y": ("5y", "1wk")}
# Market indices, for context on the overall market rather than just individual companies.
# Yahoo's chart API accepts these ticker symbols directly (same endpoint stock_quote/investment_scenario use).
US_INDEX = ("^GSPC", "^IXIC")     # S&P 500, Nasdaq Composite
INDIA_INDEX = ("^NSEI", "^BSESN")  # Nifty 50, Sensex


def _market() -> str:
    """The user's home market: MARKET in .env, else India when phone numbers default to +91."""
    from . import config
    m = (getattr(config, "MARKET", "") or "").strip().lower()
    if m in ("us", "india"):
        return m
    return "india" if str(getattr(config, "DEFAULT_COUNTRY_CODE", "")) == "91" else "us"


def _get_json(url: str, params: Optional[dict] = None) -> dict:
    """GET Yahoo JSON, trying the second Yahoo host when the first refuses (429, 401, 5xx or no connection)."""
    last: Exception = RuntimeError("no market data host tried")
    for host in _HOSTS:
        try:
            r = http_get_with_retry(re.sub(r"query[12]\.finance\.yahoo\.com", host, url), params=params,
                                    headers=_HDR, timeout=15)
            return r.json()
        except Exception as e:
            last = e
    raise last


def _search(name: str) -> list:
    params = {"q": name, "quotesCount": 6, "newsCount": 0}
    if _market() == "india":
        params.update({"region": "IN", "lang": "en-IN"})
    return [q for q in _get_json("https://query1.finance.yahoo.com/v1/finance/search", params).get("quotes", [])
            if q.get("symbol") and q.get("quoteType") in ("EQUITY", "ETF", "INDEX", "CRYPTOCURRENCY", "MUTUALFUND", "FUTURE", "CURRENCY")]


def _resolve(name: str) -> str:
    """'tesla' -> 'TSLA', 'nifty' -> '^NSEI', 'TCS' -> 'TCS.NS' for a user in India. Full tickers pass through."""
    name = name.strip().strip(".?!")
    key = re.sub(r"\s+", " ", name.lower())
    if key in _ALIASES:
        return _ALIASES[key]
    if name.upper() in _RENAMED:
        return _RENAMED[name.upper()]
    if re.fullmatch(r"[A-Z0-9.\-^=&]{1,15}", name):
        if any(c in name for c in ".^=-") or _market() != "india":
            return name
        # A bare ticker said by someone in India ("TCS", "INFY") almost always means the NSE listing,
        # not the US one with the same letters (TCS on its own is an American shop).
        try:
            syms = [q["symbol"] for q in _search(name)]
        except Exception:
            return name
        for want in (name + ".NS", name + ".BO"):
            if want in syms:
                return want
        return name
    quotes = _search(name)
    if not quotes:
        raise ValueError(f"I couldn't find a stock or index called '{name}'.")
    first = quotes[0]["symbol"]
    if first.endswith(".BO") and first[:-3] + ".NS" in {q["symbol"] for q in quotes}:
        return first[:-3] + ".NS"          # same company on both Indian exchanges: the NSE price is the one quoted
    return first


def _history(symbol: str, rng: str = "3mo", interval: str = "1d") -> dict:
    j = _get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}", {"range": rng, "interval": interval})
    err = (j.get("chart") or {}).get("error")
    res = ((j.get("chart") or {}).get("result") or [None])[0]
    if not res:
        why = (err or {}).get("description") if isinstance(err, dict) else ""
        raise ValueError(f"No market data for {symbol}" + (f" ({why})." if why else "."))
    raw = res["indicators"]["quote"][0].get("close", []) or []
    stamps = res.get("timestamp") or []
    pairs = [(stamps[i] if i < len(stamps) else None, c) for i, c in enumerate(raw) if c is not None]
    closes = [c for _, c in pairs]
    if len(closes) < 2:
        raise ValueError(f"Not enough price history for {symbol}.")
    m = res.get("meta", {})
    return {"symbol": m.get("symbol", symbol), "name": m.get("shortName") or m.get("longName") or symbol,
            "currency": m.get("currency", ""), "price": m.get("regularMarketPrice") or closes[-1], "closes": closes,
            "last_bar": pairs[-1][0], "time": m.get("regularMarketTime"), "offset": m.get("gmtoffset") or 0,
            "tz": m.get("timezone") or "", "period": (m.get("currentTradingPeriod") or {}).get("regular") or {}}


def _pct(a: float, b: float) -> float:
    return (a / b - 1) * 100


def _day(ts, offset) -> int:
    return int((ts + offset) // 86400)


def _previous_close(h: dict) -> float:
    """The close to measure "today" against. The last daily bar is usually today's own (its close IS the live
    price), but not always: before the open, or when Yahoo hasn't added today's bar yet, the last bar is
    yesterday's. Comparing against the wrong one gave a "today" move of about 0% for everything."""
    c, p = h["closes"], h["price"]
    if h.get("last_bar") and h.get("time"):
        same_day = _day(h["last_bar"], h["offset"]) >= _day(h["time"], h["offset"])
        return c[-2] if same_day else c[-1]
    return c[-2] if abs(c[-1] - p) < 1e-9 or len(c) < 2 else c[-1]


def _when(h: dict) -> str:
    """'live, Dec 15 2:05 PM IST' or 'market closed, last trade Dec 12 3:30 PM IST', so a weekend price
    is never passed off as today's."""
    t = h.get("time")
    if not t:
        return ""
    from datetime import datetime, timezone
    local = datetime.fromtimestamp(t + h.get("offset", 0), tz=timezone.utc)
    stamp = local.strftime("%b %d %I:%M %p").replace(" 0", " ") + (f" {h['tz']}" if h.get("tz") else "")
    per, now = h.get("period") or {}, time.time()
    if per.get("start") and per.get("end") and per["start"] <= now <= per["end"] and now - t < 1800:
        return f"live, {stamp}"
    return f"market closed, last trade {stamp}"


def _summary(h: dict) -> dict:
    c, p = h["closes"], h["price"]
    ma20 = sum(c[-20:]) / len(c[-20:])
    return {"symbol": h["symbol"], "name": h["name"], "cur": h["currency"], "price": p,
            "day": _pct(p, _previous_close(h)), "week": _pct(p, c[-6]) if len(c) > 5 else None,
            "month": _pct(p, c[-21]) if len(c) > 20 else _pct(p, c[0]), "above_ma20": p > ma20, "when": _when(h)}


def _line(s: dict) -> str:
    wk = f", 1w {s['week']:+.1f}%" if s["week"] is not None else ""
    trend = "above" if s["above_ma20"] else "below"
    when = f" [{s['when']}]" if s.get("when") else ""
    return (f"{s['name']} ({s['symbol']}): {s['price']:,.2f} {s['cur']}, today {s['day']:+.1f}%{wk}, "
            f"1m {s['month']:+.1f}%, {trend} 20-day average{when}")


def _safe(sym: str):
    try:
        return _summary(_history(sym, "3mo"))
    except Exception as e:
        return e


_NO_DATA = ("Live prices are unavailable right now. Tell the user you couldn't get live market data just now; "
            "do NOT give prices, levels or percentages from memory.")


@tool("stock_quote", "Live price and recent trend for companies OR market indices, by ticker or name "
                     "(e.g. 'AAPL', 'Tesla', 'RELIANCE.NS', 'S&P 500', 'Nifty 50', '^GSPC'). "
                     "Gives today's move, 1-week and 1-month change. Pass several, comma separated.",
      {"symbols": {"type": "string", "description": "tickers or company/index names, comma separated"}}, ["symbols"])
def stock_quote(symbols: str) -> str:
    out, ok = [], 0
    for raw in [s for s in symbols.split(",") if s.strip()][:6]:
        try:
            out.append(_line(_summary(_history(_resolve(raw), "3mo"))))
            ok += 1
        except Exception as e:
            out.append(f"{raw.strip()}: couldn't get a live price ({e})")
    if not ok:
        out.append(_NO_DATA)
    return "\n".join(out) + f"\n{DISCLAIMER}"


@tool("market_movers", "Which big companies are rising or falling most right now, plus the overall index for context "
                       "(S&P 500/Nasdaq for US, Nifty 50/Sensex for India). market is 'us' or 'india'; leave it out for "
                       "the user's own market. Use for 'how is the stock market today', 'which company is going up/high "
                       "today' and for 'where should I invest' style questions "
                       "- check this before naming individual companies, so the answer reflects the broader market too.",
      {"market": {"type": "string", "enum": ["us", "india"]}, "period": {"type": "string", "enum": ["today", "month"]}})
def market_movers(market: Optional[str] = None, period: str = "today") -> str:
    market = (market or _market()).lower()
    is_india = market.startswith("in")
    market = "india" if is_india else "us"
    syms = INDIA_WATCH if is_india else US_WATCH
    index_syms = INDIA_INDEX if is_india else US_INDEX
    with ThreadPoolExecutor(8) as ex:
        got = list(ex.map(_safe, syms))
        index_got = list(ex.map(_safe, index_syms))
    rows = [r for r in got if isinstance(r, dict)]
    index_rows = [r for r in index_got if isinstance(r, dict)]
    if not rows and not index_rows:
        why = next((str(r) for r in got + index_got if isinstance(r, Exception)), "no answer")
        return f"ERROR: couldn't reach market data right now ({why[:120]}). {_NO_DATA}"
    key = "month" if period == "month" else "day"
    label = "past month" if key == "month" else "today"
    when = (index_rows or rows)[0].get("when")
    head = f"{market.upper()} market ({when}).\n" if when else ""
    index_block = ("Index " + label + ":\n" + "\n".join(_line(r) for r in index_rows) + "\n\n") if index_rows else ""
    if not rows:
        return head + index_block + f"(Couldn't read the individual companies just now.)\n{DISCLAIMER}"
    rows.sort(key=lambda r: r[key], reverse=True)
    top, bottom = rows[:5], rows[-3:][::-1]
    missed = len(syms) - len(rows)
    return (head + index_block +
            f"Top risers {label} among {len(rows)} large {market.upper()} companies:\n" + "\n".join(_line(r) for r in top) +
            f"\n\nBiggest fallers {label}:\n" + "\n".join(_line(r) for r in bottom) +
            f"\n(Only a watchlist of large companies is scanned, not the whole market"
            + (f"; {missed} of them couldn't be read" if missed else "") + f".)\n{DISCLAIMER}")


@tool("investment_scenario", "What an investment would have done: 'if I put 50000 in Tesla, what would it be now / over 1y'. "
                             "Works for a company OR a whole market index ('S&P 500', 'Nifty 50', 'Sensex', 'Nasdaq') - "
                             "use an index when the question is broad ('where should I invest') rather than about one company, "
                             "so the answer is grounded in the market's actual long-term history, not a single stock's. "
                             "Uses real price history. Gives value, gain/loss, worst drop and risk. Cannot predict the future.",
      {"amount": {"type": "number"}, "company": {"type": "string", "description": "ticker, company name, or index name"},
       "period": {"type": "string", "enum": ["1m", "3m", "6m", "1y", "5y"], "description": "default 1y"}}, ["amount", "company"])
def investment_scenario(amount: float, company: str, period: str = "1y") -> str:
    rng, interval = _RANGES.get(period, _RANGES["1y"])
    h = _history(_resolve(company), rng, interval)
    c, now = h["closes"], h["price"]
    value = amount * now / c[0]
    peak, worst = c[0], 0.0
    for x in c:
        peak = max(peak, x)
        worst = min(worst, _pct(x, peak))
    rets = [_pct(c[i], c[i - 1]) for i in range(1, len(c))]
    mean = sum(rets) / len(rets)
    vol = (sum((r - mean) ** 2 for r in rets) / len(rets)) ** 0.5
    return (f"{h['name']} ({h['symbol']}) over the last {period}: {amount:,.0f} {h['currency']} invested at the start would now be "
            f"{value:,.0f} ({_pct(now, c[0]):+.1f}%). Biggest drop from a peak along the way: {worst:.1f}%. "
            f"Typical daily swing: about {vol:.1f}%, so it is {'high' if vol > 2.5 else 'moderate' if vol > 1.2 else 'low'} risk. "
            f"This is history only; the price could just as easily fall from here. {DISCLAIMER}")


# ---------------------------------------------------------------- fresh news

@tool("news_search", "Latest news headlines from the last day/week/month with dates and sources. Use for 'what's the update on X today', "
                     "'latest in AI/technology', or anything time-sensitive. Prefer this over memory.",
      {"query": {"type": "string"}, "when": {"type": "string", "enum": ["day", "week", "month"], "description": "default day"},
       "max_results": {"type": "integer", "description": "1-10, default 6"}}, ["query"])
def news_search(query: str, when: str = "day", max_results: int = 6) -> str:
    from ddgs import DDGS
    tl = {"day": "d", "week": "w", "month": "m"}.get(when, "d")
    n = max(1, min(int(max_results), 10))
    res = DDGS().news(query, max_results=n, timelimit=tl)
    if not res and tl == "d":      # quiet day: widen to the week rather than return nothing
        res = DDGS().news(query, max_results=n, timelimit="w")
    if not res:
        return "No recent news found."
    return "\n\n".join(f"{r.get('title')} ({r.get('source')}, {str(r.get('date', ''))[:10]})\n{r.get('url')}\n{r.get('body')}" for r in res)
