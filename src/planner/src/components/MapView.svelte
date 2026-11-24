<script lang="ts">
  import { untrack, type Snippet } from 'svelte';
  import type { FeatureCollection, Geometry, LineString, Polygon, Position } from 'geojson';
  import type { ExpressionSpecification, LngLatBoundsLike, Map, MapMouseEvent } from 'maplibre-gl';
  import 'maplibre-gl/dist/maplibre-gl.css';
  import { MapLibre, GeoJSONSource, FillLayer, LineLayer, SymbolLayer, Popup, NavigationControl, ScaleControl, GeolocateControl } from 'svelte-maplibre-gl';
  import { TerraDraw } from '@svelte-maplibre-gl/terradraw';
  import {
    TerraDraw as Draw,
    TerraDrawLineStringMode,
    TerraDrawPolygonMode,
    TerraDrawRectangleMode,
    TerraDrawSelectMode,
  } from 'terra-draw';
  import type { Area } from '../lib/geo';
  import { bbox } from '../lib/geo';
  import { mapColour, UNASSIGNED } from '../lib/colours';
  import { addBlankImage, loadBasemap } from '../lib/basemap';
  import type { Task } from '../lib/taskPlan';

  /** `line` cuts the selected task; `route` adds a route task. */
  export type Tool = 'none' | 'polygon' | 'rectangle' | 'line' | 'route' | 'edit';

  interface Props {
    aoi?: Area | null;
    tasks?: Task[];
    features?: FeatureCollection | null;
    roads?: FeatureCollection | null;
    noFlyZones?: Area | null;
    selected?: number[];
    tool?: Tool;
    /** Geometry loaded into the vertex editor when tool is 'edit'. */
    editing?: Polygon | Area | null;
    fitKey?: number;
    map?: Map;
    onselect?: (id: number | null, additive: boolean) => void;
    ondrawn?: (g: Polygon | LineString) => void;
    onedited?: (g: Polygon) => void;
    onaoi?: (at: Position | null) => void;
    popup?: { key: number; at: Position; content: Snippet } | null;
  }

  let {
    aoi = null, tasks = [], features = null, roads = null, noFlyZones = null, selected = [], tool = 'none', editing = null,
    fitKey = 0, map = $bindable(), onselect, ondrawn, onedited, onaoi, popup = null,
  }: Props = $props();

  const HOT_RED = '#d63f3f';
  // Overlays vanish when zoomed far past the source maxzoom (default 18), so build tiles up to the map's limit.
  const MAX_ZOOM = 22;
  const IS_ROUTE: ExpressionSpecification = ['in', ['geometry-type'], ['literal', ['LineString', 'MultiLineString']]];
  const SELECTED: ExpressionSpecification = ['get', '_selected'];
  // Route tasks are lines; a wide invisible layer makes them easy to click.
  const TASK_LAYERS = ['tasks-fill', 'tasks-hit'];
  const EMPTY: FeatureCollection = { type: 'FeatureCollection', features: [] };

  const modes = [
    new TerraDrawPolygonMode({ styles: { fillColor: HOT_RED, outlineColor: HOT_RED, fillOpacity: 0.15 } }),
    new TerraDrawRectangleMode({ styles: { fillColor: HOT_RED, outlineColor: HOT_RED, fillOpacity: 0.15 } }),
    new TerraDrawLineStringMode({ styles: { lineStringColor: '#111111', lineStringWidth: 3 } }),
    new TerraDrawSelectMode({
      flags: {
        polygon: { feature: { draggable: false, coordinates: { draggable: true, midpoints: true, deletable: true } } },
      },
      styles: { selectedPolygonColor: HOT_RED, selectedPolygonOutlineColor: HOT_RED, selectionPointColor: HOT_RED, midPointColor: '#ffffff' },
    }),
  ];
  const MODE: Record<Tool, string> = { none: 'static', polygon: 'polygon', rectangle: 'rectangle', line: 'linestring', route: 'linestring', edit: 'select' };

  let draw = $state.raw<Draw>();

  const taskData = $derived<FeatureCollection>({
    type: 'FeatureCollection',
    features: tasks.map((t) => ({
      ...t,
      id: t.properties.task_id,
      properties: { ...t.properties, _colour: mapColour(t), _selected: selected.includes(t.properties.task_id) },
    })),
  });
  const asCollection = (g: Area | null): FeatureCollection =>
    g ? { type: 'FeatureCollection', features: [{ type: 'Feature', geometry: g, properties: {} }] } : EMPTY;
  const aoiData = $derived(asCollection(aoi));
  const noFlyData = $derived(asCollection(noFlyZones));

  const round = (g: Polygon): Polygon => ({
    type: 'Polygon',
    coordinates: g.coordinates.map((r) => r.map(([x, y]) => [Math.round(x * 1e7) / 1e7, Math.round(y * 1e7) / 1e7])),
  });

  // Load the geometry being edited into Terra Draw.
  $effect(() => {
    if (!draw) return;
    draw.clear();
    if (tool !== 'edit' || editing?.type !== 'Polygon') return;
    const id = draw.getFeatureId();
    const [res] = draw.addFeatures([{ id, type: 'Feature', geometry: round(editing), properties: { mode: 'polygon' } }]);
    if (res?.valid) draw.selectFeature(id);
    else console.warn('Cannot edit this shape:', res?.reason);
  });

  function onfinish(id: string | number, ctx: { action: string }) {
    if (!draw) return;
    const f = draw.getSnapshotFeature(id);
    if (!f) return;
    if (ctx.action === 'draw') {
      ondrawn?.(f.geometry as Polygon | LineString);
      draw.removeFeatures([id]);
    }
  }

  function onchange(ids: (string | number)[], type: string) {
    if (tool !== 'edit' || type !== 'update' || !draw) return;
    const g = draw.getSnapshotFeature(ids[0])?.geometry;
    if (g?.type === 'Polygon') onedited?.(g as Polygon);
  }

  function fit(geoms: Geometry[]) {
    if (!map || !geoms.length) return;
    map.fitBounds(bbox(geoms) as LngLatBoundsLike, { padding: 40, maxZoom: 17, duration: 0 });
  }

  $effect(() => {
    void fitKey;
    if (!map) return;
    untrack(() => fit(aoi ? [aoi] : tasks.map((t) => t.geometry)));
  });

  function onclick(e: MapMouseEvent) {
    if (tool !== 'none' || !map) return;
    const layers = TASK_LAYERS.filter((id) => map?.getLayer(id));
    const hit = layers.length ? map.queryRenderedFeatures(e.point, { layers })[0] : undefined;
    const ev = e.originalEvent;
    onselect?.(hit ? Number(hit.properties.task_id) : null, ev.shiftKey || ev.ctrlKey || ev.metaKey);
    if (!onaoi) return;
    const onAoi = !hit && map.getLayer('aoi-fill') && map.queryRenderedFeatures(e.point, { layers: ['aoi-fill'] }).length > 0;
    onaoi(onAoi ? [e.lngLat.lng, e.lngLat.lat] : null);
  }

  const basemap = loadBasemap();
