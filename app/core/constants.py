"""Constants shared by the models, the migration, the seed scripts and the request dependencies."""

import uuid

# The organization that owns everything created before multi-tenancy, and what an unauthenticated demo request uses.
# One definition: models, the migration, scripts and dependencies import it from here.
DEMO_ORG_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
DEMO_ORG_NAME = "Demo Agency"
DEMO_ORG_SLUG = "demo-agency"

ROLES = ("owner", "admin", "operator", "viewer")
INDUSTRIES = ("travel", "medical", "realestate")
PLANS = ("starter", "growth", "business", "enterprise")
