"""Enabled accounts do not need a second approval to reach the model gateway."""

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.core.model_access import require_model_call


@pytest.fixture
def engine():
    database = create_engine("sqlite://")
    with database.begin() as conn:
        conn.execute(text(
            "CREATE TABLE ac_users (id INTEGER PRIMARY KEY, enabled BOOLEAN NOT NULL, "
            "model_calls_enabled BOOLEAN NOT NULL)"
        ))
        conn.execute(text(
            "CREATE TABLE ac_model_call_policy (id INTEGER PRIMARY KEY, enabled BOOLEAN)"
        ))
        conn.execute(text("INSERT INTO ac_model_call_policy (id, enabled) VALUES (1, 0)"))
        conn.execute(text(
            "INSERT INTO ac_users (id, enabled, model_calls_enabled) VALUES (1, 1, 0), (2, 0, 1)"
        ))
    yield database
    database.dispose()


def test_enabled_member_uses_the_gateway_without_legacy_approval(engine):
    with Session(engine) as db:
        require_model_call(db, 1)


@pytest.mark.parametrize("owner", [2, 999])
def test_disabled_or_unknown_member_cannot_use_the_gateway(engine, owner):
    with Session(engine) as db, pytest.raises(AgentError) as blocked:
        require_model_call(db, owner)
    assert blocked.value.code == "model_account_unavailable"
    assert blocked.value.status_code == 403
