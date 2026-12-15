"""Market analysis instead of a price list: a year of real prices turned into the trend, the risers and fallers,
sectors and a chart page on screen; "which one should I invest in" gets a few candidates with reasons and risks."""
import json
import math
import os
import tempfile
import time
import xml.etree.ElementTree as ET

os.environ.setdefault("ASSISTANT_HOME", tempfile.mkdtemp())
for k in ("ANTHROPIC_API_KEY", "GROQ_API_KEY"):
    os.environ.pop(k, None)

import pytest  # noqa: E402

from assistant import analysis, brain, config, finance, tools  # noqa: E402
from assistant.brain import Agent  # noqa: E402

NOW = int(time.time())


def _series(growth: float, wobble: float = 0.01, n: int = 400, crash: bool = False):
    """n daily closes going from 100 to 100*(1+growth), with some up-and-down."""
    out = []
    for i in range(n):
        base = 100 * (1 + growth) ** (i / (n - 1))
        if crash and n // 2 < i < n // 2 + 40:
            base *= 0.55
        out.append(base * (1 + wobble * math.sin(i * 1.7)))
    return out


def _chart(sym, closes):
    stamps = [NOW - 86400 * (len(closes) - i) for i in range(len(closes))]
    return {"chart": {"result": [{"meta": {"symbol": sym, "shortName": sym.split(".")[0].title(), "currency": "INR",
                                           "regularMarketPrice": closes[-1], "regularMarketTime": NOW - 60,
                                           "gmtoffset": 19800, "timezone": "IST"},
                                  "timestamp": stamps, "indicators": {"quote": [{"close": closes}]}}]}}


GROWTH = {"TCS.NS": 0.10, "INFY.NS": 0.12, "HDFCBANK.NS": 0.25, "ICICIBANK.NS": 0.30, "SUNPHARMA.NS": 0.40,
          "TATASTEEL.NS": -0.30, "ADANIENT.NS": 0.60, "WIPRO.NS": -0.15}


@pytest.fixture(autouse=True)
def market(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "MARKET", "")
    monkeypatch.setattr(config, "DEFAULT_COUNTRY_CODE", "91")
    monkeypatch.setattr(config, "OPEN_CHARTS", "0")
    monkeypatch.setattr(config, "GROQ_API_KEY", "x")
    brain._COOLDOWN.clear()

    def get(url, params=None):
        sym = url.rsplit("/", 1)[-1]
        if sym == "ADANIENT.NS":                     # grew the most, but crashed along the way
            return _chart(sym, _series(GROWTH[sym], crash=True))
        if sym in ("^NSEI", "^BSESN"):
            return _chart(sym, _series(0.12, 0.005))
        return _chart(sym, _series(GROWTH.get(sym, 0.05), 0.03 if sym == "SUNPHARMA.NS" else 0.01))
    monkeypatch.setattr(finance, "_get_json", get)
    return tmp_path


def test_the_answer_is_an_analysis_not_a_price_list(market):
    out = analysis.market_analysis()
    assert out.startswith("INDIA market analysis, last 1y")
    assert "Nifty 50: +" in out and "over 1y" in out and "last month" in out
    assert "of 24 large companies are up" in out
    grew = out.split("Grew most: ")[1].split("\n")[0]
    assert grew.index("Sunpharma") < grew.index("Icicibank")              # ranked by real growth
    assert out.split("Dropped most: ")[1].startswith("Tatasteel -")
    assert "Sectors best to worst: " in out and out.split("Sectors best to worst: ")[1].split("\n")[0].split(", ")[-1].startswith("Metals -")
    assert "Candidates" not in out                                       # only when asked about investing


def test_the_chart_page_is_saved_and_drawn(market):
    out = analysis.market_analysis(period="6m")
    files = list((market / "charts").glob("market-india-*.html"))
    assert len(files) == 1 and str(files[0]) in out and "Chart page opened" in out
    page = files[0].read_text()
    assert page.count("<svg") == 3 and "How 100 invested at the start would have grown" in page
    for svg in page.split("<svg")[1:]:
        ET.fromstring("<svg" + svg.split("</svg>")[0] + "</svg>")    # each chart is well-formed
    assert "Nifty 50" in page and "polyline" in page and 'class="down"' in page


