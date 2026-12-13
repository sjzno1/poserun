/* No credential persistence. All data inserted as text, never server-supplied HTML. */
const rmText = (id,value) => {const el=document.getElementById(id);if(el) el.textContent=value;};
/* r31：未启用模块不再发必然 404 的可选端点请求（消 console 404 噪声）。
   权威来源＝/api/running/dashboard 响应既有能力键（load_enabled/training_advice_enabled/
   video_library_enabled/nutrition_enabled，与总览入口显隐同一事实源；健康分片无既有键，
   按 GARMIN_HEALTH_SHARDS_ENABLED 旗标语义在 dashboard 补 additive 键 health_shards_enabled，
   仅旗标开才追加＝关态响应逐字节不变）。键缺失/取值异常＝保守回退＝照发（行为同基线）。
   关态唯一差异＝少发必然 404 的请求；响应体/响应头/渲染结构零变化。 */
let rmModuleState={};
function rmModuleOn(key){const v=rmModuleState[key];return v===true;}
function rmSetModules(d){if(d&&typeof d==='object'){rmModuleState=d;}}
async function rmAPI(path, options) {
  const token=authToken;
  const response=await apiFetch('/api/running'+path,{...options,cache:'no-store'});
  const data=await response.json();
  if (rmRetired || token !== authToken || token !== localStorage.getItem('poserun_token')) throw Error('会话已切换');
  if(!response.ok) throw Error(data.error || '请求失败');
  return data;
}
const rmSportLabels = new Map([
  ['treadmill', '跑步机跑'], ['street', '街道路跑'], ['trail', '越野跑'],
  ['track', '田径场跑'], ['indoor_running', '室内跑'],
]);
function rmSport(a) {
  const label = a.sport === 'running' ? rmSportLabels.get(a.subtype) : undefined;
  return label ? `${a.sport}（${label}）` : a.sport;
}
function rmActivityMetrics(a){
  const s=Math.round(a.duration_s);
  const duration=a.duration_s==null?'未知':`${Math.floor(s/3600)}:${String(Math.floor(s/60)%60).padStart(2,'0')}:${String(s%60).padStart(2,'0')}`;
  return {distance:a.distance_m==null?'未知':rmFmtKm(a.distance_m/1000),duration,
    pace:a.distance_m>0&&a.duration_s>0?rmLapPaceText(a):'未知'};
}
function rmActivityList(id, rows, trackEnabled, facetEnabled, zonesEnabled) {
  const list=document.getElementById(id); if(!list)return; list.replaceChildren();
  if(!rows.length){list.textContent='暂无活动；请导入 FIT 或连接佳明。';return;}
  rows.forEach(a=>{
    const li=document.createElement('li'), link=document.createElement('a');
    link.href='/activities.html#'+a.id;
    const m=rmActivityMetrics(a);
    link.textContent=`${rmLocalTime(a.start_time)} · ${rmSport(a)} · ${m.distance==='未知'?'距离未知':m.distance} · 时长 ${m.duration} · 均配 ${m.pace} · 来源 ${rmSource(a.source)}${rmCrcTolerantSuffix(a)}`;
    li.append(link);
    // ②地图维度：轨迹入口按 has_track 逐活动渲染（旗标关时 API 不返回该字段→undefined→不渲染，零 DOM 变化）。
    if(trackEnabled&&a.has_track){const t=document.createElement('a');t.className='rm-track-link';t.href='/activity-track?id='+a.id;t.textContent='轨迹';li.append(document.createTextNode(' · '),t);}
    if(facetEnabled){const f=document.createElement('a');f.className='rm-facet-link';f.href='/activity-facets?id='+a.id;f.textContent='分面图';li.append(document.createTextNode(' · '),f);}
    if(zonesEnabled){const z=document.createElement('a');z.className='rm-zones-link';z.href='/activity-zones?id='+a.id;z.textContent='区间';li.append(document.createTextNode(' · '),z);}
    list.append(li);
  });
}
async function rmDetail(){
  if(!/^#[0-9]+$/.test(location.hash))return;
  const d=await rmAPI('/activities/'+location.hash.slice(1));
  const a=d.activity;
  const fields=document.getElementById('activityFields'); if(!fields)return;
  fields.replaceChildren();
  const m=rmActivityMetrics(a);
  for(const [label,value,raw] of [['开始时间',rmLocalTime(a.start_time),a.start_time&&'UTC '+a.start_time],['运动',rmSport(a)],
    ['距离',m.distance,a.distance_m!=null&&a.distance_m+' m'],['时长',m.duration,a.duration_s!=null&&a.duration_s+' s'],
    ['均配',m.pace],['平均心率（bpm）',a.avg_hr],['来源',rmSource(a.source)],['文件 SHA-256',a.file_sha256],
    // r40：仅容错标记行出现该字段（notes 恰为系统常量；正常行 notes≠常量 → 零节点，与基线一致）。
    ...(a.notes===RM_CRC_TOLERANT_NOTE?[['数据完整性',RM_CRC_TOLERANT_NOTE]]:[])]){
    const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=label;dd.textContent=value??'未知';dd.style.overflowWrap='anywhere';fields.append(dt,dd);
    if(raw){const sub=document.createElement('small');sub.className='rm-evidence d-block';sub.textContent=raw;dd.append(sub);}
  }
  rmRenderLaps(d);
  document.getElementById('activityDetail').hidden=false;
  rmWireShareCard(a);
}
// r22 逐圈表：仅在详情 API 开态广告 laps_enabled 时渲染（关态响应无该键 → 一个节点都不建，
// 页面 DOM 与基线逐字相同）。圈值一律取库里的设备记录原样：缺测显示「—」，绝不插算/反推；
// 配速＝duration_s/(distance_m/1000) 现算，距离或缺时长即「—」。全 textContent，无 innerHTML。
const RM_LAP_COLUMNS=[['圈序号',''],['开始时间',''],['距离（m）','num'],['时长（s）','num'],['配速','num'],['平均心率（bpm）','num']];
function rmLapText(value){return value==null?'—':String(value);}
function rmLapPaceText(lap){
  if(!lap||lap.distance_m==null||lap.duration_s==null||!(lap.distance_m>0))return '—';
  return rmFmtPace(lap.duration_s/(lap.distance_m/1000));
}
// r27 逐圈「无位移圈」治理：LAP_HYGIENE_ENABLED 门控，默认关＝零 DOM 变化。
// 开态：连续 stationary 圈折成一行 <details>（全 textContent，禁止 HTML 字符串插入）；
// short 圈保留原行，配速单元格追加「可疑」；caption 追加折叠计数（取 API 的 lap_hygiene）。
function rmLapHygieneClass(lap, th){
  if(!th)return null;
  var d=lap.distance_m;
  if(d==null||d<th.stationary_max_m)return 'stationary';
  if(d<th.short_max_m)return 'short';
  return 'normal';
}
function rmLapPaceTextHygiene(lap, th){
  var base=rmLapPaceText(lap);
  if(base==='—')return '—';
  var cls=rmLapHygieneClass(lap, th);
  return cls==='short'?base+'（可疑）':base;
}
function rmLapsPanelDom(laps, lapHygiene){
  var rows=Array.isArray(laps)?laps:[];
  var section=document.createElement('section');section.id='activityLaps';section.className='rm-laps';
  var title=document.createElement('h3');title.textContent='逐圈（Lap）';section.append(title);
  if(!rows.length){
    var note=document.createElement('p');note.className='rm-note';note.id='activityLapsEmpty';
    note.textContent='暂无逐圈记录：该文件未包含 Lap 消息，或活动在开关开启前导入——重新导入后即可看到圈表。';
    section.append(note);return section;
  }
  var th=lapHygiene?lapHygiene.thresholds:null;
  var table=document.createElement('table');table.className='rm-laps-table';
  var caption=document.createElement('caption');
  var capText=rows.length+' 圈 · 设备 Lap 记录原样 · 未核验 · 不评分';
  if(lapHygiene&&lapHygiene.counts&&lapHygiene.counts.stationary>0){
    capText+=' · 折叠 '+lapHygiene.counts.stationary+' 段无位移';
  }
  caption.textContent=capText;table.append(caption);
  var head=document.createElement('thead');var hrow=document.createElement('tr');
  for(var ci=0;ci<RM_LAP_COLUMNS.length;ci++){
    var c=RM_LAP_COLUMNS[ci];
    var th2=document.createElement('th');th2.textContent=c[0];if(c[1])th2.className=c[1];hrow.append(th2);
  }
  head.append(hrow);table.append(head);
  var body=document.createElement('tbody');
  // r27：开态时把连续 stationary 圈折成一行 <details>
  var i=0;
  while(i<rows.length){
    var lap=rows[i];
    var cls=th?rmLapHygieneClass(lap,th):null;
    if(cls==='stationary'){
      // 收集连续 stationary 段
      var runStart=i;
      while(i<rows.length){
        var c2=rmLapHygieneClass(rows[i],th);
        if(c2!=='stationary')break;
        i++;
      }
      var runEnd=i; // exclusive
      var runCount=runEnd-runStart;
      var runDur=0;
      for(var j=runStart;j<runEnd;j++){
        if(rows[j].duration_s!=null)runDur+=rows[j].duration_s;
      }
      var min=Math.floor(runDur/60);
      var sec=Math.round(runDur%60);
      var det=document.createElement('details');
      det.className='rm-lap-fold';
      var sum=document.createElement('summary');
      sum.textContent=runCount+' 段无位移 · 合计 '+min+' 分 '+sec+' 秒 · 设备 Lap 记录原样 · 未核验';
      det.append(sum);
      // 展开后显示原行
      var innerTable=document.createElement('table');innerTable.className='rm-laps-table rm-lap-fold-inner';
      var innerBody=document.createElement('tbody');
      for(var k=runStart;k<runEnd;k++){
        var ol=rows[k];
        var otr=document.createElement('tr');
        for(var cellIdx=0;cellIdx<6;cellIdx++){
          var cellVal;
          if(cellIdx===0)cellVal=String(ol.lap_index);
          else if(cellIdx===1)cellVal=ol.start_time?rmLocalTime(ol.start_time):'—';
          else if(cellIdx===2)cellVal=rmLapText(ol.distance_m);
          else if(cellIdx===3)cellVal=rmLapText(ol.duration_s);
          else if(cellIdx===4)cellVal=rmLapPaceText(ol);
          else cellVal=rmLapText(ol.avg_hr);
          var otd=document.createElement('td');otd.textContent=cellVal;otr.append(otd);
        }
        innerBody.append(otr);
      }
      innerTable.append(innerBody);det.append(innerTable);
      body.append(det);
    } else {
      // normal 或 short：保留原行
      var tr=document.createElement('tr');
      if(cls==='short')tr.className='rm-lap-short';
      for(var cellIdx2=0;cellIdx2<6;cellIdx2++){
        var cellVal2;
        if(cellIdx2===0)cellVal2=String(lap.lap_index);
        else if(cellIdx2===1)cellVal2=lap.start_time?rmLocalTime(lap.start_time):'—';
        else if(cellIdx2===2)cellVal2=rmLapText(lap.distance_m);
        else if(cellIdx2===3)cellVal2=rmLapText(lap.duration_s);
        else if(cellIdx2===4)cellVal2=th?rmLapPaceTextHygiene(lap,th):rmLapPaceText(lap);
        else cellVal2=rmLapText(lap.avg_hr);
        var td=document.createElement('td');td.textContent=cellVal2;tr.append(td);
      }
      body.append(tr);
      i++;
    }
  }
  table.append(body);section.append(table);
  var note2=document.createElement('p');note2.className='rm-note';
  note2.textContent='缺失单元格显示「—」＝该圈源文件无此字段（不按轨迹反推、不插算）；配速＝时长÷距离现算。';
  section.append(note2);
  return section;
}
function rmRenderLaps(detail){
  const host=document.getElementById('activityDetail');if(!host)return null;
  const stale=document.getElementById('activityLaps');if(stale)stale.remove();
  if(!detail||detail.laps_enabled!==true)return null;   // 关态：零 DOM 变化
  const panel=rmLapsPanelDom(detail.laps, detail.lap_hygiene||null);
  const evidence=host.querySelector?host.querySelector(':scope > .rm-evidence'):null;
  if(evidence)host.insertBefore(panel,evidence);else host.append(panel);
  return panel;
}
async function rmDashboard(){
  const d=await ensureModuleState();
  document.getElementById('weeklyEntry').hidden=!d.weekly_report_enabled;
  const gearEntry=document.getElementById('gearEntry'); if(gearEntry) gearEntry.hidden=!d.gear_enabled;
  const statsEntry=document.getElementById('statsEntry'); if(statsEntry) statsEntry.hidden=!d.training_stats_enabled;
  const trackEntry=document.getElementById('trackEntry'); if(trackEntry) trackEntry.hidden=!d.track_map_enabled;
  const routesEntry=document.getElementById('routesEntry'); if(routesEntry) routesEntry.hidden=!d.saved_routes_enabled;
  const loadEntry=document.getElementById('loadEntry'); if(loadEntry) loadEntry.hidden=!d.load_enabled;
  const zonesEntry=document.getElementById('zonesEntry'); if(zonesEntry) zonesEntry.hidden=!d.zones_enabled;
  if(d.dida_sync_enabled && !document.getElementById('didaEntry')) {
    const link=document.createElement('a'); link.id='didaEntry'; link.href='/dida-sync'; link.textContent='滴答训练计划';
    document.getElementById('weeklyEntry').after(link);
  }
  const adviceEntry=document.getElementById('adviceEntry'); if(adviceEntry) adviceEntry.hidden=!d.training_advice_enabled;

  rmText('weeklyKm',!d.weekly_evidence.length?'暂无记录':d.weekly_km==null?'距离缺测':d.weekly_km+' km');
  rmText('weeklyEvidence',`周起点 ${d.weekly_start?.slice(0,10)||'未知'} / ${d.week_timezone} · 来源活动 #${d.weekly_evidence.join(', #')||'无'} · 未核验${d.weekly_missing_distance?'；存在缺失距离':''}`);
  rmActivityList('recentActivities',d.recent_activities,d.track_map_enabled,d.facet_charts_enabled,d.zones_enabled);rmText('dashboardNotice',d.notice);

}
let rmOffset=0;
let rmSubtypeFilterWired=false;
/* 切片B：subtype 筛选（旗标 subtype_filter_enabled 开才显示；关＝控件保持 hidden＋参数不发出，零行为变化）。
   选项＝全部/各中文标签/未分型；全部 textContent 插入，无 HTML 字符串。 */
function rmSubtypeParam(){const el=document.getElementById('subtypeFilter');return el&&!el.hidden&&el.value?'&subtype='+encodeURIComponent(el.value):'';}
function rmWireSubtypeFilter(enabled){
  const el=document.getElementById('subtypeFilter');if(!el)return;
  if(!enabled){el.hidden=true;el.replaceChildren();return;}
  if(!rmSubtypeFilterWired){
    const all=document.createElement('option');all.value='';all.textContent='全部';el.append(all);
    for(const [key,label] of rmSportLabels){const o=document.createElement('option');o.value=key;o.textContent=label;el.append(o);}
    const unclassified=document.createElement('option');unclassified.value='unclassified';unclassified.textContent='未分型';el.append(unclassified);
    el.addEventListener('change',()=>{rmOffset=0;rmLoadActivities().catch(()=>{});});
    rmSubtypeFilterWired=true;
  }
  el.hidden=false;
}
async function rmLoadActivities(){const d=await rmAPI('/activities?limit=50&offset='+rmOffset+rmSubtypeParam());rmWireSubtypeFilter(!!d.subtype_filter_enabled);rmActivityList('activitiesList',d.activities,d.track_map_enabled,d.facet_charts_enabled,d.zones_enabled);document.getElementById('moreActivities').disabled=d.activities.length<50;rmGarminZipFlag(!!d.garmin_zip_import_enabled);if(d.garmin_zip_import_enabled)rmWireGarminZipForm();rmShareCardEnabled=!!d.share_card_enabled;return d;}
/* 切片C：健康分片轻量卡片（旗标关＝读 API 404，卡片保持 hidden，零行为变化）。
   只渲染最近一天的分片；全部 textContent 插入，无 HTML 字符串。缺失值保持「—」。 */
const rmHealthMetricOrder=['sleep','stress','body_battery','hrv'];
function rmHealthValueText(metric,v){
  if(!v||typeof v!=='object')return '—';
  const num=(k,unit)=>{const x=v[k];return (typeof x==='number'&&isFinite(x))?x+(unit||''):'—';};
  switch(metric){
    case 'sleep':{const t=v.total_minutes;const h=(typeof t==='number'&&isFinite(t))?Math.floor(t/60)+' 小时 '+(t%60)+' 分钟':'—';return '总睡眠 '+h;}
    case 'stress':return '平均 '+num('avg');
    case 'body_battery':return '结束 '+num('end','%');
    case 'hrv':return '平均 '+num('avg_ms',' ms');
    default:return '—';
  }
}
async function rmHealthCard(){
  const card=document.getElementById('healthCard');if(!card)return;
  if(!rmModuleOn('health_shards_enabled'))return;   // r31：旗标关＝不发必然 404 的请求（卡片本就 hidden，零 DOM 变化）
  let d;
  try{d=await rmAPI('/health-shards?range=7d');}
  catch(e){card.hidden=true;return;}   // 404（旗标关）或网络错误：卡片保持隐藏
  const days=d.days||[];
  if(!days.length){card.hidden=true;return;}   // 无数据：隐藏（不渲染半成品）
  const latest=days[days.length-1];
  const dateEl=document.getElementById('healthDate');
  if(dateEl)dateEl.textContent=latest;
  const grid=document.getElementById('healthGrid');
  if(grid){
    grid.replaceChildren();
    const labels=d.metric_labels||{};
    const dayShards=(d.shards&&d.shards[latest])||{};
    rmHealthMetricOrder.forEach(metric=>{
      if(!(metric in dayShards))return;   // 缺失指标不渲染（保持未知）
      const li=document.createElement('li');li.className='health-item';
      const h3=document.createElement('h3');h3.textContent=labels[metric]||metric;
      const p=document.createElement('p');p.textContent=rmHealthValueText(metric,dayShards[metric]);
      li.append(h3,p);grid.append(li);
    });
  }
  card.hidden=false;
}
/* 佳明后台自动同步（P3）：仅旗标开且已连接时显示；设置经 PUT /garmin/auto-sync（owner-scoped）；
   状态每 60s 轮询一次（页面隐藏/旗标关即停）。全部 textContent 插入。 */
const rmAutoStateText = a => {
  let head;
  if(a.state==='off') head='未启用';
  else if(a.state==='backoff') head='退避中，'+rmLocalTime(a.backoff_until)+' 后重试';
  else if(a.state==='scheduled') head='下次同步 '+rmLocalTime(a.next_run_at);
  else head='已启用，等待排程';
  const parts=[head,'上次成功 '+(a.last_success_at?rmLocalTime(a.last_success_at):'无')];
  if(a.last_error_at) parts.push('上次失败 '+rmLocalTime(a.last_error_at)+(a.error_summary?'（'+a.error_summary+'）':''));
  parts.push('今日预算 '+a.budget_used+'/'+a.budget_limit);
  return parts.join(' · ');
};
/* r23 历史圈数补采（佳明连接页）：仅当 /garmin 状态响应带 lap_backfill 键（＝旗标开）才建节点；
   关态一个节点都不建（页面 DOM 与基线同构）。按钮 → POST /api/running/garmin/lap-backfill，
   进度回报逐格取服务端统计（前端不计算、不推断、不评分）；全部 textContent，零 innerHTML。 */
const RM_LAP_BACKFILL_PANEL='garminLapBackfill';
const RM_LAP_BACKFILL_PENDING='garminLapBackfillPending';
const RM_LAP_BACKFILL_RUN='garminLapBackfillRun';
const RM_LAP_BACKFILL_STATUS='garminLapBackfillStatus';
function rmInt(v){return (typeof v==='number'&&isFinite(v))?v:null;}
function rmLapBackfillPendingText(info){
  const n=rmInt(info&&info.pending);
  if(n===null)return '待补活动数未知。';
  if(!n)return '当前没有缺圈的历史活动（重跑安全）。';
  const parts=[`检测到 ${n} 条历史活动没有逐圈数据。`];
  const dft=rmInt(info.limit_default),max=rmInt(info.limit_max);
  if(dft!==null&&max!==null){
    // r24：历史大批量（待补＞每批上限）下说清多批节奏——两批之间有共享冷却（后端 300s）。
    parts.push(`每批默认 ${dft} 条（可调上限 ${max}），可多次点击续跑`
      +(n>dft?'（两批之间约 5 分钟冷却，稍后重跑安全）':'')+'。');
  }
  return parts.join('');
}
function rmLapBackfillText(d){
  if(!d||typeof d!=='object')return '补采未完成；状态未知。';
  const scanned=rmInt(d.scanned),done=rmInt(d.backfilled),rest=rmInt(d.remaining);
  if(scanned===null||done===null||rest===null)return '补采未完成；状态未知。';
  const skipped=rmInt(d.skipped),failed=rmInt(d.failed);
  const parts=[`本批扫描 ${scanned} 条`,`补上圈数 ${done} 条`];
  if(skipped!==null)parts.push(`跳过 ${skipped} 条`);
  if(failed)parts.push(`失败 ${failed} 条`);
  parts.push(`仍缺 ${rest} 条`);
  if(d.budget_hit)parts.push('今日佳明调用预算已用尽，稍后重跑安全');
  else if(d.connection_expired)parts.push('佳明连接已失效，请更新 key 后再继续');
  else if(!rest)parts.push('历史圈数已补齐');
  else if(scanned)parts.push('可再次点击补下一批');
  const line=parts.join(' · ');
  return (typeof d.notice==='string'&&d.notice)?`${line} ${d.notice}`:line;
}
function rmLapBackfillPanelDom(info){
  const section=document.createElement('section');
  section.className='rm-panel';section.id=RM_LAP_BACKFILL_PANEL;
  const h=document.createElement('h2');h.textContent='补齐历史圈数';
  const pending=document.createElement('p');pending.id=RM_LAP_BACKFILL_PENDING;
  pending.textContent=rmLapBackfillPendingText(info);
  const button=document.createElement('button');button.id=RM_LAP_BACKFILL_RUN;
  button.type='button';button.textContent='补齐历史圈数';
  const statusEl=document.createElement('p');statusEl.id=RM_LAP_BACKFILL_STATUS;
  statusEl.setAttribute('role','status');statusEl.textContent='尚未运行补采。';
  const evidence=document.createElement('p');evidence.className='rm-evidence';
  evidence.textContent='补采按佳明活动 ID 重新下载原始 FIT，只补缺失圈、不覆盖已有记录；'
    +'与手动/自动同步共用每日 100 次调用预算与冷却，预算用尽即干净停止（稍后重跑安全）。'
    +'圈数据来自设备 Lap 记录，缺测字段不插算；未经独立核验、不评分。';
  section.append(h,pending,button,statusEl,evidence);
  return section;
}
/* r23 补采面板挂载（佳明连接页唯一入口）：状态带 lap_backfill（旗标开）才建节点；
   已建则只同步待补数文案（幂等，不叠加）；旗标运行中关掉 → 移除节点（关态页面零补采节点）。
   全程 createElement/textContent，不注入内联 HTML。返回面板节点（供测试断言）。 */
function rmLapBackfillMount(s,refresh,run){
  const anchor=document.getElementById('runningStatus');
  const panel=document.getElementById(RM_LAP_BACKFILL_PANEL);
  const info=s?s.lap_backfill:null;
  if(!info){if(panel)panel.remove();return null;}
  if(panel){
    const pending=document.getElementById(RM_LAP_BACKFILL_PENDING);
    if(pending)pending.textContent=rmLapBackfillPendingText(info);
    return panel;
  }
  if(!anchor||!anchor.parentNode)return null;
  const created=rmLapBackfillPanelDom(info);
  anchor.parentNode.insertBefore(created,anchor);
  const button=document.getElementById(RM_LAP_BACKFILL_RUN);
  if(button)button.onclick=async e=>{
    e.target.disabled=true;
    try{rmText(RM_LAP_BACKFILL_STATUS,rmLapBackfillText(await run()));}
    catch(err){rmText(RM_LAP_BACKFILL_STATUS,err.message);}
    finally{e.target.disabled=false;if(refresh)await refresh();}
  };
  return created;
}
async function rmGarmin(){
  const key=document.getElementById('garminKey');
  const expiry=document.getElementById('garminExpiry');
  if(!expiry.value){const d=new Date();d.setDate(d.getDate()+30);expiry.value=d.toISOString().slice(0,10);}
  let rmAutoTimer=null;
  async function status(){
    const s=await rmAPI('/garmin');
    rmText('garminState',`${s.status} · ${s.mode||'无连接'} · 有效期 ${s.expiry||'未知'}（用户声明）${s.renewal_due?' · 请续期':''}`);
    rmText('garminSyncState',s.sync && s.sync.last_run_at ? `最近同步 ${rmLocalTime(s.sync.last_run_at)} / ${s.sync.status} ${s.sync.error||''}` : '尚无同步记录');
    document.getElementById('garminSync').disabled=['disconnected','expired'].includes(s.status);
    const autoPanel=document.getElementById('garminAutoSync');
    const legacyNote=document.getElementById('garminAutoLegacy');
    if(s.auto_sync && autoPanel){
      autoPanel.hidden=false;
      if(legacyNote) legacyNote.hidden=true;
      document.getElementById('garminAutoEnabled').checked=!!s.auto_sync.enabled;
      document.getElementById('garminAutoInterval').value=String(s.auto_sync.interval_hours);
      rmText('garminAutoState',rmAutoStateText(s.auto_sync));
      if(!rmAutoTimer && typeof setInterval==='function') rmAutoTimer=setInterval(()=>status().catch(()=>{}),60000);
    } else if(autoPanel){
      autoPanel.hidden=true;
      if(legacyNote) legacyNote.hidden=false;
      if(rmAutoTimer){clearInterval(rmAutoTimer);rmAutoTimer=null;}
    }
    rmLapBackfillMount(s,status,()=>rmAPI('/garmin/lap-backfill',{method:'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({})}));
  }
  const autoSave=document.getElementById('garminAutoSave');
  if(autoSave) autoSave.onclick=async e=>{
    e.target.disabled=true;
    try{
      await rmAPI('/garmin/auto-sync',{method:'PUT',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({auto_enabled:document.getElementById('garminAutoEnabled').checked,
          interval_hours:parseInt(document.getElementById('garminAutoInterval').value,10)})});
      rmText('runningStatus','自动同步设置已保存。');
      await status();
    }catch(err){rmText('runningStatus',err.message);}finally{e.target.disabled=false;}
  };
  document.getElementById('garminForm').onsubmit=async e=>{
    e.preventDefault();const button=e.target.querySelector('button');button.disabled=true;
    const payload={mode:'live',key:key.value,expiry:expiry.value};
    try{const r=await rmAPI('/garmin/connect',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});rmText('runningStatus','已连接 · '+r.mode+' · '+r.notice);await status();}
    catch(e){rmText('runningStatus',e.message);}finally{key.value='';delete payload.key;button.disabled=false;}
  };
  document.getElementById('garminSync').onclick=async e=>{e.target.disabled=true;try{const r=await rmAPI('/garmin/sync',{method:'POST'});rmText('runningStatus',`本次新增 ${r.added} 条。${r.notice}`);}catch(e){rmText('runningStatus',e.message);}finally{await status();}};
  document.getElementById('garminDisconnect').onclick=async()=>{try{await rmAPI('/garmin',{method:'DELETE'});rmText('runningStatus','已断开，活动保留。');await status();}catch(e){rmText('runningStatus',e.message);}};
  await status();
}
async function rmReady(){
  try {
    if(window.PAGE==='activities'){
      await rmLoadActivities();await rmDetail();
      rmHealthCard().catch(()=>{});
      window.addEventListener('hashchange',()=>rmDetail().catch(e=>rmText('runningStatus',e.message)));
      document.getElementById('moreActivities').onclick=()=>{rmOffset+=50;rmLoadActivities().catch(e=>rmText('runningStatus',e.message));};
      for(const id of ['fitFile','garminZipFile']){
        const input=document.getElementById(id);
        input.onchange=()=>{
          const file=input.files[0];
          rmText(id+'Info',file?`${file.name} · ${file.size.toLocaleString('zh-CN')} B`:'');
        };
      }
      document.getElementById('fitForm').onsubmit=async e=>{
        e.preventDefault();const button=e.target.querySelector('button');button.disabled=true;
        try{const d=await rmAPI('/activities/import',{method:'POST',body:new FormData(e.target)});rmText('runningStatus',d.duplicate?'重复活动，未再次导入。':'导入完成，摘要未经独立核验。');rmOffset=0;await rmLoadActivities();location.hash=String(d.activity.id);}catch(e){rmText('runningStatus',e.message);}finally{button.disabled=false;}
      };
    }
    if(window.PAGE==='weekly') await rmWeekly();
    if(window.PAGE==='home') await rmDashboard();
    if(window.PAGE==='garmin') await rmGarmin();
    if(window.PAGE==='training-stats') await rmTrainingStats();
    if(window.PAGE==='training' && rmModuleOn('training_plan_enabled')) await rmPlanPanel();
    if(window.PAGE==='videos') await rmVideoLibrary();
    if(window.PAGE==='nutrition') await rmNutrition();
  } catch(e){rmText('runningStatus',e.message);}
}
const rmSource = s => ({fit:'FIT 导入 · 未核验', api:'佳明导入 · 未核验', demo:'演示数据 · 非实测', manual:'手工记录 · 未核验'}[s] || '其他来源 · 未核验');
const rmZoneKey = () => 'running.week-zone.' + authUser.id;
const rmZone = () => localStorage.getItem(rmZoneKey()) || 'Asia/Shanghai';
let rmRetired=false, rmRevision=0;
function rmForget(){
  rmRetired=true;
  rmShareCardRevoke();
  document.querySelector('main')?.replaceChildren();
}
window.addEventListener('pagehide',rmForget);
window.addEventListener('pageshow',e=>{if(e.persisted){rmForget();location.reload();}});
window.addEventListener('storage',e=>{if(e.key==='poserun_token'||e.key===null){rmForget();location.reload();}});
/* ---- ④脱敏图片分享卡（bounded 首刀）----
   旗标 SHARE_CARD_ENABLED 默认关：/activities 返回 share_card_enabled=false 时入口不渲染（零 DOM 变化）。
   仅本人本地下载：服务端白名单 SVG（running/share_card.py 为唯一事实源）→ Blob 本地对象 URL，
   不建分享令牌/公开 URL/短链；预览经 <img>（SVG 以图片渲染，脚本不执行），下载经 download 属性。
   会话守卫：token 快照＋rmRetired＋localStorage 复核；切换账号/活动即撤销旧对象 URL，不残留上一人卡片。 */
const SHARE_CARD_NOTICE='仅本人本地下载，不生成公开链接。图片下载后不可撤回，请确认内容后再保存。';
let rmShareCardEnabled=false;
let rmShareCardUrl=null;
function rmShareCardRevoke(){if(rmShareCardUrl){URL.revokeObjectURL(rmShareCardUrl);rmShareCardUrl=null;}}
function shareCardSourceLabel(s){
  if(s==='manual')return '手工记录 · 未核验';
  if(['fit','gpx','tcx','api','garmin'].includes(s))return '设备导入 · 未核验';
  return '其他来源 · 未核验';
}
function shareCardFilename(startIso,zone){
  let day;
  try{day=new Intl.DateTimeFormat('en-CA',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(startIso));}
  catch(e){day='';}
  if(!/^\d{4}-\d{2}-\d{2}$/.test(day))day=String(startIso||'').slice(0,10);
  if(!/^\d{4}-\d{2}-\d{2}$/.test(day))day='unknown';
  return 'poserun-share-card-'+day+'.svg';
}
function shareCardAltText(a){
  const dist=a.distance_m==null?'缺测':(a.distance_m/1000).toFixed(2)+' km';
  const dur=a.duration_s==null?'缺测':rmFmtDur(a.duration_s);
  const pace=(a.distance_m!=null&&a.duration_s!=null&&a.distance_m>0)?rmFmtPace(a.duration_s/(a.distance_m/1000)):'缺测';
  return '活动分享卡：距离 '+dist+' · 时长 '+dur+' · 均配 '+pace+' · '+shareCardSourceLabel(a.source);
}
function shareCardEntryDom(onGenerate){
  const mount=document.createElement('div');mount.id='shareCardMount';
  const h=document.createElement('h3');h.textContent='分享卡';
  const btn=document.createElement('button');btn.type='button';btn.id='shareCardBtn';btn.textContent='生成分享卡';
  btn.addEventListener('click',onGenerate);
  const notice=document.createElement('p');notice.className='rm-evidence';notice.id='shareCardNotice';notice.textContent=SHARE_CARD_NOTICE;
  const preview=document.createElement('div');preview.id='shareCardPreview';preview.hidden=true;
  const status=document.createElement('p');status.id='shareCardStatus';status.className='rm-evidence';
  status.setAttribute('role','status');status.setAttribute('aria-live','polite');
  mount.append(h,btn,notice,preview,status);
  return mount;
}
function shareCardPreviewDom(a,url){
  const wrap=document.createElement('div');
  const img=document.createElement('img');img.id='shareCardImg';img.src=url;img.alt=shareCardAltText(a);
  img.style.maxWidth='100%';img.style.height='auto';img.style.display='block';
  img.style.border='1px solid var(--line)';img.style.borderRadius='8px';
  const dl=document.createElement('a');dl.id='shareCardDownload';dl.href=url;
  dl.download=shareCardFilename(a.start_time,rmZone());dl.textContent='下载 SVG 图片';
  dl.style.display='inline-block';dl.style.marginTop='8px';
  wrap.append(img,dl);
  return wrap;
}
function rmWireShareCard(a){
  const detail=document.getElementById('activityDetail');
  const old=document.getElementById('shareCardMount');if(old)old.remove();
  rmShareCardRevoke();
  if(!detail||!rmShareCardEnabled)return;
  if(a.share_card_source_allowed!==true){
    const notice=document.createElement('p');notice.id='shareCardMount';notice.className='rm-evidence';
    notice.textContent='此活动来源不可生成分享卡。';detail.append(notice);return;
  }
  const token=authToken;
  const mount=shareCardEntryDom(async()=>{
    const status=document.getElementById('shareCardStatus');
    const preview=document.getElementById('shareCardPreview');
    const btn=document.getElementById('shareCardBtn');
    if(!status||!preview||!btn)return;
    if(rmRetired||!token||localStorage.getItem('poserun_token')!==token)return;
    btn.disabled=true;status.textContent='正在生成分享卡…';
    try{
      const r=await apiFetch('/api/running/activities/'+encodeURIComponent(a.id)+'/share-card?timezone='+encodeURIComponent(rmZone()),{cache:'no-store'});
      if(rmRetired||localStorage.getItem('poserun_token')!==token)return;
      if(r.status===404){status.textContent='分享卡功能未开启。';return;}
      const text=await r.text();
      if(rmRetired||localStorage.getItem('poserun_token')!==token)return;
      if(!r.ok){let msg='生成失败';try{msg=(JSON.parse(text)||{}).error||msg;}catch(e){}status.textContent=msg;return;}
      rmShareCardRevoke();
      rmShareCardUrl=URL.createObjectURL(new Blob([text],{type:'image/svg+xml;charset=utf-8'}));
      preview.replaceChildren(shareCardPreviewDom(a,rmShareCardUrl));
      preview.hidden=false;
      status.textContent='分享卡已生成：仅本人本地下载，不生成公开链接。';
    }catch(e){if(!rmRetired&&localStorage.getItem('poserun_token')===token)status.textContent='网络错误，分享卡生成失败';}
    finally{if(!rmRetired&&localStorage.getItem('poserun_token')===token)btn.disabled=false;}
  });
  detail.append(mount);
}
function onAuthReady(user){
  if(rmRetired){location.reload();return;}
  if(user)rmReady();
}
/* 周报呈现层纯函数（切片⑩，node 可测；数值口径不变，只改呈现）：
   距离两位小数＋单位邻接；缺测不补零；指标行次数/时长/均配；图表条与图注文字替代。 */
function weeklyDistanceText(w){
  return w.distance_km==null?'距离缺测，暂不合计':w.distance_km.toFixed(2)+' km';
}
function weeklyMetricsRows(w){
  return [
    {label:'次数',text:w.count+' 次'},
    {label:'时长',text:w.duration_s==null?'时长缺测':rmFmtDur(w.duration_s)},
    {label:'均配',text:weeklyPaceText(w)},
  ];
}
/* 配对均配呈现（WEEKLY_PAIRED_PACE_ENABLED 开时 API 附 pace_sample_count，默认关时字段不存在）：
   纯呈现层，数值口径不变——只把样本数作为来源注记显示，缺测文案不变。 */
function weeklyPaceText(w){
  if(w.pace_s_km==null)return '缺测';
  if(w.pace_sample_count===undefined)return rmFmtPace(w.pace_s_km);
  return rmFmtPace(w.pace_s_km)+`（有效 ${w.pace_sample_count}/${w.count} 次）`;
}
function weeklyActivityDistance(a){
  return a.distance_m==null?'距离缺测':(a.distance_m/1000).toFixed(2)+' km';
}
function weeklyChartBars(report){
  return [['本周',report.current],['上周',report.previous]].map(([label,w])=>({
    label,value:w.distance_km,note:w.count===0?'暂无记录':'缺测'}));
}
function weeklyChartCaption(report){
  const text=w=>w.count===0?'暂无记录':(w.distance_km==null?'距离缺测':w.distance_km.toFixed(2)+' km');
  return `两周距离对比：本周 ${text(report.current)}，上周 ${text(report.previous)}。仅按周合计，缺测不补零、不连线。`;
}
/* 两周对比柱状图：独立紧凑 viewBox（窄屏缩放后文字仍可读）；柱状天然不跨缺口连线，
   缺测/空周不画柱、原位文字说明；role=img＋aria-label 文字替代，基线为装饰轴。 */
function weeklyChartSvg(bars){
  const W=360,H=170,pad=30,svgNS='http://www.w3.org/2000/svg';
  const svg=document.createElementNS(svgNS,'svg');
  svg.setAttribute('viewBox',`0 0 ${W} ${H}`);svg.setAttribute('class','stats-svg week-svg');
  svg.setAttribute('role','img');
  svg.setAttribute('aria-label',bars.map(b=>b.label+'：'+(b.value==null?(b.note||'缺测'):b.value.toFixed(2)+' km')).join('；'));
  const slot=(W-pad*2)/bars.length,bw=64,max=Math.max(...bars.map(b=>b.value==null?0:b.value),1);
  const axis=document.createElementNS(svgNS,'line');
  axis.setAttribute('x1',String(pad-6));axis.setAttribute('x2',String(W-pad+6));
  axis.setAttribute('y1',String(H-pad));axis.setAttribute('y2',String(H-pad));
  axis.setAttribute('stroke','currentColor');axis.setAttribute('stroke-opacity','.4');
  svg.append(axis);
  bars.forEach((b,i)=>{
    const x=pad+slot*i+(slot-bw)/2,cx=x+bw/2;
    if(b.value!=null){
      const h=Math.max(2,(H-pad-30)*b.value/max);
      const rect=document.createElementNS(svgNS,'rect');
      rect.setAttribute('x',String(x));rect.setAttribute('y',String(H-pad-h));
      rect.setAttribute('width',String(bw));rect.setAttribute('height',String(h));
      rect.setAttribute('fill','currentColor');rect.setAttribute('opacity','.75');
      const title=document.createElementNS(svgNS,'title');
      title.textContent=`${b.label} ${b.value.toFixed(2)} km`;rect.append(title);svg.append(rect);
      const val=document.createElementNS(svgNS,'text');
      val.setAttribute('x',String(cx));val.setAttribute('y',String(H-pad-h-6));
      val.setAttribute('text-anchor','middle');val.setAttribute('font-size','13');val.setAttribute('fill','currentColor');
      val.textContent=b.value.toFixed(2);svg.append(val);
    }
    const note=document.createElementNS(svgNS,'text');
    note.setAttribute('x',String(cx));note.setAttribute('y',String(H-pad-8));
    note.setAttribute('text-anchor','middle');note.setAttribute('font-size','13');note.setAttribute('fill','currentColor');
    note.textContent=b.value==null?(b.note||'—'):(b.value===0?'暂无记录':'');
    svg.append(note);
    const label=document.createElementNS(svgNS,'text');
    label.setAttribute('x',String(cx));label.setAttribute('y',String(H-pad+20));
    label.setAttribute('text-anchor','middle');label.setAttribute('font-size','14');label.setAttribute('fill','currentColor');
    label.textContent=b.label;svg.append(label);
  });
  return svg;
}
function weeklyChartDom(report){
  const section=document.createElement('section');section.className='rm-panel week-chart-panel';
  const h=document.createElement('h2');h.textContent='两周距离对比';section.append(h);
  const fig=document.createElement('figure');
  const holder=document.createElement('div');holder.append(weeklyChartSvg(weeklyChartBars(report)));
  const cap=document.createElement('figcaption');cap.textContent=weeklyChartCaption(report);
  fig.append(holder,cap);section.append(fig);return section;
}
/* 周分区：h2 周标题→h3 关键指标（距离＋指标表）→h3 活动明细（语义化 ul/li/a）；
   空周暂无记录不渲染指标表；全部原生可聚焦元素，键盘可达。 */
function weeklyPanelDom(title,w,timezone){
  const panel=document.createElement('section');panel.className='rm-panel week-panel';
  const h2=document.createElement('h2');h2.textContent=title;panel.append(h2);
  const range=document.createElement('p');range.className='rm-evidence';
  range.textContent=`${w.start.slice(0,10)} 起 · ${timezone}`;panel.append(range);
  if(!w.count){
    const empty=document.createElement('p');empty.textContent='暂无记录';panel.append(empty);
    return panel;
  }
  const h3a=document.createElement('h3');h3a.textContent='关键指标';panel.append(h3a);
  const dist=document.createElement('p');
  dist.className='rm-number week-distance'+(w.distance_km==null?' week-distance-missing':'');
  dist.textContent=weeklyDistanceText(w);panel.append(dist);
  const table=document.createElement('table');table.className='week-metrics';
  const tb=document.createElement('tbody');
  for(const row of weeklyMetricsRows(w)){
    const tr=document.createElement('tr');
    const th=document.createElement('th');th.scope='row';th.textContent=row.label;
    const td=document.createElement('td');td.className='num';td.textContent=row.text;
    tr.append(th,td);tb.append(tr);
  }
  table.append(tb);panel.append(table);
  const h3b=document.createElement('h3');h3b.textContent='活动明细';panel.append(h3b);
  const ul=document.createElement('ul');ul.className='rm-list week-activities';
  for(const a of w.activities){
    const li=document.createElement('li');
    const link=document.createElement('a');link.href='/activities.html#'+a.id;
    const head=document.createElement('span');head.textContent=`活动 #${a.id} · ${rmSource(a.source)} · `;
    const num=document.createElement('span');num.className='nowrap';num.textContent=weeklyActivityDistance(a);
    link.append(head,num);li.append(link);ul.append(li);
  }
  panel.append(ul);return panel;
}
async function rmWeekly(){
  const select=document.getElementById('weekZone'), root=document.getElementById('reportWeeks');
  const chartRoot=document.getElementById('weekChart');
  select.value=rmZone();
  async function render(){
    const revision=++rmRevision;
    root.replaceChildren();if(chartRoot)chartRoot.replaceChildren();rmText('runningStatus','加载中…');
    try{
      const report=await rmAPI('/weekly-report?timezone='+encodeURIComponent(select.value));
      if(revision!==rmRevision||rmRetired)return;
      const statsNav=document.getElementById('statsNav');if(statsNav)statsNav.hidden=!report.training_stats_enabled;
      if(chartRoot)chartRoot.append(weeklyChartDom(report));
      root.append(weeklyPanelDom('本周',report.current,report.timezone),weeklyPanelDom('上周',report.previous,report.timezone));
      rmText('runningStatus','');
    }catch(e){if(revision===rmRevision&&!rmRetired)rmText('runningStatus',e.message);}
  }
  select.onchange=()=>{localStorage.setItem(rmZoneKey(),select.value);return render();};
  await render();
}
/* 训练统计仪表盘（P2 第四切片）：月/年聚合＋PB＋12 周趋势。全部 textContent 插入，不插服务器 HTML；图表为内联 SVG，离线可用。 */
const rmFmtKm = v => v==null ? '—' : v.toFixed(2)+' km';
const rmFmtDur = s => { if(s==null) return '—'; const h=Math.floor(s/3600), m=Math.round((s%3600)/60); return h ? h+' 时 '+m+' 分' : m+' 分'; };
const rmFmtPace = p => { if(p==null) return '—'; const sec=Math.round(p); return Math.floor(sec/60)+'′'+String(sec%60).padStart(2,'0')+'″/km'; };
function rmBarChart(el, bars, unit) {
  const W=760,H=230,pad=30,svgNS='http://www.w3.org/2000/svg';
  const slot=(W-pad*2)/bars.length, bw=Math.min(46,slot*0.62);
  const max=Math.max(...bars.map(b=>b.value==null?0:b.value),1);
  const svg=document.createElementNS(svgNS,'svg');
  svg.setAttribute('viewBox','0 0 '+W+' '+H);
  svg.setAttribute('class','stats-svg');
  svg.setAttribute('role','img');
  svg.setAttribute('aria-label',bars.map(b=>b.label+'：'+(b.value==null?(b.note||'缺测'):(b.value===0?'暂无记录':b.value.toFixed(2)+' '+unit))).join('；'));
  const base=document.createElementNS(svgNS,'line');
  base.setAttribute('x1',pad-6);base.setAttribute('x2',W-pad+6);base.setAttribute('y1',H-pad);base.setAttribute('y2',H-pad);base.setAttribute('stroke','currentColor');base.setAttribute('opacity','0.4');
  const axis=document.createElementNS(svgNS,'text');
  axis.setAttribute('x',4);axis.setAttribute('y',16);axis.textContent=unit;
  svg.append(axis);
  svg.append(base);
  bars.forEach((b,i)=>{
    const x=pad+slot*i+(slot-bw)/2;
    if(b.value!=null){
      const h=Math.max(2,(H-pad-24)*b.value/max);
      const rect=document.createElementNS(svgNS,'rect');
      rect.setAttribute('x',x);rect.setAttribute('y',H-pad-h);rect.setAttribute('width',bw);rect.setAttribute('height',h);
      rect.setAttribute('fill','currentColor');rect.setAttribute('opacity','0.75');
      const t=document.createElementNS(svgNS,'title');
      t.textContent=b.label+'：'+(b.value===0?'暂无记录':b.value.toFixed(2)+' '+unit);
      rect.append(t);svg.append(rect);
    }
    const note=document.createElementNS(svgNS,'text');
    note.setAttribute('x',x+bw/2);note.setAttribute('y',H-pad-8);note.setAttribute('text-anchor','middle');note.setAttribute('font-size','10');
    note.textContent=b.value==null?(b.note||'—'):(b.value===0?'暂无记录':b.value.toFixed(2));
    if(b.value>0){note.setAttribute('y',H-pad-Math.max(2,(H-pad-24)*b.value/max)-6);note.setAttribute('font-size','15');}
    svg.append(note);
    const label=document.createElementNS(svgNS,'text');
    label.setAttribute('x',x+bw/2);label.setAttribute('y',H-pad+16);label.setAttribute('text-anchor','middle');label.setAttribute('font-size','11');
    label.textContent=b.label;
    svg.append(label);
  });
  el.replaceChildren(svg);
}
function rmRenderMonths(d){
  const root=document.getElementById('statsMonths'); if(!root)return; root.replaceChildren();
  const chart=document.createElement('div');
  rmBarChart(chart,d.months.map(m=>({label:m.month+'月',value:m.distance_km,note:'—'})),'km');
  const wrap=document.createElement('div');wrap.className='stats-scroll';
  const table=document.createElement('table');table.className='stats-table';
  table.innerHTML='<caption>月度合计（北京时间）；缺测显示「—」，不补零</caption><thead><tr><th>月份</th><th class="num">次数</th><th class="num">距离</th><th class="num">时长</th><th class="num">均配</th><th>缺测</th></tr></thead>';
  const tb=document.createElement('tbody');
  for(const m of d.months){
    const tr=document.createElement('tr');
    const miss=(m.excluded.distance||m.excluded.duration)?'距离缺 '+m.excluded.distance+' · 时长缺 '+m.excluded.duration:'—';
    const pace=rmFmtPace(m.avg_pace_s_per_km)+(m.pace_sample_count===undefined?'':`（距离和时长均有效：${m.pace_sample_count}/${m.count} 次）`);
    const cells=[['月份',m.month+' 月',null],['次数',m.count||'—','num'],['距离',rmFmtKm(m.distance_km),'num'],['时长',rmFmtDur(m.duration_s),'num'],['均配',pace,'num'],['缺测',miss,null]];
    for(const [label,value,cls] of cells){
      const th=document.createElement('th');th.scope='row';th.textContent=label;tr.append(th);
      const td=document.createElement('td');td.textContent=value;if(cls)td.className=cls;tr.append(td);
    }
    tb.append(tr);
  }
  table.append(tb);
  wrap.append(table);
  root.append(chart,wrap);
}
function rmPbCard(root,title,value,evidence){
  const s=document.createElement('section');s.className='rm-panel pb-card';
  const h=document.createElement('h3');h.textContent=title;s.append(h);
  const p=document.createElement('p');p.className='pb-value';p.textContent=value;s.append(p);
  const e=document.createElement('p');e.className='rm-evidence';e.textContent=evidence;s.append(e);
  root.append(s);
}
function rmRenderPb(d){
  const root=document.getElementById('statsPb'); if(!root)return; root.replaceChildren();
  const scope='已导入活动内最佳 · '+d.pb.window+' 年（非终身纪录）';
  const ref=a=>a?('活动 #'+a.id+' · '+a.date+' · '+rmFmtKm(a.distance_km)):'暂无记录';
  rmPbCard(root,'最长距离',rmFmtKm(d.pb.longest_distance.value_km),scope+' · '+ref(d.pb.longest_distance.activity));
  rmPbCard(root,'最长时长',rmFmtDur(d.pb.longest_duration.value_s),scope+' · '+ref(d.pb.longest_duration.activity));
  rmPbCard(root,'最快均配（整条活动均配）',rmFmtPace(d.pb.fastest_pace.value_s_per_km),scope+' · '+d.pb.fastest_pace.note+' · '+ref(d.pb.fastest_pace.activity));
  const bw=d.pb.best_week;
  rmPbCard(root,'最佳周（周距离最大）',bw?rmFmtKm(bw.distance_km):'—',bw?scope+' · '+bw.week_start+' 起 · '+bw.count+' 次 · 活动 '+bw.activity_ids.map(id=>'#'+id).join(', '):'暂无记录');
}
function rmRenderTrend(d){
  const root=document.getElementById('statsTrend'); if(!root)return; root.replaceChildren();
  rmBarChart(root,d.weekly_trend.map(w=>({label:w.week_start.slice(5),value:w.distance_km,note:w.count===0?'暂无记录':'—'})),'km');
  const p=document.createElement('p');p.className='rm-evidence';
  p.textContent='柱状图仅按周合计，不连线插值；空周为 0（暂无记录），缺距离周不画柱。';
  root.append(p);
}
async function rmTrainingStats(){
  const yearSel=document.getElementById('statsYear'); if(!yearSel)return;
  const y=new Date().getFullYear();
  for(const v of [y-1,y,y+1]){const o=document.createElement('option');o.value=String(v);o.textContent=v+' 年';yearSel.append(o);}
  yearSel.value=String(y);
  async function render(){
    try{
      const d=await rmAPI('/stats/overview?year='+encodeURIComponent(yearSel.value));
      if(rmRetired)return;
      rmRenderMonths(d);rmRenderPb(d);rmRenderTrend(d);
      rmText('runningStatus','');
    }catch(e){if(!rmRetired)rmText('runningStatus',e.message);}
  }
  yearSel.onchange=()=>render();
  await render();
}
// ---- 一周计划草案面板（P3 缺口批切片⑨）：旗标门控、确定性纯规则、纯函数渲染 ----
// 数字忠实：展示值全部来自后端计划载荷（固定舍入），不重算、不推断。
const PLAN_DAY_LABELS={easy:'轻松跑',quality:'质量课',recovery:'恢复跑',rest:'休息',long:'长距离'};
const PLAN_DAY_NAMES=['周一','周二','周三','周四','周五','周六','周日'];
function planDayText(type,km){
  const label=PLAN_DAY_LABELS[type];
  if(!label)return'';
  if(type==='rest')return'休息';
  if(km==null)return label;
  return label+' '+Number(km).toFixed(1)+' 公里';
}
function planStatusText(state){
  if(!state||state.version==null)return'草案 · 未保存';
  return(state.status==='confirmed'?'已确认':'草稿')+' · 版本 v'+state.version;
}
function planVolumeLine(state){
  const p=(state&&state.plan)||{};
  if(!p.has_plan)return p.no_data_text||'暂无足够数据，无法生成训练计划草案。';
  let line='周跑量目标 '+(p.volume_target_km==null?'—':Number(p.volume_target_km).toFixed(1)+' 公里');
  if(p.base&&p.base.week_start)line+=' · 参考周 '+p.base.week_start+' 起 '+Number(p.base.distance_km).toFixed(2)+' 公里';
  return line;
}
function planDiffLines(diff){
  const FIELD_NAMES={week_start:'周起点',volume_target_km:'周跑量目标',type:'类型',km:'距离',text:'文案'};
  const fmt=(d,v)=>{
    if(v==null)return'—';
    if(d.field==='km'||d.field==='volume_target_km')return Number(v).toFixed(1)+' 公里';
    if(d.field==='type')return PLAN_DAY_LABELS[v]||String(v);
    return String(v);
  };
  return(diff||[]).map(d=>{
    const day=d.day!=null?PLAN_DAY_NAMES[d.day]+' ':'';
    return day+(FIELD_NAMES[d.field]||d.field)+' '+fmt(d,d.from)+' → '+fmt(d,d.to);
  });
}
function planWeekRows(state){
  const p=(state&&state.plan)||{};
  return(p.days||[]).map(d=>({date:d.date,type:d.type,km:d.km,text:planDayText(d.type,d.km)}));
}
async function rmPlanPanel(){
  const mount=document.getElementById('planMount');
  if(!mount)return;
  const token=authToken;
  let state=null,statusMsg='';
  const guarded=()=>!rmRetired&&token===authToken&&token===localStorage.getItem('poserun_token');
  function render(){
    mount.replaceChildren();
    if(!state)return;   // 旗标关（404）或加载失败：面板不渲染
    const section=document.createElement('section');
    section.className='rm-panel plan-panel';
    section.id='planPanel';
    section.setAttribute('aria-label','一周计划草案');
    const head=document.createElement('div');head.className='plan-head';
    const h=document.createElement('h2');h.textContent='一周计划草案';
    const badge=document.createElement('span');
    badge.className='plan-badge '+(state.status==='confirmed'?'plan-confirmed':'plan-draft');
    badge.textContent=planStatusText(state);
    head.append(h,badge);section.append(head);
    const disc=document.createElement('p');disc.className='rm-evidence';
    disc.textContent=(state.plan&&state.plan.disclaimer)||'';
    section.append(disc);
    const vol=document.createElement('p');vol.className='plan-volume';
    vol.textContent=planVolumeLine(state);
    section.append(vol);
    const status=document.createElement('p');
    status.className='plan-status';
    status.setAttribute('role','status');
    status.setAttribute('aria-live','polite');
    status.textContent=statusMsg;
    section.append(status);
    if(state.plan&&state.plan.has_plan){
      const list=document.createElement('ul');
      list.className='plan-days';
      list.setAttribute('aria-label','计划天列表');
      planWeekRows(state).forEach((row,i)=>{
        const li=document.createElement('li');li.className='plan-day';
        const dt=document.createElement('span');dt.className='plan-date';dt.textContent=row.date;
        const sel=document.createElement('select');
        sel.className='plan-type';
        sel.setAttribute('aria-label',PLAN_DAY_NAMES[i]+' 类型');
        Object.keys(PLAN_DAY_LABELS).forEach(t=>{
          const o=document.createElement('option');
          o.value=t;o.textContent=PLAN_DAY_LABELS[t];
          if(t===row.type)o.selected=true;
          sel.append(o);
        });
        const km=document.createElement('input');
        km.type='number';km.className='plan-km';
        km.min='0';km.max='500';km.step='0.1';
        km.setAttribute('aria-label',PLAN_DAY_NAMES[i]+' 距离（公里）');
        km.value=row.km==null?'':String(row.km);
        km.disabled=row.type==='rest';
        const tx=document.createElement('span');tx.className='plan-text';tx.textContent=row.text;
        const sync=()=>{
          const v=km.value===''?null:parseFloat(km.value);
          tx.textContent=planDayText(sel.value,v);
        };
        sel.onchange=()=>{km.disabled=sel.value==='rest';if(km.disabled)km.value='';sync();};
        km.oninput=sync;
        li.append(dt,sel,km,tx);
        list.append(li);
      });
      section.append(list);
      if(state.diff&&state.diff.length){
        const dh=document.createElement('h3');dh.textContent='与上一版本差异';
        section.append(dh);
        const dl=document.createElement('ul');dl.className='plan-diff';
        planDiffLines(state.diff).forEach(line=>{
          const li=document.createElement('li');li.textContent=line;dl.append(li);
        });
        section.append(dl);
      }
      const actions=document.createElement('div');actions.className='plan-actions';
      const saveBtn=document.createElement('button');
      saveBtn.type='button';saveBtn.id='planSave';saveBtn.textContent='保存调整';
      const confirmBtn=document.createElement('button');
      confirmBtn.type='button';confirmBtn.id='planConfirm';confirmBtn.textContent='确认执行';
      const undoBtn=document.createElement('button');
      undoBtn.type='button';undoBtn.id='planUndo';undoBtn.textContent='撤销';
      const activeCount=(state.versions||[]).filter(v=>!v.deleted).length;
      undoBtn.disabled=activeCount<=1;
      confirmBtn.disabled=state.status==='confirmed';
      const collectDays=()=>Array.from(list.children).map((li,i)=>{
        const t=li.querySelector('.plan-type').value;
        const k=li.querySelector('.plan-km');
        const kmv=t==='rest'?null:(k.value===''?null:parseFloat(k.value));
        return{day:i,type:t,km:kmv,text:planDayText(t,kmv)};
      });
      const putCurrent=()=>rmAPI('/plan',{
        method:'PUT',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({week_start:state.plan.week_start,volume_target_km:state.plan.volume_target_km,days:collectDays()})
      });
      saveBtn.onclick=async()=>{
        saveBtn.disabled=true;status.textContent='保存中…';
        try{
          const d=await putCurrent();
          if(!guarded())return;
          state={saved:true,version:d.version,status:d.status,plan:d.plan,diff:d.diff,versions:d.versions};
          statusMsg='已保存为版本 v'+d.version+'。';
          render();
        }catch(e){if(guarded())status.textContent=e.message;}
      };
      confirmBtn.onclick=async()=>{
        confirmBtn.disabled=true;status.textContent='确认中…';
        try{
          if(state.version==null)await putCurrent();   // 未保存的生成草案：先存 v1
          const d=await rmAPI('/plan/confirm',{method:'POST'});
          if(!guarded())return;
          state={saved:true,version:d.version,status:d.status,plan:d.plan,diff:state.diff,versions:d.versions};
          statusMsg='已确认版本 v'+d.version+'（训练参考草案，非医疗建议）。';
          render();
        }catch(e){if(guarded())status.textContent=e.message;}
      };
      undoBtn.onclick=async()=>{
        undoBtn.disabled=true;status.textContent='撤销中…';
        try{
          const d=await rmAPI('/plan/undo',{method:'POST'});
          if(!guarded())return;
          state={saved:true,version:d.version,status:d.status,plan:d.plan,diff:d.diff,versions:d.versions};
          statusMsg='已撤销 v'+d.undone_version+'，回退到 v'+d.version+'。';
          render();
        }catch(e){if(guarded())status.textContent=e.message;}
      };
      actions.append(saveBtn,confirmBtn,undoBtn);
      section.append(actions);
    }else{
      const empty=document.createElement('p');empty.className='plan-empty';
      empty.textContent=(state.plan&&state.plan.no_data_text)||'暂无足够数据，无法生成训练计划草案。';
      section.append(empty);
    }
    mount.append(section);
  }
  const r=await apiFetch('/api/running/plan',{cache:'no-store'});
  const d=await r.json().catch(()=>({}));
  if(!guarded())return;
  if(r.status===404){state=null;render();return;}   // 旗标关：面板不渲染
  if(!r.ok)throw new Error(d.error||'加载失败');
  state=d;
  render();
}
// ---- 佳明导出 ZIP 全量导入（P3 缺口批切片⑩）：旗标门控、后台 job、进度轮询 ----
// 旗标关＝零行为变化：面板保持 hidden、不接线、不发请求。一律 textContent 插入，禁止 HTML 注入；
// 轮询在会话切换/旗标关/页面隐藏时停止。
const GARMIN_JOB_STATUS_TEXT = {pending:'排队中',running:'导入中',done:'完成',failed:'失败'};
function garminJobLine(job){
  if(!job)return'';
  return (GARMIN_JOB_STATUS_TEXT[job.status]||job.status)+' · 已处理 '+job.processed+'/'+job.total
    +' · 导入 '+job.imported+' · 重复 '+job.duplicate+' · 跳过 '+job.skipped+' · 失败 '+job.failed;
}
function garminJobDoneText(job){
  if(!job)return'';
  if(job.status==='failed')return'导入失败：'+(job.error||'未知原因');
  return '导入完成：导入 '+job.imported+' · 重复 '+job.duplicate+' · 跳过 '+job.skipped+' · 失败 '+job.failed;
}
// r40 C 节：失败原因的用户处置建议（纯呈现层映射，服务端错误模型与留档口径不动——
// 逐活动 failures_json 仍是 3d00ad8 建立的单一事实源，本表只负责「怎么说给用户听」）。
// 仅结构化诊断尾串参与匹配；旧通用文案（如「文件格式或 CRC 损坏」「未知原因」）
// 不命中任何 token → 输出与基线逐字节相同（既有 node/browser 断言零改动即为证）。
const RM_FIT_ADVICE=[['CRC Mismatch','文件可能截断或传输损坏，可从佳明重新导出该活动后重新导入'],
 ['Tried to read','文件疑似截断，可从佳明重新导出该活动'],
 ['Invalid .FIT File Header','文件头无效，请确认导出的是标准 FIT 文件'],
 ['Irregular File Header Size','文件头长度异常，请从佳明重新导出该活动'],
 ['local message type','文件内部消息编码不受支持，建议从佳明重新导出'],
 ['dev_data_index','文件内原始数据索引异常，建议从佳明重新导出'],
 ['多运动文件','请把多运动活动拆成单次活动后分别导出'],
 ['非活动文件','该文件不是活动记录，属正常跳过，无需处理'],
 ['缺少 start_time','设备未记录开始时间，系统不猜日期，无需处理'],
 ['请检查格式、CRC 和单 session 活动摘要','可从佳明重新导出该活动后重新导入']];
function fitFailureAdvice(reason){
  for(const[token,advice]of RM_FIT_ADVICE)if(reason.indexOf(token)>=0)return'（'+advice+'）';
  return'';
}
function garminFailureLines(job){
  return((job&&job.failures)||[]).map(f=>{
    const reason=f.reason||'未知原因';
    return(f.name||'未知文件')+'：'+reason+fitFailureAdvice(reason);
  });
}
// r40 B 节：容错入库行的可见标记，须与服务端 CRC_TOLERANT_NOTE 逐字一致
// （node 测试直接读 running/garmin_zip_import.py 源文本比对常量，钉死跨语言漂移）。
const RM_CRC_TOLERANT_NOTE='CRC 校验失败导入（数据可能不完整）';
function rmCrcTolerantSuffix(a){return a&&a.notes===RM_CRC_TOLERANT_NOTE?' · ⚠ CRC 容错导入':'';}
let rmGarminZipTimer=null;
function rmStopGarminZipPoll(){if(rmGarminZipTimer){clearInterval(rmGarminZipTimer);rmGarminZipTimer=null;}}
function rmGarminZipFlag(enabled){
  const panel=document.getElementById('garminZipPanel');
  if(!panel)return;
  if(enabled)panel.hidden=false;
  else{panel.hidden=true;rmStopGarminZipPoll();}
}
function rmWireGarminZipForm(){
  const form=document.getElementById('garminZipForm');
  if(!form||form.dataset.wired)return;
  form.dataset.wired='1';
  form.onsubmit=async e=>{
    e.preventDefault();
    const fileInput=document.getElementById('garminZipFile');
    const file=fileInput&&fileInput.files[0];
    if(!file)return;
    const button=form.querySelector('button');button.disabled=true;
    const progress=document.getElementById('garminZipProgress');
    const statusEl=document.getElementById('garminZipStatus');
    if(progress)progress.hidden=false;
    statusEl.textContent='正在上传 ZIP，创建导入任务…';
    try{
      const fd=new FormData();fd.append('file',file);
      const r=await rmAPI('/activities/import-garmin-zip',{method:'POST',body:fd});
      rmStartGarminZipPoll(r.job_id);
    }catch(err){if(progress)progress.hidden=true;statusEl.textContent=err.message;}
    finally{button.disabled=false;}
  };
}
function rmStartGarminZipPoll(jobId){
  rmStopGarminZipPoll();
  const token=authToken;
  const statusEl=document.getElementById('garminZipStatus');
  const failList=document.getElementById('garminZipFailures');
  const guarded=()=>!rmRetired&&token===authToken&&token===localStorage.getItem('poserun_token');
  function render(job){
    statusEl.textContent=garminJobLine(job);
    failList.replaceChildren();
    garminFailureLines(job).forEach(line=>{const li=document.createElement('li');li.textContent=line;failList.append(li);});
    if(job.status==='done'||job.status==='failed'){
      rmStopGarminZipPoll();
      statusEl.textContent=garminJobDoneText(job);
      rmOffset=0;rmLoadActivities().catch(()=>{});
    }
  }
  const tick=async()=>{
    try{
      const r=await rmAPI('/activities/import-garmin-zip/'+jobId);
      if(!guarded())return;
      render(r.job);
    }catch(e){if(guarded())statusEl.textContent=e.message;rmStopGarminZipPoll();}
  };
  rmGarminZipTimer=setInterval(tick,2000);
  tick();
}
window.addEventListener('pagehide',rmStopGarminZipPoll);
// ---- 入门动作视频库面板（P3 缺口批切片⑧）：旗标门控、只读零拷贝、授权元数据 ----
// 旗标关＝零行为变化：/api/running/videos 404 → 面板不渲染。视频路径只由服务端按 id 解析
// （防穿越在服务端）；一律 textContent 插入，禁止 HTML 注入；慢放速率 0.25/0.5/0.75/1；
// 到期/下架条目服务端不返回（UI 侧兜底再过滤一次）。
const VIDEO_ANGLE_LABELS={side:'侧面',front:'正面',back:'背面',top:'俯视'};
const VIDEO_RATES=[0.25,0.5,0.75,1];
function videoAngleLabel(angle){return VIDEO_ANGLE_LABELS[angle]||'';}
function videoStatusText(status){
  if(status==='active')return'可播放';
  if(status==='expired')return'已到期下架';
  return'';
}
function videoCategoryPath(category){return String(category||'').split('/').join(' / ');}
function videoItemText(item){
  const t=(item&&item.title)||'';
  const a=videoAngleLabel(item&&item.angle);
  return a?t+' · '+a:t;
}
function videoLicenseLine(item){
  const parts=[];
  if(item&&item.source)parts.push('授权依据：'+item.source);
  if(item&&item.author)parts.push('作者：'+item.author);
  if(item&&item.consent_ref)parts.push('肖像同意：'+item.consent_ref);
  if(item&&item.license_expiry)parts.push('授权至 '+String(item.license_expiry).slice(0,10));
  return parts.length?parts.join(' · '):'授权信息待登记';
}
function videoRateLabel(rate){
  const n=Number(rate);
  if(!isFinite(n))return'';
  return String(n)+'×';
}
function videoCatalogItems(tree){
  // 树扁平化为有序条目列表（类别顺序→条目顺序）；到期/下架条目不渲染（UI 兜底，服务端已过滤）
  const out=[];
  (function walk(nodes){
    (nodes||[]).forEach(n=>{
      (n.items||[]).forEach(it=>{
        if(it.hidden||it.status==='expired')return;
        out.push(it);
      });
      walk(n.children);
    });
  })(tree||[]);
  return out;
}
function videoPlayerDom(item){
  const wrap=document.createElement('div');
  wrap.className='video-player';
  wrap.id='videoPlayer';
  const vid=document.createElement('video');
  vid.controls=true;
  vid.preload='metadata';
  vid.setAttribute('aria-label',videoItemText(item));
  vid.src='/api/running/video/'+item.id+'/stream';
  wrap.append(vid);
  const rates=document.createElement('div');
  rates.className='video-rates';
  const label=document.createElement('label');
  label.className='rm-evidence';
  label.textContent='慢放速率：';
  const sel=document.createElement('select');
  sel.className='video-rate';
  sel.id='videoRate';
  sel.setAttribute('aria-label','播放速率');
  VIDEO_RATES.forEach(r=>{
    const o=document.createElement('option');
    o.value=String(r);
    o.textContent=videoRateLabel(r);
    if(r===1)o.selected=true;
    sel.append(o);
  });
  sel.onchange=()=>{vid.playbackRate=parseFloat(sel.value);};
  rates.append(label,sel);
  wrap.append(rates);
  const alt=document.createElement('div');
  alt.className='video-alt';
  alt.id='videoAlt';
  alt.textContent=(item.text_alt?('文字替代：'+item.text_alt):'暂无文字替代。');
  wrap.append(alt);
  const lic=document.createElement('p');
  lic.className='video-license';
  lic.textContent=videoLicenseLine(item);
  wrap.append(lic);
  return wrap;
}
function videoCatalogDom(payload,guarded){
  const section=document.createElement('section');
  section.className='rm-panel video-panel';
  section.id='videoPanel';
  section.setAttribute('aria-label','入门动作视频库');
  const head=document.createElement('div');
  head.className='video-head';
  const h=document.createElement('h2');
  h.textContent='入门动作视频库';
  const badge=document.createElement('span');
  badge.className='video-badge';
  badge.textContent='共 '+((payload&&payload.count)||0)+' 条';
  head.append(h,badge);
  section.append(head);
  const items=videoCatalogItems(payload&&payload.tree);
  if(!items.length){
    const empty=document.createElement('p');
    empty.className='video-status';
    empty.textContent='暂无可播放的已授权视频。';
    section.append(empty);
    return section;
  }
  const statusEl=document.createElement('p');
  statusEl.className='video-status';
  statusEl.setAttribute('role','status');
  statusEl.setAttribute('aria-live','polite');
  section.append(statusEl);
  const list=document.createElement('ul');
  list.className='video-items';
  list.setAttribute('aria-label','动作列表');
  const playerHost=document.createElement('div');
  playerHost.id='videoPlayerHost';
  const buttons=[];
  (function walk(nodes){
    (nodes||[]).forEach(node=>{
      const catH=document.createElement('h3');
      catH.className='video-cat';
      catH.textContent=videoCategoryPath(node.category);
      list.append(catH);
      (node.items||[]).forEach(it=>{
        if(it.hidden||it.status==='expired')return;   // 兜底：到期/下架不渲染
        const btn=document.createElement('button');
        btn.type='button';
        btn.className='video-item';
        btn.textContent=videoItemText(it);
        const a=videoAngleLabel(it.angle);
        if(a){
          const chip=document.createElement('span');
          chip.className='video-angle';
          chip.textContent=a;
          btn.append(chip);
        }
        btn.onclick=async()=>{
          if(!guarded())return;
          buttons.forEach(b=>b.setAttribute('aria-current','false'));
          btn.setAttribute('aria-current','true');
          statusEl.textContent='加载中…';
          try{
            const r2=await apiFetch('/api/running/video/'+it.id,{cache:'no-store'});
            if(!guarded())return;
            const d2=await r2.json().catch(()=>({}));
            if(r2.status===404){playerHost.replaceChildren();statusEl.textContent='该视频已到期或下架。';return;}
            if(!r2.ok)throw new Error(d2.error||'加载失败');
            statusEl.textContent='';
            playerHost.replaceChildren(videoPlayerDom(d2.video));
          }catch(e){if(guarded())statusEl.textContent=e.message;}
        };
        buttons.push(btn);
        const li=document.createElement('li');
        li.append(btn);
        list.append(li);
      });
      walk(node.children);
    });
  })(payload.tree);
  section.append(list,playerHost);
  return section;
}
// 模块不可用提示：API 404（env 旗标关或 owner 关闭）时渲染明确拒绝 UI，
// 移除操作区（偏好表单等），仅提供「前往设置」入口。
function rmModuleUnavailable(mount,moduleName){
  const div=document.createElement('div');
  div.className='rm-panel nutrition-panel';
  div.setAttribute('role','alert');
  div.id='moduleUnavailable';
  const h2=document.createElement('h2');
  h2.style.cssText='margin:0 0 8px;font-size:18px;';
  h2.textContent=moduleName+'不可用';
  const p=document.createElement('p');
  p.style.cssText='margin:0 0 12px;color:var(--muted);font-size:14px;';
  p.textContent='该模块已被管理员关闭或您已在设置中停用。数据已保留，重新开启后即可恢复。';
  const a=document.createElement('a');
  a.className='nutrition-pref-save';
  a.style.cssText='display:inline-block;text-decoration:none;';
  a.href='/settings.html';
  a.textContent='前往设置页';
  div.append(h2,p,a);
  mount.replaceChildren(div);
}
async function rmVideoLibrary(){
  const mount=document.getElementById('videoMount');
  if(!mount)return;
  if(!rmModuleOn('video_library_enabled')){rmModuleUnavailable(mount,'入门动作视频库');return;}
  const token=authToken;
  const guarded=()=>!rmRetired&&token===authToken&&token===localStorage.getItem('poserun_token');
  const r=await apiFetch('/api/running/videos',{cache:'no-store'});
  if(!guarded())return;
  if(r.status===404){rmModuleUnavailable(mount,'入门动作视频库');return;}   // 旗标关或 owner 关闭：明确拒绝使用
  const d=await r.json().catch(()=>({}));
  if(!r.ok)throw new Error(d.error||'加载失败');
  mount.replaceChildren(videoCatalogDom(d,guarded));
}
// ---- 长跑补给与饮水卡面板（P3 缺口批切片⑨）----
// 确定性内容卡（running/nutrition.py 为唯一事实源）：跑前/跑中/跑后＋饮水，按本人偏好过滤。
// 纯函数＋DOM 构建经 module.exports 供 node 测试；旗标关（API 404）→ 面板不渲染（零行为变化）。
// 内容安全：无个体汗率不推精确升数、不做减重处方、标过敏原、带引用/适用条件/复核版本/停止提示。
function nutritionTimingLabel(timing){
  return {pre:'跑前',during:'跑中',post:'跑后',hydration:'饮水'}[timing] || '';
}
function nutritionDietLabel(diet){
  return {omnivore:'杂食',vegetarian:'素食（含蛋奶）',vegan:'纯素'}[diet] || '';
}
function nutritionClimateLabel(climate){
  return {temperate:'温和',hot_humid:'湿热',cold:'寒冷',all:'全气候'}[climate] || '';
}
function nutritionAllergenText(allergens,labels){
  const codes=Array.isArray(allergens)?allergens:[];
  if(codes.length===0) return '无常见过敏原';
  return codes.map(c=>(labels&&labels[c])||c).join('、');
}
function nutritionRefLine(refs,references){
  const ids=Array.isArray(refs)?refs:[];
  return ids.map(id=>{
    const r=(references||{})[id];
    if(!r) return id;
    return r.citation+(r.doi?('（DOI '+r.doi+'）'):(r.pmid?('（PMID '+r.pmid+'）'):''));
  }).join('；');
}
function nutritionOptionDom(option,labels){
  const li=document.createElement('li');li.className='nutrition-option';
  const name=document.createElement('span');name.className='nutrition-option-name';
  name.textContent=option.name||'';li.appendChild(name);
  const chip=document.createElement('span');chip.className='nutrition-allergen';
  chip.textContent='过敏原：'+nutritionAllergenText(option.allergens,labels);
  li.appendChild(chip);
  if(option.guidance){
    const g=document.createElement('p');g.className='nutrition-guidance';g.textContent=option.guidance;
    li.appendChild(g);
  }
  if(Array.isArray(option.swaps)&&option.swaps.length>0){
    const box=document.createElement('div');box.className='nutrition-swaps';
    option.swaps.forEach(s=>{
      const sp=document.createElement('span');sp.className='nutrition-swap';
      sp.textContent='可换：'+(s.name||'')+'（'+nutritionAllergenText(s.allergens,labels)+'）';
      box.appendChild(sp);
    });
    li.appendChild(box);
  }
  return li;
}
function nutritionCardDom(card,payload){
  const sec=document.createElement('section');sec.className='nutrition-card';
  sec.id='nutritionCard-'+card.timing;sec.setAttribute('data-timing',card.timing);
  const h=document.createElement('h3');h.className='nutrition-card-title';
  h.textContent=nutritionTimingLabel(card.timing)+' · '+(card.title||'');sec.appendChild(h);
  const sum=document.createElement('p');sum.className='nutrition-summary';
  sum.textContent=card.summary||'';sec.appendChild(sum);
  const applies=document.createElement('p');applies.className='nutrition-applies';
  applies.textContent='适用条件：'+(card.applies_to||'');sec.appendChild(applies);
  const options=Array.isArray(card.options)?card.options:[];
  const alternatives=Array.isArray(card.compatible_swaps)?card.compatible_swaps:[];
  if(options.length===0 && alternatives.length===0){
    const empty=document.createElement('p');empty.className='nutrition-empty';
    empty.textContent='按当前偏好暂无可选选项；可在下方偏好设置调整过敏原/饮食倾向。';
    sec.appendChild(empty);
  }else if(options.length){
    const ul=document.createElement('ul');ul.className='nutrition-options';
    options.forEach(o=>ul.appendChild(nutritionOptionDom(o,payload.allergen_labels||{})));
    sec.appendChild(ul);
  }
  if(alternatives.length){
    const heading=document.createElement('h4');heading.textContent='符合当前偏好的替换食材';sec.appendChild(heading);
    const list=document.createElement('ul');
    alternatives.forEach(s=>{
      const li=document.createElement('li');
      li.textContent=s.name+'（过敏原：'+(s.allergens.length?nutritionAllergenText(s.allergens,payload.allergen_labels):'未标注常见过敏原，请核对包装')+'）';list.appendChild(li);
    });
    sec.appendChild(list);
  }
  const refs=document.createElement('div');refs.className='nutrition-refs';
  refs.textContent='引用：'+nutritionRefLine(card.references,payload.references);
  sec.appendChild(refs);
  const stop=document.createElement('p');stop.className='nutrition-stop';
  stop.textContent=card.stop_notice||'';sec.appendChild(stop);
  const rev=document.createElement('span');rev.className='nutrition-review';
  rev.textContent='复核版本：'+(card.review_version||'');sec.appendChild(rev);
  return sec;
}
function nutritionPrefDom(payload,guarded){
  const pref=payload.pref||{};
  const excluded=new Set(Array.isArray(pref.allergens_exclude)?pref.allergens_exclude:[]);
  const labels=payload.allergen_labels||{};
  const sec=document.createElement('section');sec.className='nutrition-pref';sec.id='nutritionPref';
  const h=document.createElement('h3');h.textContent='本人偏好（仅本人可见）';sec.appendChild(h);
  const aRow=document.createElement('div');aRow.className='nutrition-pref-row';
  const aLab=document.createElement('span');aLab.className='nutrition-pref-label';aLab.textContent='排除过敏原';
  aRow.appendChild(aLab);
  Object.keys(labels).forEach(code=>{
    const wrap=document.createElement('label');
    const cb=document.createElement('input');cb.type='checkbox';cb.className='nutrition-allergen-check';
    cb.value=code;cb.checked=excluded.has(code);
    wrap.appendChild(cb);
    wrap.appendChild(document.createTextNode(labels[code]||code));
    aRow.appendChild(wrap);
  });
  sec.appendChild(aRow);
  const dRow=document.createElement('div');dRow.className='nutrition-pref-row';
  const dLab=document.createElement('span');dLab.className='nutrition-pref-label';dLab.textContent='饮食倾向';
  dRow.appendChild(dLab);
  const dietSel=document.createElement('select');dietSel.id='nutritionDiet';
  [['omnivore','杂食'],['vegetarian','素食（含蛋奶）'],['vegan','纯素']].forEach(([v,t])=>{
    const o=document.createElement('option');o.value=v;o.textContent=t;
    if((pref.diet_pattern||'omnivore')===v)o.selected=true;dietSel.appendChild(o);
  });
  dRow.appendChild(dietSel);sec.appendChild(dRow);
  const cRow=document.createElement('div');cRow.className='nutrition-pref-row';
  const cLab=document.createElement('span');cLab.className='nutrition-pref-label';cLab.textContent='气候';
  cRow.appendChild(cLab);
  const climateSel=document.createElement('select');climateSel.id='nutritionClimate';
  [['temperate','温和'],['hot_humid','湿热'],['cold','寒冷']].forEach(([v,t])=>{
    const o=document.createElement('option');o.value=v;o.textContent=t;
    if((pref.climate_hint||'temperate')===v)o.selected=true;climateSel.appendChild(o);
  });
  cRow.appendChild(climateSel);sec.appendChild(cRow);
  const save=document.createElement('button');save.type='button';save.className='nutrition-pref-save';
  save.id='nutritionPrefSave';save.textContent='保存偏好';
  const status=document.createElement('p');status.className='nutrition-pref-status';
  status.id='nutritionPrefStatus';status.setAttribute('aria-live','polite');
  save.onclick=guarded(async()=>{
    save.disabled=true;status.textContent='保存中…';
    try{
      const checks=[...sec.querySelectorAll('.nutrition-allergen-check')].filter(c=>c.checked).map(c=>c.value);
      const resp=await apiFetch('/api/running/nutrition/pref',{method:'PUT',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({allergens_exclude:checks,diet_pattern:dietSel.value,climate_hint:climateSel.value})});
      const j=await resp.json().catch(()=>({}));
      if(!resp.ok){status.textContent=j.error||('保存失败（HTTP '+resp.status+'）');return;}
      await rmNutrition();
      const ns=document.getElementById('nutritionPrefStatus');
      if(ns)ns.textContent='偏好已保存';
    }catch(e){status.textContent=e.message||'保存失败';}
    finally{save.disabled=false;}
  });
  sec.appendChild(save);sec.appendChild(status);
  return sec;
}
function nutritionPanelDom(payload,guarded){
  const section=document.createElement('section');section.id='nutritionPanel';section.className='rm-panel nutrition-panel';
  const head=document.createElement('div');head.className='nutrition-head';
  const h2=document.createElement('h2');h2.textContent='长跑补给与饮水卡';head.appendChild(h2);
  const badge=document.createElement('span');badge.className='nutrition-badge';
  const excl=(payload.excluded_options!=null)?payload.excluded_options:0;
  badge.textContent=excl>0?('已按偏好排除 '+excl+' 项'):'全部选项可见';
  head.appendChild(badge);section.appendChild(head);
  const disc=document.createElement('p');disc.className='nutrition-disclaimer';
  disc.textContent=payload.disclaimer||'';section.appendChild(disc);
  (payload.cards||[]).forEach(c=>section.appendChild(nutritionCardDom(c,payload)));
  section.appendChild(nutritionPrefDom(payload,guarded));
  return section;
}
async function rmNutrition(){
  const mount=document.getElementById('nutritionMount');if(!mount)return;
  if(!rmModuleOn('nutrition_enabled')){rmModuleUnavailable(mount,'补给与饮水卡');return;}
  const tokenAtStart=localStorage.getItem('poserun_token');
  const guarded=fn=>async(...args)=>{
    if(localStorage.getItem('poserun_token')!==tokenAtStart)return;
    return fn(...args);
  };
  try{
    const resp=await apiFetch('/api/running/nutrition');
    if(localStorage.getItem('poserun_token')!==tokenAtStart)return;
    if(resp.status===404){rmModuleUnavailable(mount,'补给与饮水卡');return;}   // 旗标关或 owner 关闭：明确拒绝使用
    const j=await resp.json();
    if(localStorage.getItem('poserun_token')!==tokenAtStart)return;
    if(!resp.ok){mount.replaceChildren();return;}
    mount.replaceChildren(nutritionPanelDom(j,guarded));
  }catch(e){/* 网络错误：不渲染半成品，保持挂载点为空 */}
}

// Data loads only after common.js has verified the current session.
if(typeof module!=='undefined'&&module.exports){module.exports={rmActivityList,rmDetail,rmLapText,rmLapPaceText,rmLapHygieneClass,rmLapPaceTextHygiene,rmLapsPanelDom,rmRenderLaps,RM_LAP_COLUMNS,rmLapBackfillPendingText,rmLapBackfillText,rmLapBackfillPanelDom,rmLapBackfillMount,RM_LAP_BACKFILL_PANEL,RM_LAP_BACKFILL_PENDING,RM_LAP_BACKFILL_RUN,RM_LAP_BACKFILL_STATUS,rmWeekly,weeklyDistanceText,weeklyMetricsRows,weeklyPaceText,weeklyActivityDistance,weeklyChartBars,weeklyChartCaption,weeklyChartSvg,weeklyChartDom,weeklyPanelDom,rmPlanPanel,planDayText,planStatusText,planVolumeLine,planDiffLines,planWeekRows,PLAN_DAY_LABELS,PLAN_DAY_NAMES,garminJobLine,garminJobDoneText,garminFailureLines,fitFailureAdvice,RM_FIT_ADVICE,RM_CRC_TOLERANT_NOTE,rmCrcTolerantSuffix,GARMIN_JOB_STATUS_TEXT,rmGarminZipFlag,rmStartGarminZipPoll,rmStopGarminZipPoll,rmVideoLibrary,rmModuleUnavailable,videoCatalogDom,videoPlayerDom,videoCatalogItems,videoAngleLabel,videoStatusText,videoCategoryPath,videoItemText,videoLicenseLine,videoRateLabel,VIDEO_ANGLE_LABELS,VIDEO_RATES,rmNutrition,nutritionPanelDom,nutritionCardDom,nutritionOptionDom,nutritionPrefDom,nutritionTimingLabel,nutritionDietLabel,nutritionClimateLabel,nutritionAllergenText,nutritionRefLine,SHARE_CARD_NOTICE,shareCardSourceLabel,shareCardFilename,shareCardAltText,shareCardEntryDom,shareCardPreviewDom,rmWireShareCard,rmModuleOn,rmSetModules};}
