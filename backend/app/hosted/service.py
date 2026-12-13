"""Owner authorization, encrypted connections and immutable Agent definitions."""

import re
from datetime import UTC, datetime
from uuid import uuid4

from cryptography.fernet import InvalidToken
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.cases.service import CaseService
from app.evidence.recorder import redact
from app.hosted import FIXTURE, PREFIX, is_hosted, provider
from app.hosted.provider import MODEL_ID
from app.hosted.schemas import PublishVersion
from app.hosted.vault import cipher
from app.models import HostedConnection, Target, TargetVersion, TestRun, User

CAPABILITIES = {"dialogue": True, "ai_judge": False, "business_facts": False, "tools": False}
ACTIVE_RUN_STATUSES = ("queued", "running", "cancelling")


def connections(db, owner, *, lock=False):
    query = (
        select(HostedConnection)
        .where(HostedConnection.owner_id == owner)
        .order_by(HostedConnection.generation.desc(), HostedConnection.provider.asc())
    )
    if lock:
        query = query.with_for_update()
    return list(db.scalars(query))


def connection(db, owner, *, provider_id=None, lock=False, required=False):
    if provider_id is not None:
        query = select(HostedConnection).where(
            HostedConnection.owner_id == owner,
            HostedConnection.provider == provider_id,
        )
        row = db.scalar(query.with_for_update() if lock else query)
    else:
        rows = connections(db, owner, lock=lock)
        row = next((item for item in rows if item.ciphertext), rows[0] if rows else None)
    if required and (not row or not row.ciphertext):
        raise AgentError("hosted_key_missing", "请先连接自己的模型 API 密钥。", 409)
    return row


def key_for(settings, row):
    try:
        bound = cipher(settings).decrypt(row.ciphertext.encode()).decode("ascii")
        scoped_prefix = f"{row.owner_id}:{row.provider}:{row.generation}:"
        legacy_prefix = f"{row.owner_id}:{row.generation}:"
        if bound.startswith(scoped_prefix):
            return bound[len(scoped_prefix) :]
        if bound.startswith(legacy_prefix):
            return bound[len(legacy_prefix) :]
        raise InvalidToken
    except (InvalidToken, UnicodeError):
        raise AgentError(
            "hosted_key_unavailable", "无法读取此个人凭据，请重新连接。", 409
        ) from None


def clean_text(settings, value, key=None, *, reject=False):
    cleaned = value
    if key:
        if len(key) >= 8:
            cleaned = cleaned.replace(key, "[REDACTED]")
        else:
            cleaned = re.sub(r"(?<![A-Za-z0-9])" + re.escape(key) + r"(?![A-Za-z0-9])",
                             "[REDACTED]", cleaned)
    cleaned = redact(cleaned, settings)
    if reject and cleaned != value:
        raise AgentError("hosted_sensitive_text", "请输入测试文本，模型密钥请单独填写。", 400)
    return cleaned


def clean_fields(settings, value, key=None):
    if isinstance(value, str):
        return clean_text(settings, value, key)
    if isinstance(value, list):
        return [clean_fields(settings, item, key) for item in value]
    if isinstance(value, dict):
        return redact({
            clean_text(settings, name, key): clean_fields(settings, item, key)
            for name, item in value.items()
        }, settings)
    return value


def frozen_retrieval(snippets):
    return {
        "mode": "hosted_inline_snippets" if snippets else "not_applicable",
        "documents": [
            {"id": row["id"], "title": row["title"], "sha256": canonical_hash(row["content"])}
            for row in snippets
        ],
    }


def frozen_tools(tools):
    return [
        {
            "name": row["name"], "description": row["description"],
            "parameters_schema": row["parameters_schema"],
            "mock_response_hash": canonical_hash(row["mock_response"]),
        }
        for row in tools
    ]


def actor(db, owner):
    user = CaseService.role(db, owner)
    if user.role not in {"admin", "operator", "user"}:
        raise AgentError("hosted_role_required", "当前角色无法登记个人 Agent 或发起测试。", 403)
    return user


def owned_version(db, owner, identifier):
    row = db.execute(
        select(TargetVersion, Target)
        .join(Target)
        .where(
            TargetVersion.id == identifier, Target.owner_id == owner, Target.archived_at.is_(None)
        )
    ).one_or_none()
    if row is None or not is_hosted(row[1].adapter_type):
        raise AgentError("hosted_version_not_found", "当前账号下找不到该自建 Agent 版本。", 404)
    version, target = row
    return version, target


