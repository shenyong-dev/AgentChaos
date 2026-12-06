"""Public search never accepts a destination or attaches platform records."""

import json
from datetime import datetime, timedelta, timezone
from email.message import Message
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPSHandler, ProxyHandler, build_opener
from urllib.response import addinfourl

import pytest
from langchain_core.messages import AIMessage
from pydantic import SecretStr
from sqlalchemy import create_engine

from app.agents.errors import AgentError
from app.copilot import public_search
from app.copilot.service import CopilotService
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


@pytest.mark.parametrize(
    ("question", "topic"),
    [
        ("合肥今天天气怎么样？", "合肥 今天 天气"),
        ("今天合肥的天气如何？", "合肥 今天 天气"),
        ("明天重庆会下雨吗？", "重庆 明天 下雨"),
        ("广州后天气温多少？", "广州 后天 气温"),
        ("杭州天气怎么样。", "杭州 天气"),
        ("今天天气怎么样？", None),
        ("今天会不会下雨？", None),
        ("周末的天气怎么样？", None),
        ("合肥今天明天天气怎么样？", None),
        ("我在合肥今天天气怎么样？", None),
        ("张三今天天气怎么样？", None),
        ("合肥市长江西路今天天气怎么样？", None),
        ("合肥市长江西路99号今天天气怎么样？", None),
        ("工作台今天天气怎么样？", None),
    ],
)
def test_weather_topic_only_uses_public_terms_in_the_current_question(question, topic):
    assert public_search.weather_topic(question) == topic


def test_weather_routing_does_not_require_search_for_other_future_questions():
    question = "广州后天气温多少？"
    assert public_search.scope(question, []) == ("web", question)
    assert public_search.scope("帮我写一份后天发布的体育新闻稿", []) == ("general", None)


def test_explicit_weather_location_is_searched_before_calling_the_model(monkeypatch):
    question = "合肥今天天气怎么样？"
    source = {
        "source_id": "search_web:forecast",
        "title": "合肥天气",
        "content": {"publisher": "Bing 网页搜索", "text": "合肥天气预报入口"},
    }
    calls = []

    def search(owner, topic, tools, check, *, realtime, forecast):
        assert owner == 1 and realtime and forecast
        calls.append(topic)
        return [source]

    def invoke(messages, tools, *, deadline):
        assert calls == ["合肥 今天 天气"]
        assert tools == []
        assert json.loads(messages[-1].content)["public_sources"] == [source]
        calls.append("model")
        return AIMessage(content=json.dumps({
            "text": "可以在气象站页面核对合肥天气。",
            "citations": [source["source_id"]],
        })), {"status": "completed"}

    service = CopilotService(
        create_engine("sqlite://"),
        redis=None,
        settings=Settings(_env_file=None, copilot_web_search_provider="bing_rss"),
        gateway_factory=lambda _: SimpleNamespace(invoke=invoke),
    )
    monkeypatch.setattr(service, "web_sources", search)
    result = {"calls": [], "answer_scope": "web"}
    service.run_general(
        1, {"session_id": "test"}, question, [], None, result, lambda: None,
        query=public_search.candidate(question), search_required=True,
    )
    assert calls == ["合肥 今天 天气", "model"]
    assert result["status"] == "completed"
    assert result["answer"]["facts"][0]["citations"] == [source["source_id"]]


def test_verified_weather_forecast_answers_before_invoking_the_model(monkeypatch):
    def unexpected_gateway(_budget):
        pytest.fail("A reported forecast needs no model rewrite")

    source = {
        "source_id": "search_web:forecast",
        "title": "合肥12月6日天气预报",
        "content": {"publisher": "中国天气网", "text": "预报小雨，最低9℃。"},
    }
    service = CopilotService(
        create_engine("sqlite://"),
        redis=None,
        settings=Settings(_env_file=None, copilot_web_search_provider="bing_rss"),
        gateway_factory=unexpected_gateway,
    )
    monkeypatch.setattr(service, "web_sources", lambda *_args, **_kwargs: [source])
    result = {"calls": [], "answer_scope": "web"}
    question = "合肥今天天气怎么样？"
    service.run_general(
        1, {"session_id": "test"}, question, [], None, result, lambda: None,
        query=public_search.candidate(question), search_required=True,
    )
    assert result["status"] == "completed" and result["mode"] == "deterministic"
    assert result["calls"] == []
    assert result["answer"]["facts"][0]["citations"] == [source["source_id"]]
    assert "最低9℃" in result["answer"]["facts"][0]["text"]


WEATHER_PAGE = "https://www.weather.com.cn/weather/101220101.shtml"


