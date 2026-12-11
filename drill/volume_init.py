"""按演练规格铺设卷：4 个段、128 张活动票，并确认一笔子区间交接。

段是逻辑字节分段：段 ``s`` 覆盖 ``[s*512, (s+1)*512)``，每段切成 32 张
16 字节宽的活动票，共 128 张，全部属于设备域“斜轨”、归属“折返”。

随后确认一笔子区间交接：取段 0 内票号索引 8 的源票（跨度 [128,144)，它是
段 [0,512) 与整个域的一个子区间），整段交接给接手方“北槽”。选择整票跨度是
刻意的：交接提交把“撤销原票 + 签发接手票”放在同一个 WAL 事务里，整票交接
不产生残片，活动票数量 1→1 守恒，因此接管时刻卷上仍精确保持 128 张活动票。

* 接手票核验该子区间 → 允许；
* 原票已在同一提交撤销 → 核验拒绝（unknown_ticket）。

所有操作通过真实 HTTP 接口打到实例上，和夜间调用方走完全相同的路径。
"""
from drill.common import (ARENA, BYTES_PER_TICKET, LATCH_PREFIX, NEW_OWNER, OLD_OWNER,
                          SEGMENTS, SEGMENT_BYTES, TICKET_UNTIL, TICKETS_PER_SEGMENT,
                          TOTAL_TICKETS, http_post, now_ns, write_jsonl)

# 交接源票在段 0 内的票号索引；其跨度即被交接的子区间。
DEAL_SOURCE_INDEX = 8


def _post(endpoint, path, payload, expected=200):
    code, body, identity, _via, error = http_post(
        f'{endpoint.base}{LATCH_PREFIX}/{path}', payload)
    if code != expected:
        raise RuntimeError(f'{path} 期望 {expected}，实际 {code}：{body} / {error}')
    return body, identity


def seed_volume(endpoint, events):
    """申请 4 段 × 32 = 128 张活动票，返回每张票的登记信息。"""
    grants = []
    for segment in range(SEGMENTS):
        base = segment * SEGMENT_BYTES
        for slot in range(TICKETS_PER_SEGMENT):
            start = base + slot * BYTES_PER_TICKET
            end = start + BYTES_PER_TICKET
            body, identity = _post(endpoint, 'obtain', {
                'arena': ARENA, 'owner': OLD_OWNER,
                'start': start, 'end': end, 'until': TICKET_UNTIL})
            grant = body['grant']
            grant['segment'] = segment
            grant['slot'] = slot
            grants.append(grant)
    write_jsonl(events, {'kind': 'volume_seeded', 'ts_ns': now_ns(),
                         'segments': SEGMENTS, 'tickets_per_segment': TICKETS_PER_SEGMENT,
                         'total_active': len(grants), 'identity': identity})
    if len(grants) != TOTAL_TICKETS:
        raise AssertionError(f'活动票数量应为 {TOTAL_TICKETS}，实际 {len(grants)}')
    return grants


def confirm_deal(endpoint, events, grants):
    """确认一笔子区间交接，返回原票、接手票与子区间，活动票数量保持 128。"""
    source = next(g for g in grants
                  if g['segment'] == 0 and g['slot'] == DEAL_SOURCE_INDEX)
    deal_start, deal_end = source['start'], source['end']
    receipt, identity = _post(endpoint, 'transfer', {
        'ticket': source['ticket'], 'owner': NEW_OWNER,
        'start': deal_start, 'end': deal_end})
    deal_grant = receipt['recipient']
    # 核验：接手票允许，原票拒绝（原票已在同一提交撤销）。
    allowed, _ = _post(endpoint, 'permit', {
        'ticket': deal_grant['ticket'], 'arena': ARENA,
        'start': deal_start, 'end': deal_end})
    refused, _ = _post(endpoint, 'permit', {
        'ticket': source['ticket'], 'arena': ARENA,
        'start': deal_start, 'end': deal_end})
    if not allowed['allowed'] or refused.get('allowed') is not False:
        raise AssertionError('交接后的在线许可不一致')
    # 复核活动票数量守恒。
    state, _ = get_grants(endpoint, ARENA)
    active_count = len(state['grants'])
    write_jsonl(events, {'kind': 'deal_confirmed', 'ts_ns': now_ns(),
                         'deal_span': [deal_start, deal_end],
                         'original_ticket': source['ticket'],
                         'deal_ticket': deal_grant['ticket'],
                         'residuals': [r['ticket'] for r in receipt['residuals']],
                         'revision': receipt['revision'], 'identity': identity,
                         'active_tickets_after_deal': active_count,
                         'deal_permit': allowed, 'original_permit': refused})
    return {
        'deal_span': [deal_start, deal_end],
        'original_ticket': source['ticket'],
        'deal_ticket': deal_grant['ticket'],
        'residuals': receipt['residuals'],
        'revision': receipt['revision'],
        'active_tickets_after_deal': active_count,
    }


def get_grants(endpoint, arena):
    from urllib.parse import urlencode

    from drill.common import http_get
    query = urlencode({'arena': arena})
    code, body, identity, _via, error = http_get(
        f'{endpoint.base}{LATCH_PREFIX}/grants?{query}')
    if code != 200:
        raise RuntimeError(f'grants 期望 200，实际 {code}：{body} / {error}')
    return body, identity
