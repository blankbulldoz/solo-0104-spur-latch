"""把演练记录折算成值班员能用的两份判断：

1. 票有没有被错放——每个成功返回（HTTP 200）的许可判定都必须满足
   “接手票允许、原票拒绝”；任何 200 判定与期望相反都计入 misplaced；
   503/超时不算错放，单列在中断统计里。
2. 哪次接管超过 2 秒——对每次身份切变（旧实例 → 继任实例），取四路中最后一次
   收到旧实例“允许接手票”应答的时间，到四路中第一次收到继任实例“允许同一张
   接手票”应答的时间，间隔与 2 秒红线比较。

所有时间都来自记录里同一面墙钟的 ``ts_ns``。输出 machine.json（机读）与
report.md（人读中文）。
"""
import json
from collections import defaultdict
from pathlib import Path

from drill.common import GAP_LIMIT_S, iso
from drill.poller import DEAL_TICKET, ORIGINAL_TICKET


def load_jsonl(path):
    rows = []
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _success_allowed(records):
    """只取成功返回（200）的接手票允许应答，按实例身份分组给时间戳。"""
    by_identity = defaultdict(list)
    for rec in records:
        if (rec.get('kind') == 'permit' and rec.get('http_code') == 200
                and rec.get('ticket_kind') == DEAL_TICKET and rec.get('allowed') is True):
            by_identity[rec.get('identity')].append(rec['ts_ns'])
    for stamps in by_identity.values():
        stamps.sort()
    return by_identity


def compute_gaps(records):
    """对每次旧→继任身份切变计算四路空窗。

    实例身份不能按名字字典序排（例如 new-1 在字典序上先于 old-1，但实际继任链
    是 old-1→new-1→old-2→new-2）。这里按每个身份“第一次成功应答”的墙钟时间
    确定真实先后顺序。
    """
    allowed = _success_allowed(records)
    first_seen = {}
    for rec in records:
        if rec.get('kind') == 'permit' and rec.get('http_code') == 200:
            identity = rec.get('identity')
            if identity and identity not in first_seen:
                first_seen[identity] = rec['ts_ns']
    identities = sorted(set(allowed) | set(first_seen),
                        key=lambda name: first_seen.get(name, allowed.get(name, [10**30])[0]))
    # 只保留真正发出过接手票允许应答的身份，空窗才有定义。
    identities = [name for name in identities if name in allowed]
    gaps = []
    for old, new in zip(identities, identities[1:]):
        last_old = max(allowed[old])           # 四路中最后一次旧实例允许
        first_new = min(allowed[new])          # 四路中第一次继任实例允许同一张票
        gap_s = (first_new - last_old) / 1e9
        # 空窗内的中断证据：503/超时/失败，以及涉及的客户端数。
        interruptions = [r for r in records
                         if r.get('kind') == 'permit'
                         and last_old <= r.get('ts_ns', 0) <= first_new
                         and (r.get('http_code') != 200 or r.get('error'))]
        clients = sorted({r.get('client') for r in interruptions})
        gaps.append({
            'from_instance': old, 'to_instance': new,
            'last_allow_old_ns': last_old, 'last_allow_old_iso': iso(last_old),
            'first_allow_new_ns': first_new, 'first_allow_new_iso': iso(first_new),
            'gap_seconds': round(gap_s, 6),
            'limit_seconds': GAP_LIMIT_S,
            'within_limit': gap_s <= GAP_LIMIT_S,
            'interruption_count': len(interruptions),
            'interruption_clients': clients,
            'interruption_sample': [
                {'client': r.get('client'), 'ts_iso': r.get('ts_iso'),
                 'http_code': r.get('http_code'), 'error': r.get('error'),
                 'identity': r.get('identity')}
                for r in interruptions[:8]],
        })
    return gaps


