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
const titles = {overview:'期次总览', draws:'开奖管理', 'order-search':'查单', review:'待核对', chats:'会话名单', connections:'运行与回执',
  'message-log':'消息日志', customers:'客户账号', rates:'赔率与映射', releases:'版本更新'};
const contexts = {
  draws:'查看采集来源、失败原因和待核对号码。',
  'order-search':'按会话、发送者、原文或单号检索历史账单。',
  review:'核对微信原文与识别结果，再决定是否写入原账期。',
  chats:'管理参与收录和自动回复的微信群与好友。',
  customers:'开通查账账号、设置密码并分配微信群。',
  connections:'检查收录状态、最近消息和回执发送结果。',
  'message-log':'显示本机连接器读取的消息，以及每次实际调用发送时的结果。',
  rates:'维护新入账的默认赔率、返水和生肖映射。'
};
const connectionLabels = {online:'收录在线', client_offline:'电脑微信未运行', stopped:'连接器未运行',
  checking:'正在检查', reconnecting:'等待重连', read_error:'读取失败', timeout:'读库超时', disabled:'已停用', unbound:'未绑定'};
const orderLabels = {posted:'已入账', review:'待核对', void:'已撤单', ignored:'非订单'};
const importLabels = {forward:'合并转发', image:'图片', voice:'语音'};
const attachmentTypes = {image:'.png,.jpg,.jpeg,.bmp,.webp', voice:'.wav,.mp3,.m4a,.ogg,.opus,.flac,.silk,.aud,.amr'};
const attachmentLimit = 12 * 1024 * 1024;
const replyLabels = {queued:'待发送', sending:'发送中', unknown:'待核对', sent:'已确认', cancelled:'已取消'};
const replyActions = {confirm:'确认已送达', retry:'核对后重试', cancel:'停止发送'};
const workspaceState = {
  'order-search':{endpoint:'/api/orders', request:0},
  connections:{endpoint:'/api/connections', request:0},
  'message-log':{endpoint:'/api/message-log', request:0}
};
const periodFilter = $('period-filter');
const chatFilter = $('chat-filter');
const dialog = $('editor');
const chatRatesDialog = $('chat-rates-dialog');
const chatAliasDialog = $('chat-alias-dialog');
const chatAliasForm = $('chat-alias-form');
const scenarioDialog = $('scenario-dialog');
const scenarioForm = $('scenario-form');
const transferDialog = $('transfer-dialog');
const recipientDialog = $('recipient-dialog');
const portalAccountsDialog = $('portal-accounts-dialog');
const portalAccountForm = $('portal-account-form');
const customerDialog = $('customer-dialog');
const customerForm = $('customer-form');
let state, editorMode, editingId, editingRevision, editingReply, editorPeriod, submissionId, selectedRisk, sequence = 0;
let activeTab = 'overview';
let overviewHealth, entriesExpanded = false;
let riskView = 'grid';
let chatRatesRequest = 0;
let scenarioRequest = 0;
let scenarioScope;
let transferScope;
let recipientScope;
let portalSubjectRequest = 0;
let portalAccountBusy = false;
let customerData, customerEdit, customerMode;
let customerLoading = false, customerBusy = false;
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
  const reviewChat = activeTab === 'review' ? chatFilter.selectedOptions[0]?.textContent : '';
  $('page-context').textContent = activeTab === 'overview'
    ? (period ? [state.regions[period.region], `第 ${period.issue} 期`, period.draw_date].filter(Boolean).join('　/　') : '创建期号后即可开始收录。')
    : [reviewChat, contexts[activeTab]].filter(Boolean).join('　/　');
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
  document.querySelector('[data-action="scenario"]').disabled = !period || !orders.length;
  document.querySelector('[data-action="recipient"]').disabled = !period;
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
    const edits = o.editable ? `<button type="button" data-action="amend" data-id="${o.message_id}">改单</button><button class="quiet" type="button" data-action="void" data-id="${o.message_id}">撤单</button>` : '';
    const controls = `<div class="actions order-tools"><button type="button" data-action="transfer" data-id="${o.id}">${o.editable ? '飞单登记' : '查看飞单'}</button>${edits}</div>`;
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
  const collection = state.draw_collection;
  const ready = collection?.status === 'ready';
  let metadata = draw ? `${draw.draw_date} · ${draw.source}` : (source.configured ? source.description : '尚未配置在线数据源');
  if (!draw) {
    if (ready) metadata = collection.source;
    else if (state.draw_check) metadata = `${timestamps.format(new Date(state.draw_check.checked_at))} · ${state.draw_check.problem}`;
    else if (state.auto_draw && ['Macau', 'HK'].includes(period.region)) metadata = `当前期号自动检查 · ${period.region === 'Macau' ? '双源核对' : source.description}`;
  }
  const waveClass = { 红: ' red-wave', 蓝: ' blue-wave', 绿: ' green-wave' };
  const balls = (draw?.numbers ?? []).map((n, i) => `${i === 6 ? '<span class="ball-plus" aria-hidden="true">+</span>' : ''}<span class="ball${waveClass[draw.waves?.[i]] ?? ''}${i === 6 ? ' extra' : ''}"${i === 6 ? ` aria-label="特码 ${two(n)}"` : ''}>${two(n)}</span>`).join('');
  $('draw-strip').innerHTML = `<div class="draw-copy"><h2>${draw ? '开奖结果' : ready ? '开奖待核对' : '待开奖'}</h2>
    <p>${safe(metadata)}${source.reference && !draw ? ` · <a href="${safe(source.reference)}" target="_blank" rel="noreferrer">查开奖</a>` : ''}</p></div>
    ${balls ? `<div class="balls">${balls}</div>` : `<div class="draw-actions">
      <button data-action="draw-overview-manual">手动录入</button>
      <button data-action="${ready ? 'draw-overview-review' : 'draw-overview-collect'}" ${ready || source.configured ? '' : 'disabled'}>${ready ? '核对号码' : '采集开奖'}</button>
    </div>`}`;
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

function canAttach(row) {
  return attachmentTypes[row?.import_kind] && (!row.sha256 || !row.reader);
}

function renderLists() {
  const {pending, chats} = state;
  $('pending').innerHTML = pending.length ? table(['会话 / 发送者', '原文与来源', '待核对原因', '操作'], pending.map((m) => {
    const attach = canAttach(m)
      ? `<button type="button" class="quiet" data-action="import-attach" data-id="${m.id}">${m.sha256 ? '重试识别' : '补传附件'}</button>` : '';
    const ignore = m.import_kind ? `<button type="button" class="quiet" data-action="ignore-import" data-id="${m.id}">标为非订单</button>` : '';
    return `<tr><td>${safe(m.name)}<span class="metadata">${safe(m.sender)}</span></td>
      <td class="text-block">${safe(m.body)}${importSource(m)}${m.corrected ? `<p class="metadata text-block">上次核对 ${safe(m.corrected)}</p>` : ''}</td>
      <td>${safe(m.reason)}</td><td><div class="actions"><button type="button" data-action="review" data-id="${m.id}">核对</button>${attach}${ignore}</div></td></tr>`;
  })) : empty('没有待核对的消息。');
  $('chat-list').innerHTML = chats.length ? table(['会话', '类型', '默认地区', '微信标识', '状态 / 回执', '操作'], chats.map((c) => {
    const groupActions = c.kind === 'group' ? `<button type="button" class="quiet" data-action="chat-aliases" data-id="${c.id}">群指令</button><button type="button" class="quiet" data-action="chat-rates" data-id="${c.id}">查看费率</button>` : '';
    return `<tr><td><strong>${safe(c.name)}</strong></td><td>${c.kind === 'group' ? '群聊' : '好友'}</td><td>${state.regions[c.region]}</td><td class="text-block">${safe(c.wechat_id || '仅手动录入')}</td><td>${c.enabled ? '已启用' : '已停用'} · ${c.reply ? '回执开启' : '回执关闭'}</td><td><div class="actions chat-actions">${groupActions}<button type="button" data-action="chat" data-id="${c.id}">编辑</button></div></td></tr>`;
  })) : empty('尚未添加会话。新会话默认停用。');
}

let aliasGroup;
let aliasData;
let aliasEdit;
let aliasBusy = false;
let aliasRequest = 0;

function aliasNotice(message, error = false) {
  const status = $('chat-alias-status');
  status.textContent = message;
  status.dataset.error = String(error);
  status.hidden = !message;
}

