"""Agency analytics endpoint, for the caller's organization only.

Credentials: a JWT (role operator or above, organization from X-Org-Id when the user has several), an organization
X-API-Key, or the legacy shared ANALYTICS_API_KEY (which maps to the demo organization, so agencies already using it keep
working). See app.core.dependencies.resolve_org_context."""

import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.dependencies import OrgContext, get_agency_context
from app.database.session import get_db
from app.schemas.analytics import AnalyticsResponse
from app.services.analytics_service import analytics_service

router = APIRouter(tags=["analytics"])


def require_analytics_key(x_api_key: str | None = Header(default=None)) -> None:
    """The pre-Phase 1 check (the shared key only). No route uses it any more; kept for code that imports it."""
    expected = get_settings().analytics_api_key
    if not expected:
        return  # open (local development)
    if not x_api_key or not hmac.compare_digest(x_api_key.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


@router.get("/analytics", response_model=AnalyticsResponse)
async def get_analytics(
    days: int = Query(7, ge=1, le=90, description="Look-back window in days"),
    ctx: OrgContext = Depends(get_agency_context),
    db: AsyncSession = Depends(get_db),
) -> AnalyticsResponse:
    """KPIs, daily volume, language/intent distribution, recent inquiries and conversations of the caller's organization."""
    return await analytics_service.get_analytics(db, days, org_id=ctx.org_id)
