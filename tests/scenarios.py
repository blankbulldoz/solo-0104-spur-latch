"""三个恢复验收现场的构造、注入与判定。

共同种子（每个现场独立重建，互不共享卷）：
  4 个不可变段，每段 32 行，共 128 张活动票（同一验收域、互不相交的
  64 宽区间，期限远大于卷时钟 0）；随后固定 revision=128 的旧读视图，
  对第 0 张票 [0,64) 做 [16,48) 交接，拿到 revision=129 的确认回执，
  在 SIGKILL 退出被测种子进程前把全部回执与观测落盘。
"""
from __future__ import annotations

import re
import struct
from pathlib import Path
from typing import Any

from tests.acceptance_support import (
    Checklist, MeasuredProcess, append_fsynced, gate_ready_metrics,
    gate_refusal_timing, http_request, newest_wal, snapshot_volume,
    wait_job, write_json,
)
from spurlatch.disk.frame import HEADER, pack
from spurlatch.disk.transaction import make_rows, serialize
from spurlatch.domain.grant import Grant

ARENA = '验收域'
BASE_OWNER = '原票主'
SUCCESSOR_OWNER = '接班方'
THIRD_OWNER = '三接方'
DISORDER_OWNER = '失序方'
UNTIL = 10_000_000

TICKET_COUNT = 128
SEGMENT_COUNT = 4
PER_SEGMENT = 32

OLD_INDEX = 0
HANDOFF_START = 16
HANDOFF_END = 48

# 注入帧里使用的、可被独立查询的标记票（32 位十六进制，符合票据格式）。
HALF_TICKET = 'a' * 32
DISORDER_A = 'd0' * 16
DISORDER_B = 'd1' * 16
TICKET_RE = re.compile(r'[0-9a-f]{32}')


def is_ticket(value: Any) -> bool:
    return isinstance(value, str) and TICKET_RE.fullmatch(value) is not None


# ---------------------------------------------------------------------------
# 观测：旧票 / 接手票能否写，全部来自真实 HTTP /permit
# ---------------------------------------------------------------------------

def permit_observations(port: int, old: dict[str, Any],
                        receipt: dict[str, Any]) -> dict[str, Any]:
    recipient = receipt['recipient']
    residuals = {f"{g['start']}-{g['end']}": g for g in receipt['residuals']}
    low = residuals['0-16']
    high = residuals['48-64']

    def one(ticket: dict[str, Any], start: int | None = None, end: int | None = None
            ) -> dict[str, Any]:
        status, body = http_request(port, 'POST', '/permit', {
            'ticket': ticket['ticket'], 'arena': ticket['arena'],
            'start': ticket['start'] if start is None else start,
            'end': ticket['end'] if end is None else end,
        })
        return {'http_status': status, 'response': body}

    return {
        'old_full_span': one(old),
        'old_subrange_16_48': one(old, HANDOFF_START, HANDOFF_END),
        'recipient_full_16_48': one(recipient),
        'recipient_subspan_20_44': one(recipient, 20, 44),
        'recipient_overreach_16_49': one(recipient, HANDOFF_START, HANDOFF_END + 1),
        'residual_low_0_16': one(low),
        'residual_high_48_64': one(high),
    }


def evaluate_permit_checks(chk: Checklist, obs: dict[str, Any], label: str) -> None:
    old_full = obs['old_full_span']['response']
    old_sub = obs['old_subrange_16_48']['response']
    recv = obs['recipient_full_16_48']['response']
    recv_sub = obs['recipient_subspan_20_44']['response']
    recv_over = obs['recipient_overreach_16_49']['response']
    low = obs['residual_low_0_16']['response']
    high = obs['residual_high_48_64']['response']

    chk.require(f'{label}:old-ticket-denied',
                old_full.get('allowed') is False and old_full.get('reason') == 'unknown_ticket',
                old_full)
    chk.require(f'{label}:old-ticket-subrange-still-denied',
                old_sub.get('allowed') is False and old_sub.get('reason') == 'unknown_ticket',
                old_sub)
    chk.require(f'{label}:recipient-ticket-writable',
                recv.get('allowed') is True and recv.get('reason') is None, recv)
    chk.require(f'{label}:recipient-subspan-writable',
                recv_sub.get('allowed') is True, recv_sub)
    chk.require(f'{label}:recipient-overreach-rejected-outside',
                recv_over.get('allowed') is False and recv_over.get('reason') == 'outside_ticket',
                recv_over)
    chk.require(f'{label}:residual-low-writable', low.get('allowed') is True, low)
    chk.require(f'{label}:residual-high-writable', high.get('allowed') is True, high)
    chk.observations[f'{label}_permits'] = obs


