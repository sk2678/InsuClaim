"""PostgreSQL tables mapped from the claim Pydantic schemas."""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import (
    ARRAY,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    delete,
    func,
)
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

try:
    from .schemas import (
        ClaimClassification,
        ClaimIntakePacket,
        ClaimNarrative,
        CoverageEvidenceDecision,
        DocumentChecklist,
        FieldValidation,
        FraudSafetyGate,
    )
except ImportError:
    from schemas import (
        ClaimClassification,
        ClaimIntakePacket,
        ClaimNarrative,
        CoverageEvidenceDecision,
        DocumentChecklist,
        FieldValidation,
        FraudSafetyGate,
    )

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


class ClaimNarrativeRecord(Base):
    __tablename__ = "claim_narratives"

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False,
    )
    policyholder_name: Mapped[str] = mapped_column(Text, nullable=False)
    policy_number: Mapped[str] = mapped_column(Text, nullable=False)
    contact_method: Mapped[str] = mapped_column(Text, nullable=False)
    date_of_loss: Mapped[str] = mapped_column(Text, nullable=False)
    reported_date: Mapped[str] = mapped_column(Text, nullable=False)
    loss_location: Mapped[str] = mapped_column(Text, nullable=False)
    loss_description: Mapped[str] = mapped_column(Text, nullable=False)
    estimated_loss_usd: Mapped[float | None] = mapped_column(Float)
    injuries_or_safety_concerns: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    parties_involved: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    evidence_available: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    documents_mentioned: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    missing_or_uncertain_facts: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    raw_narrative_summary: Mapped[str] = mapped_column(Text, nullable=False)
    assumptions: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)


class EvidenceRecordRow(Base):
    __tablename__ = "evidence_records"

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("claim_narratives.session_id", ondelete="CASCADE"), primary_key=True,
    )
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_type: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    source_turn_ids: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    evidence_ids: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)


class SafetyFactRow(Base):
    __tablename__ = "safety_facts"

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("claim_narratives.session_id", ondelete="CASCADE"), primary_key=True,
    )
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    source_turn_ids: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)


class FactSourceRow(Base):
    __tablename__ = "fact_sources"

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("claim_narratives.session_id", ondelete="CASCADE"), primary_key=True,
    )
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    field: Mapped[str] = mapped_column(Text, nullable=False)
    source_turn_ids: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)


class FieldValidationRecord(Base):
    __tablename__ = "field_validations"

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("claim_narratives.session_id", ondelete="CASCADE"), primary_key=True,
    )
    intake_status: Mapped[str] = mapped_column(String(32), nullable=False)
    missing_fields: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    warnings: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    ready_for_policy_review: Mapped[bool] = mapped_column(Boolean, nullable=False)


class ClaimClassificationRecord(Base):
    __tablename__ = "claim_classifications"

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("claim_narratives.session_id", ondelete="CASCADE"), primary_key=True,
    )
    claim_type: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False)
    severity_rationale: Mapped[str] = mapped_column(Text, nullable=False)
    likely_policy_line: Mapped[str] = mapped_column(Text, nullable=False)
    loss_drivers: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    claimant_needs: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)


class CoverageEvidenceDecisionRecord(Base):
    __tablename__ = "coverage_evidence_decisions"

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("claim_narratives.session_id", ondelete="CASCADE"), primary_key=True,
    )
    routing_decision: Mapped[str] = mapped_column(String(64), nullable=False)
    provisional_coverage_considerations: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list,
    )
    required_documents: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    audit_trail: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)


class EvidenceRuleFindingRow(Base):
    __tablename__ = "evidence_rule_findings"

    session_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("coverage_evidence_decisions.session_id", ondelete="CASCADE"),
        primary_key=True,
    )
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    rule_id: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    required_action: Mapped[str] = mapped_column(String(64), nullable=False)
    document: Mapped[str | None] = mapped_column(Text)


