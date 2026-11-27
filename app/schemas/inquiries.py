"""Inquiry approval API schemas."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.core.phone import normalize_phone

NOTES_MAX = 1000
NAME_MAX = 128


def _clean(value: str | None) -> str | None:
    """Trim; blank means 'not provided'."""
    value = (value or "").strip()
    return value or None


class InquiryOut(BaseModel):
    """One inquiry as the agency sees it."""

    id: uuid.UUID
    inquiry_type: str
    status: str
    destination: str | None  # for flights: the arrival place when the route is "origin → destination"
    origin: str | None  # flights only
    departure_date: date | None
    return_date: date | None
    travelers: int | None
    budget: str | None
    language: str
    raw_message: str  # what the customer wrote
    customer_phone: str | None  # E.164, for the WhatsApp confirmation
    customer_name: str | None  # asked by the agent before the request was recorded
    callback_time: str | None  # best time to call, in the customer's own words
    agent_summary: str | None  # what the agent collected
    agent_recommendation: str | None  # e.g. "TU752 · 850 TND"
    approved_by: str | None
    approved_at: datetime | None
    approval_notes: str | None
    created_at: datetime


class _Decision(BaseModel):
    notes: str | None = Field(default=None, max_length=NOTES_MAX)
    approved_by: str | None = Field(default=None, max_length=NAME_MAX, description="Who decided (until there are user accounts)")

    _trim = field_validator("notes", "approved_by")(_clean)


class ApproveRequest(_Decision):
    """Body of PATCH /inquiries/{id}/approve. `customer_phone` completes or corrects the number the agent extracted."""

    customer_phone: str | None = Field(default=None, max_length=40, description="Customer's WhatsApp number, e.g. +216 99 123 456")

    @field_validator("customer_phone")
    @classmethod
    def _valid_phone(cls, value: str | None) -> str | None:
        value = _clean(value)
        if value is None:
            return None
        phone = normalize_phone(value)
        if phone is None:
            raise ValueError("not a valid phone number")
        return phone


class RejectRequest(_Decision):
    """Body of PATCH /inquiries/{id}/reject."""


class StatusUpdate(BaseModel):
    """Body of PATCH /inquiries/{id}/status. Approvals and rejections have their own endpoints (they record who decided)."""

    status: Literal["pending", "pending_approval", "handled", "closed"]
    notes: str | None = Field(default=None, max_length=NOTES_MAX)

    _trim = field_validator("notes")(_clean)


class ApproveResponse(InquiryOut):
    """The approved inquiry plus what happened to the WhatsApp confirmation (the approval never depends on it)."""

    whatsapp: Literal["sent", "failed", "no_phone", "not_configured"]


class PendingCount(BaseModel):
    pending_approvals: int
