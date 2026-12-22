from assistant.commands import Command, LineParser, Rejected, parse_all, parse_line, quote


def test_each_command():
    cmds = parse_all('say "Opening Chrome."\n'
                     '- open "Google Chrome"\n'
                     'search "TTD darshan tickets" on youtube\n'
                     'read "https://tirumala.org"\n'
                     'whatsapp "Ramya" "Hi, see you at 5"\n'
                     'type "line one\\nline two"\n'
                     'press cmd+t\n'
                     'wait 20000\n'
                     'done "All set"\n')
    assert [(c.verb, c.args) for c in cmds] == [
        ("say", {"text": "Opening Chrome."}),
        ("open", {"target": "Google Chrome"}),
        ("search", {"query": "TTD darshan tickets", "site": "youtube"}),
        ("read", {"target": "https://tirumala.org"}),
        ("whatsapp", {"to": "Ramya", "text": "Hi, see you at 5"}),
        ("type", {"text": "line one\nline two"}),
        ("press", {"keys": ["cmd", "t"]}),
        ("wait", {"ms": 10000}),                                    # capped at 10 seconds
        ("done", {"text": "All set"}),
    ]


def test_a_line_is_ready_the_moment_it_ends():
    p = LineParser()
    assert p.feed('say "Hel') == []
    got = p.feed('lo."\nopen "No')
    assert [c.args for c in got] == [{"text": "Hello."}]
    assert [c.args for c in p.feed('tes"\n')] == [{"target": "Notes"}]


def test_prose_is_kept_aside_and_fences_ignored():
    p = LineParser()
    out = p.feed("Sure, here you go\n```\nsay \"Hi\"\n```\n")
    assert [c.verb for c in out] == ["say"] and p.prose == ["Sure, here you go"]


def test_small_models_without_quotes():
    assert parse_line("say Hello there.").args == {"text": "Hello there."}
    assert parse_line("done").args == {"text": ""}


def test_bad_lines_are_rejected_not_run():
    assert isinstance(parse_line('open "unterminated'), Rejected)
    assert parse_line('whatsapp "Ramya"').args == {"to": "Ramya", "text": ""}     # opens the chat only
    assert isinstance(parse_line('whatsapp "Ramya" ""'), Rejected)
    assert isinstance(parse_line("press banana+cmd"), Rejected)
    assert isinstance(parse_line("wait soon"), Rejected)
    assert parse_line("click 10 20") is None                       # not a Jarvis command: prose
    assert parse_line("Okay.") is None


def test_quote_round_trips():
    text = 'He said "hi"\nthen left \\ ok'
    assert parse_line(f"type {quote(text)}").args["text"] == text


def test_search_defaults_to_google():
    assert parse_line('search "x"').args["site"] == "google"
    assert parse_line('search "x" on mars').args["site"] == "google"
    assert parse_line('search "x" in maps').args["site"] == "maps"
