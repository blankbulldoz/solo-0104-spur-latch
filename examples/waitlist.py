"""候补队列的生产流程复演：斜轨重叠链与 32 候补 / 128 票规模轮次。

两个场景都驱动真实的 ``python -m spurlatch`` 子进程和独立卷目录：

* ``chain`` —— 斜轨先占 [0,128)，依次候补 [32,96)、[64,112)，贴边申请
  [128,192) 先拿票；释放 [0,128) 后第一候补按序领到完整 [32,96)，第二候补
  [64,112) 等第一张候补票释放（另测时钟到期路径）；随后 SIGKILL 结束进程，
  重开核对入队顺序、已授票关系与票据唯一性。
* ``scale`` —— 独立 Linux 卷预有 128 张分散活动票，放入 32 个候补：16 个组成
  8 条 [a+32,a+96)/[a+64,a+112) 重叠链，另 16 个彼此相离且不碰任何预占票
  （入队即同帧得票，证明相离写入不被搁置）。后台压实与四路普通申请压载期间，
  测量“释放回执 → 首个应推进候补可核验有效”的耗时，阈值 750ms；轮次结束后
  杀进程重开，逐单核对原顺序与唯一授票。

用法（在仓库根目录）：
    python3 examples/waitlist.py chain
    python3 examples/waitlist.py scale
    python3 examples/waitlist.py all
    python3 examples/waitlist.py scale --volume /tmp/spur-wait-scale --keep
"""
import argparse
import json
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

from client import Service

FAR = 10**9
LIMIT_MS = 750
CHAIN_ARENA = '斜轨'
SCALE_ARENA = '轮轨'
LOAD_BASE = 20_000_000
LOAD_STRIDE = 2_000_000


def ensure(condition, message):
    if not condition:
        raise AssertionError(message)


def snapshot_waits(app):
    return [(w['seq'], w['id'], w['arena'], w['start'], w['end'], w['owner'],
             w['until'], w['state'], w['ticket']) for w in app.call('waitlist')['waits']]


def verify_wait(app, wait_id, arena, start, end, *, started=None, limit_ms=LIMIT_MS):
    """轮询候补状态与在线许可，返回 (wait, permit, 耗时毫秒)。"""
    t0 = perf_counter() if started is None else started
    deadline = t0 + limit_ms / 1000
    verdict = None
    wait = None
    while True:
        wait = app.call(f'wait/{wait_id}')['wait']
        if wait['state'] == 'granted' and wait['ticket']:
            verdict = app.call('permit', {
                'ticket': wait['ticket'], 'arena': arena, 'start': start, 'end': end})
            if verdict.get('allowed'):
                return wait, verdict, (perf_counter() - t0) * 1000
        if perf_counter() >= deadline:
            raise AssertionError(
                f'候补 {wait_id[:8]} 未在 {limit_ms}ms 内可核验为有效：state={wait["state"]} verdict={verdict}')
        time.sleep(0.002)


def timed_release(app, ticket, wait_id, arena, start, end):
    receipt = app.call('release', {'ticket': ticket})
    t_receipt = perf_counter()
    wait, verdict, latency_ms = verify_wait(
        app, wait_id, arena, start, end, started=t_receipt)
    promoted_ids = [item['wait']['id'] for item in receipt.get('promoted', [])]
    ensure(wait_id in promoted_ids, '释放回执未在同一提交中推进应候补')
    ensure(latency_ms <= LIMIT_MS, f'推进耗时 {latency_ms:.1f}ms 超过 {LIMIT_MS}ms')
    return {'revision': receipt['revision'], 'ticket': wait['ticket'],
            'receipt_to_verified_ms': round(latency_ms, 3),
            'receipt_promoted_same_commit': True, 'permit': verdict}


def assert_unique_tickets(app, waits):
    ticket_ids = [w['ticket'] for w in waits if w['ticket']]
    grant_ids = [g['ticket'] for g in app.call('grants')['grants']]
    ensure(len(ticket_ids) == len(set(ticket_ids)), '候补授出了重复票据')
    ensure(len(grant_ids) == len(set(grant_ids)), '活动表出现重复票据')
    return ticket_ids, grant_ids


