"""Bound public search to short keywords from the current public question."""

import html
import json
import re
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from unicodedata import normalize
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

from app.agents.errors import AgentError

WIKI = "https://zh.wikipedia.org/w/rest.php/v1/search/page"
BRAVE = "https://api.search.brave.com/res/v1/web/search"
BING_RSS = "https://www.bing.com/search"
BING_RSS_CN = "https://cn.bing.com/search"
FORECAST_PUBLISHER = "中国天气网"
FORECAST_URL = re.compile(r"https://www\.weather\.com\.cn/weather/[0-9]{9}\.shtml")
BEIJING_TIME = timezone(timedelta(hours=8))
WEB_COMMAND = re.compile(
    r"^(?:小狐狸[，,\s]*)?(?:请|帮我)?\s*(?:联网|上网)\s*"
    r"(?:查(?:询)?|搜索|搜)?(?:一下)?\s*[：:]?\s*"
)
CURRENT = re.compile(
    r"天气预报|(?:今天|今晚|明天|现在|最新|实时|今日|目前|当前|此刻|近期|刚刚)"
    r".{0,36}(?:天气|下雨|气温|新闻|比分|股价|行情|汇率|价格|票价|预警|路况)|"
    r"(?:天气|新闻|比分|股价|汇率|预警).{0,18}(?:今天|今晚|明天|怎么样|多少|最新)"
)
WEATHER_TIME = r"今天|今晚|明天|后天|现在|今日|目前|当前|此刻|实时"
WEATHER_QUESTION = re.compile(
    rf"(?:(?P<before>{WEATHER_TIME})\s*)?(?P<place>[\u3400-\u9fff]{{2,16}}?)\s*"
    rf"(?:(?P<after>{WEATHER_TIME})\s*)?(?:的\s*)?(?:会不会|是否|会)?"
    r"(?P<condition>天气(?:预报)?|下雨|气温)(?:怎么样|如何|多少|吗|呢)?"
)
PUBLIC_TECH = re.compile(r"Dify|HTTP|DeepSeek|LangGraph|OpenAPI|WebSocket|JSON Schema|SSE", re.I)
PERSONAL = re.compile(
    r"(?:我|你|他|她)(?:的|家|住|爸|妈|对象|朋友|孩子|女儿|儿子|同事|公司|学校|老师|刚才)|"
    r"这条|此处|当前页面|这次|截图|上文|对话历史|具体地址|"
    r"确诊|患[了有过]?|病历|住院|问诊|访问记录|客户资料|个人行程|真实姓名"
)
QUESTION_WORDS = re.compile(r"什么|哪些|多少|怎么|如何|多久|哪里|是否|能否")
CAPABILITY_INTRO = re.compile(
    r"(?:你(?:都)?(?:可以|能)(?:帮我)?(?:干什么|做什么|帮什么|做哪些(?:事|事情)?|干嘛|用来干什么)|"
    r"你是谁|介绍一下你自己|自我介绍|你有什么功能|怎么用你|what can you do|who are you)"
    r"[啊呀吗呢嘛？?！!。\s]*",
    re.I,
)
# Common search modifiers may be dropped when the current question didn't supply them.
PUBLIC_TOPIC_MODIFIERS = frozenset({
    "中国", "时间", "发生时间", "什么时候", "日期", "资料", "简介", "介绍", "概况", "城市概况",
})
SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "search_public",
        "description": "根据公开问题自动查询。只从本轮问题摘取最少的公开关键词。",
        "parameters": {
            "type": "object",
            "properties": {"topic": {"type": "string", "minLength": 2, "maxLength": 72}},
            "required": ["topic"],
            "additionalProperties": False,
        },
    },
}
PLATFORM = re.compile(
    r"AgentChaos|小狐狸|助手|这[一]?页|此页|本页|页面|平台|工作台|用例|agent|Dify|通用\s*HTTP|"
    r"模型密钥|API\s*Key|接入|场地(?:预约|预订)|模拟(?:订单|退款)|版本|运行|退款|预约|"
    r"证据|轨迹|回执|\bSQL\b|故障|断言|校准|保留集|预检|执行器|Worker|调度|额度|预算|"
    r"按钮|刚才|为什么失败|下一步|哪些信息不足|当前|这[条个](?:记录|结果|结论)|机械|"
    r"T\d{2}-[A-Z]\d+|HA-[0-9a-f]{32}",
    re.I,
)
PLATFORM_RECORDS = re.compile(
    r"AgentChaos|工作台|用例|回执|我的\s*Agent|本平台|这[条个]记录|"
    r"运行(?:记录|编号|结果|证据)|(?:这|该|上次|我的).{0,8}运行",
    re.I,
)
REFRESH_FOLLOWUP = re.compile(
    r"^(?:那[，, ]*)?(?:现在呢|现在怎么样(?:了)?|现在可以(?:运行|执行)?了吗|有进展了吗)[？?。\s]*$"
)
CONTEXTUAL = re.compile(r"^(?:它|那|这个|刚才|还有|然后|继续|为啥|为什么[？?]?$)")
PRIVATE = re.compile(
    r"\b(?:[a-z]+://|www\.|localhost\b)|[@/\\]|\b\d{7,}\b|(?<!\d)\d{11}(?!\d)|"
    r"(?:[a-f0-9]{8}-[a-f0-9]{4}-|(?:sk|app|ak|pk)-[a-z0-9_-]{10,})|"
    r"[a-zA-Z0-9-]+\.[a-zA-Z]{2,}(?:\b|$)|(?:密码|密钥|令牌|账号|证件号|身份证|手机号|"
    r"收货地址|银行卡|订单号|我的(?:住址|账户|记录)|住在|家庭地址|内部资料|内网|database|"
    r"Authorization|Bearer|password|secret|api.?key|T\d{2}-[a-z]\d+|HA-[a-f0-9]{16,}|\[REDACTED\])",
    re.I | re.ASCII,
)
ADDRESS = re.compile(
    r"(?:街道|大道|公路|胡同|街|路|巷|弄)\s*[0-9０-９]{1,8}(?:[-－][0-9０-９]{1,6})?\s*号|"
    r"[0-9０-９]{1,5}\s*(?:号楼|栋|幢|单元).{0,10}?[0-9０-９]{2,5}\s*(?:室|房|号)|"
    r"\b[0-9]{1,7}\s+[A-Za-z0-9.' -]{2,45}\s+(?:st(?:reet)?|ave(?:nue)?|road|rd|lane|ln|blvd)\b",
    re.I,
)


