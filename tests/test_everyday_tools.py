"""Jarvis for everyday requests, not only the stock market: timers and alarms, the calendar, weather, conversions,
the Mac itself, clipboard, screenshots, typing, directions, moving files, charts of any numbers and phone alerts.
A long list of things people actually say checks that each one reaches a tool that can do it."""
import json
import os
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

os.environ.setdefault("ASSISTANT_HOME", tempfile.mkdtemp())
for k in ("ANTHROPIC_API_KEY", "GROQ_API_KEY"):
    os.environ.pop(k, None)

import pytest  # noqa: E402

from assistant import analysis, brain, config, everyday, macos, store, tools  # noqa: E402
from assistant.brain import Agent  # noqa: E402
from assistant.safety import Approvals  # noqa: E402


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for t in ("todos", "memories", "meta"):
        store.execute(f"DELETE FROM {t}")
    asked = []
    ap = Approvals(lambda *a: None)
    ap.interactive_confirm = lambda d: asked.append(d) or True
    tools.SERVICES.approvals = ap
    monkeypatch.setattr(config, "GROQ_API_KEY", "x")
    monkeypatch.setattr(config, "OPEN_CHARTS", "0")
    brain._COOLDOWN.clear()
    yield asked
    everyday.cancel_timer(0)


class _R:
    def __init__(s, body):
        s.status_code, s._b, s.headers, s.text = 200, body, {}, json.dumps(body)
    def json(s): return s._b
    def raise_for_status(s): pass


# ------------------------------------------------------------ everyday requests reach a tool that can do them

EVERYDAY = [
    # timers and alarms
    ("set a timer for 10 minutes", "set_timer"),
    ("timer 5 mins for the tea", "set_timer"),
    ("wake me up at 6:30 tomorrow", "set_timer"),
    ("set an alarm for 7 am", "set_timer"),
    ("how long is left on my timer", "list_timers"),
    ("cancel the alarm", "cancel_timer"),
    ("remind me in 20 minutes to check the oven", "set_timer"),
    # calendar
    ("what's on my calendar today", "calendar_events"),
    ("do I have any meetings tomorrow", "calendar_events"),
    ("am I free at 3", "calendar_events"),
    ("what does my week look like", "calendar_events"),
    ("put lunch with Ravi on my calendar for Friday at 1", "add_calendar_event"),
    ("add a dentist appointment next Tuesday at 10", "add_calendar_event"),
    # weather
    ("what's the weather like", "get_weather"),
    ("will it rain today", "get_weather"),
    ("do I need an umbrella", "get_weather"),
    ("how hot is it in Hyderabad", "get_weather"),
    ("weather in Bangalore this weekend", "get_weather"),
    # conversions and maths
    ("convert 100 dollars to rupees", "convert"),
    ("how many miles is 10 km", "convert"),
    ("what is 72 fahrenheit in celsius", "convert"),
    ("5 feet 8 inches in cm", "convert"),
    ("how many grams in a cup of flour", "convert"),
    ("what's 18 percent of 2450", "calculate"),
    ("what's the euro exchange rate", "convert"),
    # the Mac itself
    ("how much battery do I have", "system_status"),
    ("am I connected to wifi", "system_status"),
    ("how much disk space is left", "system_status"),
    ("mute the mac", "system_control"),
    ("make the screen brighter", "system_control"),
    ("turn on dark mode", "system_control"),
    ("lock my laptop", "system_control"),
    ("turn the volume down", "system_control"),
    ("turn off wifi", "system_control"),
    # clipboard, screenshots, typing
    ("what did I just copy", "clipboard_read"),
    ("read my clipboard", "clipboard_read"),
    ("copy that to the clipboard", "clipboard_write"),
    ("take a screenshot", "take_screenshot"),
    ("grab a screen shot of this window", "take_screenshot"),
    ("type hello everyone into this chat", "type_text"),
    ("write that into the document", "type_text"),
    # directions
    ("directions to the airport", "directions"),
    ("how do I get to Charminar", "directions"),
    ("navigate to Inorbit mall", "directions"),
    ("how far is Gachibowli from here", "directions"),
    # files
    ("move my resume to the documents folder", "move_file"),
    ("rename the invoice to march invoice", "move_file"),
    ("find my resume", "find_files"),
    ("open the budget on my desktop", "open_file"),
    # charts of anything
    ("make a chart of my spending 1200 900 1500 for jan feb mar", "make_chart"),
    ("plot my marks maths 80 science 92 english 75", "make_chart"),
    ("draw a graph of my steps this week", "make_chart"),
    # phone alerts
    ("send this to my phone", "notify_phone"),
    ("ping me on my mobile when it's done", "notify_phone"),
    # things that already worked, still working alongside the new ones
    ("play some music", "music_control"),
    ("what's the latest news", "news_search"),
    ("search the web for cheap flights to Goa", "web_search"),
    ("remind me to call amma at 6", "add_todo"),
    ("check my email", "check_mail"),
    ("send hi to Ramya", "whatsapp_send"),
    ("how is the stock market", "market_analysis"),
    ("open spotify", "open_app"),
    ("what time is it", "get_time"),
]


