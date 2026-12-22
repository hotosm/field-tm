<!-- markdownlint-disable MD013 -->

# Field-TM Task Planner

Split an area into mapping tasks, edit them, and assign them to teams. Runs
entirely in the browser (no backend). Output is a [task plan](../../docs/task-plan.md)
GeoJSON file, per-task GPX/GeoJSON, or a share link with a QR code.

## Develop

```bash
pnpm install
pnpm dev        # http://localhost:5173
pnpm test       # vitest (engine tests run PGlite + PostGIS in Node)
pnpm check      # svelte-check
pnpm build      # static site in dist/
SPIKE=1 pnpm vitest run tests/spike.test.ts   # timings, see SPIKE.md
```

AI agents: `.mcp.json` points at the remote Svelte MCP server
(`https://mcp.svelte.dev/mcp`); run its `svelte-autofixer` on components.
Conventions: runes only, `$state.raw` for GeoJSON, logic in plain `.ts`.

## URL parameters

See [Linking to the planner](../../docs/task-plan.md#linking-to-the-planner).
`#task=<base64url GeoJSON>` shows one shared task.

## Server split (API)

For areas too big for the browser engine, the Field-TM API can run the same SQL
on native PostGIS.

- `GET /api/v1/planner/capabilities`: `enabled`, the caller's `tier` and limits
- `POST /api/v1/planner/split`: body `{aoi, algorithm, params, features?, roads?}`
  with `algorithm` one of `AVG_BUILDING_VORONOI` or `AVG_BUILDING_SKELETON`,
  and `params.num_buildings` or `params.num_enumerators`. Returns a GeoJSON
  FeatureCollection of Polygon tasks with `task_id` and `feature_count`, as
  the in-browser engine does (slivers under 1 m² dropped, optional
  `params.drop_empty`).

| Limit                   | No login | Field-TM session |
| ----------------------- | -------- | ---------------- |
| Features and roads      | 10,000   | 20,000           |
| Same, following streets | 10,000   | 20,000           |
| Statement timeout       | 180 s    | 300 s            |

Request body is capped at 8 MB, and each client may make 10 requests an hour.
Over a limit gives a 422. Only one split runs at a time per server process, and
others get a 429 with `Retry-After` instead of queueing.

The planner splits in the browser first. If it runs out of memory on "Similar-sized
tasks, quick" or "following streets", it checks `capabilities`, then asks the user
in a dialog whether to send the area outline, features and roads, and which method
to use (quick or following streets). Only on yes does it call `split`. "Following
streets" is limited to 5,000 features in the browser, so above that it is enabled
when the server can take the data, and a yellow note under the options says Split
will send it to the server and nothing is saved.
On no, nothing is sent and the user is pointed at other ways to split. With no
server, or data over its limits, it shows the usual error. Set
`VITE_FIELD_TM_URL` at build time if the planner is hosted apart from Field-TM
(the server then needs CORS and cookies for that origin); the default is the
same origin.

## Deploy

`dist/` is static and uses relative asset paths (`base: './'`), so it works at
a site root, under any sub-path (GitHub Pages), or at `/planner/` in Field-TM.
Override with `PLANNER_BASE=/x/ pnpm build`. Serve `.wasm` as
`application/wasm` and `*.gz` as-is (no `Content-Encoding`). The build reads
SQL from `../backend/packages/area-splitter/area_splitter/algorithms`, so keep
both directories in the build context.

## Architecture

- `src/lib/taskPlan.ts` task plan types, validation, (de)serialisation.
- `src/lib/engine/`: PGlite + PostGIS in a Web Worker, loaded on first split.
  `splitter.ts` ports the backend splitter and imports its SQL with `?raw`.
- `skeleton.ts`: CGAL wasm replaces `CG_StraightSkeleton`, since PGlite lacks
  SFCGAL. `sql.ts` runs the SQL in two passes around it. Limited to 5000
  features and ~250 tasks; see [SPIKE.md](SPIKE.md) for timings and workarounds.
- `src/lib/exports.ts`, `share.ts`, `history.ts`, `planEdit.ts`, `draft.ts`
  (localStorage autosave), `io/` (files, Field-TM API, PostPass).
- `src/lib/planner.svelte.ts` reactive state; `src/components/` UI only.
- Basemap: OpenFreeMap. Roads: PostPass API (Geofabrik). Features to map (buildings,
  points or lines): upload, e.g. from [export.hotosm.org](https://export.hotosm.org).
  Points and lines become ~2 m squares so the shared building SQL splits them;
  the algorithm IDs keep their `AVG_BUILDING_*` names for backend parity.
- UI: `@hotosm/ui` (WebAwesome, HOT header and tool menu), bundled from npm
  so it works offline. `wa-icon` and the header's mobile menu icon still load
  from the WebAwesome CDN.

## Licences

PGlite's PostGIS build is GPL-2.0-or-later. `straight-skeleton` is MIT, but
bundles CGAL's Straight_skeleton_2, which is GPL-3.0-or-later. Both are
compatible with Field-TM's AGPL-3.0.
