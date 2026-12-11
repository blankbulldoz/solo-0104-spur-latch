import {describe, request} from './wire.js';
import {render} from './map.js';

const $ = selector => document.querySelector(selector);
const fields = {
  obtain: ['arena', 'owner', 'start', 'end', 'until'],
  wait: ['arena', 'owner', 'start', 'end', 'until'],
  transfer: ['ticket', 'owner', 'start', 'end'],
  renew: ['ticket', 'until'], release: ['ticket'], permit: ['ticket', 'arena', 'start', 'end'], clock: ['clock'],
};
const WAIT_STATE_TEXT = {waiting: '候补中', granted: '已授票', expired: '已过期', canceled: '已取消'};
const command = $('#command');
let view = null;
let arena = '';
let refreshVersion = 0;
let waitVersion = 0;

function toggleFields() {
  const names = fields[$('#action').value];
  for (const label of command.querySelectorAll('[data-field]')) {
    label.hidden = !names.includes(label.dataset.field);
    label.querySelector('input').required = !label.hidden;
  }
  command.querySelector('.range').hidden = !names.includes('start');
}

function select(grant) {
  $('#action').value = 'permit';
  for (const name of ['arena', 'start', 'end', 'ticket']) command.elements[name].value = grant[name];
  toggleFields();
  $('#action').focus();
}

function selectWait(wait) {
  $('#action').value = 'permit';
  for (const name of ['arena', 'start', 'end']) command.elements[name].value = wait[name];
  command.elements.ticket.value = wait.ticket || '';
  toggleFields();
  $('#action').focus();
}

function waitRow(node, value) {
  const cell = document.createElement('td');
  if (value !== undefined) cell.textContent = value;
  node.append(cell);
  return cell;
}

function renderWaits(waits) {
  const table = $('#waits');
  table.replaceChildren();
  $('#wait-empty').hidden = Boolean(waits.length);
  for (const wait of waits) {
    const row = document.createElement('tr');
    waitRow(row, wait.seq);
    waitRow(row, wait.arena);
    waitRow(row, `[${wait.start}, ${wait.end})`);
    waitRow(row, wait.owner);
    const stateCell = waitRow(row);
    const badge = document.createElement('span');
    badge.className = `state state-${wait.state}`;
    badge.textContent = WAIT_STATE_TEXT[wait.state] || wait.state;
    stateCell.append(badge);
    const ticketCell = waitRow(row);
    if (wait.ticket) {
      const button = document.createElement('button');
      button.className = 'ticket';
      button.textContent = wait.ticket.slice(0, 8);
      button.title = wait.ticket;
      button.setAttribute('aria-label', `使用候补领到的票据 ${wait.ticket}`);
      button.onclick = () => selectWait(wait);
      ticketCell.append(button);
    } else {
      ticketCell.textContent = '—';
    }
    const opCell = waitRow(row);
    if (wait.state === 'waiting') {
      const cancel = document.createElement('button');
      cancel.className = 'cancel-wait';
      cancel.textContent = '取消候补';
      cancel.onclick = async () => {
        cancel.disabled = true;
        try {
          await request('wait/cancel', {id: wait.id});
          show(`候补 ${wait.seq} 已取消 · 提交完成`);
          await refresh();
        } catch (error) {
          show(error.message, true);
          cancel.disabled = false;
        }
      };
      opCell.append(cancel);
    } else {
      opCell.textContent = '—';
    }
    table.append(row);
  }
}

async function refreshWaits() {
  const attempt = ++waitVersion;
  try {
    const value = await request('waitlist');
    if (attempt !== waitVersion) return;
    renderWaits(value.waits);
  } catch {
    // 轮询失败时保留上一次队列视图，主刷新会展示连接错误。
  }
}

function show(message, error = false) {
  $('#result').hidden = false;
  $('#result').textContent = message;
  $('#result').dataset.error = error;
}

