const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const src = fs.readFileSync(require.resolve('../../static/module-settings.js'), 'utf8');

function element() {
  return {children: [], append(...items) {this.children.push(...items);},
    replaceChildren() {this.children = [];}, get childElementCount() {return this.children.length;},
    addEventListener(name, fn) {this[name] = fn;}};
}
test('only admin-allowed switches render; failed save restores persisted checkbox', async () => {
  const nodes = {modulePanel: element(), moduleControls: element(), moduleStatus: element()};
  const ctx = {document: {getElementById: id => nodes[id], createElement: element},
    apiFetch: async () => ({ok:true, json:async () => ({modules:{export:true}})})};
  vm.runInNewContext(src, ctx);
  await ctx.onAuthReady();
  assert.equal(nodes.moduleControls.childElementCount, 1);
  const [box, label] = nodes.moduleControls.children[0].children[0].children;
  assert.match(label, /数据导出/);
  ctx.apiFetch = async () => ({ok:false});
  box.checked = false;
  await box.change();
  assert.equal(box.checked, true);
  assert.equal(box.disabled, false);
  assert.match(nodes.moduleStatus.textContent, /重试/);
  ctx.apiFetch = async () => ({ok:true, json:async () => ({modules:{}})});
  await ctx.onAuthReady();
  assert.equal(nodes.modulePanel.hidden, true);
});
test('all four module switches render when admin allows them', async () => {
  const nodes = {modulePanel: element(), moduleControls: element(), moduleStatus: element()};
  const ctx = {document: {getElementById: id => nodes[id], createElement: element},
    apiFetch: async () => ({ok:true, json:async () =>
      ({modules:{share_card:true, export:true, nutrition:true, video_library:true}})})};
  vm.runInNewContext(src, ctx);
  await ctx.onAuthReady();
  assert.equal(nodes.moduleControls.childElementCount, 4);
  assert.equal(nodes.modulePanel.hidden, false);
  const labels = nodes.moduleControls.children.map(r => r.children[0].children[1]);
  assert.match(labels[0], /活动分享卡/);
  assert.match(labels[1], /数据导出/);
  assert.match(labels[2], /补给与饮水卡/);
  assert.match(labels[3], /视频库/);
});
test('env-off module absent from API response renders no switch', async () => {
  const nodes = {modulePanel: element(), moduleControls: element(), moduleStatus: element()};
  const ctx = {document: {getElementById: id => nodes[id], createElement: element},
    apiFetch: async () => ({ok:true, json:async () =>
      ({modules:{share_card:true, export:true}})})};
  vm.runInNewContext(src, ctx);
  await ctx.onAuthReady();
  assert.equal(nodes.moduleControls.childElementCount, 2);
});
