const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/js/inference.js', 'utf8');
const defaults = {mode:'local', profile:'omlx', base_url:'http://localhost:8000/v1', extraction_model:'', coding_model:'', review_model:'', local_concurrency:1, authentication:'none'};
async function page({saved=null, capabilities={openai_key_available:false,local_key_available:false,local_base_url:null}, storageThrows=false, models=[], catalogResponse=null}={}) {
  const nodes = new Map();
  function element() { return {value:'', hidden:false, disabled:false, textContent:'', children:[], listeners:{}, addEventListener(name, handler){this.listeners[name]=handler;}, append(node){this.children.push(node);}, replaceChildren(){this.children=[];}}; }
  const get=id=>{if(!nodes.has(id)) nodes.set(id,element()); return nodes.get(id);};
  const storage = new Map(saved ? [['workflow.inference.v1',saved]] : []);
  const requests=[];
  const window={};
  const context={window, URL, Map, setTimeout:()=>0, clearTimeout:()=>{}, document:{getElementById:get,querySelectorAll:()=>[],createElement:element},localStorage:{getItem:k=>{if(storageThrows)throw Error();return storage.get(k)||null;},setItem:(k,v)=>{if(storageThrows)throw Error();storage.set(k,v);}},fetch:async (url, options)=>{requests.push({url,options}); return {ok:true,json:async()=>url.endsWith('capabilities')?capabilities:url.endsWith('local-models')?(catalogResponse || {success:true,models}):{success:true,stages:[{stage:'extraction',success:true,message:'Verificado'}]}};}};
  vm.runInNewContext(source, context);
  await window.inferenceUI.initialize();
  async function change(id,value) {const node=get('inference-'+id);node.value=value;await node.listeners.input();}
  return {ui:window.inferenceUI,get:id=>get('inference-'+id),change,storage,requests};
}
test('OpenAI requires a key and persists only preferences', async()=>{
  const p=await page();
  await p.change('mode','openai');
  assert.equal(p.ui.ready(),false);
  for (const stage of ['extraction','coding','review']) await p.change(stage,'chosen-model');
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
test('Local requires a key directly and scopes it to the server URL', async()=>{
  const p=await page({saved:JSON.stringify({version:2,preferences:defaults})});
  assert.equal(p.get('access').hidden,false);
  assert.equal(p.get('key-field').hidden,false);
  assert.equal(p.requests.some(request=>request.url.endsWith('local-models')),false);
  assert.match(p.get('models-status').textContent,/Ingresa la API key/);
  for (const stage of ['extraction','coding','review']) await p.change(stage,'local-model');
  assert.equal(p.ui.ready(),false);
  await p.change('key','local-secret');
  assert.equal(p.ui.ready(),true);
  assert.equal(p.ui.payload().inference.authentication,'api_key');
  await p.get('models-refresh').listeners.click();
  const catalog=p.requests.find(request=>request.url.endsWith('local-models'));
  assert.equal(JSON.parse(catalog.options.body).api_key,'local-secret');
  assert(!JSON.stringify([...p.storage]).includes('local-secret'));
  await p.change('mode','openai');
  assert.equal(p.ui.ready(),false);
  await p.change('key','cloud-secret');
  await p.change('mode','local');
  assert.equal(p.ui.payload().api_key,'local-secret');
  await p.change('url','http://other:8080/v1');
  assert.equal(p.ui.ready(),false);
  assert.equal(p.get('key').value,'');
  await p.change('mode','openai');
  assert.equal(p.ui.payload().api_key,'cloud-secret');
});
test('managed keys hidden and never sent from the page',async()=>{
  const p=await page({capabilities:{openai_key_available:true,local_key_available:true,local_base_url:'http://managed:8080/v1'}});
  assert.equal(p.get('key-field').hidden,true);
  assert.equal(p.get('managed').hidden,false);
  assert.equal(p.ui.payload().api_key,undefined);
  await p.change('mode','local');
  assert.equal(p.get('url').value,'http://managed:8080/v1');
  assert.equal(p.get('access').hidden,false);
  await p.change('url','http://other:8080/v1');
  assert.equal(p.get('managed').hidden,true);
  assert.equal(p.get('access').hidden,false);
});
test('invalid storage, versions, credentials in URL and unavailable storage recover',async()=>{
  for(const saved of ['invalid','null','{"version":3}', JSON.stringify({version:2,preferences:{...defaults,base_url:'https://key:secret@host/v1'}}),JSON.stringify({version:2,preferences:{...defaults,local_concurrency:0}})]) {
    const p=await page({saved});
    assert.equal(p.get('mode').value,'local');
    assert.equal(p.get('extraction').value,'');
    assert.equal(p.get('concurrency').value,1);
  }
  const p=await page({storageThrows:true});
  await p.change('mode','local');
  assert.equal(p.ui.ready(),false);
});
test('local model catalog populates all stages and refresh preserves selection', async()=>{
  const p = await page({models:['qwen-local', 'llama-local']});
  assert.equal(p.get('extraction').value, '');
  assert.equal(p.ui.ready(), false);
  await p.change('key','local-secret');
  await p.get('models-refresh').listeners.click();
  assert.equal(p.get('coding-local').children.length, 3);
  assert.equal(p.get('extraction').hidden, true);
  p.get('coding-local').value = 'llama-local';
  p.get('coding-local').listeners.input();
  await p.get('models-refresh').listeners.click();
  assert.equal(p.ui.payload().inference.coding_model, 'llama-local');
  await p.change('mode','openai');
  assert.equal(p.get('extraction').hidden, false);
  assert.equal(p.get('extraction-local').hidden, true);
});

test('empty or unavailable catalog keeps saved models and explains recovery', async()=>{
  const preferences = {...defaults, extraction_model:'saved-local', coding_model:'saved-local', review_model:'saved-local'};
  for (const catalogResponse of [{success:true,models:[]}, {success:false,message:'Revisa el servidor',models:[]}]) {
    const p = await page({saved:JSON.stringify({version:2,preferences}), catalogResponse});
    await p.change('key','local-secret');
    await p.get('models-refresh').listeners.click();
    assert.equal(p.ui.payload().inference.extraction_model, 'saved-local');
    assert.equal(p.get('extraction-local').children[1].textContent, 'saved-local (sin confirmar)');
    assert.equal(p.get('models-refresh').disabled, false);
    assert(p.get('models-status').textContent.length > 0);
  }
});

test('OpenAI also starts with empty model fields', async()=>{
  const p=await page({capabilities:{openai_key_available:true}});
  await p.change('mode','openai');
  for (const stage of ['extraction','coding','review']) assert.equal(p.get(stage).value,'');
  assert.equal(p.ui.ready(),false);
});

test('old automatically filled preferences migrate to empty models',async()=>{
  const p=await page({saved:JSON.stringify({version:1,preferences:{...defaults,extraction_model:'gpt-5-mini',coding_model:'gpt-5',review_model:'gpt-5'}}),models:['qwen']});
  for (const stage of ['extraction','coding','review']) assert.equal(p.get(stage).value,'');
  assert.equal(p.ui.ready(),false);
});
