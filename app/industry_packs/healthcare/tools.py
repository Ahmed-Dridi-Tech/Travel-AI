"""The tools of the healthcare pack. Each is `async (params, context) -> dict`; `context` carries what the caller knows (`language`, and for
booking `db`, `org_id`, `conversation_id`).

Nothing here diagnoses, prescribes, or asks a language model anything: triage is keyword matching (routing.py) and every medical text is fixed
(messages.py), always ending with the disclaimer. The clinic's details are configuration (CLINIC_* environment variables), not data stored per
organization: per-organization clinic settings come in Phase 6."""

import logging
import uuid
from typing import Any

from app.core.config import get_settings
from app.database.models import InquiryStatusEnum, InquiryTypeEnum
from app.industry_packs.healthcare import messages
from app.industry_packs.healthcare.routing import urgency_of
from app.services.clinic_service import clean

logger = logging.getLogger(__name__)

MAX_REASON_CHARS = 5000


def _language(context: dict[str, Any] | None) -> str:
    return str((context or {}).get("language") or "fr")


async def get_clinic_info(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    """The clinic's name, address, phone, opening hours and specialties. Each one comes from the organization's own details
    (`context["clinic"]`: clinic_name, clinic_address, ... as saved in the dashboard), else from CLINIC_NAME / CLINIC_ADDRESS /
    CLINIC_PHONE / CLINIC_HOURS / CLINIC_SPECIALTIES (a deployment-wide fallback), else says "Non configuré". Blank text is not a value.
    The emergency numbers are always included."""
    settings = get_settings()
    own = (context or {}).get("clinic") or {}

    def pick(field: str, fallback: str | None) -> str | None:
        return clean(own.get(f"clinic_{field}")) or clean(fallback)

    return {
        "name": pick("name", settings.clinic_name) or "Clinique",
        "address": pick("address", settings.clinic_address) or messages.NOT_CONFIGURED,
        "phone": pick("phone", settings.clinic_phone) or messages.NOT_CONFIGURED,
        "hours": pick("hours", settings.clinic_hours) or messages.NOT_CONFIGURED,
        "specialties": [s.strip() for s in (pick("specialties", settings.clinic_specialties) or "").split(",") if s.strip()],
        "samu": messages.EMERGENCY_NUMBERS["samu"],
        "police": messages.EMERGENCY_NUMBERS["police"],
    }


async def triage_symptoms(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    """How urgent the described symptoms look, by keywords alone: never a diagnosis, never a language model.
    `params`: {"symptoms": str, "duration": str, "age": int | None}. The message always recommends seeing a doctor and always ends with
    the disclaimer ("Ceci n'est pas un avis médical. Consultez un professionnel de santé.", in the customer's language)."""
    urgency = urgency_of(str(params.get("symptoms") or ""))
    return {
        "urgency": urgency,
        "message": messages.triage_message(urgency, _language(context)),
        "emergency_numbers": {k: messages.EMERGENCY_NUMBERS[k] for k in ("samu", "police", "pompiers")},
    }


async def get_emergency_numbers(params: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    """The Tunisian emergency numbers. No lookup: they are the same everywhere."""
    return {
        **messages.EMERGENCY_NUMBERS,
        "message": "En cas d'urgence vitale, appelez le 190 (SAMU) immédiatement.",
    }


async def book_appointment(params: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Records an appointment request as an inquiry for the clinic's staff to confirm, and starts the organization's `inquiry_created`
    workflow. `params`: patient_name, patient_phone, reason, preferred_date, preferred_time. `context`: db, org_id, conversation_id, language
    (and optionally `inquiries`, the repository). Nothing is booked: a person confirms a slot, so the status is "pending"."""
    from app.agent.tool_registry import _open_inbox_conversation, _start_workflow  # noqa: PLC0415 - the registry imports this module

    reason = " ".join(str(params.get("reason") or "").split())[:MAX_REASON_CHARS]
    if not reason:
        return {"status": "need_details", "missing_fields": ["reason"]}
    if context.get("inquiries") is None:
        from app.database.repositories import inquiry_repo  # noqa: PLC0415

        context = {**context, "inquiries": inquiry_repo}
    db, org_id, language = context["db"], context["org_id"], _language(context)
    slot = " ".join(part for part in (params.get("preferred_date"), params.get("preferred_time")) if part)[:128] or None
    name, phone = params.get("patient_name"), params.get("patient_phone")
    inquiry = await context["inquiries"].create(
        db,
        org_id=org_id,
        conversation_id=uuid.UUID(str(context["conversation_id"])),
        inquiry_type=InquiryTypeEnum.APPOINTMENT,
        language=language,
        raw_message=reason,
        customer_name=str(name)[:128] if name else None,
        customer_phone=phone or None,
        callback_time=slot,
        status=InquiryStatusEnum.PENDING_APPROVAL,  # a person of the clinic confirms a slot
        agent_summary="Demande de rendez-vous : " + reason[:400] + (f"\nDisponibilités : {slot}" if slot else "")
        + f"\nPatient : {name or 'nom non précisé'} · {phone or 'téléphone non précisé'}",
    )
    await _open_inbox_conversation(db, org_id, inquiry)
    await _start_workflow(
        db, org_id, inquiry, "appointment",
        {"reason": reason, "preferred_date": params.get("preferred_date"), "preferred_time": params.get("preferred_time")},
    )
    return {
        "status": "pending", "inquiry_status": InquiryStatusEnum.PENDING_APPROVAL.value, "inquiry_id": str(inquiry.id),
        "reference": str(inquiry.id)[:8].upper(), "preferred_slot": slot, "message": messages.appointment_message(language),
    }
