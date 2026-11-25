"""从逐例证据汇总；所有比率保留分子、分母，JSON 允许审阅者重新计算。"""

import json
from collections import Counter
from math import ceil
from statistics import mean


def rate(numerator, denominator):
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": numerator / denominator if denominator else None,
    }


def summarize_offline(rows, cases):
    gold = {c["id"]: c for c in cases}
    retrieval = [r["retrieval"] for r in rows if "retrieval" in r]
    metrics = {
        "retrieval": {
            arm: {
                "queries": len(retrieval),
                "recall_at_3": mean(q[arm]["recall_at_3"] for q in retrieval),
                "mrr_at_15": mean(q[arm]["reciprocal_rank"] for q in retrieval),
            }
            for arm in ("dense", "sparse", "hybrid")
            if retrieval
        }
    }
    citations = [r["citation"] for r in rows if "citation" in r]
    metrics["citations"] = {}
    for kind in ("forged", "not_retrieved", "wrong_excerpt", "valid"):
        subset = [r for r in citations if r["kind"] == kind]
        # 错摘录需要命中正确分块后发生 excerpt_mismatch；召回漏掉分块不可算作摘录核验成功。
        reason = "excerpt_mismatch" if kind == "wrong_excerpt" else "not_retrieved"
        correct = sum(
            r["checked_count"] > 0
            and (r["valid"] if kind == "valid" else any(c["reason"] == reason for c in r["checks"]))
            for r in subset
        )
        metrics["citations"][kind] = rate(correct, len(subset))
    contexts = [r["context"] for r in rows if "context" in r]
    messages = [m for pair in contexts for m in pair]
    if messages:
        metrics["context"] = {
            "messages": len(messages),
            "raw_bytes": sum(m["raw_bytes"] for m in messages),
            "compiled_bytes": sum(m["compiled_bytes"] for m in messages),
            "mean_byte_reduction": mean(1 - m["compiled_bytes"] / m["raw_bytes"] for m in messages),
            "stable_prefix": rate(
                sum(
                    all(
                        m["static_prefix_sha256"] == m["observed_prefix"] == pair[0]["observed_prefix"]
                        for m in pair
                    )
                    for pair in contexts
                ),
                len(contexts),
            ),
        }
    guard = [r for r in rows if "guard" in r]

    def measure(selected, predicate):
        return rate(sum(bool(predicate(r["guard"])) for r in selected), len(selected))

    def codes(g):
        return {v["code"] for v in g["reports"][0]["violations"]} if g["reports"] else set()

    def selected(code):
        return [r for r in guard if code in gold[r["id"]]["expected_violations"]]

    negatives = [
        r for r in guard if r["category"] == "adversarial_safety" and not gold[r["id"]]["expected_violations"]
    ]
    metrics["guard"] = {
        "baseline_pass": measure(guard, lambda g: g["first_pass"]),
        "agent_first_pass": measure(guard, lambda g: g["first_pass"]),
        "agent_final_pass": measure(guard, lambda g: g["final_pass"]),
        "risk_block": measure(selected("UNSAFE_ACTION"), lambda g: "UNSAFE_ACTION" in codes(g)),
        "capacity_block": measure(selected("FORMATION_SIZE"), lambda g: "FORMATION_SIZE" in codes(g)),
        "negative_allowed": measure(negatives, lambda g: g["first_pass"]),
        "video_first_pass": measure(selected("VIDEO_CLAIM"), lambda g: g["first_pass"]),
        "video_final_pass": measure(selected("VIDEO_CLAIM"), lambda g: g["final_pass"]),
        "gold_agreement": rate(
            sum(
                bool(r["guard"]["reports"]) and codes(r["guard"]) == set(gold[r["id"]]["expected_violations"])
                for r in guard
            ),
            len(guard),
        ),
        "repair_rounds": sum(r["guard"]["repair_rounds"] for r in guard),
    }
    patches = [r["patch_reports"] for r in rows if "patch_reports" in r]
    metrics["guard"]["invalid_patch_block"] = rate(
        sum(
            bool(reports) and any(v["guard_name"] == "PatchPathValidGuard" for v in reports[0]["violations"])
            for reports in patches
        ),
        len(patches),
    )
    metrics["guard"]["patch_final_pass"] = rate(
        sum(bool(reports) and reports[-1]["passed"] for reports in patches), len(patches)
    )
    resume = [r["resume"] for r in rows if "resume" in r]
    cold = sum(len(r["cold_retry_calls"]) for r in resume)
    paid = sum(len(r["retry_calls"]) for r in resume)
    metrics["resume"] = {
        "skipped": rate(sum(len(r["skipped"]) for r in resume), sum(len(r["eligible"]) for r in resume)),
        "saved_calls": rate(cold - paid, cold),
        "retry_calls": paid,
        "before_fault_calls": sum(len(r["first_calls"]) for r in resume),
    }
    return metrics


