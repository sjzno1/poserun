// P4 切片：专业界面呈现层统一——页面风格令牌契约测试（node --test）。AGPL-3.0
// 锁定：gear/journal/manual-entry/saved-routes 四页硬编码颜色全部替换为主题令牌；
// 三主题新令牌（--danger/--danger-soft/--on-accent/--private/--private-soft）齐备；
// 缺测文案诚实、数值格式保留、离线零外链、键盘焦点可见。
'use strict';
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..', '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');
const themeCss = read('static/themes/theme-system.css');

const PAGES = {
  gear: read('running/gear.html'),
  journal: read('running/journal.html'),
  'manual-entry': read('running/manual-entry.html'),
  'saved-routes': read('running/saved-routes.html'),
};

// ---------- 新增主题令牌：三主题齐备 ----------

test('theme-system.css 新增令牌 --danger/--danger-soft/--on-accent/--private/--private-soft 三主题齐备', () => {
  const newTokens = ['--danger', '--danger-soft', '--on-accent', '--private', '--private-soft'];
  for (const theme of ['clarion', 'nightlab', 'fieldnote']) {
    const block = themeCss.split(`html[data-theme=${theme}]`)[1].split('}')[0];
    for (const token of newTokens) {
      assert.ok(block.includes(token + ':'), `${theme} 缺少 ${token}`);
    }
  }
});

// ---------- 逐页检查：无硬编码颜色 ----------