def audit_verdicts(records):
    permits = [r for r in records if r.get('kind') == 'permit']
    total = len(permits)
    success = [r for r in permits if r.get('http_code') == 200]
    misplaced = [r for r in success if r.get('verdict_ok') is False]
    errors = [r for r in permits if r.get('http_code') != 200 or r.get('error')]
    by_phase = defaultdict(lambda: defaultdict(int))
    by_identity = defaultdict(lambda: defaultdict(int))
    for rec in permits:
        phase = rec.get('phase', '?')
        identity = rec.get('identity') or f"none/{rec.get('http_code')}"
        by_phase[phase]['total'] += 1
        by_identity[identity]['total'] += 1
        if rec.get('verdict_ok') is False:
            by_phase[phase]['misplaced'] += 1
            by_identity[identity]['misplaced'] += 1
        if rec.get('http_code') == 200 and rec.get('verdict_ok') is True:
            by_phase[phase]['ok'] += 1
            by_identity[identity]['ok'] += 1
        if rec.get('http_code') != 200 or rec.get('error'):
            by_phase[phase]['interrupted'] += 1
            by_identity[identity]['interrupted'] += 1
    # 不变量分项：接手票允许 / 原票拒绝。
    deal_ok = sum(1 for r in success if r.get('ticket_kind') == DEAL_TICKET
                  and r.get('allowed') is True)
    deal_bad = sum(1 for r in success if r.get('ticket_kind') == DEAL_TICKET
                   and r.get('allowed') is False)
    orig_ok = sum(1 for r in success if r.get('ticket_kind') == ORIGINAL_TICKET
                  and r.get('allowed') is False)
    orig_bad = sum(1 for r in success if r.get('ticket_kind') == ORIGINAL_TICKET
                   and r.get('allowed') is True)
    return {
        'permit_total': total,
        'permit_success_200': len(success),
        'permit_interrupted': len(errors),
        'misplaced_count': len(misplaced),
        'misplaced_records': misplaced[:50],
        'deal_ticket_allowed_ok': deal_ok, 'deal_ticket_wrongly_denied': deal_bad,
        'original_ticket_denied_ok': orig_ok, 'original_ticket_wrongly_allowed': orig_bad,
        'invariant_holds': len(misplaced) == 0,
        'by_phase': {k: dict(v) for k, v in by_phase.items()},
        'by_identity': {k: dict(v) for k, v in by_identity.items()},
        'error_breakdown': _error_breakdown(errors),
    }


def _error_breakdown(errors):
    out = defaultdict(int)
    for rec in errors:
        if rec.get('error'):
            out[f"error:{rec['error'].split(':', 1)[0]}"] += 1
        else:
            out[f"http:{rec.get('http_code')}"] += 1
    return dict(out)


def analyze_run(run_dir):
    run_dir = Path(run_dir)
    records = load_jsonl(run_dir / 'events.jsonl')
    gaps = compute_gaps(records)
    audit = audit_verdicts(records)
    events_index = defaultdict(list)
    for rec in records:
        events_index[rec.get('kind')].append(rec)
    summary = {
        'run_dir': str(run_dir),
        'gap_limit_seconds': GAP_LIMIT_S,
        'takeover_gaps': gaps,
        'all_gaps_within_limit': all(g['within_limit'] for g in gaps),
        'over_limit_takeovers': [f"{g['from_instance']}->{g['to_instance']}"
                                 for g in gaps if not g['within_limit']],
        'verdict_audit': audit,
        'key_events': {kind: events_index[kind] for kind in
                       ['volume_seeded', 'deal_confirmed', 'contender_exit',
                        'gateway_refuse', 'short_tail_left'] if kind in events_index},
    }
    (run_dir / 'analysis.json').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    (run_dir / 'report.md').write_text(render_markdown(summary), encoding='utf-8')
    return summary