def chain_flow(app):
    """斜轨主故事 + 到期路径；不含进程重启。返回过程报告与关键句柄。"""
    report = {'steps': []}

    t0 = app.grant(0, 128, owner='折返', arena=CHAIN_ARENA, until=FAR)
    report['steps'].append('obtain [0,128) 斜轨占位')

    w1 = app.call('wait', {'arena': CHAIN_ARENA, 'owner': '北槽',
                           'start': 32, 'end': 96, 'until': FAR})['wait']
    ensure((w1['seq'], w1['state']) == (1, 'waiting'), '首个候补未按序号入队')
    w2 = app.call('wait', {'arena': CHAIN_ARENA, 'owner': '东槽',
                           'start': 64, 'end': 112, 'until': FAR})['wait']
    ensure((w2['seq'], w2['state']) == (2, 'waiting'), '第二个相交候补入队顺序错误')
    report['waits'] = [w1['id'], w2['id']]

    t3 = app.grant(128, 192, owner='渡线', arena=CHAIN_ARENA, until=FAR)
    ensure(app.permit(t3)['allowed'], '贴边 [128,192) 申请未先拿票')
    ensure(app.permit(t0)['allowed'], '占位票 [0,128) 在贴边申请后失效')
    order = [w['id'] for w in app.call('waitlist')['waits']]
    ensure(order == [w1['id'], w2['id']], '候补入队先后不可观测')
    report['steps'].append('候补 [32,96)、[64,112) 依次入队；贴边 [128,192) 即时得票')

    first = timed_release(app, t0['ticket'], w1['id'], CHAIN_ARENA, 32, 96)
    g1 = first['ticket']
    ensure(app.call('permit', {'ticket': g1, 'arena': CHAIN_ARENA,
                               'start': 32, 'end': 97})['reason'] == 'outside_ticket',
           '第一候补票未严格覆盖完整 [32,96)')
    ensure(app.call(f'wait/{w2["id"]}')['wait']['state'] == 'waiting',
           '第二相交候补不应在第一候补得票前推进')
    report['first_release'] = first

    second = timed_release(app, g1, w2['id'], CHAIN_ARENA, 64, 112)
    g2 = second['ticket']
    ensure(app.call('permit', {'ticket': g2, 'arena': CHAIN_ARENA,
                               'start': 64, 'end': 113})['reason'] == 'outside_ticket',
           '第二候补票未严格覆盖完整 [64,112)')
    report['second_release'] = second
    report['tickets'] = {'first_wait_grant': g1, 'second_wait_grant': g2,
                         'adjacent_grant': t3['ticket'], 'holder': t0['ticket']}

    # 到期路径：占位票 until=10，时钟推进到 10 时过期，等待者同帧得票。
    blocker = app.grant(256, 384, owner='到期占位', arena=CHAIN_ARENA, until=10)
    wx = app.call('wait', {'arena': CHAIN_ARENA, 'owner': '到期候补',
                           'start': 288, 'end': 352, 'until': FAR})['wait']
    clock_receipt = app.call('clock', {'clock': 10})
    ensure(blocker['ticket'] in clock_receipt['expired'], '到期列表缺少占位票')
    t_clock = perf_counter()
    wx_after, _, expiry_ms = verify_wait(app, wx['id'], CHAIN_ARENA, 288, 352,
                                         started=t_clock)
    ensure(wx_after['ticket'] is not None, '到期释放未推进到期链候补')
    ensure(not app.permit(blocker)['allowed'], '已到期占位票仍可核验写入')
    report['expiry_chain'] = {'wait': wx['id'], 'grant': wx_after['ticket'],
                              'clock_to_verified_ms': round(expiry_ms, 3)}

    # 一次“入队即满足”的候补，供杀进程重开核对。
    wr = app.call('wait', {'arena': CHAIN_ARENA, 'owner': '重启核对',
                           'start': 700, 'end': 768, 'until': FAR})
    ensure(wr['wait']['state'] == 'granted' and wr['grant'], '相离候补应入队即得票')
    report['restart_wait'] = wr['wait']['id']
    report['before_restart'] = snapshot_waits(app)
    report['revision_before_kill'] = app.call('status')['revision']
    return report


