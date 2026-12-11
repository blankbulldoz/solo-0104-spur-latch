"""Bounded demonstrations against a real listening process and a fresh volume."""
import argparse
import json
import threading
import time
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


def batch_renew(root):
    """The r007 succession scenario: 128 tickets, an 8-ticket batch with exact
    boundary cases, a second round aborted by one ticket hitting its deadline
    exactly, all under ordinary obtain traffic and compaction, with a 750 ms
    verify budget and a restart reconciliation."""
    arena = '接班批次'
    traffic_arena = '普通申请'
    total = 128
    pick = 8
    clock_one = 100
    minimum = 20
    clock_two = 119
    expiry_index = 8
    expiry_until = clock_two
    generic_until = 10000
    # Deadline plan for the eight selected tickets (indices 0..7) at clock_one:
    # one has exactly the minimum remaining, one is exactly one tick short.
    plan = [
        clock_one + minimum,        # 0: remaining == 20 -> kept at 120
        clock_one + minimum - 1,     # 1: remaining == 19 -> topped to 120 (+1)
        clock_one + minimum + 50,    # 2: remaining 70 -> kept at 170
        clock_one + minimum + 1,     # 3: remaining 21 -> kept at 121
        clock_one + 2,               # 4: remaining 2 -> topped to 120
        clock_one + 10,              # 5: remaining 10 -> topped to 120
        clock_one + minimum + 100,   # 6: remaining 120 -> kept at 220
        clock_one + 1,               # 7: remaining 1 -> topped to 120
    ]
    expected_round_one = {index: (clock_one + minimum if plan[index] - clock_one < minimum
                                 else plan[index]) for index in range(pick)}
    round_two_indices = [9, 10, 11, 12, expiry_index, 13, 14, 15]

    load_errors = []
    traffic_count = {'done': 0}

    def traffic():
        try:
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = []
                for worker in range(4):
                    for slot in range(24):
                        start = 3_000_000 + worker * 100_000 + slot * 32
                        futures.append(pool.submit(
                            app.grant, start, start + 32, '流量工', traffic_arena, 9000 + slot))
                for future in futures:
                    future.result()
                    traffic_count['done'] += 1
        except Exception as exc:  # noqa: BLE001 - reported back to the scenario
            load_errors.append(('traffic', repr(exc)))

    def maintenance():
        try:
            for _ in range(5):
                app.job('flush')
                app.job('compact')
        except Exception as exc:  # noqa: BLE001
            load_errors.append(('maintenance', repr(exc)))

    with Service(root) as app:
        tickets = []
        for index in range(total):
            if index < pick:
                until = plan[index]
            elif index == expiry_index:
                until = expiry_until
            else:
                until = generic_until
            grant = app.grant(index * 16, index * 16 + 16, owner='接班人', arena=arena, until=until)
            tickets.append(grant['ticket'])
        ensure(len(tickets) == total and len(set(tickets)) == total, '128 张活动票准备失败')

        clock_reply = app.call('clock', {'clock': clock_one})
        ensure(clock_reply['expired'] == [], '第一轮时钟不应使选券到期')
        pinned = app.call('pin', {}, 201)['view']

        traffic_thread = threading.Thread(target=traffic, name='batch-traffic')
        maintenance_thread = threading.Thread(target=maintenance, name='batch-maintenance')
        traffic_thread.start()
        maintenance_thread.start()
        # Let ordinary applications and the first flush/compact cycle enter
        # their concurrent window before the first batch is submitted.
        time.sleep(0.12)

        selected = tickets[:pick]
        started = perf_counter()
        receipt = app.call('renew-batch', {'tickets': selected, 'min_remaining': minimum})
        verified = app.grants(arena=arena)
        by_ticket = {grant['ticket']: grant for grant in verified['grants']}
        for index, ticket in enumerate(selected):
            ensure(ticket in by_ticket, '批次回执对应不上现行期限组')
            ensure(by_ticket[ticket]['until'] == expected_round_one[index],
                   f'第 {index} 张期限不符合最低剩余语义')
        elapsed_ms = (perf_counter() - started) * 1000
        ensure(elapsed_ms <= 750, f'复核全部期限耗时 {elapsed_ms:.1f}ms 超过 750ms')

        results = {item['ticket']: item for item in receipt['results']}
        exact = results[tickets[0]]
        short = results[tickets[1]]
        ensure(exact['action'] == 'kept' and exact['until'] == plan[0], '恰有足够时长的票应保持原期限')
        ensure(short['action'] == 'extended' and short['until'] == clock_one + minimum
               and short['until_before'] == plan[1], '只差一刻度的票应恰好补足一刻度')
        ensure(receipt['submitted'] == pick and len(receipt['results']) == pick,
               '成功回执必须包含整组 8 条结果')
        kept_indices = [i for i in range(pick) if plan[i] - clock_one >= minimum]
        ensure(receipt['kept'] == len(kept_indices) and receipt['extended'] == pick - len(kept_indices),
               '保持/补足计数错误')

        pinned_state = app.grants(arena=arena, view=pinned)
        pinned_by_ticket = {grant['ticket']: grant for grant in pinned_state['grants']}
        for index in range(pick):
            ensure(pinned_by_ticket[tickets[index]]['until'] == plan[index],
                   '固定视图必须保留变更前的期限')

        # Second round: advance to the exact deadline of the otherwise
        # renewable expiry ticket, then submit a batch containing it.
        app.call('clock', {'clock': clock_two})
        round_two = [tickets[index] for index in round_two_indices]
        before_round_two = {grant['ticket']: grant['until']
                           for grant in app.grants(arena=arena)['grants']}
        failure = app.call('renew-batch', {'tickets': round_two, 'min_remaining': minimum}, expected=409)
        ensure(failure['error'] in {'batch_expired', 'expired_ticket'}, '到期批次应被拒绝')
        ensure(any(blocker['ticket'] == tickets[expiry_index]
                   and blocker['reason'] == 'expired_ticket' for blocker in failure.get('blockers', [])),
               '失败回执必须指出恰好到期的那张票')
        after_round_two = {grant['ticket']: grant['until']
                          for grant in app.grants(arena=arena)['grants']}
        ensure(before_round_two == after_round_two, '任一票到期时整批不得有任何更新')
        for index in round_two_indices:
            if index == expiry_index:
                continue
            ensure(tickets[index] in after_round_two and after_round_two[tickets[index]] == generic_until,
                   '被连带的正常票期限被误改')

        traffic_thread.join(timeout=30)
        maintenance_thread.join(timeout=30)
        ensure(not traffic_thread.is_alive() and not maintenance_thread.is_alive(), '并发负载未结束')
        ensure(not load_errors, f'并发负载出错：{load_errors}')

        # The legacy single-ticket interface stays usable after both rounds.
        single = app.call('renew', {'ticket': tickets[9], 'until': generic_until + 1}, 200)
        ensure(single['grant']['ticket'] == tickets[9], '现有逐张续期接口必须继续可用')

        before_restart = app.grants(arena=arena)
        status_before = app.call('status')

    with Service(root) as reopened:
        after_restart = reopened.grants(arena=arena)
        ensure(after_restart == before_restart, '重开后卷状态与重开前快照不一致')
        restarted_by_ticket = {grant['ticket']: grant for grant in after_restart['grants']}
        for index in range(pick):
            ticket = tickets[index]
            ensure(ticket in restarted_by_ticket, '重开后第一轮成功回执的票缺失')
            ensure(restarted_by_ticket[ticket]['until'] == expected_round_one[index],
                   '重开后第一轮整组期限不能对应回执')
        ensure(reopened.permit({'ticket': tickets[0], 'arena': arena,
                                'start': 0, 'end': 16})['allowed'], '重开后批次票许可应保持')
        recovery = reopened.call('status')['recovery']

    return {
        'tickets': total, 'batch': pick,
        'round_one': {'revision': receipt['revision'], 'clock': receipt['clock'],
                      'kept': receipt['kept'], 'extended': receipt['extended'],
                      'elapsed_ms': round(elapsed_ms, 3),
                      'budget_ms': 750, 'within_budget': elapsed_ms <= 750},
        'round_two': {'status': failure['error'], 'blockers': len(failure.get('blockers', [])),
                      'batch_unchanged': before_round_two == after_round_two},
        'pinned_prechange': {tickets[i]: plan[i] for i in range(pick)},
        'traffic_obtains': traffic_count['done'], 'maintenance_cycles': 5,
        'revision_before_restart': status_before['revision'],
        'recovery': recovery,
    }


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
         'release': release, 'clock': clock, 'views': views, 'flush': flush, 'compact': compact, 'concurrent': concurrent}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workflow', choices=sorted([*CASES, 'ownership', 'recovery', 'truncation',
                                                    'refusal', 'batch-renew', 'batch', 'renew-batch']))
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
        elif args.workflow in {'batch-renew', 'batch', 'renew-batch'}:
            result = batch_renew(root)
        else:
            modes = {'recovery': 'normal', 'truncation': 'short', 'refusal': 'missing'}
            result = recovery(root, modes[args.workflow])
    print(json.dumps({'workflow': args.workflow, 'contrast': args.contrast, 'result': result,
                      'elapsed_ms': round((perf_counter()-started)*1000, 3)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
