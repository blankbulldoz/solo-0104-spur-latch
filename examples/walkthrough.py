"""Bounded demonstrations against a real listening process and a fresh volume."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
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


def wait(app, contrast):
    first = app.grant(0, 128)
    w1 = app.call('wait', dict(arena='斜轨', owner='北槽', start=32, end=96, until=20))['wait']
    w2 = app.call('wait', dict(arena='斜轨', owner='东槽', start=64, end=112, until=20))['wait']
    adjacent = app.grant(128, 192, owner='渡线')
    ensure(adjacent['start'] == 128 and adjacent['end'] == 192, '贴边申请未先拿票')
    ensure([w['seq'] for w in app.call('waitlist')['waits']] == [1, 2], '候补入队顺序不可观测')
    receipt = app.call('release', {'ticket': first['ticket']})
    promoted = {item['wait']['id']: item['grant'] for item in receipt['promoted']}
    g1 = promoted[w1['id']]
    ensure([g1['start'], g1['end']] == [32, 96], '第一候补未领到完整区间')
    ensure(app.permit(g1)['allowed'], '第一候补领到的票不可核验')
    ensure(app.call(f'wait/{w2["id"]}')['wait']['state'] == 'waiting', '第二相交候补提前得票')
    app.call('release', {'ticket': g1['ticket']})
    w2_after = app.call(f'wait/{w2["id"]}')['wait']
    ensure(w2_after['state'] == 'granted' and w2_after['ticket'], '第二候补未在第一票释放后得票')
    g2 = dict(ticket=w2_after['ticket'], arena='斜轨', start=64, end=112)
    ensure(app.permit(g2)['allowed'], '第二候补领到的票不可核验')
    queue = app.call('waitlist')['waits']
    ensure([w['id'] for w in queue] == [w1['id'], w2['id']], '候补最终顺序改变')
    return {'queued': 2, 'first_grant': [g1['start'], g1['end']],
            'second_grant': [64, 112], 'adjacent': [adjacent['start'], adjacent['end']]}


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


CASES = {'allocate': allocate, 'dual': dual, 'handoff': handoff, 'permit': permit, 'renew': renew,
         'release': release, 'clock': clock, 'views': views, 'flush': flush, 'compact': compact,
         'concurrent': concurrent, 'wait': wait}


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
