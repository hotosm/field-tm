<script lang="ts">
  import type { Planner } from '../lib/planner.svelte';
  import { planGeoJSON } from '../lib/exports';
  import { ApiError, credentialsFor, download } from '../lib/io/files';
  import { saveTaskPlan } from '../lib/io/save';

  interface Props {
    planner: Planner;
    saveTo?: string;
    returnTo?: string;
    name?: string;
  }
  let { planner, saveTo, returnTo, name }: Props = $props();
  const project = $derived(name ?? 'the project');
  const saveHost = $derived(saveTo ? new URL(saveTo, location.href).host : '');

  let saved = $state(false);
  let authError = $state(false);
  let downloaded = $state(false);

  function downloadPlan() {
    planner.run('Preparing download', async () => {
      download('task-plan.geojson', planGeoJSON(planner.plan));
      planner.unsaved = false;
      downloaded = true;
    });
  }

  async function save() {
    if (!saveTo) return;
    const url = saveTo;
    saved = false;
    authError = false;
    const ok = await planner.run(`Saving to ${project}`, async () => {
      try {
        await saveTaskPlan(url, planner.plan, credentialsFor(url, new URL(location.href)));
        return true;
      } catch (e) {
        if (e instanceof ApiError && e.isAuth) authError = true;
        throw e;
      }
    });
    if (ok) {
      saved = true;
      planner.unsaved = false;
      if (returnTo) window.top!.location.assign(returnTo);
    }
  }
</script>

{#if !planner.tasks.length}
  <p>Split the area first.</p>
{:else}
  <p>{planner.tasks.length} tasks.</p>
  {#if saveTo}
    <div><wa-button class="cta" variant="brand" onclick={save} disabled={!!planner.busy}>Save tasks & continue</wa-button></div>
    <p class="hint">Sends the task plan to {saveHost}.</p>
    {#if saved}
      <wa-callout variant="success" size="s" role="status">Saved {planner.tasks.length} tasks.{#if returnTo} Returning to the project… <a href={returnTo} target="_top">Go now</a>{/if}</wa-callout>
    {/if}
    {#if authError}
      <wa-callout variant="warning" size="s">Log in to {project} in another tab, then save again. Your work is kept in this browser.</wa-callout>
    {/if}
  {/if}
  {#if !saveTo && !returnTo}
    <wa-callout variant="brand" size="s">
      <strong>To use this in Field-TM:</strong> create a project for the same area, then upload this file
      in the Tasks section of the project page ("Or upload a task plan file"). Or open the task planner
      from the project, import this file in step 1, and save.
    </wa-callout>
  {/if}
  <div>
    <wa-button class={saveTo ? '' : 'cta'} variant={saveTo ? 'neutral' : 'brand'} appearance={saveTo ? 'outlined' : 'accent'} onclick={downloadPlan}>Download task plan (GeoJSON)</wa-button>
    <p class="hint">Keep the file as a backup: you can import it again in step 1 to keep editing.</p>
  </div>
  {#if returnTo && !saveTo}
    <div>
      <wa-button variant="brand" appearance={downloaded ? 'accent' : 'outlined'} href={returnTo} target="_top">Return to {name ?? 'project'}</wa-button>
      {#if !downloaded}<p class="hint">Download the task plan first, so you have the file to import there.</p>{/if}
    </div>
  {/if}
  <p class="hint">
    The task plan is a GeoJSON file with one polygon per task and the assignments. Select a task to download it as GPX or
    GeoJSON, or to share a link and QR code.
  </p>
  {#if planner.unsaved}
    <p class="hint">
      Drafts are kept in this browser only{planner.draftSavedAt ? ` (last saved ${planner.draftSavedAt})` : ''}.
      {saveTo ? 'Save' : 'Download the task plan'} to keep your work.
    </p>
  {/if}
{/if}
