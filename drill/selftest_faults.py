"""分析器自检：在真实演练记录的副本上注入两类故障，验证能被抓出。

1. 错放票：把一条成功返回的“接手票允许”改成 allowed=false（应判 invariant 失败）；
2. 超时接管：把某次继任实例的第一批允许应答整体后移 5 秒（应判该次接管超 2 秒）。

只在临时副本上动手，不触碰任何真实运行目录。
"""
import json
import tempfile
from pathlib import Path

from drill.analyze import analyze_run


def _copy_events(src, dst, mutate):
    rows = [json.loads(line) for line in Path(src).read_text(encoding='utf-8').splitlines()
            if line.strip()]
    rows = mutate(rows)
    Path(dst).write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows) + '\n',
                         encoding='utf-8')


def main(source_run):
    source_run = Path(source_run)
    with tempfile.TemporaryDirectory(prefix='spurlatch-selftest-') as tmp:
        # --- 故障 1：错放票 -------------------------------------------------
        mis_dir = Path(tmp) / 'misplaced'
        mis_dir.mkdir()

        def inject_misplaced(rows):
            done = False
            for row in rows:
                if (not done and row.get('kind') == 'permit'
                        and row.get('ticket_kind') == 'deal'
                        and row.get('http_code') == 200 and row.get('allowed') is True):
                    row['allowed'] = False
                    row['verdict_ok'] = False
                    done = True
                    break
            assert done, '未找到可注入的接手票允许应答'
            return rows

        _copy_events(source_run / 'events.jsonl', mis_dir / 'events.jsonl',
                     inject_misplaced)
        mis_summary = analyze_run(mis_dir)
        assert not mis_summary['verdict_audit']['invariant_holds'], '错放票未被识别'
        assert mis_summary['verdict_audit']['misplaced_count'] >= 1, '错放计数为 0'
        print('故障注入1（错放票）被正确识别：',
              'misplaced =', mis_summary['verdict_audit']['misplaced_count'])

        # --- 故障 2：超时接管 -----------------------------------------------
        slow_dir = Path(tmp) / 'slowtakeover'
        slow_dir.mkdir()

        def inject_slow(rows):
            # 选真实继任链上的最后一个实例，把它的全部接手票允许后移 5 秒，
            # 这样“四路第一次继任允许”整体推迟，最后一次接管空窗必然越过 2 秒红线。
            from drill.analyze import compute_gaps
            chain = compute_gaps(rows)
            assert chain, '记录里没有可度量的接管'
            victim = chain[-1]['to_instance']
            shifted = 0
            for row in rows:
                if (row.get('kind') == 'permit' and row.get('identity') == victim
                        and row.get('ticket_kind') == 'deal'
                        and row.get('allowed') is True):
                    row['ts_ns'] += 5_000_000_000
                    row['sent_ns'] += 5_000_000_000
                    shifted += 1
            assert shifted >= 40, f'只后移了 {shifted} 条'
            return rows

        _copy_events(source_run / 'events.jsonl', slow_dir / 'events.jsonl', inject_slow)
        slow_summary = analyze_run(slow_dir)
        over = slow_summary['over_limit_takeovers']
        assert over, '超过 2 秒的接管未被识别'
        assert not slow_summary['all_gaps_within_limit']
        print('故障注入2（超时接管）被正确识别：over_limit =', over)
        for gap in slow_summary['takeover_gaps']:
            if not gap['within_limit']:
                print('  超限空窗 =', gap['gap_seconds'], '秒，',
                      gap['from_instance'], '->', gap['to_instance'])

    print('ANALYZE_SELFTEST_OK')


if __name__ == '__main__':
    import sys
    main(sys.argv[1] if len(sys.argv) > 1 else 'runs/smoke')