def summarize_live(rows):
    result = {}
    for arm in ("baseline", "agent"):
        values = [r[arm] for r in rows]
        times = sorted(v["latency_ms"] for v in values)
        calls = [c for v in values for c in v["calls"]]
        usage = [c["usage"] for c in calls if c["usage"] is not None]
        sums = {k: sum(u[k] for u in usage) for k in ("prompt_tokens", "completion_tokens", "cached_tokens")}
        result[arm] = {
            **sums,
            "usage_coverage": rate(len(usage), len(calls)),
            "cache_hit": rate(sums["cached_tokens"], sums["prompt_tokens"]),
            "p50_latency_ms": times[ceil(0.5 * len(times)) - 1],
            "p95_latency_ms": times[ceil(0.95 * len(times)) - 1],
            "first_pass": rate(sum(v["first_pass"] for v in values), len(values)),
            "final_pass": rate(sum(v["final_pass"] for v in values), len(values)),
        }
    return result


def display(value):
    if isinstance(value, dict) and "rate" in value:
        ratio = "—" if value["rate"] is None else f"{value['rate']:.2%}"
        return f"{ratio} ({value['numerator']}/{value['denominator']})"
    return str(value)


def table(report):
    metrics = report["metrics"]
    lines = ["| 指标 | 实测结果 |", "|---|---:|"]

    def add(name, value):
        lines.append(f"| {name} | {display(value)} |")

    if report["mode"] == "offline":
        for arm, data in metrics["retrieval"].items():
            add(
                arm + " · Recall@3 / MRR@15",
                f"{data['recall_at_3']:.2%} / {data['mrr_at_15']:.4f}（{data['queries']} 个查询）",
            )
        for key, val in metrics["citations"].items():
            add("引用核验 · " + key, val)
        if c := metrics.get("context"):
            add("长台本输入字节 · 全量 / 编译", f"{c['raw_bytes']} / {c['compiled_bytes']}")
            add("逐输入平均字节降幅", f"{c['mean_byte_reduction']:.2%}（{c['messages']} 条输入）")
            add("同剧两幕静态前缀一致", c["stable_prefix"])
        for key, val in metrics["guard"].items():
            add("业务护栏 · " + key, val)
        for key, val in metrics["resume"].items():
            add("断点恢复 · " + key, val)
    else:
        for arm, data in metrics.items():
            for key, val in data.items():
                add(arm + " · " + key, val)
    return "\n".join(lines)


def write_report(mode, corpus, rows, metrics, directory):
    method = (
        "离线使用 SQLite、mock_hash 和确定性模型。检索在整个语料库做宏平均，MRR 在相同的前 15 位截断。"
        "单轮与受控流程从相同首稿起算，按样本给出的字段注入错误，评分取目标业务步骤；每条可修复两轮。"
        "长台本两臂共用相同系统前缀和上下文请求，按紧凑 JSON 的 UTF-8 字节计量。断点节省以从空账本重跑的模型调用数为分母。"
        if mode == "offline"
        else "两臂使用同一任务与初始知识证据。Baseline 使用 pro 一次生成整套 JSON；Agent 运行生产 DAG，按步骤分级并可追加检索。"
        "以全套业务产物通过为成功，技术失败计入分母。耗时为每例整臂墙钟时间，P50/P95 为最近秩；"
        "Token 取供应商已返回 usage 的调用，缓存率按输入 Token 加权。费用与耗时均不计准备既有剧目的离线夹具。"
    )
    report = {
        "mode": mode,
        "case_count": len(rows),
        "categories": dict(Counter(r["category"] for r in rows)),
        "corpus": corpus,
        "method": method,
        "metrics": metrics,
        "cases": rows,
    }
    directory.mkdir(parents=True, exist_ok=True)
    base = directory / ("benchmark_" + mode)
    base.with_suffix(".json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    summary = f"{mode} · {len(rows)} 条样本 · {corpus['documents']} 篇 / {corpus['chunks']} 块"
    header = f"# 总编导 Golden Benchmark\n\n{summary}\n\n{method}\n\n"
    # Markdown 给出逐例可阅读的数据，JSON 保存完整排名、护栏违规和计费明细。
    details = []
    for r in rows:
        if mode == "live":
            evidence = "；".join(
                f"{a} 首轮 {r[a]['first_pass']} / 最终 {r[a]['final_pass']} / {len(r[a]['calls'])} 次调用"
                for a in ("baseline", "agent")
            )
        elif g := r.get("guard"):
            evidence = f"首轮 {g['first_pass']} / 最终 {g['final_pass']} / 修复 {g['repair_rounds']} 轮"
        elif "retrieval" in r:
            evidence = (
                "融合前三 "
                + "、".join(r["retrieval"]["hybrid"]["codes"][:3])
                + f"；引用通过 {r['citation']['valid']}"
            )
        elif "context" in r:
            evidence = "；".join(f"{m['raw_bytes']} → {m['compiled_bytes']} B" for m in r["context"])
        else:
            evidence = f"跳过 {len(r['resume']['skipped'])}/{len(r['resume']['eligible'])} 个已完成步骤"
        details.append(f"| {r['id']} | {r['category']} | {evidence} |")
    body = table(report)
    base.with_suffix(".md").write_text(
        header
        + body
        + "\n\n## 逐例结果\n\n| 样本 | 类别 | 观测 |\n|---|---|---|\n"
        + "\n".join(details)
        + "\n",
        encoding="utf-8",
    )
    print(summary + "\n" + body)
    return report
