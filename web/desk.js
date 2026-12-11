import {describe, request} from './wire.js';
import {render, renderReceipts} from './map.js';

const $ = selector => document.querySelector(selector);
const fields = {
  obtain: ['arena', 'owner', 'start', 'end', 'until'], transfer: ['ticket', 'owner', 'start', 'end'],
  renew: ['ticket', 'until'], release: ['ticket'], permit: ['ticket', 'arena', 'start', 'end'],
  clock: ['clock'], report: ['job', 'ticket', 'arena', 'start', 'end'],
};
const command = $('#command');
let view = null;
let arena = '';
let jobFilter = '';
let refreshVersion = 0;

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
  const slips = new URLSearchParams();
  if (jobFilter) slips.set('job', jobFilter);
  try {
    const [state, status, receipts] = await Promise.all([
      request(`grants?${params}`), request('status'), request(`receipts?${slips}`),
    ]);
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
    renderReceipts(receipts.receipts);
  } catch (error) {
    if (attempt !== refreshVersion) return;
    if (jobFilter && error.code === 'unknown_receipt') {
      jobFilter = '';
      show(error.message, true);
      await refresh();
      return;
    }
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
    else if (kind === 'transfer') show(`交接已确认 · 提交 ${value.revision} · 接手票 ${value.recipient.ticket} · 原方残片 ${value.residuals.length} 段`);
    else if (kind === 'clock') show(`时钟已推进至 ${value.clock}，${value.expired.length} 张票据到期`);
    else if (kind === 'report') show(value.replayed
      ? `原凭条仍有效 · 作业 ${value.receipt.job} · [${value.receipt.start}, ${value.receipt.end}) · 登记提交 ${value.receipt.revision}`
      : `凭条已登记 · 作业 ${value.receipt.job} · [${value.receipt.start}, ${value.receipt.end}) · 提交 ${value.revision}`);
    else show(`操作已确认 · 提交 ${value.revision}${value.grant ? ` · 票据 ${value.grant.ticket}` : ''}`);
    await refresh();
  } catch (error) { show(error.message, true); }
  finally { submit.disabled = false; }
};

$('#action').onchange = toggleFields;
$('#refresh').onclick = refresh;
$('#filter').onsubmit = event => { event.preventDefault(); arena = event.currentTarget.elements.arena.value.trim(); refresh(); };
$('#lookup').onsubmit = event => { event.preventDefault(); jobFilter = event.currentTarget.elements.job.value.trim(); refresh(); };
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
