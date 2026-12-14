<script lang="ts">
  import type { Area } from '../lib/geo';
  import { aoiGeoJSON } from '../lib/exports';
  import { download } from '../lib/io/files';
  import ActionGrid from './ActionGrid.svelte';

  let { aoi }: { aoi: Area } = $props();

  const geojson = () => download('area.geojson', aoiGeoJSON(aoi));
</script>

<ActionGrid>
  <wa-button size="s" appearance="outlined" onclick={geojson} title="GeoJSON for QGIS, JOSM or other tools">GeoJSON</wa-button>
</ActionGrid>
