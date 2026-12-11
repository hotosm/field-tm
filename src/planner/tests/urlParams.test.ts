import { describe, expect, it } from "vitest";
import { draftScope, parseMode } from "../src/lib/urlParams";
import { decodeTask, encodeTask, shareUrl } from "../src/lib/share";
import type { Task } from "../src/lib/taskPlan";

const t: Task = {
  type: "Feature",
  geometry: {
    type: "Polygon",
    coordinates: [
      [
        [85.123456789, 27.7],
        [85.2, 27.7],
        [85.2, 27.8],
        [85.123456789, 27.7],
      ],
    ],
  },
  properties: { task_id: 3, assigned_group: "team-a", comment: "Ñamaste ✓", feature_count: 9 },
};

describe("parseMode", () => {
  it("defaults to standalone editing", () => {
    expect(parseMode("")).toEqual({
      aoi: undefined,
      features: undefined,
      roads: undefined,
      tasks: undefined,
      overlay: undefined,
      name: undefined,
      edit: "all",
      taskType: undefined,
      returnTo: undefined,
      saveTo: undefined,
    });
  });

  it("reads http(s) or relative URLs and ignores unsafe schemes", () => {
    const m = parseMode(
      "?aoi=https://example.org/a.geojson&features=javascript:alert(1)&roads=data/r.geojson" +
        "&tasks=/api/t&overlay=https://example.org/o.geojson",
    );
    expect(m).toMatchObject({
      aoi: "https://example.org/a.geojson",
      features: undefined,
      roads: "data/r.geojson",
      tasks: "/api/t",
      overlay: "https://example.org/o.geojson",
    });
  });

  it("reads return_to, rejecting unsafe schemes", () => {
    const back = "https://drone.hotosm.org/projects/ab";
    expect(parseMode(`?return_to=${encodeURIComponent(back)}`).returnTo).toBe(back);
    expect(parseMode("?return_to=/projects/12").returnTo).toBe("/projects/12");
    expect(parseMode("?return_to=javascript:alert(1)").returnTo).toBeUndefined();
  });

  it("reads the name, edit level and task type, ignoring unknown values", () => {
    expect(parseMode("?name=Wilberforce&edit=teams&task_type=route")).toMatchObject({
      name: "Wilberforce",
      edit: "teams",
      taskType: "route",
    });
    expect(parseMode("?edit=everything&task_type=point")).toMatchObject({
      edit: "all",
      taskType: undefined,
    });
  });

  it("reads save_to, rejecting unsafe schemes", () => {
    expect(parseMode("?save_to=/api/v1/projects/12/task-plan").saveTo).toBe(
      "/api/v1/projects/12/task-plan",
    );
    expect(parseMode("?save_to=javascript:alert(1)").saveTo).toBeUndefined();
  });

  it("reads a shared task from the hash or query, view only", () => {
    const enc = encodeTask(t);
    const m = parseMode("", `#task=${enc}`);
    expect(m).toMatchObject({ edit: "none", task: { properties: { task_id: 3 } } });
    expect(parseMode(`?task=${enc}`).task).toBeDefined();
    expect(parseMode("", "#task=garbage")).toMatchObject({ edit: "all" });
    expect(parseMode("", "#task=garbage").task).toBeUndefined();
  });
});

describe("draftScope", () => {
  it("keeps drafts per set of input files", () => {
    const a = draftScope(parseMode("?aoi=/p/1/aoi&tasks=/p/1/tasks&name=One"));
    const b = draftScope(parseMode("?aoi=/p/2/aoi&tasks=/p/2/tasks&name=One"));
    expect(a).not.toBe(b);
    expect(draftScope(parseMode("?aoi=/p/1/aoi&tasks=/p/1/tasks&name=Renamed"))).toBe(a);
    expect(draftScope(parseMode(""))).toBe("standalone");
  });
});

describe("share", () => {
  it("round-trips a task, rounding coordinates and dropping counts", () => {
    const back = decodeTask(encodeTask(t))!;
    expect(back.properties).toEqual({ task_id: 3, assigned_group: "team-a", comment: "Ñamaste ✓" });
    expect(back.geometry.coordinates[0][0]).toEqual([85.123457, 27.7]);
  });

  it("builds a link without the original query", () => {
    const url = shareUrl(t, "https://example.org/planner/?fieldtm=3#x");
    expect(url).toMatch(/^https:\/\/example\.org\/planner\/#task=[\w-]+$/);
  });

  it("rejects tampered payloads", () => {
    const bad = btoa(
      JSON.stringify({
        type: "Feature",
        geometry: { type: "Point", coordinates: [0, 0] },
        properties: {},
      }),
    );
    expect(decodeTask(bad)).toBeNull();
  });
});
