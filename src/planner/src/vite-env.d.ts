/// <reference types="svelte" />
/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Field-TM's address when the planner is hosted apart from it. Default: same origin. */
  readonly VITE_FIELD_TM_URL?: string;
}
