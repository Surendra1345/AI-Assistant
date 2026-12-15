"""Round three: talking over Jarvis reliably stops it and it listens (a short "stop", the wake word, earbuds,
the phone-access listener), and stock market answers come from live data, say when that data is from, and
are never made up from the model's memory."""
import json
import os
import tempfile
import time
from types import SimpleNamespace as NS

os.environ.setdefault("ASSISTANT_HOME", tempfile.mkdtemp())
for k in ("ANTHROPIC_API_KEY", "GROQ_API_KEY"):
    os.environ.pop(k, None)

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from assistant import brain, config, finance, store, tools  # noqa: E402
from assistant.brain import Agent  # noqa: E402
from assistant.voice import Voice  # noqa: E402


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for t in ("todos", "memories", "meta"):
        store.execute(f"DELETE FROM {t}")
    monkeypatch.setattr(config, "GROQ_API_KEY", "x")
    monkeypatch.setattr(config, "MARKET", "")
    monkeypatch.setattr(config, "DEFAULT_COUNTRY_CODE", "91")
    brain._COOLDOWN.clear()


# ------------------------------------------------------------ talking over it

class _Proc:
    pid = 4242
    def __init__(s, n=80): s.n, s.dead = n, False
    def poll(s): return 0 if s.dead or s.n <= 0 else None
    def terminate(s): s.dead = True
    def wait(s, timeout=None): pass


class _Stream:
    def __init__(s, proc, blocks, backlog=0): s.p, s.b, s.read_available = proc, list(blocks), backlog
    def read(s, n):
        s.p.n -= 1
        s.read_available = 0
        if n > 1600:
            return np.zeros((n, 1), "float32"), False
        return (s.b.pop(0) if s.b else np.zeros((n, 1), "float32")), False


def _blk(a): return (np.random.RandomState(int(a * 1000)).randn(1600, 1) * a).astype("float32")


@pytest.fixture
def signals(monkeypatch):
    sent = []
    monkeypatch.setattr("assistant.voice.os.kill", lambda pid, sig: sent.append(sig))
    return sent


def _st(**k):
    return {"buf": [], "t": 0.0, "base": 0.0, "hot": 0, "k": 0, "gains": [], "boost": 1.5, "need": 4, **k}


def test_a_short_stop_stops_it_even_when_whisper_is_unsure(signals):
    v = Voice()
    v.speaking_text = "The weather in Hyderabad today is sunny with a high of thirty one degrees."
    v.transcribe = lambda a, **k: ("stop", -1.6)
    v.last_conf = -1.6                                        # one short word: Whisper is rarely sure of it
    p = _Proc()
    mic = [_blk(0.05)] * 12 + [_blk(0.4)] * 8
    assert v._wait(p, _Stream(p, mic), _st(), np.array([0.1] * 60)) is True
    assert p.dead and v.barge_text == "stop"


@pytest.mark.parametrize("said", ["wait", "hold on", "Jarvis", "no no no", "sorry, one second"])
def test_words_that_mean_hold_on_stop_it(said, signals):
    v = Voice()
    v.speaking_text = "Here are three restaurants near you."
    v.last_conf = -1.5
    assert v._barge_word(said, v._strip_echo(said, v.speaking_text))


def test_its_own_wait_coming_back_through_the_speakers_does_not_stop_it(signals):
    v = Voice()
    v.speaking_text = "Please wait while I check that for you."
    assert not v._barge_word("wait while I check", v._strip_echo("wait while I check", v.speaking_text))


class _Wake:
    """A wake-word model that fires on the Nth 80 ms chunk it is given."""
    def __init__(s, fire_at): s.n, s.fire_at, s.resets = 0, fire_at, 0
    def predict(s, x):
        assert x.dtype == np.int16 and len(x) == 1280
        s.n += 1
        return {"hey_jarvis": 0.9 if s.n == s.fire_at else 0.0}
    def reset(s): s.resets += 1


def test_saying_the_wake_word_over_it_always_stops_it_and_listens(signals):
    v = Voice()
    v.speaking_text = "Let me read you the whole list of headlines from today."
    wake = _Wake(fire_at=6)
    p = _Proc()
    # As loud as our own echo all the way: the loudness check alone would never call this an interruption.
    mic = [_blk(0.05)] * 30
    assert v._wait(p, _Stream(p, mic), _st(wake=wake), np.array([0.1] * 60)) is True
    assert p.dead and v.barge_text is None and wake.resets == 1     # nothing transcribed yet: it records what they say next