function aliasFormState() {
  const disabled = aliasBusy || !aliasData;
  chatAliasForm.elements.alias.disabled = disabled;
  chatAliasForm.elements.command.disabled = disabled;
  $('chat-alias-submit').disabled = disabled;
  $('chat-alias-submit').textContent = aliasEdit ? '保存修改' : '新增别名';
  $('chat-alias-reset').hidden = !aliasEdit;
  $('chat-alias-reset').disabled = aliasBusy;
  $('chat-alias-list').querySelectorAll('button').forEach(button => { button.disabled = disabled; });
}

function renderAliases() {
  const target = chatAliasForm.elements.command;
  const selected = target.value;
  target.innerHTML = aliasData.commands.map(command => option(command, command, selected)).join('');
  const rows = aliasData.aliases;
  $('chat-alias-list').innerHTML = rows.length ? table(['别名', '原指令', '操作'], rows.map(row =>
    `<tr><td class="text-block">${safe(row.alias)}</td><td>${safe(row.command)}</td><td><div class="actions">
      <button type="button" data-action="alias-edit" data-id="${row.id}">修改</button>
      <button type="button" class="quiet" data-action="alias-delete" data-id="${row.id}">删除</button>
    </div></td></tr>`)) : empty('本群尚未配置别名。');
  aliasFormState();
}

function editAlias(row) {
  aliasEdit = row;
  chatAliasForm.elements.alias.value = row?.alias ?? '';
  if (row) chatAliasForm.elements.command.value = row.command;
  aliasFormState();
}

async function openChatAliases(chatId) {
  const group = state?.chats.find(chat => chat.id === chatId && chat.kind === 'group');
  if (!group || chatAliasDialog.open) return;
  const request = ++aliasRequest;
  aliasGroup = chatId;
  aliasData = null;
  aliasBusy = false;
  $('chat-alias-title').textContent = `${group.name} · 群指令`;
  $('chat-alias-list').replaceChildren();
  chatAliasForm.elements.command.replaceChildren();
  editAlias(null);
  aliasNotice('正在读取群指令…');
  chatAliasDialog.showModal();
  try {
    const data = await api('/api/chat-command-aliases?' + new URLSearchParams({chat:chatId}));
    if (request !== aliasRequest || !chatAliasDialog.open) return;
    aliasData = data;
    $('chat-alias-title').textContent = `${data.name} · 群指令`;
    renderAliases();
    aliasNotice('');
    chatAliasForm.elements.alias.focus();
  } catch (error) {
    if (request === aliasRequest && chatAliasDialog.open) aliasNotice(error.message, true);
  }
}

async function saveAlias(payload, removing = false) {
  if (aliasBusy || !aliasData) return;
  const request = aliasRequest;
  aliasBusy = true;
  aliasNotice(removing ? '正在删除…' : '正在保存…');
  aliasFormState();
  try {
    const data = await api('/api/chat-command-aliases' + (removing ? '/delete' : ''),
      {chat_id: aliasGroup, wechat_id: aliasData.wechat_id, ...payload});
    if (request !== aliasRequest || !chatAliasDialog.open) return;
    aliasData = data;
    if (!removing || aliasEdit?.id === payload.id) editAlias(null);
    renderAliases();
    aliasNotice(removing ? '别名已删除，立即生效。' : '别名已保存，立即生效。');
  } catch (error) {
    if (request === aliasRequest && chatAliasDialog.open) aliasNotice(error.message, true);
  } finally {
    if (request === aliasRequest && chatAliasDialog.open) {
      aliasBusy = false;
      aliasFormState();
      if (!removing) chatAliasForm.elements.alias.focus();
    }
  }
}

chatAliasForm.addEventListener('submit', event => {
  event.preventDefault();
  const {alias, command} = chatAliasForm.elements;
  const fields = {alias: alias.value, command: command.value};
  if (aliasEdit) Object.assign(fields, {id: aliasEdit.id, revision: aliasEdit.revision});
  saveAlias(fields);
});
$('chat-alias-reset').addEventListener('click', () => { editAlias(null); chatAliasForm.elements.alias.focus(); });

