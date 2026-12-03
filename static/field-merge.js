// poseRun 字段级并发合并前端引擎（C.1 journal → C.2 gear → C.3 activities 同模式泛化，单一实现源）。AGPL-3.0
// 背景：journal.html 内联的 mergeJournalFields/submitWithFieldMerge 逻辑与表无关，只差
// 「可合并字段集合」与「字段中文名映射」。本片抽出为公共引擎，gear.html 直接复用，
// 禁止平行复制。UMD 形态：浏览器挂 globalThis.PosFieldMerge；node --test 的 vm 上下文里
// 同时挂 module.exports，供页面内联脚本与测试载入。纯函数、无 DOM、无网络。
// C.3 activities 接入：引擎本体一行规则未改（只把行级时间戳口径多退一级到 imported_at），
// 页面侧自备「存储单位 ↔ API 单位（km/分钟）」适配层——合并永远工作在服务器字段名与
// 存储单位上（409 载荷的 fields 键就是这套），发送前换算回 API 单位。
//
// 合并硬口径（与后端 409 载荷契约一一对应，r18 验收语义零改动）：
// - 本端未改的字段取服务器值；只有一端改过的保留该端；
// - 两端都改同一字段 → 按编辑时间取较新者，平手取服务器（不静默覆盖已落库值），计入 both 明示；
// - 服务器有墓碑（deleted_at）→ 绝不自动复活：serverDeleted=true，交人工；
// - 自动重试恰好 1 次，重试载荷必须是「合并后的值」＋服务器 revision（r18 e2e 抓到的缺陷回归 pin）。
(function (global, factory) {
  'use strict';
  var api = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (global) global.PosFieldMerge = api;
})(typeof globalThis !== 'undefined' ? globalThis : null, function () {
  'use strict';
  var AUTO_RETRIES = 1;   // 硬口径：自动重试仅一次，再冲突转人工

  function maxStamp(fields, stamps) {
    var best = '';
    for (var i = 0; i < fields.length; i++) {
      var value = stamps && stamps[fields[i]];
      if (typeof value === 'string' && value > best) best = value;
    }
    return best;
  }

  function loadStamp(row) {
    // 载入基线的时间戳口径：行级 updated_at（其次 created_at，再其次 imported_at）。
    // 字段级时间戳只增不减，因此「字段时间戳 > 载入时行时间戳」即该字段在本次载入之后被别处写过。
    // gear 行没有 updated_at 列 → 自然退化为其 created_at；activities 行既无 updated_at 也无
    // created_at，只有 imported_at（入库时刻），口径一致地再退一级（journal 两列都有，取值不变）。
    return (row && (row.updated_at || row.created_at || row.imported_at)) || '';
  }

  function mergeFields(fields, base, local, server) {
    // base   本端载入时的快照 {fields, revision, stamp}
    // local  本端当前状态 {fields, editedAt}（editedAt: 本端各字段最后一次编辑时间）
    // server 409 载荷 {fields, field_updated_at, revision, deleted_at, stamp_source}
    var empty = {merged: null, kept: [], took: [], both: [], serverDeleted: true, base_revision: null};
    if (!server || !server.fields) return empty;
    if (server.deleted_at) return empty;
    var baseFields = (base && base.fields) || {};
    var baseStamp = (base && base.stamp) || '';
    var localFields = (local && local.fields) || {};
    var editedAt = (local && local.editedAt) || {};
    var serverStamps = server.field_updated_at || {};
    var merged = {}, kept = [], took = [], both = [];
    for (var i = 0; i < fields.length; i++) {
      var field = fields[i];
      var was = baseFields[field];
      var mine = localFields[field];
      var theirs = server.fields[field];
      var mineChanged = mine !== was;
      // 服务器侧「真的变了」＝时间戳晚于载入基线 且 值与载入时不同
      // （时间戳用 > 严格比较：同毫秒/历史行近似值时不误判为已改，避免误丢本端编辑）
      var theirsChanged = serverStamps[field] > baseStamp && theirs !== was;
      if (!mineChanged) {
        merged[field] = theirs;
        if (theirs !== mine) took.push(field);
      } else if (!theirsChanged) {
        merged[field] = mine;
        kept.push(field);
      } else {
        // 两端都改过同一字段：按编辑时间裁定，并一律计入 both 供界面明示（不静默判定）
        both.push(field);
        if (editedAt[field] > serverStamps[field]) {
          merged[field] = mine;
          kept.push(field);
        } else {
          merged[field] = theirs;
          took.push(field);   // 平手取服务器：不静默覆盖已落库值
        }
      }
    }
    return {merged: merged, kept: kept, took: took, both: both,
            serverDeleted: false, base_revision: server.revision};
  }

  function submitWithMerge(fields, send, base, local, maxRetries) {
    // send(payload) → Promise<{ok, status, conflict?}>；payload 含全字段值 + base_revision。
    // 只在 409 且带 conflict 时合并重试，最多 maxRetries（默认 AUTO_RETRIES）次；再冲突/被删 → needsHuman。
    var limit = typeof maxRetries === 'number' ? maxRetries : AUTO_RETRIES;
    var retries = 0;
    var lastMerge = null;   // 合并发生在重试之前；成功响应本身不带 merge，这里带出去给界面明示
    function attempt(currentBase, currentLocal) {
      var payload = {};
      for (var i = 0; i < fields.length; i++) payload[fields[i]] = currentLocal.fields[fields[i]];
      if (currentBase && currentBase.revision !== null && currentBase.revision !== undefined) {
        payload.base_revision = currentBase.revision;
      }
      return send(payload).then(function (result) {
        result = result || {};
        result.retried = retries;
        if (result.ok) { if (!result.merge) result.merge = lastMerge; return result; }
        if (result.status !== 409 || !result.conflict) { result.merge = null; return result; }
        var merge = mergeFields(fields, currentBase, currentLocal, result.conflict);
        result.merge = merge;
        lastMerge = merge;
        if (merge.serverDeleted) { result.needsHuman = 'deleted'; return result; }
        if (retries >= limit) { result.needsHuman = 'conflict'; return result; }
        retries++;
        // 重试必须发「合并后的值」，且基线换成服务器当前 revision——发回原 local 等于把
        // 服务器较新的字段又覆盖回旧值（r18 e2e 双标签页用例正是抓到了这一点）
        return attempt({fields: result.conflict.fields, revision: result.conflict.revision,
                        stamp: maxStamp(fields, result.conflict.field_updated_at)},
                       {fields: merge.merged, editedAt: currentLocal.editedAt});
      });
    }
    return attempt(base, local);
  }

  function syncBannerText(online, pending) {
    if (!online) return '离线：本地编辑保留在表单中，不会静默丢弃，也不会上传覆盖服务器版本。恢复网络后请重新保存。';
    if (pending) return '未同步：上一次保存未落库。编辑仍保留在表单中，请重试保存或先核对服务器版本。';
    return '';
  }

  function mergeReportText(merge, names) {
    if (!merge || merge.serverDeleted) return '';
    names = names || {};
    var label = function (list) { return list.map(function (f) { return names[f] || f; }).join('、'); };
    var both = merge.both || [];
    var soloKept = (merge.kept || []).filter(function (f) { return both.indexOf(f) < 0; });
    var soloTook = (merge.took || []).filter(function (f) { return both.indexOf(f) < 0; });
    var parts = [];
    if (soloKept.length) parts.push('保留本机编辑：' + label(soloKept));
    if (both.length) parts.push('两端都改过、采用较新编辑者：' + label(both));
    if (soloTook.length) parts.push('采用服务器较新版本：' + label(soloTook));
    return parts.join(' · ');
  }

  return {AUTO_RETRIES: AUTO_RETRIES, maxStamp: maxStamp, loadStamp: loadStamp,
          mergeFields: mergeFields, submitWithMerge: submitWithMerge,
          syncBannerText: syncBannerText, mergeReportText: mergeReportText};
});
