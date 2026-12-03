"""The official-reference boundary accepts only catalog choices."""

import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from app.agents.errors import AgentError
from app.api import copilot
from app.copilot import official_references as refs
from app.main import create_app


@pytest.mark.parametrize("topic", ["http-401", "dify-parameters", "dify-chat"])
def test_lookup_uses_fixed_get_without_credentials(monkeypatch, topic):
    requested = []

    def respond(request):
        requested.append(request)
        if topic.startswith("http-"):
            return httpx.Response(
                200,
                content=b"Value,Description,Reference\n401,Unauthorized,[RFC 9110]\n",
                headers={"content-type": "text/csv; charset=UTF-8"},
            )
        return httpx.Response(
            200,
            json={
                "paths": {
                    "/parameters": {"get": {"summary": "应用参数", "description": "参数定义"}},
                    "/chat-messages": {"post": {"summary": "对话消息", "description": "对话响应"}},
                }
            },
        )

    client = httpx.AsyncClient

    def with_transport(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return client(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(refs.httpx, "AsyncClient", with_transport)
    result = refs.lookup(topic)
    (request,) = requested
    assert request.method == "GET"
    assert str(request.url) == (refs.HTTP_CSV if topic.startswith("http-") else refs.DIFY_SPEC)
    assert not request.content and not request.url.query
    assert not {"cookie", "authorization", "referer"} & set(request.headers)
    assert result["id"] == topic and result["url"] == refs.TOPICS[topic]["url"]
    assert result["read_at"].endswith("+00:00") and result["registered"] and result["detail"]


@pytest.mark.parametrize("failure", ["redirect", "wrong_type", "too_large", "invalid_spec"])
def test_unusable_official_read_returns_sanitized_error(monkeypatch, failure):
    requests = []

    def respond(request):
        requests.append(str(request.url))
        if failure == "redirect":
            return httpx.Response(302, headers={"location": "https://elsewhere.invalid/raw"})
        if failure == "wrong_type":
            return httpx.Response(
                200, text="raw unsafe body", headers={"content-type": "text/html"}
            )
        content = b"x" * 3_000_001 if failure == "too_large" else b"raw unsafe body"
        return httpx.Response(200, content=content, headers={"content-type": "application/json"})

    client = httpx.AsyncClient
    monkeypatch.setattr(
        refs.httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs),
    )
    with pytest.raises(AgentError) as exc:
        refs.lookup("dify-parameters")
    assert exc.value.code == "copilot_official_source_unavailable"
    assert "raw unsafe body" not in str(exc.value)
    assert requests == [refs.DIFY_SPEC]


@pytest.fixture
def endpoint(monkeypatch):
    checked = []
    lookups = []
    cooldowns = []

    def identity(request: Request):
        role = request.headers.get("x-test-role", "browser")
        if role == "anonymous":
            raise AgentError("case_authentication_required", "请登录。", 401)
        request.state.browser_session = role == "browser"
        return 7

    def acquire(key, value, *, nx, ex):
        assert ":official-reference:" in key and nx and ex == 4
        cooldowns.append(key)
        return len(cooldowns) == 1

    def lookup(topic):
        lookups.append(topic)
        return {"id": topic}

    app = create_app()
    service = SimpleNamespace(
        prefix="test-copilot",
        redis=SimpleNamespace(set=acquire),
        settings=SimpleNamespace(copilot_official_references_enabled=True),
        access=lambda owner: {"enabled": False},
    )
    app.dependency_overrides[copilot.case_identity] = identity
    app.dependency_overrides[copilot.get_copilot_service] = lambda: service
    monkeypatch.setattr(refs, "lookup", lookup)
    monkeypatch.setattr(copilot, "check_browser_session", lambda request: checked.append(request))
    with TestClient(app) as client:
        yield client, service, lookups, checked


@pytest.mark.parametrize(
    "body, headers, disabled, status",
    [
        ({"page": "workspace", "topic": "http-401"}, {"x-test-role": "anonymous"}, False, 401),
        ({"page": "workspace", "topic": "http-401"}, {"x-test-role": "basic"}, False, 403),
        ({"page": "semantic", "topic": "http-401"}, {}, False, 403),
        ({"page": "judging", "topic": "http-401"}, {}, False, 403),
        ({"page": "workspace", "topic": "http-401"}, {}, True, 503),
        ({"page": "runs", "topic": "execution-status"}, {}, False, 400),
        ({"page": "runs", "topic": "http-401", "question": "internal-secret"}, {}, False, 400),
        ({"page": "runs", "topic": "http-401", "url": "https://elsewhere.invalid"}, {}, False, 400),
        ({"page": "runs", "topic": "http-401", "run_id": "internal-id"}, {}, False, 400),
    ],
)
def test_unapproved_lookup_never_reads_upstream(endpoint, body, headers, disabled, status):
    client, service, lookups, checked = endpoint
    service.settings.copilot_official_references_enabled = not disabled
    response = client.post("/api/v1/copilot/official-references", headers=headers, json=body)
    assert response.status_code == status
    assert "internal-secret" not in json.dumps(response.json())
    assert not lookups and not checked


def test_catalog_is_local_and_explicit_selection_is_throttled(endpoint):
    client, _, lookups, checked = endpoint
    response = client.get("/api/v1/copilot/access")
    data = response.json()["data"]
    assert response.status_code == 200 and not data["enabled"]  # Independent of model usage.
    assert "http-401" in {topic["id"] for topic in data["official_references"]}
    assert not lookups and not checked
    body = {"page": "workspace", "topic": "http-401"}
    response = client.post("/api/v1/copilot/official-references", json=body)
    assert response.status_code == 200 and response.json()["data"]["id"] == "http-401"
    assert client.post("/api/v1/copilot/official-references", json=body).status_code == 429
    assert lookups == ["http-401"] and len(checked) == 1


def test_read_timeout_is_a_visible_lookup_failure(monkeypatch):
    async def timeout(*_):
        raise TimeoutError()

    monkeypatch.setattr(refs, "_read", timeout)
    with pytest.raises(AgentError, match="暂时无法读取"):
        refs.lookup("http-401")
