import { environments, post, state, defaultProductId } from '../api.js';
import { clear, errorToast, h, richText, segmented, select, uid, put } from '../ui.js';

const SS = 'gnosis.chat';
const EXAMPLES = [
  'Arrears means instalments past their due date and still unpaid.',
  'Interest is calculated as principal * rate * days / 360.',
  'Loans above 1,000,000 EUR must be approved by the credit committee.',
  'Rule: if a repayment date is a holiday, it moves to the next working day.',
  'What is arrears?',
];

function load() { try { return JSON.parse(sessionStorage.getItem(SS)) || null; } catch { return null; } }
function save(s) { try { sessionStorage.setItem(SS, JSON.stringify(s)); } catch { /* ignore */ } }

export default async function chat(el, { go, refreshCounts }) {
  const me = state.me;
  let session = load() || { ref: uid(), messages: [], drafts: {} };
  const scopes = [];
  if (environments().length) scopes.push({ value: 'SITE', label: '🏦 Our installation' });
  if (state.tenant || me.shared_write) scopes.push({ value: 'PRODUCT', label: '📦 Product' });
  if (me.shared_write) scopes.push({ value: 'GENERIC', label: '🌐 Generic banking' });
  let scope = scopes[0]?.value;
  const products = state.catalog.products;
  const prodSel = select(products.map(p => ({ value: p.product_id, label: p.code })), defaultProductId());
  const scopeSeg = segmented(scopes, scope, v => { scope = v; prodSel.classList.toggle('hidden', v !== 'PRODUCT'); });
  prodSel.classList.toggle('hidden', scope !== 'PRODUCT');

  const log = h('div', { class: 'log', 'aria-live': 'polite' });
  const input = h('textarea', { placeholder: 'Tell me something you know, or ask a question… (Enter to send, Shift+Enter for a new line)' });
  const sendBtn = h('button', { class: 'primary' }, 'Send');

  function bubble(m, i) {
    const drafts = session.drafts[i] || [];
    return h('div', { class: `msg ${m.role}` },
      m.role === 'assistant' ? richText(m.content) : m.content,
      drafts.length ? h('div', { class: 'drafts' }, drafts.map(d => h('a', { class: 'badge brand', href: '#/inbox?source=CHAT' }, `📥 ${d.name}`))) : null);
  }
  function paint(typing = false) {
    clear(log,
      session.messages.length ? null : h('div', { class: 'msg assistant' }, richText(
        `Hi ${me.display_name.split(' ')[0]}! Tell me what you know about your bank, products or banking in general and I will turn it into knowledge drafts for review. ` +
        (me.ai_enabled ? 'I am AI-assisted: I may ask follow-up questions.' : 'Use plain sentences such as “X means …”, “Rule: …” or “Y is calculated as …”. Type **help** for more.'))),
      session.messages.map(bubble),
      typing ? h('div', { class: 'msg assistant typing' }, 'Thinking…') : null);
    log.scrollTop = log.scrollHeight;
  }

  async function send(text) {
    const content = (text ?? input.value).trim();
    if (!content) return;
    if (!scope) { errorToast(new Error('Select an organisation with an environment (or ask an administrator) before capturing knowledge.')); return; }
    if (scope === 'SITE' && !state.environment) { errorToast(new Error('Choose an environment in the top bar first.')); return; }
    input.value = '';
    session.messages.push({ role: 'user', content });
    paint(true); sendBtn.disabled = true;
    try {
      const r = await post('/v1/chat', {
        messages: session.messages.slice(-40), scope,
        environment_id: scope === 'SITE' ? state.environment : null,
        product_id: scope === 'PRODUCT' ? prodSel.value : null,
        shared: scope === 'PRODUCT' && !state.tenant,
        session_ref: session.ref,
      });
      session.messages.push({ role: 'assistant', content: r.reply || 'Noted.' });
      if (r.drafts.length) { session.drafts[session.messages.length - 1] = r.drafts; refreshCounts(); }
    } catch (e) {
      session.messages.push({ role: 'assistant', content: `⚠️ ${e.message}` });
    } finally {
      sendBtn.disabled = false; save(session); paint(); input.focus({ preventScroll: true });
    }
  }
  sendBtn.addEventListener('click', () => send());
  input.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); } });

  put(el, 
    h('div', { class: 'page-head' }, h('div', { class: 'grow' },
      h('h1', {}, '💬 Capture by chat'),
      h('p', {}, 'Every statement you make is captured as a draft in your Inbox. Questions are answered from the knowledge base.')),
      h('div', { class: 'row' },
        h('button', { onclick: () => go('inbox?source=CHAT') }, '📥 Open captured drafts'),
        h('button', { class: 'ghost', onclick: () => { session = { ref: uid(), messages: [], drafts: {} }; save(session); paint(); } }, 'New conversation'))),
    h('div', { class: 'row', style: null }, h('span', { class: 'muted small' }, 'Capturing as:'), scopeSeg.el, prodSel),
    h('div', { class: 'spacer' }),
    h('div', { class: 'chat' }, log, h('div', { class: 'composer' }, input, sendBtn)),
    h('div', { class: 'spacer' }),
    h('div', { class: 'chips' }, h('span', { class: 'muted small' }, 'Try:'), EXAMPLES.map(x => h('span', { class: 'chip', onclick: () => send(x) }, x))),
  );
  paint();
  input.focus({ preventScroll: true });
}
