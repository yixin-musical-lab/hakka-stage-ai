"""仓库根目录入口。离线为默认模式；云端评测要求显式样本预算和有效的供应商配置。"""

import argparse
import json
import sys
from collections import defaultdict
from itertools import zip_longest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))

from . import live, offline
from .fixtures import DATASET, create_lab
from .report import summarize_live, summarize_offline, write_report


def sample(cases, limit):
    # 按类别轮流取样；小预算同样包含常规、对抗和工程场景。固定次序便于重复对照。
    groups = defaultdict(list)
    for case in cases:
        groups[case["category"]].append(case)
    return [c for group in zip_longest(*groups.values()) for c in group if c][:limit]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument("--limit", type=int, help="最多运行多少条样本；live 模式必须显式提供")
    parser.add_argument("--report-dir", type=Path, default=ROOT / "evals/reports")
    args = parser.parse_args(argv)
    cases = json.loads(DATASET.read_text(encoding="utf-8"))
    if args.mode == "live" and args.limit is None:
        parser.error("live 需要显式 --limit 以限制计费样本数")
    if args.limit is not None:
        if not 1 <= args.limit <= len(cases):
            parser.error(f"--limit 须在 1 至 {len(cases)} 之间")
        cases = sample(cases, args.limit)
    try:
        settings = live.live_settings() if args.mode == "live" else None
    except ValueError as exc:
        parser.error(str(exc))
    engine, sessions, corpus = create_lab()
    try:
        if settings:
            rows = live.evaluate(cases, sessions, settings)
            metrics = summarize_live(rows)
        else:
            rows = offline.evaluate(cases, sessions)
            metrics = summarize_offline(rows, cases)
        write_report(args.mode, corpus, rows, metrics, args.report_dir)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
