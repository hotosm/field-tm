/** The planner's URL parameters, see docs/task-plan.md. */
import type { Task } from "./taskPlan";
import { decodeTask } from "./share";

/** What the user may change: everything, tasks, team assignments only, or nothing. */
export type Edit = "all" | "tasks" | "teams" | "none";
const EDITS: readonly Edit[] = ["all", "tasks", "teams", "none"];

export type TaskType = "area" | "route";
const TASK_TYPES: readonly TaskType[] = ["area", "route"];

export interface Mode {
  aoi?: string;
  features?: string;
  roads?: string;
  tasks?: string;
  overlay?: string;
  name?: string;
  edit: Edit;
  taskType?: TaskType;
  returnTo?: string;
  saveTo?: string;
  /** A task shared by link (#task=...). */
  task?: Task;
}

/** Lets relative URLs (fetched from this site) pass the http(s) check. */
const RELATIVE_BASE = "https://x";

function httpUrl(v: string | null): string | undefined {
  if (!v) return undefined;
  try {
    return ["http:", "https:"].includes(new URL(v, RELATIVE_BASE).protocol) ? v : undefined;
  } catch {
    return undefined;
  }
}

const oneOf = <T extends string>(v: string | null, values: readonly T[]) =>
  values.find((x) => x === v);

export function parseMode(search: string, hash = ""): Mode {
  const q = new URLSearchParams(search);
  const h = new URLSearchParams(hash.replace(/^#/, ""));
  const shared = h.get("task") ?? q.get("task");
  const task = shared ? decodeTask(shared) : null;
  if (task) return { edit: "none", task };
  const url = (k: string) => httpUrl(q.get(k));
  return {
    aoi: url("aoi"),
    features: url("features"),
    roads: url("roads"),
    tasks: url("tasks"),
    overlay: url("overlay"),
    name: q.get("name") || undefined,
    edit: oneOf(q.get("edit"), EDITS) ?? "all",
    taskType: oneOf(q.get("task_type"), TASK_TYPES),
    returnTo: url("return_to"),
    saveTo: url("save_to"),
  };
}

/** One draft per set of input URLs, so each linked project has its own. */
export function draftScope(mode: Mode): string {
  const inputs = [mode.aoi, mode.features, mode.roads, mode.tasks].filter(Boolean);
  return inputs.length ? inputs.join(" ") : "standalone";
}