async function refresh() {
  const attempt = ++refreshVersion;
  const params = new URLSearchParams();
  if (view) params.set('view', view);
  if (arena) params.set('arena', arena);
  try {
    const [state, status, queue] = await Promise.all([
      request(`grants?${params}`), request('status'), request('waitlist')]);
    if (attempt !== refreshVersion) return;
    $('#connection').textContent = status.writable ? '卷在线' : '卷只读';
    $('#clock').textContent = state.clock;
    $('#revision').textContent = status.revision;
    $('#durable').textContent = status.durable;
    $('#runs').textContent = status.runs.length;
    $('#view-label').textContent = view ? `固定于提交 ${state.revision} · 时钟 ${state.clock}` : '现行视图';
    $('#pin').disabled = Boolean(view);
    $('#unpin').disabled = !view;
    $('#recovery').textContent = `本次重开重放 ${status.recovery.replayed} 笔，截断 ${status.recovery.truncated_bytes} 字节，耗时 ${status.recovery.open_ms} 毫秒`;
    render(state.grants, select);
    renderWaits(queue.waits);
  } catch (error) {
    if (attempt !== refreshVersion) return;
    if (view && error.code === 'unknown_view') {
      view = null;
      show(error.message, true);
      await refresh();
      return;
    }
    $('#connection').textContent = '暂时无法读取';
    show(error.message, true);
  }
}

command.onsubmit = async event => {
  event.preventDefault();
  const kind = $('#action').value;
  const data = Object.fromEntries(fields[kind].map(name => {
    const field = command.elements[name];
    return [name, field.type === 'number' ? field.valueAsNumber : field.value.trim()];
  }));
  const submit = command.querySelector('button');
  submit.disabled = true;
  try {
    const value = await request(kind, data);
    if (kind === 'permit') show(`提交 ${value.revision}：${value.allowed ? '允许写入' : describe(value.reason)}`, !value.allowed);
    else if (kind === 'wait') {
      if (value.wait.state === 'granted' && value.grant) {
        show(`候补 ${value.wait.seq} 入队即满足 · 提交 ${value.revision} · 领到完整区间票据 ${value.grant.ticket}`);
      } else {
        show(`候补 ${value.wait.seq} 已入队（同域第 ${value.position} 位）· 提交 ${value.revision}，释放或到期后自动签票，可在下方队列查看领到的票据`);
      }
    }
    else if (kind === 'transfer') show(`交接已确认 · 提交 ${value.revision} · 接手票 ${value.recipient.ticket} · 原方残片 ${value.residuals.length} 段`);
    else if (kind === 'clock') show(`时钟已推进至 ${value.clock}，${value.expired.length} 张票据到期`);
    else show(`操作已确认 · 提交 ${value.revision}${value.grant ? ` · 票据 ${value.grant.ticket}` : ''}`);
    await refresh();
  } catch (error) { show(error.message, true); }
  finally { submit.disabled = false; }
};

$('#action').onchange = toggleFields;
$('#refresh').onclick = refresh;
$('#wait-refresh').onclick = refreshWaits;
setInterval(() => { if (!document.hidden) refreshWaits(); }, 2000);
$('#filter').onsubmit = event => { event.preventDefault(); arena = event.currentTarget.elements.arena.value.trim(); refresh(); };
$('#pin').onclick = async () => {
  $('#pin').disabled = true;
  try { view = (await request('pin', {})).view; await refresh(); }
  catch (error) { show(error.message, true); $('#pin').disabled = false; }
};
$('#unpin').onclick = async () => {
  $('#unpin').disabled = true;
  try { await request('unpin', {view}); view = null; await refresh(); }
  catch (error) { show(error.message, true); await refresh(); }
};
for (const button of document.querySelectorAll('[data-job]')) {
  button.onclick = async () => {
    const output = $('#job');
    button.disabled = true;
    try {
      let job = await request(button.dataset.job, {});
      output.textContent = '维护正在进行';
      for (let retry = 0; retry < 200 && ['queued', 'running'].includes(job.state); retry++) {
        await new Promise(resolve => setTimeout(resolve, 150));
        job = await request(`jobs/${job.job}`);
      }
      output.textContent = {completed: '维护已完成', failed: '维护失败，请重开核对卷状态'}[job.state] || '维护仍在进行';
      await refresh();
    } catch (error) { output.textContent = error.message; }
    finally { button.disabled = false; }
  };
}
toggleFields();
refresh();
