'use strict';

const $ = (id) => document.getElementById(id);
const safe = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const two = (value) => String(value).padStart(2, '0');
const money = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 4});
const amount = (value) => value == null ? '—' : money.format(value);
const fixedMoney = new Intl.NumberFormat('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:2});
const currency = (value) => value == null ? '—' : fixedMoney.format(value);
const signedMoney = new Intl.NumberFormat('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:2, signDisplay:'exceptZero'});
const wholeMoney = new Intl.NumberFormat('zh-CN', {maximumFractionDigits:0, signDisplay:'exceptZero'});
const conciseMoney = new Intl.NumberFormat('en', {notation:'compact', maximumFractionDigits:1, signDisplay:'exceptZero'});
const tone = (value) => Number(value) < 0 ? 'loss' : Number(value) > 0 ? 'gain' : 'even';
const waveClasses = {红:'red-wave', 蓝:'blue-wave', 绿:'green-wave'};
const timestamps = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hour12:false});
const workspaceTimestamps = new Intl.DateTimeFormat('zh-CN', {...timestamps.resolvedOptions(), second:'2-digit'});
const titles = {overview:'期次总览', 'order-search':'查单', review:'待核对', chats:'会话名单', connections:'运行与回执', rates:'赔率与映射'};
const contexts = {
  'order-search':'按会话、发送者、原文或单号检索历史账单。',
  review:'核对微信原文与识别结果，再决定是否写入原账期。',
  chats:'管理参与收录和自动回复的微信群与好友。',
  connections:'检查收录状态、最近消息和回执发送结果。',
  rates:'维护新入账的默认赔率、返水和生肖映射。'
};
const connectionLabels = {online:'收录在线', client_offline:'电脑微信未运行', stopped:'连接器未运行',
  checking:'正在检查', reconnecting:'等待重连', read_error:'读取失败', timeout:'读库超时', disabled:'已停用', unbound:'未绑定'};
const orderLabels = {posted:'已入账', review:'待核对', void:'已撤单'};
const replyLabels = {queued:'待发送', sending:'发送中', unknown:'待核对', sent:'已确认', cancelled:'已取消'};
const replyActions = {confirm:'确认已送达', retry:'核对后重试', cancel:'停止发送'};
const workspaceState = {
  'order-search':{endpoint:'/api/orders', request:0},
  connections:{endpoint:'/api/connections', request:0}
};
const periodFilter = $('period-filter');
const chatFilter = $('chat-filter');
const dialog = $('editor');
const chatRatesDialog = $('chat-rates-dialog');
let state, editorMode, editingId, editingRevision, editingReply, editorPeriod, submissionId, selectedRisk, sequence = 0;
let activeTab = 'overview';
let overviewHealth, entriesExpanded = false;
let riskView = 'grid';
let chatRatesRequest = 0;
const initialPeriod = new URLSearchParams(location.search).get('period') || '';

function option(value, label, selected) {
  return `<option value="${safe(value)}"${String(value) === String(selected) ? ' selected' : ''}>${safe(label)}</option>`;
}

function table(headers, rows) {
  return `<div class="table-scroll"><table><thead><tr>${headers.map((h) => `<th scope="col">${safe(h)}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
}

function empty(message) { return `<p class="empty">${safe(message)}</p>`; }

function icon(name) {
  return `<svg class="icon" aria-hidden="true"><use href="#icon-${name}"/></svg>`;
}