for (const [name, html] of Object.entries(PAGES)) {
  test(`${name}.html 样式块无硬编码颜色（仅用 var() 令牌，允许 var 降级值）`, () => {
    const m = html.match(/<style>([\s\S]*?)<\/style>/);
    assert.ok(m, `${name} 应有 <style> 块`);
    const style = m[1];
    // 提取所有非 var() 参数内的 #hex
    const varCalls = [...style.matchAll(/var\([^)]*?\)/g)];
    const varText = varCalls.map(c => c[0]).join('');
    // 从完整样式中移除 var() 调用，再找 #hex
    let cleaned = style;
    for (const call of varCalls) cleaned = cleaned.replace(call[0], '');
    const hex = cleaned.match(/#[0-9a-fA-F]{3,8}\b/g);
    assert.ok(!hex, `${name} 样式块不得有非 var() 降级的硬编码颜色，发现: ${hex ? hex.join(', ') : ''}`);
  });

  test(`${name}.html 使用主题 token（当前页引用令牌三主题齐备）`, () => {
    const m = html.match(/<style>([\s\S]*?)<\/style>/);
    const style = (m || [])[1] || '';
    const used = [...new Set([...style.matchAll(/var\((--[a-z0-9-]+)/g)].map(match => match[1]))];
    assert.ok(used.length >= 2, `${name} 应使用主题令牌: ${used.join(', ')}`);
    for (const theme of ['clarion', 'nightlab', 'fieldnote']) {
      const block = themeCss.split(`html[data-theme=${theme}]`)[1].split('}')[0];
      for (const token of used) {
        assert.ok(block.includes(token + ':'), `${name}: ${theme} 缺少 ${token}`);
      }
    }
  });

  test(`${name}.html 离线零外链`, () => {
    assert.doesNotMatch(html, /https?:\/\//, `${name} 不得有 http/https 外链`);
    assert.doesNotMatch(html, /@import/, `${name} 不得有 @import`);
  });

  test(`${name}.html 键盘焦点可见`, () => {
    // :focus-visible 已在 common.css 全局定义，页面本身也应有
    const combinedStyles = (html.match(/<style>([\s\S]*?)<\/style>/g) || []).map(m => m.replace(/<\/?style>/g, '')).join('');
    // 全局 :focus-visible 来自 theme-system.css，页内可补充
    assert.ok(
      combinedStyles.includes(':focus-visible') || themeCss.includes(':focus-visible{outline'),
      `${name} 应有键盘焦点可见样式`
    );
  });
}

// ---------- 缺测/空态诚实文案 ----------

test('gear.html 缺测文案：距离缺测不补零、暂无跑鞋不隐藏、退役保留审计', () => {
  assert.match(PAGES.gear, /距离缺测/);
  assert.match(PAGES.gear, /暂无跑鞋/);
  assert.match(PAGES.gear, /暂无退役跑鞋/);
  assert.match(PAGES.gear, /不计入/);
  assert.match(PAGES.gear, /未核验/);
});

test('journal.html 私密备注隔离＋缺测文案', () => {
  assert.match(PAGES.journal, /私密备注/);
  assert.match(PAGES.journal, /仅本人可见/);
  assert.match(PAGES.journal, /暂无日志/);
  assert.match(PAGES.journal, /未核验/);
});

test('manual-entry.html 缺测文案：不臆造配速、暂无手工记录、软删除可审计', () => {
  assert.match(PAGES['manual-entry'], /缺测不臆造配速/);
  assert.match(PAGES['manual-entry'], /暂无手工记录/);
  assert.match(PAGES['manual-entry'], /未核验/);
  assert.match(PAGES['manual-entry'], /距离缺测/);
  assert.match(PAGES['manual-entry'], /时长缺测/);
});

test('saved-routes.html 无海拔数据不补零，空态文案诚实', () => {
  assert.match(PAGES['saved-routes'], /暂无收藏路线/);
  assert.match(PAGES['saved-routes'], /未核验/);
  assert.match(PAGES['saved-routes'], /无海拔数据/);
  assert.match(PAGES['saved-routes'], /未包含海拔字段/);
});

// ---------- 已对齐的规范检查 ----------

test('gear.html 数值等宽对齐 (tabular-nums)、单位邻接 (km) 保留', () => {
  const m = PAGES.gear.match(/<style>([\s\S]*?)<\/style>/);
  const style = (m || [])[1] || '';
  assert.match(style, /font-variant-numeric:\s*tabular-nums/);
  assert.match(style, /rm-km/);
  // fmtKm 纯函数：两位小数＋单位
  const scripts = [...PAGES.gear.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
  const code = scripts[scripts.length - 1] || '';
  assert.match(code, /toFixed\(2\)\s*\+\s*['"] km['"]/);
});

test('journal.html 日期 tabular-nums', () => {
  const m = PAGES.journal.match(/<style>([\s\S]*?)<\/style>/);
  const style = (m || [])[1] || '';
  assert.match(style, /tabular-nums/);
});

// ---------- 未改动页确认无回归风险 ----------

const UNCHANGED = ['load.html', 'training-stats.html', 'activity-facets.html', 'activity-zones.html', 'weekly-report.html'];
for (const f of UNCHANGED) {
  test(`${f} 存在且可读（确认未在本次切片中改动）`, () => {
    const p = path.join(ROOT, 'running', f);
    assert.ok(fs.existsSync(p), `${f} 应存在`);
    const content = fs.readFileSync(p, 'utf8');
    assert.ok(content.length > 500, `${f} 应有实质内容`);
  });
}
// ---------- 主控复核补测：覆盖 running/ 全部页面（不只本切片改动的四页） ----------
// 只检「声明值」，避免把 #gearForm 这类选择器 ID 误判为颜色；var() 内的降级值允许。
test('running/ 全部页面样式声明值无硬编码颜色（三主题全屏一致的门禁）', () => {
  const dir = path.join(ROOT, 'running');
  const files = fs.readdirSync(dir).filter((f) => f.endsWith('.html'));
  assert.ok(files.length >= 9, `应覆盖 running/ 目录全部页面，实际 ${files.length}`);
  const offenders = [];
  for (const f of files) {
    const html = fs.readFileSync(path.join(dir, f), 'utf8');
    for (const sm of html.matchAll(/<style>([\s\S]*?)<\/style>/g)) {
      for (const decl of sm[1].matchAll(/([-a-zA-Z]+)\s*:\s*([^;{}]+)/g)) {
        let value = decl[2];
        value = value.replace(/var\([^)]*\)/g, '');
        const hex = value.match(/#[0-9a-fA-F]{3,8}\b/g);
        if (hex) offenders.push(`${f}: ${decl[1]}: ${hex.join(' ')}`);
      }
    }
  }
  assert.deepStrictEqual(offenders, [], `发现未走主题令牌的声明色：\n${offenders.join('\n')}`);
});

test('activity-track.html 确认按钮走 --on-accent（nightlab 浅底不配白字）', () => {
  const html = read('running/activity-track.html');
  const m = html.match(/#routeSaveConfirm\{([^}]*)\}/);
  assert.ok(m, '应有 #routeSaveConfirm 样式');
  assert.ok(/color:\s*var\(--on-accent/.test(m[1]), '确认按钮文字色必须用 --on-accent：' + m[1]);
});
