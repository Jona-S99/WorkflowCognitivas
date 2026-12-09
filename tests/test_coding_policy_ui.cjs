const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const code = fs.readFileSync('app/static/js/coding-policy.js', 'utf8');

function page(project = {}) {
  const nodes = new Map();
  const get = id => {
    if (!nodes.has(id)) nodes.set(id, {value: '', disabled: false, hidden: true, textContent: '', listeners: {},
      setAttribute() {}, addEventListener(name, fn) { this.listeners[name] = fn; }});
    return nodes.get(id);
  };
  const requests = [];
  let nextFetch;
  const scope = {window: {projectId: 'project-a'}, document: {getElementById: get}, checkCanCode() {},
    fetch: async (url, options) => {
      requests.push({url, body: JSON.parse(options.body)});
      return nextFetch ? nextFetch() : {ok: true, json: async () => ({success: true})};
    },
  };
  vm.runInNewContext(code, scope);
  const ui = scope.window.codingPolicyUI;
  assert.equal(ui.ready(), false);
  ui.initialize(project);
  return {ui, get: id => get(`coding-policy-${id}`), requests, fetch(fn) {nextFetch = fn;}};
}

test('scope restores per project and saves both directions without changing context', async () => {
  const p = page();
  assert.equal(p.get('scope').value, 'evaluated');
  assert.equal(p.ui.ready(), true);
  p.get('scope').value = 'all';
  await p.get('scope').listeners.change();
  assert.equal(p.requests[0].body.coding_policy.code_probes, true);
  assert.deepEqual(Object.keys(p.requests[0].body), ['coding_policy']);
  assert.match(p.get('hint').textContent, /Evaluadas y sondeos reciben/);
  p.get('scope').value = 'evaluated';
  await p.get('scope').listeners.change();
  assert.equal(p.requests[1].body.coding_policy.code_probes, false);
  assert.equal(page({coding_policy: {code_probes: true}}).get('scope').value, 'all');
});

test('pending save blocks coding; errors preserve selected scope and can be retried', async () => {
  const p = page();
  p.get('scope').value = 'all';
  let release;
  p.fetch(() => new Promise(resolve => {release = resolve;}));
  const save = p.get('scope').listeners.change();
  assert.equal(p.ui.ready(), false);
  assert.equal(p.get('controls').disabled, true);
  release({ok: false, json: async () => ({})});
  await save;
  assert.equal(p.ui.ready(), false);
  assert.equal(p.get('scope').value, 'all');
  assert.equal(p.get('retry').hidden, false);
  assert.match(p.get('status').textContent, /No se pudo guardar/);
  p.fetch(() => ({ok: true, json: async () => ({success: true})}));
  await p.get('retry').listeners.click();
  assert.equal(p.ui.ready(), true);
  assert.equal(p.get('retry').hidden, true);
  p.ui.lock(true);
  assert.equal(p.get('controls').disabled, true);
  assert.equal(p.get('retry').disabled, true);
  const count = p.requests.length;
  await p.get('scope').listeners.change();
  assert.equal(p.requests.length, count);
  p.ui.lock(false);
  assert.equal(p.get('controls').disabled, false);
});
