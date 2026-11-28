"""Plans and their limits.

Usage is *measured* by UsageService (which never raises) and *enforced* here, before the expensive thing happens: `enforce_limit` raises
UsageLimitExceeded, and the caller turns that into its own refusal (a 429 on the chat endpoint, a failed outbox event for WhatsApp, a
WorkflowLimitError for a workflow run). The refusal never says how much was used. `warn_if_over_limit` stays as the soft, logging-only
check for the paths that are not enforced (the voice agent talks to the orchestrator directly).
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Agent, KnowledgeBase, Membership, Organization
from app.services.usage_service import UsageService

logger = logging.getLogger(__name__)

UNLIMITED = -1
UPGRADE_URL = "/dashboard/billing"  # a path of the dashboard, never an external address
UPGRADE_PATH: dict[str, str | None] = {"free": "starter", "starter": "pro", "pro": None}
LIMIT_MESSAGE = "Limite mensuelle atteinte. Mettez à niveau votre plan pour continuer."


class UsageLimitExceeded(Exception):
    """The organization is at its plan's limit for `event_type`. Carries no numbers: what was used is not part of any refusal."""

    def __init__(self, event_type: str, plan: str) -> None:
        super().__init__(f"limit exceeded for {event_type}")
        self.event_type = event_type
        self.plan = plan

    def detail(self) -> dict[str, str]:
        """The body of the 429: what is refused and where to go. No counts, no limits."""
        return {"error": "usage_limit_exceeded", "event_type": self.event_type, "plan": self.plan, "message": LIMIT_MESSAGE, "upgrade_url": UPGRADE_URL}

PLAN_LIMITS: dict[str, dict[str, int]] = {
    "free": {
        "llm_tokens_input": 500_000, "llm_tokens_output": 100_000, "api_call": 1_000, "whatsapp_message": 100, "workflow_execution": 50,
        "agents": 1, "knowledge_bases": 1, "team_members": 3,
    },
    "starter": {
        "llm_tokens_input": 5_000_000, "llm_tokens_output": 1_000_000, "api_call": 10_000, "whatsapp_message": 1_000, "workflow_execution": 500,
        "agents": 5, "knowledge_bases": 5, "team_members": 10,
    },
    "pro": {
        "llm_tokens_input": 50_000_000, "llm_tokens_output": 10_000_000, "api_call": 100_000, "whatsapp_message": 10_000, "workflow_execution": 5_000,
        "agents": UNLIMITED, "knowledge_bases": UNLIMITED, "team_members": UNLIMITED,
    },
}

# monthly counters (UsageSummary) and things that exist right now (counted when asked)
METERED = ("llm_tokens_input", "llm_tokens_output", "api_call", "whatsapp_message", "workflow_execution")
RESOURCES = ("agents", "knowledge_bases", "team_members")


