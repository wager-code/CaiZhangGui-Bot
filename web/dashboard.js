'use strict';

const $ = (id) => document.getElementById(id);
const safe = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const two = (value) => String(value).padStart(2, '0');
const money = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 4});
const amount = (value) => value == null ? '—' : money.format(value);
const timestamps = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hour12:false});
const titles = {overview:'期次总览', review:'待核对', chats:'会话名单', rates:'赔率与映射'};
const periodFilter = $('period-filter');
const chatFilter = $('chat-filter');
const dialog = $('editor');
let state, editorMode, editingId, editorPeriod, submissionId, selectedRisk, sequence = 0;
let activeTab = 'overview';

function option(value, label, selected) {
  return `<option value="${safe(value)}"${String(value) === String(selected) ? ' selected' : ''}>${safe(label)}</option>`;
}

function table(headers, rows) {
  return `<div class="table-scroll"><table><thead><tr>${headers.map((h) => `<th scope="col">${safe(h)}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
}

function empty(message) { return `<p class="empty">${safe(message)}</p>`; }

async function api(path, payload) {
  const options = payload === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)};
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || '请求失败');
  return data;
}

function notify(message, status = '') {
  const notice = $('notice');
  notice.textContent = message;
  notice.hidden = !message;
  notice.dataset.error = String(status === 'error');
  notice.dataset.state = status;
}

async function refresh({period = periodFilter.value, chat = chatFilter.value, repaint = true} = {}) {
  const request = ++sequence;
  const query = new URLSearchParams();
  if (period) query.set('period', period);
  if (chat) query.set('chat', chat);
  const next = await api('/api/overview?' + query);
  if (request !== sequence) return;
  const unchanged = JSON.stringify(state) === JSON.stringify(next);
  state = next;
  if (repaint || !unchanged) render(chat);
}

function render(chat) {
  const {period, periods, chats, pending, draw, settlement, risk, orders, total} = state;
  periodFilter.innerHTML = periods.length ? periods.map((p) => option(p.id, `${state.regions[p.region]} · ${p.issue}`, period?.id)).join('') : option('', '尚未建期');
  chatFilter.innerHTML = option('', '全部会话', chat) + chats.map((c) => option(c.id, c.name, chat)).join('');
  const periodStatus = $('period-status');
  periodStatus.textContent = period?.open ? '收录中' : period ? '已截止' : '未建期';
  periodStatus.classList.toggle('closed', !period?.open);
  document.querySelector('[data-action="close-period"]').hidden = !period?.open;
  document.querySelector('[data-action="image"]').disabled = !draw || !orders.length;
  $('review-count').textContent = pending.length ? String(pending.length) + (pending.length === 100 ? '+' : '') : '';
  renderDraw(period, draw);

  const figures = [['统计金额', total], ['入账笔数', orders.length], ['中奖赔付', settlement?.total.payout], ['返水', settlement?.total.rebate], ['本期净额', settlement?.total.net]];
  $('metrics').innerHTML = figures.map(([label, value]) => `<div><dt>${label}</dt><dd class="${Number(value) < 0 ? 'negative' : ''}">${amount(value)}</dd></div>`).join('');
  $('entries-meta').textContent = draw ? '点击原文查看命中的玩法和金额' : '录入开奖后显示命中与赔付';
  const lines = new Map();
  for (const hit of settlement?.lines ?? []) {
    if (!hit.hit) continue;
    if (!lines.has(hit.order_id)) lines.set(hit.order_id, []);
    lines.get(hit.order_id).push(hit);
  }
  const hitsText = (hits) => hits.map((hit) => `${playName(hit.key)} ${numbersText(hit.content)} · ${amount(hit.amount)} × ${safe(hit.odds)} = ${amount(hit.payout)}`).join('<br>');
  $('entries').innerHTML = orders.length ? table(['来源 / 原文', '统计金额', '命中及赔付'], orders.map((o) => {
    const hits = lines.get(o.id) || [];
    const summary = o.corrected || o.body;
    return `<tr><td><strong>${safe(o.name)}</strong><span class="metadata">${safe(o.client_name)} · ${timestamps.format(new Date(o.received_at))} · #${o.message_id}${o.receipt ? ` · ${safe(o.receipt)}` : ''}</span><details><summary class="text-block">${safe(summary.split('\n')[0].slice(0, 42))}${summary.length > 42 || summary.includes('\n') ? '…' : ''}</summary><div class="text-block">${safe(o.body)}</div>${o.corrected ? `<p class="metadata text-block">核对后 ${safe(o.corrected)}</p>` : ''}</details></td><td class="money align-right">${amount(o.amount)}</td><td>${hits.length ? hitsText(hits) : '<span class="muted">' + (draw ? '未中' : '待开奖') + '</span>'}</td></tr>`;
  })) : empty(period ? '该期暂无入账记录。' : '先新建期号，并在会话名单中启用需要统计的好友或群。');
  renderRisk(risk);
  renderLists();
}

