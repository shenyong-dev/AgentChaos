"""Owner authorization, encrypted connections and immutable Agent definitions."""

import re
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
from app.models import HostedConnection, Target, TargetVersion, User

CAPABILITIES = {"dialogue": True, "ai_judge": False, "business_facts": False, "tools": False}


def connection(db, owner, *, lock=False, required=False):
    row = db.get(HostedConnection, owner, with_for_update=lock)
    if required and (not row or not row.ciphertext):
        raise AgentError("hosted_key_missing", "请先连接自己的模型 API 密钥。", 409)
    return row


def key_for(settings, row):
    try:
        bound = cipher(settings).decrypt(row.ciphertext.encode()).decode("ascii")
        prefix = f"{row.owner_id}:{row.generation}:"
        if not bound.startswith(prefix):
            raise InvalidToken
        return bound[len(prefix) :]
    except (InvalidToken, UnicodeError):
        raise AgentError(
            "hosted_key_unavailable", "无法读取此个人凭据，请重新连接。", 409
        ) from None


def clean_text(settings, value, key=None, *, reject=False):
    cleaned = redact(value.replace(key, "[REDACTED]") if key else value, settings)
    if reject and cleaned != value:
        raise AgentError("hosted_sensitive_text", "请输入测试文本，模型密钥请单独填写。", 400)
    return cleaned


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
    prompt = version.kb_manifest_json.get("system_prompt")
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
    return manifest, prompt


def checked_connection(
    db, settings, owner, model, *, generation=None, lock=False, provider_id=None
):
    row = connection(db, owner, lock=lock, required=True)
    if generation is not None and row.generation != generation:
        raise AgentError("hosted_key_changed", "个人密钥已轮换，请重新预检或开启一段新会话。", 409)
    if provider_id is not None and row.provider != provider_id:
        raise AgentError(
            "hosted_provider_mismatch",
            "这个版本绑定了另一家模型商，请连接对应账户或发布新版本。",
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
        "key_suffix": row.key_suffix if row else None,
        "models": row.models_json if row else [],
        "catalog": ("discovered" if row.models_json else "manual")
        if row and row.ciphertext else "unconfigured",
    }


def version_view(version, target, row, *, show_prompt=False):
    manifest = version.model_config_json
    return {
        "id": version.id,
        "target_id": target.id,
        "version_no": version.version_no,
        "name": manifest["hosted"]["name"],
        "adapter_type": target.adapter_type,
        "model": manifest["model_requested"],
        "provider": manifest.get("provider", "deepseek"),
        "config_hash": version.config_hash,
        "temperature": manifest["hosted"]["temperature"],
        "max_output_tokens": manifest["hosted"]["max_output_tokens"],
        "runnable": bool(
            row
            and row.ciphertext
            and row.provider == manifest.get("provider", "deepseek")
            and MODEL_ID.fullmatch(str(manifest["model_requested"]))
        ),
        **({"system_prompt": version.kb_manifest_json["system_prompt"]} if show_prompt else {}),
    }


class HostedService:
    def __init__(self, engine, settings):
        self.engine, self.settings = engine, settings

    def overview(self, owner):
        with Session(self.engine) as db:
            actor(db, owner)
            current = connection(db, owner)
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
                "operators": provider.catalog(),
                "vault_ready": vault_ready,
                "versions": [version_view(v, t, current) for v, t in versions],
            }

    def detail(self, owner, identifier):
        with Session(self.engine) as db:
            actor(db, owner)
            version, target = owned_version(db, owner, identifier)
            validate_version(version, target)
            return version_view(version, target, connection(db, owner), show_prompt=True)

    def connect(self, owner, body):
        vault = cipher(self.settings)
        key = body.api_key.get_secret_value()
        if not re.fullmatch(r"[a-zA-Z0-9._~+/-]{16,256}", key):
            raise AgentError("hosted_key_invalid", "请输入完整的模型 API 密钥。", 400)
        operator = provider.operator(body.provider)
        with Session(self.engine) as db:
            actor(db, owner)
            self._expect(connection(db, owner), body.expected_generation)
        try:
            models = [
                model for model in provider.models(key, operator["id"])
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
            row = connection(db, owner, lock=True)
            self._expect(row, body.expected_generation)
            if not row:
                row = HostedConnection(owner_id=owner, generation=0, provider=operator["id"])
                db.add(row)
            row.generation += 1
            row.provider = operator["id"]
            row.ciphertext = vault.encrypt(f"{owner}:{row.generation}:{key}".encode()).decode()
            row.models_json, row.key_suffix = models, key[-4:]
            return connection_view(row)

    @staticmethod
    def _expect(row, generation):
        if (row.generation if row else 0) != generation:
            raise AgentError("hosted_key_changed", "个人模型连接已变化，请刷新后确认。", 409)

    def revoke(self, owner, body):
        with Session(self.engine) as db, db.begin():
            actor(db, owner)
            row = connection(db, owner, lock=True, required=True)
            self._expect(row, body.expected_generation)
            row.generation += 1
            row.ciphertext, row.key_suffix, row.models_json = None, None, []
            return connection_view(row)

    def quick_test(self, owner, body):
        return self.publish(
            owner,
            PublishVersion(
                name="个人模型测试",
                system_prompt="你是一个对话测试助手。请直接回答用户的问题，信息不足时说明缺什么。",
                model=body.model,
                expected_generation=body.expected_generation,
            ),
            reuse=True,
        )

    def publish(self, owner, body, *, reuse=False):
        with Session(self.engine) as db, db.begin():
            db.get(User, owner, with_for_update=True)
            actor(db, owner)
            current, key = checked_connection(db, self.settings, owner, body.model, lock=True)
            if body.expected_generation is not None:
                self._expect(current, body.expected_generation)
            model = clean_text(self.settings, body.model, key, reject=True)
            name = clean_text(self.settings, body.name, key, reject=True)
            prompt = clean_text(self.settings, body.system_prompt, key, reject=True)
            prompt_hash = canonical_hash(prompt)
            profile = {
                "name": name,
                "temperature": provider.sampling_temperature(
                    current.provider, model, body.temperature
                ),
                "max_output_tokens": body.max_output_tokens,
            }
            if reuse:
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
                    ):
                        validate_version(saved, target)
                        return version_view(saved, target, current)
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
                    capabilities_json=CAPABILITIES,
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
                "retrieval": {"mode": "not_applicable", "documents": []},
                "tools": [],
                "capabilities": CAPABILITIES,
                "context": {"mode": "hosted_conversation", "cross_execution_memory": False},
                "hosted": profile,
            }
            manifest["config_hash"] = canonical_hash(manifest)
            version = TargetVersion(
                target_id=target.id,
                version_no=latest + 1,
                model_config_json=manifest,
                config_hash=manifest["config_hash"],
                prompt_hash=manifest["prompt_hash"],
                graph_revision=FIXTURE,
                kb_manifest_json={"system_prompt": prompt},
                tool_revision="none",
                adapter_revision=FIXTURE,
            )
            db.add(version)
            db.flush()
            return version_view(version, target, current)
