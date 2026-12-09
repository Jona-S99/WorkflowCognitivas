const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const template = fs.readFileSync('app/templates/config.html', 'utf8');
const validation = template.match(/    function checkCanCode\(\) \{[\s\S]*?\n    \}/)[0];

function page({documents = true, csv = true, book = true, policy = true, context = 'Estudio', model = true, running = false} = {}) {
  const nodes = {
    'study-context': {value: context},
    'btn-codificar': {disabled: false},
    'coding-requirements': {textContent: ''},
    'context-validation-msg': {style: {}},
  };
  const scope = {
    uploadedFiles: {document: documents ? ['entrevista.pdf'] : [], csv: csv ? 'pauta.csv' : null},
    workflowRunning: running,
    interviewTab: 'pending',
    codingInterviewCount: () => documents ? 1 : 0,
    document: {getElementById: id => nodes[id], querySelectorAll: () => []},
    window: {inferenceUI: {ready: () => model}, codebookUI: {ready: () => book, lock() {}}, codingPolicyUI: {ready: () => policy, lock() {}}},
  };
  vm.createContext(scope);
  vm.runInContext(validation, scope);
  scope.checkCanCode();
  return {nodes, scope};
}

test('Codificar requires all six inputs in every combination', () => {
  for (let mask = 0; mask < 64; mask++) {
    const p = page({documents: !!(mask & 1), csv: !!(mask & 2), book: !!(mask & 4), context: mask & 8 ? 'Estudio' : '  \n ', model: !!(mask & 16), policy: !!(mask & 32)});
    assert.equal(p.nodes['btn-codificar'].disabled, mask !== 63, `combination ${mask}`);
    assert.match(p.nodes['coding-requirements'].textContent, mask === 63 ? /Todo listo/ : /Falta:/);
  }
});

test('clearing a requirement disables the button again; running and unavailable settings also block it', () => {
  const p = page();
  p.nodes['study-context'].value = '  ';
  p.scope.checkCanCode();
  assert.equal(p.nodes['btn-codificar'].disabled, true);
  assert.match(p.nodes['coding-requirements'].textContent, /contexto del estudio/);
  assert.equal(page({running: true}).nodes['btn-codificar'].disabled, true);
  const unloaded = page();
  unloaded.scope.window = {};
  unloaded.scope.checkCanCode();
  assert.equal(unloaded.nodes['btn-codificar'].disabled, true);
});

test('starting coding refreshes requirements before checking the button', async () => {
  const start = template.match(/    async function startCoding\(\) \{[\s\S]*?\n    \}/)[0];
  const p = page();
  p.nodes['study-context'].value = '';
  vm.runInContext(start, p.scope);
  await p.scope.startCoding();
  assert.equal(p.nodes['btn-codificar'].disabled, true);
});
