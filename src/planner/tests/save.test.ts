import { describe, expect, it, vi } from "vitest";
import { ApiError } from "../src/lib/io/files";
import { saveTaskPlan } from "../src/lib/io/save";
import { makePlan, type Task } from "../src/lib/taskPlan";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const task: Task = {
  type: "Feature",
  geometry: {
    type: "Polygon",
    coordinates: [
      [
        [0, 0],
        [1, 0],
        [1, 1],
        [0, 0],
      ],
    ],
  },
  properties: { task_id: 1 },
};

const URL = "https://api.example.org/projects/5/task-plan";

describe("saveTaskPlan", () => {
  it("PUTs a validated task plan", async () => {
    const f = vi.fn(async (_url: string, _init?: RequestInit) => json(200, { task_count: 1 }));
    await saveTaskPlan(URL, makePlan([task], "MANUAL"), "include", f);
    const [url, init] = f.mock.calls[0];
    expect(url).toBe(URL);
    expect(init).toMatchObject({
      method: "PUT",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
    });
    expect(JSON.parse(String(init!.body)).task_plan_version).toBe(1);
  });

  it("refuses to send an invalid plan", async () => {
    const f = vi.fn();
    await expect(saveTaskPlan(URL, makePlan([]), "include", f)).rejects.toThrow(/no tasks/);
    expect(f).not.toHaveBeenCalled();
  });

  it.each([
    [401, { detail: "Log in first" }, true, /Log in first/],
    [422, { detail: "bad geometry" }, false, /bad geometry/],
    [500, { detail: [{ msg: "x" }] }, false, /HTTP 500/],
  ])("reports HTTP %i with the app's message", async (status, body, isAuth, msg) => {
    const saving = saveTaskPlan(URL, makePlan([task], "MANUAL"), "include", async () =>
      json(status, body),
    );
    await expect(saving).rejects.toBeInstanceOf(ApiError);
    await expect(saving).rejects.toHaveProperty("isAuth", isAuth);
    await expect(saving).rejects.toThrow(msg);
  });
});
