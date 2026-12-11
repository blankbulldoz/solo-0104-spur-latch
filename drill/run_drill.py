"""夜间岔栓接管/回退演练主编排（Linux 可复跑，仅用标准库）。

阶段流：
  0 建卷并启动旧实例 old-1，入口固定地址注册 old-1
  1 铺设 4 段 128 张活动票，确认一笔子区间交接（接手票允许/原票拒绝）
  2 四路客户端从固定地址连续轮询该子区间（每轮接手票+原票，轮间 10ms）
  3 竞争实例挂同一卷 → 卷忙退出码 2；期间确认 old-1 仍答应接手票、拒绝原票
  4 正常退让（SIGTERM）后的接管 old-1 → new-1，度量四路空窗 ≤ 2s
  5 回退演练：new-1 退让，old-2 在同一卷重开，四路用原地址原范围继续核对
  6 强退（SIGKILL）并给最新 WAL 留短尾后的接管 old-2 → new-2，度量空窗 ≤ 2s
  7 终态核对：128 张活动票、接手票允许/原票拒绝、恢复报告截断短尾
  8 汇总分析，出 analysis.json 与 report.md

用法：
  python3 -I -m drill.run_drill                 # 自动建带时间戳的运行目录
  python3 -I -m drill.run_drill --run-dir DIR  # 指定运行目录
  python3 -I -m drill.analyze_cli DIR          # 只对已有运行目录重新分析
"""
import argparse
import json
import time
from pathlib import Path

from urllib.parse import urlencode

from drill.analyze import analyze_run
from drill.common import (ARENA, DEAL_END, DEAL_START, GAP_LIMIT_S, LATCH_PREFIX,
                          POLL_CLIENTS, SEGMENTS, TOTAL_TICKETS, Endpoint,
                          environment_record, free_port, http_get, http_post,
                          iso, now_ns, write_json_atomic, write_jsonl)
from drill.entry import EntryGateway, Registry
from drill.instance import Instance, compete_for_volume
from drill.poller import Pollers
from drill.shorttail import leave_short_tail
from drill.volume_init import confirm_deal, seed_volume

ENTRY_HOST = '127.0.0.1'
ENTRY_PORT = 9010
SETTLE_S = 2.0          # 每个轮询阶段的观察时长（秒）


def check_active_tickets(endpoint, events, phase):
    query = urlencode({'arena': ARENA})
    code, body, _id, _via, err = http_get(
        f'{endpoint.base}{LATCH_PREFIX}/grants?{query}')
    if code != 200:
        raise RuntimeError(f'{phase} 查询活动票失败：{code} {body} {err}')
    count = len(body['grants'])
    write_jsonl(events, {'kind': 'active_ticket_checkpoint', 'phase': phase,
                         'ts_ns': now_ns(), 'active_tickets': count,
                         'expected': TOTAL_TICKETS, 'identity': _id,
                         'revision': body.get('revision'), 'clock': body.get('clock')})
    return count, body


def check_invariant_via_entry(entry, deal_ticket, original_ticket, events, phase):
    """通过固定入口复核接手票允许、原票拒绝（失败/超时也记录）。"""
    payload_deal = {'ticket': deal_ticket, 'arena': ARENA,
                    'start': DEAL_START, 'end': DEAL_END}
    payload_orig = {'ticket': original_ticket, 'arena': ARENA,
                    'start': DEAL_START, 'end': DEAL_END}
    d_code, d_body, d_id, d_via, d_err = http_post(
        f'{entry.base}{LATCH_PREFIX}/permit', payload_deal)
    o_code, o_body, o_id, o_via, o_err = http_post(
        f'{entry.base}{LATCH_PREFIX}/permit', payload_orig)
    record = {'kind': 'invariant_check', 'phase': phase, 'ts_ns': now_ns(),
              'deal': {'http_code': d_code, 'allowed': (d_body or {}).get('allowed'),
                       'identity': d_id, 'via': d_via, 'error': d_err},
              'original': {'http_code': o_code, 'allowed': (o_body or {}).get('allowed'),
                           'reason': (o_body or {}).get('reason'),
                           'identity': o_id, 'via': o_via, 'error': o_err}}
    record['holds'] = (d_code == 200 and d_body.get('allowed') is True
                       and o_code == 200 and o_body.get('allowed') is False)
    write_jsonl(events, record)
    return record


