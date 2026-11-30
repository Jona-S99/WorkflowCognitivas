const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const code = fs.readFileSync('app/static/js/interviews.js', 'utf8');
function page() {
  const nodes = new Map();
  const node = () => ({children: [], value: '', textContent: '', disabled: false, attributes: {}, classList: {toggle() {}},
    setAttribute(k,v) {this.attributes[k]=v;}, append(...items) {this.children.push(...items);}, replaceChildren() {this.children=[];}, focus() {this.focused=true;}});
  const get = id => {if (!nodes.has(id)) nodes.set(id,node()); return nodes.get(id);};
  const scope = {document: {getElementById: get, createElement: node}, workflowRunning: false, checkCanCode() {}, deleteUploadedDocument() {}};
  vm.createContext(scope);
  vm.runInContext(code, scope);
  return {get, scope, run: js => vm.runInContext(js,scope)};
}
test('60 interviews paginate, search literally and preserve selection across pages and searches', () => {
  const p = page();
  p.run(`interviewDocuments = Array.from({length:60}, (_,i) => ({id:String(i),name:'stored'+i,original_name:'Entrevista '+i,status:'completed',download_url:'/result/'+i,last_success_at:'2026-01-01'})); changeInterviewTab('completed');`);
  assert.equal(p.get('tab-completed').textContent, 'Codificadas (60)');
  assert.equal(p.get('interview-list').children.length, 20);
  assert.equal(p.get('interview-prev').disabled, true);
  const checkbox = p.get('interview-list').children[0].children[0].children[0];
  checkbox.checked = true; checkbox.onchange();
  p.run('interviewPage=2; renderInterviews()');
  assert.equal(p.run('codingInterviewCount()'),1);
  p.get('interview-search').value = 'Entrevista 0';
  p.run('renderInterviews()');
  assert.equal(p.get('interview-list').children.length,1);
  assert.equal(p.get('interview-list').children[0].children[0].children[0].checked,true);
  p.get('interview-search').value = '<script>';
  p.run('renderInterviews()');
  assert.equal(p.get('interview-empty').textContent,'No hay coincidencias.');
  p.run("changeInterviewTab('pending')");
  assert.equal(p.run('selectedInterviews.size'),0);
});
test('pending errors retain prior result; active jobs disable mutations; tabs support keyboard', () => {
  const p = page();
  p.run(`interviewDocuments=[{id:'1',name:'file',original_name:'<script>test</script>',status:'error',error:'Error del motor',download_url:'/old',last_success_at:'2026-01-01'}]; renderInterviews();`);
  assert.equal(p.run('codingInterviewCount()'),1);
  const content = p.get('interview-list').children[0].children[0].children[0];
  assert.equal(content.children[0].textContent,'<script>test</script>');
  assert.equal(content.children.at(-1).href,'/old');
  p.scope.workflowRunning = true;
  p.run('renderInterviews()');
  assert.equal(p.get('interview-list').children[0].children[0].children.at(-1).disabled,true);
  p.get('tab-pending').onkeydown({key:'ArrowRight',preventDefault(){}});
  assert.equal(p.get('tab-completed').attributes['aria-selected'],'true');
  assert.equal(p.get('tab-completed').focused,true);
});
