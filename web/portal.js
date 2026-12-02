'use strict';

const $ = id => document.getElementById(id);
const safe = value => String(value ?? '').replace(/[&<>"']/g, char =>
  ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[char]));
const money = new Intl.NumberFormat('zh-CN', {maximumFractionDigits:2});
const date = new Intl.DateTimeFormat('zh-CN', {
  timeZone:'Asia/Shanghai', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hour12:false
});
const formatted = value => value == null ? '待开奖' : money.format(value);
const numbers = values => values.map(value => typeof value === 'number' ? String(value).padStart(2,'0') : safe(value)).join(' · ');
const stamp = value => date.format(new Date(value));
const stateNames = {posted:'已入账', void:'已撤销'};
const scenarioSubmit = $('scenario-form').querySelector('button[type="submit"]');
const sessionChangeKey = 'sixcount.portal.session-change';
let current;
let accountId;
let loadId = 0;
let scenarioId = 0;
let loadedQuery = '';

async function request(path, body, expectedAccount) {
  const headers = {};
  if (expectedAccount != null) headers['X-SixCount-Account'] = expectedAccount;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, body === undefined ? {headers} : {
    method:'POST', headers, body:JSON.stringify(body)
  });
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error || '连接失败');
    error.status = response.status;
    throw error;
  }
  return data;
}

function notifySessionChange() {
  try { localStorage.setItem(sessionChangeKey, crypto.randomUUID()); }
  catch { /* Requests still check the account when storage is unavailable. */ }
}

function notice(text, error = false) {
  $('notice').textContent = text;
  $('notice').dataset.error = String(error);
  $('notice').hidden = !text;
}

function resetScenario(disabled = false) {
  scenarioId += 1;
  $('scenario-output').replaceChildren();
  scenarioSubmit.disabled = disabled;
}

function showLogin(message = '') {
  loadId += 1;
  current = null;
  accountId = null;
  loadedQuery = '';
  resetScenario();
  for (const id of ['records', 'number-risk-items', 'totals', 'period', 'group']) $(id).replaceChildren();
  for (const id of ['risk', 'period-field', 'group-field', 'search-form', 'more']) $(id).hidden = true;
  $('search-form').reset();
  $('scenario-form').reset();
  $('login-form').reset();
  $('password-login-form').reset();
  $('identity').textContent = '';
  $('identity').hidden = true;
  $('board').hidden = true;
  $('login').hidden = false;
  notice(message, Boolean(message));
}

function showBoard(profile) {
  accountId = profile.id;
  $('identity').textContent = `${profile.role_name} · ${profile.name}`;
  $('identity').hidden = false;
  $('login').hidden = true;
  $('board').hidden = false;
  $('board-title').textContent = profile.role === 'recipient' ? '接手人对账' : '账单与风险';
  if (profile.role === 'customer') $('board-title').textContent = '我的账单';
}

function figures(values) {
  return '<dl class="figures">' + values.map(([label, value]) =>
    `<div><dt>${label}</dt><dd>${safe(value)}</dd></div>`).join('') + '</dl>';
}

function drawNote(draw) {
  return draw ? `<p class="section-note">本期结果 ${numbers(draw.slice(0,6))} + ${numbers(draw.slice(6))}</p>`
    : '<p class="section-note">本期尚未保存开奖。</p>';
}

function orderRows(rows) {
  return rows.map(row => `<article class="entry">
    <div class="entry-audit"><h2>#${row.message_id} · ${safe(row.chat)}</h2><span class="money">${formatted(row.amount)}</span></div>
    <p class="muted">${safe(row.sender)} · ${stamp(row.received_at)} · ${stateNames[row.status] || '已记录'}</p>
    <details><summary>查看原文</summary><p>${safe(row.body)}</p>
    ${row.corrected ? `<p class="muted">复核后</p><p>${safe(row.corrected)}</p>` : ''}</details></article>`).join('');
}

function balance(value) {
  if (value == null) return '待开奖';
  if (Number(value) === 0) return '0';
  return (Number(value) < 0 ? '待付 ' : '待收 ') + value.replace(/^-/, '');
}

