// Temenos Transact: browse a client's Transact dictionary, capture applications, explain and share fields,
// decode stored records. Live browsing and decoding store nothing.
import { get, post, state } from '../api.js';
import { busy, clear, drawer, empty, errorToast, field, h, nice, put, select, statusBadge, toast } from '../ui.js';

const TEMENOS_LICENCE = '0c6b1a3e-1d2f-4c5b-9a8e-000000000005';

function fieldTable(fields, onExplain) {
  return h('table', { class: 't' },
    h('thead', {}, h('tr', {}, ['No', 'Field', 'Class', 'Type', 'Values', 'JSON path', 'View column', ''].map(x => h('th', {}, x)))),
    h('tbody', {}, fields.map(f => h('tr', {},
      h('td', { class: 'nowrap' }, f.local_ref_position ? `LR ${f.local_ref_position}` : f.field_no || '—'),
      h('td', {}, h('strong', {}, f.name), f.expression ? h('div', { class: 'small muted' }, f.expression) : null),
      h('td', {}, h('span', { class: `badge ${f.field_class === 'USR' ? 'violet' : ''}` }, f.field_class)),
      h('td', {}, f.sys_type),
      h('td', {}, nice(f.multiplicity)),
      h('td', {}, f.json_path ? h('code', {}, f.json_path) : '—'),
      h('td', {}, f.view_column ? h('code', {}, f.view_column) : '—'),
      h('td', {}, h('button', { class: 'sm ghost', onclick: () => onExplain(`t24:${f.application}>${f.name}`) }, 'Explain'))))));
}

