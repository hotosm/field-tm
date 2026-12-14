<script lang="ts">
  import type { Map } from 'maplibre-gl';
  import type { Planner } from '../lib/planner.svelte';
  import type { Tool } from './MapView.svelte';
  import { areaM2, squareAround, toArea, type Area } from '../lib/geo';
  import { aoiGeoJSON } from '../lib/exports';
  import { download, readJsonFile } from '../lib/io/files';
  import { isTaskPlan, parse } from '../lib/taskPlan';

  let { planner, map, tool = $bindable(), onplan }: { planner: Planner; map?: Map; tool: Tool; onplan?: () => void } = $props();

  let fileInput = $state<HTMLInputElement>();
  // A new area won't match this, so the create controls close again by themselves.
  let areaBeingReplaced = $state.raw<Area | null>(null);
  const creating = $derived(!planner.aoi || planner.aoi === areaBeingReplaced);
  const km2 = $derived(planner.aoi ? areaM2(planner.aoi) / 1e6 : 0);

  function importPlan(json: unknown) {
    const plan = parse(json);
    planner.load({ aoi: toArea(plan), plan, features: planner.features, roads: planner.roads });
    planner.unsaved = true;
    onplan?.();
  }

  /** An area file, or a task plan (detected) to keep editing. */
  async function upload(e: Event) {
    const input = e.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    await planner.run('Reading file', async () => {
      const json = await readJsonFile(file);
      if (isTaskPlan(json)) return importPlan(json);
      planner.commit({ aoi: toArea(json), tasks: [] }, []);
      planner.fitKey++;
    });
  }

  function square(e: Event) {
    const { item } = (e as CustomEvent<{ item: { value: string } }>).detail;
    const sizeMetres = Number(item.value);
    const c = map?.getCenter();
    if (!c) return;
    planner.commit({ aoi: squareAround([c.lng, c.lat], sizeMetres), tasks: [] }, []);
    planner.fitKey++;
  }
</script>

{#if planner.aoi}
  <p><strong>Area:</strong> {km2 < 1 ? `${Math.round(km2 * 100) / 100}` : Math.round(km2 * 10) / 10} km²</p>
  <div class="row">
    <wa-button size="s" appearance="outlined" disabled={planner.aoi.type !== 'Polygon'} onclick={() => (tool = 'edit')}>Edit shape</wa-button>
    <wa-button size="s" appearance="outlined" onclick={() => planner.aoi && download('area.geojson', aoiGeoJSON(planner.aoi))}>Download area</wa-button>
    <wa-button size="s" variant="danger" appearance="outlined" onclick={() => planner.commit({ aoi: null, tasks: [] }, [])}>Clear</wa-button>
    <wa-button size="s" appearance="plain" onclick={() => (areaBeingReplaced = creating ? null : planner.aoi)}>{creating ? 'Keep this area' : 'Replace area'}</wa-button>
  </div>
{/if}

{#if creating}
  <p>Draw the area to map, or upload a file.</p>
  <wa-button-group label="Draw an area">
    <wa-button size="s" variant={tool === 'polygon' ? 'brand' : 'neutral'} appearance={tool === 'polygon' ? 'accent' : 'outlined'} onclick={() => (tool = tool === 'polygon' ? 'none' : 'polygon')}>Polygon</wa-button>
    <wa-button size="s" variant={tool === 'rectangle' ? 'brand' : 'neutral'} appearance={tool === 'rectangle' ? 'accent' : 'outlined'} onclick={() => (tool = tool === 'rectangle' ? 'none' : 'rectangle')}>Rectangle</wa-button>
    <wa-dropdown onwa-select={square}>
      <wa-button slot="trigger" size="s" appearance="outlined" with-caret>Square</wa-button>
      <wa-dropdown-item value="500">500 m around map centre</wa-dropdown-item>
      <wa-dropdown-item value="1000">1 km around map centre</wa-dropdown-item>
      <wa-dropdown-item value="2000">2 km around map centre</wa-dropdown-item>
      <wa-dropdown-item value="5000">5 km around map centre</wa-dropdown-item>
    </wa-dropdown>
  </wa-button-group>
  {#if tool === 'polygon'}<p class="hint">Click to add points; click the first point to finish.</p>{/if}
  {#if tool === 'rectangle'}<p class="hint">Click two opposite corners.</p>{/if}
  <div class="row">
    <wa-button size="s" appearance="outlined" onclick={() => fileInput?.click()}>Upload file</wa-button>
    <input bind:this={fileInput} type="file" accept=".geojson,.json,application/geo+json,application/json" onchange={upload} hidden />
  </div>
  <p class="hint">A GeoJSON area, or a task plan you downloaded earlier to keep editing (its tasks, teams and comments are kept).</p>
{/if}
