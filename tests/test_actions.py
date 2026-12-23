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
    monkeypatch.setattr(macos, "osascript", lambda s, *a, **k: "" if "frontmost" in s else scripts.append(s) or "")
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


def test_whatsapp_scripts_read_the_front_app_into_a_variable_first():
    # `if name of first process whose frontmost is true is not "WhatsApp"` failed with error -1700 on Dec 21.
    for script in (actions._WA_SEARCH, actions._WA_OPEN, actions._WA_STATE, actions._WA_TYPE):
        assert "whose frontmost is true is not" not in script
    assert "set front to" not in actions._FRONT_THEN          # `front` is an AppleScript word


def test_a_failed_whatsapp_script_says_nothing_was_sent(monkeypatch, ran):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "accessibility_ok", lambda *a, **k: True)

    def boom(*a, **k):
        raise RuntimeError("execution error: -1700")
    monkeypatch.setattr(macos, "osascript", boom)
    r = actions.whatsapp("Ramya", "hi")
    assert not r.ok and "nothing was sent" in r.text


# ---------------------------------------------------------------- Dec 22 run: the chat never opened

class FakeWhatsApp:
    """WhatsApp on a Mac, seen through osascript: which way of opening the top result works, and what the screen
    then shows. Records every script it was given."""

    def __init__(self, opens_with=("Return",), name_shown=True, box_role="AXTextArea", keeps_text=True,
                 enter_sends=True, click_finds=False):
        self.opens_with, self.name_shown, self.box_role = opens_with, name_shown, box_role
        self.click_finds = click_finds or actions.CLICK_WAY in opens_with
        self.keeps_text, self.enter_sends = keeps_text, enter_sends
        self.open, self.box, self.calls = False, "", []

    def __call__(self, script, *args, **kw):
        if script == actions._WA_SEARCH:
            self.calls.append(("search", args))
            return "ok"
        if script == actions._WA_TYPE:
            self.calls.append(("type", args))
            if self.open and self.keeps_text:
                self.box += args[0]
            return "ok"
        if script == actions._WA_STATE:
            self.calls.append(("look", args))
            if not self.open:          # Dec 22: the name in the search results, the cursor still in the search box
                return "front=WhatsApp\nrole=AXTextField\ndesc=Search\nhint=Search\nhits=0\nvalue=" + args[0]
            hits = 1 if self.name_shown else 0
            return (f"front=WhatsApp\nrole={self.box_role}\ndesc=\nhint=Type a message\nhits={hits}\n"
                    f"value={self.box}")
        if script == actions._WA_CLICK:
            self.calls.append(("click", args))
            if not self.click_finds:
                return "none"
            self.open = self.open or actions.CLICK_WAY in self.opens_with
            return "clicked 1"
        if script == actions._WA_ENTER:
            self.calls.append(("enter", args))
            if self.enter_sends:
                self.box = ""
            return ""
        for way, keys in actions.WA_OPEN_WAYS.items():
            if script == actions._WA_OPEN.replace("{keys}", keys):
                self.calls.append(("open", way))
                self.open = self.open or way in self.opens_with
                return "ok"
        raise AssertionError(f"unexpected script: {script[:60]}")

    def did(self, kind):
        return [c for c in self.calls if c[0] == kind]


@pytest.fixture
def whatsapp_mac(monkeypatch, ran):
    def make(**kw):
        monkeypatch.setattr(macos, "IS_MAC", True)
        monkeypatch.setattr(macos, "accessibility_ok", lambda *a, **k: True)
        monkeypatch.setattr(config, "WHATSAPP_AUTO_SEND", kw.pop("auto_send", False))
        fake = FakeWhatsApp(**kw)
        monkeypatch.setattr(macos, "osascript", fake)
        return fake
    return make


def test_the_chat_never_opening_types_nothing_and_says_so(whatsapp_mac, capsys):
    wa = whatsapp_mac(opens_with=())                     # what happened on his Mac on Dec 22
    r = actions.whatsapp("Manvita", "Ok")
    assert not r.ok and "didn't open" in r.text and "Nothing was sent" in r.text
    assert not wa.did("type") and not wa.did("enter")
    assert [c[1] for c in wa.did("open")] == ["Return", "Down then Return"]     # both ways were tried
    out = capsys.readouterr().out
    assert "selected=AXTextField 'Search'" in out           # the log says what it saw


