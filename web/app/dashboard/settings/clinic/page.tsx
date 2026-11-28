import { redirect } from "next/navigation";

import { ClinicForm } from "@/components/settings/clinic-form";
import { getSession } from "@/lib/auth";

export const dynamic = "force-dynamic";

export default async function ClinicSettingsPage() {
  const session = await getSession();
  if (!session) redirect("/auth/login?next=/dashboard/settings/clinic");
  return <ClinicForm orgId={session.activeOrganization.id} role={session.activeOrganization.role} />;
}
