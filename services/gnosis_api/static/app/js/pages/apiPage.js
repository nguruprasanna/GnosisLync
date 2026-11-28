import { state } from '../api.js';
import { h, toast, put } from '../ui.js';

export default async function apiPage(el) {
  const base = location.origin;
  const t = state.tenant || '<TENANT_CODE>';
  const env = state.environment || '<ENVIRONMENT_ID>';
  const ex = (title, code) => h('div', { class: 'card flat' }, h('h3', {}, title), h('pre', {}, code));
  put(el, 
    h('div', { class: 'page-head' }, h('div', {}, h('h1', {}, '🔌 API access'),
      h('p', {}, 'Everything in the Studio is done through the public REST API, so other systems can add knowledge the same way. Proposals from API clients go through the same Inbox and human review.'))),
    h('div', { class: 'row' },
      h('a', { class: 'btn primary', href: '/docs', target: '_blank' }, '📚 Interactive API docs (OpenAPI)'),
      h('a', { class: 'btn', href: '/openapi.json', target: '_blank' }, 'openapi.json'),
      h('button', { onclick: async () => { try { await navigator.clipboard.writeText(state.token); toast('Your session token is copied (valid until it expires).', 'ok'); } catch { toast('Copy failed: clipboard needs https or localhost.', 'err'); } } }, '📋 Copy my session token')),
    h('div', { class: 'spacer' }),
    h('div', { class: 'note' }, 'For integrations, ask an administrator to create a service account and issue a long-lived API token for it (Administration → Users → API token). Service accounts can propose but never approve.'),
    h('div', { class: 'spacer' }),
    h('div', { class: 'grid cols-2' },
      ex('1. Sign in (people) — or use an issued API token', `curl -s -X POST ${base}/v1/auth/login \\\n  -H 'Content-Type: application/json' \\\n  -d '{"username":"you","password":"…"}'\n# → {"token": "…"}\nexport TOKEN=…`),
      ex('2. Add knowledge and send it for review', `curl -s -X POST ${base}/v1/drafts \\\n  -H "Authorization: Bearer $TOKEN" \\\n  -H 'X-Gnosis-Purpose: KNOWLEDGE_ADMIN' \\\n  -H 'X-Gnosis-Tenant: ${t}' \\\n  -H 'Content-Type: application/json' -d '{\n  "source": "API", "send": true,\n  "drafts": [{"content": {\n    "kind": "glossary_term", "scope": "SITE",\n    "environment_id": "${env}",\n    "name": "Arrears",\n    "definition": "Instalments past due and unpaid.",\n    "domain_codes": ["LENDING"]}}]}'`),
      ex('3. Upload a document', `curl -s -X POST ${base}/v1/documents \\\n  -H "Authorization: Bearer $TOKEN" \\\n  -H 'X-Gnosis-Purpose: KNOWLEDGE_ADMIN' -H 'X-Gnosis-Tenant: ${t}' \\\n  -F file=@policy.pdf -F scope=SITE \\\n  -F environment_id=${env} \\\n  -F licence_id=0c6b1a3e-1d2f-4c5b-9a8e-000000000001`),
      ex('4. Chat capture', `curl -s -X POST ${base}/v1/chat \\\n  -H "Authorization: Bearer $TOKEN" \\\n  -H 'X-Gnosis-Purpose: KNOWLEDGE_ADMIN' -H 'X-Gnosis-Tenant: ${t}' \\\n  -H 'Content-Type: application/json' -d '{"scope":"SITE",\n  "environment_id":"${env}",\n  "messages":[{"role":"user","content":"DPD means days past due."}]}'`),
      ex('5. Read approved knowledge', `curl -s "${base}/v1/entities?status=VERIFIED&q=arrears" \\\n  -H "Authorization: Bearer $TOKEN" \\\n  -H 'X-Gnosis-Purpose: REPORTING' -H 'X-Gnosis-Tenant: ${t}'`),
      ex('6. Read a published package (what products consume)', `curl -s ${base}/v1/packages -H "Authorization: Bearer $TOKEN" \\\n  -H 'X-Gnosis-Purpose: REPORTING'\ncurl -s ${base}/v1/packages/<id>/versions/<semver>/manifest ...`)),
    h('div', { class: 'spacer' }),
    h('div', { class: 'card flat' }, h('h3', {}, 'Headers'), h('dl', { class: 'kv' },
      h('dt', {}, 'Authorization'), h('dd', {}, 'Bearer token from sign-in or an issued API token'),
      h('dt', {}, 'X-Gnosis-Purpose'), h('dd', {}, 'KNOWLEDGE_ADMIN for changes and review; REPORTING / TESTING / DISCOVERY for reads'),
      h('dt', {}, 'X-Gnosis-Tenant'), h('dd', {}, 'Organisation code; required when you add organisation knowledge'),
      h('dt', {}, 'X-Gnosis-Role'), h('dd', {}, 'Role you act under for review decisions and packages'))),
  );
}
