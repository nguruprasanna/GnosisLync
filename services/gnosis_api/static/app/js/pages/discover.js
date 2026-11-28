import { environments, envLabel, get, post, state } from '../api.js';
import { busy, clear, confirmBox, empty, field, fmtDate, h, select, statusBadge, toast, put } from '../ui.js';

export default async function discover(el, { go, refreshCounts }) {
  const me = state.me;
  const list = h('div');
  async function load() {
    const { sources } = await get('/v1/sources');
    clear(list, sources.length ? h('div', { class: 'stack' }, sources.map(s => card(s)))
      : empty('🛢️', 'No databases connected', me.is_admin ? 'Connect one with the form.' : 'An administrator can connect a database for discovery.'));
  }
  function card(s) {
    const run = s.last_run;
    const stats = run?.stats || {};
    return h('div', { class: 'card flat' },
      h('div', { class: 'row' }, h('h3', { class: 'grow' }, `🛢️ ${s.name}`), statusBadge(s.status)),
      h('dl', { class: 'kv' },
        h('dt', {}, 'Database'), h('dd', {}, h('code', {}, s.display_url || '')),
        h('dt', {}, 'Environment'), h('dd', {}, envLabel(s.environment_id)),
        h('dt', {}, 'Schemas'), h('dd', {}, (s.schemas || []).join(', ') || 'all'),
        h('dt', {}, 'Last run'), h('dd', {}, run ? h('span', {}, statusBadge(run.status), ' ', fmtDate(run.finished_at || run.started_at)) : 'never'),
        run?.status === 'SUCCEEDED' ? [h('dt', {}, 'Found'), h('dd', {}, `${stats.tables} tables, ${stats.columns} columns · ${stats.proposed} proposed, ${stats.unchanged} unchanged`)] : null,
        run?.status === 'FAILED' ? [h('dt', {}, 'Error'), h('dd', { class: 'small' }, run.error?.message)] : null),
      h('div', { class: 'spacer' }),
      h('div', { class: 'row' },
        me.is_admin && s.status === 'APPROVED' ? h('button', { class: 'primary', onclick: e => busy(e.currentTarget, async () => {
          const r = await post(`/v1/sources/${s.source_id}:run`, {});
          refreshCounts();
          if (r.status === 'FAILED') toast(`Discovery failed: ${r.error}`, 'err');
          else toast(`Found ${r.tables} tables / ${r.columns} columns; ${r.proposed} new or changed.`, 'ok');
          await load();
          if (r.proposed) go(`inbox?batch=${encodeURIComponent(r.batch_ref)}`);
        }) }, '▶️ Run discovery') : null,
        stats.proposed ? h('button', { onclick: () => go(`inbox?source=DISCOVERY`) }, '📥 Discovered drafts') : null,
        me.is_admin ? h('button', { class: 'ghost', onclick: e => busy(e.currentTarget, async () => {
          const action = s.status === 'APPROVED' ? 'suspend' : 'resume';
          if (action === 'suspend' && !(await confirmBox('Suspend source', 'Discovery runs will be refused until resumed.', 'Suspend'))) return;
          await post(`/v1/sources/${s.source_id}:${action}`, {}); await load();
        }) }, s.status === 'APPROVED' ? 'Suspend' : 'Resume') : null));
  }

  let formCard = null;
  if (me.is_admin) {
    const envs = environments();
    const env = select(envs.map(e => ({ value: e.environment_id, label: e.label })), state.environment);
    const name = h('input', { placeholder: 'e.g. Core banking reporting DB' });
    const url = h('input', { placeholder: 'postgresql://reader:password@db-host:5432/bankdb', autocomplete: 'off' });
    const schemas = h('input', { placeholder: 'public, reporting (empty = all)' });
    const views = h('input', { type: 'checkbox', checked: true });
    const max = h('input', { type: 'number', value: 500, min: 1, max: 5000 });
    formCard = h('div', { class: 'card' }, h('h3', {}, 'Connect a database'),
      envs.length ? h('div', { class: 'form' },
        field('Environment', env, 'The installation this database belongs to', true),
        field('Name', name, null, true),
        field('Connection URL', url, 'Use a read-only database user. Stored encrypted; never shown again.', true),
        field('Schemas', schemas),
        h('div', { class: 'two' }, h('label', { class: 'check' }, views, 'Include views'), field('Max tables', max)),
        h('div', { class: 'note' }, 'Discovery reads table and column definitions and comments only — never table data. It runs in a read-only session.'),
        h('button', { class: 'primary', onclick: e => busy(e.currentTarget, async () => {
          await post('/v1/sources', {
            environment_id: env.value, name: name.value.trim(), connection_url: url.value.trim(),
            schemas: schemas.value.split(',').map(s => s.trim()).filter(Boolean), include_views: views.checked, max_tables: Number(max.value) || 500,
          });
          toast('Database connected. Run discovery when ready.', 'ok'); name.value = ''; url.value = ''; schemas.value = '';
          await load();
        }) }, 'Connect'),
        h('details', {}, h('summary', { class: 'small muted' }, 'Trying it out? Use the bundled sample bank database'),
          h('p', { class: 'small' }, 'The container installation ships a sample core-banking database. Connection URL:'),
          h('pre', {}, 'postgresql://sample_reader:sample-reader@postgres:5432/sample_bank')))
        : h('p', { class: 'muted' }, 'Create an environment first (Administration → Organisations).'));
  }

  put(el, 
    h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, '🛢️ Database discovery'),
      h('p', {}, 'Give GnosisLync a database and it discovers the tables and columns on its own, including comments, keys and relationships. Each object becomes a draft; unchanged objects are skipped on later runs.'))),
    h('div', { class: me.is_admin ? 'split' : '' }, formCard, h('div', {}, list)),
  );
  load();
}
