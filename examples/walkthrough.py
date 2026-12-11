"""Bounded demonstrations against a real listening process and a fresh volume."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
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



DOMAINS = ['斜轨', '北槽', '外轨', '渡线']
MOVERS = ['搬运甲', '搬运乙']


def seed_domains(app, per_domain=32):
    seeded = []
    for index, arena in enumerate(DOMAINS):
        base = 10_000 + index * 100_000
        for slot in range(per_domain):
            seeded.append(app.grant(base + slot * 512, base + slot * 512 + 128, arena=arena, owner='常驻'))
    return seeded


def move_segments(prefix):
    return [
        dict(arena='斜轨', start=prefix + 0, end=prefix + 128),
        dict(arena='北槽', start=prefix + 0, end=prefix + 128),
        dict(arena='斜轨', start=prefix + 100_000, end=prefix + 100_128),
        dict(arena='斜轨', start=prefix + 100_128, end=prefix + 100_256),
        dict(arena='外轨', start=prefix + 200_000, end=prefix + 200_128),
        dict(arena='渡线', start=prefix + 300_000, end=prefix + 300_128),
        dict(arena='北槽', start=prefix + 400_000, end=prefix + 400_128),
        dict(arena='外轨', start=prefix + 500_000, end=prefix + 500_128),
    ]


def obtain_batch(app, owner, segments, until=40, expected=200):
    return app.call('obtain-batch', dict(owner=owner, until=until, segments=segments), expected)


def covers(grant, segment):
    return [grant['arena'], grant['start'], grant['end']] == [segment['arena'], segment['start'], segment['end']]


def batch(app, contrast):
    seeded = seed_domains(app)
    before = app.grants()
    point = app.call('pin', {}, 201)['view']
    segments = move_segments(1_000_000)
    receipt = obtain_batch(app, '搬运甲', segments)
    ensure(receipt['revision'] == before['revision'] + 1, '整组申请应只推进一个版本')
    ensure(receipt['confirmed'] is True and receipt['count'] == len(segments), '整组确认结果不完整')
    ensure(len({grant['ticket'] for grant in receipt['grants']}) == len(segments), '票据不唯一')
    for grant, segment in zip(receipt['grants'], segments):
        ensure(covers(grant, segment), '票面对应错位')
        ensure(app.permit(grant)['allowed'], '整组票不可写入')
        ensure(not app.permit(grant, end=segment['end'] + 1)['allowed'], '整组票越界仍被允许')
    ensure(app.grants(view=point)['grants'] == before['grants'], '固定视图被整组提交改写')
    after_seed = app.grants()
    ensure(len(after_seed['grants']) == len(seeded) + len(segments), '整组写入活动表不完整')
    ordinary = app.grant(1_900_000, 1_900_128, owner='普通', arena='外轨')
    ensure(app.permit(ordinary)['allowed'], '整组申请后普通申请不可用')
    revision = app.grants()['revision']
    # 组内同域重叠必须整组拒绝，且不推进版本。
    self_overlap = [dict(arena='斜轨', start=2_500_000, end=2_500_128),
                    dict(arena='斜轨', start=2_500_064, end=2_500_192)]
    before_overlap = app.grants()
    refused = obtain_batch(app, '搬运甲', self_overlap, expected=409)
    ensure(refused['error'] == 'occupied' and refused['segments'] == [[0, 1]], '组内重叠未被拒绝')
    ensure(app.grants() == before_overlap and app.grants()['revision'] == revision, '组内重叠推进了版本或活动表')
    # 仅末段与已有票重叠一个字节：整组拒绝，版本与活动表保持不变。
    before_refusal = app.grants()
    victim = seeded[64]
    one_byte = move_segments(3_000_000)
    one_byte[-1] = dict(arena=victim['arena'], start=victim['end'] - 1, end=victim['end'] + 127)
    refused = obtain_batch(app, '搬运乙', one_byte, expected=409)
    ensure(refused['error'] == 'occupied', '末段一字节重叠未按占用拒绝')
    ensure(refused['segments'] == [len(one_byte) - 1], '冲突段定位错误')
    ensure(any(row['ticket'] == victim['ticket'] for row in refused['conflicts']), '冲突票未返回')
    ensure(app.grants() == before_refusal, '拒绝整组改动了活动表或版本')
    return {'revision': receipt['revision'], 'group': receipt['group'], 'count': receipt['count'],
            'refused': refused['error'], 'elapsed': None if contrast else 'accepted'}


def batch_race(app, contrast):
    seed_domains(app)
    before = app.grants()
    point = app.call('pin', {}, 201)['view']
    left, right = move_segments(1_000_000), move_segments(2_000_000)
    target = dict(arena='外轨', start=3_000_000, end=3_000_128)
    left[3] = dict(target)
    right[3] = dict(target)
    ordinary = dict(arena='渡线', start=4_000_000, end=4_000_128)
    gate = Barrier(2)
    started = perf_counter()

    def mover(owner, segments):
        gate.wait()
        return app.call('obtain-batch', dict(owner=owner, until=40, segments=segments), expected=None)

    with ThreadPoolExecutor(max_workers=3) as pool:
        groups = [pool.submit(mover, owner, segments) for owner, segments in zip(MOVERS, (left, right))]
        # 普通申请与整组竞争并行，固定视图在两者之外保持不变。
        common = pool.submit(app.grant, ordinary['start'], ordinary['end'], owner='普通', arena=ordinary['arena'])
        results = [item.result() for item in groups]
        won = [row for row in results if 'group' in row]
        lost = [row for row in results if row.get('error') == 'occupied']
        normal = common.result()
    elapsed = (perf_counter() - started) * 1000
    ensure(len(won) == 1 and len(lost) == 1, f'两组争用裁决错误：{results}')
    ensure(elapsed <= 750, f'两组结果超出 750 毫秒：{elapsed:.3f}')
    ensure(app.permit(normal)['allowed'], '竞争期间普通申请失败')
    ensure(app.grants(view=point)['grants'] == before['grants'], '竞争改写了固定视图')
    winner = won[0]
    loser_owner = next(owner for owner in MOVERS if owner != winner['grants'][0]['owner'])
    state = app.grants()
    ensure(all(app.permit(grant)['allowed'] for grant in winner['grants']), '胜出组存在不可核验的票')
    ensure(not any(row['owner'] == loser_owner for row in state['grants']), '失手组留下票据')
    ensure(len(state['grants']) == len(before['grants']) + len(winner['grants']) + 1, '竞争后活动表数量错误')
    return {'winner': winner['grants'][0]['owner'], 'loser': loser_owner, 'count': winner['count'],
            'conflicts': len(lost[0]['conflicts']), 'ms': round(elapsed, 3)}


def batch_recovery(root, contrast):
    with Service(root) as app:
        seed_domains(app)
        before = app.grants()
        gate = Barrier(2)
        left, right = move_segments(1_000_000), move_segments(2_000_000)
        target = dict(arena='外轨', start=3_000_000, end=3_000_128)
        left[3] = dict(target)
        right[3] = dict(target)

        def mover(owner, segments):
            gate.wait()
            return app.call('obtain-batch', dict(owner=owner, until=40, segments=segments), expected=None)

        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = [pool.submit(mover, owner, segments) for owner, segments in zip(MOVERS, (left, right))]
            results = [item.result() for item in pending]
        won = [row for row in results if 'group' in row]
        lost = [row for row in results if row.get('error') == 'occupied']
        ensure(len(won) == 1 and len(lost) == 1, '崩溃前两组裁决错误')
        winner, loser = won[0], lost[0]
        losing = right if winner['grants'][0]['owner'] == MOVERS[0] else left
        lost_owner = next(owner for owner in MOVERS if owner != winner['grants'][0]['owner'])
        app.close(kill=True)
    with Service(root) as app:
        ensure(app.call('status')['revision'] == winner['revision'], '重开后版本变化')
        for grant in winner['grants']:
            ensure(app.permit(grant)['allowed'], '重开后胜出组丢票')
        state = app.grants()
        winner_tickets = {grant['ticket'] for grant in winner['grants']}
        ensure(not any(row['owner'] == lost_owner for row in state['grants']), '重开后失手组留下占用')
        for segment in losing:
            occupied = [row for row in state['grants']
                        if row['arena'] == segment['arena'] and row['start'] < segment['end'] and segment['start'] < row['end']]
            ensure(all(row['ticket'] in winner_tickets for row in occupied),
                   f'失手组在 {segment["arena"]} 留下部分占用')
        ensure(len(state['grants']) == len(before['grants']) + winner['count'], '重开后活动表数量错误')
        return {'revision': winner['revision'], 'winner': winner['grants'][0]['owner'],
                'loser': lost_owner, 'count': winner['count'], 'after': len(state['grants'])}

CASES = {'allocate': allocate, 'dual': dual, 'handoff': handoff, 'permit': permit, 'renew': renew,
         'release': release, 'clock': clock, 'views': views, 'flush': flush, 'compact': compact, 'concurrent': concurrent,
         'batch': batch, 'batch-race': batch_race}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workflow', choices=sorted([*CASES, 'ownership', 'recovery', 'truncation', 'refusal', 'batch-recovery']))
    parser.add_argument('--contrast', action='store_true')
    args = parser.parse_args()
    started = perf_counter()
    with TemporaryDirectory(prefix='spurlatch-') as directory:
        root = Path(directory)
        if args.workflow in CASES:
            with Service(root) as app:
                result = CASES[args.workflow](app, args.contrast)
        elif args.workflow == 'batch-recovery':
            result = batch_recovery(root, args.contrast)
        elif args.workflow == 'ownership':
            result = volume_lock(root, args.contrast)
        else:
            modes = {'recovery': 'normal', 'truncation': 'short', 'refusal': 'missing'}
            result = recovery(root, modes[args.workflow])
    print(json.dumps({'workflow': args.workflow, 'contrast': args.contrast, 'result': result,
                      'elapsed_ms': round((perf_counter()-started)*1000, 3)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
