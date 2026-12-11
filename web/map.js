function element(tag, value) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  return node;
}

export function render(grants, select) {
  const table = document.querySelector('#grants');
  const lanes = document.querySelector('#lanes');
  table.replaceChildren();
  lanes.replaceChildren();
  document.querySelector('#empty').hidden = Boolean(grants.length);
  const grouped = new Map();
  for (const grant of grants) {
    if (!grouped.has(grant.arena)) grouped.set(grant.arena, []);
    grouped.get(grant.arena).push(grant);
    const row = element('tr');
    row.append(...[grant.arena, `[${grant.start}, ${grant.end})`, grant.owner, grant.until].map(value => element('td', value)));
    const button = element('button', grant.ticket.slice(0, 8));
    button.className = 'ticket';
    button.title = grant.ticket;
    button.setAttribute('aria-label', `使用票据 ${grant.ticket}`);
    button.onclick = () => select(grant);
    const cell = element('td');
    cell.append(button);
    row.append(cell);
    table.append(row);
  }
  for (const [arena, items] of grouped) {
    const low = items[0].start;
    const high = items.at(-1).end;
    const lane = element('div');
    lane.className = 'lane';
    const track = element('div');
    track.className = 'track';
    track.setAttribute('aria-hidden', 'true');
    for (const item of items) {
      const part = element('span');
      part.className = 'zone';
      part.title = `${item.owner} [${item.start}, ${item.end})`;
      part.style.left = `${100 * (item.start - low) / (high - low)}%`;
      part.style.width = `${100 * (item.end - item.start) / (high - low)}%`;
      track.append(part);
    }
    lane.append(element('span', arena), track);
    lanes.append(lane);
  }
}

function stamp(point) {
  const revision = point.revision === null ? '' : ` @${point.revision}`;
  return `${point.clock}${revision}`;
}

export function renderAudit(result) {
  const host = document.querySelector('#audit-segments');
  const label = document.querySelector('#audit-view');
  host.replaceChildren();
  label.hidden = false;
  label.textContent = `窗口 ${result.view} · 提交 ${result.window.from.revision}→${result.window.to.revision}`
    + ` · 时钟 ${result.window.from.clock}→${result.window.to.clock}${result.truncated ? ` · 分段截断，下一次从 ${result.next_start} 起` : ''}`;
  for (const segment of result.segments) {
    const block = element('div');
    block.className = 'gate';
    block.append(element('h3', `[${segment.start}, ${segment.end})`));
    const list = element('ol');
    for (const period of segment.timeline) {
      const item = element('li');
      item.className = period.gap ? 'void' : 'held';
      const who = period.gap ? '空档' : period.holders.map(holder => `${holder.owner}（${holder.from_kind}→${holder.to_kind}）`).join('、');
      item.textContent = `${stamp(period.from)} → ${stamp(period.to)}：${who}`;
      list.append(item);
    }
    block.append(list);
    host.append(block);
  }
}