export default async function transact(el, { go, refreshCounts }) {
  const me = state.me;
  const licence = (state.catalog?.licences || []).find(l => l.licence_id === TEMENOS_LICENCE);
  const appPane = h('div');
  let sourceId = null;
  let application = null;

  async function explain(key) {
    const { items } = await get(`/v1/transact/fields?key=${encodeURIComponent(key)}`);
    const body = h('div', { class: 'stack' },
      h('p', { class: 'small muted' }, 'Everything you can see with this key: your organisation\'s own definition next to shared meaning, rules and mappings.'),
      items.length ? items.map(i => h('div', { class: 'card flat' },
        h('div', { class: 'row' }, h('strong', { class: 'grow' }, i.name), h('span', { class: 'badge' }, i.shared ? '🌐 Shared' : '🏦 This organisation'),
          h('span', { class: 'badge' }, nice(i.scope)), statusBadge(i.status)),
        i.definition ? h('p', {}, i.definition) : null,
        h('dl', { class: 'kv' }, Object.entries(i.attributes || {}).map(([k, v]) => [h('dt', {}, nice(k)), h('dd', {}, h('code', {}, Array.isArray(v) ? v.join(', ') : String(v)))])),
        me.is_admin && !i.shared && i.scope === 'PRODUCT' ? h('button', { class: 'sm', onclick: e => busy(e.currentTarget, async () => {
          try {
            const r = await post('/v1/transact:share', { entity_ids: [i.entity_id] });
            toast(r.draft_ids.length ? 'Proposed as shared knowledge; it needs review.' : 'Shared knowledge is already identical.', 'ok');
            refreshCounts();
          } catch (ex) {
            if (ex.code === 'IP_NOT_CLEARED') toast('Not shared: Transact metadata is client-licensed and this client\'s licence does not allow reuse by other clients.', 'err');
            else errorToast(ex);
          }
        }) }, '🌐 Share with all clients') : null))
        : empty('🔎', 'Nothing known yet', 'Capture the application first.'));
    drawer(`🏷️ ${key}`, body);
  }

  async function openApp(app) {
    application = app;
    clear(appPane, h('p', { class: 'muted' }, `Reading ${app}…`));
    try {
      const d = await get(`/v1/transact/sources/${sourceId}/applications/${encodeURIComponent(app)}`);
      clear(appPane, h('div', { class: 'card' },
        h('div', { class: 'row' }, h('h3', { class: 'grow' }, `🗄️ ${d.application}`),
          h('span', { class: 'badge' }, `${d.fields.length} fields`), h('span', { class: 'badge accent' }, d.storage),
          h('button', { class: 'primary', onclick: e => busy(e.currentTarget, async () => {
            const r = await post(`/v1/transact/sources/${sourceId}:capture`, { applications: [d.application] });
            refreshCounts();
            if (r.status === 'FAILED') { toast(`Capture failed: ${r.error}`, 'err'); return; }
            toast(`${r.proposed} new or changed, ${r.unchanged} unchanged.`, 'ok');
            if (r.batch_ref) go(`inbox?batch=${encodeURIComponent(r.batch_ref)}`);
          }) }, '📥 Capture application')),
        h('dl', { class: 'kv' },
          h('dt', {}, 'Tables'), h('dd', {}, d.tables.join(', ') || '—'),
          h('dt', {}, 'View'), h('dd', {}, d.view ? `${d.view} (${d.view_columns} columns)` : '—')),
        (d.warnings || []).map(w => h('div', { class: 'note warn' }, w)),
        d.mismatches.length ? h('div', { class: 'note warn' }, h('strong', {}, `${d.mismatches.length} differences between the dictionary and the view`),
          h('ul', {}, d.mismatches.map(m => h('li', {}, `${nice(m.kind)}: ${m.field} — ${m.detail}`)))) : null,
        h('div', { class: 'spacer' }),
        fieldTable(d.fields, explain)));
    } catch (e) { clear(appPane, h('div', { class: 'note danger' }, e.message)); }
  }

  async function sourcePicker() {
    const { sources } = await get('/v1/sources');
    const t24 = sources.filter(s => s.adapter === 't24_tafj');
    if (!t24.length) return h('div', { class: 'card' }, empty('🗄️', 'No Transact database connected', 'Connect the Transact database under Database discovery; it is recognised automatically.'));
    sourceId = t24[0].source_id;
    const sel = select(t24.map(s => ({ value: s.source_id, label: s.name })), sourceId);
    const q = h('input', { placeholder: 'Application, e.g. ACCOUNT' });
    const results = h('div', { class: 'stack' });
    const search = async () => {
      sourceId = sel.value;
      try {
        const { applications } = await get(`/v1/transact/sources/${sourceId}/applications?q=${encodeURIComponent(q.value.trim())}`);
        clear(results, applications.length ? applications.map(a => h('div', { class: `item ${a === application ? 'sel' : ''}`, onclick: () => openApp(a) }, h('div', { class: 'body' }, h('span', { class: 'title' }, a))))
          : h('p', { class: 'muted' }, 'No application matches.'));
      } catch (e) { errorToast(e); }
    };
    q.addEventListener('keydown', e => { if (e.key === 'Enter') search(); });
    return h('div', { class: 'card' }, h('h3', {}, 'Applications'),
      h('div', { class: 'form' }, field('Transact database', sel), field('Search', q), h('button', { onclick: search }, '🔎 Search')),
      h('div', { class: 'spacer' }), results);
  }

  function decoder() {
    const raw = h('textarea', { rows: 6, placeholder: '{"1": "100001", "3": ["Title"], ...}  or  <row id="..."><c1>…</c1></row>' });
    const out = h('div');
    return h('div', { class: 'card' }, h('h3', {}, 'Record decoder'),
      h('p', { class: 'small muted' }, me.is_admin ? 'Paste a stored record to see field names and values for the selected application. Nothing is stored.' : 'Paste a stored record to see its field numbers and values. Nothing is stored.'),
      h('div', { class: 'form' }, field('Record (JSON or XML)', raw), h('button', { onclick: e => busy(e.currentTarget, async () => {
        const body = { record: raw.value };
        if (me.is_admin && sourceId && application) Object.assign(body, { source_id: sourceId, application });
        const r = await post('/v1/transact:decode', body);
        clear(out, h('table', { class: 't' }, h('thead', {}, h('tr', {}, ['No', 'Field', 'Value'].map(x => h('th', {}, x)))),
          h('tbody', {}, r.fields.map(f => h('tr', {}, h('td', {}, f.field_no), h('td', {}, f.name || '—'), h('td', {}, h('code', {}, typeof f.value === 'string' ? f.value : JSON.stringify(f.value))))))));
      }) }, 'Decode')), out);
  }

  const keyInput = h('input', { placeholder: 't24:ACCOUNT>CATEGORY' });
  const explainCard = h('div', { class: 'card' }, h('h3', {}, 'Explain a field'),
    h('div', { class: 'form' }, field('Key', keyInput, 'Application or field: t24:<APPLICATION> or t24:<APPLICATION>><FIELD>'),
      h('button', { onclick: () => explain(keyInput.value.trim()).catch(errorToast) }, 'Explain')));

  put(el,
    h('div', { class: 'page-head' }, h('div', { class: 'grow' }, h('h1', {}, '🗄️ Temenos Transact'),
      h('p', {}, 'Learn how a Transact installation stores its data: applications, fields, JSON/XML paths and view columns, read from its own dictionary (metadata only, read-only).')),
      me.shared_write ? h('button', { onclick: e => busy(e.currentTarget, async () => {
        const r = await post('/v1/transact/starter-knowledge', {}, { tenant: '' });
        toast(r.draft_ids.length ? 'Record-format knowledge sent for shared review.' : 'Starter knowledge is already proposed or approved.', 'ok');
        refreshCounts();
      }) }, '📘 Starter knowledge') : null),
    licence ? h('div', { class: `note ${licence.cross_client_reuse ? 'ok' : ''}` },
      licence.cross_client_reuse ? 'Transact metadata may be shared with all clients (licence cleared).'
        : 'Transact metadata is client-licensed: what is learnt from a client\'s installation stays with that client unless its licence allows reuse.') : null,
    h('div', { class: 'spacer' }),
    me.is_admin ? h('div', { class: 'split' }, await sourcePicker(), appPane) : null,
    h('div', { class: 'spacer' }),
    h('div', { class: 'grid cols-2' }, decoder(), explainCard));
}