# ---------------------------------------------------------------------------
# 共同种子
# ---------------------------------------------------------------------------

def _shape(i: int) -> dict[str, Any]:
    """第 i 张基线票的确定性区间形状（票号由服务端签发，以回执为准）。"""
    start = i * 64
    return {'arena': ARENA, 'owner': BASE_OWNER,
            'start': start, 'end': start + 64, 'until': UNTIL}


def build_seed(chk: Checklist, scene_dir: Path, evidence: Path,
               max_startup_ms: float, max_rss_mib: float) -> dict[str, Any]:
    volume = scene_dir / 'volume'
    seed = MeasuredProcess('seed', volume, evidence).start()
    try:
        outcome = seed.await_outcome(max_startup_ms)
        chk.require('seed:process-ready', outcome == 'ready', seed.metrics())
        gate_ready_metrics(chk, seed, 'seed_startup', max_startup_ms, max_rss_mib)

        base_tickets: list[dict[str, Any]] = []
        for i in range(TICKET_COUNT):
            shape = _shape(i)
            status, body = http_request(seed.port, 'POST', '/obtain', {
                'arena': shape['arena'], 'owner': shape['owner'],
                'start': shape['start'], 'end': shape['end'], 'until': shape['until'],
            })
            grant = body.get('grant') if isinstance(body, dict) else None
            chk.require(f'seed:obtain-{i:03d}',
                        status == 200 and isinstance(grant, dict)
                        and is_ticket(grant.get('ticket'))
                        and all(grant.get(k) == shape[k] for k in
                                ('arena', 'owner', 'start', 'end', 'until')),
                        {'status': status, 'body': body, 'shape': shape})
            base_tickets.append(grant)
            if (i + 1) % PER_SEGMENT == 0:
                segment_index = (i + 1) // PER_SEGMENT
                status, job_body = http_request(seed.port, 'POST', '/flush', {})
                chk.require(f'seed:flush-{segment_index}-202', status == 202
                             and 'job' in job_body, {'status': status, 'body': job_body})
                result = wait_job(seed.port, job_body['job'])
                chk.require(f'seed:segment-{segment_index}-32-rows',
                           result.get('versions') == PER_SEGMENT, result)

        status, st = http_request(seed.port, 'GET', '/status')
        runs = st.get('runs', [])
        chk.require('seed:four-immutable-segments',
                     status == 200 and len(runs) == SEGMENT_COUNT
                     and all(run.get('versions') == PER_SEGMENT for run in runs),
                     {'status': status, 'status_body': st})
        chk.require('seed:durable-watermark-128', st.get('durable') == TICKET_COUNT, st)

        status, current = http_request(seed.port, 'GET', '/grants')
        current_ids = [g['ticket'] for g in current.get('grants', [])]
        chk.require('seed:128-active-tickets',
                    status == 200 and current.get('revision') == TICKET_COUNT
                    and current_ids == [g['ticket'] for g in base_tickets],
                    {'count': len(current_ids), 'revision': current.get('revision')})

        # 中断前固定旧读视图（revision=128，交接之前）。
        status, pin = http_request(seed.port, 'POST', '/pin', {})
        chk.require('seed:pin-201-revision-128', status == 201 and pin.get('revision') == 128
                    and bool(pin.get('view')), {'status': status, 'pin': pin})
        view = pin['view']

        status, pinned_before = http_request(
            seed.port, 'GET', f'/grants?view={view}')
        pinned_before_ids = [g['ticket'] for g in pinned_before.get('grants', [])]
        chk.require('seed:pinned-view-before-handoff',
                    status == 200 and pinned_before.get('revision') == 128
                    and pinned_before_ids == [g['ticket'] for g in base_tickets],
                    {'count': len(pinned_before_ids)})

        old = base_tickets[OLD_INDEX]
        status, receipt = http_request(seed.port, 'POST', '/transfer', {
            'ticket': old['ticket'], 'owner': SUCCESSOR_OWNER,
            'start': HANDOFF_START, 'end': HANDOFF_END,
        })
        chk.require('seed:handoff-receipt-revision-129', status == 200
                    and receipt.get('revision') == 129
                    and receipt['recipient']['start'] == HANDOFF_START
                    and receipt['recipient']['end'] == HANDOFF_END
                    and receipt['recipient']['owner'] == SUCCESSOR_OWNER
                    and {f"{g['start']}-{g['end']}" for g in receipt['residuals']}
                    == {'0-16', '48-64'},
                    {'status': status, 'receipt': receipt})

        # ★ 中断前复核固定视图：交接不得改变进程内读凭证所见的旧版本。
        status, pinned_after = http_request(
            seed.port, 'GET', f'/grants?view={view}')
        pinned_after_grants = pinned_after.get('grants', [])
        pinned_after_ids = [g['ticket'] for g in pinned_after_grants]
        new_ids = {receipt['recipient']['ticket'],
                   *(g['ticket'] for g in receipt['residuals'])}
        old_in_view = next((g for g in pinned_after_grants
                            if g['ticket'] == old['ticket']), None)
        chk.require('seed:fixed-view-rechecked-before-interruption',
                    status == 200 and pinned_after.get('revision') == 128
                    and pinned_after_ids == [g['ticket'] for g in base_tickets]
                    and old_in_view is not None
                    and old_in_view['start'] == 0 and old_in_view['end'] == 64
                    and old_in_view['owner'] == BASE_OWNER
                    and new_ids.isdisjoint(set(pinned_after_ids)),
                    {'pinned_count': len(pinned_after_ids),
                     'old_in_view': old_in_view, 'new_ids': sorted(new_ids)})
        chk.observations['fixed_view_before_interruption'] = {
            'view': view, 'revision': pinned_after.get('revision'),
            'ticket_ids': pinned_after_ids,
            'old_ticket_span': [old_in_view['start'], old_in_view['end']] if old_in_view else None,
            'new_tickets_absent': sorted(new_ids),
        }

        # 退出前的现行许可观测（旧票已撤、接手票开放）。
        pre_obs = permit_observations(seed.port, old, receipt)
        evaluate_permit_checks(chk, pre_obs, 'pre_crash')

        status, pre_current = http_request(seed.port, 'GET', '/grants')
        status, seed_status = http_request(seed.port, 'GET', '/status')

        wal = newest_wal(volume)
        wal_bytes = wal.read_bytes()
        evidence.joinpath('tip-after-handoff.wal').write_bytes(wal_bytes)
        manifest = snapshot_volume(volume)

        # ★ 确认回执在进程退出前落盘并 fsync。
        receipts = {
            'captured_before_exit': True,
            'seed_metrics': seed.metrics(),
            'arena': ARENA,
            'base_tickets': base_tickets,
            'pin': pin,
            'pinned_view_after_handoff': pinned_after,
            'transfer_receipt': receipt,
            'pre_crash_current_grants': pre_current,
            'pre_crash_permits': pre_obs,
            'seed_status': seed_status,
            'active_wal': wal.name,
            'active_wal_bytes': len(wal_bytes),
            'volume_manifest': manifest,
        }
        write_json(evidence / 'receipts.json', receipts)
        write_json(evidence / 'volume-manifest-seed.json', manifest)
        return {'volume': volume, 'evidence': evidence, 'seed': seed,
                'base_tickets': base_tickets, 'view': view,
                'receipt': receipt, 'pre_current': pre_current,
                'wal': wal, 'wal_bytes': wal_bytes}
    finally:
        # 模拟崩溃：SIGKILL，不做优雅关闭；回执已在上面落盘。
        seed.stop(kill=True)


