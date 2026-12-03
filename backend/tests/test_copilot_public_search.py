"""Public search never accepts a destination or attaches platform records."""

import json
from email.message import Message
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPSHandler, ProxyHandler, build_opener
from urllib.response import addinfourl

import pytest
from pydantic import SecretStr

from app.agents.errors import AgentError
from app.copilot import public_search
from app.core.config import Settings


@pytest.mark.parametrize(
    "value",
    [
        "https://example.org/anything",
        "Bearer synthetic-token",
        "我住在某某小区",
        "运行编号 1fcb3796-71d5-43d1-95a9-33e0ab20bc35",
        "[REDACTED]",
        "邮箱 user@example.org",
        "家人手机 13800001234",
        "重庆市测试路99号2栋502室明天天气",
        "123 Example Street weather tomorrow",
        "T13-N010 的运行结果",
        "",
    ],
)
def test_web_rejects_private_input(value):
    with pytest.raises(AgentError) as blocked:
        public_search.validate_query(value)
    assert blocked.value.code == "copilot_web_query_private"


def test_live_topic_with_no_full_search_key_is_not_sent_to_encyclopedia(monkeypatch):
    def unexpected(*_args):
        pytest.fail("Encyclopedia should not be called for weather")

    monkeypatch.setattr(public_search, "_lookup", unexpected)
    question = "明天重庆会下雨吗？"
    assert public_search.scope(question, []) == ("web", question)
    with pytest.raises(AgentError) as unavailable:
        public_search.search(question, Settings(_env_file=None, copilot_web_search_api_key=""))
    assert unavailable.value.code == "copilot_web_realtime_unavailable"


def test_automatic_lookup_keyword_cannot_be_derived_from_a_private_case_or_history():
    assert public_search.candidate("张三患肺癌应该怎么办？") is None
    assert public_search.candidate("我妈今年去哪里做手术") is None
    assert public_search.candidate("工作台今天的运行结果是什么？") is None
    assert public_search.candidate("重庆市测试路99号2栋502室明天天气") is None
    assert public_search.candidate("重庆明天天气") == "重庆明天天气"
    question = public_search.candidate("小狐狸，梅雨一般在什么时候？")
    assert public_search.tool_topic({"topic": "梅雨"}, question) == "梅雨"
    for topic in ("梅雨一般在什么时候", "私有运行编号", "梅雨 张三", "梅雨 /history"):
        with pytest.raises(AgentError) as blocked:
            public_search.tool_topic({"topic": topic}, question)
        assert blocked.value.code == "copilot_tool_forbidden"


def test_search_uses_fixed_endpoints_strips_markup_and_ignores_bad_urls(monkeypatch):
    seen = []

    def fake(request, timeout):
        seen.append(request)
        assert timeout == 5
        if request.host == "zh.wikipedia.org":
            data = {
                "pages": [
                    {"title": "绿茶", "key": "綠茶", "excerpt": "一类<span>茶</span>。"},
                ]
            }
        else:
            data = {
                "web": {
                    "results": [
                        {
                            "title": "公开结果",
                            "url": "https://example.org/page",
                            "description": "<b>摘要</b>",
                        },
                        {"title": "不安全链接", "url": "https://127.0.0.1/page"},
                        {"title": "非 HTTPS", "url": "javascript:alert(1)"},
                        {"title": "带凭据", "url": "https://user:password@example.org/"},
                    ]
                }
            }
        response = BytesIO(json.dumps(data).encode())
        response.status = 200
        response.headers = Message()
        response.headers["Content-Type"] = "application/json; charset=utf-8"
        return response

    monkeypatch.setattr(public_search, "build_opener", lambda *_: SimpleNamespace(open=fake))
    settings = Settings(_env_file=None, copilot_web_search_api_key="")
    provider, rows = public_search.search("绿茶", settings)
    assert provider == "中文维基百科" and rows[0]["text"] == "一类茶。"
    assert not seen[0].has_header("X-subscription-token")
    assert seen[0].full_url.split("?")[0] == public_search.WIKI
    assert parse_qs(urlsplit(seen[0].full_url).query) == {"q": ["绿茶"], "limit": ["4"]}
    with_key = settings.model_copy(update={"copilot_web_search_api_key": SecretStr("control-key")})
    provider, rows = public_search.search("绿茶", with_key)
    assert provider == "Brave Search" and rows == [
        {"title": "公开结果", "url": "https://example.org/page", "text": "摘要"},
    ]
    assert seen[1].get_header("X-subscription-token") == "control-key"
    assert seen[1].full_url.split("?")[0] == public_search.BRAVE
    assert len(seen) == 2 and all(request.data is None for request in seen)


