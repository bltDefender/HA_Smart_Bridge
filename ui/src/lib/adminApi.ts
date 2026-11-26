// Admin-API: eigener Token, eigener Endpunkt-Pfad (/admin/api, Root-relativ), getrennt vom
// read-only UI-Token (api.ts). Schreibzugriffe (Name/Raum) landen direkt in HA.
const KEY = 'smart-bridge-admin-token';

export function adminToken(): string | null {
  const fromUrl = new URLSearchParams(location.search).get('admin_token');
  if (fromUrl) sessionStorage.setItem(KEY, fromUrl);
  return sessionStorage.getItem(KEY);
}

export function setAdminToken(token: string): void {
  sessionStorage.setItem(KEY, token);
}

function adminUrl(path: string): string {
  // Root-relativ (führendes "/"): /admin/api ist ein eigener Top-Level-Router, unabhängig
  // vom Pfad der aktuellen Seite (anders als /ui/api, das relativ zu /ui/ aufgelöst wird).
  return `/admin/api${path}`;
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const t = adminToken();
  const headers: Record<string, string> = t ? { Authorization: `Bearer ${t}` } : {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const res = await fetch(adminUrl(path), {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined
  });
  if (!res.ok) {
    const detail = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(detail.detail ?? `${res.status} ${res.statusText}`);
  }
  return (await res.json()) as T;
}

export const adminGet = <T>(path: string) => request<T>('GET', path);
export const adminPost = <T>(path: string, body: unknown) => request<T>('POST', path, body);