def run(run_dir):
    run_dir = Path(run_dir)
    (run_dir / 'instances').mkdir(parents=True, exist_ok=True)
    volume_root = run_dir / 'spur-volume'
    events = run_dir / 'events.jsonl'
    registry_path = run_dir / 'registry.json'

    config = {
        'started_ns': now_ns(), 'started_iso': iso(now_ns()),
        'run_dir': str(run_dir), 'volume_root': str(volume_root),
        'entry_address': f'{ENTRY_HOST}:{ENTRY_PORT}',
        'segments': SEGMENTS, 'active_tickets_expected': TOTAL_TICKETS,
        'deal_span': [DEAL_START, DEAL_END], 'poll_clients': POLL_CLIENTS,
        'poll_interval_ms': 10, 'gap_limit_seconds': GAP_LIMIT_S,
        'phase_settle_seconds': SETTLE_S,
        'environment': environment_record(),
    }
    write_json_atomic(run_dir / 'config.json', config)
    write_jsonl(events, {'kind': 'run_start', 'ts_ns': now_ns(),
                         'ts_iso': iso(now_ns()), 'config': config})

    registry = Registry(registry_path)
    entry = EntryGateway(Endpoint(ENTRY_HOST, ENTRY_PORT), registry, events)
    entry.start()

    instances = {}

    def new_instance(name):
        inst = Instance(name, volume_root, Endpoint('127.0.0.1', free_port()), run_dir)
        instances[name] = inst
        return inst

    def takeover(old_name, new_name, mode, phase, short_tail=False):
        """执行一次退让+接管，并在切换前后打点，供分析模块算四路空窗。"""
        old = instances[old_name]
        successor = new_instance(new_name)
        pollers.set_phase(f'{phase}-pre')
        time.sleep(0.4)  # 让四路在旧实例上积累一段稳定应答
        write_jsonl(events, {'kind': 'takeover_begin', 'phase': phase, 'mode': mode,
                             'from': old_name, 'to': new_name, 'ts_ns': now_ns(),
                             'ts_iso': iso(now_ns())})
        if mode == 'graceful':
            old.stop_graceful(events)
        else:
            old.stop_force(events)
            if short_tail:
                leave_short_tail(volume_root, events, f'{phase}:{mode}')
        # 继任实例挂同一卷；卷忙锁已随旧进程释放，这里应成功就绪。
        successor.start(events)
        registry.publish(successor, f'{phase}:{mode}')
        pollers.set_phase(f'{phase}-post')
        write_jsonl(events, {'kind': 'takeover_published', 'phase': phase,
                             'instance': new_name, 'ts_ns': now_ns(),
                             'ts_iso': iso(now_ns())})
        time.sleep(SETTLE_S)
        return successor

    try:
        # ---- 阶段 0a：无就绪后端时，入口必须直接拒绝（失败闸门演示）----------
        registry.clear('gate-failure-demo:no-instance-ready')
        g_code, g_body, g_id, g_via, g_err = http_post(
            f'{Endpoint(ENTRY_HOST, ENTRY_PORT).base}{LATCH_PREFIX}/permit',
            {'ticket': 'gate-demo', 'arena': ARENA,
             'start': DEAL_START, 'end': DEAL_END})
        gate_ok = (g_code == 503 and g_id is None and g_via == 'gateway-refused')
        write_jsonl(events, {'kind': 'gate_failure_demo', 'ts_ns': now_ns(),
                             'ts_iso': iso(now_ns()), 'http_code': g_code,
                             'upstream_identity': g_id, 'via': g_via,
                             'body': g_body, 'error': g_err,
                             'refused_without_upstream': gate_ok})
        if not gate_ok:
            raise AssertionError(f'入口把请求交给了未就绪实例：{g_code} {g_id} {g_via}')

        # ---- 阶段 0：旧实例 old-1 上线，入口指向它 --------------------------
        old1 = new_instance('old-1')
        old1.start(events)
        registry.publish(old1, 'initial')
        count0, _ = check_active_tickets(old1.endpoint, events, 'phase0-empty')

        # ---- 阶段 1：铺票 + 确认子区间交接 ----------------------------------
        grants = seed_volume(old1.endpoint, events)
        deal = confirm_deal(old1.endpoint, events, grants)
        count1, _ = check_active_tickets(old1.endpoint, events, 'phase1-after-deal')
        if count1 != TOTAL_TICKETS:
            raise AssertionError(f'交接后活动票应为 {TOTAL_TICKETS}，实际 {count1}')

        # ---- 阶段 2：四路轮询上线 -------------------------------------------
        pollers = Pollers(Endpoint(ENTRY_HOST, ENTRY_PORT), ARENA,
                          deal['deal_span'], deal['deal_ticket'],
                          deal['original_ticket'], events)
        pollers.set_phase('baseline')
        pollers.start()
        time.sleep(SETTLE_S)
        base = check_invariant_via_entry(Endpoint(ENTRY_HOST, ENTRY_PORT),
                                         deal['deal_ticket'],
                                         deal['original_ticket'], events, 'baseline')
        if not base['holds']:
            raise AssertionError('基线不变量不成立')

        # ---- 阶段 3：卷忙竞争；旧实例仍从固定地址正常应答 --------------------
        pollers.set_phase('contention')
        code, log_text = compete_for_volume(volume_root, run_dir, events,
                                            name='contender-1')
        if code != 2:
            raise AssertionError(f'竞争实例应以退出码 2 报卷忙，实际 {code}')
        time.sleep(SETTLE_S)
        contended = check_invariant_via_entry(
            Endpoint(ENTRY_HOST, ENTRY_PORT), deal['deal_ticket'],
            deal['original_ticket'], events, 'contention')
        if not contended['holds'] or contended['deal']['identity'] != 'old-1':
            raise AssertionError('卷忙期间入口未继续由 old-1 给出正确判定')

        # ---- 阶段 4：正常退让后的接管 old-1 -> new-1 ------------------------
        new1 = takeover('old-1', 'new-1', 'graceful', 'graceful-takeover')
        count4, status4_body = check_active_tickets(new1.endpoint, events,
                                                    'phase4-new1')
        if count4 != TOTAL_TICKETS:
            raise AssertionError(f'正常接管后活动票应为 {TOTAL_TICKETS}，实际 {count4}')
        g4 = check_invariant_via_entry(Endpoint(ENTRY_HOST, ENTRY_PORT),
                                       deal['deal_ticket'], deal['original_ticket'],
                                       events, 'graceful-takeover')
        if not g4['holds'] or g4['deal']['identity'] != 'new-1':
            raise AssertionError('正常接管后不变量或实例身份异常')

        # ---- 阶段 5：回退演练 new-1 退让，old-2 同卷重开 --------------------
        old2 = takeover('new-1', 'old-2', 'graceful', 'rollback')
        count5, _ = check_active_tickets(old2.endpoint, events, 'phase5-rollback')
        if count5 != TOTAL_TICKETS:
            raise AssertionError(f'回退后活动票应为 {TOTAL_TICKETS}，实际 {count5}')
        rb = check_invariant_via_entry(Endpoint(ENTRY_HOST, ENTRY_PORT),
                                       deal['deal_ticket'], deal['original_ticket'],
                                       events, 'rollback')
        if not rb['holds'] or rb['deal']['identity'] != 'old-2':
            raise AssertionError('回退后未用原地址/原范围维持不变量')

        # ---- 阶段 6：强退 + 短尾后的接管 old-2 -> new-2 ---------------------
        new2 = takeover('old-2', 'new-2', 'force', 'forced-takeover',
                        short_tail=True)
        # 恢复报告应体现短尾截断。
        scode, sbody, _sid, _svia, serr = http_get(
            f'{new2.endpoint.base}{LATCH_PREFIX}/status')
        recovery = (sbody or {}).get('recovery', {})
        write_jsonl(events, {'kind': 'recovery_report', 'phase': 'forced-takeover',
                             'ts_ns': now_ns(), 'identity': _sid, 'status': sbody,
                             'recovery': recovery, 'http_code': scode, 'error': serr})
        if scode != 200 or recovery.get('truncated_bytes', 0) <= 0:
            raise AssertionError(f'继任实例未报告短尾截断：{recovery} {serr}')
        count6, _ = check_active_tickets(new2.endpoint, events, 'phase6-new2')
        if count6 != TOTAL_TICKETS:
            raise AssertionError(f'强退接管后活动票应为 {TOTAL_TICKETS}，实际 {count6}')
        f6 = check_invariant_via_entry(Endpoint(ENTRY_HOST, ENTRY_PORT),
                                       deal['deal_ticket'], deal['original_ticket'],
                                       events, 'forced-takeover')
        if not f6['holds'] or f6['deal']['identity'] != 'new-2':
            raise AssertionError('强退接管后不变量或实例身份异常')
        time.sleep(SETTLE_S)

        # ---- 阶段 7：终态核对 ------------------------------------------------
        final_count, final_state = check_active_tickets(
            new2.endpoint, events, 'phase7-final')
        final_inv = check_invariant_via_entry(
            Endpoint(ENTRY_HOST, ENTRY_PORT), deal['deal_ticket'],
            deal['original_ticket'], events, 'final')
        write_json_atomic(run_dir / 'deal.json', deal)
        write_json_atomic(run_dir / 'final_state.json', {
            'active_tickets': final_count, 'revision': final_state.get('revision'),
            'clock': final_state.get('clock'), 'invariant_holds': final_inv['holds'],
            'identity': final_inv['deal']['identity']})
    finally:
        # ---- 阶段 8：收口与分析 ---------------------------------------------
        try:
            if 'pollers' in locals():
                pollers.stop()
        finally:
            entry.stop()
            for inst in list(instances.values()):
                if inst.is_alive():
                    inst.stop_force(events)
            write_jsonl(events, {'kind': 'run_end', 'ts_ns': now_ns(),
                                 'ts_iso': iso(now_ns())})

    summary = analyze_run(run_dir)
    write_json_atomic(run_dir / 'summary.json', {
        'all_gaps_within_limit': summary['all_gaps_within_limit'],
        'over_limit_takeovers': summary['over_limit_takeovers'],
        'invariant_holds': summary['verdict_audit']['invariant_holds'],
        'misplaced_count': summary['verdict_audit']['misplaced_count'],
        'gaps': [{'takeover': f"{g['from_instance']}->{g['to_instance']}",
                  'gap_seconds': g['gap_seconds'], 'within_limit': g['within_limit']}
                 for g in summary['takeover_gaps']]})
    return summary


def main():
    parser = argparse.ArgumentParser(description='岔栓夜间接管/回退演练')
    parser.add_argument('--run-dir', default=None,
                        help='运行目录，缺省在 runs/ 下按时间戳创建')
    args = parser.parse_args()
    if args.run_dir:
        run_dir = Path(args.run_dir)
    else:
        stamp = time.strftime('run-%Y%m%d-%H%M%S')
        run_dir = Path(__file__).resolve().parent.parent / 'runs' / stamp
    run_dir.mkdir(parents=True, exist_ok=True)
    summary = run(run_dir)
    print(json.dumps({
        'run_dir': str(run_dir),
        'all_gaps_within_limit': summary['all_gaps_within_limit'],
        'over_limit_takeovers': summary['over_limit_takeovers'],
        'invariant_holds': summary['verdict_audit']['invariant_holds'],
        'misplaced_count': summary['verdict_audit']['misplaced_count'],
        'takeover_gaps': [f"{g['from_instance']}->{g['to_instance']} "
                          f"{g['gap_seconds']:.3f}s"
                          for g in summary['takeover_gaps']],
    }, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