# ---------------------------------------------------------------------------
# 恢复后的统一判定
# ---------------------------------------------------------------------------

def assert_recovered_state(chk: Checklist, proc: MeasuredProcess, ctx: dict[str, Any],
                          label: str) -> dict[str, Any]:
    port = proc.port
    base = ctx['base_tickets']
    old = base[OLD_INDEX]
    transfer = ctx['receipt']

    status, ready_body = http_request(port, 'GET', '/ready')
    chk.require(f'{label}:ready-endpoint-200', status == 200
                and ready_body.get('ready') is True, {'status': status, 'body': ready_body})

    status, st = http_request(port, 'GET', '/status')
    chk.require(f'{label}:status-200', status == 200, {'status': status, 'body': st})
    chk.require(f'{label}:four-segments-preserved',
                len(st.get('runs', [])) == SEGMENT_COUNT
                and all(run.get('versions') == PER_SEGMENT for run in st['runs']), st)
    chk.require(f'{label}:durable-128-revision-129',
                st.get('durable') == TICKET_COUNT and st.get('revision') == 129
                and st.get('writable') is True, st)

    status, current = http_request(port, 'GET', '/grants')
    grants = current.get('grants', [])
    by_id = {g['ticket']: g for g in grants}
    recipient = transfer['recipient']
    residuals = transfer['residuals']
    expected_ids = ({g['ticket'] for g in base} - {old['ticket']}) \
        | {recipient['ticket'], *(g['ticket'] for g in residuals)}
    chk.require(f'{label}:current-revision-129', current.get('revision') == 129, current)
    chk.require(f'{label}:grant-count-130', len(grants) == len(expected_ids) == 130,
                {'actual': len(grants), 'expected': 130})
    chk.require(f'{label}:ticket-id-set-matches-receipt', set(by_id) == expected_ids,
                {'missing': sorted(expected_ids - set(by_id)),
                 'extra': sorted(set(by_id) - expected_ids)})

    drift = [g['ticket'] for g in base[1:] if by_id.get(g['ticket']) != g]
    chk.require(f'{label}:127-untouched-base-tickets-exact', not drift,
                {'drifted': drift[:5], 'count': len(drift)})
    for new_grant in [recipient, *residuals]:
        chk.require(f'{label}:successor-{new_grant["ticket"][:12]}-exact',
                    by_id.get(new_grant['ticket']) == new_grant,
                    {'expected': new_grant, 'actual': by_id.get(new_grant['ticket'])})
    chk.require(f'{label}:old-ticket-absent-from-current', old['ticket'] not in by_id,
                {'old_ticket': old['ticket']})

    obs = permit_observations(port, old, transfer)
    evaluate_permit_checks(chk, obs, label)

    # 重开后读视图按契约重新固定：新 pin 位于现行 revision 129，应见 130 张。
    status, pin2 = http_request(port, 'POST', '/pin', {})
    chk.require(f'{label}:repin-after-reopen-201', status == 201
                and pin2.get('revision') == 129, {'status': status, 'pin': pin2})
    status, re_pinned = http_request(port, 'GET', f'/grants?view={pin2["view"]}')
    chk.require(f'{label}:repinned-view-shows-130',
                status == 200 and len(re_pinned.get('grants', [])) == 130,
                {'count': len(re_pinned.get('grants', []))})

    chk.observations[f'{label}_post_recovery'] = {
        'status': st, 'current_grants': grants, 'permits': obs,
        'repin': pin2, 'repinned_count': len(re_pinned.get('grants', []))}
    return {'status': st, 'current': current, 'permits': obs}


