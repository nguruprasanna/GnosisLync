import { post, state } from '../api.js';
import { knowledgeForm } from '../knowledgeForm.js';
import { busy, clear, h, icon, toast, put } from '../ui.js';

export default async function add(el, { rest, go, refreshCounts }) {
  const kinds = state.catalog.kinds;
  const chosen = rest[0];
  if (!chosen) {
    put(el, 
      h('div', { class: 'page-head' }, h('div', {},
        h('h1', {}, 'Add knowledge'),
        h('p', {}, 'Pick the kind of knowledge. Each widget asks for exactly the details reviewers need. You can save to your Inbox and send later, or send for review straight away.'))),
      h('div', { class: 'grid cols-3' }, kinds.map(k => h('div', { class: 'card tile', tabindex: 0, role: 'link', onclick: () => go(`add/${k.kind}`) },
        h('div', { class: 'ico' }, icon(k.icon)), h('h3', {}, k.display_name), h('p', {}, k.description)))),
    );
    return;
  }
  const form = knowledgeForm({ kind: chosen });
  const save = async (send, btn) => busy(btn, async () => {
    const content = form.value();
    const r = await post('/v1/drafts', { drafts: [{ content }], source: 'FORM', send });
    refreshCounts();
    if (send) {
      const cs = r.sent?.change_sets?.[0];
      if (r.sent?.unchanged?.length) toast('Nothing to send: identical to the current knowledge.', 'ok');
      else toast(`Sent for review (${cs?.status?.toLowerCase().replace('_', ' ')}).`, 'ok');
      if (cs) go(`review/${cs.change_set_id}`);
    } else {
      toast('Saved to your Inbox.', 'ok');
      clear(el); add(el, { rest, go, refreshCounts });
    }
  });
  const saveBtn = h('button', { onclick: e => save(false, e.currentTarget) }, '📥 Save to Inbox');
  const sendBtn = h('button', { class: 'primary', onclick: e => save(true, e.currentTarget) }, '✅ Send for review');
  put(el, 
    h('div', { class: 'page-head' }, h('div', {}, h('a', { href: '#/add' }, '← All widgets'), h('h1', {}, `${icon(state.catalog.kinds.find(k => k.kind === chosen)?.icon)} New ${state.catalog.kinds.find(k => k.kind === chosen)?.display_name.toLowerCase() || chosen}`))),
    h('div', { class: 'split wide-left' },
      h('div', { class: 'card' }, form.el, h('hr'), h('div', { class: 'row' }, h('div', { class: 'grow' }), saveBtn, sendBtn)),
      h('div', { class: 'stack' },
        h('div', { class: 'card flat' }, h('h3', {}, 'What happens next'),
          h('ol', {}, h('li', {}, 'Your entry becomes a draft (or goes straight into a change set if you send it).'),
            h('li', {}, 'Specialists whose role covers the domain and significance review it. You cannot approve your own entry.'),
            h('li', {}, 'HIGH significance needs two approvals. Once approved it is VERIFIED and can be published in a package.'))),
        h('div', { class: 'card flat' }, h('h3', {}, 'Tips'),
          h('ul', {}, h('li', {}, 'Write the definition so a new colleague would understand it.'),
            h('li', {}, 'Pick domains carefully: they decide who reviews.'),
            h('li', {}, 'If it changes amounts or postings, set the financial significance.'))))),
  );
}
