import { NextRequest, NextResponse } from "next/server";

import { forwardRaw } from "@/lib/agency-proxy";

export const dynamic = "force-dynamic";

// /api/org/<organization id>/<agents|knowledge-bases|tools|workflows|conversations|teams|tasks|assignees|usage|sla|billing|clinic-config>/... -> /api/v1/organizations/<id>/... on FastAPI, as the signed-in user.
// Only these resources are relayed (organization settings, members and API keys are not reachable from the dashboard pages).
const ALLOWED = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\/(agents|knowledge-bases|tools|workflows|conversations|teams|tasks|assignees|usage|sla|billing|clinic-config)(\/[0-9a-zA-Z-]+)*$/i;

async function relay(request: NextRequest, { params }: { params: { path: string[] } }) {
  const path = params.path.join("/");
  if (!ALLOWED.test(path)) return NextResponse.json({ detail: "Not found" }, { status: 404 });
  return forwardRaw(request, `/api/v1/organizations/${path}${request.nextUrl.search}`); // the query (status, search, page...) goes along
}

export { relay as GET, relay as POST, relay as PUT, relay as PATCH, relay as DELETE };