function importSource(row) {
  if (!row.import_kind) return '';
  const source = [importLabels[row.import_kind], row.source_title, row.item_path ? `项目 ${row.item_path}` : '', row.source_label,
    row.source_stamp, row.filename].filter(Boolean).join(' · ');
  const transcript = row.transcript ? `<p class="metadata text-block">${safe(row.reader)}\n${safe(row.transcript)}</p>` : '';
  return `<p class="metadata text-block">${safe(source)}</p>${transcript}`;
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

function scenarioStatus(message, error = false) {
  const status = $('scenario-status');
  status.textContent = message;
  status.dataset.error = String(error);
  status.hidden = !message;
}

function openScenario() {
  const {period, draw, chats, regions} = state;
  const chat = chats.find((room) => String(room.id) === chatFilter.value);
  scenarioScope = {period_id:period.id, chat:chat?.id};
  scenarioRequest += 1;
  $('scenario-scope').textContent = [regions[period.region], `第 ${period.issue} 期`, chat?.name || '全部会话'].join(' · ');
  scenarioForm.elements.numbers.value = draw?.numbers.map(two).join(' ') || '';
  scenarioForm.querySelector('button[type="submit"]').disabled = false;
  $('scenario-results').replaceChildren();
  scenarioStatus('');
  scenarioDialog.showModal();
}

function riskRange(bound, subject) {
  return bound.proven ? `${subject}已证实为 ${signedMoney.format(bound.worst_found)}。`
    : `${subject}在 ${signedMoney.format(bound.lower_bound)} 至 ${signedMoney.format(bound.worst_found)} 之间。`;
}

function retainedRisk(data) {
  if (!data) return '';
  const figures = [['自留本金', data.principal], ['预计回收赔付', data.payout_recovery],
                   ['预计回收返水', data.rebate_recovery], ['自留试算净额', data.net]];
  const stats = figures.map(([label, value]) => `<div><dt>${label}</dt><dd class="money ${Number(value) < 0 ? 'negative' : ''}">${currency(value)}</dd></div>`).join('');
  const worst = data.fixed_regular.worst;
  const global = data.global;
  const rows = [...data.fixed_regular.results].sort((a, b) => Number(a.net) - Number(b.net) || a.special - b.special)
    .map(({special, recovery, payout, net}) => `<tr><td>${two(special)}</td><td>${currency(recovery)}</td><td>${currency(payout)}</td><td>${signedMoney.format(net)}</td></tr>`);
  return `<section class="retained-result" aria-labelledby="retained-title">
    <h3 id="retained-title">飞单后自留试算</h3>
    <dl class="scenario-totals">${stats}</dl>
    <p>赔付敞口 ${currency(data.payout)} · 固定平码最差 <strong>特码 ${two(worst.special)} · ${signedMoney.format(worst.net)}</strong></p>
    <p>${riskRange(global, '全局最差自留净额')} 已找到的最差情景为 ${numbersText(global.numbers.slice(0, 6))} + ${two(global.numbers[6])}。</p>
    <p class="muted">按已登记的接手人赔率和返水试算。接手方的舍入和独立佣金待确认。</p>
    <details><summary>查看固定平码的自留结果</summary>${table(['特码', '预计回收赔付', '赔付敞口', '自留净额'], rows)}</details></section>`;
}

function renderScenario(result) {
  const {total, plays, fixed_regular:fixed, global:bound} = result;
  const figures = [['入账金额', total.bet], ['预计赔付', total.payout], ['返水', total.rebate], ['预计净额', total.net]];
  const stats = figures.map(([label, value]) => `<div><dt>${label}</dt><dd class="money ${Number(value) < 0 ? 'negative' : ''}">${currency(value)}</dd></div>`).join('');
  const rows = plays.map(({name, amount, payout, hits}) => `<tr><td>${safe(name)}</td><td>${currency(amount)}</td><td>${hits}</td><td>${currency(payout)}</td></tr>`);
  const scenarios = [...fixed.results].sort((a, b) => Number(a.net) - Number(b.net) || a.special - b.special);
  const comparison = scenarios.map(({special, payout, net}) => `<tr><td>${two(special)}</td><td>${currency(payout)}</td><td class="${Number(net) < 0 ? 'negative' : ''}">${signedMoney.format(net)}</td></tr>`);
  const range = riskRange(bound, '全局最差净额');
  $('scenario-results').innerHTML = `<section class="scenario-result" aria-label="试算结果">
    <h3>模拟号码 ${numbersText(result.numbers.slice(0, 6))} + ${two(result.numbers[6])}</h3>
    <dl class="scenario-totals">${stats}</dl>
    <p>固定六个平码，共查 ${fixed.results.length} 个特码。最差为 <strong>特码 ${two(fixed.worst.special)} · ${signedMoney.format(fixed.worst.net)}</strong>。</p>
    <p class="muted">${range}</p>
    <p class="muted">已试算 ${bound.evaluated} 组七球。找到的最差情景为 ${numbersText(bound.numbers.slice(0, 6))} + ${two(bound.numbers[6])}。</p>
    <details><summary>查看固定平码的全部结果</summary>${table(['特码', '预计赔付', '预计净额'], comparison)}</details>
    ${retainedRisk(result.retained)}
    <h3>玩法明细</h3>
    ${table(['玩法', '金额', '命中明细数', '舍入前赔付'], rows)}</section>`;
}

async function runScenario(event) {
  event.preventDefault();
  const raw = scenarioForm.elements.numbers.value.normalize('NFKC').trim();
  const numbers = /^\d{1,2}(?:[. ,，、-]+\d{1,2}){6}$/.test(raw) ? raw.match(/\d+/g).map(Number) : [];
  const results = $('scenario-results');
  results.replaceChildren();
  if (numbers.length !== 7 || new Set(numbers).size !== 7 || numbers.some(n => n < 1 || n > 49)) {
    scenarioStatus('请输入 7 个互不相同的 01–49 号码。', true);
    return;
  }
  const request = ++scenarioRequest;
  const submit = event.submitter;
  submit.disabled = true;
  scenarioStatus('正在试算…');
  try {
    const data = await api('/api/scenario-risk', {...scenarioScope, numbers});
    if (request === scenarioRequest && scenarioDialog.open) {
      renderScenario(data);
      scenarioStatus(`已试算 ${data.orders} 笔入账订单。`);
    }
  } catch (error) {
    if (request === scenarioRequest && scenarioDialog.open) scenarioStatus(error.message, true);
  } finally {
    if (request === scenarioRequest) submit.disabled = false;
  }
}

function transferStatus(text, error = false) {
  const status = $('transfer-status');
  status.textContent = text;
  status.dataset.error = String(error);
  status.hidden = !text;
}

function renderTransfer(data) {
  const allocationRows = data.items.map((item) => `<tr><td>${item.position}. ${safe(item.name)} <span class="metadata">${numbersText(item.content)}</span></td>
    <td>${safe(item.available)}</td><td>${safe(item.odds)} / ${safe(item.rebate)}%</td>
    <td><input type="text" inputmode="decimal" maxlength="37" name="line:${item.position}" aria-label="第 ${item.position} 项分配值"${Number(item.available) > 0 ? '' : ' disabled'}></td></tr>`);
  const canAllocate = data.editable && data.items.some(item => Number(item.available) > 0);
  const allocation = canAllocate ? `<form id="transfer-form" class="transfer-form">
    <div class="transfer-fields">
      <label>接手人<input name="recipient" maxlength="100" required></label>
      <label>分配方式<select name="mode"><option value="amount">输入金额</option><option value="percent">按原明细金额百分比</option></select></label>
      <label>覆盖赔率<input name="odds" placeholder="沿用原单" inputmode="decimal" maxlength="37"></label>
      <label>覆盖返水 %<input name="rebate" placeholder="沿用原单" inputmode="decimal" maxlength="37"></label>
    </div>
    ${table(['原单明细', '可飞金额', '原赔率 / 返水', '分配值'], allocationRows)}
    <button class="primary" type="submit">登记飞单</button>
  </form>` : `<p class="muted">${data.editable ? '原单已无可分配金额。' : '原单已锁定，当前仅可查看记录。'}</p>`;
  const records = data.transfers.map(record => {
    const details = record.lines.map(line => `<li>第 ${line.position} 项 · ${numbersText(line.content)} · 金额 ${safe(line.amount)} · 赔率 ${safe(line.odds)} · 返水 ${safe(line.rebate)}%</li>`).join('');
    const revoke = record.voided_at ? `<p class="muted">${safe(record.void_reason)} · ${stamp(record.voided_at)}</p>`
      : data.editable ? `<form class="transfer-void-form" data-id="${record.id}">
          <label>撤销原因<input name="reason" maxlength="240" required></label><button type="submit">撤销飞单</button></form>` : '';
    return `<details><summary>飞单 #${record.id} · ${safe(record.recipient)} · ${record.voided_at ? '已撤销' : '已登记'}</summary>
      <ul>${details}</ul>${revoke}</details>`;
  }).join('');
  $('transfer-title').textContent = `飞单登记 · 原单 #${data.message_id}`;
  $('transfer-content').innerHTML = `<div class="transfer-content">
    <p class="muted">${safe(data.region)} · 第 ${safe(data.issue)} 期 · 登记立即更新已飞金额与自留本金。</p>
    <dl class="scenario-totals transfer-totals"><div><dt>已飞金额</dt><dd class="money">${safe(data.allocated)}</dd></div>
      <div><dt>自留本金</dt><dd class="money">${safe(data.retained)}</dd></div></dl>
    ${allocation}
    <h3>飞单记录</h3>${records || '<p class="muted">暂无飞单。</p>'}</div>`;
}

async function loadTransfers(scope, message = '') {
  const data = await api('/api/transfers?' + new URLSearchParams({entry_id:scope.entry}));
  if (scope !== transferScope || !transferDialog.open) return;
  scope.revision = data.revision;
  renderTransfer(data);
  transferStatus(message);
}

async function openTransfers(entry) {
  const scope = {entry, request_id:crypto.randomUUID(), busy:false};
  transferScope = scope;
  $('transfer-title').textContent = '飞单登记';
  $('transfer-content').replaceChildren();
  transferStatus('正在读取原单…');
  transferDialog.showModal();
  try { await loadTransfers(scope); }
  catch (error) { if (scope === transferScope && transferDialog.open) transferStatus(error.message, true); }
}

async function saveTransfer(event) {
  const form = event.target;
  const registration = form.id === 'transfer-form';
  if (!registration && !form.matches('.transfer-void-form')) {
    if (transferScope?.busy) event.preventDefault();
    return;
  }
  event.preventDefault();
  const scope = transferScope;
  if (scope.busy) return;
  const values = new FormData(form);
  const lines = registration ? [...values].filter(([name, value]) => name.startsWith('line:') && value.trim())
    .map(([name, value]) => ({position:Number(name.slice(5)), [values.get('mode')]:value.trim(),
                             odds:values.get('odds').trim(), rebate:values.get('rebate').trim()})) : null;
  if (registration && !lines.length) {
    transferStatus('请至少填写一项分配值。', true);
    return;
  }
  scope.busy = true;
  event.submitter.disabled = true;
  transferStatus('正在保存…');
  try {
    if (registration) {
      await api('/api/transfers', {entry_id:scope.entry, revision:scope.revision, request_id:scope.request_id,
                                  recipient:values.get('recipient'), lines});
    } else {
      await api('/api/transfers/void', {id:form.dataset.id, reason:values.get('reason')});
    }
    await loadTransfers(scope, registration ? '飞单已登记。' : '飞单已撤销，金额已回到可分配余额。');
    if (registration) scope.request_id = crypto.randomUUID();
  } catch (error) {
    if (scope === transferScope && transferDialog.open) transferStatus(error.message, true);
  } finally {
    scope.busy = false;
    event.submitter.disabled = false;
  }
}

function recipientStatus(message, error = false) {
  const status = $('recipient-status');
  status.textContent = message;
  status.dataset.error = String(error);
  status.hidden = !message;
}

function recipientBalance(value) {
  if (value == null) return '待开奖';
  if (Number(value) === 0) return '0';
  return `${Number(value) < 0 ? '待付' : '待收'} ${safe(value.replace(/^-/, ''))}`;
}

function renderRecipient(data) {
  const caption = `${safe(data.period.region)} · 第 ${safe(data.period.issue)} 期 · 全部会话`;
  const content = $('recipient-content');
  if (!data.statement) {
    content.innerHTML = `<div class="transfer-content"><p class="muted">${caption}</p><p>本期暂无飞单。</p></div>`;
    return;
  }
  const statement = data.statement;
  const figures = [['有效飞出本金', statement.principal], ['预计回收返水', statement.estimated_rebate],
                   ['预计回收赔付', statement.payout], ['对账试算差额', recipientBalance(statement.due)],
                   ['已实际收款', statement.received], ['已实际付款', statement.paid],
                   ['收付净额', statement.cash_net], ['扣除实际往来后', recipientBalance(statement.outstanding)]];
  const cards = figures.map(([label, value], index) =>
    `<div><dt>${label}</dt><dd class="money">${index === 3 || index === 7 ? value : safe(value ?? '待开奖')}</dd></div>`).join('');
  const records = statement.transfers.map(record => `<details>
    <summary>飞单 #${record.id} · 原单 #${record.message_id} · ${safe(record.chat)}${record.voided_at ? ' · 已撤销' : ''}</summary>
    ${record.voided_at ? `<p class="muted">${safe(record.void_reason)} · ${stamp(record.voided_at)}</p>` : ''}
    ${table(['玩法 / 号码', '金额', '赔率', '返水 %', '预计回收赔付'], record.lines.map(line =>
      `<tr><td>${safe(line.name)} · ${numbersText(line.content)}</td><td>${safe(line.amount)}</td><td>${safe(line.odds)}</td><td>${safe(line.rebate_rate)}</td><td>${safe(line.payout ?? '—')}</td></tr>`))}
    </details>`).join('');
  const cash = statement.payments.map(payment => {
    const status = payment.voided_at ? `<p class="muted">已撤销 · ${safe(payment.void_reason)} · ${stamp(payment.voided_at)}</p>`
      : `<form class="cash-void-form transfer-void-form" data-id="${payment.id}">
           <label>撤销记账原因<input name="reason" maxlength="240" required></label><button type="submit">撤销记账</button></form>`;
    return `<details><summary>${payment.direction === 'received' ? '收款' : '付款'} ${safe(payment.amount)} · ${stamp(payment.created_at)}${payment.voided_at ? ' · 已撤销' : ''}</summary>
      <p>${safe(payment.note)}</p>${status}</details>`;
  }).join('');
  content.innerHTML = `<div class="transfer-content">
    <p class="muted">${caption}</p>
    <label class="recipient-select">接手人<select id="recipient-filter">${data.recipients.map(name => option(name, name, data.selected)).join('')}</select></label>
    <dl class="scenario-totals">${cards}</dl>
    <p class="muted">${data.numbers ? `按本期保存的开奖号 ${numbersText(data.numbers.slice(0, 6))} + ${two(data.numbers[6])} 试算。` : '本期尚未保存开奖，回收赔付和试算差额待开奖。'} 接手方的舍入和独立佣金待确认。</p>
    <h3>飞单明细</h3>${records}
    <h3>实际收付款记录</h3>${cash || '<p class="muted">暂无实际往来记录。</p>'}
    <form id="recipient-cash-form" class="transfer-form">
      <div class="transfer-fields">
        <label>已发生的往来<select name="direction"><option value="received">收款</option><option value="paid">付款</option></select></label>
        <label>往来金额<input name="amount" inputmode="decimal" maxlength="37" required></label>
        <label>往来说明<input name="note" maxlength="240" required></label>
      </div>
      <button class="primary" type="submit">登记往来</button>
    </form></div>`;
}

async function loadRecipient(scope, selected = scope.selected, message = '') {
  const id = ++scope.load;
  const query = new URLSearchParams({period:scope.period});
  if (selected) query.set('recipient', selected);
  const data = await api('/api/recipient-statement?' + query);
  if (scope !== recipientScope || !recipientDialog.open || id !== scope.load) return;
  scope.selected = data.selected;
  renderRecipient(data);
  recipientStatus(message);
}

async function openRecipient() {
  const scope = {period:state.period.id, selected:null, request_id:crypto.randomUUID(), load:0, busy:false};
  recipientScope = scope;
  $('recipient-content').replaceChildren();
  recipientStatus('正在读取本期对账…');
  recipientDialog.showModal();
  try { await loadRecipient(scope); }
  catch (error) { if (scope === recipientScope && recipientDialog.open) recipientStatus(error.message, true); }
}

async function saveRecipientCash(event) {
  const form = event.target;
  const scope = recipientScope;
  const registration = form.id === 'recipient-cash-form';
  if (!registration && !form.matches('.cash-void-form')) {
    if (scope?.busy) event.preventDefault();
    return;
  }
  event.preventDefault();
  if (!scope?.selected || scope.busy) return;
  const fields = Object.fromEntries(new FormData(form));
  scope.busy = true;
  event.submitter.disabled = true;
  const selector = $('recipient-filter');
  selector.disabled = true;
  recipientStatus('正在保存…');
  try {
    if (registration) {
      await api('/api/recipient-cash', {...fields, period_id:scope.period, recipient:scope.selected, request_id:scope.request_id});
    } else {
      await api('/api/recipient-cash/void', {id:form.dataset.id, reason:fields.reason});
    }
    await loadRecipient(scope, scope.selected, registration ? '实际往来已登记。' : '往来记账已撤销。');
    if (registration) scope.request_id = crypto.randomUUID();
  } catch (error) {
    if (scope === recipientScope && recipientDialog.open) recipientStatus(error.message, true);
  } finally {
    scope.busy = false;
    selector.disabled = false;
    event.submitter.disabled = false;
  }
}

const portalRoleNames = {owner:'经营者', operator:'代理', customer:'客户', recipient:'接手人'};

function portalStatus(message, error = false) {
  const status = $('portal-account-status');
  status.textContent = message;
  status.dataset.error = String(error);
  status.hidden = !message;
}

async function refreshPortalAccounts() {
  const data = await api('/api/portal-accounts');
  if (!portalAccountsDialog.open) return;
  const rows = data.accounts.map(account => `<tr><td>${safe(account.name)}</td><td>${portalRoleNames[account.role]}</td>
    <td>${safe([account.chat, account.subject].filter(Boolean).join(' · ') || '全账本')}</td>
    <td>${account.revoked_at ? '已撤销' : `<button type="button" data-action="portal-revoke" data-id="${account.id}">撤销</button>`}</td></tr>`);
  $('portal-account-list').innerHTML = rows.length ? table(['账号', '角色', '范围', '状态'], rows) : empty('暂无手机查账账号。');
}

async function loadPortalSubjects() {
  const {role,chat,subject} = portalAccountForm.elements;
  const scopedChat = ['operator','customer'].includes(role.value);
  const scopedSubject = ['customer','recipient'].includes(role.value);
  $('portal-chat-field').hidden = chat.disabled = !scopedChat;
  $('portal-subject-field').hidden = !scopedSubject;
  $('portal-subject-label').textContent = role.value === 'customer' ? '发送人' : '接手人';
  subject.replaceChildren();
  subject.disabled = true;
  const submit = portalAccountForm.querySelector('button[type="submit"]');
  const request = ++portalSubjectRequest;
  submit.disabled = (scopedChat && !chat.value) || scopedSubject;
  if (!scopedSubject || (scopedChat && !chat.value)) return;
  const query = new URLSearchParams({role:role.value});
  if (scopedChat) query.set('chat', chat.value);
  try {
    const data = await api('/api/portal-accounts?' + query);
    if (!portalAccountsDialog.open || request !== portalSubjectRequest) return;
    subject.innerHTML = data.subjects.map(item => option(item.id,
      role.value === 'customer' && item.name !== item.id ? `${item.name} · ${item.id}` : item.name)).join('');
    if (!data.subjects.length) subject.innerHTML = '<option value="">暂无授权对象</option>';
    subject.disabled = submit.disabled = !data.subjects.length;
  } catch (error) { if (request === portalSubjectRequest && portalAccountsDialog.open) portalStatus(error.message, true); }
}

function hidePortalCode() {
  $('portal-code').value = '';
  $('portal-code-field').hidden = $('portal-copy').hidden = true;
}

async function openPortalAccounts() {
  portalAccountForm.reset();
  portalAccountForm.elements.chat.innerHTML = state.chats.map(chat => option(chat.id, chat.name)).join('');
  hidePortalCode();
  $('portal-account-list').replaceChildren();
  portalStatus('');
  portalAccountsDialog.showModal();
  loadPortalSubjects();
  try { await refreshPortalAccounts(); }
  catch (error) { if (portalAccountsDialog.open) portalStatus(error.message, true); }
}

async function savePortalAccount(event) {
  event.preventDefault();
  if (portalAccountBusy) return;
  const values = Object.fromEntries(new FormData(portalAccountForm));
  portalAccountBusy = event.submitter.disabled = true;
  hidePortalCode();
  portalStatus('正在创建账号…');
  try {
    const result = await api('/api/portal-accounts', values);
    if (!portalAccountsDialog.open) return;
    $('portal-code').value = result.code;
    $('portal-code-field').hidden = $('portal-copy').hidden = false;
    portalAccountForm.elements.name.value = '';
    portalStatus('账号已创建。');
    await refreshPortalAccounts();
  } catch (error) { if (portalAccountsDialog.open) portalStatus(error.message, true); }
  finally {
    portalAccountBusy = false;
    await loadPortalSubjects();
  }
}

async function revokePortalAccount(id) {
  if (portalAccountBusy || !window.confirm('撤销后，此账号已登录的设备也会退出。继续？')) return;
  portalAccountBusy = true;
  hidePortalCode();
  try {
    await api('/api/portal-accounts/revoke', {id});
    await refreshPortalAccounts();
    if (portalAccountsDialog.open) portalStatus('账号已撤销。');
  } catch (error) { if (portalAccountsDialog.open) portalStatus(error.message, true); }
  finally { portalAccountBusy = false; }
}

function statusLabel(label, level = 'normal') {
  return `<span class="status workspace-status" data-level="${level}">${safe(label)}</span>`;
}

function orderText(order) {
  const summary = (order.corrected || order.body).split('\n')[0].slice(0, 46);
  const actions = (order.import_actions || []).map((row) => `<li>${stamp(row.changed_at)} ·
    ${row.action === 'ignore' ? '标为非订单' : '重新核对'} · ${safe(row.reason)}</li>`).join('');
  return `<details><summary class="text-block">${safe(summary)}</summary><p class="text-block">${safe(order.body)}</p>
    ${importSource(order)}${order.corrected ? `<p class="text-block metadata">修正后 ${safe(order.corrected)}</p>` : ''}
    ${actions ? `<ul class="metadata text-block">${actions}</ul>` : ''}</details>`;
}

function renderSearch(data) {
  $('order-search-results').innerHTML = data.orders.length ? table(['单号 / 会话', '地区与期号', '订单原文', '状态'],
    data.orders.map(order => {
      const scopes = order.scopes.map(scope => `<span class="metadata">${safe(scope.region)} ${safe(scope.issue)} · ${amount(scope.amount)}</span>`).join('');
      const restore = order.status === 'ignored'
        ? `<button type="button" class="quiet" data-action="restore-import" data-id="${order.id}">重新核对</button>` : '';
      return `<tr><td><strong>#${order.id} · ${safe(order.name)}</strong>
        <span class="metadata">${safe(order.sender)} · ${stamp(order.received_at)}</span></td>
        <td>${scopes || '—'}</td><td>${orderText(order)}</td><td>${statusLabel(orderLabels[order.status], order.status === 'review' ? 'warning' : 'normal')}
        ${order.status !== 'ignored' && (order.reason || order.receipt) ? `<span class="metadata">${safe(order.reason || order.receipt)}</span>` : ''}
        ${restore ? `<div class="actions">${restore}</div>` : ''}</td></tr>`;
    })) : empty('没有符合条件的订单。');
}

function renderConnections(data, previous) {
  $('connection-mode').textContent = data.listener_active
    ? data.listener_problem || (data.reply_enabled ? data.outbound || '已启用回执 · 等待发送连接' : '当前只收录消息')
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
    const lookup = {lookup:'查单', lookup_image:'查单图片'}[job.kind];
    const body = lookup ? lookup + (job.content ? ' #' + job.content : ' · 无匹配记录') : job.content;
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

function renderMessageLog(data) {
  const kinds = {text:'文本', image:'图片', voice:'语音', app:'文件、链接或卡片'};
  const states = {received:'已读取', sending:'发送中', sent:'已确认送达', unknown:'发送结果待核对', deferred:'本次未发出'};
  $('message-log-results').innerHTML = data.events.length ? table(['编号 / 时间', '会话 / 发送者', '方向', '类型', '消息摘要', '结果'],
    data.events.map(event => `<tr><td>#${event.id}<span class="metadata">${stamp(event.observed_at)}</span></td>
      <td><strong>${safe(event.chat_name)}</strong><span class="metadata">${safe(event.participant)}</span></td>
      <td>${event.direction === 'received' ? '接收' : '发送'}</td><td>${safe(kinds[event.kind])}</td>
      <td class="text-block">${safe(event.preview)}</td>
      <td>${statusLabel(states[event.state], ['unknown','deferred'].includes(event.state) ? 'warning' : 'normal')}</td></tr>`))
    : empty('当前筛选下没有消息日志。');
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
  else if (name === 'message-log') renderMessageLog(data);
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

function importFields(kind) {
  if (kind === 'forward') return '<label>合并转发 XML<textarea name="content" maxlength="262144" required></textarea></label>';
  return `<label>${importLabels[kind]}文件<input type="file" name="file" accept="${attachmentTypes[kind]}" required></label>
    <p class="metadata">单个文件不超过 12 MB。${kind === 'voice' ? '音频最长 3 分钟。' : ''}请保留原附件以便核对。</p>`;
}

function readAttachment(file) {
  if (!file?.size || file.size > attachmentLimit) throw new Error('附件为空或超过 12 MB。');
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error('无法读取此文件。'));
    reader.onload = () => resolve(reader.result.split(',', 2)[1]);
    reader.readAsDataURL(file);
  });
}

