export type FetchFn = (url: string, init?: RequestInit) => Promise<Response>;

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
  get isAuth() {
    return this.status === 401 || this.status === 403;
  }
}

/** Cookies go only to the planner's host and its siblings (field.hotosm.org: *.hotosm.org). */
export function credentialsFor(url: string, here: URL): RequestCredentials {
  const host = new URL(url, here).hostname;
  const parent = here.hostname.split(".").slice(1).join(".");
  const sibling = parent.includes(".") && host.endsWith(`.${parent}`);
  return host === here.hostname || sibling ? "include" : "same-origin";
}

export async function readJsonFile(file: File): Promise<unknown> {
  try {
    return JSON.parse(await file.text());
  } catch {
    throw new Error(`${file.name} is not valid GeoJSON`);
  }
}

export async function fetchJson(
  url: string,
  init?: RequestInit,
  fetchFn: FetchFn = fetch,
): Promise<unknown> {
  const res = await fetchFn(url, init);
  if (!res.ok) throw new ApiError(res.status, `Could not load ${url} (HTTP ${res.status})`);
  return res.json();
}

export function download(filename: string, content: string, type = "application/geo+json") {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const a = Object.assign(document.createElement("a"), { href: url, download: filename });
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
