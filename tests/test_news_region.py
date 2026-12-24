"""Dec 24: "today's news" came back with Australian local stories (Katherine, NT). He's in Hyderabad."""
import sys
import types

import pytest

from assistant import actions, config


@pytest.mark.parametrize("asked", ["today's news December 24 2026", "today's news", "latest headlines",
                                   "what's the news today", "top news", "news on 24 December 2026"])
def test_plain_news_is_india_news(asked):
    assert actions.news_query(asked) == "India top news today"


@pytest.mark.parametrize("asked", ["Nifty news today", "news about Tirumala tickets", "Australia news today",
                                   "latest AI news"])
def test_news_about_something_stays_as_asked(asked):
    assert actions.news_query(asked) == asked


def test_the_country_can_be_changed(monkeypatch):
    monkeypatch.setattr(config, "NEWS_COUNTRY", "Singapore")
    assert actions.news_query("today's news") == "Singapore top news today"


def test_the_news_search_asks_for_the_region(monkeypatch):
    asked = {}

    class DDGS:
        def news(self, query, region=None, max_results=8):
            asked.update(query=query, region=region)
            return [{"title": "t", "url": "https://example.in/a", "body": "b", "source": "s", "date": "d"}]
    monkeypatch.setitem(sys.modules, "ddgs", types.SimpleNamespace(DDGS=DDGS))
    got = actions.news_results("today's news December 24 2026")
    assert asked == {"query": "India top news today", "region": "in-en"} and got[0]["href"] == "https://example.in/a"
