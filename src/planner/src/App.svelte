<script lang="ts">
  import type { LineString, Polygon, Position } from 'geojson';
  import type { Map } from 'maplibre-gl';
  import MapView, { type Tool } from './components/MapView.svelte';
  import AreaStep from './components/AreaStep.svelte';
  import DataStep from './components/DataStep.svelte';
  import SplitStep from './components/SplitStep.svelte';
  import TasksStep from './components/TasksStep.svelte';
  import ExportStep from './components/ExportStep.svelte';
  import TaskDetails from './components/TaskDetails.svelte';
  import TaskActions from './components/TaskActions.svelte';
  import AreaActions from './components/AreaActions.svelte';
  import Legend from './components/Legend.svelte';
  import { Planner } from './lib/planner.svelte';
  import { draftScope, parseMode } from './lib/urlParams';
  import { clearDraft, loadDraft, type Draft } from './lib/draft';
  import { aoiPopupOpen, nextAoiClick, type AoiClick } from './lib/aoiPopup';
  import { featurePoint, toArea, toFeatureCollection, type Area } from './lib/geo';
  import { ApiError, credentialsFor, download, fetchJson } from './lib/io/files';
  import { aoiGeoJSON } from './lib/exports';
  import { isAreaTask, parse, type Task } from './lib/taskPlan';

  const mode = parseMode(location.search, location.hash);
  const readonly = mode.edit === 'none';
  const planner = new Planner(draftScope(mode));
  const fromProject = mode.edit !== 'all';
  const fixedTasks = mode.edit === 'teams';
  const source = mode.name ?? 'the linked project';

  const STEPS = ['Area', 'Data', 'Split', 'Tasks', mode.saveTo ? 'Save' : 'Export'] as const;
  let step = $state(0);

  /** Why a step is unavailable, if it is. */
  function stepLock(i: number): string | undefined {
    if (fixedTasks && i < 3) return `Tasks are set in ${source}`;
    if (fromProject && i === 0) return `The area is set in ${source}`;
    if (i > 2) return planner.tasks.length ? undefined : 'Split the area first';
    if (i > 0 && !planner.aoi) return 'Set the area first';
  }
  const stepDone = $derived([!!planner.aoi, !!planner.features, planner.tasks.length > 0]);
  // A successful split advances automatically, but users can also keep the current split.
  const nextLabel = $derived.by(() => {
    if (step === STEPS.length - 1 || stepLock(step + 1)) return undefined;
    if (step === 2 && planner.busy) return undefined;
    if (step === 1 && !planner.features) return `Skip to ${STEPS[2]}`;
    return `Next: ${STEPS[step + 1]}`;
  });
  let tool = $state<Tool>('none');
  let multi = $state(false);
  let map = $state.raw<Map>();
  let overlay = $state.raw<Area | null>(null);
  let fatal = $state<string | null>(null);
  let draft = $state.raw<Draft | null>(null);
  let pendingEdit = $state.raw<Polygon | null>(null);

  const viewed = $derived(planner.selectedTasks.length === 1 ? planner.selectedTasks[0] : undefined);
  // Downloads and sharing for the selected task, shown on the map while not drawing.
  let popupHiddenFor = $state<number | null>(null);
  const popupTask = $derived(
    !readonly && step === 3 && tool === 'none' && viewed && viewed.properties.task_id !== popupHiddenFor ? viewed : undefined,
  );
  const popupAt = $derived(popupTask ? featurePoint(popupTask.geometry) : null);
  $effect(() => {
    void planner.selected.join();
    popupHiddenFor = null;
  });
  // Downloads for the drawn area, opened by clicking it on the Area step.
  let aoiClick = $state<AoiClick | null>(null);
  const showAoiPopup = $derived(aoiPopupOpen({ readonly, step, tool, hasAoi: !!planner.aoi, click: aoiClick }));
  $effect(() => {
    void planner.aoi;
    aoiClick = null;
  });
  function onaoi(at: Position | null) {
    aoiClick = nextAoiClick(aoiClick?.n ?? 0, at);
  }
  const editing = $derived(
    tool !== 'edit' ? null : step === 0 ? planner.aoi : (planner.selectedTasks.filter(isAreaTask)[0]?.geometry ?? null),
  );

  async function init() {
    try {
      if (mode.task) {
        planner.load({ plan: { type: 'FeatureCollection', task_plan_version: 1, algorithm: 'MANUAL', params: {}, features: [mode.task] } });
        planner.selected = [mode.task.properties.task_id];
        return;
      }
      if (mode.name) document.title = `${mode.name} · Task Planner`;
      const here = new URL(location.href);
      const get = async (url?: string) =>
        url ? toFeatureCollection(await fetchJson(url, { credentials: credentialsFor(url, here) })) : null;
      const [aoi, features, roads, tasks, context] = await Promise.all(
        [mode.aoi, mode.features, mode.roads, mode.tasks, mode.overlay].map(get),
      );
      const plan = tasks?.features.length ? parse(tasks) : null;
      planner.load({ aoi: aoi ? toArea(aoi) : null, features, roads, plan });
      overlay = context?.features.length ? toArea(context) : null;
      step = plan || fixedTasks ? 3 : aoi ? 2 : 0;
      if (!readonly) offerDraft();
    } catch (e) {
      const message = e instanceof Error ? e.message : String(e);
      fatal = e instanceof ApiError && e.isAuth ? `Log in to ${source}, then open the planner again.` : message;
    }
  }

  function offerDraft() {
    const d = loadDraft(planner.scope);
    if (d && (d.plan?.features.length || d.aoi)) draft = d;
  }

  function restoreDraft() {
    if (!draft) return;
    const plan = draft.plan ? parse(draft.plan) : null;
    // Fixed tasks keep the project's shapes; only the draft's assignments come back.
    if (plan && fixedTasks) {
      const props = Object.fromEntries(plan.features.map((t) => [t.properties.task_id, t.properties]));
      plan.features = planner.tasks.map((t) => ({ ...t, properties: props[t.properties.task_id] ?? t.properties }));
    }
    // The project's area and features win over an older draft's.
    const aoi = fromProject ? planner.aoi : draft.aoi;
    const features = fromProject ? planner.features : (draft.features ?? planner.features);
    planner.load({ ...draft, aoi, features, roads: draft.roads ?? planner.roads, plan });
    planner.unsaved = true;
    step = plan || fixedTasks ? 3 : planner.aoi ? 2 : 0;
    draft = null;
  }

  function discardDraft() {
    clearDraft(planner.scope);
    draft = null;
  }

  function onselect(id: number | null, additive: boolean) {
    if (readonly) {
      planner.selected = id == null ? [] : [id];
      return;
    }
    if (id == null) {
      if (!additive && !multi) planner.selected = [];
      return;
    }
    planner.toggleSelect(id, additive || multi);
    // Jump to Tasks to edit the clicked task; the Split step keeps its selection for re-splitting.
    if (step !== 2) step = 3;
  }

  function ondrawn(g: Polygon | LineString) {
    if (g.type === 'Polygon' && (tool === 'polygon' || tool === 'rectangle')) {
      planner.commit({ aoi: g, tasks: [] }, []);
    } else if (g.type === 'LineString' && tool === 'line') {
      planner.splitSelectedByLine(g);
    } else if (g.type === 'LineString' && tool === 'route') {
      planner.addRoute(g);
    }
    tool = 'none';
  }

  function applyEdit() {
    if (pendingEdit) {
      if (step === 0) planner.commit({ aoi: pendingEdit, tasks: [] }, []);
      else if (planner.selected.length === 1) planner.updateGeometry(planner.selected[0], pendingEdit);
    }
    cancelTool();
  }

  function cancelTool() {
    tool = 'none';
    pendingEdit = null;
  }

  // Undoing a split leaves Tasks empty: go back to Split to try again.
  function undo() {
    planner.undo();
    if (step === 3 && !planner.tasks.length) step = planner.aoi ? 2 : 0;
  }

  function onkeydown(e: KeyboardEvent) {
    if (readonly || (e.target as HTMLElement).closest('input, textarea, select')) return;
    if (e.key === 'Escape') {
      if (popupTask && tool === 'none') popupHiddenFor = popupTask.properties.task_id;
      aoiClick = null;
      cancelTool();
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
      e.preventDefault();
      if (e.shiftKey) planner.redo();
      else undo();
    }
  }

  function onbeforeunload(e: BeforeUnloadEvent) {
    if (!readonly && planner.unsaved && planner.tasks.length) e.preventDefault();
  }

  // Leaving a step cancels any drawing tool.
  $effect(() => {
    void step;
    cancelTool();
  });

  type Tab = { label: string; href?: string; clickEvent: () => void };
  const go = (href: string) => () => window.top!.location.assign(href);
  const open = (href: string) => () => window.open(href, '_blank', 'noopener');
  const tabs = $derived<Tab[]>([
    { label: 'Field-TM', clickEvent: open('https://field.hotosm.org') },
    ...(mode.name && mode.returnTo ? [{ label: mode.name, clickEvent: go(mode.returnTo) }] : []),
    { label: 'Task planner', href: location.pathname, clickEvent: () => {} },
    { label: 'Docs', clickEvent: open('https://docs.field.hotosm.org') },
    { label: 'Report a bug', clickEvent: open('https://roadmap.hotosm.org/#tech-request') },
  ]);

  init();
