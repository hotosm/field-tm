import { beforeEach, describe, expect, it, vi } from "vitest";
import type { FeatureCollection } from "geojson";
import { Planner } from "../src/lib/planner.svelte";
import { engine } from "../src/lib/engine/client";
import { AREA_TOO_LARGE } from "../src/lib/engine/errors";
import {
  checkServerSplit,
  getSplitCapabilities,
  splitOnServer,
  splitRequest,
} from "../src/lib/io/splitServer";
import type { SplitInput } from "../src/lib/engine/splitter";
import type { AreaTask, Task } from "../src/lib/taskPlan";

vi.mock("../src/lib/engine/client", () => ({ engine: { split: vi.fn() } }));
vi.mock("../src/lib/io/postpass", async (actual) => ({
  ...(await actual<typeof import("../src/lib/io/postpass")>()),
  fetchRoads: vi.fn(async () => ({ type: "FeatureCollection", features: [] })),
}));

const square = (x: number): AreaTask["geometry"] => ({
  type: "Polygon",
  coordinates: [
    [
      [x, 0],
      [x + 0.001, 0],
      [x + 0.001, 0.001],
      [x, 0.001],
      [x, 0],
    ],
  ],
});
const AOI = square(0);
const building = (i: number) => ({
  type: "Feature" as const,
  geometry: square(i * 0.00001),
  properties: {},
});
const features = (n: number): FeatureCollection => ({
  type: "FeatureCollection",
  features: Array.from({ length: n }, (_, i) => building(i)),
});
const CAPS = {
  enabled: true,
  tier: "anonymous",
  max_features: 10_000,
  skeleton_max_features: 3_000,
  statement_timeout_s: 45,
  max_body_bytes: 8 * 1024 * 1024,
};
const reply = (body: unknown, init: ResponseInit = {}) =>
  new Response(JSON.stringify(body), { status: 200, ...init });
const input = (
  n: number,
  algorithm: SplitInput["algorithm"] = "AVG_BUILDING_VORONOI",
): SplitInput => ({
  aoi: AOI,
  algorithm,
  params: { num_buildings: 50, drop_empty: true },
  features: features(n),
});
const TASKS = [
  { type: "Feature", geometry: AOI, properties: { task_id: 1, feature_count: 3 } },
] as Task[];

describe("getSplitCapabilities", () => {
  it("returns the limits when the server offers the split", async () => {
    expect(await getSplitCapabilities(async () => reply(CAPS))).toEqual(CAPS);
  });

  it.each([
    ["is disabled", async () => reply({ ...CAPS, enabled: false })],
    ["answers with an error", async () => reply({}, { status: 404 })],
    ["answers every path with a web page", async () => new Response("<html></html>")],
    ["cannot be reached", async () => Promise.reject(new TypeError("Failed to fetch"))],
  ])("returns null when the server %s", async (_, fetchFn) => {
    expect(await getSplitCapabilities(fetchFn)).toBeNull();
  });
});

describe("splitRequest", () => {
  it("sends the area, method, size settings and data, and nothing else", () => {
    const body = JSON.parse(
      splitRequest({ ...input(2), params: { num_buildings: 50, cell_size: 500, route_length: 1 } }),
    );
    expect(body.algorithm).toBe("AVG_BUILDING_VORONOI");
    expect(body.aoi).toEqual(AOI);
    expect(body.params).toEqual({ num_buildings: 50 });
    expect(body.features.features).toHaveLength(2);
    expect(body.roads.features).toEqual([]);
  });

  it("sends the data as the browser engine reads it", () => {
    const point = {
      type: "Feature" as const,
      geometry: { type: "Point" as const, coordinates: [0.0005, 0.0005] },
      properties: { name: "Clinic" },
    };
    const road = {
      type: "Feature" as const,
      geometry: {
        type: "LineString" as const,
        coordinates: [
          [0, 0],
          [0.001, 0.001],
        ],
      },
      properties: {},
    };
    const body = JSON.parse(
      splitRequest({
        ...input(1),
        features: { type: "FeatureCollection", features: [building(0), point] },
        roads: { type: "FeatureCollection", features: [road] },
      }),
    );
    const [polygon, marker] = body.features.features;
    expect(polygon.properties.tags).toEqual({ building: "yes" });
    expect(marker.geometry.type).toBe("Polygon");
    expect(marker.properties.tags).toEqual({ building: "yes", name: "Clinic" });
    expect(body.roads.features).toHaveLength(1);
    expect(body.roads.features[0].properties.tags).toEqual({ highway: "road" });
  });
});