@pytest.mark.parametrize("said,tool", EVERYDAY)
def test_an_everyday_request_reaches_its_tool(said, tool):
    assert tool in {t["name"] for t in Agent(None)._tools_for(said)}, f"{said!r} was not offered {tool}"


def test_the_list_is_long_and_covers_every_new_tool():
    new = {"set_timer", "list_timers", "cancel_timer", "calendar_events", "add_calendar_event", "get_weather", "convert",
           "system_status", "system_control", "clipboard_read", "clipboard_write", "take_screenshot", "type_text",
           "directions", "move_file", "make_chart", "notify_phone"}
    assert len(EVERYDAY) >= 60 and new <= {t for _, t in EVERYDAY} and new <= set(tools.TOOLS)


def test_the_brain_is_told_to_say_plainly_when_it_cant():
    assert "When no tool can do what they ask" in brain.SYSTEM and "nearest thing" in brain.SYSTEM


def test_things_that_change_or_speak_for_you_ask_first():
    for name in ("type_text", "move_file", "add_calendar_event", "whatsapp_send", "send_email"):
        assert tools.TOOLS[name]["risky"], name
    for name in ("set_timer", "get_weather", "convert", "system_status", "clipboard_read", "directions"):
        assert not tools.TOOLS[name]["risky"], name


# ------------------------------------------------------------ timers and alarms

def test_a_timer_rings_and_is_spoken(monkeypatch):
    said = []
    monkeypatch.setattr(tools.SERVICES, "notify", lambda t, m: said.append((t, m)), raising=False)
    out = everyday.set_timer(minutes=0.001, label="tea")
    assert out.startswith("Timer 1 set for") or "set for" in out
    for _ in range(100):
        if said:
            break
        time.sleep(0.02)
    assert said == [("Timer", "tea")]
    assert everyday.list_timers() == "No timers or alarms running."


def test_timers_can_be_listed_and_cancelled():
    everyday.set_timer(minutes=10, label="pasta")
    everyday.set_timer(minutes=25)
    listed = everyday.list_timers()
    assert "pasta" in listed and "25 minute" in listed
    n = int(listed.split("#")[1].split()[0])
    assert "pasta" in everyday.cancel_timer(n)
    assert "pasta" not in everyday.list_timers()
    assert "Cancelled" in everyday.cancel_timer(0) and everyday.list_timers() == "No timers or alarms running."


def test_an_alarm_is_at_the_next_such_time():
    out = everyday.set_timer(at="6:30 am", label="wake up")
    t = next(iter(everyday._TIMERS.values()))["at"]
    assert (t.hour, t.minute) == (6, 30) and datetime.now() < t <= datetime.now() + timedelta(days=1)
    assert "wake up" in out and "Alarm" in out
    assert everyday._when(None, "18:45").hour == 18 and everyday._when(None, "12 am").hour == 0


def test_a_timer_with_no_length_asks():
    with pytest.raises(tools.NeedsInfo):
        everyday.set_timer()
    with pytest.raises(tools.NeedsInfo):
        everyday.set_timer(at="soonish")
    assert everyday._length(0.5) == "30 second" and everyday._length(90) == "1 hour 30 minute"


# ------------------------------------------------------------ calendar