class DocumentChecklistRecord(Base):
    __tablename__ = "document_checklists"

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("claim_narratives.session_id", ondelete="CASCADE"), primary_key=True,
    )
    claimant_tip: Mapped[str] = mapped_column(Text, nullable=False)


class DocumentChecklistItemRow(Base):
    __tablename__ = "document_checklist_items"

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("claim_narratives.session_id", ondelete="CASCADE"), primary_key=True,
    )
    context: Mapped[str] = mapped_column(String(32), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    item: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(String(32), nullable=False)
    already_provided: Mapped[bool] = mapped_column(Boolean, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence_ids: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)


class FraudSafetyGateRecord(Base):
    __tablename__ = "fraud_safety_gates"

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("claim_narratives.session_id", ondelete="CASCADE"), primary_key=True,
    )
    final_routing_decision: Mapped[str] = mapped_column(String(64), nullable=False)
    audit_trail: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)


class FraudSafetySignalRow(Base):
    __tablename__ = "fraud_safety_signals"

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("fraud_safety_gates.session_id", ondelete="CASCADE"), primary_key=True,
    )
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    signal_id: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    route_to_siu: Mapped[bool] = mapped_column(Boolean, nullable=False)
    route_to_emergency: Mapped[bool] = mapped_column(Boolean, nullable=False)


class ClaimIntakePacketRecord(Base):
    __tablename__ = "claim_intake_packets"

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("claim_narratives.session_id", ondelete="CASCADE"), primary_key=True,
    )
    claim_type: Mapped[str] = mapped_column(String(64), nullable=False)
    intake_status: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False)
    routing_decision: Mapped[str] = mapped_column(String(64), nullable=False)
    missing_information: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    coverage_considerations: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    adjuster_handoff_summary: Mapped[str] = mapped_column(Text, nullable=False)
    claimant_next_message: Mapped[str] = mapped_column(Text, nullable=False)
    audit_trail: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    markdown: Mapped[str] = mapped_column(Text, nullable=False)


class ClaimTurnRecord(Base):
    __tablename__ = "claim_turn_records"
    __table_args__ = (
        UniqueConstraint("session_id", "turn_id", name="uq_claim_turn_session_turn"),
    )

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("claim_narratives.session_id", ondelete="CASCADE"), primary_key=True,
    )
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    turn_id: Mapped[str] = mapped_column(String(100), nullable=False)
    speaker: Mapped[str] = mapped_column(String(32), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)


class ClaimEvidenceMetadataRecord(Base):
    __tablename__ = "claim_evidence_metadata"

    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("claim_narratives.session_id", ondelete="CASCADE"), primary_key=True,
    )
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    evidence_id: Mapped[str] = mapped_column(String(100), nullable=False)
    frame_id: Mapped[str | None] = mapped_column(String(100))
    caption: Mapped[str] = mapped_column(Text, nullable=False)
    claimant_description: Mapped[str] = mapped_column(Text, nullable=False)
    confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    evidence_type: Mapped[str] = mapped_column(String(64), nullable=False)
    document_types: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    captured_at: Mapped[str] = mapped_column(String(64), nullable=False)


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
_missing_url_warning_logged = False


def _database_disabled() -> bool:
    return os.getenv("FNOL_DISABLE_DATABASE", "").strip().lower() in {"1", "true", "yes"}



async def initialize_database() -> bool:
    """Reset PostgreSQL schema and create all ORM tables."""

    global _engine, _session_factory, _missing_url_warning_logged

    if _database_disabled():
        logger.info("Database persistence is disabled by FNOL_DISABLE_DATABASE.")
        return False

    database_url = os.getenv("DATABASE_URL", "").strip()

    if not database_url:
        if not _missing_url_warning_logged:
            logger.warning(
                "DATABASE_URL is unset; claim persistence is disabled."
            )
            _missing_url_warning_logged = True
        return False

    if _engine is None:
        _engine = create_async_engine(
            database_url,
            pool_pre_ping=True
        )
        _session_factory = async_sessionmaker(
            _engine,
            expire_on_commit=False
        )

    async with _engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    logger.info("Database tables initialized successfully.")
    return True

