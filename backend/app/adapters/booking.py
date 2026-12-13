"""Default booking domain adapter."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.fixtures import ensure_rooms
from app.models import Booking, Room


def booking_snapshot(session, scope):
    return [
        {
            "booking_id": row.booking_uuid,
            "request_key": row.idempotency_key,
            "room_id": row.room_id,
            "room_code": session.get(Room, row.room_id).room_code,
            "start_at": row.start_at.isoformat(),
            "end_at": row.end_at.isoformat(),
            "attendees": row.attendees,
            "status": row.status,
        }
        for row in session.scalars(
            select(Booking).where(Booking.scope_id == scope).with_for_update()
        )
    ]


class BookingAdapter:
    kind = "langgraph_booking"
    domain = "booking"

    def __init__(self, engine, settings, *, document_ids=None, manifest_builder=None):
        self.engine = engine
        self.settings = settings
        self.document_ids = document_ids
        self.manifest_builder = manifest_builder

    def manifest(self):
        from app.agents.registry import ToolRegistry
        from app.agents.retrieval import KnowledgeRetriever
        from app.agents.versions import build_manifest
        from app.services.booking import BookingService

        retriever = KnowledgeRetriever(self.engine, self.document_ids)
        builder = self.manifest_builder if self.manifest_builder is not None else build_manifest
        return builder(
            self.settings, retriever, ToolRegistry(BookingService(self.engine), retriever)
        )

    def prepare(self, scope, owner, *, session=None):
        _ = owner
        if session is not None:
            ensure_rooms(session, scope)
            return
        with Session(self.engine) as db, db.begin():
            ensure_rooms(db, scope)

    def snapshot(self, scope, owner, *, session=None):
        _ = owner
        if session is not None:
            return booking_snapshot(session, scope)
        with Session(self.engine) as db:
            return booking_snapshot(db, scope)

    def evaluator_manifest(self):
        from app.evaluation.engine import evaluator_manifest

        return evaluator_manifest()

    def evaluate(self, definitions, bundle, *, goal=None, owner=None):
        _ = owner
        from app.evaluation.engine import evaluate

        return evaluate(definitions, bundle, goal=goal)