# ---------------------------------------------------------------------------
# 场景一：正常重开
# ---------------------------------------------------------------------------

def scene_normal(chk: Checklist, scene_dir: Path, evidence: Path,
                 limits: dict[str, float]) -> None:
    ctx = build_seed(chk, scene_dir, evidence,
                     limits['startup_ms'], limits['rss_mib'])
    candidate = MeasuredProcess('recovery-normal', ctx['volume'], evidence).start()
    try:
        outcome = candidate.await_outcome(limits['startup_ms'])
        chk.require('normal:recovery-ready', outcome == 'ready', candidate.metrics())
        gate_ready_metrics(chk, candidate, 'normal_recovery',
                           limits['startup_ms'], limits['rss_mib'])
        st = assert_recovered_state(chk, candidate, ctx, 'normal')
        recovery = st['status'].get('recovery', {})
        chk.require('normal:recovery-report-clean',
                    recovery.get('replayed') == 1 and recovery.get('truncated_bytes') == 0,
                    recovery)
        write_json(evidence / 'normal-result.json',
                   {'measurements': candidate.metrics(), 'recovery': recovery})
    finally:
        candidate.stop(kill=False)


# ---------------------------------------------------------------------------
# 场景二：最新 WAL 短尾
# ---------------------------------------------------------------------------

