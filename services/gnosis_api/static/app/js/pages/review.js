import { get, kind, post, reviewRoles, state } from '../api.js';
import { busy, clear, empty, field, fmtDate, h, icon, nice, select, sigBadge, statusBadge, toast, put } from '../ui.js';

const ME_ID = () => state.me.user_id;

export default async function review(el, { rest, go, refreshCounts }) {
  if (rest[0]) return detail(el, rest[0], go, refreshCounts);
  let status = 'IN_REVIEW';
  const list = h('div');
  const tabs = h('div', { class: 'tabs' });
  async function load() {
    clear(tabs, [['IN_REVIEW', 'Waiting for review'], ['OPEN', 'Not submitted'], ['', 'All']].map(([v, l]) =>
      h('button', { class: v === status ? 'on' : '', onclick: () => { status = v; load(); } }, l)));
    const { change_sets: sets } = await get(`/v1/change-sets${status ? `?status=${status}` : ''}`);
    clear(list, sets.length ? h('table', { class: 't' },
      h('thead', {}, h('tr', {}, ['Change', 'Origin', 'Risk', 'Status', 'Proposed'].map(x => h('th', {}, x)))),
      h('tbody', {}, sets.map(s => h('tr', { class: 'click', onclick: () => go(`review/${s.change_set_id}`) },
        h('td', {}, h('strong', {}, s.title), s.tenant_id ? null : h('span', { class: 'badge accent' }, 'shared')),
        h('td', { class: 'small' }, nice(s.origin.replace('CAPTURE_', ''))),
        h('td', {}, s.risk_level === 'FINANCIAL' ? h('span', { class: 'badge danger' }, 'Financial') : h('span', { class: 'badge' }, nice(s.risk_level))),
        h('td', {}, statusBadge(s.status)),
        h('td', { class: 'small nowrap' }, fmtDate(s.created_at))))))
      : empty('🎉', status === 'IN_REVIEW' ? 'Nothing waiting for review' : 'No change sets'));
  }
  const roles = reviewRoles();
  put(el, 
    h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, '✅ Review'),
      h('p', {}, 'Approve or reject proposed knowledge. Your authority comes from your roles: the domains and the maximum financial significance you may approve. You cannot review your own proposals, and HIGH significance needs two approvers.'))),
    roles.length ? h('div', { class: 'chips' }, h('span', { class: 'muted small' }, 'You can review as:'), roles.map(r => h('span', { class: 'badge brand', title: r.review_domains.join(', ') }, `${r.display_name} · up to ${nice(r.max_significance)}`)))
      : h('div', { class: 'note warn' }, 'You have no reviewer role, so you can follow reviews but not decide them. An administrator can grant one.'),
    h('div', { class: 'spacer' }), tabs, list);
  load();
}

