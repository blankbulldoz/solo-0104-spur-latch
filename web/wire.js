const messages = {
  invalid_interval: '区间无效，请核对起点和终点。', invalid_label: '请填写有效的设备域或持有人。',
  elapsed_deadline: '期限必须晚于当前卷时钟。', occupied: '此区间与现有写权重叠。',
  unknown_ticket: '票据已释放、已交接或不存在。', expired_ticket: '票据已经到期。',
  outside_ticket: '请求超出票据的设备域或字节边界。', invalid_ticket: '票据格式无效。',
  invalid_transfer: '接手范围必须属于原票，接手人与原持有人须不同。',
  deadline_not_extended: '新期限必须晚于原期限。', clock_not_advanced: '新时钟必须向前推进。',
  invalid_clock: '请填写有效的整数时钟。', unknown_view: '读视图已释放或服务已重开。',
  view_capacity: '读视图已达上限。', maintenance_busy: '卷有正在处理的维护任务。',
  volume_read_only: '卷停止受理新写权，需由值班人重开核对。', commit_uncertain: '持久化未确认，请重开核对。',
  invalid_mode: '核验方式无效，请选择整段核验或最大可写前缀。',
  invalid_revision: '复核使用的卷版本无效。', clock_mismatch: '复核时钟与该版本记录的时钟不一致。',
};

export function describe(code) { return messages[code] || '请求未完成，请检查输入和连接。'; }

function rangeOf(grant) {
  return grant ? `[${grant.start}, ${grant.end})` : '';
}

export function describeStop(stop, clock) {
  if (!stop) return '请求整段都在票据范围内。';
  const blocker = stop.blocker;
  const blockerText = blocker
    ? `停止位置 ${stop.at} 落入相邻持有区间 ${rangeOf(blocker)}（${blocker.owner}，票据 ${blocker.ticket.slice(0, 8)}）。`
    : '';
  switch (stop.detail) {
    case 'ticket_end':
      return `票据只覆盖到 ${stop.ticket_end}，请求终点超出票据边界；最多推进到 ${stop.at}。${blockerText}`;
    case 'start_at_ticket_end':
      return `请求起点 ${stop.at} 已在票据终点 ${stop.ticket_end} 之外，可写前缀为零。${blockerText}`;
    case 'start_before_ticket':
      return `请求起点 ${stop.at} 早于票据起点 ${stop.ticket_start}，从原起点的可写前缀为零。${blockerText}`;
    case 'arena_mismatch':
      return '票据属于另一个设备域，在当前域没有可写字节。';
    case 'ticket_unavailable':
    default:
      if (stop.code === 'expired_ticket') return `票据在卷时钟 ${clock} 时已到期，可写前缀为零。`;
      return `票据不可用（${describe(stop.code)}），可写前缀为零。${blockerText}`;
  }
}

export async function request(path, body) {
  const options = body === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
  };
  const response = await fetch(`/latch/v1/${path}`, options);
  const value = await response.json();
  if (!response.ok) {
    const error = new Error(describe(value.error));
    error.code = value.error;
    throw error;
  }
  return value;
}