def test_only_the_last_20_charts_are_kept(market):
    folder = market / "charts"
    folder.mkdir()
    for i in range(25):
        (folder / f"market-india-2026010{i:02d}.html").write_text("x")
    analysis.market_analysis()
    assert len(list(folder.glob("market-*.html"))) == 20


def test_it_opens_on_the_mac(market, monkeypatch):
    opened = []
    monkeypatch.setattr(config, "OPEN_CHARTS", "1")
    monkeypatch.setattr("assistant.macos.IS_MAC", True)
    monkeypatch.setattr("subprocess.Popen", lambda args: opened.append(args))
    analysis.market_analysis()
    assert opened and opened[0][0] == "open" and opened[0][1].endswith(".html")


def test_where_should_i_invest_gets_candidates_with_reasons_and_risks(market):
    out = analysis.market_analysis(focus="invest")
    block = out.split("Candidates to look at")[1]
    names = [line.split(" (")[0][2:] for line in block.splitlines() if line.startswith("- ")]
    assert len(names) == 3
    assert "Adanient" not in names                     # biggest grower, but it crashed 45% on the way: not offered
    assert "Tatasteel" not in names and "Wipro" not in names
    assert names.count("Icicibank") + names.count("Hdfcbank") <= 1   # one per sector, not three banks
    assert all("Risk: it fell" in line for line in block.splitlines() if line.startswith("- "))
    assert "index fund" in out and "not advice" in out


def test_in_a_falling_market_it_says_nothing_qualifies(market, monkeypatch):
    monkeypatch.setattr(finance, "_get_json", lambda url, params=None: _chart(url.rsplit("/", 1)[-1], _series(-0.2)))
    out = analysis.market_analysis(focus="invest")
    assert "No company on the watchlist is both growing" in out and "index fund" in out


def test_no_data_means_no_guessing(market, monkeypatch):
    monkeypatch.setattr(finance, "_get_json", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("403 Forbidden")))
    out = analysis.market_analysis()
    assert out.startswith("ERROR") and "do NOT give prices" in out


def test_us_market_when_asked(market):
    assert analysis.market_analysis(market="us").startswith("US market analysis")


def _msg(content=None, calls=None):
    m = {"content": content}
    if calls:
        m["tool_calls"] = calls
    return {"choices": [{"message": m}]}


def _call(name, args):
    return {"id": "c1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


@pytest.mark.parametrize("said", ["in which one I need to invest", "which one should I invest in",
                                  "analyse the stock market", "show me a chart of which companies are growing",
                                  "how is the stock market"])
def test_these_questions_reach_the_analysis(said):
    assert "market_analysis" in {t["name"] for t in Agent(None)._tools_for(said)}


def test_which_one_should_i_invest_in_gets_an_answer(market):
    a = Agent(None)
    sent = []
    replies = iter([_msg(calls=[_call("market_analysis", {"focus": "invest"})]),
                    _msg("Sun Pharma, ICICI Bank and Infosys have grown steadily this year; a Nifty fund is the safer route. "
                         "That's from past prices, not advice.")])
    a._chat_openai = lambda n, p: sent.append(p) or next(replies)
    out = a.run("in which one I need to invest")
    assert "Sun Pharma" in out and "market_analysis" in a.turn_tools
    tool_result = [m for m in sent[1]["messages"] if m.get("role") == "tool"][0]["content"]
    assert "Candidates to look at" in tool_result


def test_the_prompt_asks_for_analysis_and_a_real_answer():
    assert "Never read out a string of stock prices" in brain.SYSTEM
    assert 'focus="invest" and DO answer' in brain.SYSTEM
    assert "market_analysis" in tools.TOOLS