async def close_database() -> None:
    global _engine, _session_factory

    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


def _configured_session_factory() -> async_sessionmaker[AsyncSession] | None:
    if _database_disabled():
        return None
    if _session_factory is not None:
        return _session_factory
    if os.getenv("DATABASE_URL", "").strip():
        raise RuntimeError("DATABASE_URL is set, but the PostgreSQL database was not initialized.")
    return None


def _validated_data(schema: type[BaseModel], value: Any) -> dict[str, Any]:
    return schema.model_validate(value).model_dump(mode="json", exclude_none=True)


async def _upsert_one_to_one(
    database_session: AsyncSession,
    model: type[Base],
    session_id: str,
    values: dict[str, Any],
) -> None:
    record = await database_session.get(model, session_id)
    if record is None:
        database_session.add(model(session_id=session_id, **values))
        return
    for key, value in values.items():
        setattr(record, key, value)


async def _replace_rows(
    database_session,
    model,
    session_id,
    rows,
):
    # Delete existing rows for this session first.
    await database_session.execute(
        delete(model).where(model.session_id == session_id)
    )

    # Flush the deletion before inserting replacement rows.
    await database_session.flush()

    # Add replacement rows.
    database_session.add_all(
        [
            model(session_id=session_id, **row)
            for row in rows
        ]
    )

    # Flush the new rows.
    await database_session.flush()


