// Studio shell: sign-in, navigation, workspace selector and hash routing.
import { environments, get, loadSession, logout, onChange, post, setWorkspace, state } from './api.js';
import { clear, errorToast, field, h, icon, modal, toast } from './ui.js';

const PAGES = {
  home: { title: 'Home', icon: 'home', load: () => import('./pages/home.js') },
  add: { title: 'Add knowledge', icon: 'add', section: 'Capture', load: () => import('./pages/add.js') },
  chat: { title: 'Chat', icon: 'chat', section: 'Capture', load: () => import('./pages/chat.js') },
  documents: { title: 'Documents', icon: 'doc', section: 'Capture', load: () => import('./pages/documents.js') },
  discover: { title: 'Database discovery', icon: 'db', section: 'Capture', load: () => import('./pages/discover.js') },
  transact: { title: 'Temenos Transact', icon: 'table', section: 'Capture', load: () => import('./pages/transact.js') },
  inbox: { title: 'Inbox', icon: 'inbox', section: 'Approve', load: () => import('./pages/inbox.js'), count: 'pending_drafts' },
  review: { title: 'Review', icon: 'review', section: 'Approve', load: () => import('./pages/review.js'), count: 'change_sets_in_review' },
  explore: { title: 'Knowledge base', icon: 'explore', section: 'Use', load: () => import('./pages/explore.js') },
  packages: { title: 'Packages', icon: 'pkg', section: 'Use', load: () => import('./pages/packages.js') },
  api: { title: 'API access', icon: 'api', section: 'Use', load: () => import('./pages/apiPage.js') },
  audit: { title: 'Audit trail', icon: 'audit', section: 'Govern', load: () => import('./pages/audit.js') },
  admin: { title: 'Administration', icon: 'admin', section: 'Govern', load: () => import('./pages/admin.js'), admin: true },
  help: { title: 'User guide', icon: 'help', section: 'Govern', load: () => import('./pages/help.js') },
};

const root = document.getElementById('root');
let counts = {};

export function go(path) { location.hash = `#/${path}`; }

