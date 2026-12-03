// Called by common.js once the signed-in owner is known.
async function onAuthReady() {
  const panel = document.getElementById('modulePanel');
  const controls = document.getElementById('moduleControls');
  const status = document.getElementById('moduleStatus');
  const labels = {share_card: '活动分享卡', export: '活动数据导出',
                  nutrition: '补给与饮水卡', video_library: '入门动作视频库',
                  zones: '心率与配速区间', track: '活动轨迹', training_plan: '训练计划草案'};
  controls.replaceChildren();
  panel.hidden = true;
  try {
    const response = await apiFetch('/api/running/modules', {cache: 'no-store'});
    if (!response.ok) throw new Error();
    const {modules} = await response.json();
    for (const [key, title] of Object.entries(labels)) {
      if (typeof modules[key] !== 'boolean') continue;
      const row = document.createElement('p');
      const label = document.createElement('label');
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.checked = modules[key];
      label.append(box, ' ' + title);
      row.append(label);
      controls.append(row);
      box.addEventListener('change', async () => {
        const checked = box.checked;
        box.disabled = true;
        try {
          const saved = await apiFetch('/api/running/modules/' + key, {method: 'PUT',
            headers: {'Content-Type': 'application/json'}, body: JSON.stringify({enabled: checked})});
          if (!saved.ok) throw new Error();
          status.textContent = title + (checked ? '已开启' : '已关闭');
        } catch {
          box.checked = !checked;
          status.textContent = '未能确认保存，请刷新后重试。';
        } finally { box.disabled = false; }
      });
    }
    panel.hidden = !controls.childElementCount;
  } catch {
    status.textContent = '模块设置加载失败，请刷新后重试。';
    panel.hidden = false;
  }
}
