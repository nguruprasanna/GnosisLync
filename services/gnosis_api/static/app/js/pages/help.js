import { get } from '../api.js';
import { clear, h, markdown, put } from '../ui.js';

export default async function help(el, { rest, go }) {
  const { guides } = await get('/v1/guides');
  const slug = rest[0] || guides[0]?.slug;
  const pane = h('div', { class: 'card' });
  put(el, h('div', { class: 'split' },
    h('div', { class: 'card' }, h('h3', {}, 'User guide'), h('nav', { class: 'nav' }, guides.map(g => h('a', { href: `#/help/${g.slug}`, class: g.slug === slug ? 'active' : '' }, g.title)))),
    pane));
  if (!slug) { put(pane, h('p', {}, 'No guides installed.')); return; }
  const g = await get(`/v1/guides/${slug}`);
  clear(pane, markdown(g.markdown));
  pane.querySelectorAll('a[href$=".md"]').forEach(a => { const s = a.getAttribute('href').replace(/^.*\//, '').replace(/\.md$/, ''); a.setAttribute('href', `#/help/${s}`); });
  void go;
}