def craft_short_tail(ctx: dict[str, Any], chk: Checklist, evidence: Path) -> dict[str, Any]:
    wal: Path = ctx['wal']
    pre_bytes: bytes = ctx['wal_bytes']
    marker = Grant(ticket=HALF_TICKET, arena=ARENA, owner=THIRD_OWNER,
                   start=20, end=44, until=UNTIL).encode()
    full_frame = pack(serialize(130, make_rows(130, {f't:{HALF_TICKET}': marker})))
    declared_length = struct.unpack('>I', full_frame[4:8])[0]
    # 完整 12 字节帧头 + 仅 18 字节载荷片段：读取方走“载荷不完整”尾帧分支。
    prefix = full_frame[:HEADER.size + 18]
    append_fsynced(wal, prefix)
    injection = {
        'kind': 'incomplete_tail_frame',
        'wal': wal.name,
        'pre_tail_wal_size': len(pre_bytes),
        'injected_prefix_bytes': len(prefix),
        'frame_header_size': HEADER.size,
        'declared_payload_length': declared_length,
        'intended_revision': 130,
        'half_ticket_marker': HALF_TICKET,
        'note': '前缀是一笔含新票的完整事务帧的截断片段，本身不可反序列化',
    }
    chk.injections['short_tail'] = injection
    write_json(evidence / 'short-injection.json', injection)
    (evidence / 'short-tail-prefix.bin').write_bytes(prefix)
    return injection


def scene_short(chk: Checklist, scene_dir: Path, evidence: Path,
                limits: dict[str, float]) -> None:
    ctx = build_seed(chk, scene_dir, evidence,
                     limits['startup_ms'], limits['rss_mib'])
    injection = craft_short_tail(ctx, chk, evidence)
    wal: Path = ctx['wal']
    pre_bytes = ctx['wal_bytes']
    injected_len = injection['injected_prefix_bytes']

    first = MeasuredProcess('recovery-short-1', ctx['volume'], evidence).start()
    try:
        outcome = first.await_outcome(limits['startup_ms'])
        chk.require('short:first-recovery-ready', outcome == 'ready', first.metrics())
        m1 = gate_ready_metrics(chk, first, 'short_first_recovery',
                                 limits['startup_ms'], limits['rss_mib'])
        result1 = assert_recovered_state(chk, first, ctx, 'short-first')
        recovery1 = result1['status'].get('recovery', {})
        chk.require('short:tail-truncated-exactly-once-bytes',
                     recovery1.get('truncated_bytes') == injected_len
                     and recovery1.get('replayed') == 1,
                     {'recovery': recovery1, 'expected_truncated': injected_len})

        # 磁盘级证据：截断后 WAL 与注入短尾之前的确认交接帧逐字节一致。
        after_bytes = wal.read_bytes()
        chk.require('short:wal-byte-identical-to-confirmed-frame',
                    after_bytes == pre_bytes,
                    {'pre_size': len(pre_bytes), 'post_size': len(after_bytes),
                     'removed': len(pre_bytes) - len(after_bytes)})
        chk.require('short:no-half-marker-in-wal',
                    HALF_TICKET.encode() not in after_bytes)

        # 半张新票不得出现在现行表，也不得获得任何许可。
        st, grants_body = http_request(first.port, 'GET', '/grants')
        ids = {g['ticket'] for g in grants_body.get('grants', [])}
        chk.require('short:half-new-ticket-absent', HALF_TICKET not in ids,
                    {'marker': HALF_TICKET, 'count': len(ids)})
        status, half_permit = http_request(first.port, 'POST', '/permit', {
            'ticket': HALF_TICKET, 'arena': ARENA, 'start': 20, 'end': 44})
        chk.require('short:half-new-ticket-not-writable',
                    status == 200 and half_permit.get('allowed') is False
                    and half_permit.get('reason') == 'unknown_ticket', half_permit)
        write_json(evidence / 'short-first-result.json',
                   {'measurements': m1, 'recovery': recovery1})
    finally:
        first.stop(kill=False)

    # 第二次重开：WAL 已无短尾，不得再次截断，状态保持。
    size_before_second = wal.stat().st_size
    second = MeasuredProcess('recovery-short-2', ctx['volume'], evidence).start()
    try:
        outcome = second.await_outcome(limits['startup_ms'])
        chk.require('short:second-recovery-ready', outcome == 'ready', second.metrics())
        m2 = gate_ready_metrics(chk, second, 'short_second_recovery',
                                limits['startup_ms'], limits['rss_mib'])
        result2 = assert_recovered_state(chk, second, ctx, 'short-second')
        recovery2 = result2['status'].get('recovery', {})
        chk.require('short:second-reopen-does-not-retruncate',
                    recovery2.get('truncated_bytes') == 0
                    and recovery2.get('replayed') == 1, recovery2)
        size_after_second = wal.stat().st_size
        chk.require('short:wal-size-stable-across-second-reopen',
                    size_after_second == size_before_second == len(pre_bytes),
                    {'before': size_before_second, 'after': size_after_second,
                     'expected': len(pre_bytes)})
        write_json(evidence / 'short-second-result.json',
                   {'measurements': m2, 'recovery': recovery2,
                    'wal_size_before': size_before_second,
                    'wal_size_after': size_after_second})
    finally:
        second.stop(kill=False)


