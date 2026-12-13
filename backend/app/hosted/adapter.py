"""Personal hosted dialogue adapter."""

from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.hosted import BUSINESS_SNAPSHOT_REASON
from app.hosted.cases import evaluate as evaluate_hosted
from app.hosted.cases import evaluator_manifest as hosted_evaluator_manifest
from app.hosted.service import owned_version, validate_version


class HostedAdapter:
    domain = "hosted"

    def __init__(self, engine, settings, kind, *, owner=None, version_id=None):
        self.engine = engine
        self.settings = settings
        self.kind = kind
        self.owner = owner
        self.version_id = version_id

    def manifest(self):
        if self.owner is None or self.version_id is None:
            raise ValueError("HostedAdapter.manifest requires owner and version_id")
        with Session(self.engine) as db:
            version, target = owned_version(db, self.owner, self.version_id)
            if target.adapter_type != self.kind:
                raise AgentError("hosted_version_not_found", "当前对象下找不到该自建版本。", 404)
            manifest, _ = validate_version(version, target)
            return manifest

    def prepare(self, scope, owner, *, session=None):
        _ = (scope, owner, session)
        return None

    def snapshot(self, scope, owner, *, session=None):
        _ = (scope, owner, session)
        return {"status": "not_applicable", "reason": BUSINESS_SNAPSHOT_REASON}

    def evaluator_manifest(self):
        return hosted_evaluator_manifest()

    def evaluate(self, definitions, bundle, *, goal=None, owner=None):
        _ = (goal, owner)
        return evaluate_hosted(definitions, bundle)
