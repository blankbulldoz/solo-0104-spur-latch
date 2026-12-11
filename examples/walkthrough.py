"""Bounded demonstrations against a real listening process and a fresh volume."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter

from client import Service, add_bytes


def ensure(condition, message):
    if not condition:
        raise RuntimeError(message)


def grant_shapes(rows):
    return [[row['arena'], row['start'], row['end'], row['owner'], row['until']] for row in rows]


def transfer(client, grant, start, end, owner='北槽', expected=200):
    return client.call('transfer', dict(ticket=grant['ticket'], owner=owner, start=start, end=end), expected)


def allocate(app, contrast):
    first = app.grant(0, 128)
    other = app.grant(64 if contrast else 128, 192, expected=409 if contrast else 200)
    state = app.grants()
    ensure(len(state['grants']) == (1 if contrast else 2), '排他或贴边判定不正确')
    ensure(app.permit(first)['allowed'], '有效申请应可写')
    return {'second': other.get('error', 'granted'), 'state': grant_shapes(state['grants'])}


def dual(app, contrast):
    app.grant(0, 128)
    arena = '斜轨' if contrast else '外轨'
    second = app.grant(0, 128, owner='渡线', arena=arena, expected=409 if contrast else 200)
    state = app.grants()
    ensure(len(state['grants']) == (1 if contrast else 2), '设备域隔离结果错误')
    return {'second': second.get('error', 'granted'), 'state': grant_shapes(state['grants'])}


def handoff(app, contrast):
    original = app.grant(0, 128)
    view = app.call('pin', {}, 201)['view']
    receipt = transfer(app, original, 0 if contrast else 32, 96)
    state = app.grants()
    ensure(not app.permit(original)['allowed'] and app.permit(receipt['recipient'])['allowed'], '交接后的在线许可不一致')
    ensure(app.grants(view=view)['grants'] == [original], '固定视图没有保住原票')
    return {'revision': receipt['revision'], 'residuals': len(receipt['residuals']), 'state': grant_shapes(state['grants'])}


def permit(app, contrast):
    first = app.grant(0, 128)
    app.grant(128, 192, owner='渡线')
    result = app.permit(first, 64, 129 if contrast else 128)
    ensure(result['allowed'] == (not contrast), '跨界许可错误')
    return result


def prefix(app, contrast):
    """r006: max writable prefix from the request start, plus the handoff trap
    and version/clock recheck. Mirrors the task scenario on arena 斜轨."""
    first = app.grant(0, 128)
    neighbor = app.grant(128, 192, owner='渡线')
    view = app.call('pin', {}, 201)['view']
    request = dict(ticket=first['ticket'], arena='斜轨', start=64, end=129, mode='prefix')

    reach = app.call('permit', request)
    ensure(reach['advance_to'] == 128 and reach['writable_bytes'] == 64, '前缀应可推进到 128（64 字节）')
    ensure(reach['prefix'] == {'start': 64, 'end': 128, 'length': 64}, '前缀区间对象错误')
    ensure(reach['reason'] == 'outside_ticket' and reach['stop_reason']['code'] == 'outside_ticket',
           '停止原因应为 outside_ticket')
    ensure(reach['stop_reason']['at'] == 128 and reach['stopped_at'] == 128, '停止位置应为 128')
    ensure(reach['stop_reason']['blocker'] is not None
           and reach['stop_reason']['blocker']['ticket'] == neighbor['ticket'], '停止原因未指到相邻持有票')
    ensure(reach['allowed'] is False and reach['complete'] is False and reach['prefix_allowed'] is True,
           '前缀模式的基础判定语义错误')

    from_128 = app.call('permit', {**request, 'start': 128, 'end': 129})
    ensure(from_128['writable_bytes'] == 0 and from_128['writable'] == 0
           and from_128['advance_to'] == 128 and from_128['prefix_allowed'] is False, '从 128 起应零可写')
    ensure(from_128['blocked_by']['ticket'] == neighbor['ticket'], '128 处应被相邻票阻挡')
    whole_128 = app.call('permit', {**request, 'start': 128, 'end': 192})
    ensure(whole_128['writable_bytes'] == 0, '[128,192) 对旧票也应零可写')

    # 原来的整段核验调用：不带选择器，响应保持原四字段契约。
    strict = app.permit(first, 64, 129)
    ensure(set(strict) == {'allowed', 'reason', 'revision', 'clock'}, '整段核验响应字段被改变')
    ensure(strict == {'allowed': False, 'reason': 'outside_ticket',
                      'revision': reach['revision'], 'clock': reach['clock']}, '整段核验结果被改变')

    # 每笔许可都能用它自己返回的卷版本和时钟复核。
    audit = app.recheck(first['ticket'], '斜轨', 64, 129, reach['revision'], reach['clock'])
    ensure(audit['advance_to'] == 128 and audit['writable_bytes'] == 64
           and audit['stop_reason']['blocker']['ticket'] == neighbor['ticket'], '返回版本/时钟复核不一致')

    if contrast:
        # 兼容的布尔简写与 mode 别名。
        flagged = app.call('permit', dict(ticket=first['ticket'], arena='斜轨', start=64, end=129, prefix=True))
        ensure(flagged['advance_to'] == 128, 'prefix=true 简写未生效')
        aliased = app.call('permit', dict(ticket=first['ticket'], arena='斜轨', start=64, end=129, mode='partial'))
        ensure(aliased['writable_bytes'] == 64, 'mode=partial 别名未生效')
        bad = app.call('permit', dict(ticket=first['ticket'], arena='斜轨', start=64, end=129, mode='bogus'),
                       expected=422)
        ensure(bad['error'] == 'invalid_mode', '非法 mode 未拒绝')

    # 交接 [32,96) 给北槽：旧票同一提交撤销，残片 [0,32) 与 [96,128) 发新票。
    receipt = transfer(app, first, 32, 96, owner='北槽')
    pinned = app.grants(view=view)
    ensure(any(g['ticket'] == first['ticket'] for g in pinned['grants']), '固定视图不应随交接改变')
    ensure(not any(g['ticket'] == first['ticket'] for g in app.grants()['grants']), '现行表仍有旧票')

    # 拿旧票重试同一请求（以及从 128 起的请求）：必须零可写、原因 unknown_ticket。
    retry = app.call('permit', request)
    ensure(retry['writable_bytes'] == 0 and retry['advance_to'] == 64
           and retry['reason'] == 'unknown_ticket', '交接后旧票重试 [64,129) 必须为零')
    retry_128 = app.call('permit', {**request, 'start': 128, 'end': 129})
    ensure(retry_128['writable_bytes'] == 0 and retry_128['advance_to'] == 128
           and retry_128['reason'] == 'unknown_ticket', '交接后旧票从 128 重试必须为零')
    ensure(not app.permit(first, 64, 129)['allowed'], '交接后旧票整段核验仍应拒绝')

    # 用首笔自己返回的旧坐标复核，仍还原交接前的前缀；绝不拿新边界配旧票放行。
    audit_old = app.recheck(first['ticket'], '斜轨', 64, 129, reach['revision'], reach['clock'])
    ensure(audit_old['advance_to'] == 128 and audit_old['writable_bytes'] == 64
           and audit_old['reason'] == 'outside_ticket', '旧版本复核被现行边界污染')
    return {'reach_to': reach['advance_to'], 'prefix_bytes': reach['writable_bytes'],
            'stop': reach['stop_reason']['detail'], 'zero_at_128': from_128['writable_bytes'],
            'post_handoff': retry['reason'], 'pinned_old_ticket': True,
            'handoff_revision': receipt['revision'], 'recheck': audit['revision']}


def prefix_load(app, contrast):
    """128 active tickets, two handoffs and background compaction overlapping
    four lanes issuing 32 prefix verifications; one round must finish <=750ms."""
    main = app.grant(0, 128)
    neighbor = app.grant(128, 192, owner='渡线')
    fillers = []
    for index in range(126):
        start = 4096 + index * 64
        fillers.append(app.grant(start, start + 32, owner=f'巡线{index % 4}'))
    ensure(len(app.grants()['grants']) == 128, '压力场景需要 128 张活动票')
    app.job('flush')
    compact_key = app.call('compact', {}, 202)['job']

    handoff_failures = []

    def two_handoffs():
        try:
            for index in (0, 1):
                grant = fillers[index]
                transfer(app, grant, grant['start'] + 4, grant['end'] - 4, owner='北槽')
        except Exception as exc:  # noqa: BLE001 - recorded and asserted by the caller
            handoff_failures.append(repr(exc))

    body = dict(ticket=main['ticket'], arena='斜轨', start=64, end=129, mode='prefix')
    handoff_thread = Thread(target=two_handoffs)
    started = perf_counter()
    handoff_thread.start()
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(app.call, 'permit', body) for _ in range(32)]
        results = [future.result() for future in futures]
    round_ms = (perf_counter() - started) * 1000
    handoff_thread.join()

    ensure(not handoff_failures, f'两次交接失败：{handoff_failures}')
    ensure(len(results) == 32, '应拿齐 32 笔核验结果')
    ensure(all(r['advance_to'] == 128 and r['writable_bytes'] == 64
               and r['reason'] == 'outside_ticket' and r['clock'] == 0 for r in results),
           '并发期间前缀裁决不一致')
    ensure(round_ms <= 750, f'单轮核验耗时 {round_ms:.1f}ms，超过 750ms 预算')

    compact_result = app.wait(compact_key)
    rechecks = [app.recheck(main['ticket'], '斜轨', 64, 129, r['revision'], r['clock']) for r in results]
    ensure(all(r['advance_to'] == 128 and r['writable_bytes'] == 64 for r in rechecks),
           '每笔许可无法用自身版本/时钟复核')
    return {'active_tickets': 128, 'permits': 32, 'lanes': 4, 'round_ms': round(round_ms, 3),
            'budget_ms': 750, 'handoffs': 2, 'compact_versions': compact_result.get('versions'),
            'rechecks': len(rechecks), 'contrast': contrast}


def renew(app, contrast):
    first = app.grant(0, 128, until=10)
    other = app.grant(128, 256, until=20)
    pinned = app.call('pin', {}, 201)['view']
    app.call('clock', {'clock': 10 if contrast else 9})
    result = app.call('renew', {'ticket': first['ticket'], 'until': 30}, 409 if contrast else 200)
    receipt = app.call('renew', {'ticket': other['ticket'], 'until': 31})
    ensure(app.grants(view=pinned)['grants'] == [first, other], '续期改写了固定视图')
    return {'first': result.get('error', result.get('revision')), 'second': receipt['revision'], 'state': grant_shapes(app.grants()['grants'])}


def release(app, contrast):
    first = app.grant(0, 128)
    app.call('release', {'ticket': first['ticket']})
    if contrast:
        app.grant(0, 128, owner='渡线')
    result = app.call('release', {'ticket': first['ticket']}, 409)
    ensure(result['error'] == 'unknown_ticket', '旧票仍被受理')
    return {'old': app.permit(first), 'state': grant_shapes(app.grants()['grants'])}


def clock(app, contrast):
    first = app.grant(0, 128, until=9)
    pinned = app.call('pin', {}, 201)['view']
    reply = app.call('clock', {'clock': 9 if contrast else 8})
    ensure(bool(reply['expired']) == contrast, '到期边界错误')
    return {'expired': len(reply['expired']), 'active': len(app.grants()['grants']),
            'old': grant_shapes(app.grants(view=pinned)['grants']), 'permit': app.permit(first)['allowed']}


def views(app, contrast):
    app.grant(0, 128, until=9)
    point = app.call('pin', {}, 201)
    app.call('clock', {'clock': 9})
    if contrast:
        app.call('unpin', {'view': point['view']})
        expired = app.call(f'grants?view={point["view"]}', expected=404)
        return {'old': expired['error'], 'latest': app.grants()}
    return {'old': grant_shapes(app.grants(view=point['view'])['grants']), 'latest': app.grants()}


def flush(app, contrast):
    first = app.grant(0, 128)
    if contrast:
        app.job('flush')
    reply = app.job('flush')
    status = app.call('status')
    ensure(reply['durable'] == 1 and app.permit(first)['allowed'], '刷段丢失了确认票')
    return {'placed': reply['versions'], 'durable': status['durable'], 'segments': len(status['runs'])}


def compact(app, contrast):
    first = app.grant(0, 128)
    app.job('flush')
    point = app.call('pin', {}, 201)['view']
    transfer(app, first, 32, 96)
    app.job('flush')
    if contrast:
        app.call('unpin', {'view': point})
    result = app.job('compact')
    if not contrast:
        ensure(app.grants(view=point)['grants'] == [first], '压实改变了固定视图')
    ensure(len(app.grants()['grants']) == 3 and not app.permit(first)['allowed'], '压实改变了现行写权')
    return {**result, 'current': grant_shapes(app.grants()['grants'])}


def concurrent(app, contrast):
    first = app.grant(0, 128)
    pinned = app.call('pin', {}, 201)['view']
    for index in range(4):
        for slot in range(16):
            start = 256 + (index * 16 + slot) * 16
            app.grant(start, start + 16)
        app.job('flush')
    started = perf_counter()
    job = app.call('compact', {}, 202)['job']
    with ThreadPoolExecutor(max_workers=4) as pool:
        pending = [pool.submit(app.grant, 8192 + (0 if contrast else index * 32),
                               8224 + (0 if contrast else index * 32)) for index in range(4)]
        won = 0
        for item in pending:
            try:
                item.result()
                won += 1
            except RuntimeError as exc:
                if 'occupied' not in str(exc):
                    raise
    result = app.wait(job)
    ensure(won == (1 if contrast else 4) and app.grants(view=pinned)['grants'] == [first], '并发裁决失败')
    return {'won': won, 'current': len(app.grants()['grants']), 'pinned': 1, 'ms': round((perf_counter()-started)*1000, 3), **result}


def volume_lock(root, contrast):
    with Service(root) as app:
        first = app.grant(0, 128)
        if contrast:
            try:
                with Service(root):
                    raise AssertionError('不应允许第二个卷所有者')
            except RuntimeError as exc:
                ensure('退出码 2' in str(exc), '第二进程以未知原因退出')
        state = app.call('ready')
    started = perf_counter()
    with Service(root) as app:
        reopened = app.permit(first)
    ensure(reopened['allowed'], '卷接管后丢票')
    return {'second': 'rejected' if contrast else 'not_started', 'ready': state, 'reopened': reopened,
            'takeover_ms': round((perf_counter()-started)*1000, 3)}


def recovery(root, mode):
    with Service(root) as app:
        old = app.grant(0, 128)
        app.job('flush')
        receipt = transfer(app, old, 32, 96)
        app.call('clock', {'clock': 2})
        before = app.grants()
        app.close(kill=True)
    if mode == 'short':
        add_bytes(sorted(root.glob('tip-*.wal'))[-1], b'SPW1\0')
    if mode == 'missing':
        next(root.glob('tier-*.sst')).unlink()
        try:
            with Service(root):
                raise AssertionError('缺段应拒绝接管')
        except RuntimeError as exc:
            return {'reopened': False, 'failure': str(exc), 'expected_revision': before['revision']}
    reports = []
    for _ in range(2):
        with Service(root) as app:
            ensure(app.grants() == before, '重开后写权或时钟变化')
            ensure(not app.permit(old)['allowed'] and app.permit(receipt['recipient'])['allowed'], '重复恢复后的许可不一致')
            reports.append(app.call('status')['recovery'])
    return {'revision': before['revision'], 'clock': before['clock'], 'state': grant_shapes(before['grants']), 'reopens': reports}


CASES = {'allocate': allocate, 'dual': dual, 'handoff': handoff, 'permit': permit,
         'prefix': prefix, 'prefix-load': prefix_load, 'renew': renew,
         'release': release, 'clock': clock, 'views': views, 'flush': flush,
         'compact': compact, 'concurrent': concurrent}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workflow', choices=sorted([*CASES, 'ownership', 'recovery', 'truncation', 'refusal']))
    parser.add_argument('--contrast', action='store_true')
    args = parser.parse_args()
    started = perf_counter()
    with TemporaryDirectory(prefix='spurlatch-') as directory:
        root = Path(directory)
        if args.workflow in CASES:
            with Service(root) as app:
                result = CASES[args.workflow](app, args.contrast)
        elif args.workflow == 'ownership':
            result = volume_lock(root, args.contrast)
        else:
            modes = {'recovery': 'normal', 'truncation': 'short', 'refusal': 'missing'}
            result = recovery(root, modes[args.workflow])
    print(json.dumps({'workflow': args.workflow, 'contrast': args.contrast, 'result': result,
                      'elapsed_ms': round((perf_counter()-started)*1000, 3)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
