import type { FeatureCollection, LineString, MultiLineString, Polygon } from "geojson";
import { featurePoints, withFeatureCounts } from "./counts";
import { engine } from "./engine/client";
import { AREA_TOO_LARGE, isAreaTooLarge } from "./engine/errors";
import type { SplitAlgorithm, SplitParams } from "./engine/splitter";
import { saveDraft, type Draft } from "./draft";
import { bbox, type Area } from "./geo";
import { History } from "./history";
import { canFetchRoads, fetchRoads } from "./io/postpass";
import { withSlopes } from "./io/terrain";
import { divideAmongTeams } from "./teams";
import { assign, removeTasks, replaceTasks, sumFeatures, type Assignment } from "./planEdit";
import {
  checkServerSplit,
  getSplitCapabilities,
  SERVER_ALGORITHMS,
  splitOnServer,
  type ServerOffer,
  type SplitCapabilities,
} from "./io/splitServer";
import { isAreaTask, makePlan, renumber, type Task, type TaskPlan } from "./taskPlan";

interface Snapshot {
  aoi: Area | null;
  tasks: Task[];
  algorithm: string;
  params: Record<string, unknown>;
}

/** Reactive planner state. Geometry work is delegated to the engine worker. */
export class Planner {
  aoi = $state.raw<Area | null>(null);
  tasks = $state.raw<Task[]>([]);
  algorithm = $state("MANUAL");
  params = $state.raw<Record<string, unknown>>({});
  features = $state.raw<FeatureCollection | null>(null);
  roads = $state.raw<FeatureCollection | null>(null);
  /** The area `roads` were fetched from OSM for; null when the user supplied them. */
  osmRoadsArea = $state.raw<Area | null>(null);
  /** One point per uploaded building, for recounting tasks after edits. */
  points = $derived(featurePoints(this.features));
  selected = $state<number[]>([]);
  busy = $state<string | null>(null);
  error = $state<string | null>(null);
  /** Set when the browser ran out of memory and the user is asked to split on the server. */
  serverOffer = $state.raw<ServerOffer | null>(null);
  /** What the Field-TM server offers; undefined until checked, null when there is none. */
  serverCaps = $state.raw<SplitCapabilities | null | undefined>(undefined);
  canUndo = $state(false);
  canRedo = $state(false);
  /** Changes since the last download or save. */
  unsaved = $state(false);
  draftSavedAt = $state<string | null>(null);
  /** Bumped when the map should zoom to the data. */
  fitKey = $state(0);

  #history: History<Snapshot>;
  #pendingSplit: { algorithm: SplitAlgorithm; params: SplitParams; selected: boolean } | null =
    null;
  #saveTimer: ReturnType<typeof setTimeout> | undefined;

  constructor(public scope: string) {
    this.#history = new History(this.#snapshot());
  }

  get plan(): TaskPlan {
    return makePlan(this.tasks, this.algorithm, this.params);
  }

  get selectedTasks(): Task[] {
    return this.tasks.filter((t) => this.selected.includes(t.properties.task_id));
  }

