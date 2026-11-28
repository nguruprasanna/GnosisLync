import { api, environments, get, state, defaultProductId } from '../api.js';
import { busy, clear, empty, field, fmtDate, h, segmented, select, statusBadge, toast, put } from '../ui.js';

const ACCEPT = '.pdf,.docx,.md,.markdown,.txt,.csv,.tsv,.html,.htm,.json';

export default async function documents(el, { rest, go, refreshCounts }) {
  if (rest[0]) return detail(el, rest[0], go);
  const me = state.me;
  const licences = state.catalog.licences;
  const scopes = [];
  if (environments().length) scopes.push({ value: 'SITE', label: '🏦 Our installation' });
  if (state.tenant || me.shared_write) scopes.push({ value: 'PRODUCT', label: '📦 Product' });
  if (me.shared_write) scopes.push({ value: 'GENERIC', label: '🌐 Generic banking' });
  let scope = scopes[0]?.value;
  let file = null;

  const fileLabel = h('div', { class: 'muted' }, 'No file chosen');
  const picker = h('input', { type: 'file', accept: ACCEPT, class: 'hidden' });
  const drop = h('div', { class: 'drop', tabindex: 0, role: 'button' },
    h('div', { class: 'big' }, '📄'), h('div', {}, h('strong', {}, 'Drop a document here'), ' or click to choose'),
    h('div', { class: 'small muted' }, 'PDF, Word (.docx), Markdown, text, CSV/TSV, HTML, JSON'), fileLabel);
  const setFile = f => { file = f; fileLabel.textContent = f ? `${f.name} · ${(f.size / 1024).toFixed(0)} KB` : 'No file chosen'; if (f && !title.value) title.value = f.name.replace(/\.[^.]+$/, ''); };
  drop.addEventListener('click', () => picker.click());
  drop.addEventListener('keydown', e => { if (e.key === 'Enter') picker.click(); });
  drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', e => { e.preventDefault(); drop.classList.remove('over'); setFile(e.dataTransfer.files[0]); });
  picker.addEventListener('change', () => setFile(picker.files[0]));

  const title = h('input', { placeholder: 'e.g. Lending policy 2026' });
  const lic = select(licences.map(l => ({ value: l.licence_id, label: l.name })), licences[0]?.licence_id);
  const licHelp = h('span', { class: 'help' });
  const showLic = () => { const l = licences.find(x => x.licence_id === lic.value); licHelp.textContent = l ? `${l.disclosure_policy.replace(/_/g, ' ').toLowerCase()} · AI processing ${l.external_llm_allowed ? 'allowed' : 'not allowed'}` : ''; };
  lic.addEventListener('change', showLic); showLic();
  const cls = select(['PUBLIC', 'INTERNAL', 'CONFIDENTIAL', 'RESTRICTED'].map(v => ({ value: v, label: v[0] + v.slice(1).toLowerCase() })), 'INTERNAL');
  const products = state.catalog.products;
  const prodSel = select(products.map(p => ({ value: p.product_id, label: p.code })), defaultProductId());
  const prodRow = field('Product', prodSel);
  const scopeSeg = segmented(scopes, scope, v => { scope = v; prodRow.classList.toggle('hidden', v !== 'PRODUCT'); });
  prodRow.classList.toggle('hidden', scope !== 'PRODUCT');
  const useAi = h('input', { type: 'checkbox', checked: true });
  const result = h('div');

  const upload = h('button', { class: 'primary', onclick: e => busy(e.currentTarget, async () => {
    if (!file) throw new Error('Choose a file first.');
    if (!scope) throw new Error('Select an organisation with an environment first.');
    if (scope === 'SITE' && !state.environment) throw new Error('Choose an environment in the top bar.');
    const form = new FormData();
    form.append('file', file);
    form.append('licence_id', lic.value);
    form.append('scope', scope);
    form.append('classification', cls.value);
    form.append('use_ai', me.ai_enabled && useAi.checked ? 'true' : 'false');
    if (title.value.trim()) form.append('title', title.value.trim());
    if (scope === 'SITE') form.append('environment_id', state.environment);
    if (scope === 'PRODUCT') { form.append('product_id', prodSel.value); if (!state.tenant) form.append('shared', 'true'); }
    const r = await api('POST', '/v1/documents', { form });
    refreshCounts();
    toast(`Extracted ${r.drafts} candidate${r.drafts === 1 ? '' : 's'}.`, 'ok');
    clear(result, h('div', { class: `note ${r.drafts ? 'ok' : 'warn'}` },
      h('strong', {}, r.title), ` — ${r.drafts} candidate${r.drafts === 1 ? '' : 's'} extracted (${r.method === 'AI' ? 'AI-assisted' : 'rule-based'}, ${r.characters.toLocaleString()} characters).`,
      r.notes?.length ? h('div', { class: 'small' }, r.notes.join(' ')) : null,
      h('div', { class: 'spacer' }),
      r.drafts ? h('button', { class: 'primary', onclick: () => go(`inbox?batch=document:${r.artifact_id}`) }, 'Review the candidates →')
        : h('span', {}, 'No knowledge patterns were recognised. Try the chat or widgets, or enable AI assistance.')));
    setFile(null); title.value = '';
    loadList();
  }) }, '⬆️ Upload and extract');

  const list = h('div');
  async function loadList() {
    const { documents: docs } = await get('/v1/documents');
    clear(list, docs.length ? h('table', { class: 't' },
      h('thead', {}, h('tr', {}, ['Document', 'Scope', 'Uploaded', 'Method', 'Waiting', 'Sent'].map(x => h('th', {}, x)))),
      h('tbody', {}, docs.map(d => h('tr', { class: 'click', onclick: () => go(`documents/${d.artifact_id}`) },
        h('td', {}, h('strong', {}, d.title), h('div', { class: 'small muted' }, d.original_filename)),
        h('td', {}, h('span', { class: 'badge' }, d.scope)),
        h('td', { class: 'small nowrap' }, fmtDate(d.uploaded_at)),
        h('td', {}, d.stats?.method === 'AI' ? h('span', { class: 'badge violet' }, 'AI') : h('span', { class: 'badge' }, 'Rules')),
        h('td', {}, d.pending_drafts ? h('span', { class: 'badge brand' }, d.pending_drafts) : '–'),
        h('td', {}, d.sent_drafts || '–')))))
      : empty('📚', 'No documents yet', 'Upload policies, product manuals, glossaries or runbooks.'));
  }

  put(el, 
    h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, '📄 Documents'),
      h('p', {}, 'Upload a document and GnosisLync extracts glossary terms, rules, calculations and procedures as drafts. Each draft keeps the exact passage it came from, so reviewers can check it.'))),
    h('div', { class: 'split' },
      h('div', { class: 'card' }, h('div', { class: 'form' }, drop, picker,
        field('Title', title),
        field('Where does it apply?', scopeSeg.el), prodRow,
        field('Licence / usage rights', lic), licHelp,
        field('Classification', cls),
        me.ai_enabled ? h('label', { class: 'check' }, useAi, 'Use AI extraction (only if the licence allows it)') : h('p', { class: 'small muted' }, 'Rule-based extraction (AI assistance is not configured).'),
        upload, result)),
      h('div', { class: 'card' }, h('h3', {}, 'Uploaded documents'), list)),
  );
  loadList();
}

