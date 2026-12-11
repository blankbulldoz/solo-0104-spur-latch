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


def stray_batch(volume, claims, outcomes):
    """Post writer reports in one call and require exact per-report outcomes."""
    reply = volume.call('reports', {'items': claims})
    seen = [(row['job'], row['outcome']) for row in reply['results']]
    ensure(seen == outcomes, f'批量上报裁决错误：{seen}')
    return reply


def receipt_shapes(rows):
    return [[row['job'], row['start'], row['end'], row['ticket']] for row in rows]


def ordinary_grant(volume, slot):
    return volume.grant(9000 + slot * 32, 9016 + slot * 32, owner=f'并行{slot}', until=1000)


def receipts(root, contrast):
    """Completion slips: replay after reopen, same-number conflict and late reports refused."""
    with Service(root) as app:
        # 128 live tickets: 30 report tickets (the first carries two reports) and 98 ordinary ones.
        tickets = [app.grant(0, 128, owner='折返', until=1000)]
        for slot in range(29):
            start = 128 + slot * 64
            tickets.append(app.grant(start, start + 64, owner=f'上报{slot + 1:02d}', until=1000))
        # This ticket is valid when issued but already expired when its first report arrives.
        stale_start = 1984
        stale = app.grant(stale_start, stale_start + 64, owner='末班', until=40)
        for slot in range(97):
            start = 2048 + slot * 64
            app.grant(start, start + 64, owner=f'普通{slot:02d}', until=1000)
        ensure(len(app.grants()['grants']) == 128, '活动票数量不是 128')
        first = tickets[0]
        job_zero = dict(job='job-00', ticket=first['ticket'], arena='斜轨', start=0, end=32)
        confirmed = app.call('report', job_zero)
        ensure(confirmed['receipt']['start'] == 0 and confirmed['receipt']['end'] == 32, '首项凭条范围错误')
        # A second report from this ticket is only sent after half its range has been handed off.
        handed = transfer(app, first, 32, 64, owner='北槽')
        app.call('clock', {'clock': 40})
        ensure(not app.call('permit', dict(ticket=stale['ticket'], arena=stale['arena'], start=stale_start,
                                           end=stale_start + 64))['allowed'], '到期票仍被许可')
        claims = [job_zero,
                  dict(job='job-01', ticket=first['ticket'], arena='斜轨', start=32, end=64),
                  dict(job='job-31', ticket=stale['ticket'], arena='斜轨',
                       start=stale_start, end=stale_start + 64)]
        for index, ticket in zip(range(2, 31), tickets[1:30]):
            claims.append(dict(job=f'job-{index:02d}', ticket=ticket['ticket'], arena='斜轨',
                               start=ticket['start'], end=ticket['end']))
        expected = [(claim['job'], 'rejected' if claim['job'] in {'job-01', 'job-31'} else
                     ('replayed' if claim['job'] == 'job-00' else 'confirmed')) for claim in claims]
        ensure(len(claims) == 32, '上报数量不是 32')
        # Leave the first confirmation in an immutable segment before the batch arrives.
        app.job('flush')
        # Ordinary applications and a compaction task run while the batch of 32 reports is submitted.
        job = app.call('compact', {}, 202)['job']
        started = perf_counter()
        with ThreadPoolExecutor(max_workers=4) as pool:
            pending = [pool.submit(ordinary_grant, app, index) for index in range(4)]
            reply = stray_batch(app, claims, expected)
            held = [item.result() for item in pending]
        # Within this window the current permit must keep the taken-over ticket out.
        old_permit = app.permit(first)
        new_permit = app.permit(handed['recipient'])
        seen = app.call('receipts')['receipts']
        elapsed = perf_counter() - started
        ensure(len(seen) == 30, '确认凭条数量不正确')
        for job_id in ('job-01', 'job-31'):
            app.call(f'receipts?job={job_id}', expected=404)
        ensure(not old_permit['allowed'] and new_permit['allowed'], '交接期间现行许可放行了旧票')
        ensure(elapsed < 1.0, '批量上报在 1 秒内不可查询')
        app.wait(job)
        ensure(not app.permit(first)['allowed'] and app.permit(handed['recipient'])['allowed'],
               '交接后的现行许可不一致')
        ensure(all(app.permit(grant)['allowed'] for grant in held), '维护期并发申请未获许可')
        # The batch receipts stay in the active log so reopening must replay them.
        revision = reply['revision']
        app.close(kill=True)
    with Service(root) as app:
        # Same job number and identical content after reopen returns the original slip.
        replay = app.call('report', dict(job_zero))
        ensure(replay['replayed'] and replay['receipt']['revision'] == confirmed['receipt']['revision'],
               '重开后原凭条不一致')
        listed = app.call('receipts?job=job-00')['receipts']
        ensure(len(listed) == 1 and listed[0] == confirmed['receipt'], '重开后原凭条不可查')
        # Same job number claiming another range must be distinguished from the original.
        other = app.call('report', dict(job_zero, start=0, end=64), expected=409)
        ensure(other['error'] == 'receipt_conflict' and other['receipt'] == confirmed['receipt'],
               '同号异范围未区分')
        # Re-sending the late handoff report and the expired report must both be refused.
        late = app.call('report', dict(claims[1]), expected=409)
        ensure(late['error'] == 'unknown_ticket', '交接后的旧票上报取得凭条')
        expired = app.call('report', dict(claims[2]), expected=409)
        ensure(expired['error'] == 'expired_ticket', '到期票上报取得凭条')
        # The taken-over old ticket still cannot write under the current permit.
        ensure(not app.permit(first)['allowed'] and app.permit(handed['recipient'])['allowed'],
               '重开后现行许可让旧票写入')
        tail = app.call('receipts')['receipts']
        sweep = app.job('compact')
        after = app.call('receipts')['receipts']
        saving = app.call('status')['recovery']
    ensure(len(tail) == 30 and sweep['runs'] == 1 and after == tail, '重开后凭条或压实结果不正确')
    return {'receipts': len(tail), 'batch_ms': round(elapsed * 1000, 3), 'revision': revision,
            'confirmed': reply['confirmed'], 'rejected': reply['rejected'], 'replayed': replay['replayed'],
            'conflict': other['error'], 'late': late['error'], 'expired': expired['error'],
            'replayed_rows': saving['replayed'], 'sample': receipt_shapes(tail[:2])}


CASES = {'allocate': allocate, 'dual': dual, 'handoff': handoff, 'permit': permit, 'renew': renew,
         'release': release, 'clock': clock, 'views': views, 'flush': flush, 'compact': compact,
         'concurrent': concurrent, 'receipts': receipts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workflow', choices=sorted([*CASES, 'ownership', 'recovery', 'truncation', 'refusal']))
    parser.add_argument('--contrast', action='store_true')
    args = parser.parse_args()
    started = perf_counter()
    with TemporaryDirectory(prefix='spurlatch-') as directory:
        root = Path(directory)
        if args.workflow == 'receipts':
            result = receipts(root, args.contrast)
        elif args.workflow in CASES:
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