  #snapshot(): Snapshot {
    return { aoi: this.aoi, tasks: this.tasks, algorithm: this.algorithm, params: this.params };
  }

  #apply(s: Snapshot) {
    this.aoi = s.aoi;
    this.tasks = s.tasks;
    this.algorithm = s.algorithm;
    this.params = s.params;
    const ids = new Set(s.tasks.map((t) => t.properties.task_id));
    this.selected = this.selected.filter((id) => ids.has(id));
    this.canUndo = this.#history.canUndo;
    this.canRedo = this.#history.canRedo;
  }

  commit(changes: Partial<Snapshot>, select?: number[]) {
    const next = { ...this.#snapshot(), ...changes };
    if (changes.tasks && this.points.length)
      next.tasks = withFeatureCounts(next.tasks, this.points);
    this.#history.push(next);
    if (select) this.selected = select;
    this.#apply(next);
    this.unsaved = true;
    this.#autosave();
  }

  /** Replace everything without an undo step (initial load, restore draft). */
  load(d: Partial<Draft> & { algorithm?: string; params?: Record<string, unknown> }) {
    this.features = d.features ?? null;
    // Passing the current roads back in keeps track of the area they were fetched for.
    const roads = d.roads ?? null;
    if (roads !== this.roads) this.osmRoadsArea = null;
    this.roads = roads;
    const s: Snapshot = {
      aoi: d.aoi ?? null,
      tasks: d.features
        ? withFeatureCounts(d.plan?.features ?? [], featurePoints(d.features))
        : (d.plan?.features ?? []),
      algorithm: d.plan?.algorithm ?? d.algorithm ?? "MANUAL",
      params: d.plan?.params ?? d.params ?? {},
    };
    this.#history.reset(s);
    this.selected = [];
    this.#apply(s);
    this.fitKey++;
  }

  setData(kind: "features" | "roads", fc: FeatureCollection | null) {
    this[kind] = fc;
    if (kind === "roads") this.osmRoadsArea = null;
    this.#autosave();
  }

  undo() {
    this.#apply(this.#history.undo());
    this.#autosave();
  }

  redo() {
    this.#apply(this.#history.redo());
    this.#autosave();
  }

  #autosave() {
    clearTimeout(this.#saveTimer);
    this.#saveTimer = setTimeout(() => {
      const ok = saveDraft(this.scope, {
        aoi: this.aoi,
        features: this.features,
        roads: this.roads,
        plan: this.tasks.length ? this.plan : null,
      });
      if (ok) this.draftSavedAt = new Date().toLocaleTimeString();
    }, 800);
  }

  async run<T>(
    label: string,
    fn: (progress: (m: string) => void) => Promise<T>,
  ): Promise<T | undefined> {
    this.busy = label;
    this.error = null;
    try {
      return await fn((m) => (this.busy = m));
    } catch (e) {
      this.error = e instanceof Error ? e.message : String(e);
    } finally {
      this.busy = null;
    }
  }

  /** Roads the user supplied, or OSM roads fetched for the current area. */
  get currentRoads(): FeatureCollection | null {
    const stale = this.osmRoadsArea !== null && this.osmRoadsArea !== this.aoi;
    return stale ? null : this.roads;
  }

  /**
   * Roads, rivers and railways guide task edges. "By roads" and routes need them; the
   * feature-based methods use them when the area is small enough to fetch.
   */
  async #loadRoads(algorithm: SplitAlgorithm, progress: (m: string) => void) {
    const aoi = this.aoi;
    if (algorithm === "DIVIDE_BY_SQUARE" || !aoi || this.currentRoads) return;
    const b = bbox(aoi);
    if (!canFetchRoads(b)) {
      if (algorithm !== "SPLIT_BY_ROADS" && algorithm !== "SPLIT_INTO_ROUTES") return;
      throw new Error(
        "The area is too large to fetch roads from OpenStreetMap. Upload your own in step 2.",
      );
    }
    progress("Fetching roads from OpenStreetMap");
    this.setData("roads", await fetchRoads(b));
    this.osmRoadsArea = aoi;
  }

  /** Fetch roads if the method uses them, then split `area` in the browser or on the server. */
  #splitArea(
    area: Area,
    algorithm: SplitAlgorithm,
    params: SplitParams,
    where: "browser" | "server",
  ) {
    return this.run(where === "server" ? "Splitting on the server" : "Splitting", async (p) => {
      await this.#loadRoads(algorithm, p);
      const input = {
        aoi: area,
        algorithm,
        params,
        features: this.features,
        roads: this.currentRoads,
      };
      if (where === "server") return splitOnServer(input);
      p("Splitting");
      try {
        return await engine.split(input, p);
      } catch (e) {
        if (!isAreaTooLarge(e) || !SERVER_ALGORITHMS.includes(algorithm)) throw e;
        const check = await checkServerSplit(input);
        if ("reason" in check) throw new Error(`${AREA_TOO_LARGE} ${check.reason}`);
        // Nothing is sent until the user agrees; see acceptServerSplit.
        this.serverOffer = check.offer;
      }
    });
  }

  /** Learn once whether the Field-TM server can split big areas here. */
  async loadServerCaps() {
    if (this.serverCaps === undefined) this.serverCaps = await getSplitCapabilities();
  }

  async split(
    algorithm: SplitAlgorithm,
    params: SplitParams,
    where: "browser" | "server" = "browser",
  ) {
    if (!this.aoi) return;
    this.serverOffer = null;
    this.#pendingSplit = { algorithm, params, selected: false };
    const tasks = await this.#splitArea(this.aoi, algorithm, params, where);
    if (tasks) this.commit({ tasks, algorithm, params: { ...params } }, []);
  }

  /** Re-split only the selected tasks, keeping the rest. */
  async resplitSelected(
    algorithm: SplitAlgorithm,
    params: SplitParams,
    where: "browser" | "server" = "browser",
  ) {
    const sel = this.selectedTasks.filter(isAreaTask);
    if (!sel.length) return;
    const aoi: Area =
      sel.length === 1
        ? sel[0].geometry
        : { type: "MultiPolygon", coordinates: sel.map((t) => t.geometry.coordinates) };
    this.serverOffer = null;
    this.#pendingSplit = { algorithm, params, selected: true };
    const parts = await this.#splitArea(aoi, algorithm, params, where);
    if (!parts) return;
    const ids = sel.map((t) => t.properties.task_id);
    const first = Math.min(...ids);
    const tasks = replaceTasks(
      this.tasks,
      ids,
      parts.map((t) => t.geometry),
      parts.map((t) => t.properties.feature_count ?? 0),
    );
    this.commit(
      { tasks, algorithm: "MANUAL" },
      parts.map((_, i) => first + i),
    );
  }

  /** The user agreed to send their data, with the method they chose, to the server. */
  async acceptServerSplit(algorithm?: SplitAlgorithm) {
    const pending = this.#pendingSplit;
    if (!pending || !this.serverOffer) return;
    const chosen = algorithm ?? pending.algorithm;
    if (!SERVER_ALGORITHMS.includes(chosen)) return;
    if (pending.selected) await this.resplitSelected(chosen, pending.params, "server");
    else await this.split(chosen, pending.params, "server");
  }

  /** The user said no: nothing is sent, and they are pointed at other ways to split. */
  declineServerSplit() {
    const pending = this.#pendingSplit;
    this.serverOffer = null;
    this.#pendingSplit = null;
    const quick =
      pending?.algorithm === "AVG_BUILDING_SKELETON" ? "the quick similar-sized tasks, " : "";
    this.error = `${AREA_TOO_LARGE} Nothing was sent. You could try ${quick}larger tasks, a smaller area or the square grid.`;
  }

  async mergeSelected() {
    const sel = this.selectedTasks;
    if (sel.length < 2) return;
    const g = await this.run("Merging", () => engine.merge(sel.map((t) => t.geometry)));
    if (!g) return;
    const ids = sel.map((t) => t.properties.task_id);
    const count = sumFeatures(this.tasks, ids);
    const tasks = replaceTasks(this.tasks, ids, [g], count === undefined ? undefined : [count]);
    this.commit({ tasks, algorithm: "MANUAL" }, [Math.min(...ids)]);
  }

  async splitSelectedByLine(line: LineString) {
    const [t] = this.selectedTasks.filter(isAreaTask);
    if (!t) return;
    const parts = await this.run("Splitting task", () => engine.splitByLine(t.geometry, line));
    if (!parts) return;
    const id = t.properties.task_id;
    this.commit(
      { tasks: replaceTasks(this.tasks, [id], parts), algorithm: "MANUAL" },
      parts.map((_, i) => id + i),
    );
  }

  /** Add a drawn route as a new task, e.g. a path missing from OSM. */
  addRoute(line: LineString) {
    const geometry: MultiLineString = { type: "MultiLineString", coordinates: [line.coordinates] };
    const route: Task = { type: "Feature", geometry, properties: { task_id: 0 } };
    const tasks = renumber([...this.tasks, route]);
    this.commit({ tasks, algorithm: "MANUAL" }, [tasks.length]);
  }

  updateGeometry(id: number, geometry: Polygon) {
    this.commit({ tasks: replaceTasks(this.tasks, [id], [geometry]), algorithm: "MANUAL" }, [id]);
  }

  deleteSelected() {
    this.commit({ tasks: removeTasks(this.tasks, this.selected), algorithm: "MANUAL" }, []);
  }

  /** Score terrain once, then share hilly and flat tasks evenly between teams. */
  async divideAmongTeams(teams: number) {
    const before = this.tasks;
    const scored = await this.run("Scoring terrain", (p) => withSlopes(before, p));
    if (this.tasks !== before) {
      this.error = "Tasks changed while scoring terrain. Divide again.";
      return;
    }
    if (!scored)
      this.error = "Could not load terrain data, so teams were divided by location only.";
    this.commit({ tasks: divideAmongTeams(scored ?? before, teams) }, []);
  }

  /** Assign, then clear the selection so the next task can be picked straight away. */
  assignSelected(patch: Assignment) {
    this.commit({ tasks: assign(this.tasks, this.selected, patch) }, []);
  }

  toggleSelect(id: number, additive: boolean) {
    if (!additive)
      this.selected = this.selected.length === 1 && this.selected[0] === id ? [] : [id];
    else
      this.selected = this.selected.includes(id)
        ? this.selected.filter((s) => s !== id)
        : [...this.selected, id];
  }
}
