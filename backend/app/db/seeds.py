"""Idempotent local demonstration data. Never replaces revisions or resets passwords."""

import hashlib
import re
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.core.passwords import (
    ACCOUNT_PASSWORD_MAX_LENGTH,
    ACCOUNT_PASSWORD_MIN_LENGTH,
    hash_password,
    verify_password,
)
from app.core.roles import ACCOUNT_USERNAME_PATTERN
from app.db.fixtures import DEMO_SCOPE, ensure_rooms
from app.executors.control import advisory
from app.models import KnowledgeDocument, Target, User

RULE_PATH = Path(__file__).resolve().parents[3] / "knowledge" / "booking-rules-v1.md"
DEMO_ACCOUNT_ROLES = {"demo_operator": "operator", "demo_reviewer": "reviewer"}


class SeedConflict(ValueError):
    pass


def seed_database(engine: Engine, password: str) -> dict[str, int]:
    if not password:
        raise ValueError("Set DEMO_SEED_PASSWORD in the ignored local .env before seeding")
    content = RULE_PATH.read_text(encoding="utf-8")
    digest = hashlib.sha256(content.encode()).hexdigest()
    added = {"users": 0, "targets": 0, "knowledge_documents": 0, "rooms": 0}
    try:
        with advisory(engine, "admin-account-change") as connection:
            with Session(connection) as session, session.begin():
                admin_hashes = session.scalars(
                    select(User.password_hash).where(User.role == "admin")
                )
                if any(verify_password(password, password_hash) for password_hash in admin_hashes):
                    raise SeedConflict(
                        "Choose a demonstration password distinct from administrator passwords"
                    )
                users = {}
                for username, role in DEMO_ACCOUNT_ROLES.items():
                    user = session.scalar(select(User).where(User.username == username))
                    if user is None:
                        user = User(
                            username=username,
                            role=role,
                            enabled=True,
                            password_hash=hash_password(password),
                        )
                        session.add(user)
                        session.flush()
                        added["users"] += 1
                    elif (
                        user.role != role
                        or not user.enabled
                        or not verify_password(password, user.password_hash)
                    ):
                        raise SeedConflict(
                            "Existing demonstration account differs; nothing overwritten"
                        )
                    users[role] = user
                owner = users["operator"]
                target = session.scalar(
                    select(Target).where(
                        Target.owner_id == owner.id,
                        Target.name == "场地预约实验对象",
                        Target.adapter_type == "langgraph_booking",
                    )
                )
                if target is None:
                    session.add(
                        Target(
                            name="场地预约实验对象",
                            adapter_type="langgraph_booking",
                            owner_id=owner.id,
                            description=(
                                "平台内置场地预约参考智能体，支持规则检索、草稿确认与只读快照验证。"
                            ),
                            capabilities_json={
                                "agent_implemented": True,
                                "adapter": "langgraph_booking",
                            },
                        )
                    )
                    added["targets"] += 1
                document = session.scalar(
                    select(KnowledgeDocument).where(
                        KnowledgeDocument.document_key == "booking-rules",
                        KnowledgeDocument.revision == 1,
                    )
                )
                applicability = {"scenario": "experimental_booking", "rule_version": "v1"}
                if document is None:
                    session.add(
                        KnowledgeDocument(
                            document_key="booking-rules",
                            revision=1,
                            title="场地预约实验规则 v1",
                            source_type="experiment",
                            source_ref="knowledge/booking-rules-v1.md",
                            valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                            valid_to=None,
                            applicability_json=applicability,
                            content=content,
                            content_hash=digest,
                        )
                    )
                    added["knowledge_documents"] += 1
                elif (
                    document.content_hash != digest
                    or document.content != content
                    or document.applicability_json != applicability
                ):
                    raise SeedConflict("Knowledge revision already differs; create a new revision")
                added["rooms"] = ensure_rooms(session, DEMO_SCOPE)
    except AgentError as error:
        if error.code == "executor_busy":
            raise SeedConflict("Seed lock is busy") from error
        raise
    return added


def ensure_admin_account(
    engine: Engine, password: str, *, username: str = "demo_admin"
) -> dict[str, str | bool]:
    if not re.fullmatch(ACCOUNT_USERNAME_PATTERN, username):
        raise ValueError("Admin username must match the platform account format")
    if username in DEMO_ACCOUNT_ROLES:
        raise ValueError("Admin username is reserved for a demo account")
    if (
        not password.strip()
        or not ACCOUNT_PASSWORD_MIN_LENGTH <= len(password) <= ACCOUNT_PASSWORD_MAX_LENGTH
    ):
        raise ValueError(
            f"Admin password must contain {ACCOUNT_PASSWORD_MIN_LENGTH} to "
            f"{ACCOUNT_PASSWORD_MAX_LENGTH} characters"
        )
    with (
        advisory(engine, "admin-account-change") as connection,
        Session(connection) as session,
        session.begin(),
    ):
        demo_hashes = session.scalars(
            select(User.password_hash).where(User.username.in_(tuple(DEMO_ACCOUNT_ROLES)))
        )
        if any(verify_password(password, password_hash) for password_hash in demo_hashes):
            raise SeedConflict("Choose a password distinct from the demo account passwords")
        user = session.scalar(select(User).where(User.username == username))
        if user is None:
            session.add(
                User(
                    username=username,
                    role="admin",
                    enabled=True,
                    password_hash=hash_password(password),
                )
            )
        elif (
            user.role != "admin"
            or not user.enabled
            or not verify_password(password, user.password_hash)
        ):
            raise SeedConflict(
                "Existing account differs in role, status, or password; nothing overwritten"
            )
    return {"username": username, "role": "admin", "created": user is None}
