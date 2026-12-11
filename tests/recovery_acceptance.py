#!/usr/bin/env python3
"""岔栓 SpurLatch 恢复验收入口（可自动复跑）。

示例：
    python3 tests/recovery_acceptance.py
    python3 tests/recovery_acceptance.py --scenes short
    SPUR_ACCEPT_VOLUME_ROOT=/data/spur-accept python3 tests/recovery_acceptance.py

退出码：0 全部场景通过；1 有断言/计量失约或场景异常；2 环境准备失败。
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.acceptance_support import (  # noqa: E402
    DEFAULT_RSS_LIMIT_MIB, DEFAULT_STARTUP_LIMIT_MS, Checklist,
    choose_volume_base, prepare_work_dir, write_json,
)
from tests.scenarios import SCENES  # noqa: E402

RESULT_MARKER = 'RECOVERY_ACCEPTANCE_RESULT'


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='岔栓 SpurLatch 三现场恢复验收（真实 HTTP 子进程 + 实测时延/RSS）')
    parser.add_argument('--scenes', default='normal,short,disorder',
                        help='逗号分隔的现场子集：normal,short,disorder（默认全部）')
    parser.add_argument('--volume-root', default=None,
                        help='独立 Linux 卷根目录（默认优先 /dev/shm tmpfs；'
                             '也可用 SPUR_ACCEPT_VOLUME_ROOT）')
    parser.add_argument('--work-dir', default=None,
                        help='固定本次运行目录（默认在卷根下建带时间戳的唯一目录）')
    parser.add_argument('--max-startup-ms', type=float, default=DEFAULT_STARTUP_LIMIT_MS,
                        help=f'启动到就绪/拒绝的时延上限，默认 {DEFAULT_STARTUP_LIMIT_MS:g} ms')
    parser.add_argument('--max-rss-mib', type=float, default=DEFAULT_RSS_LIMIT_MIB,
                        help=f'成功恢复进程启动到就绪峰值 RSS 上限，默认 {DEFAULT_RSS_LIMIT_MIB:g} MiB')
    parser.add_argument('--json', action='store_true',
                        help='只输出最终 JSON 报告（过程日志仍写证据文件）')
    return parser.parse_args(argv)


def run() -> int:
    args = parse_args()
    selected = [name.strip() for name in args.scenes.split(',') if name.strip()]
    unknown = [name for name in selected if name not in SCENES]
    if unknown:
        print(f'未知现场: {unknown}；可选: {sorted(SCENES)}', file=sys.stderr)
        return 2

    try:
        volume_base, volume_info = choose_volume_base(args.volume_root)
        work_dir = prepare_work_dir(volume_base, args.work_dir)
    except Exception as exc:  # 环境问题不算验收失败，但必须非零退出
        print(f'验收卷准备失败: {exc}', file=sys.stderr)
        return 2

    limits = {'startup_ms': args.max_startup_ms, 'rss_mib': args.max_rss_mib}
    run_report: dict = {
        'suite': 'spur-latch-recovery-acceptance',
        'python': sys.version.split()[0],
        'python_executable': sys.executable,
        'platform': platform.platform(),
        'cwd': str(REPO_ROOT),
        'volume': volume_info,
        'work_dir': str(work_dir),
        'thresholds': limits,
        'scenes': {},
    }

    if not args.json:
        print('=' * 72)
        print('岔栓 SpurLatch · 恢复验收（4 不可变段 / 128 活动票共同种子）')
        print(f'独立卷: {volume_info["path"]}  '
              f'[{volume_info["fstype"]} on {volume_info["mount_point"]}, '
              f'source={volume_info["source"]}, st_dev={volume_info["st_dev"]}'
              f'{"，与仓库不同设备" if volume_info["separate_from_repo"] else ""}]')
        print(f'运行目录: {work_dir}')
        print(f'阈值: 启动→就绪/确定拒绝 ≤ {args.max_startup_ms:g} ms；'
              f'成功恢复峰值 RSS < {args.max_rss_mib:g} MiB')
        print('=' * 72)

    all_passed = True
    for name in selected:
        title, func = SCENES[name]
        scene_dir = work_dir / 'scenes' / name
        evidence = scene_dir / 'evidence'
        scene_dir.mkdir(parents=True, exist_ok=True)
        evidence.mkdir(parents=True, exist_ok=True)
        chk = Checklist(scene=name)
        verdict = 'pass'
        error_text = None
        started = _now_ms()
        try:
            func(chk, scene_dir, evidence, limits)
            if not chk.passed:
                verdict = 'fail'
                all_passed = False
        except Exception as exc:  # 单个现场异常不影响其余现场复跑
            verdict = 'error'
            all_passed = False
            error_text = f'{type(exc).__name__}: {exc}'
            traceback.print_exc()
        elapsed = _now_ms() - started

        failed_checks = [c for c in chk.checks if not c['ok']]
        scene_report = {
            'title': title,
            'verdict': verdict,
            'elapsed_suite_ms': round(elapsed, 1),
            'checks': chk.checks,
            'failed_checks': failed_checks,
            'measurements': chk.measurements,
            'observations': chk.observations,
            'injections': chk.injections,
            'evidence_dir': str(evidence),
            'error': error_text,
        }
        run_report['scenes'][name] = scene_report
        write_json(work_dir / 'report.json', run_report)  # 每个现场后落盘，中途失败也有报告

        if args.json:
            continue
        _print_scene_line(name, title, verdict, chk, elapsed, error_text, limits)

    passed = sum(1 for s in run_report['scenes'].values() if s['verdict'] == 'pass')
    total = len(run_report['scenes'])
    run_report['summary'] = {'total': total, 'passed': passed,
                              'failed': total - passed, 'overall': 'PASS' if all_passed else 'FAIL'}
    write_json(work_dir / 'report.json', run_report)

    if args.json:
        print(json.dumps(run_report, ensure_ascii=False, indent=2))
    else:
        print('-' * 72)
        for name, scene in run_report['scenes'].items():
            print(f"证据[{name}] {scene['evidence_dir']}")
        print(f'机器可读报告: {work_dir / "report.json"}')
        print(f'{RESULT_MARKER}: {"PASS" if all_passed else "FAIL"} ({passed}/{total} scenes passed)')
        print('=' * 72)

    return 0 if all_passed else 1


def _now_ms() -> float:
    import time
    return time.perf_counter() * 1000.0


def _print_scene_line(name: str, title: str, verdict: str, chk: Checklist,
                      elapsed: float, error: str | None, limits: dict[str, float]) -> None:
    badge = {'pass': 'PASS', 'fail': 'FAIL', 'error': 'ERROR'}[verdict]
    line = f'[{badge}] {name:<9} {title}（套件耗时 {elapsed:.0f} ms，检查 {len(chk.checks)} 项）'
    print(line)
    for label, metrics in chk.measurements.items():
        if metrics.get('ready_ms') is not None:
            rss = metrics.get('peak_rss_mib')
            rss_text = f'{rss:.2f} MiB（限 {limits["rss_mib"]:g}）' if rss is not None else 'RSS 未采集'
            print(f'    · {label}: 就绪 {metrics["ready_ms"]:.1f} ms'
                  f'（限 {limits["startup_ms"]:g}），峰值 RSS {rss_text}')
        if metrics.get('reject_ms') is not None:
            print(f'    · {label}: 确定拒绝 {metrics["reject_ms"]:.1f} ms'
                  f'（限 {limits["startup_ms"]:g}），退出码 {metrics.get("exit_code")}')
    if name == 'short':
        inj = chk.injections.get('short_tail', {})
        rec1 = chk.measurements.get('short_first_recovery')
        rec2 = chk.measurements.get('short_second_recovery')
        print(f'    · 短尾注入 {inj.get("injected_prefix_bytes")} B；'
              f'首次截断报告见检查项；第二次重开 truncated_bytes=0')
    if name == 'disorder':
        print('    · 注入两帧完整 CRC 事务，序号 130→129 失序；期望退出码 2 且含'
              '“日志序号不连续：129，预期 131”')
    for failed in [c for c in chk.checks if not c['ok']][:12]:
        print(f'    ✗ {failed["name"]}: {json.dumps(failed.get("detail"), ensure_ascii=False)[:300]}')
    if error:
        print(f'    ! 场景异常: {error}')


if __name__ == '__main__':
    raise SystemExit(run())