function renderContext() {
  const period = state?.period;
  $('page-context').textContent = activeTab === 'overview'
    ? (period ? [state.regions[period.region], `第 ${period.issue} 期`, period.draw_date].filter(Boolean).join('　/　') : '创建期号后即可开始收录。')
    : contexts[activeTab];
}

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
  periodStatus.textContent = period?.open ? '收录中' : draw ? '已结算' : period ? '已截止' : '未建期';
  periodStatus.classList.toggle('closed', !period?.open);
  const cutoffButton = document.querySelector('[data-action="period-cutoff"]');
  cutoffButton.hidden = !period?.open;
  cutoffButton.textContent = period?.cutoff_at ? `截止时间 ${timestamps.format(new Date(period.cutoff_at * 1000))}` : '设定截止时间';
  document.querySelector('[data-action="close-period"]').hidden = !period?.open;
  document.querySelector('[data-action="image"]').disabled = !draw || !orders.length;
  document.querySelector('[data-action="image-bet"]').disabled = !period;
  $('review-count').textContent = pending.length ? String(pending.length) + (pending.length === 100 ? '+' : '') : '';
  renderContext();
  renderDraw(period, draw);

  const figures = [['本期统计金额', total], ['入账笔数', orders.length], ['中奖赔付', settlement?.total.payout], ['返水', settlement?.total.rebate], ['本期净额', settlement?.total.net]];
  $('metrics').innerHTML = figures.map(([label, value], index) => `<div><dt>${label}</dt><dd class="${Number(value) < 0 ? 'negative' : ''}">${index === 1 ? amount(value) : currency(value)}</dd></div>`).join('');
  $('entries-meta').textContent = draw ? `共 ${orders.length} 笔 · 展开原文查看订单` : `共 ${orders.length} 笔 · 开奖后显示命中与赔付`;
  const lines = new Map();
  for (const hit of settlement?.lines ?? []) {
    if (!hit.hit) continue;
    if (!lines.has(hit.order_id)) lines.set(hit.order_id, []);
    lines.get(hit.order_id).push(hit);
  }
  const hitsText = (hits) => hits.map((hit) => `${playName(hit.key)} ${numbersText(hit.content)} · ${amount(hit.amount)} × ${safe(hit.odds)} = ${amount(hit.payout)}`).join('<br>');
  const visibleOrders = entriesExpanded ? orders : orders.slice(0, 7);
  $('entries-more').hidden = orders.length <= 7;
  const more = $('entries-more').querySelector('button');
  more.textContent = entriesExpanded ? '收起较早记录' : `展开全部 ${orders.length} 笔`;
  more.setAttribute('aria-expanded', String(entriesExpanded));
  $('entries').innerHTML = visibleOrders.length ? table(['来源 / 原文', '金额', '回执', '命中及赔付'], visibleOrders.map((o) => {
    const hits = lines.get(o.id) || [];
    const summary = o.corrected || o.body;
    const controls = o.editable ? `<div class="actions order-tools"><button type="button" data-action="amend" data-id="${o.message_id}">改单</button><button class="quiet" type="button" data-action="void" data-id="${o.message_id}">撤单</button></div>` : '';
    const receipt = o.receipt ? statusLabel(o.receipt.replace(/^回执/, ''), o.receipt.includes('待') ? 'warning' : 'normal') : '—';
    return `<tr><td><strong>${safe(o.name)}</strong><span class="metadata">${safe(o.client_name)} · ${timestamps.format(new Date(o.received_at))} · #${o.message_id}</span><details><summary class="text-block">${safe(summary.split('\n')[0].slice(0, 42))}${summary.length > 42 || summary.includes('\n') ? '…' : ''}</summary><div class="text-block">${safe(o.body)}</div>${o.corrected ? `<p class="metadata text-block">修正后 ${safe(o.corrected)}</p>` : ''}${controls}</details></td><td class="money align-right">${amount(o.amount)}</td><td>${receipt}</td><td>${hits.length ? hitsText(hits) : '<span class="muted">' + (draw ? '未中' : '待开奖') + '</span>'}</td></tr>`;
  })) : empty(period ? '该期暂无入账记录。' : '先新建期号，并在会话名单中启用需要统计的好友或群。');
  renderRisk(risk);
  renderAttention();
  renderLists();
  renderOrderHistory(state.order_changes);
}

function renderOrderHistory(changes) {
  $('order-history').hidden = !changes.length;
  $('order-history-rows').innerHTML = changes.length ? '<ul>' + changes.map((record) => {
    const after = record.after_order;
    const label = after ? `改单 · ${amount(record.before_order.total)} → ${amount(after.total)}` : `撤单 · ${amount(record.before_order.total)}`;
    return `<li><details><summary>#${record.message_id} · ${safe(record.name)} · ${label}</summary>
      <p class="metadata">${timestamps.format(new Date(record.changed_at))} · ${safe(record.reason)}</p>
      <div class="text-block">原录入 ${safe(record.before_order.text)}</div>
      ${after ? `<div class="text-block">修正后 ${safe(after.text)}</div>` : ''}</details></li>`;
  }).join('') + '</ul>' : '';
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
  const inspector = $('risk-inspector');
  inspector.hidden = !risk.worst;
  if (!risk.worst) {
    $('risk').innerHTML = empty('该范围暂无特码金额。');
    inspector.replaceChildren();
    return;
  }
  const focus = risk.numbers.find((row) => row.number === selectedRisk) || risk.worst;
  selectedRisk = focus.number;
  renderRiskWorkspace(risk, focus);
}

