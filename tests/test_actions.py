from types import SimpleNamespace as NS

import pytest

from assistant import actions, config, macos


@pytest.fixture
def ran(monkeypatch):
    calls = []

    def run(cmd, timeout=15):
        calls.append(cmd)
        bad = cmd[:2] == ["open", "-a"] and cmd[2] == "Fooapp"
        return NS(returncode=1 if bad else 0, stdout="", stderr="")
    monkeypatch.setattr(actions, "_run", run)
    return calls


def test_open_an_app_a_site_and_a_folder(ran):
    assert actions.open_target("Notes").ok and ran[-1] == ["open", "-a", "Notes"]
    assert actions.open_target("github.com.").text == "Opened github.com in your default browser."
    assert ran[-1] == ["open", "https://github.com"]
    assert actions.open_target("the downloads folder").ok and ran[-1][1].endswith("Downloads")
    r = actions.open_target("Fooapp")
    assert not r.ok and "no app called Fooapp" in r.text


def test_search_opens_the_results_page_when_it_cant_type(ran):
    r = actions.search("TTD darshan tickets", "youtube")
    assert r.ok and ran[-1][-1] == "https://www.youtube.com/results?search_query=TTD+darshan+tickets"


def test_a_search_is_typed_letter_by_letter_and_stops_if_you_switch_apps(monkeypatch, ran):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "accessibility_ok", lambda *a, **k: True)
    monkeypatch.setattr(config, "TYPE_DELAY", 0.0)
    pressed = []

    def osascript(script, *args, timeout=None):
        if not args:
            return "Google Chrome"
        pressed.append(args[1])
        return "ok"
    monkeypatch.setattr(macos, "osascript", osascript)
    assert actions.type_in_browser("Google Chrome", "TTD") is True
    assert pressed == ["newtab", "T", "T", "D", "return"]
    pressed.clear()
    monkeypatch.setattr(macos, "osascript", lambda s, *a, timeout=None: "Google Chrome" if not a else
                        ("moved:Notes" if a[1] == "D" else (pressed.append(a[1]) or "ok")))
    assert actions.type_in_browser("Google Chrome", "TTD") is False
    assert pressed == ["newtab", "T", "T"]


PAGE = "The special entry darshan tickets for March open on 20 December at 10 AM. " * 5


def test_read_opens_the_best_page_and_brings_its_text_back(monkeypatch, ran):
    monkeypatch.setattr(actions, "web_results", lambda q, n=6: [
        {"title": "Video", "href": "https://www.youtube.com/watch?v=1", "body": "a video"},
        {"title": "TTD", "href": "https://tirumala.org/", "body": "official"},
        {"title": "News", "href": "https://news.example.com/ttd", "body": "release on the 20th"}])
    monkeypatch.setattr(actions, "page_text", lambda url: PAGE)
    r = actions.read("TTD darshan March")
    assert r.ok and r.look and r.text.startswith("Read https://tirumala.org/.")
    assert "20 December at 10 AM" in r.text and "news.example.com" in r.text


def test_read_moves_on_when_a_page_cant_be_read(monkeypatch, ran):
    monkeypatch.setattr(actions, "web_results", lambda q, n=6: [
        {"title": "A", "href": "https://a.example/", "body": ""}, {"title": "B", "href": "https://b.example/", "body": ""}])

    def page(url):
        if "a.example" in url:
            raise RuntimeError("403")
        return PAGE
    monkeypatch.setattr(actions, "page_text", page)
    r = actions.read("x")
    assert r.text.startswith("Read https://b.example/. Couldn't read: a.example (RuntimeError).")


def test_read_with_no_page_gives_the_results(monkeypatch, ran):
    monkeypatch.setattr(actions, "web_results", lambda q, n=6: [{"title": "A", "href": "https://a.example/",
                                                                 "body": "the snippet"}])
    monkeypatch.setattr(actions, "page_text", lambda url: "blocked")
    r = actions.read("x")
    assert r.ok and r.look and "the snippet" in r.text and "Couldn't read the pages" in r.text


def test_read_never_opens_the_browser(monkeypatch, ran):
    """Dec 19: "When I said open the Chrome, only it should open." Looking things up happens in the background."""
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(actions, "web_results", lambda q, n=6: [{"title": "T", "href": "https://tirumala.org/", "body": ""}])
    monkeypatch.setattr(actions, "page_text", lambda url: PAGE)
    assert actions.read("TTD darshan").ok and ran == []


def test_news_reads_headlines_with_sources_and_the_top_article(monkeypatch, ran):
    monkeypatch.setattr(actions, "_ddg_news", lambda q, n: [
        {"title": "Sensex rises 400 points", "href": "https://economictimes.com/a", "body": "Banks lead",
         "source": "Economic Times", "date": "2026-12-19T06:00"},
        {"title": "Nifty above 26,000", "href": "https://moneycontrol.com/b", "body": "", "source": "Moneycontrol", "date": ""}])
    monkeypatch.setattr(actions, "page_text", lambda url, limit=6000: "Full story about the Sensex today. " * 10)
    r = actions.read("latest stock market updates")
    assert r.ok and r.text.startswith("Latest headlines for latest stock market updates:")
    assert "Sensex rises 400 points (Economic Times, 2026-12-19T06:00): Banks lead" in r.text
    assert "Top article (https://economictimes.com/a)" in r.text