function openEditor(mode, id) {
  if (!state) return;
  const current = state.period;
  const enabled = state.chats.filter((c) => c.enabled);
  const c = state.chats.find((chat) => chat.id === id);
  const m = state.pending.find((message) => message.id === id);
  const order = state.orders.find((row) => row.message_id === id);
  const archived = mode === 'restore-import' ? workspaceState['order-search'].data?.orders.find((row) => row.id === id) : null;
  if (mode === 'ignore-import' && !m?.import_kind) return;
  if (mode === 'restore-import' && archived?.status !== 'ignored') return;
  if ((mode === 'amend' || mode === 'void') && !order?.editable) return;
  if (mode === 'message' && (!enabled.length || !state.periods.some((p) => p.open))) {
    notify('请先新建期号，并在会话名单中添加及启用会话。', 'error');
    return;
  }
  if (mode === 'import' && !enabled.length) {
    notify('请先在会话名单中启用一个会话。', 'error');
    return;
  }
  if (mode === 'import-attach' && !canAttach(m)) return;
  const periodName = `${state.regions[current?.region] || ''} ${safe(current?.issue)}`;
  const orderReason = '<label>操作原因<input name="reason" maxlength="240" required></label>';
  const edits = {
    period: ['新建期号', `<label>地区<select name="region">${regions(current?.region)}</select></label><label>期号<input name="issue" maxlength="48" required placeholder="新澳 2026327，香港 26/109"></label><label>开奖日期（可选）<input name="date" type="date"></label>${cutoffField()}`],
    'period-cutoff': ['设定截止时间', `<p>${periodName} · 到时停止收录，留空可取消定时截止。</p>${cutoffField(current?.cutoff_at)}`],
    chat: [c ? '编辑会话' : '添加会话', `<label>好友备注或群名<input name="name" maxlength="100" value="${safe(c?.name)}" required></label><label>会话类型<select name="kind">${option('group','群聊',c?.kind)}${option('friend','好友',c?.kind)}</select></label><label>默认地区<select name="region">${regions(c?.region)}</select></label><label>微信会话标识（连接器使用）<input name="wechat_id" maxlength="120" value="${safe(c?.wechat_id)}" placeholder="群聊以 @chatroom 结尾"></label><label>允许查报表的微信用户标识<input name="operator_id" maxlength="120" value="${safe(c?.operator_id)}"></label><label>费率代理微信标识（仅群聊）<input name="rate_editor_id" maxlength="120" value="${safe(c?.rate_editor_id)}" placeholder="留空则关闭群内改费率"></label><label class="check"><input name="enabled" type="checkbox" ${c?.enabled ? 'checked' : ''}>启用收录</label><label class="check"><input name="reply" type="checkbox" ${c?.reply ? 'checked' : ''}>允许自动回执和群指令</label>`],
    message: ['手动录入消息', `<label>会话<select name="chat_id">${enabled.map((v) => option(v.id, v.name, chatFilter.value)).join('')}</select></label><label>发送者<input name="sender" maxlength="120" autocomplete="off" required></label><label>消息原文<textarea name="body" maxlength="20000" required></textarea></label>`],
    import: ['导入聊天或附件', `<label>会话<select name="chat_id">${enabled.map((v) => option(v.id, v.name, chatFilter.value)).join('')}</select></label><label>发送者<input name="sender" maxlength="120" autocomplete="off" required></label><label>来源类型<select name="kind"><option value="forward">合并转发</option><option value="image">图片</option><option value="voice">语音</option></select></label><div id="import-fields">${importFields('forward')}</div>`],
    'import-attach': [m?.sha256 ? '重试识别' : '补传附件', `<p>${safe(m?.name)} · 消息 #${m?.id}</p>${m?.sha256 ? '<p>请选择此前上传的同一文件。</p>' : ''}<input type="hidden" name="kind" value="${safe(m?.import_kind)}">${attachmentTypes[m?.import_kind] ? importFields(m.import_kind) : ''}`],
    'ignore-import': ['标为非订单', `<p>${safe(m?.name)} · 消息 #${id} · 原文和附件记录可在查单中查看。</p>${orderReason}`],
    'restore-import': ['重新核对', `<p>${safe(archived?.name)} · 消息 #${id} · 返回原会话的待核对列表。</p>${orderReason}`],
    review: ['核对消息', `<p class="text-block">${safe(m?.reason)}</p>${m ? importSource(m) : ''}<label>核对后的文本<textarea aria-label="核对后的文本" name="body" maxlength="20000" required>${safe(m?.corrected || m?.transcript || (attachmentTypes[m?.import_kind] ? '' : m?.body))}</textarea></label>`],
    amend: ['改单', `<p>订单 #${order?.message_id} · 保留原账期和费率。如订单注明倍率，请保留对应备注。</p><label>修正后的整条订单<textarea aria-label="修正后的整条订单" name="body" maxlength="20000" required>${safe(order?.corrected || order?.body)}</textarea></label>${orderReason}`],
    void: ['撤单', `<p>订单 #${order?.message_id} · 撤销整条订单，统计、风险和结算将扣除本单。</p>${orderReason}`],
    'close-period': ['截止收录', `<p>${periodName} · 截止后保留已入账记录，新的消息不可写入本期。</p>`],
  };
  if (!edits[mode]) return;
  editorMode = mode;
  editingId = id;
  editingRevision = mode === 'ignore-import' ? m.import_revision : (archived?.import_revision ?? order?.revision);
  editorPeriod = current?.id;
  submissionId = ['message', 'import'].includes(mode) ? crypto.randomUUID() : null;
  const [title, html] = edits[mode];
  $('editor-title').textContent = title;
  $('editor-fields').innerHTML = html;
  $('editor-error').hidden = true;
  $('editor-submit').textContent = {'close-period':'确认截止', amend:'保存改单', void:'确认撤单', import:'导入待核对', 'import-attach':'读取附件'}[mode] || '保存';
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
    import:'/api/imports', 'import-attach':'/api/imports/attach',
    'ignore-import':'/api/imports/review-action', 'restore-import':'/api/imports/review-action',
    'close-period':'/api/periods/close',
    'period-cutoff':'/api/periods/cutoff', amend:'/api/orders/change', void:'/api/orders/change', 'reply-review':'/api/replies/review'};
  if (mode === 'chat') Object.assign(values, {id:editingId, enabled:values.enabled === 'on', reply:values.reply === 'on'});
  if (mode === 'review' || mode === 'import-attach') values.id = editingId;
  if (mode === 'reply-review') Object.assign(values, editingReply, {checked:values.checked === 'on'});
  if (mode === 'amend' || mode === 'void') Object.assign(values, {id:editingId, revision:editingRevision, action:mode});
  if (mode === 'ignore-import' || mode === 'restore-import') {
    Object.assign(values, {id:editingId, revision:editingRevision, action:mode === 'ignore-import' ? 'ignore' : 'restore'});
  }
  if (mode === 'message' || mode === 'import') values.submission_id = submissionId;
  if (mode === 'close-period' || mode === 'period-cutoff') values.period_id = editorPeriod;
  const submit = $('editor-submit');
  const buttonText = submit.textContent;
  submit.disabled = true;
  submit.textContent = '保存中…';
  try {
    if (values.file instanceof File) {
      values.attachment = await readAttachment(values.file);
      values.filename = values.file.name;
      delete values.file;
    }
    const result = await api(routes[mode], values);
    dialog.close();
    if (mode === 'reply-review') {
      notify(result.state === 'queued' ? '已重新加入原会话队列。' : '回执处理已保存。');
      await reloadWorkspace('connections');
      return;
    }
    const saved = {amend:'改单已保存。', void:'订单已撤销。', 'period-cutoff':'截止时间已更新。',
      import: result.pending ? `已导入 ${result.pending} 条待核对记录。` : '这批记录已导入。',
      'import-attach':'附件已读取，等待核对。', 'ignore-import':'已标为非订单。', 'restore-import':'已返回待核对。'}[mode] || '已保存';
    notify(result.duplicate ? '该消息已处理。' : (result.status === 'review' ? `已保留待核对 · ${result.reason}` : (result.amount ? `已入账 · ${amount(result.amount)}` : saved)), result.status);
    const chat = mode === 'import' && chatFilter.value ? values.chat_id : chatFilter.value;
    await refresh({period:mode === 'period' ? result.id : periodFilter.value, chat});
    if (mode === 'restore-import') await reloadWorkspace('order-search');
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
      link.download = `六叔统计机器人-${period.region}-${period.issue.replaceAll('/', '-')}-${betReport ? '报表' : i + 1}.png`;
      link.href = URL.createObjectURL(blob);
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    }
  } catch (error) { notify(error.message, 'error'); }
  finally { control.disabled = betReport ? !state.period : !state.draw || !state.orders.length; }
}