function playName(id) {
  return safe(state.rates.find((rate) => rate.id === id)?.name || id);
}

function numbersText(values) {
  return safe(values.map((value) => typeof value === 'number' ? two(value) : value).join(' · '));
}

function renderDraw(period, draw) {
  if (!period) {
    $('draw-strip').innerHTML = '<div class="draw-copy"><h2>开奖</h2><p>创建期号后可同步结果或人工录入。</p></div>';
    return;
  }
  const source = state.sources[period.region];
  let metadata = draw ? `${draw.draw_date} · ${draw.source}` : (source.configured ? source.description : '尚未配置在线数据源');
  if (!draw && state.auto_draw && ['Macau', 'HK'].includes(period.region) && source.configured) {
    const check = state.draw_check;
    const mode = period.region === 'Macau' ? '双源核对' : source.description;
    metadata = check ? `${timestamps.format(new Date(check.checked_at))} · ${check.problem}` : `当前期号自动检查 · ${mode}`;
  }
  const waveClass = { 红: ' red-wave', 蓝: ' blue-wave', 绿: ' green-wave' };
  const balls = (draw?.numbers ?? []).map((n, i) => `${i === 6 ? '<span class="ball-plus" aria-hidden="true">+</span>' : ''}<span class="ball${waveClass[draw.waves?.[i]] ?? ''}${i === 6 ? ' extra' : ''}"${i === 6 ? ` aria-label="特码 ${two(n)}"` : ''}>${two(n)}</span>`).join('');
  $('draw-strip').innerHTML = `<div class="draw-copy"><h2>${draw ? '开奖结果' : '待开奖'}</h2><p>${safe(metadata)}${source.reference && !draw ? ` · <a href="${safe(source.reference)}" target="_blank" rel="noreferrer">查开奖</a>` : ''}</p></div>${balls ? `<div class="balls">${balls}</div>` : '<div class="draw-actions"><button data-action="manual-draw">手动录入</button><button data-action="sync-draw" ' + (source.configured ? '' : 'disabled') + '>同步开奖</button></div>'}`;
}

function renderRisk(risk) {
  $('risk-scope').textContent = risk.scope;
  if (!risk.worst) { $('risk').innerHTML = empty('该范围暂无特码金额。'); return; }
  const focus = risk.numbers.find((row) => row.number === selectedRisk) || risk.worst;
  selectedRisk = focus.number;
  $('risk').innerHTML = `<p class="risk-peak"><span>最差情景 · 特码 ${two(risk.worst.number)}</span><strong class="money${Number(risk.worst.net) < 0 ? ' negative' : ''}">${amount(risk.worst.net)}</strong></p><div class="risk-grid">${risk.numbers.map((row) => `<button type="button" data-action="risk" data-id="${row.number}" data-level="${Number(row.net) < 0 ? 'danger' : Number(row.amount) ? 'positive' : 'empty'}" aria-label="号码 ${two(row.number)}，净额 ${row.net}" aria-pressed="${row === focus}">${two(row.number)}</button>`).join('')}</div><p class="risk-focus">特码 <strong class="money">${two(focus.number)}</strong> · 金额 ${amount(focus.amount)} · 赔付 ${amount(focus.payout)} · 净额 ${amount(focus.net)}</p>`;
}

