import { describe, expect, it } from "vitest";
import { ApiError, credentialsFor, fetchJson } from "../src/lib/io/files";

describe("credentialsFor", () => {
  const here = new URL("https://field.hotosm.org/planner/?x=1");

  it("sends cookies within the planner's site", () => {
    expect(credentialsFor("/api/v1/projects/1/aoi", here)).toBe("include");
    expect(credentialsFor("https://api.drone.hotosm.org/api/projects/a", here)).toBe("include");
  });

  it("sends none to other sites", () => {
    expect(credentialsFor("https://raw.githubusercontent.com/a.geojson", here)).toBe("same-origin");
    const uk = new URL("https://planner.example.co.uk/");
    expect(credentialsFor("https://other.co.uk/a.geojson", uk)).toBe("same-origin");
  });
});

describe("fetchJson", () => {
  it("keeps the HTTP status of a failed load", async () => {
    const failed = fetchJson("/a", undefined, async () => new Response("", { status: 401 }));
    await expect(failed).rejects.toBeInstanceOf(ApiError);
    await expect(failed).rejects.toHaveProperty("isAuth", true);
  });
});