def test_calendar_reads_events_in_order(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "osascript", lambda *a, **k:
                        "2026-12-16T15:00:00\tStandup\tWork\n2026-12-16T09:30:00\tGym\tHome\n")
    out = everyday.calendar_events(2)
    assert out.index("Gym") < out.index("Standup") and "9:30 AM" in out and "(Work)" in out


def test_an_empty_calendar_says_so(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "osascript", lambda *a, **k: "")
    assert everyday.calendar_events() == "Nothing on the calendar today."


def test_adding_an_event_asks_first_and_passes_the_title_safely(monkeypatch, clean):
    monkeypatch.setattr(macos, "IS_MAC", True)
    got = []
    monkeypatch.setattr(macos, "osascript", lambda script, *args, **k: got.append(args) or "Home")
    out = tools.execute_tool("add_calendar_event", {"title": 'Lunch "with" Ravi', "start": "2026-12-18 13:00"})
    assert clean and "Lunch" in clean[0] and "1:00 PM" in clean[0]            # asked first, saying what and when
    assert got[0][:6] == ('Lunch "with" Ravi', "2026", "12", "18", "13", "0") and "Home" in out


def test_an_event_without_a_proper_start_asks():
    with pytest.raises(tools.NeedsInfo):
        everyday._parse_start("sometime friday")


# ------------------------------------------------------------ weather

def test_weather_for_the_home_city(monkeypatch):
    monkeypatch.setattr(config, "HOME_CITY", "Hyderabad")
    seen = []

    def get(url, params=None, **k):
        seen.append((url, params))
        if "geocoding" in url:
            return _R({"results": [{"name": "Hyderabad", "admin1": "Telangana", "country": "India",
                                    "latitude": 17.38, "longitude": 78.48}]})
        return _R({"current": {"temperature_2m": 24.1, "apparent_temperature": 25, "weather_code": 61,
                               "wind_speed_10m": 9, "relative_humidity_2m": 70},
                   "daily": {"time": ["2026-12-15", "2026-12-16"], "temperature_2m_min": [16, 15],
                             "temperature_2m_max": [28, 27], "precipitation_probability_max": [60, 10],
                             "weather_code": [61, 1]}})
    monkeypatch.setattr(everyday, "http_get_with_retry", get)
    out = everyday.get_weather()
    assert seen[0][1]["name"] == "Hyderabad"
    assert "24.1°C" in out and "light rain" in out and "Today: 16-28°C" in out and "rain chance 60%" in out


def test_weather_with_no_city_asks(monkeypatch):
    monkeypatch.setattr(config, "HOME_CITY", "")
    with pytest.raises(tools.NeedsInfo):
        everyday.get_weather()


# ------------------------------------------------------------ conversions

@pytest.mark.parametrize("amount,a,b,want", [
    (10, "km", "miles", "6.214"),
    (72, "fahrenheit", "celsius", "22.2"),
    (2, "kg", "pounds", "4.409"),
    (1, "cup", "ml", "240"),
    (5, "feet", "cm", "152.4"),
    (100, "kmh", "mph", "62.14"),
])
def test_unit_conversions(amount, a, b, want):
    assert want in everyday.convert(amount, a, b)


def test_units_that_dont_mix_are_refused_plainly():
    assert "different things" in everyday.convert(5, "kg", "km")


def test_currency_uses_todays_rate(monkeypatch):
    seen = []
    monkeypatch.setattr(everyday, "http_get_with_retry", lambda url, params=None, **k: seen.append(params) or
                        _R({"date": "2026-12-15", "rates": {"INR": 8512.0}}))
    out = everyday.convert(100, "dollars", "rupees")
    assert seen[0]["from"] == "USD" and seen[0]["to"] == "INR" and "8,512.00 INR" in out and "2026-12-15" in out


# ------------------------------------------------------------ the Mac itself