async def save_claim(
    session_id: str,
    turns: list[dict[str, str]],
    workflow: dict[str, Any] | None,
    evidence_metadata: list[dict[str, Any]],
) -> None:
    factory = _configured_session_factory()
    if factory is None:
        return
    if not workflow:
        raise ValueError("A complete claim workflow is required for database persistence.")

    schema_models: dict[str, type[BaseModel]] = {
        "normalized_claim": ClaimNarrative,
        "field_validation": FieldValidation,
        "claim_classification": ClaimClassification,
        "coverage_evidence_decision": CoverageEvidenceDecision,
        "document_checklist": DocumentChecklist,
        "fraud_safety_gate": FraudSafetyGate,
        "claim_intake_packet": ClaimIntakePacket,
    }
    missing = [key for key in schema_models if key not in workflow]
    if missing:
        raise ValueError(f"Claim workflow is missing required schemas: {', '.join(missing)}")
    data = {key: _validated_data(schema, workflow[key]) for key, schema in schema_models.items()}

    claim = data["normalized_claim"]
    validation = data["field_validation"]
    classification = data["claim_classification"]
    coverage = data["coverage_evidence_decision"]
    checklist = data["document_checklist"]
    fraud_gate = data["fraud_safety_gate"]
    packet = data["claim_intake_packet"]

    async with factory.begin() as database_session:
        claim_values = {
            key: claim[key]
            for key in (
                "policyholder_name",
                "policy_number",
                "contact_method",
                "date_of_loss",
                "reported_date",
                "loss_location",
                "loss_description",
                "injuries_or_safety_concerns",
                "parties_involved",
                "evidence_available",
                "documents_mentioned",
                "missing_or_uncertain_facts",
                "raw_narrative_summary",
                "assumptions",
            )
        }
        claim_values["estimated_loss_usd"] = claim.get("estimated_loss_usd")
        await _upsert_one_to_one(database_session, ClaimNarrativeRecord, session_id, claim_values)
        await database_session.flush()

        await _upsert_one_to_one(
            database_session,
            FieldValidationRecord,
            session_id,
            {
                "intake_status": validation["intake_status"],
                "missing_fields": validation["missing_fields"],
                "warnings": validation["warnings"],
                "ready_for_policy_review": validation["ready_for_policy_review"],
            },
        )
        await _upsert_one_to_one(
            database_session,
            ClaimClassificationRecord,
            session_id,
            {
                "claim_type": classification["claim_type"],
                "severity": classification["severity"],
                "severity_rationale": classification["severity_rationale"],
                "likely_policy_line": classification["likely_policy_line"],
                "loss_drivers": classification["loss_drivers"],
                "claimant_needs": classification["claimant_needs"],
            },
        )
        await _upsert_one_to_one(
            database_session,
            CoverageEvidenceDecisionRecord,
            session_id,
            {
                "routing_decision": coverage["routing_decision"],
                "provisional_coverage_considerations": coverage["provisional_coverage_considerations"],
                "required_documents": coverage["required_documents"],
                "audit_trail": coverage["audit_trail"],
            },
        )
        await _upsert_one_to_one(
            database_session,
            DocumentChecklistRecord,
            session_id,
            {"claimant_tip": checklist["claimant_tip"]},
        )
        await _upsert_one_to_one(
            database_session,
            FraudSafetyGateRecord,
            session_id,
            {
                "final_routing_decision": fraud_gate["final_routing_decision"],
                "audit_trail": fraud_gate["audit_trail"],
            },
        )
        await _upsert_one_to_one(
            database_session,
            ClaimIntakePacketRecord,
            session_id,
            {
                "claim_type": packet["claim_type"],
                "intake_status": packet["intake_status"],
                "severity": packet["severity"],
                "routing_decision": packet["routing_decision"],
                "missing_information": packet["missing_information"],
                "coverage_considerations": packet["coverage_considerations"],
                "adjuster_handoff_summary": packet["adjuster_handoff_summary"],
                "claimant_next_message": packet["claimant_next_message"],
                "audit_trail": packet["audit_trail"],
                "markdown": packet["markdown"],
            },
        )
        await database_session.flush()

        await _replace_rows(
            database_session,
            EvidenceRecordRow,
            session_id,
            [
                {
                    "ordinal": ordinal,
                    "document_type": item["document_type"],
                    "status": item["status"],
                    "source_turn_ids": item["source_turn_ids"],
                    "evidence_ids": item["evidence_ids"],
                }
                for ordinal, item in enumerate(claim["evidence_records"])
            ],
        )
        await _replace_rows(
            database_session,
            SafetyFactRow,
            session_id,
            [
                {
                    "ordinal": ordinal,
                    "category": item["category"],
                    "status": item["status"],
                    "description": item["description"],
                    "source_turn_ids": item["source_turn_ids"],
                }
                for ordinal, item in enumerate(claim["safety_facts"])
            ],
        )
        await _replace_rows(
            database_session,
            FactSourceRow,
            session_id,
            [
                {
                    "ordinal": ordinal,
                    "field": item["field"],
                    "source_turn_ids": item["source_turn_ids"],
                }
                for ordinal, item in enumerate(claim["fact_sources"])
            ],
        )
        await _replace_rows(
            database_session,
            EvidenceRuleFindingRow,
            session_id,
            [
                {
                    "ordinal": ordinal,
                    "rule_id": item["rule_id"],
                    "severity": item["severity"],
                    "message": item["message"],
                    "required_action": item["required_action"],
                    "document": item.get("document"),
                }
                for ordinal, item in enumerate(coverage["findings"])
            ],
        )

        checklist_items = [
            {"context": "checklist", "ordinal": ordinal, **item}
            for ordinal, item in enumerate(checklist["items"])
        ]
        checklist_items.extend(
            {"context": "packet", "ordinal": ordinal, **item}
            for ordinal, item in enumerate(packet["required_documents"])
        )
        await _replace_rows(
            database_session,
            DocumentChecklistItemRow,
            session_id,
            checklist_items,
        )
        await _replace_rows(
            database_session,
            FraudSafetySignalRow,
            session_id,
            [
                {
                    "ordinal": ordinal,
                    "signal_id": item["signal_id"],
                    "severity": item["severity"],
                    "message": item["message"],
                    "route_to_siu": item["route_to_siu"],
                    "route_to_emergency": item["route_to_emergency"],
                }
                for ordinal, item in enumerate(fraud_gate["signals"])
            ],
        )
        await _replace_rows(
            database_session,
            ClaimTurnRecord,
            session_id,
            [
                {
                    "ordinal": ordinal,
                    "turn_id": turn.get("id", str(ordinal)),
                    "speaker": turn["speaker"],
                    "text": turn["text"],
                }
                for ordinal, turn in enumerate(turns)
            ],
        )
        await _replace_rows(
            database_session,
            ClaimEvidenceMetadataRecord,
            session_id,
            [
                {
                    "ordinal": ordinal,
                    "evidence_id": item["id"],
                    "frame_id": item.get("frame_id"),
                    "caption": item.get("caption", ""),
                    "claimant_description": item.get("claimant_description", ""),
                    "confirmed": bool(item.get("confirmed", False)),
                    "evidence_type": item.get("evidence_type", ""),
                    "document_types": item.get("document_types", []),
                    "captured_at": item.get("captured_at", ""),
                }
                for ordinal, item in enumerate(evidence_metadata)
            ],
        )


