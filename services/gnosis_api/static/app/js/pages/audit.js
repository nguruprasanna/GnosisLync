import { get } from '../api.js';
import { clear, empty, fmtDate, h, put } from '../ui.js';

export default async function audit(el) {
  const ref = h('input', { placeholder: 'Filter by object, e.g. change_set:…', class: 'grow' });
  const list = h('div');
  async function load() {
    const p = new URLSearchParams({ limit: '300' });
    if (ref.value.trim()) p.set('object_ref', ref.value.trim());
    const { events } = await get(`/v1/audit-events?${p}`);
    clear(list, events.length ? h('table', { class: 't' },
      h('thead', {}, h('tr', {}, ['#', 'When', 'Who', 'Action', 'Object', 'Details'].map(x => h('th', {}, x)))),
      h('tbody', {}, events.map(e => h('tr', {},
        h('td', { class: 'muted' }, e.seq), h('td', { class: 'small nowrap' }, fmtDate(e.ts)),
        h('td', {}, e.actor, e.actor_role ? h('div', { class: 'small muted' }, e.actor_role) : null),
        h('td', {}, h('code', {}, e.action)),
        h('td', { class: 'small' }, e.object_ref ? h('button', { class: 'link', onclick: () => { ref.value = e.object_ref; load(); } }, e.object_ref) : '—'),
        h('td', { class: 'small muted' }, Object.entries(e.details || {}).filter(([k]) => k !== 'purpose').map(([k, v]) => `${k}: ${typeof v === 'object' ? JSON.stringify(v) : v}`).join(' · '))))))
      : empty('🧾', 'No events'));
  }
  ref.addEventListener('change', load);
  put(el, h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, '🧾 Audit trail'),
    h('p', {}, 'Every proposal, decision, upload, discovery run and administrative change, append-only and hash-chained. You see events for your organisations; administrators also see platform events.'))),
  h('div', { class: 'toolbar' }, ref, h('button', { onclick: () => { ref.value = ''; load(); } }, 'Clear')), list);
  load();
}