function renderLists() {
  const {pending, chats} = state;
  $('pending').innerHTML = pending.length ? table(['会话 / 发送者', '原文', '待核对原因', '操作'], pending.map((m) => `<tr><td>${safe(m.name)}<span class="metadata">${safe(m.sender)}</span></td><td class="text-block">${safe(m.body)}${m.corrected ? `<p class="metadata text-block">上次核对 ${safe(m.corrected)}</p>` : ''}</td><td>${safe(m.reason)}</td><td><button type="button" data-action="review" data-id="${m.id}">核对</button></td></tr>`)) : empty('没有待核对的消息。');
  $('chat-list').innerHTML = chats.length ? table(['会话', '类型', '默认地区', '微信标识', '状态 / 回执', '操作'], chats.map((c) => `<tr><td><strong>${safe(c.name)}</strong></td><td>${c.kind === 'group' ? '群聊' : '好友'}</td><td>${state.regions[c.region]}</td><td class="text-block">${safe(c.wechat_id || '仅手动录入')}</td><td>${c.enabled ? '已启用' : '已停用'} · ${c.reply ? '回执开启' : '回执关闭'}</td><td><button type="button" data-action="chat" data-id="${c.id}">编辑</button></td></tr>`)) : empty('尚未添加会话。新会话默认停用。');
}

function renderRates() {
  $('rate-source').textContent = `全局默认费率 · ${state.parameter_source} · 已入账记录使用当时的参数`;
  $('rates-form').elements.cycle.value = state.zodiac_cycle;
  $('rate-list').innerHTML = table(['玩法', '赔率（含本金）', '返水 %'], state.rates.map((r) => {
    const odds = r.id === 'std'
      ? `<select aria-label="特码默认赔率" name="odds:std">${option('46', '46 倍', r.odds)}${option('47', '47 倍', r.odds)}</select>`
      : `<input aria-label="${safe(r.name)}赔率" name="odds:${safe(r.id)}" value="${safe(r.odds)}" inputmode="decimal" required>`;
    return `<tr><td>${safe(r.name)}</td><td>${odds}</td><td><input aria-label="${safe(r.name)}返水" name="rebate:${safe(r.id)}" value="${safe(r.rebate)}" inputmode="decimal" required></td></tr>`;
  }));
}

function regions(selected = 'Macau') {
  return Object.entries(state.regions).map(([value, text]) => option(value, text, selected)).join('');
}