function riskBall(number) {
  const wave = state.number_waves[number - 1];
  return `<span class="risk-ball ${waveClasses[wave] ?? ''}" title="${safe(wave)}波">${two(number)}</span>`;
}

function riskButton(row, content, attributes = '') {
  const net = signedMoney.format(row.net);
  return `<button type="button" data-action="risk" data-id="${row.number}" aria-label="号码 ${two(row.number)}，净额 ${net}" aria-pressed="${row.number === selectedRisk}" ${attributes}>${content}</button>`;
}

function renderRiskWorkspace(risk, focus) {
  const limit = Math.max(1, ...risk.numbers.map((row) => Math.abs(Number(row.net))));
  const legend = '<div class="risk-legend"><span><i></i>亏损</span><span><i class="gain"></i>盈利</span><span><i class="even"></i>持平</span></div>';
  const views = `<div class="view-selector" role="group" aria-label="风险显示方式">
    <button type="button" data-action="risk-view" data-id="grid" aria-pressed="${riskView === 'grid'}">${icon('squares')}号码矩阵</button>
    <button type="button" data-action="risk-view" data-id="list" aria-pressed="${riskView === 'list'}">${icon('list')}按亏损排序</button></div>`;
  const display = riskView === 'grid' ? `<div class="risk-grid" aria-label="按号码查看风险">${risk.numbers.map((row) => {
    const net = Number(row.net);
    const band = Math.min(4, 1 + Math.floor(Math.abs(net) / limit * 4));
    const compact = Math.abs(net) >= 10000 ? conciseMoney.format(net) : wholeMoney.format(net);
    const exact = Math.abs(net) >= 10000 ? compact : signedMoney.format(net);
    const level = net < 0 ? 'danger' : net > 0 ? 'positive' : 'empty';
    return riskButton(row, `${riskBall(row.number)}<span class="cell-figure"><span class="full-value">${exact}</span><span class="short-value">${compact}</span></span>`, `class="risk-cell" data-level="${level}" data-band="${band}"`);
  }).join('')}</div>` : `<div class="risk-list">${table(['号码', '金额', '预计赔付', '预计净额'], [...risk.numbers].sort((a, b) => Number(a.net) - Number(b.net) || a.number - b.number).map((row) =>
    `<tr><td>${riskButton(row, riskBall(row.number))}</td><td class="money">${currency(row.amount)}</td><td class="money">${currency(row.payout)}</td><td class="money ${tone(row.net) === 'loss' ? 'negative' : ''}">${signedMoney.format(row.net)}</td></tr>`))}</div>`;
  const previousScroll = $('risk').querySelector('.risk-list')?.scrollTop;
  $('risk').innerHTML = `<div class="risk-tools">${legend}${views}</div>${display}
    <p class="risk-focus mobile-focus">特码 <strong class="money">${two(focus.number)}</strong> · 金额 ${currency(focus.amount)} · 赔付 ${currency(focus.payout)} · 净额 ${signedMoney.format(focus.net)}</p>`;
  if (riskView === 'list' && previousScroll) $('risk').querySelector('.risk-list').scrollTop = previousScroll;
  $('risk-inspector').innerHTML = `<section class="inspector" aria-labelledby="inspector-title">
      <div class="inspector-header"><h2 id="inspector-title">单号净额</h2>${riskBall(focus.number)}</div>
      <p class="inspector-net" data-tone="${tone(focus.net)}">${signedMoney.format(focus.net)}</p>
      <p class="inspector-caption">若开中特码 ${two(focus.number)} · ${Number(focus.net) < 0 ? '预计亏损' : Number(focus.net) > 0 ? '预计盈利' : '预计持平'}</p>
      <dl class="inspector-values"><div><dt>该号金额</dt><dd class="money">${currency(focus.amount)}</dd></div><div><dt>预计赔付</dt><dd class="money">${currency(focus.payout)}</dd></div></dl>
      <button type="button" class="inspector-worst" data-action="risk" data-id="${risk.worst.number}"><span>最低净额 · ${two(risk.worst.number)}</span><span class="money">${signedMoney.format(risk.worst.net)}</span>${icon('arrow')}</button>
      </section>`;
  $('risk-announcement').textContent = `特码 ${two(focus.number)}，金额 ${currency(focus.amount)}，预计赔付 ${currency(focus.payout)}，预计净额 ${signedMoney.format(focus.net)}`;
}

