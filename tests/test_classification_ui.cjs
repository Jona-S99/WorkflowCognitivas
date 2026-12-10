const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/js/classification.js', 'utf8');

function page(data) {
  class Element {
    constructor(tag = 'div') { this.tagName = tag; this.children = []; this.attributes = {}; this._value = ''; this.disabled = false; this.listeners = {}; }
    get value() { return this.tagName === 'select' ? (this._value || this.children[0]?.value || '') : this._value; }
    set value(v) { this._value = String(v); }
    get firstElementChild() { return this.children[0]; }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = nodes; if (this.tagName === 'select') this._value = ''; }
    setAttribute(key, value) { this.attributes[key] = value; }
    removeAttribute(key) { delete this.attributes[key]; }
    addEventListener(name, fn) { this.listeners[name] = fn; }
    reportValidity() { return this.valid !== false; }
    showModal() { this.open = true; }
    close() { this.open = false; }
    querySelectorAll(selector) {
      const descendants = this.children.flatMap(c => c instanceof Element ? [c, ...c.querySelectorAll('*')] : []);
      if (selector === '*') return descendants;
      if (selector === 'input:checked') return descendants.filter(c => c.tagName === 'input' && c.checked);
      return descendants.filter(c => ['button', 'input', 'select'].includes(c.tagName) && !c.disabled);
    }
  }
  const nodes = new Map();
  const get = id => { if (!nodes.has(id)) nodes.set(id, new Element(id === 'classification-bulk-variable' ? 'select' : 'div')); return nodes.get(id); };
  const calls = [];
  const replies = [];
  const scope = {
    document: {getElementById: get, createElement: tag => new Element(tag), createTextNode: text => text},
    window: {projectId: 'project-a', confirm: () => true}, URLSearchParams, Set, URL, setTimeout,
    fetch: async (url, options = {}) => {
      calls.push({url, options});
      const reply = replies.shift() || {ok: true, data: options.method ? {success: true} : data};
      return {ok: reply.ok, json: async () => reply.data};
    },
  };
  vm.createContext(scope); vm.runInContext(source, scope);
  return {get: id => get(`classification-${id}`), scope, calls, replies, load: () => get('classification-refresh').onclick()};
}
function dataset(count = 2) {
  return {
    variables: [{id: 'age', name: 'Edad', kind: 'number', options: [], version: 1}, {id: 'nse', name: 'NSE', kind: 'select', options: ['Bajo', 'Medio'], version: 1}],
    cases: Array.from({length: count}, (_, i) => ({id: `case-${i}`, name: `Caso ${i}`, values: {}})),
  };
}

test('case table paginates, retains selection through searches and bulk assigns typed zero', async () => {
  const p = page(dataset(25)); await p.load();
  assert.equal(p.get('body').children.length, 20);
  const checkbox = p.get('body').children[0].children[0].children[0];
  checkbox.checked = true; checkbox.onchange();
  p.get('next').onclick();
  assert.equal(p.get('body').children.length, 5);
  p.get('search').value = 'Caso 0'; p.get('search').oninput();
  assert.equal(p.get('body').children[0].children[0].children[0].checked, true);
  assert.equal(p.get('bulk').hidden, false);
  p.get('bulk-input').firstElementChild.value = '0';
  await p.get('apply').onclick();
  const sent = JSON.parse(p.calls.at(-1).options.body);
  assert.deepEqual(sent.document_ids, ['case-0']);
  assert.equal(sent.value, 0);
  assert.equal(p.get('body').children[0].children[2].children[0].value, '0');
});

test('individual saves preserve zero, clear values and restore failed writes', async () => {
  const p = page(dataset()); await p.load();
  const input = p.get('body').children[0].children[2].children[0];
  input.value = '0'; await input.onchange();
  assert.equal(JSON.parse(p.calls.at(-1).options.body).value, 0);
  p.replies.push({ok: false, data: {detail: 'La variable cambió.'}});
  input.value = '18'; await input.onchange();
  assert.equal(input.value, '0');
  assert.equal(p.get('status').textContent, 'La variable cambió.');
  input.value = ''; await input.onchange();
  assert.equal(JSON.parse(p.calls.at(-1).options.body).value, null);
});

test('invalid numeric input is checked before disabling the control', async () => {
  const p = page(dataset()); await p.load();
  const input = p.get('body').children[0].children[2].children[0];
  const count = p.calls.length;
  input.valid = false; input.value = 'invalid'; await input.onchange();
  assert.equal(p.calls.length, count);
  assert.equal(input.attributes['aria-invalid'], 'true');
  assert.equal(input.disabled, false);
});

test('destructive schema changes require confirmation and carry the current version', async () => {
  const data = dataset(); const p = page(data); await p.load();
  p.get('variables').children[0].children[1].onclick();
  p.get('variable-name').value = 'Tramo de edad';
  p.get('variable-kind').value = 'select';
  p.get('variable-options').value = '18–25\n26–35';
  p.replies.push({ok: false, data: {detail: {requires_confirmation: true, message: 'Se borrarán los valores.'}}});
  p.replies.push({ok: true, data: {}});
  await p.get('variable-form').onsubmit({preventDefault() {}});
  const mutations = p.calls.filter(c => c.options.method === 'PATCH');
  assert.equal(mutations.length, 2);
  assert.equal(JSON.parse(mutations[0].options.body).version, 1);
  assert.equal(JSON.parse(mutations[1].options.body).confirm_loss, true);
  assert.equal(p.get('variable-dialog').open, false);
});

test('export preview uses selected variables and shows missing values without losing zero', async () => {
  const data = dataset(); const p = page(data);
  p.replies.push({ok: true, data});
  p.replies.push({ok: true, data: {name: 'Caso 0', rows: 3, values: {age: 0}}});
  const button = p.scope.window.classificationUI.exportButton('/api/projects/project-a/results/result-1/download');
  await button.onclick();
  assert.equal(p.get('export-preview').children[0].children[1].textContent, 0);
  assert.match(p.get('export-status').textContent, /1 variables sin completar/);
  const options = p.get('export-options').children;
  options[1].children[0].checked = false; options[1].children[0].onchange();
  assert.equal(p.get('export-preview').children.length, 1);
  assert.doesNotMatch(p.get('export-status').textContent, /sin completar/);
});
