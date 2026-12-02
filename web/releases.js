'use strict';

{
  const tab = document.getElementById('releases-tab');
  const page = document.getElementById('releases');
  const status = document.getElementById('release-status');
  const kinds = ['server', 'windows'];
  const element = (kind, name) => document.getElementById(`${kind}-release-${name}`);
  let snapshot = {};
  let busy = false;
  let awaiting = false;

  function message(text) {
    status.textContent = text;
    status.hidden = !text;
  }

  function render() {
    const upgrading = ['requested', 'updating', 'rollback'].includes(snapshot.phase);
    for (const kind of kinds) {
      const active = snapshot[`${kind}_active`];
      const staged = snapshot[`${kind}_staged`];
      const available = staged && active?.sha256 !== staged.sha256;
      element(kind, 'version').textContent = [active ? `当前 ${active.version}` : '尚未发布',
        available ? `候选 ${staged.version}` : ''].filter(Boolean).join(' · ');
      element(kind, 'upload').querySelector('button[type="submit"]').disabled = busy || upgrading;
      element(kind, 'apply').disabled = busy || upgrading || !available;
    }
  }

  async function request(path, options) {
    const response = await fetch(`/api/releases${path}`, options);
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || '请求未完成');
    return result;
  }

  async function refresh(showStatus = false) {
    try {
      const result = await request('');
      tab.hidden = !result.enabled;
      snapshot = result;
      if (showStatus || awaiting) message(snapshot.detail || '');
      awaiting = ['requested', 'updating', 'rollback'].includes(result.phase);
      render();
    } catch {
      if (awaiting) message('正在等待服务器重新上线…');
      else if (showStatus) message('无法读取发布状态，请稍后重试。');
    }
  }

  async function mutate(action) {
    if (busy) return;
    busy = true;
    render();
    try { await action(); }
    catch (error) { message(error.message || '发布操作未完成。'); }
    finally { busy = false; render(); }
  }

  for (const kind of kinds) {
    const form = element(kind, 'upload');
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const file = form.elements.package.files[0];
      if (!file) return;
      mutate(async () => {
        message('正在上传并校验签名…');
        snapshot = await request(`/${kind}/stage`, {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: file});
        form.reset();
        message(`版本 ${snapshot[`${kind}_staged`].version} 已通过校验。`);
      });
    });
    element(kind, 'apply').addEventListener('click', () => {
      const candidate = snapshot[`${kind}_staged`];
      if (!candidate) return;
      const target = kind === 'server' ? `更新服务器到 ${candidate.version}？升级期间服务会短暂中断。`
        : `发布 Windows 客户端 ${candidate.version}？用户可在客户端确认升级。`;
      if (!window.confirm(target)) return;
      mutate(async () => {
        awaiting = kind === 'server';
        snapshot = await request(`/${kind}/apply`, {method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({sha256: candidate.sha256})});
        message(kind === 'server' ? snapshot.detail : `Windows 版 ${candidate.version} 已发布。`);
      });
    });
  }

  tab.addEventListener('click', () => refresh(true));
  refresh();
  window.setInterval(() => { if (!page.hidden && awaiting && !busy) refresh(); }, 1800);
}
