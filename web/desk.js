import {describe, request} from './wire.js';
import {render} from './map.js';

const $ = selector => document.querySelector(selector);
const fields = {
  obtain: ['arena', 'owner', 'start', 'end', 'until'], transfer: ['ticket', 'owner', 'start', 'end'],
  transfers: ['ticket', 'pieces'],
  renew: ['ticket', 'until'], release: ['ticket'], permit: ['ticket', 'arena', 'start', 'end'], clock: ['clock'],
};
const command = $('#command');
let view = null;
let arena = '';
let refreshVersion = 0;

function pieceRow() {
  const row = document.createElement('div');
  row.className = 'piece-row';
  row.innerHTML = '<label>接手人<input name="owner" maxlength="48" value="北槽"></label>'
    + '<label>起点<input type="number" name="start" min="0"></label>'
    + '<label>终点<input type="number" name="end" min="1"></label>'
    + '<button type="button" class="drop">移除</button>';
  row.querySelector('.drop').onclick = () => row.remove();
  return row;
}

function addPiece(values = {}) {
  const row = pieceRow();
  for (const name of ['owner', 'start', 'end']) {
    if (values[name] !== undefined) row.querySelector(`[name="${name}"]`).value = values[name];
  }
  $('#piece-rows').append(row);
}

function toggleFields() {
  const names = fields[$('#action').value];
  for (const label of command.querySelectorAll('[data-field]')) {
    label.hidden = !names.includes(label.dataset.field);
    for (const input of label.querySelectorAll('input')) input.required = !label.hidden && input.name !== 'start' && input.name !== 'end';
  }
  command.querySelector('.range').hidden = !names.includes('start');
}

function select(grant) {
  $('#action').value = 'permit';
  for (const name of ['arena', 'start', 'end', 'ticket']) command.elements[name].value = grant[name];
  toggleFields();
  $('#action').focus();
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
    const [state, status] = await Promise.all([request(`grants?${params}`), request('status')]);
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
  let data;
  if (kind === 'transfers') {
    data = {ticket: command.elements.ticket.value.trim(), pieces: [...$('#piece-rows').children].map(row => ({
      owner: row.querySelector('[name="owner"]').value.trim(),
      start: row.querySelector('[name="start"]').valueAsNumber,
      end: row.querySelector('[name="end"]').valueAsNumber,
    }))};
  } else {
    data = Object.fromEntries(fields[kind].map(name => {
      const field = command.elements[name];
      return [name, field.type === 'number' ? field.valueAsNumber : field.value.trim()];
    }));
  }
  const submit = command.querySelector('button.primary');
  submit.disabled = true;
  try {
    const value = await request(kind, data);
    if (kind === 'permit') show(`提交 ${value.revision}：${value.allowed ? '允许写入' : describe(value.reason)}`, !value.allowed);
    else if (kind === 'transfer') show(`交接已确认 · 提交 ${value.revision} · 接手票 ${value.recipient.ticket} · 原方残片 ${value.residuals.length} 段`);
    else if (kind === 'transfers') show(`多方交接已确认 · 提交 ${value.revision} · 接手票 ${value.recipients.length} 张 · 原方残片 ${value.residuals.length} 段`);
    else if (kind === 'clock') show(`时钟已推进至 ${value.clock}，${value.expired.length} 张票据到期`);
    else show(`操作已确认 · 提交 ${value.revision}${value.grant ? ` · 票据 ${value.grant.ticket}` : ''}`);
    await refresh();
  } catch (error) { show(error.message, true); }
  finally { submit.disabled = false; }
};

$('#add-piece').onclick = () => addPiece();
$('#action').onchange = toggleFields;
$('#refresh').onclick = refresh;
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
addPiece({owner: '北槽', start: 0, end: 16});
addPiece({owner: '南槽', start: 32, end: 64});
refresh();