function openEditor(mode, id) {
  if (!state) return;
  const current = state.period;
  const enabled = state.chats.filter((c) => c.enabled);
  const c = state.chats.find((chat) => chat.id === id);
  const m = state.pending.find((message) => message.id === id);
  if (mode === 'message' && (!enabled.length || !state.periods.some((p) => p.open))) {
    notify('请先新建期号，并在会话名单中添加及启用会话。', 'error');
    return;
  }
  const periodName = `${state.regions[current?.region] || ''} ${safe(current?.issue)}`;
  const edits = {
    period: ['新建期号', `<label>地区<select name="region">${regions(current?.region)}</select></label><label>期号<input name="issue" maxlength="48" required placeholder="新澳 2026327，香港 26/109"></label><label>开奖日期（可选）<input name="date" type="date"></label>`],
    chat: [c ? '编辑会话' : '添加会话', `<label>好友备注或群名<input name="name" maxlength="100" value="${safe(c?.name)}" required></label><label>会话类型<select name="kind">${option('group','群聊',c?.kind)}${option('friend','好友',c?.kind)}</select></label><label>默认地区<select name="region">${regions(c?.region)}</select></label><label>微信会话标识（连接器使用）<input name="wechat_id" maxlength="120" value="${safe(c?.wechat_id)}" placeholder="群聊以 @chatroom 结尾"></label><label>允许查报表的微信用户标识<input name="operator_id" maxlength="120" value="${safe(c?.operator_id)}"></label><label>费率代理微信标识（仅群聊）<input name="rate_editor_id" maxlength="120" value="${safe(c?.rate_editor_id)}" placeholder="留空则关闭群内改费率"></label><label class="check"><input name="enabled" type="checkbox" ${c?.enabled ? 'checked' : ''}>启用收录</label><label class="check"><input name="reply" type="checkbox" ${c?.reply ? 'checked' : ''}>允许自动回执和群指令</label>`],
    message: ['手动录入消息', `<label>会话<select name="chat_id">${enabled.map((v) => option(v.id, v.name, chatFilter.value)).join('')}</select></label><label>发送者<input name="sender" maxlength="120" required></label><label>消息原文<textarea name="body" maxlength="20000" required></textarea></label>`],
    review: ['核对消息', `<p class="text-block">${safe(m?.reason)}</p><label>核对后的文本<textarea name="body" maxlength="20000" required>${safe(m?.corrected || m?.body)}</textarea></label>`],
    'manual-draw': ['人工录入开奖', `<p>${periodName} · 保存后截止该期收录。</p><label>开奖日期<input name="date" type="date" value="${safe(current?.draw_date)}" required></label><label>七个号码（最后一位为特码）<input name="numbers" required placeholder="21 49 07 41 46 36 45"></label>`],
    'sync-draw': ['同步开奖', `<p>${periodName} · 仅在数据源返回同一期号时保存，保存后截止该期收录。</p>`],
    'close-period': ['截止收录', `<p>${periodName} · 截止后保留已入账记录，新的消息不可写入本期。</p>`],
  };
  if (!edits[mode]) return;
  editorMode = mode;
  editingId = id;
  editorPeriod = current?.id;
  submissionId = mode === 'message' ? crypto.randomUUID() : null;
  const [title, html] = edits[mode];
  $('editor-title').textContent = title;
  $('editor-fields').innerHTML = html;
  $('editor-error').hidden = true;
  $('editor-submit').textContent = mode === 'sync-draw' ? '同步并保存' : (mode === 'close-period' ? '确认截止' : '保存');
  dialog.showModal();
}

async function saveEditor(event) {
  event.preventDefault();
  const values = Object.fromEntries(new FormData(event.currentTarget));
  const mode = editorMode;
  const routes = {period:'/api/periods', chat:'/api/chats', message:'/api/messages', review:'/api/review', 'manual-draw':'/api/draws', 'sync-draw':'/api/draws/sync', 'close-period':'/api/periods/close'};
  if (mode === 'chat') Object.assign(values, {id:editingId, enabled:values.enabled === 'on', reply:values.reply === 'on'});
  if (mode === 'review') values.id = editingId;
  if (mode === 'message') values.submission_id = submissionId;
  if (mode.endsWith('draw') || mode === 'close-period') values.period_id = editorPeriod;
  if (mode === 'manual-draw') {
    const raw = values.numbers.trim();
    values.numbers = /^\d{1,2}(?:[. ,，、\-]+\d{1,2}){6}$/.test(raw) ? raw.match(/\d+/g).map(Number) : [];
  }
  const submit = $('editor-submit');
  const buttonText = submit.textContent;
  submit.disabled = true;
  submit.textContent = mode === 'sync-draw' ? '获取中…' : '保存中…';
  try {
    const result = await api(routes[mode], values);
    dialog.close();
    notify(result.duplicate ? '该消息已处理。' : (result.status === 'review' ? `已保留待核对 · ${result.reason}` : (result.amount ? `已入账 · ${amount(result.amount)}` : '已保存')), result.status);
    await refresh({period:mode === 'period' ? result.id : periodFilter.value});
  } catch (error) {
    if (dialog.open) {
      $('editor-error').textContent = error.message;
      $('editor-error').hidden = false;
    } else notify(error.message, 'error');
  } finally {
    submit.disabled = false;
    submit.textContent = buttonText;
  }
}