def render_markdown(summary):
    lines = ['# 夜间接管/回退演练值班报告', '']
    audit = summary['verdict_audit']
    lines.append('## 1. 票有没有被错放')
    lines.append('')
    lines.append(f"- 不变量“接手票允许、原票拒绝”总体成立：**{'是' if audit['invariant_holds'] else '否'}**")
    lines.append(f"- 成功返回(200)许可判定 {audit['permit_success_200']} 条，错放 {audit['misplaced_count']} 条；"
                 f"中断(503/超时/连接失败) {audit['permit_interrupted']} 条（中断不算错放）")
    lines.append(f"- 接手票：正确允许 {audit['deal_ticket_allowed_ok']} 次，被错误拒绝 {audit['deal_ticket_wrongly_denied']} 次")
    lines.append(f"- 原票：正确拒绝 {audit['original_ticket_denied_ok']} 次，被错误允许 {audit['original_ticket_wrongly_allowed']} 次")
    lines.append('- 中断类型分布：' + json.dumps(audit['error_breakdown'], ensure_ascii=False))
    lines.append('')
    lines.append('| 阶段 | 总应答 | 正确 | 错放 | 中断 |')
    lines.append('|---|---|---|---|---|')
    for phase, stat in sorted(audit['by_phase'].items()):
        lines.append(f"| {phase} | {stat.get('total', 0)} | {stat.get('ok', 0)} | "
                     f"{stat.get('misplaced', 0)} | {stat.get('interrupted', 0)} |")
    lines.append('')
    lines.append('| 应答实例身份 | 总应答 | 正确 | 错放 | 中断 |')
    lines.append('|---|---|---|---|---|')
    for identity, stat in sorted(audit['by_identity'].items()):
        lines.append(f"| {identity} | {stat.get('total', 0)} | {stat.get('ok', 0)} | "
                     f"{stat.get('misplaced', 0)} | {stat.get('interrupted', 0)} |")
    lines.append('')
    lines.append('## 2. 哪次接管超过 2 秒')
    lines.append('')
    if not summary['takeover_gaps']:
        lines.append('- 未从记录中识别到实例身份切变。')
    for gap in summary['takeover_gaps']:
        mark = '✅ 未超 2 秒' if gap['within_limit'] else '❌ 超过 2 秒'
        lines.append(f"- **{gap['from_instance']} → {gap['to_instance']}**：空窗 "
                     f"{gap['gap_seconds']:.3f} 秒（红线 {gap['limit_seconds']} 秒）{mark}")
        lines.append(f"  - 四路最后一次旧实例允许接手票：{gap['last_allow_old_iso']}")
        lines.append(f"  - 四路第一次继任实例允许同票：{gap['first_allow_new_iso']}")
        lines.append(f"  - 空窗内中断证据 {gap['interruption_count']} 条，涉及客户端 {gap['interruption_clients']}")
    lines.append('')
    lines.append(f"全部接管是否都在 2 秒内：**{'是' if summary['all_gaps_within_limit'] else '否'}**")
    if summary['over_limit_takeovers']:
        lines.append('超限接管：' + ', '.join(summary['over_limit_takeovers']))
    lines.append('')
    lines.append('## 3. 卷忙竞争与入口闸门')
    lines.append('')
    for rec in summary['key_events'].get('contender_exit', []):
        lines.append(f"- 竞争实例退出码 {rec['exit_code']}（2=卷忙），日志尾：`{rec.get('log_tail', '').strip()[:120]}`")
    refuses = summary['key_events'].get('gateway_refuse', [])
    lines.append(f"- 入口在后端未就绪时拒绝转发的记录 {len(refuses)} 条（503 backend_not_ready/no_published_instance）")
    lines.append('')
    lines.append('## 4. 短尾恢复')
    lines.append('')
    for rec in summary['key_events'].get('short_tail_left', []):
        lines.append(f"- {rec.get('context')}：在 {Path(rec['wal']).name} 追加 {rec['appended_bytes']} 字节短尾，"
                     f"{rec['size_before']} → {rec['size_after']} 字节；继任实例重开时应截断并在 recovery 报告体现。")
    lines.append('')
    return '\n'.join(lines)
