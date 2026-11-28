"""Chat endpoints. They work three ways: with a user's JWT (and the organization in the body or X-Org-Id), with an
organization's X-API-Key, or with no credentials at all (the demo organization, while ALLOW_UNAUTHENTICATED_CHAT is true)."""

from fastapi import APIRouter, Depends, Header, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.orchestrator import AgentOrchestrator, get_agent_orchestrator
from app.core.dependencies import OrgContext, bearer_scheme, get_public_context, resolve_org_context
from app.database.session import get_db
from app.schemas.chat import ChatRequest, ChatResponse, HistoryResponse
from app.services.billing_service import BillingService, UsageLimitExceeded
from app.services import workflow_engine as engine
from app.services.chat_service import chat_service

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])


def get_orchestrator() -> AgentOrchestrator:
    """Dependency returning the shared agent (overridable in tests)."""
    return get_agent_orchestrator()


@router.post("", response_model=ChatResponse)
async def post_chat(
    request: ChatRequest,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    x_api_key: str | None = Header(default=None),
    x_org_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    orchestrator: AgentOrchestrator = Depends(get_orchestrator),
) -> ChatResponse:
    """Analyze the message, call the right tool, persist the turn and return the agent's reply."""
    ctx = await resolve_org_context(
        db, credentials=credentials, x_api_key=x_api_key, x_org_id=x_org_id, org_hint=request.org_id, public=True
    )
    try:
        await BillingService.enforce_limit(db, ctx.org_id, "api_call")  # at the plan's limit: refused before any NLP, tool or model work
    except UsageLimitExceeded as exc:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail=exc.detail()) from exc
    response = await chat_service.handle_message(db, request, orchestrator, org_id=ctx.org_id)
    if db.info.get(engine.PENDING_RUNS_KEY):  # an inquiry was recorded and its workflow created: commit, then start it in the background
        await db.commit()
        engine.start_pending_runs(db)
    return response


@router.get("/{session_id}/history", response_model=HistoryResponse)
async def get_history(
    session_id: str, ctx: OrgContext = Depends(get_public_context), db: AsyncSession = Depends(get_db)
) -> HistoryResponse:
    """Return the last 20 messages of a session of the caller's organization (empty list if the session is unknown there)."""
    return await chat_service.get_history(db, session_id, org_id=ctx.org_id)
