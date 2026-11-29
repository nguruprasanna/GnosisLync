// Small DOM toolkit: element builder, toasts, drawers/modals, markdown, badges and form widgets.

export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'text') el.textContent = v;
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
    else if (k === 'value') el.value = v;
    else if (k === 'checked' || k === 'disabled' || k === 'selected' || k === 'multiple') el[k] = !!v;
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else el.setAttribute(k, v === true ? '' : v);
  }
  append(el, children);
  return el;
}

function append(el, children) {
  for (const c of children.flat(Infinity)) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
}

export function clear(el, ...children) { el.replaceChildren(); append(el, children); return el; }

export const ICONS = {
  book: '📘', bulb: '💡', rule: '⚖️', calc: '🧮', flow: '🔀', gear: '⚙️', table: '🗄️', field: '🏷️',
  map: '🔗', law: '🏛️', chat: '💬', note: '📝', home: '🏠', add: '➕', doc: '📄', db: '🛢️', inbox: '📥',
  review: '✅', explore: '🔎', pkg: '📦', audit: '🧾', admin: '🛠️', help: '❓', api: '🔌',
};
export const icon = name => ICONS[name] || ICONS.note;

export function toast(message, kind = '') {
  const el = h('div', { class: `toast ${kind}` }, message);
  document.getElementById('toasts').append(el);
  setTimeout(() => el.remove(), kind === 'err' ? 8000 : 4000);
}

export function errorToast(e) {
  toast(e?.code && e.code !== 'NETWORK' ? `${e.message} (${e.code})` : (e?.message || String(e)), 'err');
}

/** Run an async action with a busy button and error toasts. */
export async function busy(button, fn) {
  const label = button?.textContent;
  if (button) { button.disabled = true; button.textContent = '…'; }
  try { return await fn(); } catch (e) { errorToast(e); return undefined; } finally {
    if (button) { button.disabled = false; button.textContent = label; }
  }
}

export function drawer(title, body, footer = []) {
  const close = () => overlay.remove();
  const overlay = h('div', { class: 'overlay', onclick: e => { if (e.target === overlay) close(); } },
    h('div', { class: 'drawer', role: 'dialog', 'aria-label': title },
      h('div', { class: 'head' }, h('h2', { class: 'grow', style: null }, title), h('button', { class: 'ghost', onclick: close, 'aria-label': 'Close' }, '✕')),
      h('div', { class: 'body' }, body),
      footer.length ? h('div', { class: 'foot' }, footer) : null));
  document.body.append(overlay);
  const onKey = e => { if (e.key === 'Escape') { close(); document.removeEventListener('keydown', onKey); } };
  document.addEventListener('keydown', onKey);
  return { close, el: overlay };
}

export function modal(title, body, actions) {
  return new Promise(resolve => {
    const done = v => { overlay.remove(); resolve(v); };
    const overlay = h('div', { class: 'overlay center', onclick: e => { if (e.target === overlay) done(null); } },
      h('div', { class: 'modal', role: 'dialog' },
        h('div', { class: 'head' }, h('h3', { class: 'grow' }, title)),
        h('div', { class: 'body' }, body),
        h('div', { class: 'foot' }, actions(done))));
    document.body.append(overlay);
    overlay.querySelector('input, textarea, select')?.focus();
  });
}

export function confirmBox(title, message, okLabel = 'Confirm', danger = false) {
  return modal(title, h('p', {}, message), done => [
    h('button', { onclick: () => done(false) }, 'Cancel'),
    h('button', { class: danger ? 'danger solid' : 'primary', onclick: () => done(true) }, okLabel),
  ]);
}

export function promptBox(title, label, { value = '', multiline = false, required = true, okLabel = 'OK', help } = {}) {
  const input = multiline ? h('textarea', { value }) : h('input', { value });
  return modal(title, h('label', { class: 'field' }, label, input, help ? h('span', { class: 'help' }, help) : null), done => [
    h('button', { onclick: () => done(null) }, 'Cancel'),
    h('button', {
      class: 'primary',
      onclick: () => { if (required && !input.value.trim()) { input.focus(); return; } done(input.value.trim()); },
    }, okLabel),
  ]);
}

export function fmtDate(v) {
  if (!v) return '';
  const d = new Date(v);
  return isNaN(d) ? String(v) : d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

const STATUS = {
  VERIFIED: 'ok', APPROVED: 'ok', PUBLISHED: 'ok', SUCCEEDED: 'ok', SENT: 'ok',
  UNDER_REVIEW: 'warn', IN_REVIEW: 'warn', PENDING: 'brand', OPEN: 'brand', PROVISIONAL: 'violet',
  PARTIALLY_APPROVED: 'violet', CANDIDATE: 'brand', OBSERVED: 'accent', DRAFT: '', VALIDATING: 'warn',
  REJECTED: 'danger', FAILED: 'danger', INCORRECT: 'danger', WITHDRAWN: 'danger', DISCARDED: '',
  SUPERSEDED: '', DEPRECATED: '', VALIDATION_FAILED: 'danger', RUNNING: 'warn', APPROVED_SOURCE: 'ok',
};
export const nice = s => String(s ?? '').replace(/_/g, ' ').toLowerCase().replace(/^\w/, c => c.toUpperCase());
export const statusBadge = s => h('span', { class: `badge ${STATUS[s] || ''}` }, nice(s));
export function sigBadge(s) {
  if (!s || s === 'NONE') return null;
  return h('span', { class: `badge ${s === 'HIGH' ? 'danger' : s === 'MEDIUM' ? 'warn' : ''}`, title: 'Financial significance' }, `💰 ${nice(s)}`);
}
export const sourceBadge = s => h('span', { class: 'badge' }, { FORM: '📝 Widget', CHAT: '💬 Chat', DOCUMENT: '📄 Document', DISCOVERY: '🛢️ Discovery', API: '🔌 API', PACKAGE: '📦 Package' }[s] || s);

/** Multi-select chips; returns {el, value()} */
export function chipSelect(options, selected = []) {
  const on = new Set(selected);
  const el = h('div', { class: 'chips' }, options.map(o => {
    const chip = h('span', { class: `chip ${on.has(o.value) ? 'on' : ''}`, title: o.title || '', role: 'checkbox', tabindex: 0 }, o.label);
    const toggle = () => { on.has(o.value) ? on.delete(o.value) : on.add(o.value); chip.classList.toggle('on'); };
    chip.addEventListener('click', toggle);
    chip.addEventListener('keydown', e => { if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); toggle(); } });
    return chip;
  }));
  return { el, value: () => options.map(o => o.value).filter(v => on.has(v)) };
}