def scope(question, history):
    question = re.sub(r"^小狐狸[，,：:\s]*", "", question)
    explicit = WEB_COMMAND.match(question)
    if explicit:
        return "web", question[explicit.end() :].strip()
    if REFRESH_FOLLOWUP.fullmatch(question):
        latest = history[-1].get("scope") if history else None
        return ("platform" if latest == "platform" else "general"), None
    if not PLATFORM_RECORDS.search(question) and (
        CURRENT.search(question) or weather_topic(question)
    ):
        return "web", question
    if CAPABILITY_INTRO.fullmatch(question.strip()) or PLATFORM.search(question):
        return "platform", None
    if CONTEXTUAL.search(question) and (not history or history[-1].get("scope") != "general"):
        return "platform", None
    return "general", None


def validate_query(query):
    query = normalize("NFKC", query)
    if (
        not 2 <= len(query) <= 120
        or PRIVATE.search(query)
        or ADDRESS.search(query)
        or not re.fullmatch(r"[\w \-()·'’&?、,。!+]+", query)
        or not re.search(r"[^\W\d_]", query)
    ):
        raise AgentError(
            "copilot_web_query_private",
            "没有可用于联网的公开主题。",
            400,
        )
    return query


def candidate(question, *, platform=False):
    question = normalize("NFKC", question)
    if platform and not PUBLIC_TECH.search(question):
        return None
    text = re.sub(r"^小狐狸[，,：:\s]*", "", question)
    text = re.sub(
        r"^(?:请问|请帮我查(?:一下)?|帮我查(?:一下)?|我想知道|我想了解|想知道)\s*", "", text
    )
    if (
        PLATFORM_RECORDS.search(text)
        or PERSONAL.search(text)
        or CONTEXTUAL.match(text)
        or REFRESH_FOLLOWUP.fullmatch(text)
    ):
        return None
    text = text.strip(" \t？?！!")
    try:
        return validate_query(text)
    except AgentError:
        return None


@lru_cache(maxsize=1)
def weather_places():
    path = Path(__file__).with_name("weather_places.json")
    regions = json.loads(path.read_text(encoding="utf-8"))["regions"]
    places = dict(regions)
    for name, region in regions.items():
        alias = name.removesuffix("市").removesuffix("地区")
        places[alias] = region if places.get(alias, region) == region else None
    return places


def weather_topic(question):
    """Extract a short weather query from a standalone place and optional date."""
    approved = candidate(question) if question else None
    if not approved:
        return None
    match = WEATHER_QUESTION.fullmatch(approved.strip(" 。"))
    if not match or (match["before"] and match["after"]):
        return None
    place = match["place"]
    if place not in weather_places():
        return None
    when = match["before"] or match["after"]
    return " ".join(term for term in (place, when, match["condition"]) if term)