async function detail(el, id, go) {
  const d = await get(`/v1/documents/${id}`);
  const { drafts } = await get(`/v1/drafts?status=ALL&batch_ref=document:${id}`);
  put(el, 
    h('div', { class: 'page-head' }, h('div', { class: 'grow' }, h('a', { href: '#/documents' }, '← Documents'), h('h1', {}, d.title),
      h('p', { class: 'muted' }, `${d.original_filename} · ${d.licence_name} · ${d.classification.toLowerCase()} · uploaded ${fmtDate(d.uploaded_at)}`)),
      h('div', { class: 'row' },
        h('button', { onclick: async () => { const r = await api('GET', `/v1/documents/${id}/file`, { raw: true }); const url = URL.createObjectURL(await r.blob()); const a = h('a', { href: url, download: d.original_filename }); a.click(); URL.revokeObjectURL(url); } }, '⬇️ Download original'),
        d.pending_drafts ? h('button', { class: 'primary', onclick: () => go(`inbox?batch=document:${id}`) }, `Review ${d.pending_drafts} waiting drafts`) : null)),
    h('div', { class: 'split wide-left' },
      h('div', { class: 'card' }, h('h3', {}, `Candidates (${drafts.length})`),
        drafts.length ? h('table', { class: 't' }, h('tbody', {}, drafts.map(x => h('tr', {},
          h('td', {}, h('strong', {}, x.proposal.name), h('div', { class: 'small muted' }, x.proposal.kind.replace(/_/g, ' '))),
          h('td', {}, statusBadge(x.status)))))) : empty('🤷', 'No candidates', 'Nothing recognisable was found in this document.')),
      h('div', { class: 'card' }, h('h3', {}, 'Extracted text'), h('pre', { class: 'excerpt' }, d.text.slice(0, 60000)))),
  );
}