def test_return_opens_the_chat_and_the_message_is_checked_in_the_box(whatsapp_mac):
    wa = whatsapp_mac(opens_with=("Return",))
    r = actions.whatsapp("Manvita", "Ok")
    assert r.ok and "typed in Manvita's chat" in r.text and "press Enter" in r.text and "Sent" not in r.text
    assert wa.box == "Ok" and not wa.did("enter")
    assert [c[1] for c in wa.did("open")] == ["Return"]


def test_down_then_return_is_tried_when_return_alone_does_nothing(whatsapp_mac):
    wa = whatsapp_mac(opens_with=("Down then Return",))
    assert actions.whatsapp("Manvita", "Ok").ok and wa.box == "Ok"


def test_a_chat_without_the_name_on_it_gets_nothing_typed(whatsapp_mac):
    wa = whatsapp_mac(name_shown=False)                  # it opened someone else's chat, or a group
    r = actions.whatsapp("Manvita", "Ok")
    assert not r.ok and "couldn't see Manvita's name" in r.text and not wa.did("type")


def test_a_message_that_doesnt_land_in_the_box_is_not_reported_typed(whatsapp_mac):
    wa = whatsapp_mac(keeps_text=False)
    r = actions.whatsapp("Manvita", "Ok")
    assert not r.ok and "isn't in Manvita's message box" in r.text and not wa.did("enter")


def test_auto_send_presses_enter_only_after_the_check_and_checks_it_went(whatsapp_mac):
    wa = whatsapp_mac(auto_send=True)
    r = actions.whatsapp("Manvita", "Ok")
    assert r.ok and r.text == "Sent the WhatsApp message to Manvita." and len(wa.did("enter")) == 1
    wa = whatsapp_mac(auto_send=True, enter_sends=False)
    r = actions.whatsapp("Manvita", "Ok")
    assert not r.ok and "still in Manvita's box" in r.text
    wa = whatsapp_mac(auto_send=True, opens_with=())
    assert not actions.whatsapp("Manvita", "Ok").ok and not wa.did("enter")


def test_the_screen_check_reads_the_message_box_with_line_breaks():
    st = actions.ChatState(role="AXTextArea", hint="Type a message", hits=1, value="see you\nat 5")
    assert st.box_selected and st.name_shown and st.holds("see you at 5")
    assert not actions.ChatState(role="AXTextField", desc="Search", hits=1).box_selected



# ---------------------------------------------------------------- Dec 22 second run: still no chat after the search

def test_clicking_the_result_is_tried_first_and_opens_the_chat(whatsapp_mac, capsys):
    wa = whatsapp_mac(opens_with=(actions.CLICK_WAY,))
    r = actions.whatsapp("my notes", "Hi")
    assert r.ok and wa.box == "Hi"
    assert wa.calls[0][0] == "search" and wa.calls[1] == ("click", ("my notes",)) and not wa.did("open")
    out = capsys.readouterr().out
    assert "WhatsApp: searched for 'my notes'" in out and "clicked the top result" in out
    assert "chat open on my notes (Click the result)" in out


def test_a_click_that_doesnt_open_it_falls_back_to_the_keys(whatsapp_mac):
    wa = whatsapp_mac(opens_with=("Down then Return",), click_finds=True)
    assert actions.whatsapp("Afzal", "Hi").ok
    assert [c[0] for c in wa.calls if c[0] in ("click", "open")] == ["click", "open", "open"]


def test_nothing_found_to_click_says_so_in_the_log(whatsapp_mac, capsys):
    wa = whatsapp_mac(opens_with=())
    r = actions.whatsapp("Nobody", "Hi")
    assert not r.ok and not wa.did("type")
    assert "no search result starting with 'Nobody'" in capsys.readouterr().out


def test_opening_a_chat_only_types_nothing(whatsapp_mac):
    wa = whatsapp_mac(opens_with=(actions.CLICK_WAY,))
    r = actions.whatsapp("Afzal")
    assert r.ok and r.text == "Opened Afzal's chat in WhatsApp." and not wa.did("type") and not wa.did("enter")
    wa = whatsapp_mac(opens_with=())
    assert not actions.whatsapp("Afzal").ok
