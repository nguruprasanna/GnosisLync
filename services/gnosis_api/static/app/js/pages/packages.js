import { environments, get, packageRoles, post, state } from '../api.js';
import { busy, clear, drawer, empty, field, fmtDate, h, promptBox, select, statusBadge, toast, put } from '../ui.js';

export default async function packages(el, { go }) {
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
      roles.length ? h('div', { class: 'row' }, h('span', { class: 'muted small' }, 'Acting as'), roleSel, h('button', { class: 'primary', onclick: create }, 'New package')) : null),
    roles.length ? null : h('div', { class: 'note' }, 'Building and publishing packages needs the Knowledge Steward role.'),
    h('div', { class: 'spacer' }), list);
  void withRole; void go;
  load();
}