def validate_version(version, target):
    manifest = version.model_config_json
    kb = version.kb_manifest_json or {}
    prompt = kb.get("system_prompt")
    if (
        manifest.get("baseline") != FIXTURE
        or manifest.get("adapter_type") != target.adapter_type
        or not isinstance(prompt, str)
        or canonical_hash(prompt) != version.prompt_hash
        or manifest.get("prompt_hash") != version.prompt_hash
        or manifest.get("config_hash") != version.config_hash
        or canonical_hash({k: v for k, v in manifest.items() if k != "config_hash"})
        != version.config_hash
    ):
        raise AgentError("hosted_version_changed", "自建版本内容与封存记录不一致。", 409)
    try:
        matches = (
            manifest.get("retrieval") == frozen_retrieval(kb.get("knowledge_snippets", []))
            and manifest.get("tools", []) == frozen_tools(kb.get("mock_tools", []))
        )
    except (KeyError, TypeError, ValueError):
        matches = False
    if not matches:
        raise AgentError(
            "hosted_version_changed", "自建版本知识或 Mock 工具与封存记录不一致。", 409,
        )
    return manifest, prompt


def checked_connection(
    db, settings, owner, model, *, generation=None, lock=False, provider_id=None, base_url=None
):
    row = connection(db, owner, provider_id=provider_id, lock=lock, required=True)
    if generation is not None and row.generation != generation:
        raise AgentError("hosted_key_changed", "个人密钥已轮换，请重新预检或开启一段新会话。", 409)
    if provider_id is not None and row.provider != provider_id:
        raise AgentError(
            "hosted_provider_mismatch",
            "这个版本绑定了另一家模型商，请连接对应账户或发布新版本。",
            409,
        )
    if row.provider == "custom":
        validated = provider.validate_custom_base_url(row.base_url, settings)
        if base_url is not None and validated != base_url:
            raise AgentError(
                "hosted_key_changed",
                "自定义模型地址已变化，请重新发布版本或切回原地址。",
                409,
            )
    if model not in row.models_json and not MODEL_ID.fullmatch(model):
        raise AgentError("hosted_model_missing", "请填写该模型商可用的模型标识。", 409)
    return row, key_for(settings, row)


def connection_view(row):
    return {
        "provider": row.provider if row else "deepseek",
        "connected": bool(row and row.ciphertext),
        "generation": row.generation if row else 0,
        "key_suffix": row.key_suffix if row and row.provider != "custom" else None,
        "models": row.models_json if row else [],
        "catalog": ("discovered" if row.models_json else "manual")
        if row and row.ciphertext
        else "unconfigured",
        "base_url": row.base_url if row else None,
        "label": row.label if row else None,
    }


def version_view(version, target, conn_map, *, show_prompt=False):
    manifest = version.model_config_json
    kb = version.kb_manifest_json or {}
    ver_provider = manifest.get("provider", "deepseek")
    if isinstance(conn_map, dict):
        row = conn_map.get(ver_provider)
    else:
        row = conn_map
    prompt_text = kb.get("system_prompt") or ""
    snippets = kb.get("knowledge_snippets") or []
    tools = kb.get("mock_tools") or []
    hosted_cfg = manifest.get("hosted") or {}
    expected_base = hosted_cfg.get("base_url")
    base_matches = (
        True
        if ver_provider != "custom" or not expected_base
        else bool(row and row.base_url == expected_base)
    )
    return {
        "id": version.id,
        "target_id": target.id,
        "version_no": version.version_no,
        "name": hosted_cfg["name"],
        "adapter_type": target.adapter_type,
        "model": manifest["model_requested"],
        "provider": ver_provider,
        "base_url": expected_base,
        "config_hash": version.config_hash,
        "temperature": hosted_cfg["temperature"],
        "max_output_tokens": hosted_cfg["max_output_tokens"],
        "prompt_preview": prompt_text[:120],
        "knowledge_count": len(snippets),
        "tools_count": len(tools),
        "runnable": bool(
            row
            and row.ciphertext
            and row.provider == ver_provider
            and base_matches
            and MODEL_ID.fullmatch(str(manifest["model_requested"]))
        ),
        **(
            {
                "system_prompt": prompt_text,
                "knowledge_snippets": snippets,
                "mock_tools": tools,
            }
            if show_prompt
            else {}
        ),
    }