function customerNotice(id, message, error = false) {
  const status = $(id);
  status.textContent = message;
  status.hidden = !message;
  status.dataset.error = String(error);
}

function renderCustomers() {
  if (!customerData) return;
  const query = $('customer-search').value.trim().toLowerCase();
  const groupsByCustomer = new Map();
  for (const group of customerData.groups) {
    if (group.customer_id == null) continue;
    const owned = groupsByCustomer.get(group.customer_id) ?? [];
    owned.push(group);
    groupsByCustomer.set(group.customer_id, owned);
  }
  const rows = customerData.customers.flatMap(account => {
    const groups = groupsByCustomer.get(account.id) ?? [];
    if (!query || [account.name, account.username, ...groups.flatMap(group => [group.name, group.wechat_id])]
        .some(value => value.toLowerCase().includes(query))) {
      const status = account.enabled ? (groups.length ? '已启用' : '未绑群') : '已停用';
      return [`<tr><td><strong>${safe(account.name)}</strong></td><td>${safe(account.username)}</td>
        <td>${groups.map(group => `<span class="customer-bound-group">${safe(group.name)} <small class="muted">${safe(group.wechat_id)}</small></span>`).join('') || '—'}</td>
        <td>${status}</td><td><div class="actions">
          <button type="button" data-action="customer-edit" data-id="${account.id}">编辑与绑群</button>
          <button type="button" data-action="customer-password" data-id="${account.id}">重置密码</button>
          <button type="button" data-action="customer-toggle" data-id="${account.id}">${account.enabled ? '停用' : '启用'}</button>
        </div></td></tr>`];
    }
    return [];
  });
  $('customer-list').innerHTML = rows.length ? table(['客户名称','登录账号','授权微信群','状态','操作'], rows)
    : empty(query ? '没有符合条件的客户。' : '暂无客户。点击「开通客户」创建第一个查账账号。');
}