</script>

<svelte:window {onkeydown} {onbeforeunload} />

{#snippet details(task: Task)}
  <TaskDetails {task} readonly {map} title={mode.name} />
{/snippet}

{#snippet taskPopup()}
  {#if popupTask}
    <div class="stack">
      <div class="row popup-head">
        <strong>Task {popupTask.properties.task_id}</strong>
        <wa-button size="s" appearance="plain" onclick={() => (popupHiddenFor = popupTask.properties.task_id)} aria-label="Close">✕</wa-button>
      </div>
      <TaskActions task={popupTask} {map} title={mode.name} compact />
    </div>
  {/if}
{/snippet}

{#snippet aoiPopup()}
  {#if planner.aoi}
    <div class="stack">
      <div class="row popup-head">
        <strong>Area of Interest (AOI)</strong>
        <wa-button size="s" appearance="plain" onclick={() => (aoiClick = null)} aria-label="Close">✕</wa-button>
      </div>
      <AreaActions aoi={planner.aoi} />
    </div>
  {/if}
{/snippet}

<div class="app" class:viewer={readonly}>
  {#if !readonly}
    <hot-header title="Task Planner" logo="./field-tm-logo.svg" size="s" tabs-center-align {tabs}>
      <div slot="auth"><hot-tool-menu></hot-tool-menu></div>
      <div slot="drawer-auth"><hot-tool-menu></hot-tool-menu></div>
    </hot-header>
  {/if}

  <main>
    {#if !readonly}
      <aside class="panel">
        <nav aria-label="Steps" class="steps">
            {#each STEPS as label, i (label)}
              <wa-button
                size="xs"
                variant={step === i ? 'brand' : 'neutral'}
                appearance={step === i ? 'accent' : 'outlined'}
                aria-current={step === i ? 'step' : undefined}
                disabled={!!stepLock(i)}
                title={stepLock(i)}
                onclick={() => (step = i)}>{#if stepDone[i]}✓{:else}<span class="num">{i + 1}.</span>{/if} {label}</wa-button
              >
            {/each}
        </nav>
        <div class="row">
          <wa-button size="s" appearance="outlined" onclick={undo} disabled={!planner.canUndo} title="Undo (Ctrl+Z)">↶ Undo</wa-button>
          <wa-button size="s" appearance="outlined" onclick={() => planner.redo()} disabled={!planner.canRedo} title="Redo (Ctrl+Shift+Z)">↷ Redo</wa-button>
          {#if mode.returnTo}<wa-button size="s" appearance="plain" href={mode.returnTo} target="_top">Back to {mode.name ?? 'project'}</wa-button>{/if}
        </div>

        {#if draft}
          <wa-callout variant="brand" role="status">
            <div class="stack">
              <p>You have an unsaved draft from {new Date(draft.savedAt).toLocaleString()}.</p>
              <div class="row">
                <wa-button size="s" variant="brand" onclick={restoreDraft}>Restore</wa-button>
                <wa-button size="s" appearance="outlined" onclick={discardDraft}>Discard</wa-button>
              </div>
            </div>
          </wa-callout>
        {/if}
        {#if planner.error}
          <wa-callout variant="danger" role="alert">
            <div class="stack">
              <p>{planner.error}</p>
              <div><wa-button size="s" appearance="outlined" onclick={() => (planner.error = null)}>Dismiss</wa-button></div>
            </div>
          </wa-callout>
        {/if}
        {#if planner.busy}<p class="row" role="status" aria-live="polite"><wa-spinner></wa-spinner>{planner.busy}…</p>{/if}

        <section class="step">
          <h2>{STEPS[step]}{step === 1 ? ' (optional)' : ''}</h2>
          {#if step === 0}
            <AreaStep {planner} {map} bind:tool onplan={() => (step = 3)} />
          {:else if step === 1}
            <DataStep {planner} {fromProject} />
          {:else if step === 2}
            <SplitStep {planner} taskType={mode.taskType} {fromProject} ondone={() => (step = 3)} />
          {:else if step === 3}
            <TasksStep
              {planner}
              {map}
              title={mode.name}
              fixed={fixedTasks}
              bind:tool
              bind:multi
              onsplit={() => (step = 2)}
              onactions={viewed && viewed.properties.task_id === popupHiddenFor ? () => (popupHiddenFor = null) : undefined}
            />
          {:else}
            <ExportStep {planner} saveTo={mode.saveTo} returnTo={mode.returnTo} name={mode.name} />
          {/if}
          {#if nextLabel}
            <div><wa-button class="cta" variant="brand" onclick={() => step++}>{nextLabel}</wa-button></div>
          {/if}
        </section>
        <p class="hint">
          <a href="https://github.com/hotosm/field-tm" target="_blank" rel="noopener">Field-TM</a> by HOT. Your plan stays in your browser{mode.saveTo ? ` until you save to ${source}` : '. Download the task plan to keep it'}.
        </p>
      </aside>
    {/if}

    <div class="mapwrap">
      <MapView
        aoi={planner.aoi}
        tasks={planner.tasks}
        features={readonly ? null : planner.features}
        roads={readonly ? null : planner.currentRoads}
        {overlay}
        selected={planner.selected}
        {tool}
        {editing}
        fitKey={planner.fitKey}
        bind:map
        {onselect}
        {ondrawn}
        onedited={(g) => (pendingEdit = g)}
        {onaoi}
        popup={popupTask && popupAt
          ? { key: popupTask.properties.task_id, at: popupAt, content: taskPopup }
          : showAoiPopup && aoiClick
            ? { key: -aoiClick.n, at: aoiClick.at, content: aoiPopup }
            : null}
      />
      {#if planner.aoi}
        <wa-button
          id="map-download-aoi"
          class="map-download"
          size="s"
          appearance="outlined"
          aria-label="Download AOI"
          onclick={() => planner.aoi && download('area.geojson', aoiGeoJSON(planner.aoi))}
        >
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M12 3v12m0 0-4-4m4 4 4-4M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />
          </svg>
        </wa-button>
        <wa-tooltip for="map-download-aoi" placement="right">Download the AOI as a GeoJSON file, for QGIS, JOSM or other tools</wa-tooltip>
      {/if}
      {#if tool === 'edit'}
        <div class="floating row">
          <span>Drag points to reshape. Click a point to delete it.</span>
          <wa-button size="s" variant="brand" onclick={applyEdit} disabled={!pendingEdit}>Apply</wa-button>
          <wa-button size="s" appearance="outlined" onclick={cancelTool}>Cancel</wa-button>
        </div>
      {:else if tool !== 'none'}
        <div class="floating row"><wa-button size="s" appearance="outlined" onclick={cancelTool}>Cancel drawing</wa-button></div>
      {/if}
      {#if readonly}
        <div class="overlay stack">
          {#if mode.task}
            <p class="hint">Shared task. <a href={location.pathname}>Open the Task Planner</a></p>
          {:else if !planner.tasks.length && !fatal}
            <p>No tasks yet.</p>
          {/if}
          <Legend tasks={planner.tasks} />
          {#if viewed}{@render details(viewed)}{:else if planner.tasks.length}<p class="hint">Click a task for details and downloads.</p>{/if}
        </div>
      {/if}
    </div>
  </main>

  <wa-dialog open={!!fatal} label="Something went wrong" onwa-hide={(e: Event) => e.preventDefault()}>
    <p>{fatal}</p>
    {#if mode.tasks}
      <p>
        Or download the task plan from {source}, then <a href={location.pathname}>open the planner without the link</a> and
        load the file in the Area step.
      </p>
    {/if}
    {#if mode.returnTo}<wa-button slot="footer" variant="brand" href={mode.returnTo} target="_top">Back to {mode.name ?? 'project'}</wa-button>{/if}
  </wa-dialog>
</div>