def test_news_falls_back_to_google_news_then_a_plain_search(monkeypatch):
    monkeypatch.setattr(actions, "_ddg_news", lambda q, n: [])
    monkeypatch.setattr(actions, "_google_news", lambda q, n: [{"title": "Markets today", "href": "https://news.google.com/x",
                                                                "body": "", "source": "Mint", "date": "Sat"}])
    assert actions.news_results("stock market")[0]["source"] == "Mint"
    monkeypatch.setattr(actions, "_google_news", lambda q, n: (_ for _ in ()).throw(RuntimeError("blocked")))
    monkeypatch.setattr(actions, "_ddg_text", lambda q, n: [{"title": "A", "href": "https://a.example/", "body": ""}])
    assert actions.news_results("stock market")[0]["title"] == "A"


def test_an_empty_search_tries_other_backends_then_news(monkeypatch):
    calls = []

    class D:
        def text(self, q, max_results=6, backend="auto"):
            calls.append(backend)
            return [{"title": "B", "href": "https://b.example/", "body": ""}] if backend == "bing" else []

        def news(self, q, max_results=6):
            return []
    import sys
    import types
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=D))
    assert actions.web_results("x")[0]["title"] == "B" and calls == ["auto", "duckduckgo", "bing"]


def test_read_a_given_address(monkeypatch, ran):
    monkeypatch.setattr(actions, "web_results", lambda q, n=6: pytest.fail("no search for an address"))
    monkeypatch.setattr(actions, "page_text", lambda url: PAGE)
    assert actions.read("tirumala.org").text.startswith("Read https://tirumala.org.")


def test_keys(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "accessibility_ok", lambda *a, **k: True)
    scripts = []
    monkeypatch.setattr(macos, "osascript", lambda s, *a, **k: scripts.append(s) or "")
    actions.press(["cmd", "t"])
    actions.press(["return"])
    actions.press(["cmd", "shift", "left"])
    assert scripts == ['tell application "System Events" to keystroke "t" using {command down}',
                       'tell application "System Events" to key code 36',
                       'tell application "System Events" to key code 123 using {command down, shift down}']
    assert not actions.press(["cmd", "shift"]).ok


def test_typing_needs_accessibility(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "accessibility_ok", lambda *a, **k: False)
    r = actions.type_text("hi")
    assert not r.ok and "Accessibility" in r.text


def test_whatsapp_types_and_leaves_enter_to_you(monkeypatch, ran):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "accessibility_ok", lambda *a, **k: True)
    monkeypatch.setattr(config, "WHATSAPP_AUTO_SEND", False)
    scripts = []
    monkeypatch.setattr(macos, "osascript", lambda s, *a, **k: scripts.append((s, a)) or "typed")
    r = actions.whatsapp("Ramya", "Hi")
    assert r.ok and "press Enter" in r.text
    assert scripts[0][1] == ("Ramya", "Hi") and len(scripts) == 1


def test_whatsapp_auto_send_presses_enter(monkeypatch, ran):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "accessibility_ok", lambda *a, **k: True)
    monkeypatch.setattr(config, "WHATSAPP_AUTO_SEND", True)
    scripts = []
    monkeypatch.setattr(macos, "osascript", lambda s, *a, **k: scripts.append(s) or "typed")
    assert "Sent" in actions.whatsapp("Ramya", "Hi").text and "key code 36" in scripts[-1]


# ---------------------------------------------------------------- Dec 21 run: Chrome, Safari, WhatsApp

@pytest.fixture
def mac_with(monkeypatch, ran):
    """A Mac with these browsers installed."""
    def make(*apps):
        monkeypatch.setattr(macos, "IS_MAC", True)
        monkeypatch.setattr(actions, "installed", lambda app: app in apps)
        monkeypatch.setattr(actions, "type_in_browser", lambda app, q: False)
        return ran
    return make


def test_chrome_means_google_chrome(ran):
    assert actions.app_name("Chrome") == "Google Chrome"
    assert actions.app_name("chrome browser") == "Google Chrome"
    actions.open_target("Chrome")
    assert ran[-1] == ["open", "-a", "Google Chrome"]


def test_search_uses_the_browser_he_names(mac_with):
    ran = mac_with("Safari", "Google Chrome")
    r = actions.search("Nifty", browser=actions.browser_named("Open Safari and search for Nifty"))
    assert ran[-1][:3] == ["open", "-a", "Safari"] and r.text == "Searched for Nifty in Safari."


def test_the_reply_names_the_browser_really_used(mac_with):
    ran = mac_with("Safari")                                    # no Chrome on this Mac
    assert actions.search("Nifty").text == "Searched for Nifty in Safari."
    r = actions.search("Nifty", browser="Google Chrome")
    assert r.text.startswith("Google Chrome isn't installed, so I used Safari.")
    ran = mac_with()
    assert actions.search("Nifty").text == "Searched for Nifty in your default browser."


def test_whatsapp_script_reads_the_front_app_into_a_variable_first():
    # `if name of first process whose frontmost is true is not "WhatsApp"` failed with error -1700 on Dec 21.
    assert "whose frontmost is true is not" not in actions._WHATSAPP
    assert "set front to" not in actions._FRONT_THEN          # `front` is an AppleScript word


def test_a_failed_whatsapp_script_says_nothing_was_sent(monkeypatch, ran):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "accessibility_ok", lambda *a, **k: True)

    def boom(*a, **k):
        raise RuntimeError("execution error: -1700")
    monkeypatch.setattr(macos, "osascript", boom)
    r = actions.whatsapp("Ramya", "hi")
    assert not r.ok and "nothing was sent" in r.text