def test_the_wake_word_is_only_listened_for_when_that_mode_is_on(monkeypatch):
    v = Voice()
    monkeypatch.setattr(v, "_load_wake", lambda: "model")
    monkeypatch.setattr(config, "WAKE_MODE", "wakeword")
    monkeypatch.setattr(config, "BARGE_WAKE", "1")
    assert v._wake_model_for_barge() == "model"
    monkeypatch.setattr(config, "BARGE_WAKE", "0")
    assert v._wake_model_for_barge() is None
    monkeypatch.setattr(config, "BARGE_WAKE", "1")
    monkeypatch.setattr(config, "WAKE_MODE", "whisper")
    assert v._wake_model_for_barge() is None


def test_backlog_between_sentences_is_thrown_away_but_talking_in_the_gap_counts(signals):
    v = Voice()
    st = _st(floor=0.02, boost=1.0)
    p = _Proc()

    class Backlog(_Stream):
        def read(s, n):
            if n > 1600:                                   # the 1 s that piled up while the next sentence was made
                s.read_available = 0
                return np.concatenate([_blk(0.01)] * 2 + [_blk(0.2)] * 8), False
            return super().read(n)
    s = Backlog(p, [], backlog=16000)
    assert v._catch_up(s, st) is False
    assert st["hot"] == 8 and len(st["buf"]) == 6            # 0.8 s of someone talking while we were silent


def test_earbuds_use_an_ordinary_speaking_level(signals):
    """With earbuds the mic hears little of us; a normal voice (about 0.02 on a MacBook mic) must be enough."""
    v = Voice()
    v.speaking_text = "Your next meeting is at four."
    v.transcribe = lambda a, **k: ("what about tomorrow", -0.3)
    v.last_conf = -0.3
    p = _Proc()
    mic = [_blk(0.002)] * 10 + [_blk(0.025)] * 8
    st = {"buf": [], "t": 0.0, "base": 0.0, "hot": 0, "k": 0, "gains": [], "floor": 0.012}
    assert v._wait(p, _Stream(p, mic), st, np.array([0.1] * 60)) is True
    assert v.barge_text == "what about tomorrow"


def test_just_jarvis_over_it_means_listen_for_what_comes_next(monkeypatch):
    v = Voice()
    v.barged, v.barge_text = True, "Hey Jarvis"
    monkeypatch.setattr(v, "record", lambda **k: np.ones(16000, "float32"))
    v.transcribe = lambda a, **k: ("what's the Nifty doing", -0.3)
    assert v.listen() == "what's the Nifty doing"
    assert v.barged is False and v.in_conversation()


def test_the_phone_access_listener_picks_up_what_was_said_over_the_reply(monkeypatch):
    """With phone access on, listening runs on its own thread; it used to keep waiting and lose the words."""
    v = Voice()
    v.last_active = time.time()
    v.barged, v.barge_text = True, "stop, what's the time"
    monkeypatch.setattr(v, "record", lambda **k: (_ for _ in ()).throw(AssertionError("shouldn't record")))
    assert v._listen_in_conversation() == "stop, what's the time"


def test_recording_after_an_interruption_returns_at_once(monkeypatch):
    v = Voice()
    v.barged = True
    def opened(**k):
        raise AssertionError("mic opened")
    monkeypatch.setattr(v, "_audio", lambda: NS(InputStream=opened))
    assert len(v.record()) == 0


# ------------------------------------------------------------ live market data

DAY = 86400
NOW = int(time.time())


def _chart(sym, closes, price, stamps=None, mtime=None, period=None, tz="IST", offset=19800, name=None):
    meta = {"symbol": sym, "shortName": name or sym, "currency": "INR", "regularMarketPrice": price,
            "regularMarketTime": mtime or NOW, "gmtoffset": offset, "timezone": tz}
    if period:
        meta["currentTradingPeriod"] = {"regular": period}
    res = {"meta": meta, "indicators": {"quote": [{"close": closes}]}}
    if stamps:
        res["timestamp"] = stamps
    return {"chart": {"result": [res]}}


