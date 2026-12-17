// Kept apart from splitter.ts so the main thread can use it without loading the engine.

export const AREA_TOO_LARGE =
  "This area is too big and has too many features to create tasks for. Please explore other options.";

/** The engine ran out of memory on this area (the worker only passes the message on). */
export const isAreaTooLarge = (e: unknown) => e instanceof Error && e.message === AREA_TOO_LARGE;
