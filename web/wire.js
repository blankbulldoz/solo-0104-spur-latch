const messages = {
  invalid_interval: '区间无效，请核对起点和终点。', invalid_label: '请填写有效的设备域或持有人。',
  elapsed_deadline: '期限必须晚于当前卷时钟。', occupied: '此区间与现有写权重叠。',
  unknown_ticket: '票据已释放、已交接或不存在。', expired_ticket: '票据已经到期。',
  outside_ticket: '请求超出票据的设备域或字节边界。', invalid_ticket: '票据格式无效。',
  invalid_transfer: '接手范围必须属于原票，接手人与原持有人须不同。',
  deadline_not_extended: '新期限必须晚于原期限。', clock_not_advanced: '新时钟必须向前推进。',
  batch_expired: '批次中已有票据到期或不可用，整批未做任何更新。',
  batch_unavailable: '批次中存在已释放、已交接或不存在的票据，整批未更新。',
  invalid_tickets: '请提交至少一张格式正确的 32 位票据号。',
  invalid_min_remaining: '最低剩余时长必须是 0 到卷时钟上限之间的整数刻度。',
  deadline_out_of_range: '按当前卷时钟补足后期限超出时钟范围，请减小最低剩余时长。',
  invalid_clock: '请填写有效的整数时钟。', unknown_view: '读视图已释放或服务已重开。',
  view_capacity: '读视图已达上限。', maintenance_busy: '卷有正在处理的维护任务。',
  volume_read_only: '卷停止受理新写权，需由值班人重开核对。', commit_uncertain: '持久化未确认，请重开核对。',
};

export function describe(code) { return messages[code] || '请求未完成，请检查输入和连接。'; }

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
