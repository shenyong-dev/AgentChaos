"""Authenticated shared and personal Agent registrations and case workflows."""

import json
import time
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.cases.service import CaseService, _clean
from app.core.roles import permits
from app.executors.control import advisory, database_now
from app.executors.service import case_content
from app.external import self_service
from app.external.adapter import ExternalAdapter
from app.external.cases import CaseFile, freeze, personal_case
from app.external.dify import validate_inputs
from app.external.http_port import HttpPort
from app.external.registry import entries, entry_configuration, entry_for
from app.external.runner import request, validate_result
from app.external.sandbox import sandbox_turn as save_sandbox_turn
from app.external.schema import PREFIX, HttpEntry, Send
from app.external.transport import Client
from app.external.web_config import (
    entry_for_draft,
    matches_entry_hash,
    profiles_for_ui,
    records,
    save_connection,
)
from app.models import Target, TargetVersion, TestCase, TestRun


class ExternalService:
    def __init__(self, engine, settings):
        self.engine, self.settings = engine, settings

    def actor(self, session, owner, *, personal=False):
        user = CaseService.role(session, owner)
        if user.role == "user" and personal and self_service.enabled(self.settings):
            return user
        return CaseService.role(session, owner, "operator")

    def definitions(self, owner):
        with Session(self.engine) as session:
            user = CaseService.role(session, owner)
            targets = session.execute(
                select(Target.adapter_type, Target.name, Target.archived_at)
                .where(Target.owner_id == owner)
            ).all()
        registered = {kind: name for kind, name, archived_at in targets if archived_at is None}
        archived = {kind for kind, _, archived_at in targets if archived_at is not None}
        personal_access = permits(user.role, "operator") or user.role == "user"
        return {
            "role": user.role,
            "calls_enabled": self.settings.external_agent_calls_enabled,
            "self_service_enabled": personal_access and self_service.enabled(self.settings),
            "dev_direct_enabled": self_service.dev_direct_enabled(self.settings),
            "connection_profiles": profiles_for_ui(self.settings)
            if permits(user.role, "operator") and self.settings.external_agent_web_policy_path
            else [],
            "items": [
                {
                    "registered_id": entry.id,
                    "name": registered.get(PREFIX + entry.id, entry.card.name),
                    "revision": entry.card.revision,
                    "enabled": entry.enabled,
                    "billing": entry.card.billing,
                    "author_relation": entry.author_relation,
                    "personal": self_service.is_self(PREFIX + entry.id),
                    "protocol": entry.card.protocol,
                    "timeout_seconds": entry.timeout_seconds,
                    "auth_type": getattr(entry, "auth_type", "bearer"),
                    "network_zone": entry.network_zone,
                    "registered": PREFIX + entry.id in registered,
                    "readback": isinstance(entry, HttpEntry) and bool(entry.http.readback_path),
                }
                for entry in (
                    *(entries(self.settings).values() if user.role != "user" else ()),
                    *(
                        self_service.owned(self.settings, owner)
                        if personal_access
                        else ()
                    ),
                )
                if PREFIX + entry.id not in archived or PREFIX + entry.id in registered
            ],
        }

    def self_challenge(self, owner, address, protocol):
        with Session(self.engine) as session:
            self.actor(session, owner, personal=True)
        return self_service.challenge(self.settings, owner, address, protocol=protocol)

    def personal_candidate(self, owner, form):
        with Session(self.engine) as session:
            self.actor(session, owner, personal=True)
        saved, existing = self_service.candidate(self.settings, owner, form)
        with Session(self.engine) as session:
            self.require_new_identity(session, owner, PREFIX + saved.entry.id)
        return saved, existing

    @staticmethod
    def require_new_identity(session, owner, kind):
        archived = session.scalar(select(Target.id).where(
            Target.owner_id == owner, Target.adapter_type == kind, Target.archived_at.is_not(None)
        ).limit(1))
        if archived is not None:
            raise AgentError(
                "external_self_archived", "此服务版本已归档。请填写新的服务版本号后接入。", 409,
            )

    @staticmethod
    def require_no_active_runs(session, target):
        if session.scalar(select(TestRun.id).join(TargetVersion).where(
            TargetVersion.target_id == target.id,
            TestRun.status.in_(("queued", "running", "cancelling")),
        ).limit(1).with_for_update(read=True)) is not None:
            raise AgentError(
                "external_active_run", "该服务还有进行中的运行。请等待结束，或先取消运行。", 409,
            )

    def discover_dify_inputs(self, owner, form):
        if form.protocol not in ("dify", "dify-workflow"):
            raise AgentError("external_mapping_unsupported", "此入口仅用于发现 Dify 字段。", 400)
        saved, existing = self.personal_candidate(owner, form)
        if existing:
            self_service.limited(self.settings, owner)
        schema = self.probe(owner, saved.entry.id, personal=saved)["dify_inputs"]
        return {**schema, "schema_hash": canonical_hash(schema)}

    def connect(self, owner, form):
        saved, existing = self.personal_candidate(owner, form)
        kind = PREFIX + saved.entry.id
        if existing:
            manifest = ExternalAdapter(self.engine, self.settings, kind, owner=owner).manifest()
            inspection = {"config_hash": manifest["config_hash"], "name": saved.entry.card.name}
        else:
            try:
                inspection = self.probe(owner, saved.entry.id, personal=saved)
            except AgentError as e:
                if e.code != "external_result_unknown":
                    raise
                raise AgentError(
                    "external_self_connection_failed",
                    "连接失败。请核对服务是否在线、HTTPS 证书和访问令牌是否有效。",
                    503,
                ) from None
            if form.protocol in ("dify", "dify-workflow"):
                schema = inspection["dify_inputs"]
                if (
                    form.expected_inputs_hash is not None
                    and form.expected_inputs_hash != canonical_hash(schema)
                ):
                    raise AgentError(
                        "external_dify_inputs_changed",
                        "Dify 应用字段已变化，请重新识别后填写。",
                        409,
                    )
                profile = saved.entry.http
                validate_inputs(
                    schema, profile.body_fields["inputs"],
                    message_field=(
                        profile.message_field if form.protocol == "dify-workflow" else None
                    ),
                )
        return {
            **self.save_registration(
                owner, saved.entry.id, inspection["config_hash"], inspection, personal=saved
            ),
            "registered_id": saved.entry.id,
        }

    def update_self_service(
        self, owner: int, registered_id: str, *, enabled=None, timeout_seconds=None, name=None
    ) -> dict:
        """Change the display name or availability, or register a version with a new timeout."""
        kind = PREFIX + registered_id
        if not self_service.is_self(kind):
            raise AgentError("external_self_only", "仅支持修改个人自助接入的外部 Agent。", 400)
        with advisory(self.engine, "external-register"), Session(self.engine) as session:
            self.actor(session, owner, personal=True)
            target = session.scalar(select(Target).where(
                Target.owner_id == owner, Target.adapter_type == kind, Target.archived_at.is_(None)
            ).with_for_update())
            current = self_service.read(self.settings, owner, registered_id)
            if target is None or current is None:
                raise AgentError(
                    "external_target_not_found", "找不到当前账号下的该自助外部 Agent。", 404,
                )
            entry = current.entry
            new_timeout = entry.timeout_seconds if timeout_seconds is None else timeout_seconds
            new_enabled = entry.enabled if enabled is None else enabled
            timeout_changed = new_timeout != entry.timeout_seconds
            if timeout_changed or (entry.enabled and not new_enabled):
                self.require_no_active_runs(session, target)
            if name is not None:
                name = name.strip()
                if not name or current.access_token.get_secret_value() in name:
                    raise AgentError("external_invalid_name", "请填写不含凭据的服务显示名称。", 400)
                target.name = name
            display_name = target.name
            updated_entry = entry.model_copy(update={
                "enabled": new_enabled, "timeout_seconds": new_timeout,
            })
            version = {}
            if timeout_changed:
                manifest = ExternalAdapter(
                    self.engine, self.settings, kind,
                    entry=updated_entry.model_copy(update={"enabled": True}), owner=owner,
                ).manifest()
                version = self.save_version(session, target, manifest)
            session.flush()
            changed = updated_entry != entry
            if changed:
                self_service.write(
                    self.settings, current.model_copy(update={"entry": updated_entry})
                )
            try:
                session.commit()
            except SQLAlchemyError:
                if changed:
                    self_service.write(self.settings, current)
                raise
        return {
            "registered_id": registered_id,
            "name": display_name,
            "enabled": new_enabled,
            "timeout_seconds": new_timeout,
            **version,
        }

    def archive_self_service(self, owner: int, registered_id: str) -> dict:
        """Archive the target before removing the credential and releasing the slot."""
        kind = PREFIX + registered_id
        if not self_service.is_self(kind):
            raise AgentError("external_self_only", "仅支持归档删除个人自助接入的外部 Agent。", 400)
        with advisory(self.engine, "external-register"), Session(self.engine) as session:
            self.actor(session, owner, personal=True)
            target = session.scalar(
                select(Target)
                .where(Target.owner_id == owner, Target.adapter_type == kind)
                .order_by(Target.archived_at.is_not(None), Target.id.desc())
                .limit(1)
                .with_for_update()
            )
            if target is None and self_service.read(self.settings, owner, registered_id) is None:
                raise AgentError(
                    "external_target_not_found", "找不到当前账号下的该外部 Agent。", 404
                )
            if target is not None and target.archived_at is None:
                self.require_no_active_runs(session, target)
                target.archived_at = database_now(session)
                session.commit()
            self_service.remove(self.settings, owner, registered_id)
        return {"registered_id": registered_id, "archived": True}

    def inspect(self, owner, registered_id):
        return self.probe(owner, registered_id)

    def _send_sandbox(self, owner, entry, request_id, text_input, revision, session_id,
                      conversation, history, *, access_token=None):
        timeout = entry.timeout_seconds
        deadline = time.monotonic() + timeout
        started = time.perf_counter()
        binding = {
            "tenant": canonical_hash([
                "sandbox", self.settings.mysql_database, self.settings.executor_namespace,
                self.settings.cloud_deployment_id, owner, entry.id,
            ]),
            "scope": "test:sandbox:" + session_id,
            "session_id": session_id,
        }
        data = {"text": text_input, "expected_revision": revision}
        if isinstance(entry, HttpEntry):
            port = HttpPort(entry, self.settings, owner, access_token=access_token)
            response = port.send(
                {"request_id": request_id, "binding": binding, "data": data},
                conversation, history, None, deadline=deadline, include_raw=True,
            )
        else:
            client = Client(entry, self.settings, owner=owner, access_token=access_token)
            if revision == 0:
                prep = request(entry, binding, "prepare", uuid5(UUID(session_id), "prepare"), {})
                validate_result("prepare", client.call(prep, deadline=deadline), prep)
            data["limits"] = {
                "max_model_calls": 1, "max_tokens": entry.token_upper,
                "max_cost_microusd": entry.cost_upper_microusd, "timeout_seconds": timeout,
            }
            original = request(
                entry, binding, "execute", request_id, Send.model_validate(data).model_dump()
            )
            result = validate_result("execute", client.call(original, deadline=deadline), original)
            if result["state"] not in ("completed", "waiting_input"):
                raise AgentError("external_sandbox_incomplete", "本轮尚未收到完整回复。", 409)
            preview = json.dumps(_clean(result, self.settings), ensure_ascii=False)
            response = {
                "assistant_text": result["assistant_text"],
                "conversation_id": session_id,
                "retrieved_documents": None,
                "http_status": 200,
                "content_type": "application/json",
                "raw_preview": preview[:3000] + ("…" if len(preview) > 3000 else ""),
            }
        payload = _clean(
            {
                **{k: response[k] for k in (
                    "assistant_text", "conversation_id", "retrieved_documents",
                    "http_status", "content_type", "raw_preview",
                )},
                "registered_id": entry.id,
                "name": entry.card.name,
                "protocol": entry.card.protocol,
                "latency_ms": int((time.perf_counter() - started) * 1000),
            },
            self.settings,
        )
        if isinstance(entry, HttpEntry) and entry.http.history_field:
            history = [
                *history,
                {"role": "user", "content": _clean(text_input, self.settings)},
                {"role": "assistant", "content": payload["assistant_text"]},
            ]
        return payload, history

    def _require_sandbox_calls(self):
        if not self.settings.external_agent_calls_enabled:
            raise AgentError(
                "external_calls_disabled", "外部服务调用当前处于关闭状态。", 403
            )

    def sandbox_turn(
        self, owner, registered_id, *, request_id, text_input, session_id=None, revision=0,
    ):
        self._require_sandbox_calls()
        kind = PREFIX + registered_id
        with Session(self.engine) as session:
            self.actor(session, owner, personal=self_service.is_self(kind))
            target = session.scalar(
                select(Target.id).where(
                    Target.owner_id == owner,
                    Target.adapter_type == kind,
                    Target.archived_at.is_(None),
                )
            )
            if target is None:
                raise AgentError(
                    "external_target_not_found", "找不到当前账号已接入的外部 Agent。", 404
                )
        entry = entry_for(self.settings, kind, owner=owner)
        if not entry.enabled:
            raise AgentError("external_service_disabled", "该外部服务当前未启用。", 409)
        return save_sandbox_turn(
            self.settings, owner, canonical_hash(entry_configuration(entry)),
            request_id, session_id, revision, canonical_hash(text_input),
            lambda sid, conversation, history: self._send_sandbox(
                owner, entry, request_id, text_input, revision, sid, conversation, history,
            ),
        )

    def self_service_test_turn(self, owner, form, *, text_input, request_id):
        self._require_sandbox_calls()
        saved, _ = self.personal_candidate(owner, form)
        if not saved.entry.enabled:
            raise AgentError("external_service_disabled", "请先启用此服务，再发送试聊消息。", 409)
        token = saved.access_token.get_secret_value()
        digest = self_service.signature(
            self.settings, "sandbox-preview-v1", owner,
            form.model_dump_json(exclude={"access_token"}), token, text_input,
        )
        return save_sandbox_turn(
            self.settings, owner, "preview:" + saved.entry.id, request_id, None, 0, digest,
            lambda sid, conversation, history: self._send_sandbox(
                owner, saved.entry, request_id, text_input, 0, sid, conversation, history,
                access_token=token,
            ),
        )

    def check_configuration(self, owner, draft):
        return self.probe(owner, draft.profile_id, draft=draft)

    def probe(self, owner, registered_id, *, draft=None, personal=None):
        with Session(self.engine) as session:
            self.actor(session, owner, personal=self_service.is_self(PREFIX + registered_id))
            server, database = session.execute(text("SELECT @@server_uuid,DATABASE()")).one()
        kind = PREFIX + registered_id
        entry = (
            personal.entry
            if personal is not None
            else entry_for_draft(self.settings, draft)
            if draft is not None
            else None
        )
        adapter = ExternalAdapter(self.engine, self.settings, kind, entry=entry, owner=owner)
        token = personal.access_token.get_secret_value() if personal is not None else None
        if isinstance(adapter.entry, HttpEntry):
            inspected = HttpPort(adapter.entry, self.settings, owner, access_token=token).verify()
            result = {
                "registered_id": registered_id,
                "name": adapter.entry.card.name,
                "card": adapter.entry.card.model_dump(),
                "config_hash": adapter.manifest()["config_hash"],
                "connected": inspected is not None,
                "configuration_valid": True,
                "billing_verified": False,
            }
            if personal is not None and inspected is not None:
                result["dify_inputs"] = inspected
            return result
        binding = {
            "tenant": canonical_hash([server, database, owner, kind]),
            "scope": "test:probe:" + uuid4().hex,
            "session_id": str(uuid4()),
        }
        card = Client(adapter.entry, self.settings, owner=owner, access_token=token).call(
            request(adapter.entry, binding, "capabilities", uuid4(), {})
        )
        if canonical_hash(card) != canonical_hash(adapter.entry.card.model_dump()):
            raise AgentError(
                "external_capability_changed", "能力卡不匹配，请核对名称、版本和服务费用。", 409
            )
        return {
            "registered_id": registered_id,
            "name": card["name"],
            "card": card,
            "config_hash": adapter.manifest()["config_hash"],
            "connected": True,
            "business_facts": "not_applicable",
            "billing_verified": False,
        }

    def register(self, owner, registered_id, expected_hash):
        inspected = self.inspect(owner, registered_id)
        return self.save_registration(owner, registered_id, expected_hash, inspected)

    def register_configuration(self, owner, draft, expected_hash):
        with Session(self.engine) as session:
            CaseService.role(session, owner, "operator")
        entry = entry_for_draft(self.settings, draft)
        record = records(self.settings).get(draft.profile_id)
        if (
            record
            and record.connection == draft
            and matches_entry_hash(entry, record.entry_hash)
        ):
            # A connection is only saved after a verified capabilities receipt.
            # Its manifest is checked again under the registration lock.
            inspected = {"config_hash": expected_hash, "name": draft.name}
        else:
            inspected = self.check_configuration(owner, draft)
        return self.save_registration(
            owner, draft.profile_id, expected_hash, inspected, draft=draft
        )

    def save_registration(
        self, owner, registered_id, expected_hash, inspected, *, draft=None, personal=None
    ):
        if inspected["config_hash"] != expected_hash:
            raise AgentError("external_config_changed", "配置已变化，请重新检查连接与版本。", 409)
        kind = PREFIX + registered_id
        configuration_saved = False
        try:
            with (
                advisory(self.engine, "external-register"),
                Session(self.engine) as session,
                session.begin(),
            ):
                self.actor(session, owner, personal=self_service.is_self(kind))
                if self_service.is_self(kind):
                    self.require_new_identity(session, owner, kind)
                entry = (
                    personal.entry
                    if personal is not None
                    else entry_for_draft(self.settings, draft)
                    if draft is not None
                    else None
                )
                manifest = ExternalAdapter(
                    self.engine, self.settings, kind, entry=entry, owner=owner
                ).manifest()
                if manifest["config_hash"] != expected_hash:
                    raise AgentError("external_config_changed", "登记期间来源已变化。", 409)
                if draft is not None:
                    save_connection(self.settings, draft, manifest["external"]["entry_hash"])
                    configuration_saved = True
                if personal is not None:
                    self_service.save(self.settings, personal)
                    configuration_saved = True
                target = session.scalar(
                    select(Target)
                    .where(
                        Target.owner_id == owner,
                        Target.adapter_type == kind,
                        Target.archived_at.is_(None),
                    )
                    .with_for_update()
                )
                if target is None:
                    target = Target(
                        name=inspected["name"],
                        owner_id=owner,
                        adapter_type=kind,
                        description="外部 Agent 接口",
                        capabilities_json=manifest["capabilities"],
                    )
                    session.add(target)
                    session.flush()
                return self.save_version(session, target, manifest)
        except SQLAlchemyError as e:
            if configuration_saved:
                raise AgentError(
                    "external_web_version_pending",
                    "服务配置已保存，版本登记暂未完成。请按原配置重试登记。",
                    503,
                ) from None
            if not isinstance(e, IntegrityError):
                raise
            raise AgentError(
                "external_registration_conflict", "登记记录发生并发变化，请重新核对。", 409
            ) from None

    @staticmethod
    def save_version(session, target, manifest):
        config_hash = manifest["config_hash"]
        old = session.scalar(select(TargetVersion).where(
            TargetVersion.target_id == target.id, TargetVersion.config_hash == config_hash,
        ))
        if old:
            return {"target_id": target.id, "version_id": old.id, "created": False}
        number = session.scalar(select(func.max(TargetVersion.version_no)).where(
            TargetVersion.target_id == target.id
        ))
        version = TargetVersion(
            target_id=target.id,
            version_no=(number if number is not None else 0) + 1,
            model_config_json=manifest,
            prompt_hash=manifest["prompt_hash"],
            graph_revision=manifest["baseline"],
            kb_manifest_json=manifest["retrieval"],
            tool_revision=(
                "opentelemetry" if manifest["capabilities"]["tools"] else "not_applicable"
            ),
            adapter_revision=manifest["external"]["protocol"],
            config_hash=config_hash,
        )
        session.add(version)
        session.flush()
        return {"target_id": target.id, "version_id": version.id, "created": True}

    def import_case(self, owner, body: CaseFile):
        if body.case.review_status != "draft" or body.case.dataset_split != "dev":
            raise AgentError(
                "external_case_draft_required", "导入只接受开发草稿，不能携带审核批准。", 400
            )
        personal = self_service.is_self(body.target_kind)
        source = f"external_import:{body.target_kind}:owner:{owner}"
        case = body.case.model_dump(mode="json")
        title = _clean(body.title.strip(), self.settings) if body.title is not None else None
        if title is not None:
            if not title:
                raise AgentError("external_case_title", "请填写用例名称。", 400)
            if _clean(case["assertions"], self.settings) != case["assertions"]:
                raise AgentError(
                    "external_case_private_assertion", "请移除断言中的凭据后保存。", 400
                )
            case["turns"] = _clean(case["turns"], self.settings)
        try:
            with Session(self.engine) as session, session.begin():
                actor = self.actor(session, owner, personal=personal)
                if title is not None:
                    session.refresh(actor, with_for_update=True)
                entry = entry_for(self.settings, body.target_kind, owner=owner)
                if case["schema_version"] == "external-reliability-1" and not isinstance(
                    entry, HttpEntry
                ):
                    raise AgentError(
                        "external_evidence_unsupported", "该连接仅支持文本断言。", 409
                    )
                if (personal or title is not None) and not session.scalar(
                    select(Target.id).where(
                        Target.owner_id == owner,
                        Target.adapter_type == body.target_kind,
                        Target.archived_at.is_(None),
                    )
                ):
                    raise AgentError("external_target_unavailable", "请先登记你的 Agent。", 409)
                row = TestCase(
                    case_key=case["case_key"],
                    revision=case["revision"],
                    family_key=case["family_key"],
                    category=case["category"],
                    dataset_split="dev",
                    source=source,
                    turns_json=case["turns"],
                    fixture_json={
                        "fixture": "external-dialogue-v1",
                        "adapter_type": body.target_kind,
                        "reference_clock": case["reference_clock"],
                        **({"title": title} if title is not None else {}),
                    },
                    expected_json={
                        "schema_version": case["schema_version"],
                        "assertions": case["assertions"],
                    },
                    review_status="draft",
                    content_hash="0" * 64,
                )
                row.content_hash = canonical_hash(case_content(row))
                if personal:
                    freeze(row, case_content(row))
                existing = session.scalar(select(TestCase).where(
                    TestCase.case_key == row.case_key, TestCase.revision == row.revision
                )) if title is not None else None
                if existing is None:
                    session.add(row)
                    session.flush()
                elif existing.source == source and existing.content_hash == row.content_hash:
                    row = existing
                else:
                    raise AgentError("external_case_exists", "原保存编号已用于其他用例。", 409)
                return {
                    "id": row.id,
                    "case_key": row.case_key,
                    "title": row.fixture_json.get("title"),
                    "content_hash": row.content_hash,
                    "review_status": row.review_status,
                    "runnable": personal_case(row, owner) or row.review_status == "approved",
                }
        except IntegrityError:
            raise AgentError(
                "external_case_exists", "用例编号与修订已存在，请使用新的修订。", 409
            ) from None

    def cases(self, owner):
        with Session(self.engine) as session:
            user = CaseService.role(session, owner)
            query = (
                select(TestCase)
                .where(TestCase.source.startswith("external_import:"))
                .order_by(TestCase.id.desc())
            )
            own = TestCase.source.endswith(f":owner:{owner}")
            generated = TestCase.fixture_json["generation"]["candidate_artifact_id"].as_integer()
            shared = (
                ~TestCase.source.startswith("external_import:external_http:user-")
                & generated.is_(None)
            )
            if user.role == "admin":
                query = query.where(or_(shared, own))
            elif permits(user.role, "reviewer"):
                query = query.where(shared)
            else:
                query = query.where(own, ~shared) if user.role == "user" else query.where(own)
            return {
                "role": user.role,
                "items": [
                    {
                        "id": row.id,
                        "case_key": row.case_key,
                        "review_status": row.review_status,
                        "runnable": row.review_status == "approved" or personal_case(row, owner),
                        "content_hash": row.content_hash,
                        "content": case_content(row),
                    }
                    for row in session.scalars(query.limit(100))
                ],
            }

    def trace_setup(self, owner, registered_id):
        from app.external.otel import exporter_token

        kind = PREFIX + registered_id
        with Session(self.engine) as session:
            self.actor(session, owner, personal=self_service.is_self(kind))
            target = session.scalar(
                select(Target.id).where(
                    Target.owner_id == owner,
                    Target.adapter_type == kind,
                    Target.archived_at.is_(None),
                )
            )
        entry = entry_for(self.settings, kind, owner=owner)
        if not target or not isinstance(entry, HttpEntry):
            raise AgentError("external_trace_unavailable", "此对象不可配置外部轨迹。", 404)
        return {"path": "/api/v1/external-agents/otlp/v1/traces",
                "token": exporter_token(self.settings, owner, entry.id), "encoding": "http/json"}

    def review(self, owner, identifier, expected_hash, decision):
        with Session(self.engine) as session, session.begin():
            CaseService.role(session, owner, "reviewer")
            row = session.scalar(
                select(TestCase).where(TestCase.id == identifier).with_for_update()
            )
            if (
                row is None
                or not row.source.startswith("external_import:")
                or self_service.is_self(row.fixture_json.get("adapter_type"))
            ):
                raise AgentError("external_case_not_found", "找不到外部对话用例。", 404)
            if row.content_hash != expected_hash or row.content_hash != canonical_hash(
                case_content(row)
            ):
                raise AgentError("external_case_changed", "用例内容已变化，请重新阅读后审核。", 409)
            if row.review_status != "draft":
                if row.review_status == decision and row.reviewer_id == owner:
                    return {"id": row.id, "review_status": row.review_status}
                raise AgentError("external_case_reviewed", "用例已审核，不能覆盖原决定。", 409)
            freeze(row, case_content(row))
            row.review_status, row.reviewer_id, row.reviewed_at = (
                decision,
                owner,
                database_now(session),
            )
            return {"id": row.id, "review_status": decision}