# ---------------------------------------------------------------------------
# 场景三：最新 WAL 中完整但失序的事务
# ---------------------------------------------------------------------------

def craft_disorder(ctx: dict[str, Any], chk: Checklist, evidence: Path) -> dict[str, Any]:
    wal: Path = ctx['wal']
    grant_a = Grant(ticket=DISORDER_A, arena=ARENA, owner=DISORDER_OWNER,
                    start=100_000, end=100_064, until=UNTIL).encode()
    grant_b = Grant(ticket=DISORDER_B, arena=ARENA, owner=DISORDER_OWNER,
                    start=200_000, end=200_064, until=UNTIL).encode()
    # 两个帧都完整（合法帧头、长度、CRC、可反序列化），但序号 130 之后
    # 接回 129，构成提交失序；加载器必须在第二帧拒绝启动。
    frame_130 = pack(serialize(130, make_rows(130, {f't:{DISORDER_A}': grant_a})))
    frame_129 = pack(serialize(129, make_rows(129, {f't:{DISORDER_B}': grant_b})))
    before = wal.read_bytes()
    append_fsynced(wal, frame_130 + frame_129)
    injection = {
        'kind': 'complete_but_out_of_order_transactions',
        'wal': wal.name,
        'pre_injection_size': len(before),
        'frames_appended': [
            {'revision': 130, 'bytes': len(frame_130), 'marker_ticket': DISORDER_A,
             'crc_valid': True, 'complete': True},
            {'revision': 129, 'bytes': len(frame_129), 'marker_ticket': DISORDER_B,
             'crc_valid': True, 'complete': True},
        ],
        'expected_refusal_substring': '日志序号不连续：129，预期 131',
    }
    chk.injections['disorder'] = injection
    write_json(evidence / 'disorder-injection.json', injection)
    return injection


def scene_disorder(chk: Checklist, scene_dir: Path, evidence: Path,
                   limits: dict[str, float]) -> None:
    ctx = build_seed(chk, scene_dir, evidence,
                     limits['startup_ms'], limits['rss_mib'])
    injection = craft_disorder(ctx, chk, evidence)
    wal: Path = ctx['wal']
    wal_hash_before = __import__('hashlib').sha256(wal.read_bytes()).hexdigest()

    candidate = MeasuredProcess('recovery-disorder-reject', ctx['volume'], evidence).start()
    try:
        outcome = candidate.await_outcome(limits['startup_ms'])
        chk.require('disorder:candidate-determined-refusal', outcome == 'refused',
                     candidate.metrics())
        gate_refusal_timing(chk, candidate, 'disorder_refusal',
                            limits['startup_ms'])
        stderr = candidate.stderr_text()
        chk.require('disorder:refusal-reason-order-violation',
                    '无法打开卷' in stderr and '日志序号不连续：129，预期 131' in stderr,
                    {'stderr_tail': stderr[-1200:],
                     'expected': injection['expected_refusal_substring']})
        chk.require('disorder:http-never-opened', candidate.port is None
                    and candidate.ready_ms is None, candidate.metrics())

        wal_hash_after = __import__('hashlib').sha256(wal.read_bytes()).hexdigest()
        chk.require('disorder:failed-startup-did-not-mutate-wal',
                    wal_hash_after == wal_hash_before,
                    {'before_sha256': wal_hash_before, 'after_sha256': wal_hash_after})
        manifest_after = snapshot_volume(ctx['volume'])
        write_json(evidence / 'disorder-result.json', {
            'measurements': candidate.metrics(),
            'stderr': stderr,
            'wal_sha256_before': wal_hash_before,
            'wal_sha256_after': wal_hash_after,
            'manifest_after': manifest_after,
        })
    finally:
        candidate.stop(kill=True)


SCENES = {
    'normal': ('正常重开', scene_normal),
    'short': ('最新 WAL 短尾', scene_short),
    'disorder': ('完整但失序事务拒绝就绪', scene_disorder),
}
