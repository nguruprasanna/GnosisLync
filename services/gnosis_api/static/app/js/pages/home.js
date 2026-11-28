import { environments, get, kind, state } from '../api.js';
import { empty, fmtDate, h, icon, statusBadge, put } from '../ui.js';

export default async function home(el, { go }) {
  const me = state.me;
  const s = await get('/v1/stats');
  const tiles = [
    ['add', '🧩', 'Add with widgets', 'Glossary terms, rules, calculations, processes… one guided form each.'],
    ['chat', '💬', 'Tell it in a chat', 'Write what you know in plain sentences; it becomes drafts.'],
    ['documents', '📄', 'Upload a document', 'PDF, Word, Markdown, CSV… candidates are extracted for you.'],
    ['discover', '🛢️', 'Discover a database', 'Point at a database; tables and columns are found automatically.'],
  ];
  const setup = [];
  if (!me.tenants.length) setup.push(me.is_admin
    ? ['Create your first organisation (your bank) and an environment', 'admin?tab=orgs']
    : ['Ask an administrator to give you access to an organisation', null]);
  else if (!environments().length) setup.push(me.is_admin
    ? ['Add a site, system and environment for this organisation', 'admin?tab=orgs']
    : ['Ask an administrator to create an environment for this organisation', null]);
  if (me.is_admin) setup.push(['Create accounts for reviewers (nobody can approve their own proposals)', 'admin?tab=users']);

  put(el, 
    h('div', { class: 'page-head' }, h('div', {},
      h('h1', {}, `Welcome, ${me.display_name.split(' ')[0]}`),
      h('p', {}, 'Capture banking knowledge in the way that suits you. Everything you add lands in your Inbox first, then goes to specialist review. Only approved knowledge is published to consuming products.'))),
    setup.length ? h('div', { class: 'card', style: null }, h('h3', {}, '🚀 Getting started'),
      h('ul', {}, setup.map(([t, link]) => h('li', {}, link ? h('a', { href: `#/${link}` }, t) : t))),
      h('p', { class: 'small muted' }, 'New here? Read the ', h('a', { href: '#/help/01-getting-started' }, 'getting started guide'), '.')) : null,
    h('div', { class: 'spacer' }),
    h('div', { class: 'grid cols-4' }, tiles.map(([page, ico, title, text]) =>
      h('div', { class: 'card tile', onclick: () => go(page), tabindex: 0, role: 'link' }, h('div', { class: 'ico' }, ico), h('h3', {}, title), h('p', {}, text)))),
    h('div', { class: 'spacer' }),
    h('div', { class: 'grid cols-4' },
      stat(s.pending_drafts, 'Drafts waiting in your Inbox', 'inbox'),
      stat(s.change_sets_in_review, 'Change sets in review', 'review'),
      stat(s.verified, 'Approved knowledge items', 'explore'),
      stat(s.documents, 'Documents uploaded', 'documents')),
    h('div', { class: 'spacer' }),
    h('div', { class: 'grid cols-2' },
      h('div', { class: 'card' }, h('h3', {}, 'Approved knowledge by type'),
        s.verified_by_kind.length ? h('table', { class: 't' }, h('tbody', {}, s.verified_by_kind.map(r =>
          h('tr', {}, h('td', {}, `${icon(kind(r.kind).icon)} ${kind(r.kind).display_name}`), h('td', { class: 'right' }, r.n)))))
          : empty('🌱', 'Nothing approved yet', 'Add knowledge and have it reviewed.')),
      h('div', { class: 'card' }, h('h3', {}, 'Recent activity'),
        s.recent.length ? h('table', { class: 't' }, h('tbody', {}, s.recent.map(r =>
          h('tr', { class: 'click', onclick: () => go(`explore/${r.entity_id}`) },
            h('td', {}, `${icon(kind(r.kind).icon)} ${r.name}`), h('td', {}, statusBadge(r.status)), h('td', { class: 'muted small nowrap' }, fmtDate(r.created_at))))))
          : empty('🕊️', 'No activity yet'))),
  );

  function stat(n, label, page) {
    return h('div', { class: 'card tile', onclick: () => go(page) }, h('div', { class: 'stat' }, h('span', { class: 'n' }, n ?? 0), h('span', { class: 'l' }, label)));
  }
}