function renderAttention() {
  if (!state) return;
  const rows = overviewHealth?.chats || [];
  const held = rows.reduce((total, chat) => total + (chat.counts.unknown || 0), 0);
  const queued = rows.reduce((total, chat) => total + (chat.counts.queued || 0), 0);
  const available = rows.filter(chat => chat.enabled && chat.connection.state !== 'unbound');
  const online = available.filter(chat => chat.connection.state === 'online').length;
  const queue = [
    ['待核对消息', state.pending.length, 'review', state.pending.length > 0],
    ['回执待核对', overviewHealth ? held : '—', 'connections', held > 0, 'unknown'],
    ['回执待发送', overviewHealth ? queued : '—', 'connections', queued > 0, 'queued'],
    ['会话收录在线', overviewHealth ? `${online} / ${available.length}` : '—', 'connections', online < available.length]
  ];
  const container = $('attention');
  const signature = JSON.stringify(queue);
  if (container.dataset.values === signature) return;
  container.dataset.values = signature;
  container.innerHTML = queue.map(([label, value, tab, alert, filter]) =>
    `<button type="button" class="attention-row" data-tab="${tab}"${filter ? ` data-reply-filter="${filter}"` : ''}><span>${label}</span>
      <strong data-tone="${alert ? 'alert' : 'normal'}">${value}</strong><svg class="icon" aria-hidden="true"><use href="#icon-arrow"/></svg></button>`).join('');
}

async function loadOverviewHealth() {
  try {
    overviewHealth = await api('/api/connections?state=pending');
    renderAttention();
  } catch {
    overviewHealth = null;
    renderAttention();
  }
}

function renderLists() {
  const {pending, chats} = state;
  $('pending').innerHTML = pending.length ? table(['会话 / 发送者', '原文', '待核对原因', '操作'], pending.map((m) => `<tr><td>${safe(m.name)}<span class="metadata">${safe(m.sender)}</span></td><td class="text-block">${safe(m.body)}${m.corrected ? `<p class="metadata text-block">上次核对 ${safe(m.corrected)}</p>` : ''}</td><td>${safe(m.reason)}</td><td><button type="button" data-action="review" data-id="${m.id}">核对</button></td></tr>`)) : empty('没有待核对的消息。');
  $('chat-list').innerHTML = chats.length ? table(['会话', '类型', '默认地区', '微信标识', '状态 / 回执', '操作'], chats.map((c) => {
    const rates = c.kind === 'group' ? `<button type="button" class="quiet" data-action="chat-rates" data-id="${c.id}">查看费率</button>` : '';
    return `<tr><td><strong>${safe(c.name)}</strong></td><td>${c.kind === 'group' ? '群聊' : '好友'}</td><td>${state.regions[c.region]}</td><td class="text-block">${safe(c.wechat_id || '仅手动录入')}</td><td>${c.enabled ? '已启用' : '已停用'} · ${c.reply ? '回执开启' : '回执关闭'}</td><td><div class="actions chat-actions">${rates}<button type="button" data-action="chat" data-id="${c.id}">编辑</button></div></td></tr>`;
  })) : empty('尚未添加会话。新会话默认停用。');
}

async function openChatRates(id) {
  const chat = state.chats.find((item) => item.id === id && item.kind === 'group');
  if (!chat) return;
  const request = ++chatRatesRequest;
  const heading = $('chat-rates-title');
  const status = $('chat-rates-status');
  const list = $('chat-rates-list');
  heading.textContent = chat.name + ' · 群费率';
  status.textContent = '正在读取当前费率…';
  status.dataset.error = 'false';
  list.replaceChildren();
  chatRatesDialog.showModal();
  try {
    const data = await api('/api/chat-rates?' + new URLSearchParams({chat:id}));
    if (request !== chatRatesRequest || !chatRatesDialog.open) return;
    heading.textContent = data.name + ' · 群费率';
    const updated = data.updated_at ? ` · 更新于 ${workspaceTimestamps.format(new Date(data.updated_at))}` : '';
    status.textContent = data.source + updated;
    list.innerHTML = table(['玩法', '赔率（含本金）', '返水 %'], data.rates.map((rate) =>
      `<tr><td>${safe(rate.name)}</td><td class="money">${safe(rate.odds)}</td><td class="money">${safe(rate.rebate)}</td></tr>`));
  } catch (error) {
    if (request !== chatRatesRequest || !chatRatesDialog.open) return;
    status.dataset.error = 'true';
    status.textContent = `读取群费率失败 · ${error.message}`;
  }
}

function stamp(value) {
  if (value == null) return '—';
  return workspaceTimestamps.format(new Date(typeof value === 'number' ? value * 1000 : value));
}

