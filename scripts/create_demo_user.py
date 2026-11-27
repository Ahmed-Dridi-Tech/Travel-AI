"""Create the demo user and make them the owner of the demo organization (idempotent).

    python scripts/create_demo_user.py
    python scripts/create_demo_user.py --email me@example.com --password "..." --org-id <uuid>

Default account: demo@rihla.ai / RihlaDemo2026! on "Demo Agency". That password is public (it is in this file): use it on
a local or demo database only. The script refuses to run with APP_ENV=production unless --allow-production is given, and
never prints the password.
"""

import argparse
import asyncio
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

if sys.platform == "win32":  # psycopg async cannot use the default Proactor loop
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from sqlalchemy import select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.constants import DEMO_ORG_ID  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.database.models import Membership, Organization, User  # noqa: E402
from app.database.models.base import utcnow  # noqa: E402

DEMO_EMAIL = "demo@rihla.ai"
DEMO_PASSWORD = "RihlaDemo2026!"
DEMO_NAME = "Demo Owner"


async def create_demo_user(db, email: str, password: str, org_id: uuid.UUID, full_name: str = DEMO_NAME) -> str:  # type: ignore[no-untyped-def]
    """'created', 'linked' (the user existed but was not a member) or 'exists'. The caller commits."""
    organization = await db.get(Organization, org_id)
    if organization is None:
        raise LookupError(f"No organization with id {org_id}. Run `alembic upgrade head` first.")
    email = email.strip().lower()
    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    outcome = "exists"
    if user is None:
        user = User(email=email, hashed_password=hash_password(password), full_name=full_name, is_verified=True, last_login_at=None)
        db.add(user)
        await db.flush()
        outcome = "created"
    membership = (
        await db.execute(select(Membership).where(Membership.organization_id == org_id, Membership.user_id == user.id))
    ).scalar_one_or_none()
    if membership is None:
        db.add(Membership(organization_id=org_id, user_id=user.id, role="owner"))
        await db.flush()
        outcome = "created" if outcome == "created" else "linked"
    return outcome


async def main(email: str, password: str, org_id: uuid.UUID, allow_production: bool) -> int:
    if get_settings().is_production and not allow_production:
        print("Refusing to create a demo user with APP_ENV=production (use --allow-production if you really mean it).")
        return 2
    from app.database.session import AsyncSessionLocal, engine

    try:
        async with AsyncSessionLocal() as db:
            outcome = await create_demo_user(db, email, password, org_id)
            await db.commit()
    except LookupError as exc:
        print(exc)
        return 2
    finally:
        await engine.dispose()
    print({"created": f"Created {email} as owner of organization {org_id}.",
           "linked": f"{email} already existed: added as owner of organization {org_id}.",
           "exists": f"{email} already exists and belongs to organization {org_id}: nothing to do."}[outcome])
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--email", default=DEMO_EMAIL)
    parser.add_argument("--password", default=DEMO_PASSWORD)
    parser.add_argument("--org-id", type=uuid.UUID, default=DEMO_ORG_ID)
    parser.add_argument("--allow-production", action="store_true")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.email, args.password, args.org_id, args.allow_production)))
