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


OWNER = '折返'
FANOUT = ((0, 16), (32, 64), (64, 80))
FANOUT_OWNERS = ('北槽', '南槽', '西槽')
FANOUT_REMAINDER = ((16, 32), (80, 128))
OVERLAP = ((0, 16), (0, 17), (32, 80))
PADDING = 128
WINDOW = 750.0


def pieces_for(spans, owners=FANOUT_OWNERS):
    return [dict(owner=owners[index % len(owners)], start=start, end=end)
            for index, (start, end) in enumerate(spans)]


def handoff_many(client, grant, spans, expected=200):
    return client.call('transfers', dict(ticket=grant['ticket'], pieces=pieces_for(spans)), expected)


def ownership_rows(rows):
    return [[row['start'], row['end'], row['owner']] for row in rows]


def fanout_state(rows):
    return rows['revision'], sorted(ownership_rows(rows['grants']))


def seed(app, count=PADDING):
    """Register many active tickets on the same volume, as production carries."""
    for index in range(count):
        start = 256 + index * 32
        app.grant(start, start + 16)
    ensure(len(app.grants()['grants']) >= count, '预热票据数不正确')


def verify_pieces(app, receipt):
    ensure(len(receipt['recipients']) == 3 and len(receipt['residuals']) == 2, '多方交接的票据构成不正确')
    for piece, owner, span in zip(receipt['recipients'], FANOUT_OWNERS, FANOUT):
        ensure(app.permit(piece)['allowed'], f'接手票 {span} 不可写')
        ensure((piece['owner'], piece['start'], piece['end']) == (owner, *span), '接手票边界或持有人不符')
    ensure(ownership_rows(receipt['residuals']) == [[start, end, OWNER] for start, end in FANOUT_REMAINDER],
           '残片边界或归属不符')


def fanout(app, contrast):
    """Hand [0,128) to three owners at once; overlap the last piece on the contrast run."""
    original = app.grant(0, 128)
    seed(app, 0 if contrast else PADDING)
    view = app.call('pin', {}, 201)['view']
    started = perf_counter()
    receipt = handoff_many(app, original, OVERLAP if contrast else FANOUT,
                           expected=409 if contrast else 200)
    if contrast:
        ensure(receipt['error'] == 'invalid_transfer', '重叠交接没有整笔拒绝')
        ensure([row['ticket'] for row in app.grants()['grants']] == [original['ticket']], '拒绝的交接改动了票据')
        ensure(app.grants()['revision'] == 1, '拒绝的交接推进了版本')
        ensure(app.permit(original)['allowed'], '拒绝后原票不可用')
    else:
        verify_pieces(app, receipt)
        ensure(not app.permit(original)['allowed'], '成功后原票仍被核验')
        ensure(len(app.grants()['grants']) == PADDING + 5, '现行票数不符')
    elapsed = round((perf_counter() - started) * 1000, 3)
    ensure(elapsed <= WINDOW, f'交接耗时 {elapsed} 毫秒超出 {WINDOW} 毫秒')
    state = app.grants()
    past = app.grants(view=view)['grants']
    ensure(len(past) == (1 if contrast else PADDING + 1), '固定视图分布不完整')
    ensure(original['ticket'] in [row['ticket'] for row in past], '固定视图没有保住原票')
    return {'contrast': contrast, 'elapsed_ms': elapsed, 'revision': state['revision'],
            'error': receipt.get('error'), 'grants': len(state['grants']),
            'state': sorted(ownership_rows(state['grants']))}


def fanout_single(app, contrast):
    """The original single-piece call keeps its contract after the fanout lands."""
    original = app.grant(0, 128)
    receipt = transfer(app, original, 0 if contrast else 32, 96)
    ensure(receipt['recipient']['start'] == (0 if contrast else 32), '单片接手范围不符')
    ensure(len(receipt['residuals']) == (1 if contrast else 2), '单片交接残片数不符')
    ensure(not app.permit(original)['allowed'], '单片交接后原票仍被核验')
    ensure(app.permit(receipt['recipient'])['allowed'], '单片接手票不可写')
    return {'revision': receipt['revision'], 'residuals': len(receipt['residuals']),
            'state': grant_shapes(app.grants()['grants'])}


def fanout_recovery(root, contrast):
    """One fanout input on a padded volume; read, flush and compact around it, then reopen."""
    spans, outcome = (OVERLAP, 409) if contrast else (FANOUT, 200)
    with Service(root) as app:
        seed(app)
        original = app.grant(0, 128)
        pinned = app.call('pin', {}, 201)['view']
        fixed = app.grants(view=pinned)['grants']
        started = perf_counter()
        receipt = handoff_many(app, original, spans, expected=outcome)
        elapsed = round((perf_counter() - started) * 1000, 3)
        if contrast:
            ensure(receipt['error'] == 'invalid_transfer' and app.permit(original)['allowed'], '拒绝结果不一致')
            fresh = []
        else:
            verify_pieces(app, receipt)
            ensure(not app.permit(original)['allowed'], '成功后原票仍被核验')
            fresh = receipt['recipients']
        current = app.grants()['grants']
        baseline = app.grants(view=pinned)['grants']
        ensure(baseline == fixed, '交接前后的固定视图不一致')
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = app.call('compact', {}, 202)['job']
            reads = [pool.submit(app.grants, view=pinned) for _ in range(4)]
            observed = [item.result()['grants'] for item in reads]
            app.wait(job)
        ensure(all(past == fixed for past in observed), '维护期间固定视图分布变化')
        ensure(app.grants()['grants'] == current, '维护期间现行分布变化')
        app.job('flush')
        ensure(app.grants(view=pinned)['grants'] == fixed, '刷段改变了固定视图的完整分布')
        ensure(app.grants()['grants'] == current, '刷段改变了现行分布')
        app.call('unpin', {'view': pinned})
        after = fanout_state(app.grants())
        ensure(after[1] == sorted(ownership_rows(current)), '维护后在线分布发生变化')
        ensure(len(after[1]) == (129 if contrast else 133), '维护后票据数不符')
    with Service(root) as app:
        state = app.grants()
        ensure(fanout_state(state) == after and len(state['grants']) == (129 if contrast else 133),
               '重开后票据分布变化')
        old = app.call('permit', dict(ticket=original['ticket'], arena=original['arena'],
                                       start=original['start'], end=original['start'] + 1))
        ensure(old['allowed'] == contrast, '重开后原票的可用性不符')
        checks = [app.permit(piece) for piece in fresh]
        ensure(not fresh or all(check['allowed'] for check in checks), '重开后接手票不可核验')
        ensure(sorted(ownership_rows(state['grants'])) == after[1], '重开后新票边界不完整')
    return {'contrast': contrast, 'elapsed_ms': elapsed, 'revision': after[0],
            'state': after[1], 'reopen_old_allowed': old['allowed'], 'reopen_pieces_allowed': len(checks)}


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
         'concurrent': concurrent, 'fanout': fanout, 'fanout_single': fanout_single}
REOPENS = {'recovery': 'normal', 'truncation': 'short', 'refusal': 'missing', 'fanout_recovery': None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workflow', choices=sorted([*CASES, 'ownership', *REOPENS]))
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
        elif args.workflow == 'fanout_recovery':
            result = fanout_recovery(root, args.contrast)
        else:
            result = recovery(root, REOPENS[args.workflow])
    print(json.dumps({'workflow': args.workflow, 'contrast': args.contrast, 'result': result,
                      'elapsed_ms': round((perf_counter()-started)*1000, 3)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