function statusLabel(label, level = 'normal') {
  return `<span class="status workspace-status" data-level="${level}">${safe(label)}</span>`;
}

function orderText(order) {
  const summary = (order.corrected || order.body).split('\n')[0].slice(0, 46);
  return `<details><summary class="text-block">${safe(summary)}</summary><p class="text-block">${safe(order.body)}</p>
    ${order.corrected ? `<p class="text-block metadata">修正后 ${safe(order.corrected)}</p>` : ''}</details>`;
}

function renderSearch(data) {
  $('order-search-results').innerHTML = data.orders.length ? table(['单号 / 会话', '地区与期号', '订单原文', '状态'],
    data.orders.map(order => {
      const scopes = order.scopes.map(scope => `<span class="metadata">${safe(scope.region)} ${safe(scope.issue)} · ${amount(scope.amount)}</span>`).join('');
      return `<tr><td><strong>#${order.id} · ${safe(order.name)}</strong>
        <span class="metadata">${safe(order.sender)} · ${stamp(order.received_at)}</span></td>
        <td>${scopes || '—'}</td><td>${orderText(order)}</td><td>${statusLabel(orderLabels[order.status], order.status === 'review' ? 'warning' : 'normal')}
        ${order.reason || order.receipt ? `<span class="metadata">${safe(order.reason || order.receipt)}</span>` : ''}</td></tr>`;
    })) : empty('没有符合条件的订单。');
}

function renderConnections(data, previous) {
  $('connection-mode').textContent = data.listener_active
    ? (data.reply_enabled ? data.outbound || '已启用回执 · 等待发送连接' : '当前只收录消息')
    : '连接器未运行或状态已超时。';
  $('connection-results').innerHTML = data.chats.length ? table(['会话', '连接', '最近轮询 / 成功读库', '最近消息 / 入账', '回执积压'],
    data.chats.map(chat => {
      const conn = chat.connection;
      const level = ['client_offline','read_error','timeout','stopped'].includes(conn.state) ? 'danger'
        : ['checking','reconnecting','unbound','disabled'].includes(conn.state) ? 'warning' : 'normal';
      return `<tr><td><strong>${safe(chat.name)}</strong><span class="metadata">${chat.reply ? '允许回执' : '关闭回执'}</span></td>
        <td>${statusLabel(connectionLabels[conn.state], level)}</td>
        <td>${stamp(conn.polled_at)}<span class="metadata">${stamp(conn.read_at)}</span></td>
        <td>${stamp(conn.message_at)}<span class="metadata">${stamp(chat.last_recorded)}</span></td>
        <td>待发 ${chat.counts.queued || 0} · 核对 ${chat.counts.unknown || 0}
          ${chat.counts.sending ? `<span class="metadata">发送中 ${chat.counts.sending}</span>` : ''}</td></tr>`;
    })) : empty('请先在会话名单添加要收录的群或好友。');
  if (JSON.stringify(data.replies) === JSON.stringify(previous?.replies)) return;
  $('reply-results').innerHTML = data.replies.length ? table(['会话 / 回执', '内容', '状态', '操作'], data.replies.map(job => {
    const body = job.kind === 'lookup' ? ('查单' + (job.content ? ' #' + job.content : ' · 无匹配记录')) : job.content;
    const actionNames = job.state === 'unknown' ? (job.eligible ? ['confirm', 'retry', 'cancel'] : ['confirm', 'cancel'])
      : job.state === 'queued' ? ['cancel'] : [];
    const audit = (job.actions || []).map(record => `<li>${safe(replyActions[record.action])} · ${stamp(record.changed_at)}
      <span class="metadata text-block">${safe(record.reason)}</span></li>`).join('');
    return `<tr><td><strong>${safe(job.chat_name)}</strong><span class="metadata">回执 #${job.id}${job.message_id ? ' · 订单 #' + job.message_id : ''}</span></td>
      <td><details><summary class="text-block">${safe(body.split('\n')[0].slice(0, 45))}</summary><p class="text-block">${safe(body)}</p></details>
        ${audit ? `<details><summary>处理记录</summary><ul>${audit}</ul></details>` : ''}</td>
      <td>${statusLabel(replyLabels[job.state], job.state === 'unknown' ? 'warning' : 'normal')}<span class="metadata">${stamp(job.changed_at)}</span>
        ${job.problem ? `<span class="metadata text-block">${safe(job.problem)}</span>` : ''}
        ${!job.eligible && ['queued','unknown'].includes(job.state) ? '<span class="metadata">当前会话或权限不可发送</span>' : ''}</td>
      <td><div class="actions reply-actions">${actionNames.map(action => `<button type="button" data-action="review-reply" data-id="${job.id}" data-choice="${action}">${safe(replyActions[action])}</button>`).join('')}</div></td></tr>`;
  })) : empty('当前筛选下没有回执。');
}