@pytest.mark.parametrize(
    ("url", "city", "stamp", "heading", "expected"),
    [
        (WEATHER_PAGE, "合肥", "2026120620", "6日（今天）", True),
        (WEATHER_PAGE, "合肥", "2026120520", "6日（今天）", False),
        (WEATHER_PAGE, "合肥", "2026120620", "5日（今天）", False),
        (WEATHER_PAGE, "合肥", "2026120620", "6日（今天）</h1><h1>5日（今天）", False),
        (WEATHER_PAGE, "北京", "2026120620", "6日（今天）", False),
        ("https://example.org/weather/101220101.shtml", "合肥", "2026120620", "6日（今天）", False),
        (WEATHER_PAGE + "?next=/", "合肥", "2026120620", "6日（今天）", False),
    ],
)
def test_read_only_dated_forecast_from_the_matching_city_page(
    monkeypatch, url, city, stamp, heading, expected
):
    def read(requested, params, media_types):
        assert requested == url and params == {} and media_types == ("text/html",)
        assert requested == WEATHER_PAGE
        return f'''
            <title>{city}天气预报</title>
            <div class="crumbs fl"><a>全国</a><a>安徽</a><a>{city}</a></div>
            <div id="7d" class="c7d">
            <input type="hidden" id="fc_24h_internal_update_time" value="{stamp}"/>
            <ul class="t clearfix"><li class="sky"><h1>{heading}</h1>
            <p class="wea">小雨</p><p class="tem"><span>16℃</span>/<i>9℃</i></p></li></ul>
        '''.encode()

    monkeypatch.setattr(public_search, "_read", read)
    now = datetime(2026, 12, 6, 22, 30, tzinfo=timezone(timedelta(hours=8)))
    row = public_search.city_forecast("合肥 今天 天气", [{"title": "合肥天气", "url": url}], now)
    assert bool(row) is expected
    if row:
        assert row["url"] == url and "2026-12-06 20:00" in row["text"]
        assert "小雨" in row["text"] and "9℃至16℃" in row["text"]


@pytest.mark.parametrize("query", ["合肥 现在 气温", "合肥 今晚 下雨"])
def test_daily_forecast_does_not_replace_current_or_nighttime_data(monkeypatch, query):
    monkeypatch.setattr(
        public_search, "_read", lambda *_: pytest.fail("Daily forecast is not enough")
    )
    now = datetime(2026, 12, 6, 22, tzinfo=timezone(timedelta(hours=8)))
    rows = [{"title": "合肥天气", "url": WEATHER_PAGE}]
    assert public_search.city_forecast(query, rows, now) is None


def test_daily_forecast_does_not_use_a_homonymous_district(monkeypatch):
    page = '''
        <title>朝阳天气预报</title><div class="crumbs fl"><a>全国</a><a>北京</a><a>朝阳</a></div>
        <div id="7d"><input id="fc_24h_internal_update_time" value="2026120620"/>
        <ul class="t clearfix"><li><h1>6日（今天）</h1><p class="wea">晴</p>
        <p class="tem"><i>9℃</i></p></li></ul></div>
    '''
    monkeypatch.setattr(public_search, "_read", lambda *_: page.encode())
    now = datetime(2026, 12, 6, 22, tzinfo=timezone(timedelta(hours=8)))
    rows = [{"title": "朝阳天气", "url": "https://www.weather.com.cn/weather/101010300.shtml"}]
    assert public_search.city_forecast("朝阳市 今天 天气", rows, now) is None


@pytest.mark.parametrize(
    ("before_list", "heading"),
    [("", "<!-- <h1>6日（今天）</h1> --><h1>5日（今天）</h1>"), ("</div>", "<h1>6日（今天）</h1>")],
)
def test_daily_forecast_requires_a_visible_date_in_the_forecast_section(
    monkeypatch, before_list, heading
):
    page = f'''
        <title>合肥天气预报</title><div class="crumbs fl"><a>全国</a><a>安徽</a><a>合肥</a></div>
        <div id="7d"><input id="fc_24h_internal_update_time" value="2026120620"/>{before_list}
        <ul class="t clearfix"><li>{heading}<p class="wea">晴</p>
        <p class="tem"><i>9℃</i></p></li></ul>
    '''
    monkeypatch.setattr(public_search, "_read", lambda *_: page.encode())
    now = datetime(2026, 12, 6, 22, tzinfo=timezone(timedelta(hours=8)))
    rows = [{"title": "合肥天气", "url": WEATHER_PAGE}]
    assert public_search.city_forecast("合肥 今天 天气", rows, now) is None


def test_weather_without_a_public_place_does_not_search_ahead_of_the_model(monkeypatch):
    question = "今天会不会下雨？"
    service = CopilotService(
        create_engine("sqlite://"),
        redis=None,
        settings=Settings(_env_file=None, copilot_web_search_provider="bing_rss"),
        gateway_factory=lambda _: SimpleNamespace(
            invoke=lambda *_args, **_kwargs: (AIMessage(content="地点？"), {"status": "completed"})
        ),
    )
    monkeypatch.setattr(service, "web_sources", lambda *_args, **_kwargs: pytest.fail("No city"))
    with pytest.raises(AgentError) as failure:
        service.run_general(
            1, {"session_id": "test"}, question, [], None, {"calls": []}, lambda: None,
            query=public_search.candidate(question), search_required=True,
        )
    assert failure.value.code == "copilot_web_missing"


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
