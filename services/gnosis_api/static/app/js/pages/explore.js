import { envLabel, get, kind, post, state } from '../api.js';
import { knowledgeForm } from '../knowledgeForm.js';
import { busy, clear, drawer, empty, fmtDate, h, icon, nice, select, sigBadge, statusBadge, toast, put } from '../ui.js';

export default async function explore(el, { rest, params, go, refreshCounts }) {
  const q = h('input', { placeholder: 'Search names, definitions and keys…', value: params.get('q') || '', class: 'grow' });
  const kindSel = select([{ value: '', label: 'All kinds' }, ...state.catalog.kinds.map(k => ({ value: k.kind, label: k.display_name }))], '');
  const scopeSel = select([['', 'All scopes'], ['SITE', 'Our installation'], ['PRODUCT', 'Product'], ['GENERIC', 'Generic']].map(([value, label]) => ({ value, label })), '');
  const statusSel = select([['', 'Any status'], ['VERIFIED', 'Approved (verified)'], ['UNDER_REVIEW', 'Under review'], ['CANDIDATE', 'Candidate'], ['PROVISIONAL', 'Provisional']].map(([value, label]) => ({ value, label })), '');
  const results = h('div');
  const detailPane = h('div');
  let timer;
  const search = () => { clearTimeout(timer); timer = setTimeout(load, 250); };
  [q, kindSel, scopeSel, statusSel].forEach(c => c.addEventListener(c === q ? 'input' : 'change', search));

  async function load() {
    const p = new URLSearchParams({ limit: '200' });
    if (q.value.trim()) p.set('q', q.value.trim());
    if (kindSel.value) p.set('kind', kindSel.value);
    if (scopeSel.value) p.set('scope', scopeSel.value);
    if (statusSel.value) p.set('status', statusSel.value);
    const { entities } = await get(`/v1/entities?${p}`, { purpose: 'REPORTING' });
    clear(results, entities.length ? h('div', { class: 'stack' }, entities.map(e => h('div', { class: 'item', onclick: () => { go(`explore/${e.entity_id}`); } },
      h('div', { class: 'body' },
        h('div', { class: 'row' }, h('span', { class: 'title' }, `${icon(kind(e.kind).icon)} ${e.name}`), h('span', { class: 'grow' }), statusBadge(e.status)),
        e.definition ? h('div', { class: 'def' }, e.definition) : null,
        h('div', { class: 'meta' }, h('span', { class: 'badge brand' }, kind(e.kind).display_name), h('span', { class: 'badge' }, e.scope === 'SITE' ? envLabel(e.environment_id) : nice(e.scope)),
          sigBadge(e.financial_significance), (e.domain_codes || []).map(c => h('span', { class: 'badge' }, c)), h('span', { class: 'small muted' }, `v${e.version_no}`))))))
      : empty('🔎', 'No knowledge found', 'Try another search, or add knowledge.'));
  }

  put(el, 
    h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, '🔎 Knowledge base'),
      h('p', {}, 'Everything you may see: your organisations’ knowledge plus shared product and generic banking knowledge. Approved items show their verified version; others show the latest proposal.'))),
    h('div', { class: 'toolbar' }, q, kindSel, scopeSel, statusSel),
    rest[0] ? h('div', { class: 'split wide-left' }, results, detailPane) : results);
  await load();
  if (rest[0]) showDetail(detailPane, rest[0], refreshCounts, go);
}

async function showDetail(pane, id, refreshCounts, go) {
  const e = await get(`/v1/entities/${id}`, { purpose: 'REPORTING' });
  const { versions } = await get(`/v1/entities/${id}/versions`, { purpose: 'REPORTING' });
  const k = kind(e.kind);
  const attrs = Object.entries(e.attributes || {});
  clear(pane, h('div', { class: 'card' },
    h('div', { class: 'row' }, h('h2', { class: 'grow' }, `${icon(k.icon)} ${e.name}`), statusBadge(e.status)),
    h('div', { class: 'row' }, h('span', { class: 'badge brand' }, k.display_name), sigBadge(e.financial_significance), (e.domain_codes || []).map(c => h('span', { class: 'badge' }, c))),
    h('div', { class: 'spacer' }),
    e.definition ? h('p', {}, e.definition) : h('p', { class: 'muted' }, 'No definition.'),
    attrs.length ? h('dl', { class: 'kv' }, attrs.flatMap(([key, v]) => [h('dt', {}, nice(key)), h('dd', {}, Array.isArray(v) ? (key === 'steps' ? h('ol', {}, v.map(s => h('li', {}, s))) : v.join(', ')) : String(v))])) : null,
    h('hr'),
    h('dl', { class: 'kv small' },
      h('dt', {}, 'Applies to'), h('dd', {}, e.scope === 'SITE' ? envLabel(e.environment_id) : nice(e.scope)),
      h('dt', {}, 'Key'), h('dd', {}, h('code', {}, e.canonical_key)),
      h('dt', {}, 'Basis'), h('dd', {}, nice(e.verification_basis || '—')),
      h('dt', {}, 'Statement'), h('dd', {}, nice(e.epistemic_class)),
      h('dt', {}, 'Sensitivity'), h('dd', {}, nice(e.sensitivity))),
    h('h4', {}, 'History'),
    h('table', { class: 't' }, h('tbody', {}, versions.slice().reverse().map(v => h('tr', {}, h('td', {}, `v${v.version_no}`), h('td', {}, v.name), h('td', {}, statusBadge(v.status)), h('td', { class: 'small muted nowrap' }, fmtDate(v.created_at)))))),
    h('div', { class: 'spacer' }),
    h('button', { class: 'primary', onclick: () => proposeChange(e, refreshCounts, go) }, '✏️ Propose a change')));
}

function proposeChange(e, refreshCounts, go) {
  const content = {
    kind: e.kind, scope: e.scope, environment_id: e.environment_id, product_id: e.product_id, shared: e.scope === 'PRODUCT' && !e.tenant_id,
    canonical_key: e.canonical_key, name: e.name, definition: e.definition, attributes: e.attributes || {}, domain_codes: e.domain_codes || [],
    epistemic_class: e.epistemic_class, financial_significance: e.financial_significance, sensitivity: e.sensitivity || 'INTERNAL',
  };
  const form = knowledgeForm({ kind: e.kind, content, lockScope: true });
  const dr = drawer(`Propose a change: ${e.name}`, h('div', { class: 'stack' }, h('div', { class: 'note' }, 'Your change becomes a new version once approved. The current version stays in force until then.'), form.el), [
    h('button', { onclick: () => dr.close() }, 'Cancel'),
    h('button', { class: 'primary', onclick: ev => busy(ev.currentTarget, async () => {
      const r = await post('/v1/drafts', { drafts: [{ content: form.value() }], source: 'FORM', send: true, title: `Update: ${e.name}` });
      dr.close(); refreshCounts();
      if (r.sent.unchanged.length) toast('No change compared with the current version.');
      else { toast('Change sent for review.', 'ok'); go(`review/${r.sent.change_sets[0].change_set_id}`); }
    }) }, 'Send change for review'),
  ]);
}