async function loadWorkspace(name, before = null) {
  const context = workspaceState[name];
  const request = ++context.request;
  const form = $(name + '-filters');
  const query = new URLSearchParams(new FormData(form));
  if (before) query.set('before', before);
  const data = await api(context.endpoint + '?' + query);
  if (request !== context.request) return;
  const chat = form.elements.chat;
  chat.innerHTML = option('', '全部会话', chat.value) + data.chats.map(row => option(row.id, row.name, chat.value)).join('');
  if (name === 'connections') renderConnections(data, context.data);
  else renderSearch(data);
  context.data = data;
  context.before = before;
  const pages = $(name + '-pages');
  pages.hidden = !before && !data.next_before;
  pages.querySelector('[data-page="first"]').disabled = !before;
  pages.querySelector('[data-page="older"]').disabled = !data.next_before;
}

function reloadWorkspace(name, before = null) {
  return loadWorkspace(name, before).catch(error => notify(error.message, 'error'));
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

function cutoffField(timestamp) {
  const value = timestamp ? new Date((timestamp + 8 * 3600) * 1000).toISOString().slice(0, 16) : '';
  return `<label>截止时间（北京时间，可选）<input type="datetime-local" name="cutoff" value="${value}"></label>`;
}

function openEditor(mode, id) {
  if (!state) return;
  const current = state.period;
  const enabled = state.chats.filter((c) => c.enabled);
  const c = state.chats.find((chat) => chat.id === id);
  const m = state.pending.find((message) => message.id === id);
  const order = state.orders.find((row) => row.message_id === id);
  if ((mode === 'amend' || mode === 'void') && !order?.editable) return;
  if (mode === 'message' && (!enabled.length || !state.periods.some((p) => p.open))) {
    notify('请先新建期号，并在会话名单中添加及启用会话。', 'error');
    return;
  }
  const periodName = `${state.regions[current?.region] || ''} ${safe(current?.issue)}`;
  const orderReason = '<label>操作原因<input name="reason" maxlength="240" required></label>';
  const edits = {
    period: ['新建期号', `<label>地区<select name="region">${regions(current?.region)}</select></label><label>期号<input name="issue" maxlength="48" required placeholder="新澳 2026327，香港 26/109"></label><label>开奖日期（可选）<input name="date" type="date"></label>${cutoffField()}`],
    'period-cutoff': ['设定截止时间', `<p>${periodName} · 到时停止收录，留空可取消定时截止。</p>${cutoffField(current?.cutoff_at)}`],
    chat: [c ? '编辑会话' : '添加会话', `<label>好友备注或群名<input name="name" maxlength="100" value="${safe(c?.name)}" required></label><label>会话类型<select name="kind">${option('group','群聊',c?.kind)}${option('friend','好友',c?.kind)}</select></label><label>默认地区<select name="region">${regions(c?.region)}</select></label><label>微信会话标识（连接器使用）<input name="wechat_id" maxlength="120" value="${safe(c?.wechat_id)}" placeholder="群聊以 @chatroom 结尾"></label><label>允许查报表的微信用户标识<input name="operator_id" maxlength="120" value="${safe(c?.operator_id)}"></label><label>费率代理微信标识（仅群聊）<input name="rate_editor_id" maxlength="120" value="${safe(c?.rate_editor_id)}" placeholder="留空则关闭群内改费率"></label><label class="check"><input name="enabled" type="checkbox" ${c?.enabled ? 'checked' : ''}>启用收录</label><label class="check"><input name="reply" type="checkbox" ${c?.reply ? 'checked' : ''}>允许自动回执和群指令</label>`],
    message: ['手动录入消息', `<label>会话<select name="chat_id">${enabled.map((v) => option(v.id, v.name, chatFilter.value)).join('')}</select></label><label>发送者<input name="sender" maxlength="120" autocomplete="off" required></label><label>消息原文<textarea name="body" maxlength="20000" required></textarea></label>`],
    review: ['核对消息', `<p class="text-block">${safe(m?.reason)}</p><label>核对后的文本<textarea aria-label="核对后的文本" name="body" maxlength="20000" required>${safe(m?.corrected || m?.body)}</textarea></label>`],
    amend: ['改单', `<p>订单 #${order?.message_id} · 保留原账期和费率。如订单注明倍率，请保留对应备注。</p><label>修正后的整条订单<textarea aria-label="修正后的整条订单" name="body" maxlength="20000" required>${safe(order?.corrected || order?.body)}</textarea></label>${orderReason}`],
    void: ['撤单', `<p>订单 #${order?.message_id} · 撤销整条订单，统计、风险和结算将扣除本单。</p>${orderReason}`],
    'manual-draw': ['人工录入开奖', `<p>${periodName} · 保存后截止该期收录。</p><label>开奖日期<input name="date" type="date" value="${safe(current?.draw_date)}" required></label><label>七个号码（最后一位为特码）<input name="numbers" required placeholder="21 49 07 41 46 36 45"></label>`],
    'sync-draw': ['同步开奖', `<p>${periodName} · 仅在数据源返回同一期号时保存，保存后截止该期收录。</p>`],
    'close-period': ['截止收录', `<p>${periodName} · 截止后保留已入账记录，新的消息不可写入本期。</p>`],
  };
  if (!edits[mode]) return;
  editorMode = mode;
  editingId = id;
  editingRevision = order?.revision;
  editorPeriod = current?.id;
  submissionId = mode === 'message' ? crypto.randomUUID() : null;
  const [title, html] = edits[mode];
  $('editor-title').textContent = title;
  $('editor-fields').innerHTML = html;
  $('editor-error').hidden = true;
  $('editor-submit').textContent = {'sync-draw':'同步并保存', 'close-period':'确认截止', amend:'保存改单', void:'确认撤单'}[mode] || '保存';
  dialog.showModal();
}

function openReplyReview(id, action) {
  const job = workspaceState.connections.data?.replies.find(row => row.id === id);
  if (!job) return;
  editingReply = {id, action, state:job.state, attempt:job.attempt};
  editorMode = 'reply-review';
  $('editor-title').textContent = replyActions[action];
  $('editor-fields').innerHTML = `<p>${safe(job.chat_name)} · 回执 #${id}</p>
    ${action === 'retry' ? '<label class="check"><input type="checkbox" name="checked" required>我已核实原会话没有收到这条回执的任何部分</label>' : ''}
    <label>操作原因<input name="reason" maxlength="240" required></label>`;
  $('editor-error').hidden = true;
  $('editor-submit').textContent = action === 'retry' ? '确认重新排队' : '确认';
  dialog.showModal();
}

async function saveEditor(event) {
  event.preventDefault();
  const values = Object.fromEntries(new FormData(event.currentTarget));
  const mode = editorMode;
  const routes = {period:'/api/periods', chat:'/api/chats', message:'/api/messages', review:'/api/review',
    'manual-draw':'/api/draws', 'sync-draw':'/api/draws/sync', 'close-period':'/api/periods/close',
    'period-cutoff':'/api/periods/cutoff', amend:'/api/orders/change', void:'/api/orders/change', 'reply-review':'/api/replies/review'};
  if (mode === 'chat') Object.assign(values, {id:editingId, enabled:values.enabled === 'on', reply:values.reply === 'on'});
  if (mode === 'review') values.id = editingId;
  if (mode === 'reply-review') Object.assign(values, editingReply, {checked:values.checked === 'on'});
  if (mode === 'amend' || mode === 'void') Object.assign(values, {id:editingId, revision:editingRevision, action:mode});
  if (mode === 'message') values.submission_id = submissionId;
  if (mode.endsWith('draw') || mode === 'close-period' || mode === 'period-cutoff') values.period_id = editorPeriod;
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
    if (mode === 'reply-review') {
      notify(result.state === 'queued' ? '已重新加入原会话队列。' : '回执处理已保存。');
      await reloadWorkspace('connections');
      return;
    }
    const saved = {amend:'改单已保存。', void:'订单已撤销。', 'period-cutoff':'截止时间已更新。'}[mode] || '已保存';
    notify(result.duplicate ? '该消息已处理。' : (result.status === 'review' ? `已保留待核对 · ${result.reason}` : (result.amount ? `已入账 · ${amount(result.amount)}` : saved)), result.status);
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
  const betReport = control.dataset.action === 'image-bet';
  if (!period || (!betReport && (!draw || !orders.length))) return;
  const query = new URLSearchParams({period: period.id, kind: betReport ? 'bet' : 'summary'});
  if (chatFilter.value) query.set('chat', chatFilter.value);
  control.disabled = true;
  try {
    const {pages} = await api(`/api/report?${query}`);
    for (const [i, page] of pages.entries()) {
      const canvas = reportCanvas(page);
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'));
      if (!blob) throw new Error('图片生成失败。');
      const link = document.createElement('a');
      link.download = `SixCount-${period.region}-${period.issue.replaceAll('/', '-')}-${betReport ? '报表' : i + 1}.png`;
      link.href = URL.createObjectURL(blob);
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    }
  } catch (error) { notify(error.message, 'error'); }
  finally { control.disabled = betReport ? !state.period : !state.draw || !state.orders.length; }
}

document.addEventListener('click', (event) => {
  const control = event.target.closest('button[data-action],button[data-tab],button[data-workspace]');
  if (!control || control.disabled) return;
  const {tab, action, id, workspace, page} = control.dataset;
  if (tab) {
    if (activeTab !== tab) notify('');
    activeTab = tab;
    for (const key of Object.keys(titles)) $(key).hidden = key !== tab;
    document.querySelectorAll('nav button').forEach((button) => button.removeAttribute('aria-current'));
    document.querySelector(`nav button[data-tab="${tab}"]`)?.setAttribute('aria-current', 'page');
    $('page-title').textContent = titles[tab];
    $('breadcrumb-current').textContent = titles[tab];
    renderContext();
    $('overview-actions').hidden = tab !== 'overview';
    if (tab === 'rates' && state) renderRates();
    if (control.dataset.replyFilter) $('connections-filters').elements.state.value = control.dataset.replyFilter;
    if (workspaceState[tab]) reloadWorkspace(tab);
    if (control.dataset.replyFilter) $('reply-title').focus();
    if (tab === 'overview') loadOverviewHealth();
    if (control.closest('#attention') && !control.dataset.replyFilter) $('page-title').focus({preventScroll:true});
  } else if (workspace) reloadWorkspace(workspace, page === 'older' ? workspaceState[workspace].data?.next_before : null);
  else if (action === 'review-reply') openReplyReview(Number(id), control.dataset.choice);
  else if (action === 'chat-rates') openChatRates(Number(id));
  else if (action === 'dismiss') { if (!$('editor-submit').disabled) dialog.close(); }
  else if (action === 'expand-entries') {
    entriesExpanded = !entriesExpanded;
    render(chatFilter.value);
  }
  else if (action === 'image' || action === 'image-bet') downloadReport(control);
  else if (action === 'risk-view') {
    riskView = id;
    renderRisk(state.risk);
    document.querySelector(`#risk button[data-action="risk-view"][data-id="${riskView}"]`).focus();
  }
  else if (action === 'risk') {
    selectedRisk = Number(id);
    renderRisk(state.risk);
    document.querySelector(`#risk button[data-action="risk"][data-id="${selectedRisk}"]`)?.focus();
  } else openEditor(action, id ? Number(id) : undefined);
});

$('risk').addEventListener('keydown', (event) => {
  const cell = event.target.closest('.risk-cell');
  const offsets = {ArrowLeft:-1, ArrowRight:1, ArrowUp:-7, ArrowDown:7};
  if (!cell || !Object.hasOwn(offsets, event.key)) return;
  event.preventDefault();
  const next = Number(cell.dataset.id) + offsets[event.key];
  $('risk').querySelector(`.risk-cell[data-id="${next}"]`)?.focus();
});

periodFilter.addEventListener('change', () => { selectedRisk = undefined; entriesExpanded = false; refresh().catch((e) => notify(e.message, 'error')); });
chatFilter.addEventListener('change', () => { selectedRisk = undefined; entriesExpanded = false; refresh().catch((e) => notify(e.message, 'error')); });
$('editor-form').addEventListener('submit', saveEditor);
for (const name of Object.keys(workspaceState)) {
  $(name + '-filters').addEventListener('submit', event => {
    event.preventDefault();
    reloadWorkspace(name);
  });
}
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
refresh({period:initialPeriod}).catch((error) => notify(error.message, 'error'));
loadOverviewHealth();
setInterval(() => {
  if (document.hidden || dialog.open || chatRatesDialog.open) return;
  if (activeTab === 'overview') loadOverviewHealth();
  if (activeTab === 'connections') reloadWorkspace('connections', workspaceState.connections.before);
  else if (!['rates','order-search'].includes(activeTab)) refresh({repaint:false}).catch((e) => notify(e.message, 'error'));
}, 6000);
