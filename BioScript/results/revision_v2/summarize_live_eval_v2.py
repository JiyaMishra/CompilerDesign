"""
Summarize BioScript Evaluation v2 JSONL logs into live_eval_summary.md and .json.

Pure Python (uses math.comb for exact two-sided McNemar's test; no scipy/statsmodels).
"""

import argparse
import glob
import json
import math
import os
import statistics
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BIOSCRIPT_DIR = os.path.abspath(os.path.join(SCRIPT_DIR, "..", ".."))


def percentile(values: List[float], p: float) -> Optional[float]:
    """Compute linear-interpolated percentile p in [0, 100] without external deps."""
    if not values:
        return None
    xs = sorted(values)
    if len(xs) == 1:
        return float(xs[0])
    pos = (p / 100.0) * (len(xs) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(xs[lo])
    frac = pos - lo
    return float(xs[lo] * (1.0 - frac) + xs[hi] * frac)


def latency_stats(values: List[float]) -> Dict[str, Optional[float]]:
    if not values:
        return {"mean": None, "median": None, "p95": None}
    return {
        "mean": round(statistics.mean(values), 3),
        "median": round(statistics.median(values), 3),
        "p95": round(percentile(values, 95.0) or 0.0, 3),
    }


def mcnemar_exact_two_sided(b: int, c: int) -> float:
    """
    Exact two-sided McNemar's test p-value using math.comb under Binomial(b+c, 0.5).
    b = diagnostics passed & control failed
    c = diagnostics failed & control passed
    """
    n = b + c
    if n == 0:
        return 1.0
    m = min(b, c)
    # Use float division by (1 << n) via math.ldexp for numerical stability for any n
    numer = sum(math.comb(n, i) for i in range(0, m + 1))
    # For very large n where numer or 2**n could overflow float, convert in log space if needed
    if n <= 1000:
        tail = math.ldexp(float(numer), -n)
    else:
        log2_tail = math.log2(numer) - n
        tail = 2.0 ** log2_tail
    return min(1.0, 2.0 * tail)


def load_prompts_meta(prompts_path: str) -> Dict[str, Any]:
    if not os.path.exists(prompts_path):
        return {"total_prompts": 0, "distinct_requests": 0, "by_category": {}}
    with open(prompts_path, "r", encoding="utf-8") as f:
        prompts = json.load(f)
    by_cat: Dict[str, Dict[str, Any]] = {}
    all_reqs = set()
    for p in prompts:
        cat = p["fault_category"]
        all_reqs.add(p["request"])
        entry = by_cat.setdefault(cat, {"prompt_ids": [], "distinct_requests": set(), "expected_compilable": set()})
        entry["prompt_ids"].append(p["prompt_id"])
        entry["distinct_requests"].add(p["request"])
        entry["expected_compilable"].add(bool(p.get("expected_compilable", True)))

    cat_summary = {}
    for cat, info in by_cat.items():
        cat_summary[cat] = {
            "prompt_count": len(info["prompt_ids"]),
            "distinct_text_count": len(info["distinct_requests"]),
            "prompt_ids": sorted(info["prompt_ids"]),
            "expected_compilable": sorted(list(info["expected_compilable"])),
        }
    return {
        "total_prompts": len(prompts),
        "distinct_requests": len(all_reqs),
        "by_category": cat_summary,
    }


def load_attempts(in_dir: str) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for path in sorted(glob.glob(os.path.join(in_dir, "attempts_*.jsonl"))):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                records.append(json.loads(line))
    return records


def summarize_group(
    records: List[Dict[str, Any]],
    prompts_meta: Dict[str, Any],
) -> Tuple[Dict[str, Any], Dict[Tuple[int, int], Dict[str, Any]]]:
    """Summarize all runs for one (provider, model_requested, mode) group."""
    runs: Dict[Tuple[int, int], List[Dict[str, Any]]] = defaultdict(list)
    for rec in records:
        runs[(int(rec["prompt_id"]), int(rec["repetition"]))].append(rec)

    run_outcomes: Dict[Tuple[int, int], Dict[str, Any]] = {}
    s_counts = {0: 0, 1: 0, 2: 0, 3: 0}
    attempt_buckets = {1: 0, 2: 0, 3: 0, 4: 0}
    final_failures = 0
    repairs_per_run: List[int] = []
    repairs_among_repaired: List[int] = []
    initially_rejected = 0
    rejected_then_repaired = 0

    accepted_records: List[Dict[str, Any]] = []
    api_latencies: List[float] = []
    compile_times: List[float] = []
    model_versions = set()

    cat_runs: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for key, recs in sorted(runs.items()):
        recs.sort(key=lambda r: int(r["attempt_index"]))
        for r in recs:
            if r.get("api_latency_ms") is not None:
                api_latencies.append(float(r["api_latency_ms"]))
            if r.get("compile_time_ms") is not None:
                compile_times.append(float(r["compile_time_ms"]))
            if r.get("model_version_returned"):
                model_versions.add(str(r["model_version_returned"]))

        k0_accepted = bool(recs[0]["compiler_accepted"])
        if not k0_accepted:
            initially_rejected += 1

        accepted_rec = next((r for r in recs if r.get("compiler_accepted")), None)
        accepted = accepted_rec is not None
        max_k = int(recs[-1]["attempt_index"])
        repairs_per_run.append(max_k)

        if accepted:
            acc_k = int(accepted_rec["attempt_index"])
            acc_num = int(accepted_rec["attempt_number"])
            for threshold in (0, 1, 2, 3):
                if acc_k <= threshold:
                    s_counts[threshold] += 1
            if acc_num in attempt_buckets:
                attempt_buckets[acc_num] += 1
            if not k0_accepted:
                rejected_then_repaired += 1
                repairs_among_repaired.append(acc_k)
            accepted_records.append(accepted_rec)
        else:
            final_failures += 1

        outcome = {
            "prompt_id": key[0],
            "repetition": key[1],
            "fault_category": recs[0]["fault_category"],
            "expected_compilable": bool(recs[0].get("expected_compilable", True)),
            "accepted": accepted,
            "k0_accepted": k0_accepted,
            "accepted_attempt_index": int(accepted_rec["attempt_index"]) if accepted_rec else None,
            "repairs_used": max_k,
        }
        run_outcomes[key] = outcome
        cat_runs[outcome["fault_category"]].append(outcome)

    n_runs = len(runs)
    n_acc = len(accepted_records)

    py_pass = sum(1 for r in accepted_records if r.get("py_exec_success") is True)
    proto_pass = sum(1 for r in accepted_records if r.get("protocol_valid") is True)
    json_proto_pass = sum(1 for r in accepted_records if r.get("json_protocol_valid") is True)
    sim_ran = [r for r in accepted_records if r.get("sim_skipped") is False]
    sim_pass = sum(1 for r in sim_ran if r.get("sim_accepted") is True)
    sim_skipped_cnt = sum(1 for r in accepted_records if r.get("sim_skipped") is not False)

    def pct(num: int, den: int) -> float:
        return round((100.0 * num / den), 2) if den > 0 else 0.0

    per_category: Dict[str, Any] = {}
    ordered_cats = list(prompts_meta.get("by_category", {}).keys())
    for cat in cat_runs:
        if cat not in ordered_cats:
            ordered_cats.append(cat)

    for cat in ordered_cats:
        outcomes = cat_runs.get(cat, [])
        c_runs = len(outcomes)
        c_s0 = sum(1 for o in outcomes if o["k0_accepted"])
        c_s3 = sum(1 for o in outcomes if o["accepted"])
        c_fail = c_runs - c_s3
        meta_cat = prompts_meta.get("by_category", {}).get(cat, {})
        per_category[cat] = {
            "prompt_count": meta_cat.get("prompt_count", len({o["prompt_id"] for o in outcomes})),
            "distinct_text_count": meta_cat.get("distinct_text_count", len({o["prompt_id"] for o in outcomes})),
            "expected_compilable": meta_cat.get("expected_compilable", []),
            "total_runs": c_runs,
            "S0_count": c_s0,
            "S0_pct": pct(c_s0, c_runs),
            "S3_count": c_s3,
            "S3_pct": pct(c_s3, c_runs),
            "final_failures": c_fail,
        }

    summary = {
        "total_runs": n_runs,
        "total_candidate_validations": len(records),
        "model_versions_returned": sorted(model_versions),
        "S0_count": s_counts[0],
        "S0_pct": pct(s_counts[0], n_runs),
        "S1_count": s_counts[1],
        "S1_pct": pct(s_counts[1], n_runs),
        "S2_count": s_counts[2],
        "S2_pct": pct(s_counts[2], n_runs),
        "S3_count": s_counts[3],
        "S3_pct": pct(s_counts[3], n_runs),
        "final_compiler_failures": final_failures,
        "final_compiler_failure_pct": pct(final_failures, n_runs),
        "mean_repairs_per_run": round(statistics.mean(repairs_per_run), 3) if repairs_per_run else 0.0,
        "mean_repairs_among_repaired": round(statistics.mean(repairs_among_repaired), 3) if repairs_among_repaired else 0.0,
        "first_accepted_attempt_1": attempt_buckets[1],
        "first_accepted_attempt_2": attempt_buckets[2],
        "first_accepted_attempt_3": attempt_buckets[3],
        "first_accepted_attempt_4": attempt_buckets[4],
        "initially_rejected": initially_rejected,
        "rejected_then_repaired": rejected_then_repaired,
        "rejected_then_repaired_pct_of_rejected": pct(rejected_then_repaired, initially_rejected),
        "rejected_then_repaired_pct_of_total": pct(rejected_then_repaired, n_runs),
        "accepted_programs": n_acc,
        "py_exec_pass_count": py_pass,
        "py_exec_pass_pct": pct(py_pass, n_acc),
        "protocol_valid_count": proto_pass,
        "protocol_valid_pct": pct(proto_pass, n_acc),
        "json_protocol_valid_count": json_proto_pass,
        "json_protocol_valid_pct": pct(json_proto_pass, n_acc),
        "sim_ran_count": len(sim_ran),
        "sim_pass_count": sim_pass,
        "sim_skipped_count": sim_skipped_cnt,
        "api_latency_ms": latency_stats(api_latencies),
        "compile_time_ms": latency_stats(compile_times),
        "per_category": per_category,
    }
    return summary, run_outcomes


def compute_paired_comparison(
    diag_outcomes: Dict[Tuple[int, int], Dict[str, Any]],
    ctrl_outcomes: Dict[Tuple[int, int], Dict[str, Any]],
    compilable_only: bool = False,
) -> Dict[str, Any]:
    shared_keys = sorted(set(diag_outcomes.keys()) & set(ctrl_outcomes.keys()))
    if compilable_only:
        shared_keys = [k for k in shared_keys if diag_outcomes[k]["expected_compilable"]]

    both_passed = 0
    diag_only = 0
    ctrl_only = 0
    both_failed = 0

    for k in shared_keys:
        d_ok = diag_outcomes[k]["accepted"]
        c_ok = ctrl_outcomes[k]["accepted"]
        if d_ok and c_ok:
            both_passed += 1
        elif d_ok and not c_ok:
            diag_only += 1
        elif not d_ok and c_ok:
            ctrl_only += 1
        else:
            both_failed += 1

    p_val = mcnemar_exact_two_sided(diag_only, ctrl_only)
    return {
        "n_pairs": len(shared_keys),
        "both_passed": both_passed,
        "diagnostics_only": diag_only,
        "control_only": ctrl_only,
        "both_failed": both_failed,
        "mcnemar_exact_two_sided_p": p_val,
    }


def render_markdown(report: Dict[str, Any]) -> str:
    lines: List[str] = []
    pm = report["prompts_meta"]
    lines.append("# BioScript Evaluation v2 Summary\n")
    lines.append(
        f"Benchmark Prompts: **{pm['total_prompts']}** total / **{pm['distinct_requests']}** distinct request texts.\n"
    )

    lines.append("## 1. Overall Results by (Provider, Model, Mode)\n")
    lines.append(
        "| Provider | Model | Mode | Runs | Validations | S(0) | S(1) | S(2) | S(3) | Failures | Mean Repairs/Run | Rejected->Repaired | Py Exec Pass | JSON Proto Valid | Full Proto+OT2 Valid |"
    )
    lines.append(
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
    )
    for combo_key, s in report["combinations"].items():
        prov, model, mode = combo_key.split("|", 2)
        lines.append(
            f"| {prov} | `{model}` | `{mode}` | {s['total_runs']} | {s['total_candidate_validations']} | "
            f"{s['S0_pct']:.2f}% ({s['S0_count']}) | {s['S1_pct']:.2f}% ({s['S1_count']}) | "
            f"{s['S2_pct']:.2f}% ({s['S2_count']}) | {s['S3_pct']:.2f}% ({s['S3_count']}) | "
            f"{s['final_compiler_failures']} ({s['final_compiler_failure_pct']:.2f}%) | "
            f"{s['mean_repairs_per_run']:.3f} | "
            f"{s['rejected_then_repaired']}/{s['initially_rejected']} ({s['rejected_then_repaired_pct_of_rejected']:.2f}%) | "
            f"{s['py_exec_pass_count']}/{s['accepted_programs']} ({s['py_exec_pass_pct']:.2f}%) | "
            f"{s['json_protocol_valid_count']}/{s['accepted_programs']} ({s['json_protocol_valid_pct']:.2f}%) | "
            f"{s['protocol_valid_count']}/{s['accepted_programs']} ({s['protocol_valid_pct']:.2f}%) |"
        )
    lines.append("")

    lines.append("## 2. First Accepted Attempt & Latency Breakdown\n")
    lines.append(
        "| Provider | Model | Mode | Attempt 1 | Attempt 2 | Attempt 3 | Attempt 4 | API Latency Mean / Med / p95 (ms) | Compile Time Mean / Med / p95 (ms) | OT-2 Sim |"
    )
    lines.append("|---|---|---|---:|---:|---:|---:|---|---|---|")
    for combo_key, s in report["combinations"].items():
        prov, model, mode = combo_key.split("|", 2)
        al = s["api_latency_ms"]
        ct = s["compile_time_ms"]
        sim_str = f"{s['sim_pass_count']}/{s['sim_ran_count']}" if s["sim_ran_count"] > 0 else f"skipped ({s['sim_skipped_count']})"
        lines.append(
            f"| {prov} | `{model}` | `{mode}` | "
            f"{s['first_accepted_attempt_1']} | {s['first_accepted_attempt_2']} | "
            f"{s['first_accepted_attempt_3']} | {s['first_accepted_attempt_4']} | "
            f"{al['mean']} / {al['median']} / {al['p95']} | "
            f"{ct['mean']} / {ct['median']} / {ct['p95']} | {sim_str} |"
        )
    lines.append("")

    lines.append("## 3. Fault-Category Breakdown (60/60 Distinct Texts)\n")
    for combo_key, s in report["combinations"].items():
        prov, model, mode = combo_key.split("|", 2)
        lines.append(f"### `{prov}` / `{model}` / `{mode}`\n")
        lines.append("| Fault Category | Prompts | Distinct Texts | Expected Compilable | Runs | S(0) | S(3) | Failures |")
        lines.append("|---|---:|---:|---|---:|---:|---:|---:|")
        sum_prompts = 0
        sum_distinct = 0
        for cat, c in s["per_category"].items():
            sum_prompts += c["prompt_count"]
            sum_distinct += c["distinct_text_count"]
            exp_str = ", ".join(str(x) for x in c["expected_compilable"])
            lines.append(
                f"| `{cat}` | {c['prompt_count']} | {c['distinct_text_count']} | {exp_str} | "
                f"{c['total_runs']} | {c['S0_pct']:.2f}% ({c['S0_count']}) | "
                f"{c['S3_pct']:.2f}% ({c['S3_count']}) | {c['final_failures']} |"
            )
        lines.append(f"| **Total** | **{sum_prompts}** | **{sum_distinct}** | — | **{s['total_runs']}** | **{s['S0_pct']:.2f}%** | **{s['S3_pct']:.2f}%** | **{s['final_compiler_failures']}** |\n")

    lines.append("## 4. Paired Comparison: `with_diagnostics` vs. `no_diagnostics` (Exact Two-Sided McNemar's Test)\n")
    if not report["paired_comparisons"]:
        lines.append("_No model has both `with_diagnostics` and `no_diagnostics` logs yet._\n")
    else:
        lines.append(
            "| Provider | Model | Subset | N Pairs | Both Passed | Diagnostics Only | Control Only | Both Failed | Exact McNemar p-value |"
        )
        lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|")
        for pair_key, pc in report["paired_comparisons"].items():
            prov, model = pair_key.split("|", 1)
            for subset_name, vals in [("All 60 prompts", pc["all_prompts"]), ("Compilable subset (57)", pc["compilable_only"])]:
                lines.append(
                    f"| {prov} | `{model}` | {subset_name} | {vals['n_pairs']} | "
                    f"{vals['both_passed']} | {vals['diagnostics_only']} | {vals['control_only']} | "
                    f"{vals['both_failed']} | {vals['mcnemar_exact_two_sided_p']:.6g} |"
                )
        lines.append("")

    return "\n".join(lines)


def main() -> None:
    parser_cli = argparse.ArgumentParser(description="Summarize BioScript Evaluation v2 logs")
    parser_cli.add_argument("--in-dir", default=SCRIPT_DIR)
    parser_cli.add_argument("--prompts", default=os.path.join(SCRIPT_DIR, "prompts_60_clean.json"))
    parser_cli.add_argument("--out-md", default=None)
    parser_cli.add_argument("--out-json", default=None)
    args = parser_cli.parse_args()

    in_dir = os.path.abspath(args.in_dir)
    prompts_path = os.path.abspath(args.prompts)
    out_md = args.out_md or os.path.join(in_dir, "live_eval_summary.md")
    out_json = args.out_json or os.path.join(in_dir, "live_eval_summary.json")

    prompts_meta = load_prompts_meta(prompts_path)
    all_records = load_attempts(in_dir)
    if not all_records:
        raise FileNotFoundError(f"No attempts_*.jsonl files found in {in_dir}")

    grouped: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = defaultdict(list)
    for rec in all_records:
        key = (rec["provider"], rec["model_requested"], rec["mode"])
        grouped[key].append(rec)

    combinations: Dict[str, Any] = {}
    outcomes_by_combo: Dict[Tuple[str, str, str], Dict[Tuple[int, int], Dict[str, Any]]] = {}

    for key in sorted(grouped.keys()):
        summary, outcomes = summarize_group(grouped[key], prompts_meta)
        combo_str = "|".join(key)
        combinations[combo_str] = summary
        outcomes_by_combo[key] = outcomes

    paired_comparisons: Dict[str, Any] = {}
    prov_models = sorted({(k[0], k[1]) for k in grouped.keys()})
    for prov, model in prov_models:
        k_diag = (prov, model, "with_diagnostics")
        k_ctrl = (prov, model, "no_diagnostics")
        if k_diag in outcomes_by_combo and k_ctrl in outcomes_by_combo:
            paired_comparisons[f"{prov}|{model}"] = {
                "all_prompts": compute_paired_comparison(
                    outcomes_by_combo[k_diag], outcomes_by_combo[k_ctrl], compilable_only=False
                ),
                "compilable_only": compute_paired_comparison(
                    outcomes_by_combo[k_diag], outcomes_by_combo[k_ctrl], compilable_only=True
                ),
            }

    report = {
        "prompts_meta": prompts_meta,
        "combinations": combinations,
        "paired_comparisons": paired_comparisons,
    }

    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)

    md_text = render_markdown(report)
    with open(out_md, "w", encoding="utf-8") as f:
        f.write(md_text)

    print(f"Wrote summary JSON to {out_json}")
    print(f"Wrote summary Markdown to {out_md}")


if __name__ == "__main__":
    main()