def test_todays_move_is_against_yesterdays_close_even_when_the_live_price_moved_on(monkeypatch):
    """Yahoo's last daily bar is today's, but its close often lags the live price by a tick. The old check then
    measured today against today's own bar and every stock read about 0%."""
    stamps = [NOW - DAY * (25 - i) for i in range(25)] + [NOW - 60]
    closes = [100.0] * 25 + [104.9]
    monkeypatch.setattr(finance, "_get_json", lambda u, p=None: _chart("RELIANCE.NS", closes, 105.0, stamps))
    out = finance.stock_quote("RELIANCE.NS")
    assert "today +5.0%" in out


def test_before_the_open_today_is_measured_from_the_last_close(monkeypatch):
    stamps = [NOW - DAY * (26 - i) for i in range(26)]      # last bar is yesterday's
    closes = [100.0] * 25 + [104.0]
    monkeypatch.setattr(finance, "_get_json", lambda u, p=None: _chart("TCS.NS", closes, 106.08, stamps))
    assert "today +2.0%" in finance.stock_quote("TCS.NS")


def test_it_says_when_the_market_is_closed(monkeypatch):
    stamps = [NOW - DAY * (26 - i) for i in range(26)]
    closed = {"start": NOW - 20 * 3600, "end": NOW - 14 * 3600}
    monkeypatch.setattr(finance, "_get_json", lambda u, p=None: _chart("^NSEI", [100.0] * 26, 101.0, stamps,
                                                                       mtime=NOW - 14 * 3600, period=closed))
    out = finance.stock_quote("nifty")
    assert "market closed, last trade" in out and "IST" in out
    live = {"start": NOW - 3600, "end": NOW + 3600}
    monkeypatch.setattr(finance, "_get_json", lambda u, p=None: _chart("^NSEI", [100.0] * 26, 101.0, stamps,
                                                                       mtime=NOW - 30, period=live))
    assert "[live," in finance.stock_quote("nifty")


@pytest.mark.parametrize("said,ticker", [("Nifty", "^NSEI"), ("nifty 50", "^NSEI"), ("Sensex", "^BSESN"),
                                         ("S&P 500", "^GSPC"), ("bank nifty", "^NSEBANK"), ("Tata Motors", "TMPV.NS"),
                                         ("TATAMOTORS.NS", "TMPV.NS"), ("ZOMATO.NS", "ETERNAL.NS"), ("gold", "GC=F")])
def test_common_names_resolve_without_a_search(said, ticker, monkeypatch):
    monkeypatch.setattr(finance, "_get_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("searched")))
    assert finance._resolve(said) == ticker


def test_a_bare_ticker_means_the_nse_listing_for_a_user_in_india(monkeypatch):
    seen = []
    def get(url, params=None):
        seen.append(params)
        return {"quotes": [{"symbol": "TCS", "quoteType": "EQUITY"}, {"symbol": "TCS.NS", "quoteType": "EQUITY"},
                           {"symbol": "TCS.BO", "quoteType": "EQUITY"}]}
    monkeypatch.setattr(finance, "_get_json", get)
    assert finance._resolve("TCS") == "TCS.NS" and seen[0]["region"] == "IN"
    monkeypatch.setattr(config, "DEFAULT_COUNTRY_CODE", "1")
    assert finance._resolve("TCS") == "TCS"                  # in the US it's the US ticker, no search needed


def test_a_company_on_both_indian_exchanges_gets_the_nse_price(monkeypatch):
    monkeypatch.setattr(finance, "_get_json", lambda u, p=None: {"quotes": [
        {"symbol": "INFY.BO", "quoteType": "EQUITY"}, {"symbol": "INFY.NS", "quoteType": "EQUITY"}]})
    assert finance._resolve("Infosys") == "INFY.NS"


def test_the_india_watchlist_has_no_retired_tickers():
    assert not {"TATAMOTORS.NS", "ZOMATO.NS"} & set(finance.INDIA_WATCH)


def test_the_second_yahoo_host_is_tried_when_the_first_refuses(monkeypatch):
    hit = []
    def get(url, **k):
        hit.append(url.split("/")[2])
        if "query1" in url:
            raise RuntimeError("429 Too Many Requests")
        return NS(json=lambda: {"ok": 1})
    monkeypatch.setattr(finance, "http_get_with_retry", get)
    assert finance._get_json("https://query1.finance.yahoo.com/v8/finance/chart/AAPL") == {"ok": 1}
    assert hit == ["query1.finance.yahoo.com", "query2.finance.yahoo.com"]
    assert "Mozilla/5.0 (Macintosh" in finance._HDR["User-Agent"]


def test_no_data_tells_the_model_not_to_guess(monkeypatch):
    monkeypatch.setattr(finance, "_get_json", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("403 Forbidden")))
    out = finance.stock_quote("RELIANCE.NS")
    assert "403" in out and "do NOT give prices" in out
    out = finance.market_movers()
    assert out.startswith("ERROR") and "403" in out and "do NOT give prices" in out