</script>

{#await basemap then style}
<MapLibre
  bind:map
  class="map"
  {style}
  onstyleimagemissing={(e) => map && addBlankImage(map, e.id)}
  center={[0, 20]}
  zoom={1.5}
  autoloadGlobalCss={false}
  cursor={tool === 'none' ? undefined : 'crosshair'}
  {onclick}
>
  <NavigationControl position="top-right" />
  <GeolocateControl position="top-right" />
  <ScaleControl position="bottom-left" />

  <GeoJSONSource id="features" data={features ?? EMPTY} maxzoom={MAX_ZOOM}>
    <FillLayer id="features-fill" filter={['==', ['geometry-type'], 'Polygon']} paint={{ 'fill-color': '#555', 'fill-opacity': 0.35 }} />
  </GeoJSONSource>
  <GeoJSONSource id="roads" data={roads ?? EMPTY} maxzoom={MAX_ZOOM}>
    <LineLayer id="roads-line" paint={{ 'line-color': '#777', 'line-width': 1.5, 'line-opacity': 0.6 }} />
  </GeoJSONSource>
  <GeoJSONSource id="no-fly" data={noFlyData} maxzoom={MAX_ZOOM}>
    <FillLayer id="no-fly-fill" paint={{ 'fill-color': '#111', 'fill-opacity': 0.3 }} />
  </GeoJSONSource>
  <GeoJSONSource id="aoi" data={aoiData} maxzoom={MAX_ZOOM}>
    <!-- Invisible, so a click inside the area can open its popup. -->
    <FillLayer id="aoi-fill" paint={{ 'fill-color': HOT_RED, 'fill-opacity': 0 }} />
    <LineLayer id="aoi-line" paint={{ 'line-color': HOT_RED, 'line-width': 3, 'line-dasharray': [2, 1] }} />
  </GeoJSONSource>
  <GeoJSONSource id="tasks" data={taskData} maxzoom={MAX_ZOOM}>
    <FillLayer
      id="tasks-fill"
      filter={['==', ['geometry-type'], 'Polygon']}
      paint={{ 'fill-color': ['get', '_colour'], 'fill-opacity': ['case', SELECTED, 0.6, 0.4] }}
    />
    <LineLayer id="tasks-hit" filter={IS_ROUTE} paint={{ 'line-width': 20, 'line-opacity': 0 }} />
    <!-- White casing keeps boundaries distinct from roads. -->
    <LineLayer
      id="tasks-casing"
      layout={{ 'line-cap': 'round', 'line-join': 'round' }}
      paint={{ 'line-color': '#fff', 'line-width': ['case', IS_ROUTE, ['case', SELECTED, 11, 9], ['case', SELECTED, 6, 4.5]], 'line-opacity': 0.9 }}
    />
    <LineLayer
      id="tasks-line"
      layout={{ 'line-cap': 'round', 'line-join': 'round' }}
      paint={{
        'line-color': ['case', SELECTED, '#111', IS_ROUTE, ['get', '_colour'], ['==', ['get', '_colour'], UNASSIGNED], '#222', ['get', '_colour']],
        'line-width': ['case', IS_ROUTE, ['case', SELECTED, 7, 5], ['case', SELECTED, 3, 2.5]],
      }}
    />
    <SymbolLayer
      id="tasks-label"
      layout={{ 'text-field': ['to-string', ['get', 'task_id']], 'text-font': ['Noto Sans Bold'], 'text-size': 13 }}
      paint={{ 'text-color': '#111', 'text-halo-color': '#fff', 'text-halo-width': 1.5 }}
    />
  </GeoJSONSource>

  {#if popup}
    {#key popup.key}
      <Popup lnglat={popup.at as [number, number]} class="task-popup" maxWidth="16rem" closeButton={false} closeOnClick={false}>
        {@render popup.content()}
      </Popup>
    {/key}
  {/if}

  <TerraDraw mode={MODE[tool]} {modes} bind:draw {onfinish} {onchange} />
</MapLibre>
{/await}
