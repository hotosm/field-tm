import type { Feature, FeatureCollection } from "geojson";
import { classify, type SplitAlgorithm, type SplitInput } from "../engine/splitter";
import type { Task } from "../taskPlan";
import { ApiError, type FetchFn } from "./files";

/** The methods Field-TM's server can run, for areas the browser runs out of memory on. */
export const SERVER_ALGORITHMS: SplitAlgorithm[] = [
  "AVG_BUILDING_VORONOI",
  "AVG_BUILDING_SKELETON",
];

/** What the server offers this caller (GET /api/v1/planner/capabilities). */
export interface SplitCapabilities {
  enabled: boolean;
  tier: string;
  max_features: number;
  /** Following streets is slower, so it stops sooner. Missing on older servers. */
  skeleton_max_features?: number;
  statement_timeout_s: number;
  max_body_bytes: number;
}

/** What the user is asked to agree to send. */
export interface ServerOffer {
  features: number;
  roads: number;
  megabytes: number;
  /** How long the server lets a split run. */
  seconds: number;
  /** Most features and roads the server will split following streets. */
  skeletonMax: number;
}

// Set VITE_FIELD_TM_URL at build time when the planner is hosted apart from Field-TM.
const BASE = (import.meta.env.VITE_FIELD_TM_URL ?? "").replace(/\/$/, "");
const url = (path: string) => `${BASE}/api/v1/planner/${path}`;
const credentials: RequestCredentials = BASE ? "include" : "same-origin";

/** Limits for this caller, or null when there is no Field-TM server to split on. */
export async function getSplitCapabilities(
  fetchFn: FetchFn = fetch,
): Promise<SplitCapabilities | null> {
  try {
    const res = await fetchFn(url("capabilities"), {
      credentials,
      signal: AbortSignal.timeout(5000),
    });
    if (!res.ok) return null;
    const caps = await res.json();
    // A static host may answer every path with its index page, so check the shape.
    const valid =
      caps?.enabled === true &&
      typeof caps.max_features === "number" &&
      typeof caps.max_body_bytes === "number";
    return valid ? caps : null;
  } catch {
    return null;
  }
}

/**
 * Features to map and split lines as the browser engine sees them, so the server
 * splits the same data: points and untagged polygons become buildings, and roads
 * without tags still split.
 */
function engineData(input: SplitInput) {
  const { polys, lines } = classify(input.features, input.roads);
  const collection = (list: typeof polys): FeatureCollection => ({
    type: "FeatureCollection",
    features: list.map(
      ({ g, id, t }) =>
        ({
          type: "Feature",
          geometry: g,
          properties: { osm_id: id, tags: t },
        }) as Feature,
    ),
  });
  return { features: collection(polys), roads: collection(lines) };
}

/** The request body: only what the server needs, with the planner's setting names. */
export function splitRequest(input: SplitInput): string {
  const { num_buildings, num_enumerators, include_minor_roads, drop_empty } = input.params;
  return JSON.stringify({
    aoi: input.aoi,
    algorithm: input.algorithm,
    params: { num_buildings, num_enumerators, include_minor_roads, drop_empty },
    ...engineData(input),
  });
}

/** Whether the server can take this data, and what the user would be sending. */
export async function checkServerSplit(
  input: SplitInput,
  fetchFn: FetchFn = fetch,
): Promise<{ offer: ServerOffer } | { reason: string }> {
  const caps = await getSplitCapabilities(fetchFn);
  if (!caps) return { reason: "Field-TM's server is not available here to split it instead." };
  const data = engineData(input);
  const features = data.features.features.length;
  const roads = data.roads.features.length;
  if (features + roads > caps.max_features)
    return {
      reason: `Field-TM's server can split up to ${caps.max_features} features and roads, and this area has ${features + roads}.`,
    };
  const bytes = new TextEncoder().encode(splitRequest(input)).length;
  if (bytes > caps.max_body_bytes)
    return { reason: "There is too much data to send to Field-TM's server." };
  return {
    offer: {
      features,
      roads,
      megabytes: Math.max(0.1, Math.round(bytes / 1e5) / 10),
      seconds: caps.statement_timeout_s,
      skeletonMax: caps.skeleton_max_features ?? caps.max_features,
    },
  };
}

/** Split on the server. Call only after the user has agreed to send their data. */
export async function splitOnServer(input: SplitInput, fetchFn: FetchFn = fetch): Promise<Task[]> {
  const res = await fetchFn(url("split"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: splitRequest(input),
    credentials,
  });
  if (res.ok) return (await res.json()).features;
  if (res.status === 429)
    // Only the server's own busy answer says when to retry.
    throw new ApiError(
      429,
      res.headers.get("Retry-After")
        ? "The server is busy splitting other areas. Try again in a minute."
        : "You have used all the server splits for this hour. Try again later.",
    );
  let detail = "";
  try {
    detail = (await res.json()).detail ?? "";
  } catch {
    /* non-JSON error body */
  }
  throw new ApiError(
    res.status,
    res.status === 413
      ? "There is too much data to send to Field-TM's server."
      : detail || `Field-TM error (HTTP ${res.status})`,
  );
}
