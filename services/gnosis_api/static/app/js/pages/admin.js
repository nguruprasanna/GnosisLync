import { get, patch, post, refreshToken, reloadTopology, state } from '../api.js';
import { busy, clear, drawer, empty, field, fmtDate, h, modal, nice, select, toast, put } from '../ui.js';

export default async function admin(el, { params, render }) {
  let tab = params.get('tab') || 'users';
  const tabs = h('div', { class: 'tabs' });
  const pane = h('div');
  const paintTabs = () => clear(tabs, [['users', '👥 Users'], ['orgs', '🏦 Organisations'], ['roles', '🎓 Roles']].map(([v, l]) =>
    h('button', { class: v === tab ? 'on' : '', onclick: () => { tab = v; history.replaceState(null, '', `#/admin?tab=${v}`); paintTabs(); show(); } }, l)));
  async function show() {
    clear(pane);
    if (tab === 'users') await users(pane);
    else if (tab === 'orgs') await orgs(pane, render);
    else await rolesTab(pane);
  }
  put(el, h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, '🛠️ Administration'),
    h('p', {}, 'Accounts, organisations (banks) with their sites, systems and environments, and the role profiles that decide who may review what.'))), tabs, pane);
  paintTabs(); await show();
}

// ------------------------------------------------------------------ users
async function users(pane) {
  const [{ users: list }, { roles }] = await Promise.all([get('/v1/admin/users'), get('/v1/admin/roles')]);
  const orgs = state.topology;
  const orgName = id => orgs.find(t => t.tenant_id === id)?.code || String(id).slice(0, 8);
  put(pane, 
    h('div', { class: 'row' }, h('div', { class: 'grow muted' }, `${list.length} account(s). Reviewers need a role with review authority; nobody can approve their own proposals.`),
      h('button', { class: 'primary', onclick: () => edit(null) }, '➕ New user')),
    h('div', { class: 'spacer' }),
    h('table', { class: 't' }, h('thead', {}, h('tr', {}, ['User', 'Type', 'Roles', 'Organisations', 'Last sign-in', ''].map(x => h('th', {}, x)))),
      h('tbody', {}, list.map(u => h('tr', { class: 'click', onclick: () => edit(u) },
        h('td', {}, h('strong', {}, u.display_name), h('div', { class: 'small muted' }, u.username), u.active ? null : h('span', { class: 'badge danger' }, 'inactive')),
        h('td', {}, u.human ? 'Person' : h('span', { class: 'badge accent' }, 'Service'), u.is_admin ? h('span', { class: 'badge violet' }, 'Admin') : null),
        h('td', { class: 'small' }, u.roles.map(r => roles.find(x => x.id === r)?.display_name || r).join(', ') || '—'),
        h('td', { class: 'small' }, u.tenant_ids.map(orgName).join(', ') || '—'),
        h('td', { class: 'small nowrap' }, fmtDate(u.last_login_at) || '—'),
        h('td', {}, '›'))))),
  );

  function edit(u) {
    const isNew = !u;
    const username = h('input', { value: u?.username || '', disabled: !isNew, placeholder: 'lowercase, e.g. lena.k' });
    const name = h('input', { value: u?.display_name || '' });
    const email = h('input', { value: u?.email || '', type: 'email' });
    const password = h('input', { type: 'password', autocomplete: 'new-password', placeholder: isNew ? 'At least 10 characters' : 'Leave empty to keep' });
    const service = h('input', { type: 'checkbox', checked: u ? !u.human : false, disabled: !isNew });
    const isAdmin = h('input', { type: 'checkbox', checked: u?.is_admin });
    const shared = h('input', { type: 'checkbox', checked: u?.shared_write });
    const active = h('input', { type: 'checkbox', checked: u ? u.active : true });
    const roleBoxes = roles.map(r => ({ r, c: h('input', { type: 'checkbox', checked: u?.roles.includes(r.id) }) }));
    const orgBoxes = orgs.map(t => ({ t, c: h('input', { type: 'checkbox', checked: u?.tenant_ids.includes(t.tenant_id) }) }));
    const body = h('div', { class: 'form' },
      h('div', { class: 'two' }, field('Username', username, null, true), field('Display name', name, null, true)),
      h('div', { class: 'two' }, field('Email', email), field(isNew ? 'Password' : 'Reset password', password, null, isNew)),
      h('label', { class: 'check' }, service, 'Service account (API integrations; can propose, never approve or sign in)'),
      h('h4', {}, 'Roles'),
      h('div', { class: 'stack' }, roleBoxes.map(({ r, c }) => h('label', { class: 'check' }, c, h('span', {}, h('strong', {}, r.display_name),
        h('span', { class: 'small muted' }, r.max_significance ? ` — reviews ${r.review_domains.join(', ') || 'any domain'} up to ${nice(r.max_significance)}` : ' — no review authority',
          r.package_scopes.length ? '; builds & publishes packages' : ''))))),
      h('h4', {}, 'Organisations'),
      orgs.length ? h('div', { class: 'chips' }, orgBoxes.map(({ t, c }) => h('label', { class: 'check' }, c, `${t.code} — ${t.name}`))) : h('p', { class: 'muted small' }, 'No organisations yet.'),
      h('h4', {}, 'Permissions'),
      h('label', { class: 'check' }, shared, 'May propose shared knowledge (generic banking / shared product)'),
      h('label', { class: 'check' }, isAdmin, 'Administrator (accounts, organisations, database sources)'),
      isNew ? null : h('label', { class: 'check' }, active, 'Active'));
    const dr = drawer(isNew ? 'New user' : `Edit ${u.username}`, body, [
      !isNew && !u.human ? h('button', { onclick: e => busy(e.currentTarget, async () => {
        const days = 90;
        const r = await post(`/v1/admin/users/${u.user_id}/tokens`, { ttl_days: days }, { tenant: '' });
        await modal('API token', h('div', { class: 'stack' }, h('div', { class: 'note warn' }, 'Copy it now; it is not shown again. Revoke it by deactivating the account or choosing “Revoke all tokens”.'), h('textarea', { rows: 5, value: r.token, readonly: true })), done => [h('button', { class: 'primary', onclick: () => done(true) }, 'Done')]);
      }) }, '🔑 Issue API token (90 days)') : null,
      !isNew ? h('button', { class: 'ghost', onclick: e => busy(e.currentTarget, async () => { await patch(`/v1/admin/users/${u.user_id}`, { revoke_tokens: true }, { tenant: '' }); toast('All tokens for this user are revoked.', 'ok'); }) }, 'Revoke all tokens') : null,
      h('button', { class: 'primary', onclick: e => busy(e.currentTarget, async () => {
        const body = {
          display_name: name.value.trim(), email: email.value.trim() || null,
          roles: roleBoxes.filter(x => x.c.checked).map(x => x.r.id), tenant_ids: orgBoxes.filter(x => x.c.checked).map(x => x.t.tenant_id),
          is_admin: isAdmin.checked, shared_write: shared.checked,
        };
        if (password.value) body.password = password.value;
        if (isNew) await post('/v1/admin/users', { ...body, username: username.value.trim().toLowerCase(), human: !service.checked }, { tenant: '' });
        else await patch(`/v1/admin/users/${u.user_id}`, { ...body, active: active.checked }, { tenant: '' });
        toast(isNew ? 'User created.' : 'User updated.', 'ok');
        dr.close();
        if (!isNew && u.user_id === state.me.user_id) { toast('Your own account changed — please sign in again.'); location.reload(); return; }
        clear(pane); users(pane);
      }) }, isNew ? 'Create user' : 'Save'),
    ]);
  }
}

