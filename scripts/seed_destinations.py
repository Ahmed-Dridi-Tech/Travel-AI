"""Seed/refresh the destinations table from data/destinations_gazetteer.json (idempotent upsert).

    python scripts/seed_destinations.py                   # the shared catalogue (the demo organization)
    python scripts/seed_destinations.py --org-id <uuid>   # give one organization its own copy
"""

import argparse
import asyncio
import json
import re
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

if sys.platform == "win32":  # psycopg async cannot use the default Proactor loop
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from sqlalchemy import select  # noqa: E402

from app.core.constants import DEMO_ORG_ID  # noqa: E402
from app.database.models import Destination, Organization  # noqa: E402
from app.database.repositories import destination_repo  # noqa: E402
from app.database.session import AsyncSessionLocal, engine  # noqa: E402

GAZETTEER = ROOT / "data" / "destinations_gazetteer.json"
DESCRIPTIONS = ROOT / "data" / "destinations.json"  # curated content: slug -> description_fr / description_en
_ARABIC = re.compile("[؀-ۿ]")


def to_row(entry: dict, descriptions: dict | None = None) -> dict:  # type: ignore[type-arg]
    """Map a gazetteer entry (+ optional curated descriptions) to Destination columns.
    Destinations without a curated description keep the column untouched: the assistant may only
    state facts that were written into the catalogue."""
    latin = next(n for n in entry["names"] if not _ARABIC.search(n))
    arabic = next((n for n in entry["names"] if _ARABIC.search(n)), None)  # Bali: the Arabic word is a common phrase, so not an alias
    name = latin.title()
    texts = (descriptions or {}).get(entry["slug"], {})
    return {
        **{k: texts[k] for k in ("description_fr", "description_en") if texts.get(k)},
        "slug": entry["slug"],
        "name_fr": entry.get("name_fr", name),  # international entries carry their own FR/EN/AR names
        "name_en": entry.get("name_en", name),
        "name_ar": entry.get("name_ar") or arabic,
        "region": entry["region"],
        "tags": entry["tags"],
        "best_months": entry["best_months"],
        "avg_budget_tnd": entry.get("avg_budget_tnd"),
        "active": True,
    }


def catalogue_entries(destinations: list[dict]) -> list[dict]:  # type: ignore[type-arg]
    """Tunisian and international entries that carry catalogue data. Recognition-only places (e.g. Marseille:
    names but no region/tags) stay in the gazetteer for the NLP and are not stored as destinations."""
    return [e for e in destinations if all(k in e for k in ("region", "tags", "best_months"))]


async def main(org_id: uuid.UUID = DEMO_ORG_ID) -> int:
    entries = catalogue_entries(json.loads(GAZETTEER.read_text(encoding="utf-8"))["destinations"])
    descriptions = json.loads(DESCRIPTIONS.read_text(encoding="utf-8")) if DESCRIPTIONS.exists() else {}
    created = updated = 0
    async with AsyncSessionLocal() as db:
        if await db.get(Organization, org_id) is None:
            print(f"No organization with id {org_id}.")
            await engine.dispose()
            return 2
        for entry in entries:
            row = to_row(entry, descriptions)
            # only this organization's own row: the shared catalogue is read-only from here
            existing = (
                await db.execute(select(Destination).where(Destination.org_id == org_id, Destination.slug == row["slug"]))
            ).scalar_one_or_none()
            if existing is None:
                await destination_repo.create(db, org_id=org_id, **row)
                created += 1
            else:
                await destination_repo.update(db, existing, **{k: v for k, v in row.items() if k != "slug"})
                updated += 1
        await db.commit()
    await engine.dispose()
    international = sum(1 for e in entries if not e.get("tunisian", True))
    print(f"organization {org_id}: {len(entries)} destinations loaded ({len(entries) - international} Tunisian + {international} international; "
          f"{created} created, {updated} updated, {len(descriptions)} with descriptions)")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--org-id", type=uuid.UUID, default=DEMO_ORG_ID, help=f"organization to seed (default: the demo organization, {DEMO_ORG_ID})")
    raise SystemExit(asyncio.run(main(parser.parse_args().org_id)))