function recipientRows(workspace) {
  const {statement} = workspace;
  $('totals').innerHTML = drawNote(workspace.numbers) + figures([
    ['有效飞出本金', statement.principal], ['预计回收返水', statement.estimated_rebate],
    ['预计回收赔付', statement.payout ?? '待开奖'], ['对账试算差额', balance(statement.due)],
    ['已实际收款', statement.received], ['已实际付款', statement.paid], ['扣除实际往来后', balance(statement.outstanding)]
  ]) + '<p class="section-note">按登记费率试算，舍入和独立佣金待确认。</p>';
  const transfers = statement.transfers.map(transfer => `<details class="entry">
    <summary>飞单 #${transfer.id} · ${stamp(transfer.created_at)}${transfer.voided_at ? ' · 已撤销' : ''}</summary>
    <ul>${transfer.lines.map(line => `<li>${safe(line.name)} ${numbers(line.content)} · 金额 ${safe(line.amount)} · 赔率 ${safe(line.odds)} · 返水 ${safe(line.rebate_rate)}%${line.payout == null ? '' : ` · 预计赔付 ${safe(line.payout)}`}</li>`).join('')}</ul></details>`).join('');
  const payments = statement.payments.map(payment => `<p class="entry">
    ${payment.direction === 'received' ? '收款' : '付款'} ${safe(payment.amount)} · ${stamp(payment.created_at)}${payment.voided_at ? ' · 已撤销' : ''}</p>`).join('');
  $('records').innerHTML = '<h2>飞单明细</h2>' + (transfers || '<p class="muted">暂无飞单。</p>')
    + '<h2>实际往来</h2>' + (payments || '<p class="muted">暂无往来记录。</p>');
}

function render(data, append) {
  showBoard(data.profile);
  const {workspace, period} = data;
  $('group-field').hidden = !data.groups;
  if (data.groups) {
    $('group').innerHTML = '<option value="">全部授权群</option>' + data.groups.map(item =>
      `<option value="${item.id}"${item.id === data.group ? ' selected' : ''}>${safe(item.name)}</option>`).join('');
  }
  $('period-field').hidden = !period;
  $('period').innerHTML = data.periods.map(item =>
    `<option value="${item.id}"${item.id === period?.id ? ' selected' : ''}>${safe(item.region)} · ${safe(item.issue)}</option>`).join('');
  $('risk').hidden = !workspace?.risk || !workspace.count;
  $('search-form').hidden = !workspace || data.profile.role === 'recipient';
  $('more').hidden = !workspace?.next_before;
  if (!workspace) {
    $('totals').replaceChildren();
    $('records').innerHTML = '<p class="muted">当前账号暂无账期记录。</p>';
    return;
  }
  if (data.profile.role === 'recipient') {
    recipientRows(workspace);
    return;
  }
  const settled = workspace.settlement;
  $('totals').innerHTML = drawNote(workspace.numbers) + figures([
    ['入账金额', formatted(workspace.total)], ['订单', workspace.count],
    [data.profile.role === 'customer' ? '命中赔付' : '赔付', formatted(settled?.payout)], ['返水', formatted(settled?.rebate)],
    ...(data.profile.role === 'customer' ? [] : [['账本净额', formatted(settled?.net)]])
  ]);
  if (workspace.risk && workspace.count) {
    $('number-risk-items').innerHTML = `<div class="number-grid">${workspace.risk.numbers.map(row =>
      `<span class="${Number(row.net) < 0 ? 'negative' : ''}"><b>${numbers([row.number])}</b>${formatted(row.net)}</span>`).join('')}</div>`;
    if (!append) {
      $('scenario-form').elements.numbers.value = workspace.numbers?.join(' ') || '';
    }
  }
  if (append) $('records').insertAdjacentHTML('beforeend', orderRows(workspace.orders));
  else $('records').innerHTML = workspace.orders.length ? orderRows(workspace.orders)
    : `<p class="muted">${loadedQuery ? '没有符合条件的订单。' : '此范围在当前账期暂无订单。'}</p>`;
}

function handleError(error) {
  if (error.status === 401) showLogin('登录已失效，请重新登录。');
  else if (error.status === 409) bootstrap();
  else notice(error.message, true);
}

async function load(period, {append = false, group = current?.group} = {}) {
  const id = ++loadId;
  if (!append) resetScenario(true);
  const query = new URLSearchParams();
  if (period) query.set('period', period);
  if (group) query.set('group', group);
  const search = append ? loadedQuery : $('search-form').elements.q.value.trim();
  if (search) query.set('q', search);
  if (append && current?.workspace?.next_before) query.set('before', current.workspace.next_before);
  $('refresh').disabled = $('more').disabled = $('group').disabled = $('period').disabled = true;
  notice('正在读取账本…');
  try {
    const data = await request('/api/workspace?' + query, undefined, accountId);
    if (id !== loadId) return;
    current = data;
    loadedQuery = search;
    render(data, append);
    notice('');
  } catch (error) {
    if (id === loadId) handleError(error);
  } finally {
    if (id === loadId) {
      $('refresh').disabled = $('more').disabled = $('group').disabled = $('period').disabled = false;
      if (!append) scenarioSubmit.disabled = false;
    }
  }
}

