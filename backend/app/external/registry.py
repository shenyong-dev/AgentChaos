"""Server-owned registry; HTTP requests select only a previously registered kind."""

import ipaddress
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.external.schema import PREFIX, Entry, Registry, unique_json

PRIVATE_DEV_NETWORKS = tuple(
    ipaddress.IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def is_external(kind):
    return isinstance(kind, str) and kind.startswith(PREFIX)


def dev_direct_enabled(settings):
    return settings.app_env in {"development", "test"}


def dev_direct_ip(host):
    if host == "localhost":
        return ipaddress.IPv4Address("127.0.0.1")
    try:
        ip = ipaddress.IPv4Address(host)
    except ValueError:
        return None
    if ip.is_loopback or any(ip in network for network in PRIVATE_DEV_NETWORKS):
        return ip
    return None


def entry_configuration(entry):
    config = entry.model_dump()
    if entry.auth_type == "bearer":
        # The original registry and stored connection hashes implicitly used Bearer.
        del config["auth_type"]
        del config["auth_header"]
    return config


def address(entry, settings):
    from app.external.self_service import KEY_ID

    try:
        url = urlsplit(entry.endpoint)
        ip = ipaddress.ip_address(entry.pinned_ip)
        if (
            not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
            or not re.fullmatch(r"/[A-Za-z0-9_/-]*", url.path)
            or url.port == 0
            or ip.is_unspecified
            or ip.is_multicast
            or ip.is_link_local
            or (ip.version == 6 and ip.ipv4_mapped is not None)
        ):
            raise ValueError("Endpoint not allowed")
        port = url.port or (443 if url.scheme == "https" else 80)
        if entry.network_zone == "public":
            if not ip.is_global or ip.is_reserved or url.scheme != "https":
                raise ValueError("Public targets require HTTPS and public pinned IP")
        elif url.scheme == "http" or KEY_ID.fullmatch(entry.id):
            if not (
                url.scheme in {"http", "https"}
                and dev_direct_enabled(settings)
                and ip == dev_direct_ip(url.hostname)
            ):
                raise ValueError("Development direct connection requires a matching IPv4 address")
        elif url.scheme != "https":
            raise ValueError("Server-approved private targets require HTTPS")
        return url.hostname, port, str(ip)
    except ValueError:
        raise AgentError(
            "external_address_invalid", "外部对象地址未满足服务端登记策略。", 503
        ) from None


def file_entries(settings):
    path = settings.external_agent_registry_path
    if not path:
        return {}
    try:
        source = Path(path)
        if not source.is_absolute() or not 0 < source.stat().st_size <= 131072:
            raise ValueError("Invalid registry")
        registry = Registry.model_validate(
            json.loads(source.read_bytes(), object_pairs_hook=unique_json)
        )
        for entry in registry.targets:
            address(entry, settings)
        from app.external.self_service import KEY_ID

        if any(KEY_ID.fullmatch(entry.id) for entry in registry.targets):
            raise ValueError("Reserved personal agent identifier")
        return {PREFIX + entry.id: entry for entry in registry.targets}
    except (OSError, ValueError):
        raise AgentError(
            "external_registry_invalid", "外部对象登记文件无效，请由维护者核对。", 503
        ) from None


def entries(settings):
    fixed = file_entries(settings)
    if not settings.external_agent_web_policy_path:
        return fixed
    from app.external.web_config import configured_entries

    return {**configured_entries(settings), **fixed}


def entry_for(settings, kind, *, owner=None) -> Entry:
    from app.external.self_service import is_self, read

    if is_self(kind):
        saved = read(settings, owner, kind[len(PREFIX) :])
        entry = saved.entry if saved else None
    else:
        entry = entries(settings).get(kind)
    if entry is None or not entry.enabled:
        raise AgentError("external_target_unavailable", "外部对象未登记或已停用。", 409)
    return entry


def credential(entry, settings, *, owner=None):
    from app.external.self_service import KEY_ID, read

    if KEY_ID.fullmatch(entry.id):
        saved = read(settings, owner, entry.id)
        if saved is None or saved.entry != entry:
            raise AgentError("external_credential_missing", "找不到该 Agent 的凭据。", 503)
        return saved.access_token.get_secret_value()
    value = os.environ.get(entry.credential_env, "")
    if not 16 <= len(value) <= 4096 or any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise AgentError("external_credential_missing", "外部对象服务凭据尚未配置。", 503)
    return value


def fingerprint(settings):
    return canonical_hash({
        kind: entry_configuration(entry) for kind, entry in entries(settings).items()
    })


def supported(settings, kind, *, owner=None):
    if kind in {"langgraph_booking", "reference_refund"}:
        return True
    if not is_external(kind):
        return False
    try:
        return bool(entry_for(settings, kind, owner=owner))
    except AgentError as e:
        if e.code != "external_target_unavailable":
            raise
        return False