async function loadCustomers() {
  if (customerLoading) return;
  customerLoading = true;
  const add = document.querySelector('[data-action="customer-new"]');
  add.disabled = true;
  customerNotice('customer-status', '正在读取客户账号…');
  try {
    customerData = await api('/api/customers');
    renderCustomers();
    customerNotice('customer-status', '');
  } catch (error) {
    customerData = null;
    $('customer-list').replaceChildren();
    customerNotice('customer-status', error.message, true);
  } finally {
    customerLoading = false;
    add.disabled = !customerData;
  }
}

function updateCustomerGroupOptions() {
  const query = $('customer-group-search').value.trim().toLowerCase();
  for (const label of $('customer-group-options').querySelectorAll('label')) {
    label.hidden = !label.textContent.toLowerCase().includes(query);
  }
  const count = customerForm.querySelectorAll('input[name="group"]:checked').length;
  $('customer-group-count').value = customerMode === 'password' ? '' : `已选 ${count} 个群`;
}

function openCustomer(mode, account) {
  customerMode = mode;
  customerEdit = account;
  customerNotice('customer-status', '');
  customerForm.reset();
  const creating = mode === 'new';
  const resetting = mode === 'password';
  $('customer-dialog-title').textContent = creating ? '开通客户' : resetting ? `重置密码 · ${account.name}` : '编辑客户与绑群';
  $('customer-identity-fields').hidden = resetting;
  $('customer-username-field').hidden = !creating;
  $('customer-password-fields').hidden = mode === 'edit';
  for (const id of ['customer-group-field', 'customer-group-options', 'customer-group-hint']) $(id).hidden = resetting;
  customerForm.elements.name.required = !resetting;
  customerForm.elements.username.required = creating;
  customerForm.elements.password.required = customerForm.elements.confirm.required = mode !== 'edit';
  customerForm.elements.name.value = account?.name || '';
  const ownerNames = new Map(customerData.customers.map(item => [item.id, item.name]));
  $('customer-group-options').innerHTML = customerData.groups.map(group => {
    const owned = group.customer_id != null && group.customer_id === account?.id;
    const occupied = group.customer_id != null && !owned;
    const owner = occupied ? ` · 已归属 ${ownerNames.get(group.customer_id)}` : '';
    const description = owner + (group.listening ? '' : ' · 收录已关闭');
    return `<label${occupied ? ' data-owner' : ''}><input type="checkbox" name="group" value="${safe(group.wechat_id)}"${owned ? ' checked' : ''}${occupied ? ' disabled' : ''}>
      <span>${safe(group.name)}<small>${safe(group.wechat_id + description)}</small></span></label>`;
  }).join('') || '<p class="muted">请先在「会话名单」登记带微信群 ID 的群聊。</p>';
  customerNotice('customer-form-notice', '');
  $('customer-submit').textContent = creating ? '开通账号' : resetting ? '保存新密码' : '保存客户';
  updateCustomerGroupOptions();
  customerDialog.showModal();
  customerForm.elements[resetting ? 'password' : 'name'].focus();
}