describe("checkServerSplit", () => {
  it("offers the split and says what would be sent", async () => {
    const result = await checkServerSplit(input(100), async () => reply(CAPS));
    expect(result).toMatchObject({ offer: { features: 100, roads: 0 } });
  });

  it("gives a reason when there is no server", async () => {
    const result = await checkServerSplit(input(100), async () => reply({}, { status: 404 }));
    expect(result).toEqual({ reason: expect.stringContaining("not available") });
  });

  it("gives a reason when there is more data than the server takes", async () => {
    const small = { ...CAPS, max_features: 50 };
    const result = await checkServerSplit(input(100), async () => reply(small));
    expect(result).toEqual({ reason: expect.stringContaining("up to 50") });
    const tiny = { ...CAPS, max_body_bytes: 100 };
    expect(await checkServerSplit(input(100), async () => reply(tiny))).toEqual({
      reason: expect.stringContaining("too much data"),
    });
  });
});

describe("splitOnServer", () => {
  it("posts the data and returns the tasks", async () => {
    const fetchFn = vi.fn(async () => reply({ type: "FeatureCollection", features: TASKS }));
    expect(await splitOnServer(input(2), fetchFn)).toEqual(TASKS);
    const [url, init] = fetchFn.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/v1/planner/split");
    expect(init.method).toBe("POST");
  });

  it.each([
    [429, { "Retry-After": "30" }, {}, "busy"],
    [429, {}, {}, "this hour"],
    [413, {}, {}, "too much data"],
    [422, {}, { detail: "Splitting took too long." }, "took too long"],
    [500, {}, {}, "HTTP 500"],
  ])("explains a %s answer", async (status, headers, body, message) => {
    const fetchFn = async () => reply(body, { status, headers });
    await expect(splitOnServer(input(2), fetchFn)).rejects.toThrow(message);
  });
});

