import { NextRequest, NextResponse } from "next/server";

import { forward } from "@/lib/agency-proxy";

export const dynamic = "force-dynamic";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const ACTIONS = new Set(["approve", "reject", "status"]);

export async function PATCH(request: NextRequest, { params }: { params: { id: string; action: string } }) {
  if (!UUID.test(params.id) || !ACTIONS.has(params.action)) {
    return NextResponse.json({ detail: "Not found" }, { status: 404 }); // only these routes are relayed
  }
  const body = await request.json().catch(() => ({}));
  return forward(request, `/api/v1/inquiries/${params.id}/${params.action}`, { method: "PATCH", body });
}