def test_bing_rss_realtime_uses_fixed_web_origin_and_safe_original_links(monkeypatch):
    seen = []
    body = b"""
    <rss version="2.0"><channel>
      <item><title>Malformed</title><link>https://[bad</link></item>
      <item><title>Loopback</title><link>https://127.0.0.1/</link></item>
      <item><title>Local forecast</title><link>https://example.org/weather</link>
        <description>Now &lt;strong&gt;cloudy&lt;/strong&gt;</description></item>
      <item><title>Same page</title><link>https://example.org/weather</link></item>
      <item><title>Forecast PDF</title><link>https://example.net/forecast</link>
        <description>Updated forecast</description></item>
    </channel></rss>
    """

    def fake(request, timeout):
        seen.append(request)
        response = BytesIO(body)
        response.status = 200
        response.headers = Message()
        response.headers["Content-Type"] = "text/xml; charset=utf-8"
        return response

    monkeypatch.setattr(public_search, "build_opener", lambda *_: SimpleNamespace(open=fake))
    settings = Settings(
        _env_file=None,
        copilot_web_search_provider="bing_rss",
        copilot_web_search_api_key="control-unused-key",
    )
    provider, rows = public_search.search("重庆 天气", settings, realtime=True)
    assert provider == "Bing 网页搜索"
    assert rows == [
        {"url": "https://example.org/weather", "title": "Local forecast", "text": "Now cloudy"},
        {
            "url": "https://example.net/forecast",
            "title": "Forecast PDF",
            "text": "Updated forecast",
        },
    ]
    assert len(seen) == 1 and not seen[0].has_header("X-subscription-token")
    assert seen[0].full_url.split("?")[0] == public_search.BING_RSS_CN
    assert parse_qs(urlsplit(seen[0].full_url).query) == {
        "q": ["重庆 天气"],
        "format": ["rss"],
        "setlang": ["zh-cn"],
    }


@pytest.mark.parametrize(
    "status,body",
    [(202, b"wait"), (200, b"<rss"), (200, b"<!DOCTYPE rss><rss/>")],
)
def test_bing_rss_rejects_invalid_or_unsafe_responses_without_retry(monkeypatch, status, body):
    calls = []

    def fake(request, timeout):
        calls.append(request.host)
        response = BytesIO(body)
        response.status = status
        response.headers = Message()
        response.headers["Content-Type"] = "application/rss+xml"
        return response

    monkeypatch.setattr(public_search, "build_opener", lambda *_: SimpleNamespace(open=fake))
    settings = Settings(_env_file=None, copilot_web_search_provider="bing_rss")
    with pytest.raises(AgentError) as failure:
        public_search.search("重庆 天气", settings, realtime=True)
    assert failure.value.code == "copilot_web_unavailable"
    assert calls == ["cn.bing.com"]


def test_upstream_redirect_is_reported_without_visiting_redirect_target(monkeypatch):
    observed = []

    class RedirectingHTTPS(HTTPSHandler):
        def https_open(self, req):
            observed.append(req.host)
            headers = Message()
            headers["Location"] = "https://redirect.invalid/anything"
            response = addinfourl(BytesIO(), headers, req.full_url, 307)
            response.msg = "Redirect"
            return response

    monkeypatch.setattr(
        public_search,
        "build_opener",
        lambda *handlers: build_opener(ProxyHandler({}), RedirectingHTTPS(), *handlers),
    )
    with pytest.raises(AgentError) as failure:
        public_search.search("绿茶", Settings(_env_file=None, copilot_web_search_api_key=""))
    assert failure.value.code == "copilot_web_unavailable"
    assert observed == ["zh.wikipedia.org"]
