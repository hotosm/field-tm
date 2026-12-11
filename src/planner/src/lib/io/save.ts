import { ApiError, type FetchFn } from "./files";
import type { TaskPlan } from "../taskPlan";
import { serialise } from "../taskPlan";

/** PUTs the task plan to the linking app's `save_to` URL. */
export async function saveTaskPlan(
  url: string,
  plan: TaskPlan,
  credentials: RequestCredentials,
  fetchFn: FetchFn = fetch,
): Promise<void> {
  const res = await fetchFn(url, {
    method: "PUT",
    credentials,
    headers: { "Content-Type": "application/json" },
    body: serialise(plan),
  });
  if (res.ok) return;
  const body = await res.json().catch(() => ({}));
  const detail = typeof body?.detail === "string" ? body.detail : undefined;
  throw new ApiError(res.status, detail ?? `Could not save (HTTP ${res.status})`);
}
