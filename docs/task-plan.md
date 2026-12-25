<!-- markdownlint-disable MD013 -->

# Task plan format (v1)

The **task plan** is the only file the Task Planner and the Field-TM manager
exchange. It is plain GeoJSON, so any GIS tool can read it.

```json
{
  "type": "FeatureCollection",
  "task_plan_version": 1,
  "algorithm": "AVG_BUILDING_VORONOI",
  "params": { "num_buildings": 50 },
  "features": [
    {
      "type": "Feature",
      "geometry": {
        "type": "Polygon",
        "coordinates": [
          [
            [85.3, 27.71],
            [85.31, 27.71],
            [85.31, 27.72],
            [85.3, 27.71]
          ]
        ]
      },
      "properties": {
        "task_id": 1,
        "assigned_group": "team-a",
        "comment": "Chomba, start Monday",
        "colour": "#d63f3f"
      }
    }
  ]
}
```

## Top level

| Key                 | Type   | Notes                                                                                                                                                                      |
| ------------------- | ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `task_plan_version` | int    | Always `1`                                                                                                                                                                 |
| `algorithm`         | string | `DIVIDE_BY_SQUARE`, `SPLIT_BY_ROADS`, `SPLIT_INTO_ROUTES`, `AVG_BUILDING_VORONOI`, `AVG_BUILDING_SKELETON`, or `MANUAL` after edits                                        |
| `params`            | object | Parameters used, e.g. `cell_size` (m), `route_length` (m), `num_buildings` (features per task), `num_enumerators` (number of tasks), `include_minor_roads` or `drop_empty` |

## Each feature (one task)

Geometry (WGS84 lon/lat) is a single `Polygon` for an area to map, or a
`MultiLineString` for a route to travel: connected streets to capture
street-level imagery along. Routes are only for street imagery apps
(Panoramax); ODK and QField need area tasks. Readers should accept a
`LineString` as a one-line route.

| Property         | Type   | Required | Notes                                                         |
| ---------------- | ------ | -------- | ------------------------------------------------------------- |
| `task_id`        | int    | yes      | `1..n`, unique, no gaps                                       |
| `assigned_group` | string | no       | Team label, letters, digits, `_` and `-` only                 |
| `comment`        | string | no       | Free text, e.g. who is doing the task: "Chomba, start Monday" |
| `colour`         | string | no       | `#rrggbb`. Defaults to a colour derived from `assigned_group` |

Readers should ignore unknown properties. The planner may add `feature_count`
(features to map in the task), and `slope_deg` / `hilly` (mean terrain slope,
set by "Divide among teams"). Empty optional values are omitted.

Reference implementation: `src/planner/src/lib/taskPlan.ts`.

## Linking to the planner

Any app can open the planner with its own data. All parameters are optional.
URLs can be absolute or relative to the planner.

| Parameter   | Value                           | Meaning                                                    |
| ----------- | ------------------------------- | ---------------------------------------------------------- |
| `aoi`       | GeoJSON URL                     | Area to split                                              |
| `features`  | GeoJSON URL                     | Features to map, to balance tasks                          |
| `roads`     | GeoJSON URL                     | Lines to split along (default: fetched from OpenStreetMap) |
| `tasks`     | GeoJSON URL                     | Task plan to start from                                    |
| `overlay`   | GeoJSON URL                     | Areas shown for context, e.g. no-fly zones                 |
| `name`      | text                            | Project name                                               |
| `edit`      | `all`, `tasks`, `teams`, `none` | What can change (default `all`)                            |
| `task_type` | `area`, `route`                 | Task kind the app needs (default: either)                  |
| `return_to` | URL                             | Back link, also opened after saving                        |
| `save_to`   | URL                             | Where Save PUTs the task plan                              |

`edit`: `tasks` fixes the area and features, `teams` also fixes the task
shapes, `none` is view only. Save sends the task plan as JSON with the user's
cookies, then opens `return_to`. Without `save_to`, users download the file
and import it in your app.

Other origins must allow the planner with CORS. Cookies are only sent within
the planner's own site (e.g. `*.hotosm.org`).

Example (an app assigning teams to its tasks):

```text
/planner/?name=Wilberforce&edit=teams&return_to=https://example.org/projects/ab
  &aoi=https://example.org/projects/ab/aoi.geojson
  &tasks=https://example.org/projects/ab/tasks.geojson
```

## Field-TM API

- `GET /api/v1/projects/{id}/aoi` and `/task-plan`: anyone who can view the
  project.
- `GET /projects/{id}/task-plan/download`: the same plan as a file named
  `<project name>_tasks_plan.geojson`. The project page's "Download task plan"
  button links here.
- `GET /api/v1/projects/{id}/data-extract`: project managers only.
- `PUT /api/v1/projects/{id}/task-plan`: project managers only. Accepts
  `Polygon`, `MultiPolygon`, `LineString` or `MultiLineString` tasks (at most 5000;
  line tasks only for Panoramax projects), validates the properties
  above (`assigned_group` up to 100 characters, `comment` up to 500), keeps
  `slope_deg` and `hilly`, drops other properties, stamps missing or duplicate `task_id`s and returns
  `{"task_count": n}`. Errors are `422` with a `detail` message.

The project page also accepts a task plan file upload, using the same
validation.