async function detail(el, id, go, refreshCounts) {
  const cs = await get(`/v1/change-sets/${id}`);
  const roles = reviewRoles();
  const mine = cs.created_by === ME_ID() || cs.created_by === state.me.user_id;
  const roleSel = select(roles.map(r => ({ value: r.id, label: `${r.display_name} (up to ${nice(r.max_significance)})` })), roles[0]?.id);
  const reload = () => { clear(el); detail(el, id, go, refreshCounts); };

  const header = h('div', { class: 'page-head' }, h('div', { class: 'grow' }, h('a', { href: '#/review' }, '← Review'), h('h1', {}, cs.title),
    h('div', { class: 'row' }, statusBadge(cs.status), h('span', { class: 'badge' }, `risk: ${nice(cs.risk_level)}`), h('span', { class: 'muted small' }, `${nice(cs.origin.replace('CAPTURE_', ''))} · ${fmtDate(cs.created_at)}`))),
    cs.status === 'OPEN' ? h('button', { class: 'primary', onclick: e => busy(e.currentTarget, async () => { await post(`/v1/change-sets/${id}:submit`, {}); toast('Submitted for review.', 'ok'); refreshCounts(); reload(); }) }, 'Submit for review') : null);

  const notes = [];
  if (cs.status === 'IN_REVIEW' && mine) notes.push(h('div', { class: 'note warn' }, 'You proposed this change, so someone else has to review it.'));
  if (cs.status === 'IN_REVIEW' && !roles.length) notes.push(h('div', { class: 'note warn' }, 'You have no reviewer role.'));
  const canDecide = cs.status === 'IN_REVIEW' && !mine && roles.length;

  put(el, header, ...notes,
    canDecide ? h('div', { class: 'row' }, h('span', { class: 'muted small' }, 'Deciding as'), roleSel) : null,
    h('div', { class: 'spacer' }),
    h('div', { class: 'stack' }, cs.items.map(item => itemCard(item))));

  function itemCard(it) {
    const k = kind(it.kind);
    const reviewable = canDecide && ['UNDER_REVIEW', 'PROVISIONAL'].includes(it.status) && !it.decisions.some(d => d.reviewer_id === state.me.user_id);
    const rationale = h('textarea', { rows: 2, placeholder: 'Why? (required — recorded in the audit trail)' });
    const decide = (decision, btn) => busy(btn, async () => {
      if (!rationale.value.trim()) { rationale.focus(); throw new Error('Please give a rationale.'); }
      const r = await post(`/v1/change-sets/${id}/decisions`, { decisions: [{ change_item_id: it.change_item_id, decision, rationale: rationale.value.trim() }] }, { headers: { 'X-Gnosis-Role': roleSel.value } });
      const res = r.results[0];
      toast(res.status === 'UNDER_REVIEW' ? `Approval recorded (${res.approvals_present} of ${res.approvals_required}).` : `Now ${nice(res.status)}.`, 'ok');
      refreshCounts(); reload();
    });
    const attrs = Object.entries(it.attributes || {});
    return h('div', { class: 'card' },
      h('div', { class: 'row' }, h('h3', { class: 'grow' }, `${icon(k.icon)} ${it.name}`), statusBadge(it.status)),
      h('div', { class: 'row' }, h('span', { class: 'badge brand' }, k.display_name), h('span', { class: 'badge' }, it.op === 'UPDATE' ? `Update → v${it.version_no}` : 'New'),
        sigBadge(it.financial_significance), h('span', { class: 'badge' }, nice(it.materiality)), h('span', { class: 'badge' }, nice(it.epistemic_class)),
        ...(it.domain_codes || []).map(c => h('span', { class: 'badge' }, c)),
        it.verification_basis ? h('span', { class: 'small muted' }, `basis: ${nice(it.verification_basis)}`) : null),
      h('div', { class: 'spacer' }),
      it.definition ? h('p', {}, it.definition) : null,
      attrs.length ? h('dl', { class: 'kv' }, attrs.flatMap(([key, v]) => [h('dt', {}, nice(key)), h('dd', {}, Array.isArray(v) ? (key === 'steps' ? h('ol', {}, v.map(s => h('li', {}, s))) : v.join(', ')) : String(v))])) : null,
      it.diff?.changed_fields?.length ? h('p', { class: 'small muted' }, `Changed: ${it.diff.changed_fields.join(', ')}. `, h('a', { href: `#/explore/${it.entity_id}` }, 'See current version')) : null,
      (it.evidence || []).map(ev => h('div', {}, h('div', { class: 'small muted' }, `Evidence — ${ev.document}`), h('div', { class: 'excerpt' }, ev.excerpt || '(passage not stored)'))),
      it.decisions.length ? h('div', {}, h('h4', {}, 'Decisions'), h('ul', {}, it.decisions.map(d => h('li', {}, statusBadge(d.decision === 'APPROVE' ? 'APPROVED' : d.decision), ` ${nice(d.reviewer_role)} · ${fmtDate(d.decided_at)} — `, h('em', {}, d.rationale))))) : null,
      reviewable ? h('div', { class: 'stack' }, h('hr'), field('Rationale', rationale), h('div', { class: 'row' },
        h('button', { class: 'accent', onclick: e => decide('APPROVE', e.currentTarget) }, '✔ Approve'),
        h('button', { onclick: e => decide('APPROVE_PROVISIONAL', e.currentTarget), title: 'Usable, but flagged as provisional until confirmed' }, 'Approve provisionally'),
        h('button', { onclick: e => decide('REQUEST_CHANGES', e.currentTarget) }, 'Request changes'),
        h('button', { class: 'danger', onclick: e => decide('REJECT', e.currentTarget) }, '✖ Reject'))) : null);
  }
}