def has_private_signal(text):
    text = normalize("NFKC", text)
    return bool(
        PRIVATE.search(text)
        or ADDRESS.search(text)
        or PLATFORM_RECORDS.search(text)
        or PERSONAL.search(text)
    )


def tool_topic(arguments, approved):
    topic = arguments.get("topic") if isinstance(arguments, dict) and len(arguments) == 1 else None
    if (
        isinstance(topic, str)
        and approved
        and 2 <= len(topic) <= 72
        and all(char == " " or not char.isspace() for char in topic)
        and not has_private_signal(topic)
        and not has_private_signal(approved)
    ):
        words = normalize("NFKC", topic).split()
        approved = normalize("NFKC", approved)
        grounded = []
        for word in words:
            original = re.search(re.escape(word), approved, re.IGNORECASE)
            if original and not QUESTION_WORDS.search(word):
                grounded.append(original[0])
            elif word not in PUBLIC_TOPIC_MODIFIERS:
                break
        else:
            projected = " ".join(dict.fromkeys(grounded))
            if len(words) <= 4 and candidate(projected) is not None:
                return projected
    raise AgentError("copilot_tool_forbidden", "只允许查询本轮问题中的公开关键词。", 403)


def technical_topic(approved):
    topics = list(dict.fromkeys(PUBLIC_TECH.findall(approved)))[:4]
    return " ".join(topics)


def provider(settings):
    if settings.copilot_web_search_provider == "bing_rss":
        return "bing_rss"
    return "brave" if settings.copilot_web_search_api_key.get_secret_value() else "wikipedia"


def check_realtime(settings):
    if provider(settings) == "wikipedia":
        raise AgentError(
            "copilot_web_realtime_unavailable",
            "当前可查询公开百科。天气、新闻、行情等实时信息需要配置网页搜索服务。",
            503,
        )


def public_https(url):
    if not isinstance(url, str) or re.search(r"[\s\\\x00-\x1f]", url):
        return False
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return (
            parsed.scheme == "https"
            and parsed.username is None
            and parsed.password is None
            and parsed.port in {None, 443}
            and bool(re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,63}", host, re.I))
            and not host.endswith((".local", ".localhost", ".internal", ".test", ".invalid"))
        )
    except ValueError:
        return False


def excerpt(value, limit):
    if not isinstance(value, str):
        return ""
    return " ".join(html.unescape(re.sub(r"<[^>]*>", "", value)).split())[:limit]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read(url, params, media_types, *, key=""):
    headers = {
        "Accept": ", ".join(media_types),
        "User-Agent": "AgentChaosCopilot/1.0 (public search)",
    }
    if key:
        headers["X-Subscription-Token"] = key
    opener = build_opener(NoRedirect())
    if params:
        url = f"{url}?{urlencode(params, quote_via=quote)}"
    request = Request(url, headers=headers)
    deadline = time.monotonic() + 8
    with opener.open(request, timeout=5) as response:
        if response.status != 200 or response.headers.get_content_type() not in media_types:
            raise ValueError("Unexpected search response")
        body = bytearray()
        while time.monotonic() < deadline:
            block = response.read1(16_384)
            if not block:
                return body
            body.extend(block)
            if len(body) > 128_000:
                raise ValueError("Search output exceeds size limit")
    raise TimeoutError("Search response deadline exceeded")


def _lookup(query, key):
    url = BRAVE if key else WIKI
    params = {"q": query, "count": 4, "safesearch": "strict"} if key else {"q": query, "limit": 4}
    return json.loads(_read(url, params, ("application/json",), key=key))


def _rss_search(query):
    params = {"q": query, "format": "rss", "setlang": "zh-cn"}
    endpoint = BING_RSS_CN if re.search(r"[\u3400-\u9fff]", query) else BING_RSS
    body = _read(endpoint, params, ("application/rss+xml", "application/xml", "text/xml"))
    document = body.decode("utf-8-sig")
    if re.search(r"<!DOCTYPE|<!ENTITY", document, re.I):
        raise ValueError("Search feed contains a document type or entity declaration")
    root = ElementTree.fromstring(document)
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ValueError("Invalid search feed")
    return [
        {
            "title": item.findtext("title"),
            "description": item.findtext("description"),
            "url": item.findtext("link"),
        }
        for item in channel.findall("item")
    ]