function setCustomerBusy(busy) {
  customerBusy = busy;
  $('customer-submit').disabled = busy;
  $('customer-close').disabled = busy;
}

async function saveCustomerAccount(event) {
  event.preventDefault();
  const mode = customerMode;
  const form = new FormData(customerForm);
  const password = form.get('password');
  if (mode !== 'edit' && password !== form.get('confirm')) {
    customerNotice('customer-form-notice', '两次输入的密码不一致。', true);
    customerForm.elements.confirm.focus();
    return;
  }
  const groups = form.getAll('group');
  if (mode === 'new' && !groups.length) {
    customerNotice('customer-form-notice', '请至少选择一个微信群。', true);
    $('customer-group-search').focus();
    return;
  }
  const body = mode === 'new'
    ? {name:form.get('name'), username:form.get('username'), password, groups}
    : {id:customerEdit.id, revision:customerEdit.revision,
      ...(mode === 'password' ? {password} : {name:form.get('name'), groups})};
  setCustomerBusy(true);
  customerNotice('customer-form-notice', '');
  try {
    const result = await api(mode === 'new' ? '/api/customers' : '/api/customers/update', body);
    customerDialog.close();
    customerForm.reset();
    if (mode === 'new') $('customer-search').value = '';
    await loadCustomers();
    if (customerData) {
      customerNotice('customer-status', mode === 'new' ? '客户账号已开通。' : '已保存，原查账会话已失效。');
      document.querySelector(`[data-action="customer-edit"][data-id="${result.id}"]`)?.focus();
    }
  } catch (error) {
    customerNotice('customer-form-notice', error.message, true);
  } finally {
    setCustomerBusy(false);
  }
}

async function toggleCustomer(account, control) {
  const enabled = !account.enabled;
  if (!window.confirm(enabled ? `启用「${account.name}」的查账权限？`
    : `停用「${account.name}」？已有查账会话将失效。`)) return;
  customerBusy = control.disabled = true;
  try {
    await api('/api/customers/update', {id:account.id, revision:account.revision, enabled});
    await loadCustomers();
    if (customerData) customerNotice('customer-status', enabled ? '客户账号已启用。' : '客户账号已停用。');
  } catch (error) {
    await loadCustomers();
    customerNotice('customer-status', error.message, true);
  } finally {
    customerBusy = control.disabled = false;
  }
}

const drawFilters = $('draw-filters');
const drawDialog = $('draw-dialog');
const drawForm = $('draw-review-form');
const drawRegions = {Macau:'新澳', OldMacau:'老澳', HK:'香港'};
const drawLabels = {waiting:'待采集', checking:'采集中', failed:'采集失败', ready:'待核对', saved:'已保存'};
let drawPage, drawBefore, drawScope, drawListRequest = 0;

function drawNotice(id, message, error = false) {
  const node = $(id);
  node.textContent = message;
  node.hidden = !message;
  node.dataset.error = String(error);
}

function drawActions(row, configured) {
  const action = (name, caption, primary = false) => `<button type="button" data-action="draw-${name}" data-id="${row.id}"${primary ? ' class="primary"' : ''}>${caption}</button>`;
  if (row.status === 'saved') return action('view', '查看号码');
  const review = row.status === 'ready' ? action('review', '核对号码', true) : '';
  const retry = configured ? action('collect', row.status === 'waiting' ? '采集' : '重新采集', !review) : '';
  return review + retry + action('manual', '手动录入');
}

function renderDraws() {
  const rows = drawPage.rows.map(row => {
    const feed = drawPage.sources[row.region];
    const status = row.status === 'waiting' && !feed.configured ? '未配置采集' : drawLabels[row.status];
    const time = row.checked_at ? workspaceTimestamps.format(new Date(row.checked_at)) : '—';
    const date = row.draw_date || row.planned_date;
    return `<tr>
      <td><strong>${safe(drawRegions[row.region])} ${safe(row.issue)}</strong><span class="metadata">${safe(date || '')}</span></td>
      <td><strong>${safe(status)}</strong>${row.problem ? `<span class="draw-problem">${safe(row.problem)}</span>` : ''}</td>
      <td><div class="draw-source">${safe(row.source || feed.description || '可手工录入')}</div></td>
      <td>${safe(time)}</td>
      <td><div class="actions">${drawActions(row, feed.configured)}</div></td>
    </tr>`;
  });
  const results = $('draw-results');
  results.innerHTML = rows.length ? table(['地区与期号','采集状态','来源','最近采集（北京时间）','操作'], rows)
    : empty('没有符合条件的期号。可调整筛选条件，或在期次总览新建期号。');
  results.querySelector('table')?.classList.add('draw-management-table');
  $('draw-pages').hidden = !(drawBefore || drawPage.next_before);
  document.querySelector('[data-action="draw-latest"]').hidden = !drawBefore;
  document.querySelector('[data-action="draw-older"]').hidden = !drawPage.next_before;
}

async function loadDraws(before = null) {
  const request = ++drawListRequest;
  const params = new URLSearchParams(new FormData(drawFilters));
  if (before) params.set('before', before);
  drawNotice('draw-list-status', '正在读取开奖状态…');
  try {
    const data = await api('/api/draws?' + params);
    if (request !== drawListRequest) return;
    drawBefore = before;
    drawPage = data;
    renderDraws();
    drawNotice('draw-list-status', '');
  } catch (error) {
    if (request === drawListRequest) drawNotice('draw-list-status', error.message, true);
  }
}

function renderDrawReview() {
  const {mode, preview} = drawScope;
  const manual = mode === 'manual' && !preview;
  const viewing = mode === 'view';
  $('draw-dialog-title').textContent = viewing ? '已保存号码' : preview ? '确认开奖结果'
    : manual ? '手动录入开奖' : '采集开奖';
  $('draw-manual-fields').hidden = drawForm.elements.date.disabled = drawForm.elements.numbers.disabled = !manual;
  $('draw-review-fields').hidden = !preview;
  $('draw-save-impact').hidden = viewing;
  $('draw-edit').hidden = !(mode === 'manual' && preview);
  $('draw-submit').hidden = viewing;
  $('draw-submit').textContent = preview ? '确认号码并保存' : manual ? '预览并核对' : '重新采集';
  $('draw-cancel').textContent = viewing ? '返回列表' : '取消';
  if (!preview) return;
  const ball = (n, special = false) => `<span class="ball${special ? ' extra' : ''}">${two(n)}</span>`;
  $('draw-number-list').innerHTML = `<div class="draw-number-group"><strong>平码</strong><div class="balls">${preview.numbers.slice(0,6).map(n => ball(n)).join('')}</div></div>
    <div class="draw-number-group"><strong>特码</strong><div class="balls">${ball(preview.numbers[6], true)}</div></div>`;
  $('draw-number-heading').textContent = viewing ? '七个开奖号' : '核对号码';
  $('draw-review-source').textContent = `开奖日期 ${preview.draw_date} · ${preview.source}`;
}

function setDrawBusy(scope, busy, saving = false) {
  scope.busy = busy;
  scope.saving = saving && busy;
  $('draw-submit').disabled = $('draw-edit').disabled = busy;
  $('draw-cancel').disabled = $('draw-close').disabled = scope.saving;
}

function openDraw(row, mode) {
  if (drawDialog.open || !row) return;
  drawScope = {row, mode, preview: mode === 'review' || mode === 'view' ? row : null, busy:false};
  drawForm.reset();
  drawForm.elements.date.value = row.planned_date || row.draw_date || '';
  $('draw-period-name').textContent = `${drawRegions[row.region]} · ${row.issue} 期`;
  drawNotice('draw-dialog-status', '');
  setDrawBusy(drawScope, false);
  renderDrawReview();
  drawDialog.showModal();
  if (drawScope.preview) $('draw-number-heading').focus();
  else if (mode === 'manual') drawForm.elements.date.focus();
  else submitDraw(drawScope);
}

async function updateDrawViews() {
  if (activeTab === 'draws') await loadDraws(drawBefore);
  try { await refresh(); }
  catch (error) { notify(`账本显示刷新失败 · ${error.message}`, 'error'); }
}