def test_mac_only_tools_say_so_elsewhere(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", False)
    out = tools.execute_tool("system_control", {"action": "mute"})
    assert "only works on a Mac" in out


def test_system_controls_run_the_right_thing(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    ran = []
    monkeypatch.setattr(macos, "osascript", lambda s, *a, **k: ran.append(s) or "")
    monkeypatch.setattr(everyday.subprocess, "run", lambda cmd, **k: ran.append(cmd) or NS(returncode=0, stderr=""))
    assert everyday.system_control("mute") == "Muted." and "muted true" in ran[-1]
    assert everyday.system_control("dark_mode_on") == "Dark mode on." and "dark mode to true" in ran[-1]
    assert everyday.system_control("lock_screen") == "Screen locked." and ran[-1] == ["pmset", "displaysleepnow"]


def test_a_blocked_control_says_how_to_allow_it(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)

    def no(*a, **k):
        raise RuntimeError("System Events got an error: osascript is not allowed to send keystrokes. (1002)")
    monkeypatch.setattr(macos, "osascript", no)
    assert "Accessibility" in everyday.system_control("brightness_up")


def test_system_status_reads_battery_and_wifi(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    out = {"pmset": "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t83%; discharging; 4:12 remaining present: true",
           "networksetup": "Current Wi-Fi Network: Home-5G"}
    monkeypatch.setattr(everyday, "_sh", lambda *cmd, **k: out[cmd[0]])
    monkeypatch.setattr(macos, "osascript", lambda *a, **k: "40")
    s = everyday.system_status()
    assert "Battery 83%, discharging, 4:12 remaining" in s and "Wi-Fi: Home-5G" in s and "Volume 40%" in s and "GB free" in s


# ------------------------------------------------------------ clipboard, screenshots, typing

def test_clipboard_round_trip(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    board = {}
    monkeypatch.setattr(everyday.subprocess, "run",
                        lambda cmd, input=None, **k: (input is not None and board.update(v=input)) or NS(returncode=0, stdout=board.get("v", ""), stderr=""))
    assert "Copied" in everyday.clipboard_write("hello")
    assert everyday.clipboard_read() == "hello"


def test_a_screenshot_goes_to_the_desktop(monkeypatch, tmp_path):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(everyday.Path, "home", lambda: tmp_path)
    (tmp_path / "Desktop").mkdir()
    monkeypatch.setattr(everyday.subprocess, "run", lambda cmd, **k: Path(cmd[-1]).write_bytes(b"png") or NS(returncode=0))
    out = everyday.take_screenshot()
    assert out.startswith("Screenshot saved to your Desktop") and list((tmp_path / "Desktop").glob("Screenshot*.png"))


def test_typing_asks_first_and_types_the_exact_words(monkeypatch, clean):
    monkeypatch.setattr(macos, "IS_MAC", True)
    typed = []
    monkeypatch.setattr(macos, "osascript", lambda s, *a, **k: typed.append(a) or "Notes")
    out = tools.execute_tool("type_text", {"text": "see you at 5"})
    assert clean and "see you at 5" in clean[0] and ("see you at 5",) in typed and "Notes" in out


def test_typing_is_not_done_without_a_yes(monkeypatch, clean):
    monkeypatch.setattr(macos, "IS_MAC", True)
    tools.SERVICES.approvals.interactive_confirm = lambda d: clean.append(d) and False
    typed = []
    monkeypatch.setattr(macos, "osascript", lambda s, *a, **k: typed.append(a) or "Notes")
    assert "did not approve" in tools.execute_tool("type_text", {"text": "hi"}) and typed == []


# ------------------------------------------------------------ directions and files

def test_directions_open_maps(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    opened = []
    monkeypatch.setattr(everyday.subprocess, "run", lambda cmd, **k: opened.append(cmd) or NS(returncode=0))
    out = everyday.directions("Charminar, Hyderabad", mode="walk")
    assert opened[0][0] == "open" and "daddr=Charminar%2C%20Hyderabad" in opened[0][1] and "dirflg=w" in opened[0][1]
    assert "walking directions to Charminar" in out


def test_moving_a_file_asks_and_stays_in_the_home_folder(monkeypatch, clean, tmp_path):
    monkeypatch.setattr(everyday.Path, "home", lambda: tmp_path)
    (tmp_path / "Downloads").mkdir()
    (tmp_path / "Documents").mkdir()
    (tmp_path / "Downloads" / "resume.pdf").write_text("cv")
    out = tools.execute_tool("move_file", {"source": str(tmp_path / "Downloads/resume.pdf"),
                                            "destination": str(tmp_path / "Documents")})
    assert clean and "resume.pdf" in clean[0] and (tmp_path / "Documents/resume.pdf").exists() and "Moved" in out
    assert "home folder" in tools.execute_tool("move_file", {"source": str(tmp_path / "Documents/resume.pdf"),
                                                              "destination": "/etc"})
    assert "hidden" in tools.execute_tool("move_file", {"source": str(tmp_path / "Documents/resume.pdf"),
                                                         "destination": str(tmp_path / ".ssh")})


def test_moving_never_overwrites(monkeypatch, tmp_path):
    monkeypatch.setattr(everyday.Path, "home", lambda: tmp_path)
    (tmp_path / "a.txt").write_text("1")
    (tmp_path / "b.txt").write_text("2")
    assert "already there" in everyday.move_file(str(tmp_path / "a.txt"), str(tmp_path / "b.txt"))
    assert (tmp_path / "b.txt").read_text() == "2"


# ------------------------------------------------------------ charts of anything

def test_a_chart_of_any_numbers(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "HOME", tmp_path)
    out = everyday.make_chart("My spending", ["Jan", "Feb", "Mar"], {"Spending": [1200, 900, 1500]})
    page = next((tmp_path / "charts").glob("chart-*.html")).read_text()
    assert "<svg" in page and "My spending" in page and page.count("<rect") >= 3
    assert "highest Mar (1500)" in out and "lowest Feb (900)" in out and "total 3600" in out


def test_a_line_chart_with_two_series(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "HOME", tmp_path)
    everyday.make_chart("Steps", ["Mon", "Tue", "Wed"], {"Me": [4000, 8000, 6000], "Goal": [7000, 7000, 7000]}, "line")
    page = next((tmp_path / "charts").glob("chart-*.html")).read_text()
    assert page.count("<polyline") == 2 and "Goal" in page


def test_a_chart_with_bad_numbers_says_so():
    assert everyday.make_chart("x", ["a"], {"s": ["lots"]}).startswith("ERROR")
    assert everyday.make_chart("x", ["a", "b"], {"s": [1]}).startswith("ERROR")


def test_market_charts_still_save_as_before(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "HOME", tmp_path)
    path = analysis._save_and_open("<html></html>", "india")
    assert Path(path).name.startswith("market-india-")


# ------------------------------------------------------------ phone alerts

def test_phone_alerts_explain_setup_when_off(monkeypatch):
    monkeypatch.setattr(config, "NTFY_TOPIC", "")
    assert "ntfy" in everyday.notify_phone("hi") and everyday.push_to_phone("t", "m") is False


def test_phone_alerts_post_to_the_topic(monkeypatch):
    import httpx
    monkeypatch.setattr(config, "NTFY_TOPIC", "jarvis-x7k2")
    monkeypatch.setattr(config, "NTFY_SERVER", "https://ntfy.sh")
    sent = []
    monkeypatch.setattr(httpx, "post", lambda url, content=None, headers=None, **k: sent.append((url, content, headers))
                        or NS(raise_for_status=lambda: None), raising=False)
    assert everyday.notify_phone("Pasta's ready", "Timer") == "Sent to your phone."
    assert sent == [("https://ntfy.sh/jarvis-x7k2", "Pasta's ready".encode(), {"Title": "Timer"})]


# ------------------------------------------------------------ the brain, end to end

def test_a_timer_request_is_answered_from_the_tool(monkeypatch):
    import httpx
    calls = []

    def post(url, json, **kw):
        calls.append({t["function"]["name"] for t in json["tools"]})
        return _R({"choices": [{"message": {"content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "set_timer",
                                                         "arguments": '{"minutes": 10, "label": "pasta"}'}}]}}]})
    monkeypatch.setattr(httpx, "post", post)
    out = Agent(None).run("set a timer for 10 minutes for the pasta")
    assert "set_timer" in calls[0] and len(calls) == 1          # one model call: the tool's own words are the reply
    assert "10 minute" in out and "pasta" in out


def test_claiming_a_timer_that_wasnt_set_is_caught():
    a = Agent(None)
    a.turn_tools = a.turn_done = set()
    assert a._false_claim("Done, your timer is set for 10 minutes.")
    a.turn_tools = a.turn_done = {"set_timer"}
    assert not a._false_claim("Done, your timer is set for 10 minutes.")