describe("Planner, when the browser runs out of memory", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.unstubAllGlobals();
  });

  /** Stub the server: capabilities, and the split if it is asked for. */
  const server = (caps: unknown = CAPS) => {
    const fetchFn = vi.fn(async (url: string, _init?: RequestInit) =>
      String(url).endsWith("/capabilities")
        ? reply(caps)
        : reply({ type: "FeatureCollection", features: TASKS }),
    );
    vi.stubGlobal("fetch", fetchFn);
    return fetchFn;
  };
  const sent = (fetchFn: ReturnType<typeof server>) =>
    fetchFn.mock.calls.filter(([url]) => String(url).endsWith("/split"));

  const overloaded = () => {
    const planner = new Planner("test");
    planner.load({ aoi: AOI, features: features(20) });
    vi.mocked(engine.split).mockRejectedValue(new Error(AREA_TOO_LARGE));
    return planner;
  };

  it("asks before sending anything", async () => {
    const fetchFn = server();
    const planner = overloaded();
    await planner.split("AVG_BUILDING_VORONOI", { num_buildings: 5 });
    expect(planner.serverOffer).toMatchObject({ features: 20, roads: 0 });
    expect(planner.error).toBeNull();
    expect(planner.tasks).toEqual([]);
    expect(sent(fetchFn)).toHaveLength(0);
  });

  it("splits on the server once the user agrees", async () => {
    const fetchFn = server();
    const planner = overloaded();
    await planner.split("AVG_BUILDING_SKELETON", { num_buildings: 5 });
    await planner.acceptServerSplit();
    expect(sent(fetchFn)).toHaveLength(1);
    expect(planner.tasks.map((t) => t.properties.task_id)).toEqual([1]);
    expect(planner.serverOffer).toBeNull();
    expect(planner.algorithm).toBe("AVG_BUILDING_SKELETON");
  });

  it("sends nothing and points at other options when the user says no", async () => {
    const fetchFn = server();
    const planner = overloaded();
    await planner.split("AVG_BUILDING_SKELETON", { num_buildings: 5 });
    planner.declineServerSplit();
    expect(sent(fetchFn)).toHaveLength(0);
    expect(planner.serverOffer).toBeNull();
    expect(planner.error).toContain("Nothing was sent");
    expect(planner.error).toContain("quick");
    await planner.acceptServerSplit();
    expect(sent(fetchFn)).toHaveLength(0);
  });

  it("shows the error and offers nothing when there is no server", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => reply({}, { status: 404 })),
    );
    const planner = overloaded();
    await planner.split("AVG_BUILDING_VORONOI", { num_buildings: 5 });
    expect(planner.serverOffer).toBeNull();
    expect(planner.error).toContain(AREA_TOO_LARGE);
    expect(planner.error).toContain("not available");
  });

  it("shows the error when the data is over the server's limit", async () => {
    server({ ...CAPS, max_features: 5 });
    const planner = overloaded();
    await planner.split("AVG_BUILDING_VORONOI", { num_buildings: 5 });
    expect(planner.serverOffer).toBeNull();
    expect(planner.error).toContain("up to 5");
  });

  it("sends the method the user chose, not the one that failed", async () => {
    const fetchFn = server();
    const planner = overloaded();
    await planner.split("AVG_BUILDING_SKELETON", { num_buildings: 5 });
    await planner.acceptServerSplit("AVG_BUILDING_VORONOI");
    const body = JSON.parse(String(sent(fetchFn)[0][1]?.body));
    expect(body.algorithm).toBe("AVG_BUILDING_VORONOI");
    expect(planner.algorithm).toBe("AVG_BUILDING_VORONOI");
  });

  it("refuses to send with a method the server does not run", async () => {
    const fetchFn = server();
    const planner = overloaded();
    await planner.split("AVG_BUILDING_VORONOI", { num_buildings: 5 });
    await planner.acceptServerSplit("SPLIT_BY_ROADS");
    expect(sent(fetchFn)).toHaveLength(0);
  });

  it("tells the dialog how many features following streets may have on the server", async () => {
    server();
    const planner = overloaded();
    await planner.split("AVG_BUILDING_VORONOI", { num_buildings: 5 });
    expect(planner.serverOffer).toMatchObject({ skeletonMax: 3_000 });
  });

  it("falls back to the general limit when an older server has no skeleton limit", async () => {
    const { skeleton_max_features: _, ...old } = CAPS;
    server(old);
    const planner = overloaded();
    await planner.split("AVG_BUILDING_VORONOI", { num_buildings: 5 });
    expect(planner.serverOffer).toMatchObject({ skeletonMax: 10_000 });
  });

  it("checks what the server offers only once", async () => {
    const fetchFn = server();
    const planner = new Planner("test");
    await planner.loadServerCaps();
    await planner.loadServerCaps();
    expect(fetchFn).toHaveBeenCalledOnce();
    expect(planner.serverCaps).toEqual(CAPS);
  });

  it("knows when there is no server", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => reply({}, { status: 404 })),
    );
    const planner = new Planner("test");
    await planner.loadServerCaps();
    expect(planner.serverCaps).toBeNull();
  });

  it("only offers the server for the similar-sized task methods", async () => {
    const fetchFn = server();
    const planner = overloaded();
    await planner.split("SPLIT_BY_ROADS", {});
    expect(planner.serverOffer).toBeNull();
    expect(planner.error).toBe(AREA_TOO_LARGE);
    expect(fetchFn).not.toHaveBeenCalled();
  });

  it("does not ask about other errors", async () => {
    const fetchFn = server();
    const planner = overloaded();
    vi.mocked(engine.split).mockRejectedValue(new Error("Straight skeleton failed"));
    await planner.split("AVG_BUILDING_SKELETON", { num_buildings: 5 });
    expect(planner.serverOffer).toBeNull();
    expect(planner.error).toBe("Straight skeleton failed");
    expect(fetchFn).not.toHaveBeenCalled();
  });

  it("keeps the other tasks when only the selected ones are split on the server", async () => {
    server();
    const planner = overloaded();
    planner.commit({
      tasks: [1, 2].map((id) => ({
        type: "Feature",
        geometry: square(id * 0.01),
        properties: { task_id: id },
      })) as Task[],
    });
    planner.selected = [1];
    await planner.resplitSelected("AVG_BUILDING_VORONOI", { num_buildings: 5 });
    expect(planner.serverOffer).not.toBeNull();
    await planner.acceptServerSplit();
    expect(planner.tasks).toHaveLength(2);
  });
});