def chain(volume=None, keep=False):
    own = volume is None
    root = Path(volume) if volume else Path(tempfile.mkdtemp(prefix='spur-wait-chain-'))
    root.mkdir(parents=True, exist_ok=True)
    report = {'scenario': 'chain', 'volume': str(root)}
    try:
        with Service(root) as app:
            flow = chain_flow(app)
            app.close(kill=True)
        with Service(root) as app2:
            after = snapshot_waits(app2)
            ensure(after == flow['before_restart'], '重开后候补原顺序或授票关系改变')
            status = app2.call('status')
            ensure(status['revision'] == flow['revision_before_kill'], '重开后修订号变化')
            ready = app2.call('ready')
            ensure(ready['ready'] is True, '重开后卷未就绪')
            waits = app2.call('waitlist')['waits']
            ticket_ids = [w['ticket'] for w in waits if w['ticket']]
            ensure(len(ticket_ids) == len(set(ticket_ids)), '重开后出现重复授票')
            by_id = {w['id']: w for w in waits}
            g2 = flow['tickets']['second_wait_grant']
            gx = flow['expiry_chain']['grant']
            gr = by_id[flow['restart_wait']]['ticket']
            ensure(app2.permit({'ticket': g2, 'arena': CHAIN_ARENA,
                                'start': 64, 'end': 112})['allowed'], '重开后第二候补票失效')
            ensure(app2.permit({'ticket': gx, 'arena': CHAIN_ARENA,
                                'start': 288, 'end': 352})['allowed'], '重开后到期链授票失效')
            ensure(app2.permit({'ticket': gr, 'arena': CHAIN_ARENA,
                                'start': 700, 'end': 768})['allowed'], '重开后重启核对票失效')
            old_g1 = flow['tickets']['first_wait_grant']
            ensure(not app2.permit({'ticket': old_g1, 'arena': CHAIN_ARENA,
                                    'start': 32, 'end': 96})['allowed'],
                   '已释放的第一候补票在重开后复活')
            report['restart'] = {
                'order_match': True, 'wait_count': len(waits),
                'unique_granted_tickets': len(ticket_ids),
                'recovery': status['recovery'], 'ready': ready['ready'],
            }
        report['flow'] = {k: v for k, v in flow.items() if k != 'before_restart'}
        report['passed'] = True
    finally:
        if own and not keep:
            shutil.rmtree(root, ignore_errors=True)
    return report