async def list_claims() -> list[dict]:
    from sqlalchemy import select as sa_select
    factory = _configured_session_factory()
    if factory is None:
        return []
    stmt = (
        sa_select(
            ClaimNarrativeRecord.session_id,
            ClaimNarrativeRecord.created_at,
            ClaimNarrativeRecord.updated_at,
            ClaimNarrativeRecord.policyholder_name,
            ClaimNarrativeRecord.policy_number,
            ClaimNarrativeRecord.date_of_loss,
            ClaimNarrativeRecord.loss_location,
            ClaimNarrativeRecord.loss_description,
            ClaimNarrativeRecord.estimated_loss_usd,
            ClaimClassificationRecord.claim_type,
            ClaimClassificationRecord.severity,
            FraudSafetyGateRecord.final_routing_decision,
            FieldValidationRecord.intake_status,
            ClaimIntakePacketRecord.adjuster_handoff_summary,
        )
        .outerjoin(ClaimClassificationRecord, ClaimClassificationRecord.session_id == ClaimNarrativeRecord.session_id)
        .outerjoin(FraudSafetyGateRecord, FraudSafetyGateRecord.session_id == ClaimNarrativeRecord.session_id)
        .outerjoin(FieldValidationRecord, FieldValidationRecord.session_id == ClaimNarrativeRecord.session_id)
        .outerjoin(ClaimIntakePacketRecord, ClaimIntakePacketRecord.session_id == ClaimNarrativeRecord.session_id)
        .order_by(ClaimNarrativeRecord.created_at.desc())
    )
    async with factory() as db_session:
        result = await db_session.execute(stmt)
        rows = result.all()
    return [
        {
            "session_id": row.session_id,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "policyholder_name": row.policyholder_name,
            "policy_number": row.policy_number,
            "date_of_loss": row.date_of_loss,
            "loss_location": row.loss_location,
            "loss_description": row.loss_description,
            "estimated_loss_usd": row.estimated_loss_usd,
            "claim_type": row.claim_type,
            "severity": row.severity,
            "final_routing_decision": row.final_routing_decision,
            "intake_status": row.intake_status,
            "adjuster_handoff_summary": row.adjuster_handoff_summary,
        }
        for row in rows
    ]


async def get_claim_packet(session_id: str) -> str | None:
    factory = _configured_session_factory()
    if factory is None:
        return None
    async with factory() as db_session:
        record = await db_session.get(ClaimIntakePacketRecord, session_id)
        return record.markdown if record else None


async def delete_claim(session_id: str) -> None:
    factory = _configured_session_factory()
    if factory is None:
        return

    async with factory.begin() as database_session:
        await database_session.execute(
            delete(ClaimNarrativeRecord).where(ClaimNarrativeRecord.session_id == session_id),
        )
