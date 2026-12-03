const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm');
const src=require('node:fs').readFileSync(require.resolve('../../static/module-settings.js'),'utf8');
test('P2 labels reflect boolean preferences only',async()=>{
  const el=()=>({children:[],append(...x){this.children.push(...x)},replaceChildren(){this.children=[]},addEventListener(){},get childElementCount(){return this.children.length}});
  const nodes={modulePanel:el(),moduleControls:el(),moduleStatus:el()};
  const ctx={document:{getElementById:k=>nodes[k],createElement:el},apiFetch:async()=>({ok:true,json:async()=>({modules:{zones:false,track:true,training_plan:'true'}})})};
  vm.runInNewContext(src,ctx);await ctx.onAuthReady();
  assert.deepEqual(nodes.moduleControls.children.map(r=>{const [b,title]=r.children[0].children;return [title.trim(),b.checked]}),[['心率与配速区间',false],['活动轨迹',true]]);
});