function reportCanvas(page) {
  const canvas = document.createElement('canvas');
  canvas.width = page.width;
  canvas.height = page.height;
  const ctx = canvas.getContext('2d');
  for (const [type, ...args] of page.ops) {
    if (type === 'box') {
      const [x, y, width, height, fill, radius, border] = args;
      ctx.beginPath();
      ctx.roundRect(x, y, width, height, radius);
      if (fill) { ctx.fillStyle = fill; ctx.fill(); }
      if (border) { ctx.strokeStyle = border; ctx.stroke(); }
    } else if (type === 'line') {
      const [x1, y1, x2, y2, color] = args;
      ctx.beginPath();
      ctx.strokeStyle = color;
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    } else {
      const [x, y, label, size, color, bold, align, limit] = args;
      const face = `"Microsoft YaHei", "PingFang SC", sans-serif`;
      const weight = bold ? 'bold' : 'normal';
      ctx.font = `${weight} ${size}px ${face}`;
      const width = ctx.measureText(label).width;
      if (width > limit) ctx.font = `${weight} ${Math.max(8, Math.floor(size * limit / width))}px ${face}`;
      ctx.fillStyle = color;
      ctx.textAlign = align;
      ctx.textBaseline = 'middle';
      ctx.fillText(label, x, y);
    }
  }
  return canvas;
}

async function downloadReport(control) {
  const {draw, orders, period} = state;
  if (!draw || !orders.length) return;
  const query = new URLSearchParams({period: period.id});
  if (chatFilter.value) query.set('chat', chatFilter.value);
  control.disabled = true;
  try {
    const {pages} = await api(`/api/report?${query}`);
    for (const [i, page] of pages.entries()) {
      const canvas = reportCanvas(page);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'));
      if (!blob) throw new Error('图片生成失败。');
      const link = document.createElement('a');
      link.download = `SixCount-${period.region}-${period.issue.replaceAll('/', '-')}-${i + 1}.png`;
      link.href = URL.createObjectURL(blob);
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    }
  } catch (error) { notify(error.message, 'error'); }
  finally { control.disabled = !state.draw || !state.orders.length; }
}

document.addEventListener('click', (event) => {
  const control = event.target.closest('button[data-action],button[data-tab]');
  if (!control || control.disabled) return;
  const {tab, action, id} = control.dataset;
  if (tab) {
    activeTab = tab;
    for (const key of Object.keys(titles)) $(key).hidden = key !== tab;
    document.querySelectorAll('nav button').forEach((button) => button.removeAttribute('aria-current'));
    control.setAttribute('aria-current', 'page');
    $('page-title').textContent = titles[tab];
    if (tab === 'rates' && state) renderRates();
  } else if (action === 'dismiss') { if (!$('editor-submit').disabled) dialog.close(); }
  else if (action === 'image') downloadReport(control);
  else if (action === 'risk') {
    selectedRisk = Number(id);
    renderRisk(state.risk);
    document.querySelector(`#risk button[data-id="${selectedRisk}"]`).focus();
  } else openEditor(action, id ? Number(id) : undefined);
});

periodFilter.addEventListener('change', () => { selectedRisk = undefined; refresh().catch((e) => notify(e.message, 'error')); });
chatFilter.addEventListener('change', () => { selectedRisk = undefined; refresh().catch((e) => notify(e.message, 'error')); });
$('editor-form').addEventListener('submit', saveEditor);
dialog.addEventListener('cancel', (event) => { if ($('editor-submit').disabled) event.preventDefault(); });
$('rates-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const inputs = new FormData(event.currentTarget);
  const rates = Object.fromEntries(state.rates.map((r) => [r.id, {odds:inputs.get(`odds:${r.id}`), rebate:inputs.get(`rebate:${r.id}`)}]));
  const submit = event.submitter;
  submit.disabled = true;
  try {
    await api('/api/rates', {rates, cycle:inputs.get('cycle')});
    await refresh();
    renderRates();
    notify('新入账默认参数已保存。');
  } catch (error) { notify(error.message, 'error'); }
  finally { submit.disabled = false; }
});
refresh().catch((error) => notify(error.message, 'error'));
setInterval(() => {
  if (!document.hidden && !dialog.open && activeTab !== 'rates') refresh({repaint:false}).catch((e) => notify(e.message, 'error'));
}, 6000);
