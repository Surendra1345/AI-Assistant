import pytest

from assistant import config, hotkey, macos, pointer


class _Proc:
    def __init__(self):
        self.lines, self.stdin = [], self

    def poll(self):
        return None

    def write(self, s):
        self.lines.append(s.rstrip("\n"))

    def flush(self):
        pass


def test_pointer_commands_go_one_a_line(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(config, "SHOW_POINTER", True)
    proc = _Proc()
    pointer._state.update(proc=proc, failed="")
    assert pointer.go(100.4, 52.6, "Typing\ninto   Chrome") and pointer.tap(10, 20) and pointer.say("Reading x")
    assert proc.lines == ["go 100 53 Typing into Chrome", "tap 10 20", "say Reading x"]


def test_pointer_off_a_mac_draws_nothing():
    assert pointer.say("x") is False and pointer.point_at("Google Chrome", "x") is False


def test_where_the_pointer_aims():
    assert pointer.spot(("F", 80, 40, 900, 28), "address") == (200, 54)
    assert pointer.spot(("W", 0, 25, 1000, 800), "page") == (300, 265)
    assert pointer.spot(None) is None


def test_the_swift_helpers_keep_freefalls_notice_and_never_move_the_real_mouse():
    for src in (pointer.SOURCE.read_text(), hotkey.SOURCE.read_text()):
        assert "MIT License" in src and "walidboulanouar/freefall" in src
    assert "@MainActor" not in pointer.SOURCE.read_text()
    assert "CGWarpMouseCursorPosition" not in pointer.SOURCE.read_text()


@pytest.mark.parametrize("combo, display", [("ctrl+space", "Control+Space"), ("control+shift+space", "Control+Shift+Space"),
                                            ("option+space", "Option+Space")])
def test_shortcuts(combo, display):
    assert hotkey.parse(combo).display == display


def test_a_bad_shortcut_is_refused():
    with pytest.raises(ValueError):
        hotkey.parse("ctrl+banana")