def test_the_market_means_the_users_own_market(monkeypatch):
    asked = []
    def get(url, params=None):
        sym = url.rsplit("/", 1)[-1]
        asked.append(sym)
        return _chart(sym, [100.0] * 25 + [100.0, 101.0], 101.0)
    monkeypatch.setattr(finance, "_get_json", get)
    out = finance.market_movers()
    assert "INDIA market" in out and "^NSEI" in asked and "AAPL" not in asked
    monkeypatch.setattr(config, "MARKET", "us")
    asked.clear()
    finance.market_movers()
    assert "AAPL" in asked and "^NSEI" not in asked


def test_companies_that_cant_be_read_are_counted(monkeypatch):
    def get(url, params=None):
        sym = url.rsplit("/", 1)[-1]
        if sym in ("TCS.NS", "ITC.NS"):
            raise RuntimeError("404")
        return _chart(sym, [100.0] * 25 + [100.0, 101.0], 101.0)
    monkeypatch.setattr(finance, "_get_json", get)
    assert "2 of them couldn't be read" in finance.market_movers("india")


# ------------------------------------------------------------ never prices from memory

def msg(content=None, calls=None):
    m = {"content": content}
    if calls:
        m["tool_calls"] = calls
    return {"choices": [{"message": m}]}


def call(name, args, id="c1"):
    return {"id": id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def test_market_figures_from_memory_are_looked_up_instead(monkeypatch):
    monkeypatch.setattr(finance, "_get_json", lambda u, p=None: _chart("^NSEI", [100.0] * 25 + [24000.0], 24120.0,
                                                                       name="NIFTY 50"))
    a = Agent(None)
    sent = []
    replies = iter([msg("The Nifty is at 22,450 points, up 0.8% today."),          # from memory: wrong
                    msg(calls=[call("stock_quote", {"symbols": "nifty"})]),
                    msg("The Nifty 50 is at 24,120, up half a percent today.")])
    a._chat_openai = lambda n, p: sent.append(p) or next(replies)
    out = a.run("how is the nifty doing")
    assert out == "The Nifty 50 is at 24,120, up half a percent today."
    assert "stock_quote" in a.turn_tools and "called no market tool" in sent[1]["messages"][-1]["content"]
    assert [h["content"] for h in a.history if h["role"] == "assistant"] == [out]   # the made-up answer is gone


def test_if_it_still_guesses_it_says_it_couldnt_get_live_data(monkeypatch):
    a = Agent(None)
    a._chat_openai = lambda n, p: msg("Reliance is trading at ₹2,950 right now.")
    out = a.run("what is the share price of reliance")
    assert "couldn't get live market data" in out and "2,950" not in out
    assert a.history[-1]["content"] == out


def test_a_real_lookup_is_left_alone():
    a = Agent(None)
    a.turn_tools = {"stock_quote"}
    assert not a._market_guess("how is the stock market", "The Nifty is up 1.2% today.")
    a.turn_tools = set()
    assert not a._market_guess("what's the time", "It's 4:30 PM.")
    assert not a._market_guess("how is the stock market", "I'll check that now.")


@pytest.mark.parametrize("said", ["how is the stock market today", "what's the sensex at", "price of gold",
                                  "how much is bitcoin", "is the dow up", "how is the s&p doing"])
def test_market_questions_bring_in_the_market_tools(said):
    names = {t["name"] for t in Agent(None)._tools_for(said)}
    assert {"stock_quote", "market_movers"} <= names