async function bootstrap() {
  showLogin();
  const id = loadId;
  notice('正在连接账本…');
  try {
    const {profile} = await request('/api/profile');
    if (id !== loadId) return;
    if (profile) {
      showBoard(profile);
      await load();
    } else notice('');
  } catch (error) { if (id === loadId) notice(error.message, true); }
}

$('login-mode').addEventListener('click', () => {
  const codeMode = $('login-form').hidden;
  const code = $('login-form');
  const password = $('password-login-form');
  code.hidden = !codeMode;
  password.hidden = codeMode;
  (codeMode ? password : code).reset();
  $('login-help').textContent = codeMode ? '输入管理员发给你的访问码。' : '使用管理员开通的账号查看名下群账单。';
  $('login-mode').textContent = codeMode ? '使用账号密码登录' : '使用访问码登录';
  (codeMode ? code.elements.code : password.elements.username).focus();
  notice('');
});

async function signIn(event) {
  event.preventDefault();
  const fields = event.currentTarget.elements;
  const payload = fields.code ? {code:fields.code.value.trim()}
    : {username:fields.username.value.trim(), password:fields.password.value};
  const button = event.submitter;
  const id = ++loadId;
  button.disabled = $('login-mode').disabled = true;
  try {
    const {profile} = await request('/api/login', payload);
    if (id !== loadId) return;
    notifySessionChange();
    showLogin();
    showBoard(profile);
    await load();
  } catch (error) { if (id === loadId) notice(error.message, true); }
  finally { button.disabled = $('login-mode').disabled = false; }
}

$('login-form').addEventListener('submit', signIn);
$('password-login-form').addEventListener('submit', signIn);
$('logout').addEventListener('click', async () => {
  $('logout').disabled = true;
  try {
    await request('/api/logout', {}, accountId);
    notifySessionChange();
    showLogin();
  }
  catch (error) { handleError(error); }
  finally { $('logout').disabled = false; }
});
$('period').addEventListener('change', () => load($('period').value));
$('group').addEventListener('change', () => load(current?.period?.id, {group:$('group').value}));
$('refresh').addEventListener('click', () => load(current?.period?.id));
$('more').addEventListener('click', () => load(current?.period?.id, {append:true}));
$('search-form').addEventListener('submit', event => {
  event.preventDefault();
  load(current?.period?.id);
});
$('scenario-form').addEventListener('submit', async event => {
  event.preventDefault();
  const period = current?.period?.id;
  if (!period) return;
  const raw = event.currentTarget.elements.numbers.value.normalize('NFKC').trim();
  const balls = /^\d{1,2}(?:[. ,，、-]+\d{1,2}){6}$/.test(raw) ? raw.match(/\d+/g).map(Number) : [];
  const output = $('scenario-output');
  if (balls.length !== 7 || new Set(balls).size !== 7 || balls.some(n => n < 1 || n > 49)) {
    output.textContent = '请输入 7 个互不相同的 01–49 号码。';
    return;
  }
  const id = ++scenarioId;
  scenarioSubmit.disabled = true;
  output.textContent = '正在试算…';
  try {
    const data = await request('/api/scenario', {period_id:period, numbers:balls}, accountId);
    if (id !== scenarioId) return;
    const result = data.global;
    const interval = result.proven ? formatted(result.worst_found)
      : `${formatted(result.lower_bound)} 至 ${formatted(result.worst_found)}`;
    output.innerHTML = `<p>预计赔付 ${formatted(data.total.payout)} · 返水 ${formatted(data.total.rebate)} · 预计净额 ${formatted(data.total.net)}</p>
      <p>固定平码最差为特码 ${numbers([data.fixed_regular.worst.special])} · ${formatted(data.fixed_regular.worst.net)}。</p>
      <p>全局最差 ${result.proven ? '已证实为' : '区间为'} ${interval}。</p>
      ${data.retained ? `<p>飞单后自留试算净额 ${formatted(data.retained.net)}。接手方的舍入和独立佣金待确认。</p>` : ''}`;
  } catch (error) { if (id === scenarioId) handleError(error); }
  finally { if (id === scenarioId) scenarioSubmit.disabled = false; }
});
window.addEventListener('storage', event => { if (event.key === sessionChangeKey) bootstrap(); });
window.addEventListener('pageshow', event => { if (event.persisted) bootstrap(); });
async function checkSession() {
  if (!accountId || document.hidden) return;
  const expected = accountId;
  const id = loadId;
  try {
    const {profile} = await request('/api/profile');
    if (expected !== accountId || id !== loadId) return;
    if (!profile) showLogin('登录已失效，请重新登录。');
    else if (profile.id !== expected) bootstrap();
  } catch { /* Loading the ledger still reports network errors. */ }
}
document.addEventListener('visibilitychange', checkSession);
setInterval(checkSession, 30_000);
bootstrap();
