// Session, workspace and API access. Every call carries the bearer token, the purpose and (when an
// organisation is selected) X-Gnosis-Tenant, exactly like any other API client.
const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { v == null ? localStorage.removeItem(k) : localStorage.setItem(k, v); } catch { /* private mode */ } },
};

export const state = {
  token: store.get('gnosis.token'),
  me: null,
  catalog: null,
  topology: [],
  tenant: store.get('gnosis.tenant') || '',
  environment: store.get('gnosis.environment') || '',
  listeners: new Set(),
};

export class ApiError extends Error {
  constructor(status, code, title, detail) {
    super(detail ? `${title}: ${detail}` : title);
    this.status = status; this.code = code; this.title = title; this.detail = detail;
  }
}

export function onChange(fn) { state.listeners.add(fn); return () => state.listeners.delete(fn); }
function emit() { for (const fn of state.listeners) fn(); }

export function setToken(token) { state.token = token; store.set('gnosis.token', token); }
export function setWorkspace(tenant, environment) {
  state.tenant = tenant || '';
  state.environment = environment || '';
  store.set('gnosis.tenant', state.tenant || null);
  store.set('gnosis.environment', state.environment || null);
  emit();
}

export async function api(method, path, { body, form, text, purpose = 'KNOWLEDGE_ADMIN', tenant, headers = {}, raw = false } = {}) {
  const h = { 'X-Gnosis-Purpose': purpose, ...headers };
  if (state.token) h.Authorization = `Bearer ${state.token}`;
  const t = tenant === undefined ? state.tenant : tenant;
  if (t) h['X-Gnosis-Tenant'] = t;
  let payload;
  if (form) payload = form;
  else if (text !== undefined) { h['Content-Type'] = 'application/json'; payload = text; } // sent byte-for-byte
  else if (body !== undefined) { h['Content-Type'] = 'application/json'; payload = JSON.stringify(body); }
  let res;
  try {
    res = await fetch(path, { method, headers: h, body: payload });
  } catch (e) {
    throw new ApiError(0, 'NETWORK', 'Cannot reach the GnosisLync server', String(e.message || e));
  }
  if (raw && res.ok) return res;
  if (res.status === 204) return null;
  const ct = res.headers.get('content-type') || '';
  const data = ct.includes('json') ? await res.json() : await res.text();
  if (!res.ok) {
    const p = typeof data === 'object' && data ? data : {};
    const err = new ApiError(res.status, p.gnosis_code || `HTTP_${res.status}`, p.title || res.statusText, p.detail);
    if (res.status === 401 && path !== '/v1/auth/login') { logout(); location.hash = '#/login'; }
    throw err;
  }
  return data;
}

export const get = (p, o) => api('GET', p, o);
export const post = (p, body, o = {}) => api('POST', p, { ...o, body });
export const put = (p, body, o = {}) => api('PUT', p, { ...o, body });
export const patch = (p, body, o = {}) => api('PATCH', p, { ...o, body });

export async function login(username, password) {
  const r = await post('/v1/auth/login', { username, password }, { tenant: '' });
  setToken(r.token);
  await loadSession();
}

export function logout() {
  setToken(null);
  state.me = null; state.catalog = null; state.topology = [];
}

export async function refreshToken() {
  const r = await post('/v1/auth/refresh', {}, { tenant: '' });
  setToken(r.token);
  await loadSession();
}

export async function loadSession() {
  state.me = await get('/v1/auth/me', { tenant: '' });
  if (state.me.token_tenants_stale) {
    const r = await post('/v1/auth/refresh', {}, { tenant: '' });
    setToken(r.token);
    state.me = await get('/v1/auth/me', { tenant: '' });
  }
  const codes = state.me.tenants.map(t => t.code);
  if (state.tenant && !codes.includes(state.tenant)) state.tenant = '';
  if (!state.tenant && codes.length) state.tenant = codes[0];
  await reloadTopology();
  state.catalog = await get('/v1/catalog', { tenant: '' });
  emit();
}

export async function reloadTopology() {
  state.topology = (await get('/v1/topology', { tenant: '' })).tenants;
  const envs = environments();
  if (!envs.find(e => e.environment_id === state.environment)) state.environment = envs[0]?.environment_id || '';
  setWorkspace(state.tenant, state.environment);
}

export function currentTenant() { return state.topology.find(t => t.code === state.tenant) || null; }

export function environments(tenantCode = state.tenant) {
  const t = state.topology.find(x => x.code === tenantCode);
  if (!t) return [];
  const out = [];
  for (const s of t.sites) for (const i of s.instances) for (const e of i.environments) {
    out.push({ ...e, label: `${s.code} / ${i.code} / ${e.code}`, product_code: i.product_code, site: s.code, instance: i.code });
  }
  return out;
}

export function envLabel(id) {
  for (const t of state.topology) for (const e of environments(t.code)) if (e.environment_id === id) return `${t.code} · ${e.label}`;
  return id ? String(id).slice(0, 8) : '';
}

export function kind(k) { return state.catalog?.kinds.find(x => x.kind === k) || { kind: k, display_name: k, icon: 'note', allowed_scopes: [] }; }
export function reviewRoles() { return (state.me?.roles || []).filter(r => r.can_review); }
export function packageRoles() { return (state.me?.roles || []).filter(r => r.package_scopes.length); }
export function defaultProductId() {
  const products = state.catalog?.products || [];
  const code = environments().find(e => e.environment_id === state.environment)?.product_code;
  return (products.find(p => p.code === code) || products.find(p => p.code === 'TEMENOS_TRANSACT') || products[0])?.product_id;
}