function parseHash() {
  const raw = location.hash.replace(/^#\/?/, '');
  const [path, query = ''] = raw.split('?');
  const [page, ...rest] = path.split('/');
  return { page: page || 'home', rest, params: new URLSearchParams(query) };
}

function loginView() {
  const user = h('input', { autocomplete: 'username', autofocus: true });
  const pass = h('input', { type: 'password', autocomplete: 'current-password' });
  const err = h('div', { class: 'note danger hidden' });
  const btn = h('button', { class: 'primary', type: 'submit' }, 'Sign in');
  const form = h('form', {
    class: 'form',
    onsubmit: async e => {
      e.preventDefault();
      btn.disabled = true; err.classList.add('hidden');
      try {
        const { login } = await import('./api.js');
        await login(user.value.trim(), pass.value);
        go('home'); render();
      } catch (ex) {
        err.textContent = ex.code === 'INVALID_CREDENTIALS' ? 'Wrong username or password.' : ex.message;
        err.classList.remove('hidden');
      } finally { btn.disabled = false; }
    },
  }, field('Username', user), field('Password', pass), err, btn);
  clear(root, h('div', { class: 'login' }, h('div', { class: 'card' },
    h('div', { class: 'logo' }, h('div', { class: 'mark' }, 'G'), h('div', {}, 'GnosisLync', h('small', {}, 'Banking knowledge studio'))),
    form,
    h('p', { class: 'muted small' }, 'Accounts are created by your GnosisLync administrator. The first administrator is set at installation (see the installation guide).'),
  )));
}

function workspaceBar() {
  const me = state.me;
  const tenants = me.tenants;
  const tSel = h('select', { 'aria-label': 'Organisation' },
    tenants.length ? null : h('option', { value: '' }, '— no organisation —'),
    me.shared_write && tenants.length ? h('option', { value: '', selected: !state.tenant }, '🌐 Shared knowledge only') : null,
    tenants.map(t => h('option', { value: t.code, selected: t.code === state.tenant }, `🏦 ${t.code}`)));
  const envs = environments();
  const eSel = h('select', { 'aria-label': 'Environment' },
    envs.length ? envs.map(e => h('option', { value: e.environment_id, selected: e.environment_id === state.environment }, `${e.label} (${e.release_code})`))
      : h('option', { value: '' }, state.tenant ? '— no environment yet —' : '—'));
  tSel.addEventListener('change', () => { setWorkspace(tSel.value, environments(tSel.value)[0]?.environment_id); render(); });
  eSel.addEventListener('change', () => { setWorkspace(state.tenant, eSel.value); render(); });
  return h('div', { class: 'ws' }, h('label', {}, 'Organisation'), tSel, h('label', {}, 'Environment'), eSel);
}

async function userMenu() {
  const me = state.me;
  const current = h('input', { type: 'password', autocomplete: 'current-password' });
  const next = h('input', { type: 'password', autocomplete: 'new-password' });
  const choice = await modal(`${me.display_name} (${me.username})`, h('div', { class: 'form' },
    h('div', { class: 'chips' }, me.roles.map(r => h('span', { class: 'badge brand' }, r.display_name)), me.is_admin ? h('span', { class: 'badge violet' }, 'Administrator') : null),
    h('h4', {}, 'Change password'), field('Current password', current), field('New password', next, 'At least 10 characters')), done => [
    h('button', { class: 'danger', onclick: () => done('logout') }, 'Sign out'),
    h('button', { onclick: () => done(null) }, 'Close'),
    h('button', { class: 'primary', onclick: () => done('password') }, 'Change password'),
  ]);
  if (choice === 'logout') { logout(); go('login'); render(); }
  if (choice === 'password') {
    try {
      await post('/v1/auth/password', { current_password: current.value, new_password: next.value }, { tenant: '' });
      toast('Password changed. Please sign in again.', 'ok'); logout(); go('login'); render();
    } catch (e) { errorToast(e); }
  }
}

function nav(active) {
  const me = state.me;
  const items = [];
  let section = null;
  for (const [key, p] of Object.entries(PAGES)) {
    if (p.admin && !me.is_admin) continue;
    if (p.section && p.section !== section) { section = p.section; items.push(h('div', { class: 'section' }, section)); }
    const n = p.count ? counts[p.count] : 0;
    items.push(h('a', { href: `#/${key}`, class: key === active ? 'active' : '' }, h('span', { class: 'ico' }, icon(p.icon)), p.title, n ? h('span', { class: 'count' }, n) : null));
  }
  return h('nav', { class: 'nav' }, items);
}

export async function refreshCounts() {
  try { counts = await get('/v1/stats', { purpose: 'KNOWLEDGE_ADMIN' }); } catch { counts = {}; }
  document.querySelectorAll('.nav a').forEach(a => {
    const key = a.getAttribute('href').slice(2);
    const p = PAGES[key];
    if (!p?.count) return;
    a.querySelector('.count')?.remove();
    if (counts[p.count]) a.append(h('span', { class: 'count' }, counts[p.count]));
  });
}

let renderSeq = 0;
export async function render() {
  const seq = ++renderSeq;
  const { page, rest, params } = parseHash();
  if (!state.token) { loginView(); return; }
  if (!state.me) {
    try { await loadSession(); } catch (e) { if (!state.token) { loginView(); return; } errorToast(e); return; }
  }
  if (page === 'login') { go('home'); return; }
  const def = PAGES[page] || PAGES.home;
  const content = h('main', { class: 'content' });
  const me = state.me;
  clear(root, h('div', { class: 'shell' },
    h('aside', { class: 'side' },
      h('div', { class: 'logo' }, h('div', { class: 'mark' }, 'G'), h('div', {}, 'GnosisLync', h('small', {}, 'Knowledge studio'))),
      nav(PAGES[page] ? page : 'home'),
      h('div', { class: 'grow' }),
      h('div', { class: 'small muted', style: null }, h('div', { class: 'nav' }, h('a', { href: '/docs', target: '_blank' }, h('span', { class: 'ico' }, '📚'), 'OpenAPI docs')))),
    h('div', { class: 'main' },
      h('header', { class: 'topbar' }, workspaceBar(), h('div', { class: 'grow' }),
        me.ai_enabled ? h('span', { class: 'badge violet', title: `AI assistance: ${me.ai_model}` }, '✨ AI assist on') : null,
        h('button', { class: 'ghost', onclick: userMenu }, `👤 ${me.display_name}`)),
      content)));
  refreshCounts();
  try {
    const mod = await def.load();
    if (seq !== renderSeq) return;
    await mod.default(content, { rest, params, go, render, refreshCounts });
  } catch (e) {
    if (seq !== renderSeq) return;
    errorToast(e);
    content.append(h('div', { class: 'note danger' }, e.message || String(e)));
  }
}

window.addEventListener('hashchange', render);
onChange(() => {});
render();
