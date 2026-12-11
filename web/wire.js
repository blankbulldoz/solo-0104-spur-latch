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
  unknown_wait: '候补单不存在。', invalid_wait_id: '候补编号格式无效。',
  wait_not_waiting: '该候补已结束：已授票、已过期或已取消。',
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
