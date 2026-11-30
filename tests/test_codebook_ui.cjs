const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const code = fs.readFileSync('app/static/js/codebook.js', 'utf8');
async function page() {
  const nodes = new Map();
  const node = () => ({disabled:false,hidden:false,textContent:'',value:'',children:[],listeners:{},files:[],setAttribute(){},addEventListener(k,fn){this.listeners[k]=fn;},append(n){this.children.push(n);},replaceChildren(){this.children=[];}});
  const get=id=>{if(!nodes.has(id))nodes.set(id,node());return nodes.get(id);};
  const radios = [Object.assign(node(),{value:'default'}),Object.assign(node(),{value:'custom'})];
  let domReady, nextResponse;
  const book = {name:'largo.csv',codes:1,macrocategories:1,catalog:[{codigo:'<script>texto</script>',definicion:'Texto largo'.repeat(50),macrocategoria:'Área'}]};
  let state = {success:true,mode:'default',ready:true,custom:null,default:{...book,name:'Predeterminado'}};
  const context = {window:{projectId:'a'},document:{getElementById:get,querySelectorAll:()=>radios,createElement:node,addEventListener:(name,fn)=>{domReady=fn;}},checkCanCode(){},FormData:class{append(){}},fetch:async(url,options)=>{
    if(nextResponse){const result=nextResponse;nextResponse=null;return result;}
    if(options?.method==='PATCH'){state={...state,mode:JSON.parse(options.body).mode};state.ready=state.mode==='default'||!!state.custom;}
    if(options?.method==='POST')state={...state,mode:'custom',custom:book,ready:true};
    return {ok:true,json:async()=>state};
  }};
  vm.runInNewContext(code,context);domReady();
  return {ui:context.window.codebookUI,get:id=>get('codebook-'+id),radios,fail(value){nextResponse=value;}};
}
test('default, missing custom, valid replacement, mode reuse and literal preview',async()=>{
  const p=await page();assert.equal(p.ui.ready(),false);
  await p.ui.load();assert.equal(p.ui.ready(),true);assert.equal(p.get('upload').hidden,true);
  await p.radios[1].listeners.change();assert.equal(p.ui.ready(),false);assert.match(p.get('message').textContent,/Carga un libro/);
  p.get('file').files=[{name:'test.csv'}];await p.get('file').listeners.change();
  // Handler starts the async request; wait for its fetch/json continuations.
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(p.ui.ready(),true);assert.match(p.get('summary').textContent,/1 códigos/);
  assert.equal(p.get('rows').children[0].children[0].textContent,'<script>texto</script>');
  await p.radios[0].listeners.change();assert.equal(p.get('upload').hidden,true);
  await p.radios[1].listeners.change();assert.equal(p.ui.ready(),true);
  p.fail({ok:false,json:async()=>({message:'No se reemplazó el libro activo',errors:[{row:3,column:'codigo',message:'Duplicado'}]})});
  p.get('file').files=[{name:'bad.csv'}];await p.get('file').listeners.change();await new Promise(resolve=>setImmediate(resolve));
  assert.equal(p.ui.ready(),true);assert.match(p.get('message').textContent,/No se reemplazó.*Fila 3, codigo/);
  p.ui.lock(true);assert.equal(p.get('controls').disabled,true);
  p.ui.lock(false);assert.equal(p.get('controls').disabled,false);
});
test('failed state loading blocks execution and allows retry',async()=>{
  const p=await page();p.fail({ok:false,json:async()=>({detail:'Sin conexión'})});
  await p.ui.load();assert.equal(p.ui.ready(),false);assert.equal(p.get('retry').hidden,false);
  await p.get('retry').listeners.click();assert.equal(p.ui.ready(),true);
});
