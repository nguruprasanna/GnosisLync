// The knowledge widget: one form, driven by the kind's field definitions from the catalogue.
import { environments, kind as kindInfo, state } from './api.js';
import { chipSelect, clear, field, h, icon, segmented, select } from './ui.js';

const DEF_LABEL = {
  faq: ['Answer', 'The agreed answer'],
  calculation: ['Explanation', 'What the figure is and when it is used'],
  process: ['Overview', 'What the process achieves and when it runs'],
  business_rule: ['Rule', 'State the rule in one or two sentences'],
  site_rule: ['Description', 'What is configured and its effect'],
};
const SIG_HELP = {
  NONE: 'Purely descriptive; no effect on amounts.',
  LOW: 'Minor operational effect.',
  MEDIUM: 'Affects figures, balances or reports. Needs a qualified reviewer.',
  HIGH: 'A mistake changes money or postings materially. Needs two qualified reviewers (four-eyes).',
};
const SCOPE_LABEL = {
  SITE: ['🏦 Our installation', 'Specific to one environment of your bank'],
  PRODUCT: ['📦 Product', 'Behaviour of a core-banking product'],
  GENERIC: ['🌐 Generic banking', 'True for any bank (shared knowledge)'],
};

function attrControl(f, value) {
  const v = value ?? '';
  switch (f.type) {
    case 'textarea': return h('textarea', { value: Array.isArray(v) ? v.join('\n') : v, rows: 3 });
    case 'list': return h('textarea', { value: Array.isArray(v) ? v.join('\n') : v, rows: 3, placeholder: 'One per line' });
    case 'number': return h('input', { type: 'number', value: v });
    case 'select': return select((f.options || []).map(o => ({ value: o, label: o || '—' })), String(v));
    default: return h('input', { value: Array.isArray(v) ? v.join(', ') : v });
  }
}

function readAttr(f, el) {
  const raw = el.value.trim();
  if (!raw) return undefined;
  if (f.type === 'list') return raw.split('\n').map(s => s.trim()).filter(Boolean);
  if (f.type === 'number') return Number(raw);
  return raw;
}

/**
 * @param {object} opts
 *   kind: string; content: existing DraftContent (optional); allowKindChange: bool; lockScope: bool
 */