def city_forecast(query, results, now):
    place, *words = query.split()
    when = words[0] if len(words) > 1 else "今天"
    offset = {"今天": 0, "今日": 0, "明天": 1, "后天": 2}.get(when)
    region = weather_places().get(place)
    if offset is None or not region:
        return None
    title_prefix = f"{place.removesuffix('市')}天气"
    url = next(
        (
            row["url"] for row in results
            if FORECAST_URL.fullmatch(row["url"]) and row["title"].startswith(title_prefix)
        ),
        None,
    )
    if not url:
        return None
    try:
        page = _read(url, {}, ("text/html",)).decode("utf-8")
    except (OSError, ValueError):
        return None
    page = re.sub(r"<!--.*?-->|<script\b[^>]*>.*?</script>", "", page, flags=re.S | re.I)
    title = re.search(r"<title>\s*([^<]+)</title>", page)
    crumbs = re.search(r'<div\s+class="crumbs fl"[^>]*>(.*?)</div>', page, re.S)
    section = re.search(
        r'<div\b[^>]*\sid="7d"[^>]*>'
        r'((?:\s*<input\b[^>]*>)*)\s*<ul\s+class="t clearfix">(.*?)</ul>',
        page,
        re.S,
    )
    if not title or not title[1].startswith(title_prefix) or not crumbs or not section:
        return None
    areas = re.findall(r"<a(?:\s[^<>]*)?>(.*?)</a>", crumbs[1], re.S)
    if [excerpt(area, 24) for area in areas[:2]] != ["全国", region]:
        return None
    issued = re.search(r'id="fc_24h_internal_update_time"\s+value="([0-9]{10})"', section[1])
    if not issued:
        return None
    try:
        published = datetime.strptime(issued[1], "%Y%m%d%H").replace(tzinfo=BEIJING_TIME)
    except ValueError:
        return None
    if not timedelta(0) <= now - published <= timedelta(hours=24):
        return None
    day = now.date() + timedelta(days=offset)
    label = ("今天", "明天", "后天")[offset]
    items = re.findall(r"<li\b[^>]*>(.*?)</li>", section[2], re.S)
    expected = f"{day.day}日（{label}）"
    item = next(
        (row for row in items if re.findall(r"<h1>\s*([^<]+)\s*</h1>", row) == [expected]),
        "",
    )
    condition = re.search(r'<p\b[^>]*\bclass="wea"[^>]*>(.*?)</p>', item, re.S)
    temperature = re.search(r'<p\b[^>]*\bclass="tem"[^>]*>(.*?)</p>', item, re.S)
    if not condition or not temperature:
        return None
    description = excerpt(condition[1], 40)
    matched = re.fullmatch(r"(?:(-?[0-9]{1,2})℃\s*/\s*)?(-?[0-9]{1,2})℃",
                           excerpt(temperature[1], 50))
    if not re.fullmatch(r"[\u3400-\u9fff]{1,18}", description) or not matched:
        return None
    high, low = matched.groups()
    if high is not None and int(low) > int(high):
        return None
    temperatures = f"{low}℃至{high}℃" if high is not None else f"最低{low}℃"
    return {
        "title": f"{place}{day.month}月{day.day}日天气预报",
        "text": f"预计{description}，{temperatures}。{published:%Y-%m-%d %H:%M} 发布（北京时间）。",
        "url": url,
    }


def search(query, settings, *, realtime=False, forecast=False):
    validate_query(query)
    selected = provider(settings)
    key = settings.copilot_web_search_api_key.get_secret_value()
    if realtime or CURRENT.search(query):
        check_realtime(settings)
    try:
        if selected == "bing_rss":
            rows = _rss_search(query)
        else:
            payload = _lookup(query, key)
            rows = payload.get("web", {}).get("results", []) if key else payload["pages"]
        if not isinstance(rows, list):
            raise ValueError("Invalid search results")
        results = []
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            title = excerpt(row.get("title"), 120)
            if selected == "wikipedia":
                description = excerpt(row.get("excerpt"), 320)
                url = "https://zh.wikipedia.org/wiki/" + quote(row["key"], safe="")
            else:
                description = excerpt(row.get("description"), 320)
                url = row.get("url")
            if title and public_https(url) and url not in seen:
                results.append({"title": title, "text": description, "url": url})
                seen.add(url)
                if len(results) == 4:
                    break
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ElementTree.ParseError):
        raise AgentError(
            "copilot_web_unavailable", "公开资料查询暂时失败，请稍后再试。", 503
        ) from None
    if forecast and weather_topic(query):
        dated = city_forecast(query, results, datetime.now(BEIJING_TIME))
        if dated:
            return FORECAST_PUBLISHER, [dated]
    return {"bing_rss": "Bing 网页搜索", "brave": "Brave Search", "wikipedia": "中文维基百科"}[
        selected
    ], results