def scale(volume=None, keep=False, sends_per_sender=24):
    own = volume is None
    root = Path(volume) if volume else Path(tempfile.mkdtemp(prefix='spur-wait-scale-'))
    root.mkdir(parents=True, exist_ok=True)
    report = {'scenario': 'scale', 'volume': str(root), 'threshold_ms': LIMIT_MS}
    try:
        with Service(root) as app:
            # 1) 预有 128 张彼此分散的活动票（步长 10000、宽 128）。
            scattered = []
            for i in range(128):
                start = 100_000 + i * 10_000
                grant = app.grant(start, start + 128, owner=f'散票{i:03d}',
                                  arena=SCALE_ARENA, until=FAR)
                scattered.append(grant)
            ensure(len(app.grants(arena=SCALE_ARENA)['grants']) == 128,
                   '128 张预占票未全部就位')

            # 2) 32 个候补：前 16 个是 8 条重叠链（每条 A/B 相交且都压在一张散票上），
            #    后 16 个彼此相离、与所有预占票不相交。
            chain_waits = []
            for c in range(8):
                origin = 100_000 + c * 10_000
                a = app.call('wait', {'arena': SCALE_ARENA, 'owner': f'链{c}甲',
                                      'start': origin + 32, 'end': origin + 96,
                                      'until': FAR})['wait']
                b = app.call('wait', {'arena': SCALE_ARENA, 'owner': f'链{c}乙',
                                      'start': origin + 64, 'end': origin + 112,
                                      'until': FAR})['wait']
                ensure(a['state'] == 'waiting' and b['state'] == 'waiting',
                       f'链 {c} 的相交候补未排队')
                chain_waits.extend([a, b])
            disjoint_waits = []
            for j in range(16):
                start = 9_000_000 + j * 4096
                reply = app.call('wait', {'arena': SCALE_ARENA, 'owner': f'离票{j:02d}',
                                          'start': start, 'end': start + 128, 'until': FAR})
                ensure(reply['wait']['state'] == 'granted' and reply['grant'],
                       f'相离候补 {j} 被搁置')
                ensure(reply['grant']['start'] == start and reply['grant']['end'] == start + 128,
                       '相离候补未领到完整区间')
                ensure(app.permit(reply['grant'])['allowed'], '相离候补授票不可核验')
                disjoint_waits.append(reply['wait'])

            queue = app.call('waitlist')['waits']
            ensure(len(queue) == 32, '候补总数不是 32')
            ensure([w['seq'] for w in queue] == list(range(1, 33)), '候补序号不连续或乱序')
            report['setup'] = {'preloaded_tickets': 128, 'waiters': 32,
                               'chain_waiters': len(chain_waits),
                               'disjoint_waiters_granted_at_enqueue': len(disjoint_waits)}

            # 3) 制造段历史并固定一个读视图，让后台压实有真实合并工作。
            pinned = app.call('pin', {}, 201)['view']
            flush1 = app.job('flush')
            for i in range(16, 32):
                app.call('renew', {'ticket': scattered[i]['ticket'], 'until': FAR + 1000 + i})
            flush2 = app.job('flush')
            compact_job = app.call('compact', {}, 202)['job']

            # 4) 四路普通申请压载（各自独立设备域与旋转区间，应全部成功）。
            errors = []

            def sender(tid):
                successes = 0
                for i in range(sends_per_sender):
                    start = LOAD_BASE + tid * LOAD_STRIDE + i * 256
                    try:
                        app.call('obtain', {
                            'arena': f'压载轨{tid}', 'owner': f'四路{tid}-{i}',
                            'start': start, 'end': start + 16, 'until': FAR})
                        successes += 1
                    except RuntimeError as exc:
                        errors.append((tid, i, str(exc)))
                return successes

            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit(sender, tid) for tid in range(4)]
                for _ in range(50):
                    state = app.call(f'jobs/{compact_job}')['state']
                    if state in ('running', 'completed', 'failed'):
                        break
                    time.sleep(0.005)
                compact_state_at_release = app.call(f'jobs/{compact_job}')['state']
                time.sleep(0.15)  # 让四路发送进入持续提交

                # 5) 释放第一条链的占位散票，测量首个应推进候补 A0。
                a0 = chain_waits[0]
                origin0 = 100_000
                timed = timed_release(app, scattered[0]['ticket'], a0['id'],
                                      SCALE_ARENA, origin0 + 32, origin0 + 96)
                report['headline'] = timed
                report['compact_state_at_release'] = compact_state_at_release

                # 6) 链序与全局不变量在压载后立即核对。
                b0 = chain_waits[1]
                ensure(app.call(f'wait/{b0["id"]}')['wait']['state'] == 'waiting',
                       '第二个相交候补越过第一个候补提前得票')
                for c in range(1, 8):
                    for w in chain_waits[2 * c:2 * c + 2]:
                        ensure(app.call(f'wait/{w["id"]}')['wait']['state'] == 'waiting',
                               f'未释放链 {c} 的候补被错误推进')
                for w in disjoint_waits:
                    cur = app.call(f'wait/{w["id"]}')['wait']
                    ensure(cur['state'] == 'granted' and cur['ticket'], '相离候补在轮次中丢失授票')
                ticket_ids, grant_ids = assert_unique_tickets(app, app.call('waitlist')['waits'])
                report['uniqueness'] = {'wait_tickets': len(ticket_ids),
                                         'active_grants': len(grant_ids)}

                sender_success = [future.result() for future in futures]
            ensure(not errors, f'四路普通申请出现失败：{errors[:3]}')
            report['load'] = {'senders': 4, 'per_sender': sends_per_sender,
                              'successes': sum(sender_success), 'per_thread': sender_success}

            compact_result = app.wait(compact_job)
            report['compact'] = compact_result

            # 7) 负载撤去后释放 A0 领到的票，B0 应按序领到 [64,112)。
            g_a0 = timed['ticket']
            second = timed_release(app, g_a0, b0['id'], SCALE_ARENA,
                                   origin0 + 64, origin0 + 112)
            report['chain0_second_step'] = second

            final_queue = app.call('waitlist')['waits']
            ensure([w['seq'] for w in final_queue] == list(range(1, 33)), '最终队列顺序被破坏')
            final_snapshot = [(w['seq'], w['id'], w['state'], w['ticket']) for w in final_queue]
            report['final_queue_summary'] = {
                'granted': sum(w['state'] == 'granted' for w in final_queue),
                'waiting': sum(w['state'] == 'waiting' for w in final_queue),
                'expired': sum(w['state'] == 'expired' for w in final_queue),
                'canceled': sum(w['state'] == 'canceled' for w in final_queue),
            }
            report['before_kill_snapshot'] = final_snapshot
            report['revision_before_kill'] = app.call('status')['revision']
            app.close(kill=True)

        # 8) 杀进程重开：32 单原顺序与已授出的唯一票必须可查。
        with Service(root) as app2:
            reopened = app2.call('waitlist')['waits']
            reopened_snapshot = [(w['seq'], w['id'], w['state'], w['ticket']) for w in reopened]
            ensure(reopened_snapshot == report['before_kill_snapshot'],
                   '重开后 32 个候补的顺序或授票发生变化')
            status = app2.call('status')
            ensure(status['revision'] == report['revision_before_kill'], '重开后修订号不一致')
            ensure(app2.call('ready')['ready'] is True, '重开后未就绪')
            tickets = [w['ticket'] for w in reopened if w['ticket']]
            ensure(len(tickets) == len(set(tickets)), '重开后候补票据重复生效')
            # B0 在杀进程前已授票，重开后许可必须仍有效；A0 的票已释放，应拒绝。
            b0_id = chain_waits[1]['id']
            b0_ticket = next(w['ticket'] for w in reopened if w['id'] == b0_id)
            ensure(app2.permit({'ticket': b0_ticket, 'arena': SCALE_ARENA,
                                'start': 100_064, 'end': 100_112})['allowed'],
                   '重开后第二链候补票不可核验')
            ensure(not app2.permit({'ticket': g_a0, 'arena': SCALE_ARENA,
                                    'start': 100_032, 'end': 100_096})['allowed'],
                   '重开后已释放的 A0 票复活')
            report['restart'] = {'order_match': True, 'waiters': len(reopened),
                                 'unique_tickets': len(set(tickets)),
                                 'recovery': status['recovery']}
        report['passed'] = True
    finally:
        if own and not keep:
            shutil.rmtree(root, ignore_errors=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('scenario', choices=['chain', 'scale', 'all'])
    parser.add_argument('--volume', help='单场景使用的固定卷目录（默认临时目录，结束清理）')
    parser.add_argument('--keep', action='store_true', help='保留临时卷目录')
    parser.add_argument('--sends', type=int, default=24, help='每个压载发送方的普通申请数')
    args = parser.parse_args()
    started = perf_counter()
    reports = []
    try:
        if args.scenario in ('chain', 'all'):
            reports.append(chain(args.volume if args.scenario == 'chain' else None, args.keep))
        if args.scenario in ('scale', 'all'):
            reports.append(scale(args.volume if args.scenario == 'scale' else None,
                                 args.keep, sends_per_sender=args.sends))
    except AssertionError as exc:
        print(json.dumps({'passed': False, 'error': str(exc),
                          'elapsed_ms': round((perf_counter() - started) * 1000, 3)},
                         ensure_ascii=False, indent=2))
        print(f'FAILED: {exc}', file=sys.stderr)
        raise SystemExit(1)
    for report in reports:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    worst = 0.0
    for report in reports:
        worst = max(worst, report.get('headline', {}).get('receipt_to_verified_ms', 0))
        flow = report.get('flow') or {}
        for key in ('first_release', 'second_release'):
            worst = max(worst, flow.get(key, {}).get('receipt_to_verified_ms', 0))
        worst = max(worst, flow.get('expiry_chain', {}).get('clock_to_verified_ms', 0))
    print(json.dumps({'workflow': 'waitlist-' + args.scenario, 'passed': True,
                      'worst_promotion_verified_ms': round(worst, 3), 'limit_ms': LIMIT_MS,
                      'elapsed_ms': round((perf_counter() - started) * 1000, 3)},
                     ensure_ascii=False))


if __name__ == '__main__':
    main()