class HostedService:
    def __init__(self, engine, settings):
        self.engine, self.settings = engine, settings

    def overview(self, owner):
        with Session(self.engine) as db:
            actor(db, owner)
            all_rows = connections(db, owner)
            conn_map = {row.provider: row for row in all_rows}
            current = next(
                (row for row in all_rows if row.ciphertext), all_rows[0] if all_rows else None
            )
            versions = db.execute(
                select(TargetVersion, Target)
                .join(Target)
                .where(
                    Target.owner_id == owner,
                    Target.archived_at.is_(None),
                    Target.adapter_type.startswith(PREFIX, autoescape=True),
                )
                .order_by(TargetVersion.id.desc())
                .limit(100)
            )
            try:
                cipher(self.settings)
                vault_ready = True
            except AgentError:
                vault_ready = False
            return {
                "connection": connection_view(current),
                "connections": [connection_view(row) for row in all_rows],
                "operators": provider.catalog(),
                "vault_ready": vault_ready,
                "dev_direct_enabled": provider.dev_direct_enabled(self.settings),
                "versions": [version_view(v, t, conn_map) for v, t in versions],
            }

    def detail(self, owner, identifier):
        with Session(self.engine) as db:
            actor(db, owner)
            version, target = owned_version(db, owner, identifier)
            validate_version(version, target)
            conn_map = {row.provider: row for row in connections(db, owner)}
            return version_view(version, target, conn_map, show_prompt=True)

    def connect(self, owner, body):
        vault = cipher(self.settings)
        key = body.api_key.get_secret_value()
        operator = provider.operator(body.provider)
        key_pattern = (
            r"[a-zA-Z0-9._~+/-]{1,256}"
            if operator.get("custom_endpoint")
            else r"[a-zA-Z0-9._~+/-]{16,256}"
        )
        if not re.fullmatch(key_pattern, key):
            raise AgentError("hosted_key_invalid", "请输入完整的模型 API 密钥。", 400)
        resolved_base = (
            provider.validate_custom_base_url(body.base_url, self.settings)
            if operator.get("custom_endpoint")
            else None
        )
        if resolved_base:
            clean_text(self.settings, resolved_base, key, reject=True)
        label = clean_text(self.settings, body.label, key, reject=True) if body.label else None
        with Session(self.engine) as db:
            actor(db, owner)
            self._expect(
                connection(db, owner, provider_id=operator["id"]),
                body.expected_generation,
            )
        try:
            models = [
                model
                for model in provider.models(
                    key, operator["id"], base_url=resolved_base, settings=self.settings
                )
                if clean_text(self.settings, model, key) == model
            ]
            if not models:
                raise provider.error("hosted_provider_unavailable")
        except AgentError as exc:
            if exc.code != "hosted_model_catalog_unavailable":
                raise
            models = []
        with Session(self.engine) as db, db.begin():
            # Lock the owner row to serialize first registration and rotation.
            db.get(User, owner, with_for_update=True)
            actor(db, owner)
            row = connection(db, owner, provider_id=operator["id"], lock=True)
            self._expect(row, body.expected_generation)
            if not row:
                row = HostedConnection(owner_id=owner, generation=0, provider=operator["id"])
                db.add(row)
            row.generation += 1
            row.provider = operator["id"]
            row.base_url = resolved_base
            row.label = label if operator.get("custom_endpoint") else None
            row.ciphertext = vault.encrypt(
                f"{owner}:{operator['id']}:{row.generation}:{key}".encode()
            ).decode()
            row.models_json = models
            row.key_suffix = key[-4:] if len(key) >= 8 else None
            return connection_view(row)

    @staticmethod
    def _expect(row, generation):
        if (row.generation if row else 0) != generation:
            raise AgentError("hosted_key_changed", "个人模型连接已变化，请刷新后确认。", 409)

    def revoke(self, owner, body):
        with Session(self.engine) as db, db.begin():
            db.get(User, owner, with_for_update=True)
            actor(db, owner)
            row = connection(db, owner, provider_id=body.provider, lock=True, required=True)
            self._expect(row, body.expected_generation)
            row.generation += 1
            row.ciphertext, row.key_suffix, row.models_json = None, None, []
            return connection_view(row)

    def archive_target(self, owner, target_id):
        with Session(self.engine) as db, db.begin():
            db.get(User, owner, with_for_update=True)
            actor(db, owner)
            target = db.scalar(
                select(Target)
                .where(
                    Target.id == target_id,
                    Target.owner_id == owner,
                    Target.archived_at.is_(None),
                )
                .with_for_update()
            )
            if target is None or not is_hosted(target.adapter_type):
                raise AgentError("hosted_target_not_found", "找不到此自建 Agent。", 404)
            active = db.scalar(
                select(TestRun.id)
                .join(TargetVersion, TargetVersion.id == TestRun.target_version_id)
                .where(
                    TargetVersion.target_id == target.id,
                    TestRun.status.in_(ACTIVE_RUN_STATUSES),
                )
                .limit(1)
                .with_for_update(read=True)
            )
            if active is not None:
                raise AgentError(
                    "hosted_target_active_run",
                    "该自建 Agent 仍有进行中的运行，请先等待完成或取消后再归档。",
                    409,
                )
            target.archived_at = datetime.now(UTC)
            return {"target_id": target.id, "archived": True}

    def quick_test(self, owner, body):
        return self.publish(
            owner,
            PublishVersion(
                name="个人模型测试",
                system_prompt="你是一个对话测试助手。请直接回答用户的问题，信息不足时说明缺什么。",
                model=body.model,
                provider=body.provider,
                expected_generation=body.expected_generation,
            ),
            reuse=True,
        )

    def publish(self, owner, body, *, reuse=False):
        with Session(self.engine) as db, db.begin():
            db.get(User, owner, with_for_update=True)
            actor(db, owner)
            current, key = checked_connection(
                db, self.settings, owner, body.model, lock=True, provider_id=body.provider
            )
            if body.expected_generation is not None:
                self._expect(current, body.expected_generation)
            model = clean_text(self.settings, body.model, key, reject=True)
            name = clean_text(self.settings, body.name, key, reject=True)
            prompt = clean_text(self.settings, body.system_prompt, key, reject=True)
            prompt_hash = canonical_hash(prompt)
            snippets = [row.model_dump(mode="json") for row in body.knowledge_snippets]
            tools = [row.model_dump(mode="json") for row in body.mock_tools]
            if clean_fields(self.settings, [snippets, tools], key) != [snippets, tools]:
                raise AgentError("hosted_sensitive_text", "知识和 Mock 配置中请勿填写凭据。", 400)
            profile = {
                "name": name,
                "temperature": provider.sampling_temperature(
                    current.provider, model, body.temperature
                ),
                "max_output_tokens": body.max_output_tokens,
            }
            if current.provider == "custom" and current.base_url:
                profile["base_url"] = current.base_url
            retrieval_manifest = frozen_retrieval(snippets)
            tools_manifest = frozen_tools(tools)
            caps = {**CAPABILITIES, "tools": bool(tools)}
            if reuse and not snippets and not tools:
                candidates = db.execute(
                    select(TargetVersion, Target)
                    .join(Target)
                    .where(
                        Target.owner_id == owner,
                        Target.archived_at.is_(None),
                        Target.name == name,
                        Target.adapter_type.startswith(PREFIX, autoescape=True),
                        TargetVersion.prompt_hash == prompt_hash,
                        TargetVersion.model_config_json["model_requested"].as_string() == model,
                    )
                    .order_by(TargetVersion.id.desc())
                )
                for saved, target in candidates:
                    manifest = saved.model_config_json
                    if (
                        manifest.get("provider", "deepseek") == current.provider
                        and manifest["hosted"] == profile
                        and manifest.get("retrieval") == retrieval_manifest
                        and manifest.get("tools", []) == tools_manifest
                    ):
                        validate_version(saved, target)
                        return version_view(saved, target, {current.provider: current})
            if body.target_id:
                target = db.scalar(
                    select(Target)
                    .where(
                        Target.id == body.target_id,
                        Target.owner_id == owner,
                        Target.archived_at.is_(None),
                    )
                    .with_for_update()
                )
                if target is None or not is_hosted(target.adapter_type):
                    raise AgentError("hosted_target_not_found", "找不到此自建 Agent。", 404)
                target.name = name
                target.capabilities_json = caps
                latest = db.scalar(
                    select(func.max(TargetVersion.version_no)).where(
                        TargetVersion.target_id == target.id
                    )
                )
            else:
                target = Target(
                    name=name,
                    adapter_type=PREFIX + uuid4().hex,
                    owner_id=owner,
                    capabilities_json=caps,
                    description="自建对话 Agent",
                )
                db.add(target)
                db.flush()
                latest = 0
            manifest = {
                "adapter_type": target.adapter_type,
                "baseline": FIXTURE,
                "provider": current.provider,
                "model_requested": model,
                "prompt_hash": prompt_hash,
                "retrieval": retrieval_manifest,
                "tools": tools_manifest,
                "capabilities": caps,
                "context": {"mode": "hosted_conversation", "cross_execution_memory": False},
                "hosted": profile,
            }
            manifest["config_hash"] = canonical_hash(manifest)
            kb_manifest = {"system_prompt": prompt}
            if snippets:
                kb_manifest["knowledge_snippets"] = snippets
            if tools:
                kb_manifest["mock_tools"] = tools
            version = TargetVersion(
                target_id=target.id,
                version_no=latest + 1,
                model_config_json=manifest,
                config_hash=manifest["config_hash"],
                prompt_hash=manifest["prompt_hash"],
                graph_revision=FIXTURE,
                kb_manifest_json=kb_manifest,
                tool_revision="mock-v1" if tools else "none",
                adapter_revision=FIXTURE,
            )
            db.add(version)
            db.flush()
            return version_view(version, target, {current.provider: current})
