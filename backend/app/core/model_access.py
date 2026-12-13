"""Check account availability before real Agent calls."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.models import User


def denied_call(db, owner):
    if not db.scalar(select(User.enabled).where(User.id == owner)):
        return "model_account_unavailable", "当前账号不可用。"
    return None


def require_model_call(db, owner):
    if error := denied_call(db, owner):
        raise AgentError(*error, 403)


def guard_model_call(engine, owner):
    with Session(engine) as db:
        require_model_call(db, owner)
