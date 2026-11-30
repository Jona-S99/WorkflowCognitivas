const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/js/inference.js', 'utf8');
const defaults = {mode:'openai', profile:'ollama', base_url:'http://localhost:11434/v1', extraction_model:'gpt-5-mini', coding_model:'gpt-5', review_model:'gpt-5', local_concurrency:1, authentication:'none'};
async function page({saved=null, capabilities={openai_key_available:false,local_key_available:false,local_base_url:null}, storageThrows=false}={}) {
  const nodes = new Map();
  function element() { return {value:'', hidden:false, disabled:false, textContent:'', children:[], listeners:{}, addEventListener(name, handler){this.listeners[name]=handler;}, append(node){this.children.push(node);}, replaceChildren(){this.children=[];}}; }
  const get=id=>{if(!nodes.has(id)) nodes.set(id,element()); return nodes.get(id);};
  const storage = new Map(saved ? [['workflow.inference.v1',saved]] : []);
  const requests=[];
  const window={};
  const context={window, URL, Map, document:{getElementById:get,querySelectorAll:()=>[],createElement:element},localStorage:{getItem:k=>{if(storageThrows)throw Error();return storage.get(k)||null;},setItem:(k,v)=>{if(storageThrows)throw Error();storage.set(k,v);}},fetch:async (url, options)=>{requests.push({url,options}); return {ok:true,json:async()=>url.endsWith('capabilities')?capabilities:{success:true,stages:[{stage:'extraction',success:true,message:'Verificado'}]}};}};
  vm.runInNewContext(source, context);
  await window.inferenceUI.initialize();
  async function change(id,value) {const node=get('inference-'+id);node.value=value;await node.listeners.input();}
  return {ui:window.inferenceUI,get:id=>get('inference-'+id),change,storage,requests};
}
test('OpenAI requires a key and persists only preferences', async()=>{
  const p=await page();
  assert.equal(p.ui.ready(),false);
  await p.change('key','alice-secret');
  assert.equal(p.ui.ready(),true);
  assert.equal(p.ui.payload().api_key,'alice-secret');
  await p.change('extraction','chosen-model');
  assert(!JSON.stringify([...p.storage]).includes('alice-secret'));
  const reloaded=await page({saved:p.storage.get('workflow.inference.v1')});
  assert.equal(reloaded.get('extraction').value,'chosen-model');
  assert.equal(reloaded.get('key').value,'');
  assert.equal(reloaded.ui.ready(),false);
});
test('local authentication and keys stay scoped to URL',async()=>{
  const p=await page();
  await p.change('key','cloud-secret');
  await p.change('mode','local');
  assert.equal(p.get('key-field').hidden,true);
  assert.equal(p.ui.ready(),true);
  assert.equal(p.ui.payload().api_key,undefined);
  await p.change('auth','api_key');
  assert.equal(p.ui.ready(),false);
  await p.change('key','local-secret');
  await p.change('url','http://other:8080/v1');
  assert.equal(p.get('key').value,'');
  assert.equal(p.ui.ready(),false);
  await p.change('key','other-secret');
  await p.change('url','http://localhost:11434/v1/');
  assert.equal(p.ui.payload().api_key,'local-secret');
  await p.change('mode','openai');
  assert.equal(p.ui.payload().api_key,'cloud-secret');
  assert(!JSON.stringify([...p.storage]).includes('-secret'));
});
test('managed keys hidden and never sent from the page',async()=>{
  const p=await page({capabilities:{openai_key_available:true,local_key_available:true,local_base_url:'http://managed:8080/v1'}});
  assert.equal(p.get('key-field').hidden,true);
  assert.equal(p.get('managed').hidden,false);
  assert.equal(p.ui.payload().api_key,undefined);
  await p.change('mode','local');
  assert.equal(p.get('url').value,'http://managed:8080/v1');
  assert.equal(p.get('auth-field').hidden,true);
  await p.change('url','http://other:8080/v1');
  assert.equal(p.get('managed').hidden,true);
  assert.equal(p.get('auth-field').hidden,false);
});
test('invalid storage, versions, credentials in URL and unavailable storage recover',async()=>{
  for(const saved of ['invalid','null','{"version":2}', JSON.stringify({version:1,preferences:{...defaults,base_url:'https://key:secret@host/v1'}}),JSON.stringify({version:1,preferences:{...defaults,local_concurrency:0}})]) {
    const p=await page({saved});
    assert.equal(p.get('mode').value,'openai');
    assert.equal(p.get('extraction').value,'gpt-5-mini');
    assert.equal(p.get('concurrency').value,1);
  }
  const p=await page({storageThrows:true});
  await p.change('mode','local');
  assert.equal(p.ui.ready(),true);
});
test('same-model action, profile defaults and synthetic test payload',async()=>{
  const p=await page();
  await p.change('mode','local');
  await p.change('profile','llama.cpp');
  assert.equal(p.get('url').value,'http://localhost:8080/v1');
  await p.change('extraction','local-model');
  p.get('same-model').listeners.click();
  assert.equal(p.get('review').value,'local-model');
  assert.equal(p.get('coding').value,'local-model');
  await p.get('test').listeners.click();
  const request=p.requests.at(-1);
  assert.equal(request.url,'/workflow/test-inference');
  assert.equal(JSON.parse(request.options.body).inference.coding_model,'local-model');
  assert.equal(p.get('results').children.length,2);
  assert.equal(p.get('test').disabled,false);
});
