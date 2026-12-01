'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// 执行总览的实际渲染语句；pytest 在相同四态下验证服务端返回的字段。
const js = fs.readFileSync(path.join(__dirname, '../../static/running.js'), 'utf8');
const render = js.split('\n').find(line => line.includes("const adviceEntry="));
for (const [stop, advice, enabled] of [[0,0,false], [0,1,true], [1,0,false], [1,1,false]]) {
  test(`总览入口：急停=${stop} 建议=${advice}`, () => {
    const entry = {hidden: enabled};
    vm.runInNewContext(render, {d: {training_advice_enabled: enabled}, document: {
      getElementById(id) { assert.equal(id, 'adviceEntry'); return entry; }
    }});
    assert.equal(entry.hidden, !enabled);
  });
}