export function knowledgeForm({ kind, content = {}, allowKindChange = false, lockScope = false }) {
  const root = h('div', { class: 'form' });
  let currentKind = kind || content.kind;
  const original = { ...content };
  let controls = {};

  function render() {
    const k = kindInfo(currentKind);
    const me = state.me;
    const canShared = !!me?.shared_write;
    const allowed = ['SITE', 'PRODUCT', 'GENERIC'].filter(s => (k.allowed_scopes || []).includes(s))
      .filter(s => s !== 'GENERIC' || canShared)
      .filter(s => s !== 'SITE' || environments().length);
    let scope = original.scope && allowed.includes(original.scope) ? original.scope : (allowed.includes('SITE') ? 'SITE' : allowed[0]);
    const [defLabel, defHelp] = DEF_LABEL[currentKind] || ['Definition / description', 'What it means, in plain words'];

    const name = h('input', { value: original.name || '', placeholder: currentKind === 'faq' ? 'Short title of the question' : 'e.g. Principal outstanding', maxlength: 500 });
    const definition = h('textarea', { value: original.definition || '', rows: 4 });
    const attrs = {};
    const attrFields = (k.attr_schema?.fields || []).map(f => {
      const c = attrControl(f, original.attributes?.[f.key]);
      attrs[f.key] = { f, c };
      return field(f.label, c, f.help);
    });
    const known = new Set((k.attr_schema?.fields || []).map(f => f.key));
    const extra = Object.entries(original.attributes || {}).filter(([key]) => !known.has(key));

    const envSel = select(environments().map(e => ({ value: e.environment_id, label: e.label })), original.environment_id || state.environment);
    const products = state.catalog?.products || [];
    const instProduct = products.find(p => p.code === environments().find(e => e.environment_id === state.environment)?.product_code);
    const prodSel = select(products.map(p => ({ value: p.product_id, label: `${p.code} (${p.vendor})` })), original.product_id || instProduct?.product_id || products[0]?.product_id || '');
    const sharedChk = h('input', { type: 'checkbox', checked: !!original.shared });
    const envRow = field('Environment', envSel, 'Which installation this applies to', true);
    const prodRow = field('Product', prodSel);
    const sharedRow = canShared ? h('label', { class: 'check' }, sharedChk, 'Shared product knowledge (all organisations)') : null;
    const showScope = s => {
      envRow.classList.toggle('hidden', s !== 'SITE');
      prodRow.classList.toggle('hidden', s !== 'PRODUCT');
      sharedRow?.classList.toggle('hidden', s !== 'PRODUCT');
    };
    const scopeSeg = segmented(allowed.map(s => ({ value: s, label: SCOPE_LABEL[s]?.[0] || s, title: SCOPE_LABEL[s]?.[1] })), scope, s => { scope = s; showScope(s); });
    showScope(scope);

    const domains = chipSelect((state.catalog?.domains || []).map(d => ({ value: d.code, label: d.name, title: d.description })), original.domain_codes || []);
    const sigHelp = h('span', { class: 'help' }, SIG_HELP[original.financial_significance || 'NONE']);
    const sig = segmented(['NONE', 'LOW', 'MEDIUM', 'HIGH'].map(v => ({ value: v, label: v[0] + v.slice(1).toLowerCase() })), original.financial_significance || 'NONE', v => { sigHelp.textContent = SIG_HELP[v]; });
    const epistemic = select([
      { value: 'FACT', label: 'Fact — stated by a source or system' },
      { value: 'INTERPRETATION', label: 'Interpretation — our reading of the facts' },
      { value: 'IMPLEMENTATION_SPECIFIC', label: 'Implementation specific — true for this setup only' },
      { value: 'ASSUMPTION', label: 'Assumption — believed but not confirmed' },
    ], original.epistemic_class || 'FACT');
    const sensitivity = select(['PUBLIC', 'INTERNAL', 'CONFIDENTIAL', 'RESTRICTED'].map(v => ({ value: v, label: v[0] + v.slice(1).toLowerCase() })), original.sensitivity || 'INTERNAL');

    const kindSel = allowKindChange ? select((state.catalog?.kinds || []).map(x => ({ value: x.kind, label: `${icon(x.icon)} ${x.display_name}` })), currentKind) : null;
    kindSel?.addEventListener('change', () => { snapshot(); currentKind = kindSel.value; render(); });

    controls = { name, definition, attrs, envSel, prodSel, sharedChk, scope: () => scope, domains, sig, epistemic, sensitivity };
    clear(root, 
      kindSel ? field('Type of knowledge', kindSel) : h('div', { class: 'row' }, h('span', { class: 'badge brand' }, `${icon(k.icon)} ${k.display_name}`), h('span', { class: 'muted small' }, k.description)),
      field(currentKind === 'faq' ? 'Question title' : 'Name', name, null, true),
      field(defLabel, definition, defHelp),
      attrFields.length ? h('div', { class: 'two' }, attrFields) : null,
      extra.length ? h('div', {}, h('div', { class: 'muted small' }, 'Other details'), h('dl', { class: 'kv' }, extra.flatMap(([key, v]) => [h('dt', {}, key), h('dd', {}, Array.isArray(v) ? v.join(', ') : String(v))]))) : null,
      h('hr'),
      lockScope ? null : field('Where does this apply?', scopeSeg.el),
      lockScope ? null : h('div', { class: 'two' }, envRow, prodRow),
      lockScope ? null : sharedRow,
      field('Business domains', domains.el, 'Decides which specialists can review it'),
      h('div', { class: 'stack' }, field('Financial significance', sig.el), sigHelp),
      h('div', { class: 'two' }, field('Kind of statement', epistemic), field('Sensitivity', sensitivity)),
    );
  }

  function snapshot() {
    if (!controls.name) return;
    Object.assign(original, collect(false));
  }

  function collect(validate = true) {
    const c = controls;
    const attributes = { ...(original.attributes || {}) };
    for (const [key, { f, c: el }] of Object.entries(c.attrs)) {
      const v = readAttr(f, el);
      if (v === undefined) delete attributes[key]; else attributes[key] = v;
    }
    const scope = lockScope ? original.scope : c.scope();
    const out = {
      ...original,
      kind: currentKind,
      name: c.name.value.trim(),
      definition: c.definition.value.trim() || null,
      attributes,
      scope,
      environment_id: scope === 'SITE' ? (lockScope ? original.environment_id : c.envSel.value) || null : null,
      product_id: scope === 'PRODUCT' ? (lockScope ? original.product_id : c.prodSel.value) || null : (lockScope ? original.product_id || null : null),
      shared: scope === 'PRODUCT' ? !!c.sharedChk.checked : false,
      domain_codes: c.domains.value(),
      financial_significance: c.sig.value(),
      epistemic_class: c.epistemic.value,
      sensitivity: c.sensitivity.value,
    };
    if (validate) {
      if (!out.name) { c.name.focus(); throw new Error('Please enter a name.'); }
      if (scope === 'SITE' && !out.environment_id) throw new Error('Choose the environment this applies to (an administrator can create one under Admin → Organisations).');
      if (!scope) throw new Error('This kind of knowledge cannot be added in your current workspace.');
    }
    for (const k of ['materiality']) if (out[k] == null) delete out[k];
    return out;
  }

  render();
  return { el: root, value: () => collect(true) };
}
