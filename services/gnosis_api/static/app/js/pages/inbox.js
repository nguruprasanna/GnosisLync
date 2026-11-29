import { envLabel, get, kind, post, put as apiPut, state } from '../api.js';
import { knowledgeForm } from '../knowledgeForm.js';
import { busy, clear, confirmBox, drawer, empty, fmtDate, h, icon, promptBox, sigBadge, sourceBadge, statusBadge, toast, put } from '../ui.js';

const SOURCES = [['', 'All'], ['FORM', '📝 Widgets'], ['CHAT', '💬 Chat'], ['DOCUMENT', '📄 Documents'], ['DISCOVERY', '🛢️ Discovery'], ['API', '🔌 API'], ['PACKAGE', '📦 Packages']];

export default async function inbox(el, { params, go, refreshCounts }) {
  let source = params.get('source') || '';
  let status = params.get('status') || 'PENDING';
  const batch = params.get('batch') || '';
  let filter = '';
  let drafts = [];
  const selected = new Set();

  const listEl = h('div', { class: 'stack' });
  const countEl = h('span', { class: 'muted small' });
  const tabs = h('div', { class: 'tabs' });
  const search = h('input', { placeholder: 'Filter by name or text…', class: 'grow' });
  search.addEventListener('input', () => { filter = search.value.toLowerCase(); paint(); });
  const statusSel = h('select', {}, ['PENDING', 'SENT', 'DISCARDED', 'ALL'].map(s => h('option', { value: s, selected: s === status }, s === 'ALL' ? 'All statuses' : s[0] + s.slice(1).toLowerCase())));
  statusSel.addEventListener('change', () => { status = statusSel.value; selected.clear(); load(); });
  const selAll = h('input', { type: 'checkbox', title: 'Select all shown' });
  selAll.addEventListener('change', () => { visible().forEach(d => selAll.checked ? selected.add(d.draft_id) : selected.delete(d.draft_id)); paint(); });
  const sendBtn = h('button', { class: 'primary', onclick: e => sendSelected(e.currentTarget) }, '✅ Send selected for review');
  const discardBtn = h('button', { class: 'danger', onclick: e => discardSelected(e.currentTarget) }, 'Discard selected');

  function visible() {
    return drafts.filter(d => !filter || `${d.proposal.name} ${d.proposal.definition || ''} ${d.excerpt || ''}`.toLowerCase().includes(filter));
  }

  function paintTabs(counts) {
    clear(tabs, SOURCES.map(([v, label]) => h('button', { class: v === source ? 'on' : '', onclick: () => { source = v; selected.clear(); load(); } },
      label, v && counts[v] ? ` (${counts[v]})` : '')));
  }

  function paint() {
    const vis = visible();
    countEl.textContent = `${vis.length} shown · ${selected.size} selected`;
    sendBtn.disabled = discardBtn.disabled = !selected.size || status !== 'PENDING';
    clear(listEl, vis.length ? vis.slice(0, 500).map(d => row(d)) : empty('📭', status === 'PENDING' ? 'Inbox zero' : 'Nothing here',
      status === 'PENDING' ? 'Capture knowledge with widgets, chat, documents or discovery — it appears here for you to check and send.' : null));
    if (vis.length > 500) listEl.append(h('p', { class: 'muted' }, `Showing 500 of ${vis.length}. Use the filter to narrow down.`));
  }

  function row(d) {
    const p = d.proposal;
    const k = kind(p.kind);
    const chk = h('input', { type: 'checkbox', checked: selected.has(d.draft_id), disabled: d.status !== 'PENDING', 'aria-label': 'Select' });
    chk.addEventListener('click', e => e.stopPropagation());
    chk.addEventListener('change', () => { chk.checked ? selected.add(d.draft_id) : selected.delete(d.draft_id); paint(); });
    return h('div', { class: `item ${selected.has(d.draft_id) ? 'sel' : ''}`, onclick: () => open(d) },
      chk,
      h('div', { class: 'body' },
        h('div', { class: 'row' }, h('span', { class: 'title' }, `${icon(k.icon)} ${p.name}`), h('span', { class: 'grow' }), statusBadge(d.status)),
        p.definition ? h('div', { class: 'def' }, p.definition) : null,
        h('div', { class: 'meta' },
          h('span', { class: 'badge brand' }, k.display_name), sourceBadge(d.source), sigBadge(p.financial_significance),
          h('span', { class: 'badge' }, p.scope === 'SITE' ? envLabel(p.environment_id) : p.scope.toLowerCase()),
          ...(p.domain_codes || []).map(c => h('span', { class: 'badge' }, c)),
          d.artifact_title ? h('span', { class: 'small muted' }, `from “${d.artifact_title}”`) : null,
          h('span', { class: 'small muted' }, `${d.created_by_name} · ${fmtDate(d.created_at)}`),
          d.change_set_id ? h('a', { href: `#/review/${d.change_set_id}`, onclick: e => e.stopPropagation() }, 'view in review →') : null,
          d.note ? h('span', { class: 'small muted' }, `· ${d.note}`) : null)));
  }

  function open(d) {
    const editable = d.status === 'PENDING';
    const form = knowledgeForm({ kind: d.proposal.kind, content: d.proposal, allowKindChange: editable, lockScope: false });
    const body = h('div', { class: 'stack' },
      d.excerpt ? h('div', {}, h('div', { class: 'small muted' }, d.artifact_title ? `Source passage — ${d.artifact_title}` : 'Captured from'), h('div', { class: 'excerpt' }, d.excerpt)) : null,
      d.proposal.verification_basis ? h('div', { class: 'small muted' }, `Basis: ${d.proposal.verification_basis.replace(/_/g, ' ').toLowerCase()}${d.proposal.confidence != null ? ` · confidence ${Math.round(d.proposal.confidence * 100)}%` : ''}`) : null,
      editable ? form.el : h('div', { class: 'note' }, `This draft is ${d.status.toLowerCase()}.`));
    const dr = drawer(d.proposal.name, body, editable ? [
      h('button', { class: 'danger', onclick: async e => { await busy(e.currentTarget, async () => { await post('/v1/drafts:discard', { draft_ids: [d.draft_id] }); toast('Discarded.'); dr.close(); refreshCounts(); load(); }); } }, 'Discard'),
      h('button', { onclick: async e => { await busy(e.currentTarget, async () => { await apiPut(`/v1/drafts/${d.draft_id}`, { content: form.value() }); toast('Saved.', 'ok'); dr.close(); load(); }); } }, 'Save'),
      h('button', { class: 'primary', onclick: async e => { await busy(e.currentTarget, async () => {
        await apiPut(`/v1/drafts/${d.draft_id}`, { content: form.value() });
        const r = await post('/v1/drafts:send', { draft_ids: [d.draft_id] });
        dr.close(); refreshCounts(); report(r); load();
      }); } }, 'Save & send for review'),
    ] : [h('button', { onclick: () => dr.close() }, 'Close')]);
  }

  function report(r) {
    const n = r.change_sets.reduce((a, c) => a + c.items, 0);
    if (r.unchanged.length) toast(`${r.unchanged.length} unchanged item(s) skipped.`);
    if (n) {
      toast(`${n} item(s) sent for review in ${r.change_sets.length} change set(s).`, 'ok');
      if (r.change_sets.length === 1) go(`review/${r.change_sets[0].change_set_id}`);
    }
  }

  async function sendSelected(btn) {
    const ids = [...selected];
    const title = await promptBox('Send for review', 'Title for this change', {
      value: ids.length === 1 ? drafts.find(d => d.draft_id === ids[0])?.proposal.name : `${ids.length} knowledge items`,
      help: 'Reviewers see this title. Items are grouped into one change set per organisation.', okLabel: 'Send',
    });
    if (!title) return;
    await busy(btn, async () => {
      const r = await post('/v1/drafts:send', { draft_ids: ids, title });
      selected.clear(); refreshCounts(); report(r); await load();
    });
  }

  async function discardSelected(btn) {
    if (!(await confirmBox('Discard drafts', `Discard ${selected.size} draft(s)? They stay visible under "Discarded".`, 'Discard', true))) return;
    await busy(btn, async () => {
      await post('/v1/drafts:discard', { draft_ids: [...selected] });
      selected.clear(); refreshCounts(); await load();
    });
  }

  async function load() {
    const q = new URLSearchParams({ status, limit: '5000' });
    if (source) q.set('source', source);
    if (batch) q.set('batch_ref', batch);
    const r = await get(`/v1/drafts?${q}`);
    drafts = r.drafts;
    for (const id of [...selected]) if (!drafts.find(d => d.draft_id === id)) selected.delete(id);
    paintTabs(r.pending_by_source);
    paint();
  }

  put(el, 
    h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, '📥 Inbox'),
      h('p', {}, 'Everything captured lands here first. Check and correct each draft, then send a selection for review. Sent drafts become change sets that specialists approve or reject.'))),
    batch ? h('div', { class: 'note' }, `Showing one batch (${batch.split(':')[0]}). `, h('a', { href: '#/inbox' }, 'Show everything')) : null,
    tabs,
    h('div', { class: 'toolbar' }, h('label', { class: 'check' }, selAll, 'All'), search, statusSel, countEl, discardBtn, sendBtn),
    listEl,
  );
  await load();
  if (!state.tenant && !state.me.shared_write) el.prepend(h('div', { class: 'note warn' }, 'Select an organisation in the top bar to see its drafts.'));
}
