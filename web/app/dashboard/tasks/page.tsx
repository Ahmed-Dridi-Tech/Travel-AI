import { redirect } from "next/navigation";

import { TasksBoard } from "@/components/tasks/tasks-board";
import { getSession } from "@/lib/auth";

export const dynamic = "force-dynamic";

export default async function TasksPage() {
  const session = await getSession();
  if (!session) redirect("/auth/login?next=/dashboard/tasks");
  return <TasksBoard orgId={session.activeOrganization.id} role={session.activeOrganization.role} />;
}