async function submitDraw(scope) {
  if (!scope || scope !== drawScope || !drawDialog.open || scope.busy || scope.mode === 'view') return;
  const {row, mode, preview} = scope;
  const period_id = row.id;
  setDrawBusy(scope, true, Boolean(preview));
  drawNotice('draw-dialog-status', preview ? '正在保存开奖…' : mode === 'manual' ? '正在校验号码…' : '正在采集开奖…');
  try {
    if (preview) {
      const payload = mode === 'manual'
        ? {period_id, date:preview.draw_date, numbers:preview.numbers, review:preview.review}
        : {period_id, attempt:preview.attempt};
      await api('/api/draws', payload);
      drawDialog.close();
      notify(`${drawRegions[row.region]} ${row.issue} 期开奖结果已保存。`);
      await updateDrawViews();
      return;
    }
    let candidate;
    if (mode === 'manual') {
      const raw = drawForm.elements.numbers.value.normalize('NFKC').trim();
      const numbers = /^\d{1,2}(?:[. ,，、\s-]+\d{1,2}){6}$/.test(raw) ? raw.match(/\d+/g).map(Number) : [];
      candidate = await api('/api/draws/preview', {period_id, date:drawForm.elements.date.value, numbers});
    } else candidate = await api('/api/draws/sync', {period_id});
    if (mode !== 'manual') await updateDrawViews();
    if (scope !== drawScope || !drawDialog.open) return;
    if (candidate.status === 'failed') {
      drawNotice('draw-dialog-status', candidate.problem, true);
      return;
    }
    scope.preview = candidate;
    drawNotice('draw-dialog-status', '');
    renderDrawReview();
    $('draw-number-heading').focus();
  } catch (error) {
    if (scope === drawScope) drawNotice('draw-dialog-status', error.message, true);
  } finally {
    if (scope === drawScope) setDrawBusy(scope, false);
  }
}

function manageDraw(action, id) {
  if (action === 'draw-refresh') { loadDraws(drawBefore); return; }
  if (action === 'draw-older') { if (drawPage?.next_before) loadDraws(drawPage.next_before); return; }
  if (action === 'draw-latest') { loadDraws(); return; }
  const fromOverview = action.startsWith('draw-overview-');
  let row = drawPage?.rows.find(candidate => candidate.id === Number(id));
  if (fromOverview) {
    if (!state?.period || state.draw) return;
    row = {...state.period, ...state.draw_collection, planned_date:state.period.draw_date};
  }
  openDraw(row, action.replace(/^draw-(overview-)?/, ''));
}

drawFilters.addEventListener('submit', event => { event.preventDefault(); loadDraws(); });
drawFilters.elements.region.addEventListener('change', () => loadDraws());
drawForm.addEventListener('submit', event => { event.preventDefault(); submitDraw(drawScope); });
drawDialog.addEventListener('cancel', event => { if (drawScope?.saving) event.preventDefault(); });
drawDialog.addEventListener('close', () => { if (!drawDialog.open) drawScope = null; });
$('draw-close').addEventListener('click', () => drawDialog.close());
$('draw-cancel').addEventListener('click', () => drawDialog.close());
$('draw-edit').addEventListener('click', () => {
  if (!drawScope || drawScope.busy) return;
  drawScope.preview = null;
  drawNotice('draw-dialog-status', '');
  renderDrawReview();
  drawForm.elements.numbers.focus();
});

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
    if (tab === 'draws') {
      loadDraws();
      $('page-title').focus({preventScroll:true});
    }
    if (tab === 'customers') {
      loadCustomers();
      $('page-title').focus({preventScroll:true});
    }
    if (control.dataset.replyFilter) $('connections-filters').elements.state.value = control.dataset.replyFilter;
    if (workspaceState[tab]) reloadWorkspace(tab);
    if (control.dataset.replyFilter) $('reply-title').focus();
    if (tab === 'overview') loadOverviewHealth();
    if (control.closest('#attention') && !control.dataset.replyFilter) $('page-title').focus({preventScroll:true});
  } else if (workspace) reloadWorkspace(workspace, page === 'older' ? workspaceState[workspace].data?.next_before : null);
  else if (action === 'review-reply') openReplyReview(Number(id), control.dataset.choice);
  else if (action === 'chat-rates') openChatRates(Number(id));
  else if (action === 'chat-aliases') openChatAliases(Number(id));
  else if ((action === 'alias-edit' || action === 'alias-delete') && !aliasBusy) {
    const row = aliasData?.aliases.find(item => item.id === Number(id));
    if (!row) return;
    if (action === 'alias-edit') { editAlias(row); chatAliasForm.elements.alias.focus(); }
    else if (window.confirm(`删除别名「${row.alias}」？`)) saveAlias({id:row.id, revision:row.revision}, true);
  }
  else if (action === 'scenario') openScenario();
  else if (action === 'transfer') openTransfers(Number(id));
  else if (action === 'recipient') openRecipient();
  else if (action === 'portal-accounts') openPortalAccounts();
  else if (action === 'portal-revoke') revokePortalAccount(Number(id));
  else if (action?.startsWith('draw-')) manageDraw(action, id);
  else if (action?.startsWith('customer-')) {
    if (customerBusy || customerLoading) return;
    if (action === 'customer-refresh') loadCustomers();
    else if (action === 'customer-new' && customerData) openCustomer('new');
    else {
      const account = customerData?.customers.find(item => item.id === Number(id));
      if (!account) return;
      if (action === 'customer-edit') openCustomer('edit', account);
      else if (action === 'customer-password') openCustomer('password', account);
      else if (action === 'customer-toggle') toggleCustomer(account, control);
    }
  }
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
$('editor-form').addEventListener('change', (event) => {
  if (editorMode === 'import' && event.target.name === 'kind') {
    $('import-fields').innerHTML = importFields(event.target.value);
  }
});
scenarioForm.addEventListener('submit', runScenario);
transferDialog.addEventListener('submit', saveTransfer);
transferDialog.addEventListener('cancel', (event) => { if (transferScope?.busy) event.preventDefault(); });
recipientDialog.addEventListener('submit', saveRecipientCash);
recipientDialog.addEventListener('cancel', (event) => { if (recipientScope?.busy) event.preventDefault(); });
recipientDialog.addEventListener('change', async (event) => {
  const selector = event.target;
  if (selector.id !== 'recipient-filter') return;
  const scope = recipientScope;
  scope.busy = selector.disabled = true;
  try { await loadRecipient(scope, selector.value); }
  catch (error) {
    if (scope === recipientScope && recipientDialog.open) {
      selector.value = scope.selected;
      recipientStatus(error.message, true);
    }
  } finally { scope.busy = selector.disabled = false; }
});
portalAccountForm.addEventListener('submit', savePortalAccount);
$('customer-search').addEventListener('input', renderCustomers);
$('customer-group-search').addEventListener('input', updateCustomerGroupOptions);
customerForm.addEventListener('change', event => {
  if (event.target.name === 'group') updateCustomerGroupOptions();
});
customerForm.addEventListener('submit', saveCustomerAccount);
customerDialog.addEventListener('cancel', event => { if (customerBusy) event.preventDefault(); });
customerDialog.addEventListener('close', () => customerForm.reset());
$('customer-close').addEventListener('click', () => customerDialog.close());
portalAccountForm.addEventListener('change', (event) => {
  if (event.target.name === 'chat' || event.target.name === 'role') {
    portalStatus('');
    loadPortalSubjects();
  }
});
portalAccountsDialog.addEventListener('close', hidePortalCode);
portalAccountsDialog.addEventListener('cancel', (event) => { if (portalAccountBusy) event.preventDefault(); });
portalAccountsDialog.addEventListener('submit', (event) => {
  if (portalAccountBusy && event.target !== portalAccountForm) event.preventDefault();
});
$('portal-copy').addEventListener('click', async () => {
  const input = $('portal-code');
  try {
    await navigator.clipboard.writeText(input.value);
    portalStatus('访问码已复制。');
  } catch (_error) {
    input.focus();
    input.select();
  }
});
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
  if (document.hidden || drawDialog.open || dialog.open || chatRatesDialog.open || scenarioDialog.open || transferDialog.open || recipientDialog.open || portalAccountsDialog.open) return;
  if (activeTab === 'overview') loadOverviewHealth();
  if (activeTab === 'connections') reloadWorkspace('connections', workspaceState.connections.before);
  else if (activeTab === 'message-log') {
    if (!workspaceState['message-log'].before) reloadWorkspace('message-log');
  }
  else if (!['rates','order-search'].includes(activeTab)) refresh({repaint:false}).catch((e) => notify(e.message, 'error'));
}, 6000);
