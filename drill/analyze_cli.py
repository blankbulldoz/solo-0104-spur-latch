"""对已有演练运行目录重新生成 analysis.json 与 report.md。"""
import argparse
import json
from pathlib import Path

from drill.analyze import analyze_run


def main():
    parser = argparse.ArgumentParser(description='重新分析一次接管演练记录')
    parser.add_argument('run_dir', help='run_drill 产出的运行目录')
    args = parser.parse_args()
    summary = analyze_run(Path(args.run_dir))
    print(json.dumps({
        'run_dir': args.run_dir,
        'all_gaps_within_limit': summary['all_gaps_within_limit'],
        'over_limit_takeovers': summary['over_limit_takeovers'],
        'invariant_holds': summary['verdict_audit']['invariant_holds'],
        'misplaced_count': summary['verdict_audit']['misplaced_count'],
        'gaps': summary['takeover_gaps'],
    }, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
