/** What a role may do in the agent and knowledge screens (the API enforces the same rules; this only hides buttons). */
const RANK: Record<string, number> = { viewer: 1, operator: 2, admin: 3, owner: 4 };

export const atLeast = (role: string, needed: "operator" | "admin") => (RANK[role] ?? 0) >= RANK[needed];