// ------------------------------------------------------------------ organisations
async function orgs(pane, render) {
  const products = state.catalog.products;
  put(pane, 
    h('div', { class: 'row' }, h('div', { class: 'grow muted' }, 'An organisation is a bank (tenant). Its knowledge is isolated from every other organisation. Inside it: sites → core-banking systems → environments (PROD, UAT…).'),
      h('button', { class: 'primary', onclick: newOrg }, '➕ New organisation')),
    h('div', { class: 'spacer' }),
    state.topology.length ? h('div', { class: 'stack' }, state.topology.map(t => orgCard(t)))
      : empty('🏦', 'No organisations yet', 'Create your bank as the first organisation.'));

  function orgCard(t) {
    return h('div', { class: 'card tree' },
      h('div', { class: 'row' }, h('h3', { class: 'grow' }, `🏦 ${t.code} — ${t.name}`), h('span', { class: 'badge' }, t.data_region),
        h('button', { class: 'sm', onclick: () => newSite(t) }, '+ Site')),
      t.sites.length ? h('ul', {}, t.sites.map(s => h('li', {}, h('div', { class: 'row' }, h('strong', {}, `📍 ${s.code}`), h('span', { class: 'muted' }, s.name), h('button', { class: 'sm ghost', onclick: () => newInstance(t, s) }, '+ System')),
        h('ul', {}, s.instances.map(i => h('li', {}, h('div', { class: 'row' }, `🖥️ ${i.code}`, h('span', { class: 'badge' }, i.product_code), h('button', { class: 'sm ghost', onclick: () => newEnv(t, i) }, '+ Environment')),
          h('ul', {}, i.environments.map(e => h('li', {}, `🌐 ${e.code} `, h('span', { class: 'badge' }, e.env_class), ' ', h('span', { class: 'small muted' }, `${e.release_code}${e.runtime ? ' · ' + e.runtime : ''}`))))))))))
        : h('p', { class: 'muted small' }, 'No sites yet.'));
  }

  async function after(msg) {
    toast(msg, 'ok');
    await refreshToken();
    await reloadTopology();
    render();
  }
  const ask = (title, fields) => modal(title, h('div', { class: 'form' }, fields.map(([l, c, help]) => field(l, c, help))), done => [h('button', { onclick: () => done(false) }, 'Cancel'), h('button', { class: 'primary', onclick: () => done(true) }, 'Create')]);

  async function newOrg() {
    const code = h('input', { placeholder: 'e.g. ACMEBANK' });
    const name = h('input', { placeholder: 'e.g. Acme Bank plc' });
    const region = h('input', { value: 'EU' });
    if (!(await ask('New organisation', [['Code (capitals, digits, - _)', code], ['Name', name], ['Data region', region]]))) return;
    await busy(null, async () => {
      await post('/v1/tenants', { code: code.value.trim().toUpperCase(), name: name.value.trim(), data_region: region.value.trim() || 'EU' }, { tenant: '' });
      await after('Organisation created. You have been given access to it.');
    });
  }
  async function newSite(t) {
    const code = h('input', { placeholder: 'e.g. HQ' });
    const name = h('input', { placeholder: 'e.g. Head office' });
    if (!(await ask(`New site in ${t.code}`, [['Code', code], ['Name', name]]))) return;
    await busy(null, async () => { await post('/v1/sites', { code: code.value.trim().toUpperCase(), name: name.value.trim() }, { tenant: t.code }); await after('Site created.'); });
  }
  async function newInstance(t, s) {
    const code = h('input', { placeholder: 'e.g. T24-PRIMARY' });
    const product = select(products.map(p => ({ value: p.code, label: `${p.code} (${p.vendor})` })), products[0]?.code);
    if (!(await ask(`New core-banking system at ${s.code}`, [['Code', code], ['Product', product]]))) return;
    await busy(null, async () => { await post('/v1/instances', { site_id: s.site_id, product_code: product.value, code: code.value.trim().toUpperCase() }, { tenant: t.code }); await after('System created.'); });
  }
  async function newEnv(t, i) {
    const p = products.find(x => x.code === i.product_code);
    const code = h('input', { placeholder: 'e.g. PROD' });
    const cls = select(['PRODUCTION', 'UAT', 'TEST', 'DEVELOPMENT', 'DR'].map(v => ({ value: v, label: nice(v) })), 'PRODUCTION');
    const rel = select((p?.releases || []).map(r => ({ value: r.code, label: r.code })), p?.releases.at(-1)?.code);
    const runtime = select([{ value: '', label: '—' }, { value: 'TAFJ', label: 'TAFJ' }, { value: 'TAFC', label: 'TAFC' }, { value: 'OTHER', label: 'Other' }], '');
    if (!(await ask(`New environment of ${i.code}`, [['Code', code], ['Class', cls], ['Release', rel], ['Runtime', runtime]]))) return;
    await busy(null, async () => {
      await post('/v1/environments', { instance_id: i.instance_id, code: code.value.trim().toUpperCase(), env_class: cls.value, release_code: rel.value, runtime: runtime.value || null }, { tenant: t.code });
      await after('Environment created.');
    });
  }
}

// ------------------------------------------------------------------ roles
async function rolesTab(pane) {
  const { roles } = await get('/v1/admin/roles');
  put(pane, h('p', { class: 'muted' }, 'Role profiles are versioned YAML files (roles/ directory). Grant them to users on the Users tab.'),
    h('table', { class: 't' }, h('thead', {}, h('tr', {}, ['Role', 'Reviews domains', 'Up to', 'Kinds', 'Packages'].map(x => h('th', {}, x)))),
      h('tbody', {}, roles.map(r => h('tr', {}, h('td', {}, h('strong', {}, r.display_name), h('div', { class: 'small muted' }, r.id)),
        h('td', { class: 'small' }, r.review_domains.join(', ') || '—'), h('td', {}, r.max_significance ? nice(r.max_significance) : '—'),
        h('td', { class: 'small' }, r.entity_kinds.join(', ') || (r.max_significance ? 'any' : '—')), h('td', { class: 'small' }, r.package_scopes.join(', ') || '—'))))));
}