/** Segmented single choice; returns {el, value()} */
export function segmented(options, value, onChange) {
  let current = value;
  const buttons = options.map(o => h('button', {
    type: 'button', class: o.value === current ? 'on' : '', title: o.title || '',
    onclick: () => { current = o.value; buttons.forEach((b, i) => b.classList.toggle('on', options[i].value === current)); onChange?.(current); },
  }, o.label));
  return { el: h('div', { class: 'seg' }, buttons), value: () => current };
}

export function select(options, value, attrs = {}) {
  return h('select', attrs, options.map(o => h('option', { value: o.value, selected: o.value === value }, o.label)));
}

export function field(label, control, help, required = false) {
  return h('label', { class: 'field' }, h('span', { class: required ? 'req' : '' }, label), control, help ? h('span', { class: 'help' }, help) : null);
}

export function empty(icon_, title, text, action) {
  return h('div', { class: 'empty' }, h('div', { class: 'big' }, icon_), h('h3', {}, title), text ? h('p', {}, text) : null, action || null);
}

// ------------------------------------------------------------------ markdown (escape first, then format)
function esc(s) { return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
function inline(s) {
  return esc(s)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, '$1<em>$2</em>')
    .replace(/\[([^\]]+)\]\(((?:https?:\/\/|#|\/)[^)\s]*)\)/g, (_, t, u) => `<a href="${u}"${u.startsWith('http') ? ' target="_blank" rel="noopener"' : ''}>${t}</a>`);
}
export function markdown(src) {
  const lines = String(src || '').replace(/\r/g, '').split('\n');
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (/^```/.test(line)) {
      const buf = []; i++;
      while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++]);
      i++; out.push(`<pre><code>${esc(buf.join('\n'))}</code></pre>`); continue;
    }
    const hm = line.match(/^(#{1,4})\s+(.*)$/);
    if (hm) { out.push(`<h${hm[1].length}>${inline(hm[2])}</h${hm[1].length}>`); i++; continue; }
    if (/^\s*\|/.test(line)) {
      const rows = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) rows.push(lines[i++]);
      const cells = r => r.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());
      const body = rows.filter(r => !/^\s*\|?\s*:?-{2,}/.test(r));
      out.push('<table>' + body.map((r, n) => `<tr>${cells(r).map(c => n === 0 ? `<th>${inline(c)}</th>` : `<td>${inline(c)}</td>`).join('')}</tr>`).join('') + '</table>');
      continue;
    }
    if (/^\s*([-*•]|\d+\.)\s+/.test(line)) {
      const ordered = /^\s*\d+\./.test(line);
      const items = [];
      while (i < lines.length && /^\s*([-*•]|\d+\.)\s+/.test(lines[i])) items.push(lines[i++].replace(/^\s*([-*•]|\d+\.)\s+/, ''));
      out.push(`<${ordered ? 'ol' : 'ul'}>${items.map(x => `<li>${inline(x)}</li>`).join('')}</${ordered ? 'ol' : 'ul'}>`);
      continue;
    }
    if (/^>\s?/.test(line)) {
      const buf = [];
      while (i < lines.length && /^>\s?/.test(lines[i])) buf.push(lines[i++].replace(/^>\s?/, ''));
      out.push(`<blockquote>${inline(buf.join(' '))}</blockquote>`); continue;
    }
    if (!line.trim()) { i++; continue; }
    const buf = [];
    while (i < lines.length && lines[i].trim() && !/^(#{1,4}\s|```|\s*\||\s*([-*•]|\d+\.)\s|>)/.test(lines[i])) buf.push(lines[i++]);
    out.push(`<p>${inline(buf.join(' '))}</p>`);
  }
  const div = h('div', { class: 'md' });
  div.innerHTML = out.join('\n'); // safe: all text was HTML-escaped before formatting
  return div;
}

export function richText(text) {
  // Chat replies: bullets and **bold** only.
  const div = h('div');
  div.innerHTML = inline(String(text || '')).replace(/\n/g, '<br>');
  return div;
}

export function uid() {
  // crypto.randomUUID only exists in secure contexts (https or localhost)
  return (globalThis.crypto?.randomUUID?.() || `${Date.now().toString(36)}${Math.random().toString(36).slice(2)}`).replace(/-/g, '').slice(0, 12);
}

/** Append children, skipping null/false (native append would render them as text). */
export function put(el, ...children) { append(el, children); return el; }
