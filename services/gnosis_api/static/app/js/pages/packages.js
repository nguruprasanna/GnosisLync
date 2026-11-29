import { api, environments, get, packageRoles, post, state } from '../api.js';
import { busy, clear, drawer, empty, errorToast, field, fmtDate, h, promptBox, select, statusBadge, toast, put } from '../ui.js';

// Bundles are signed: keep the server's bytes as they are (re-serialising could change number formatting).
function download(name, body) {
  const url = URL.createObjectURL(new Blob([body], { type: 'application/json' }));
  const a = h('a', { href: url, download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function exportVersion(p, v) {
  try {
    const res = await api('GET', `/v1/packages/${p.package_id}/versions/${v.semver}/export`, { raw: true });
    const body = await res.text();
    const bundle = JSON.parse(body);
    download(`${p.code.replace(/[^A-Za-z0-9._-]+/g, '_')}-${v.semver}.gnosis-bundle.json`, body);
    toast(`Exported ${v.semver}, signed by ${bundle.publisher} (${bundle.key_id}).`, 'ok');
  } catch (e) {
    if (e.code === 'DISTRIBUTION_BLOCKED') toast(`Not exported: ${e.detail}`, 'err');
    else errorToast(e);
  }
}

function importBundle(go, refreshCounts) {
  const file = h('input', { type: 'file', accept: '.json,application/json' });
  const dr = drawer('Import a package bundle', h('div', { class: 'form' },
    h('p', { class: 'small muted' }, 'A bundle from a trusted publisher becomes drafts in the Inbox; they are reviewed here like any other proposal. Items identical to your current knowledge are skipped.'),
    field('Bundle file (.json)', file)), [
    h('button', { class: 'primary', onclick: e => busy(e.currentTarget, async () => {
      const f = file.files[0];
      if (!f) { toast('Choose a bundle file.', 'err'); return; }
      const body = await f.text();
      try { JSON.parse(body); } catch { toast('The file is not a JSON bundle.', 'err'); return; }
      const r = await api('POST', '/v1/package-imports', { text: body, tenant: '' });
      dr.close(); refreshCounts();
      toast(`${r.drafts} drafts created, ${r.unchanged} unchanged.`, 'ok');
      if (r.drafts) go(`inbox?batch=${encodeURIComponent(r.batch_ref)}`);
    }) }, 'Import'),
  ]);
}

async function publisherCard() {
  const card = h('div', { class: 'card flat' });
  try {
    const p = await get('/v1/distribution/publisher');
    put(card, h('h3', {}, '🔏 Distribution'),
      p.signing ? h('dl', { class: 'kv' }, h('dt', {}, 'Signs as'), h('dd', {}, p.signing.publisher), h('dt', {}, 'Key id'), h('dd', {}, h('code', {}, p.signing.key_id)),
        h('dt', {}, 'Public key'), h('dd', {}, h('code', { class: 'small' }, p.signing.public_key)))
        : h('p', { class: 'small muted' }, 'This instance does not sign exports (only the Svarm publisher does).'),
      h('p', { class: 'small' }, p.trusted.length ? `Accepts bundles from: ${p.trusted.map(t => `${t.publisher} (${t.key_ids.join(', ')})`).join('; ')}` : 'No trusted publishers: imports are refused.'));
  } catch (e) { put(card, h('p', { class: 'small muted' }, e.message)); }
  return card;
}

export default async function packages(el, { go, refreshCounts }) {
  const roles = packageRoles();
  const roleSel = select(roles.map(r => ({ value: r.id, label: r.display_name })), roles[0]?.id);
  const list = h('div');
  const withRole = { headers: { 'X-Gnosis-Role': roleSel.value } };
  const opt = () => ({ headers: { 'X-Gnosis-Role': roleSel.value } });

  async function load() {
    const { packages: pkgs } = await get('/v1/packages');
    clear(list, pkgs.length ? h('div', { class: 'stack' }, pkgs.map(p => h('div', { class: 'item', onclick: () => open(p.package_id) },
      h('div', { class: 'body' }, h('div', { class: 'row' }, h('span', { class: 'title' }, `📦 ${p.code}`), h('span', { class: 'grow' }),
        p.latest_published ? h('span', { class: 'badge ok' }, `published ${p.latest_published}`) : h('span', { class: 'badge' }, 'not published')),
        h('div', { class: 'def' }, p.title || ''), h('div', { class: 'meta' }, h('span', { class: 'badge' }, p.scope))))))
      : empty('📦', 'No packages yet', 'A package is an immutable, versioned snapshot of approved knowledge that consuming products read.'));
  }

  async function open(id) {
    const p = await get(`/v1/packages/${id}`);
    const body = h('div', { class: 'stack' },
      h('p', {}, p.title || ''),
      h('div', { class: 'row' }, h('span', { class: 'badge' }, p.scope), p.latest_published ? h('span', { class: 'badge ok' }, `consumers read ${p.latest_published}`) : null),
      p.versions.length ? h('table', { class: 't' }, h('thead', {}, h('tr', {}, ['Version', 'Status', 'Change', 'Items', 'Built', ''].map(x => h('th', {}, x)))),
        h('tbody', {}, p.versions.map(v => h('tr', {},
          h('td', {}, h('strong', {}, v.semver)), h('td', {}, statusBadge(v.status)), h('td', {}, v.level || '—'), h('td', {}, v.member_count), h('td', { class: 'small' }, fmtDate(v.built_at)),
          h('td', { class: 'nowrap' },
            v.status === 'VALIDATING' && roles.length ? h('button', { class: 'sm primary', onclick: e => busy(e.currentTarget, async () => { await post(`/v1/packages/${id}/versions/${v.semver}:publish`, {}, opt()); toast(`Published ${v.semver}.`, 'ok'); dr.close(); open(id); }) }, 'Publish') : null,
            v.status === 'PUBLISHED' && !p.tenant_id ? h('button', { class: 'sm', title: 'Signed bundle for other instances', onclick: () => exportVersion(p, v) }, 'Export') : null,
            v.status === 'PUBLISHED' && roles.length ? h('button', { class: 'sm danger', onclick: async e => { const reason = await promptBox('Withdraw version', 'Reason'); if (reason) await busy(e.currentTarget, async () => { const r = await post(`/v1/packages/${id}/versions/${v.semver}:withdraw`, { reason }, opt()); toast(`Withdrawn. Consumers now read ${r.now_serving || 'nothing'}.`); dr.close(); open(id); }); } }, 'Withdraw') : null,
            h('button', { class: 'sm ghost', onclick: async () => { const m = await get(`/v1/packages/${id}/versions/${v.semver}/manifest`); drawer(`Manifest ${v.semver}`, h('div', {}, h('div', { class: `note ${m.intact ? 'ok' : 'danger'}` }, m.intact ? 'Manifest hash verified ✔' : 'Manifest hash mismatch'), h('pre', {}, JSON.stringify(m.manifest, null, 2)))); } }, 'Manifest')))))) : empty('🫙', 'No versions built yet'));
    const dr = drawer(`📦 ${p.code}`, body, roles.length ? [h('button', { class: 'primary', onclick: e => busy(e.currentTarget, async () => {
      const r = await post(`/v1/packages/${id}/versions`, {}, opt());
      toast(`Built ${r.semver} (${r.status.toLowerCase()}).`, 'ok'); dr.close(); open(id);
    }) }, 'Build next version')] : []);
  }

  function create() {
    const envs = environments();
    const code = h('input', { placeholder: 'e.g. BANK/T24/PROD' });
    const title = h('input', { placeholder: 'e.g. Site knowledge, production' });
    const scope = select([...(envs.length ? [{ value: 'SITE', label: 'Site (one environment)' }] : []), { value: 'PRODUCT', label: 'Product' }, ...(state.me.shared_write ? [{ value: 'GENERIC', label: 'Generic banking (shared)' }] : [])], envs.length ? 'SITE' : 'PRODUCT');
    const env = select(envs.map(e => ({ value: e.environment_id, label: e.label })), state.environment);
    const prod = select(state.catalog.products.map(p => ({ value: p.product_id, label: p.code })), state.catalog.products[0]?.product_id);
    const dr = drawer('New package', h('div', { class: 'form' }, field('Code', code, null, true), field('Title', title), field('Scope', scope), field('Environment (site packages)', env), field('Product (product packages)', prod)), [
      h('button', { class: 'primary', onclick: e => busy(e.currentTarget, async () => {
        const s = scope.value;
        const shared = s === 'GENERIC' || (s === 'PRODUCT' && !state.tenant);
        const r = await post('/v1/packages', { code: code.value.trim(), title: title.value.trim() || null, scope: s, target: shared ? 'SHARED' : 'TENANT',
          environment_id: s === 'SITE' ? env.value : null, product_id: s === 'PRODUCT' ? prod.value : null }, opt());
        dr.close(); toast('Package created.', 'ok'); await load(); open(r.package_id);
      }) }, 'Create'),
    ]);
  }

  put(el, 
    h('div', { class: 'page-head' }, h('div', { class: 'grow' }, h('h1', {}, '📦 Knowledge packages'),
      h('p', {}, 'Packages are what consuming products (RIS Sense, ekSense…) read: immutable, versioned snapshots of approved knowledge. Building picks the version number automatically; publishing is a human decision.')),
      h('div', { class: 'row' },
        roles.length ? [h('span', { class: 'muted small' }, 'Acting as'), roleSel, h('button', { class: 'primary', onclick: create }, 'New package')] : null,
        state.me.is_admin ? h('button', { onclick: () => importBundle(go, refreshCounts) }, '📥 Import bundle') : null)),
    roles.length ? null : h('div', { class: 'note' }, 'Building and publishing packages needs the Knowledge Steward role.'),
    h('div', { class: 'spacer' }), await publisherCard(), h('div', { class: 'spacer' }), list);
  void withRole; void go;
  load();
}