class BillingService:
    @staticmethod
    def get_plan_limits(plan: str | None) -> dict[str, int]:
        """The limits of a plan. An unknown plan (or none) gets the free ones: a typo never grants more."""
        return PLAN_LIMITS.get(plan or "", PLAN_LIMITS["free"])

    @staticmethod
    async def _resource_count(db: AsyncSession, organization_id: uuid.UUID, key: str) -> int:
        if key == "agents":  # published (active) agents: a draft costs nothing until it goes live
            stmt = select(func.count()).select_from(Agent).where(Agent.organization_id == organization_id, Agent.status == "active")
        elif key == "knowledge_bases":
            stmt = select(func.count()).select_from(KnowledgeBase).where(KnowledgeBase.organization_id == organization_id, KnowledgeBase.status == "active")
        else:
            stmt = select(func.count()).select_from(Membership).where(Membership.organization_id == organization_id, Membership.is_active.is_(True))
        return int((await db.execute(stmt)).scalar_one())

    @staticmethod
    async def check_limit(
        db: AsyncSession, organization_id: uuid.UUID, plan: str | None, event_type: str, quantity_to_add: int = 1,
    ) -> tuple[bool, str | None]:
        """(allowed, reason). A limit of -1 is unlimited; a name the plan has no limit for is allowed. `event_type` is a monthly counter
        (read from the month's UsageSummary) or one of agents / knowledge_bases / team_members (counted now)."""
        limit = BillingService.get_plan_limits(plan).get(event_type)
        if limit is None or limit == UNLIMITED:
            return True, None
        if event_type in RESOURCES:
            used = await BillingService._resource_count(db, organization_id, event_type)
        else:
            used = (await UsageService.get_current_month_summary(db, organization_id)).get(event_type, 0)
        if used + quantity_to_add > limit:
            return False, f"limit exceeded for {event_type}"
        return True, None

    @staticmethod
    def effective_plan(plan: str | None) -> str:
        """The plan whose limits apply: the organization's, or `free` for a name the table does not know."""
        return plan if plan in PLAN_LIMITS else "free"

    @staticmethod
    async def enforce_limit(db: AsyncSession, organization_id: uuid.UUID, event_type: str, quantity_to_add: int = 1) -> None:
        """Raises UsageLimitExceeded when adding `quantity_to_add` would take the organization over its plan. Call it BEFORE the work it
        pays for. A failure of the check itself (the database, a missing organization) is logged and lets the work through: a billing
        hiccup must not take the product down."""
        try:
            plan = (await db.execute(select(Organization.plan).where(Organization.id == organization_id))).scalar_one_or_none()
            allowed, _ = await BillingService.check_limit(db, organization_id, plan, event_type, quantity_to_add)
        except Exception:  # noqa: BLE001
            logger.warning("Could not check the %s limit for organization %s; letting it through", event_type, organization_id, exc_info=True)
            return
        if not allowed:
            logger.warning("Organization %s (plan %s) is at its %s limit: refused", organization_id, plan or "free", event_type)
            raise UsageLimitExceeded(event_type, BillingService.effective_plan(plan))

    @staticmethod
    async def get_billing_summary(db: AsyncSession, organization_id: uuid.UUID, plan: str | None) -> dict[str, Any]:
        """The plan, its limits, this month's usage and where the organization can go from here."""
        shown = BillingService.effective_plan(plan)
        used = await UsageService.get_current_month_summary(db, organization_id)
        upgrade_to = UPGRADE_PATH[shown]
        return {
            "plan": shown,
            "limits": dict(PLAN_LIMITS[shown]),
            "usage": {key: used.get(key, 0) for key in METERED},
            "upgrade_available": upgrade_to is not None,
            "upgrade_to": upgrade_to,
            "upgrade_url": UPGRADE_URL,
            "plans": {name: dict(limits) for name, limits in PLAN_LIMITS.items()},  # every tier, so a page can compare without copying the numbers
        }

    @staticmethod
    async def warn_if_over_limit(db: AsyncSession, organization_id: uuid.UUID, event_type: str, quantity_to_add: int = 0) -> bool:
        """The soft enforcement: looks up the organization's plan, and logs a warning when `event_type` is over its limit. Always returns
        True (nothing is refused in this phase) and never raises."""
        try:
            plan = (await db.execute(select(Organization.plan).where(Organization.id == organization_id))).scalar_one_or_none()
            allowed, reason = await BillingService.check_limit(db, organization_id, plan, event_type, quantity_to_add)
            if not allowed:
                logger.warning("Organization %s (plan %s): %s (not enforced yet)", organization_id, plan or "free", reason)
        except Exception:  # noqa: BLE001
            logger.warning("Could not check the plan limit for organization %s", organization_id, exc_info=True)
        return True

    @staticmethod
    async def get_usage_report(
        db: AsyncSession, organization_id: uuid.UUID, plan: str | None, year: int | None = None, month: int | None = None,
    ) -> dict[str, Any]:
        """The month's usage against the plan, for the dashboard:
        {"plan", "period": "2026-11", "usage": {"api_call": {"used", "limit", "pct"}, ...}, "resources": {"agents": {...}}}.
        `limit` is -1 for unlimited (then `pct` is 0.0)."""
        now = datetime.now(timezone.utc)
        year, month = year or now.year, month or now.month
        limits = BillingService.get_plan_limits(plan)
        used = await UsageService.get_monthly_summary(db, organization_id, year, month)

        def entry(count: int, limit: int) -> dict[str, Any]:
            return {"used": count, "limit": limit, "pct": 0.0 if limit <= 0 else round(100 * count / limit, 1)}

        return {
            "plan": plan if plan in PLAN_LIMITS else "free",
            "period": f"{year:04d}-{month:02d}",
            "usage": {key: entry(used.get(key, 0), limits[key]) for key in METERED},
            "resources": {key: entry(await BillingService._resource_count(db, organization_id, key), limits[key]) for key in RESOURCES},
        }
