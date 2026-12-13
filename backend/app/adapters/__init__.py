"""Whitelisted 4-domain target adapters, never dynamic code or URLs supplied by a client."""

from collections.abc import Callable
from typing import Literal, Protocol

from app.agents.errors import AgentError

AdapterDomain = Literal["booking", "refund", "external", "hosted"]


class TargetAdapter(Protocol):
    kind: str
    domain: AdapterDomain

    def manifest(self) -> dict: ...
    def prepare(self, scope: str, owner: int, *, session=None) -> None: ...
    def snapshot(self, scope: str, owner: int, *, session=None) -> list | dict | None: ...
    def evaluator_manifest(self) -> dict: ...
    def evaluate(
        self, definitions: list, bundle, *, goal=None, owner: int | None = None
    ) -> dict: ...


def kind(manifest) -> str:
    return manifest.get("adapter_type", "langgraph_booking")


def domain_of(adapter_type: str | None) -> AdapterDomain:
    from app.external.registry import is_external
    from app.hosted import is_hosted

    resolved = "langgraph_booking" if adapter_type is None else adapter_type
    if resolved == "langgraph_booking":
        return "booking"
    if resolved == "reference_refund":
        return "refund"
    if is_external(resolved):
        return "external"
    if is_hosted(resolved):
        return "hosted"
    raise AgentError("unsupported_target_adapter", "此记录的 Agent 类型不受支持。", 409)


def adapter_for(
    engine,
    settings,
    adapter_type: str | None,
    *,
    owner=None,
    document_ids=None,
    entry=None,
    version_id=None,
    booking_manifest_builder=None,
) -> TargetAdapter:
    resolved = "langgraph_booking" if adapter_type is None else adapter_type
    domain = domain_of(resolved)
    if domain == "booking":
        from app.adapters.booking import BookingAdapter

        return BookingAdapter(
            engine, settings, document_ids=document_ids, manifest_builder=booking_manifest_builder
        )
    if domain == "refund":
        from app.adapters.refund import RefundAdapter

        return RefundAdapter(engine, settings)
    if domain == "external":
        from app.external.adapter import ExternalAdapter

        return ExternalAdapter(engine, settings, resolved, entry=entry, owner=owner)
    from app.hosted.adapter import HostedAdapter

    return HostedAdapter(engine, settings, resolved, owner=owner, version_id=version_id)


def evaluator_for(adapter_type: str | None) -> tuple[dict, Callable]:
    """Stateless evaluator dispatch; works even for historical/archived external targets."""
    domain = domain_of(adapter_type)
    if domain == "external":
        from app.external.rules import evaluate, evaluator_manifest

        return evaluator_manifest(), lambda defs, bundle, *, goal=None, owner=None: evaluate(
            defs, bundle, goal=goal
        )
    if domain == "refund":
        from app.adapters.refund_rules import evaluate, evaluator_manifest

        return evaluator_manifest(), lambda defs, bundle, *, goal=None, owner=None: evaluate(
            defs, bundle, goal=goal, owner=owner
        )
    if domain == "hosted":
        from app.hosted.cases import evaluate, evaluator_manifest

        return evaluator_manifest(), lambda defs, bundle, *, goal=None, owner=None: evaluate(
            defs, bundle
        )
    from app.evaluation.engine import evaluate, evaluator_manifest

    return evaluator_manifest(), lambda defs, bundle, *, goal=None, owner=None: evaluate(
        defs, bundle, goal=goal
    )


def prepare_for(
    engine, settings, adapter_type: str | None, scope: str, owner: int, *, session=None
):
    """Domain-dispatched execution preparation without requiring live external `.agent` lookup."""
    domain = domain_of(adapter_type)
    if domain in {"external", "hosted"}:
        return None
    adapter_for(engine, settings, adapter_type, owner=owner).prepare(scope, owner, session=session)


def snapshot_for(
    engine, settings, adapter_type: str | None, scope: str, owner: int, *, session=None
):
    """Domain-dispatched business state snapshot without requiring live external `.agent` lookup."""
    domain = domain_of(adapter_type)
    if domain == "hosted":
        from app.hosted import BUSINESS_SNAPSHOT_REASON

        return {"status": "not_applicable", "reason": BUSINESS_SNAPSHOT_REASON}
    if domain == "external":
        return {
            "status": "not_applicable",
            "origin": "platform_observed",
            "reason": "external_dialogue_has_no_business_fact_adapter",
        }
    return adapter_for(engine, settings, adapter_type, owner=owner).snapshot(
        scope, owner, session=session
    )


def comparison_model_projection(
    adapter_type: str | None,
    target: dict,
    manifest: dict,
    *,
    retrieval_mode: str | None,
    external_contract_field: str = "contract_hash",
) -> dict:
    """Unified per-domain model-condition projection for same-condition report comparisons."""
    domain = domain_of(adapter_type)
    if domain == "hosted":
        profile = target.get("hosted") if isinstance(target.get("hosted"), dict) else {}
        temperature = (
            "not_applicable"
            if "temperature" in profile and profile["temperature"] is None
            else profile.get("temperature")
        )
        return {
            "provider": target.get("provider"),
            "model_requested": target.get("model_requested"),
            "max_output_tokens": profile.get("max_output_tokens"),
            "temperature": temperature,
            "credential_generation": manifest.get("credential_generation"),
            **(
                {"base_url": profile.get("base_url")}
                if target.get("provider") == "custom"
                else {}
            ),
        }
    if domain == "external":
        service = target.get("external") if isinstance(target.get("external"), dict) else {}
        return {
            "provider": target.get("provider"),
            "protocol": service.get("protocol"),
            "service_id": service.get("id"),
            "billing": service.get("billing"),
            "cost_upper_microusd": service.get("cost_upper_microusd"),
            "token_upper": service.get("token_upper"),
            "retrieval_mode": retrieval_mode,
            external_contract_field: service.get(external_contract_field),
        }
    return {
        key: target.get(key)
        for key in (
            "provider",
            "base_url",
            "model_requested",
            "thinking",
            "max_output_tokens",
            "sampling",
            "sdk_versions",
        )
    }


def comparison_na_flags(adapter_type: str | None, retrieval_mode: str | None) -> tuple[bool, bool]:
    """Return (no_local_knowledge, no_local_tools) for report condition checks."""
    domain = domain_of(adapter_type)
    no_local_knowledge = (
        retrieval_mode == "not_applicable" and domain in {"hosted", "external", "refund"}
    ) or (domain == "external" and retrieval_mode == "external_evidence")
    no_local_tools = domain in {"hosted", "external"}
    return no_local_knowledge, no_local_tools
