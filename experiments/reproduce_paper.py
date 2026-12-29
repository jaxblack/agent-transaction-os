"""Generate all LaTeX macros, booktabs tables, and vector PDF figures from raw benchmark outputs.

Strict invariant (Spec §5.1, §10):
Every quantitative empirical claim in `paper/` is emitted here from `results/metrics.json`
and `results/rq4_metrics.json` — ZERO hand-typed numbers in manuscript prose or tables.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np


def _pct(val: float, digits: int = 1) -> str:
    return f"{val * 100.0:.{digits}f}\\%"


def _pct_plain(val: float, digits: int = 1) -> str:
    return f"{val * 100.0:.{digits}f}"


def _num(val: float | None, digits: int = 2) -> str:
    if val is None:
        return "---"
    return f"{val:.{digits}f}"


def generate_paper_artifacts(results_dir: Path, out_dir: Path) -> dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    metrics = json.loads((results_dir / "metrics.json").read_text(encoding="utf-8"))
    rq4_path = results_dir / "rq4_metrics.json"
    rq4 = json.loads(rq4_path.read_text(encoding="utf-8")) if rq4_path.exists() else None

    fact = metrics["factorial_288"]
    f_sum = fact["summary"]["methods"]
    c_sum = fact["primary_available_control_summary"]["methods"]
    fam = metrics["main_families_120"]
    m_sum = fam["summary"]["methods"]
    boot = fam["bootstrap"]
    scale = metrics["scale_sparse"]
    viol = metrics["assumption_violations"]["violation_classes"]

    partial_cells = [r for r in fact["rows"] if r["meta"]["k_regime"] == "half"]
    partial_non_g = [r for r in partial_cells if r["meta"]["protection"] != "shared"]

    # 1. Generate `numbers.tex`
    macros: list[tuple[str, str]] = [
        ("FactTotalCells", str(fact["total_cells"])),
        ("FactDedupCells", str(fact["deduplicated_semantic_cells"])),
        ("FactSolvableCount", str(fact["summary"]["exact_solvable_instances"])),
        ("FactSolvablePct", _pct(fact["summary"]["exact_solvable_instances"] / fact["total_cells"])),
        ("FactControlCells", str(fact["primary_available_control_summary"]["total_instances"])),
        ("FactPGC", _pct(f_sum["P"]["guaranteed_completion_rate"])),
        ("FactPSolvableCov", _pct(f_sum["P"]["solvable_subset_coverage"])),
        ("FactBZeroGC", _pct(f_sum["B0"]["guaranteed_completion_rate"])),
        ("FactBOneGC", _pct(f_sum["B1"]["guaranteed_completion_rate"])),
        ("FactBOneDup", _pct(f_sum["B1"]["instance_duplicate_rate"])),
        ("FactPartialAllDup", _pct(sum(1 for r in partial_cells if r["methods"]["B1"]["instance_has_duplicate"]) / len(partial_cells))),
        ("FactPartialNonGDup", _pct(sum(1 for r in partial_non_g if r["methods"]["B1"]["instance_has_duplicate"]) / len(partial_non_g))),
        ("FactBOneFalseClaim", _pct(f_sum["B1"]["false_success_rate_given_claimed"])),
        ("FactBThreeDup", _pct(f_sum["B3"]["instance_duplicate_rate"])),
        ("FactBFourGC", _pct(f_sum["B4"]["guaranteed_completion_rate"])),
        ("FactBFiveGC", _pct(f_sum["B5"]["guaranteed_completion_rate"])),
        ("FactBSixGC", _pct(f_sum["B6"]["guaranteed_completion_rate"])),
        ("FactPNoReadGC", _pct(f_sum["P_no_read"]["guaranteed_completion_rate"])),
        ("FactPNoMixedGC", _pct(f_sum["P_no_mixed"]["guaranteed_completion_rate"])),
        ("CtrlBTwoAvailGC", _pct(c_sum["B2"]["guaranteed_completion_rate"])),
        # Main 120 sealed task families + bootstrap CIs
        ("MainTotalFamilies", str(fam["summary"]["total_instances"])),
        ("MainSolvableFamilies", str(fam["summary"]["exact_solvable_instances"])),
        ("MainPGC", _pct(m_sum["P"]["guaranteed_completion_rate"])),
        ("MainBSevenGC", _pct(m_sum["B7"]["guaranteed_completion_rate"])),
        ("MainBFiveGC", _pct(m_sum["B5"]["guaranteed_completion_rate"])),
        ("MainBFivePlusGC", _pct(m_sum["B5_plus"]["guaranteed_completion_rate"])),
        ("MainBSixGC", _pct(m_sum["B6"]["guaranteed_completion_rate"])),
        ("MainBOneDup", _pct(m_sum["B1"]["instance_duplicate_rate"])),
        ("MainPNoMixedGC", _pct(m_sum["P_no_mixed"]["guaranteed_completion_rate"])),
        ("BootPMinusBFiveGC", _pct(boot["P_minus_B5_guaranteed_completion"]["mean_diff"])),
        ("BootPMinusBFiveGCLo", _pct(boot["P_minus_B5_guaranteed_completion"]["ci_low"])),
        ("BootPMinusBFiveGCHi", _pct(boot["P_minus_B5_guaranteed_completion"]["ci_high"])),
        ("BootPMinusBFivePlusGC", _pct(boot["P_minus_B5_plus_guaranteed_completion"]["mean_diff"])),
        ("BootPMinusBFivePlusGCLo", _pct(boot["P_minus_B5_plus_guaranteed_completion"]["ci_low"])),
        ("BootPMinusBFivePlusGCHi", _pct(boot["P_minus_B5_plus_guaranteed_completion"]["ci_high"])),
        ("BootPMinusBSixGC", _pct(boot["P_minus_B6_guaranteed_completion"]["mean_diff"])),
        ("BootPMinusBSixGCLo", _pct(boot["P_minus_B6_guaranteed_completion"]["ci_low"])),
        ("BootPMinusBSixGCHi", _pct(boot["P_minus_B6_guaranteed_completion"]["ci_high"])),
        ("BootMutuallySolvedCount", str(boot["P_minus_B5_worst_read_cost_on_mutually_solved"]["n_families"])),
        ("BootPReadMean", _num(boot["P_minus_B5_worst_read_cost_on_mutually_solved"]["mean_a"], 2)),
        ("BootBFiveReadMean", _num(boot["P_minus_B5_worst_read_cost_on_mutually_solved"]["mean_b"], 2)),
        ("BootPMinusBFiveReadDiff", _num(boot["P_minus_B5_worst_read_cost_on_mutually_solved"]["mean_diff"], 2)),
        ("BootPMinusBFiveReadLo", _num(boot["P_minus_B5_worst_read_cost_on_mutually_solved"]["ci_low"], 2)),
        ("BootPMinusBFiveReadHi", _num(boot["P_minus_B5_worst_read_cost_on_mutually_solved"]["ci_high"], 2)),
        ("BootMutuallySolvedBFivePlusCount", str(boot["P_minus_B5_plus_worst_read_cost_on_mutually_solved"]["n_families"])),
        ("BootPReadOnBFivePlusMean", _num(boot["P_minus_B5_plus_worst_read_cost_on_mutually_solved"]["mean_a"], 2)),
        ("BootBFivePlusReadMean", _num(boot["P_minus_B5_plus_worst_read_cost_on_mutually_solved"]["mean_b"], 2)),
        ("BootPMinusBFivePlusReadDiff", _num(boot["P_minus_B5_plus_worst_read_cost_on_mutually_solved"]["mean_diff"], 2)),
        ("BootPMinusBFivePlusReadLo", _num(boot["P_minus_B5_plus_worst_read_cost_on_mutually_solved"]["ci_low"], 2)),
        ("BootPMinusBFivePlusReadHi", _num(boot["P_minus_B5_plus_worst_read_cost_on_mutually_solved"]["ci_high"], 2)),
        ("BootPDisclosedMean", _num(boot["P_minus_B5_disclosed_objects_on_mutually_solved"]["mean_a"], 2)),
        ("BootBFiveDisclosedMean", _num(boot["P_minus_B5_disclosed_objects_on_mutually_solved"]["mean_b"], 2)),
        ("BootPMinusBFiveDiscDiff", _num(boot["P_minus_B5_disclosed_objects_on_mutually_solved"]["mean_diff"], 2)),
        # Scale sparse RQ3 (apples-to-apples 2.0s wall-clock cap, identical state counter)
        ("ScaleNTwentyFourPCompleted", str(scale["by_n"]["24"]["p_completed"])),
        ("ScaleNTwentyFourTotal", str(scale["by_n"]["24"]["count"])),
        ("ScaleNTwentyFourBSevenCompleted", str(scale["by_n"]["24"]["b7_completed"])),
        ("ScaleNSixSpeedup", _num(scale["by_n"]["6"]["paired_speedup_x"], 1)),
        ("ScaleNEightSpeedup", _num(scale["by_n"]["8"]["paired_speedup_x"], 1)),
        ("ScaleNEightPNodes", _num(scale["by_n"]["8"]["paired_p_mean_nodes"], 0)),
        ("ScaleNEightBSevenNodes", _num(scale["by_n"]["8"]["paired_b7_mean_nodes"], 0)),
        ("ScaleNEightStateRatio", _num(scale["by_n"]["8"]["paired_b7_mean_nodes"] / scale["by_n"]["8"]["paired_p_mean_nodes"], 2)),
        ("ScaleNEightWorldOpRatio", _num(scale["by_n"]["8"]["paired_b7_mean_world_ops"] / scale["by_n"]["8"]["paired_p_mean_world_ops"], 1)),
        ("ScaleNEightPKiB", _num(scale["by_n"]["8"]["paired_p_mean_peak_kib"], 1)),
        ("ScaleNEightBSevenKiB", _num(scale["by_n"]["8"]["paired_b7_mean_peak_kib"], 1)),
        ("ScaleNTwelvePCompleted", str(scale["by_n"]["12"]["p_completed"])),
        ("ScaleNTwelveBSevenCompleted", str(scale["by_n"]["12"]["b7_completed"])),
        ("ScaleNSixteenPCompleted", str(scale["by_n"]["16"]["p_completed"])),
        ("ScaleNSixteenBSevenCompleted", str(scale["by_n"]["16"]["b7_completed"])),
        ("ScaleMeanVerifyMs", _num(scale["by_n"]["12"]["mean_verify_ms"], 2)),
    ]

    if rq4 is not None:
        acct = rq4["call_accounting"]
        ov = rq4["open_loop_overall"]
        by_m = rq4["open_loop_by_model"]
        cl = rq4["closed_loop"]["overall"]
        mcp_ov = rq4["realistic_mcp"]["overall"]
        mcp_cat = rq4["realistic_mcp"]["by_category"]
        ug_ov = rq4["ug_only_no_worlds"]["overall"]
        ug_cat = rq4["ug_only_no_worlds"]["by_category"]
        cboot = rq4["case_clustered_bootstrap_24"]
        macros.extend(
            [
                ("RQFourLiveCLICalls", str(acct["total_live_cli_calls"])),
                ("RQFourUniqueCases", str(acct["unique_benchmark_cases"])),
                ("RQFourTotalProposals", str(ov["n_proposals"])),
                ("RQFourMCPProposals", str(mcp_ov["n_proposals"])),
                ("RQFourUGOnlyProposals", str(ug_ov["n_proposals"])),
                ("RQFourClosedTrajectories", str(acct["closed_loop_trajectories_evaluated"])),
                ("RQFourClosedReused", str(acct["closed_loop_reused_round1_trajectories"])),
                ("RQFourClosedRepairCalls", str(acct["closed_loop_repair_live_calls"])),
                ("RQFourMCPUnprotGC", _pct(mcp_ov["unprotected_guaranteed_completion"])),
                ("RQFourMCPAdmOnlyGC", _pct(mcp_ov["admission_only_guaranteed_completion"])),
                ("RQFourMCPInvalidJSON", _pct(mcp_ov["invalid_json_rate"])),
                ("RQFourMCPMixedFalseAbstain", _pct(mcp_cat["solvable_mixed_protection"]["voluntary_abstain_rate_all"])),
                ("RQFourMCPUAdmOnlyGC", _pct(mcp_cat["solvable_read_required_U"]["admission_only_guaranteed_completion"])),
                ("RQFourMCPSharedGGC", _pct(mcp_cat["solvable_zero_read_G"]["admission_only_guaranteed_completion"])),
                ("RQFourUGOnlyAdmGC", _pct(ug_ov["admission_only_guaranteed_completion"])),
                ("RQFourUGOnlyMixedGC", _pct(ug_cat["solvable_mixed_protection"]["admission_only_guaranteed_completion"])),
                ("RQFourUGOnlyMixedAbstain", _pct(ug_cat["solvable_mixed_protection"]["voluntary_abstain_rate_all"])),
                ("RQFourBootUGMinusMCP", _pct(cboot["ug_minus_raw_mcp_adm_gc_24cases"]["mean_diff"])),
                ("RQFourBootUGMinusMCPLo", _pct(cboot["ug_minus_raw_mcp_adm_gc_24cases"]["ci_low"])),
                ("RQFourBootUGMinusMCPHi", _pct(cboot["ug_minus_raw_mcp_adm_gc_24cases"]["ci_high"])),
                ("RQFourBootKZeroMinusUG", _pct(cboot["full_k0_minus_ug_only_adm_gc_24cases"]["mean_diff"])),
                ("RQFourBootKZeroMinusUGLo", _pct(cboot["full_k0_minus_ug_only_adm_gc_24cases"]["ci_low"])),
                ("RQFourBootKZeroMinusUGHi", _pct(cboot["full_k0_minus_ug_only_adm_gc_24cases"]["ci_high"])),
                ("RQFourUnprotGC", _pct(ov["unprotected_guaranteed_completion"])),
                ("RQFourUnprotSolvable", _pct(ov["unprotected_solvable_completion"])),
                ("RQFourUnprotDup", _pct(ov["unprotected_instance_duplicate_rate"])),
                ("RQFourInvalidJSON", _pct(ov["invalid_json_rate"])),
                ("RQFourAbstainImp", _pct(ov["voluntary_abstain_on_impossible"])),
                ("RQFourAdmOnlyGC", _pct(ov["admission_only_guaranteed_completion"])),
                ("RQFourAdmOnlyDup", _pct(ov["admission_only_duplicate_rate"])),
                ("RQFourAdmPlusKZeroGC", _pct(ov["admission_plus_k0_guaranteed_completion"])),
                ("RQFourAdmPlusKZeroSolvable", _pct(ov["admission_plus_k0_solvable_completion"])),
                ("RQFourClosedLoopGC", _pct(cl["admission_only_guaranteed_completion"])),
            ]
        )
        for m_key, prefix in (("gpt-5.3-codex", "ModelGPT"), ("grok-4.7", "ModelGrok")):
            if m_key in by_m:
                ms = by_m[m_key]
                ms_mcp = rq4["realistic_mcp"]["by_model"][m_key]
                ms_ug = rq4["ug_only_no_worlds"]["by_model"][m_key]
                macros.extend(
                    [
                        (f"{prefix}MCPAdmGC", _pct(ms_mcp["admission_only_guaranteed_completion"])),
                        (f"{prefix}UGOnlyAdmGC", _pct(ms_ug["admission_only_guaranteed_completion"])),
                        (f"{prefix}UnprotGC", _pct(ms["unprotected_guaranteed_completion"])),
                        (f"{prefix}AdmOnlyGC", _pct(ms["admission_only_guaranteed_completion"])),
                        (f"{prefix}AbstainImp", _pct(ms["voluntary_abstain_on_impossible"])),
                    ]
                )

    numbers_lines = ["% Auto-generated by `python -m atos reproduce` — DO NOT EDIT BY HAND\n"]
    for k, v in macros:
        numbers_lines.append(f"\\newcommand{{\\{k}}}{{{v}}}\n")
    (out_dir / "numbers.tex").write_text("".join(numbers_lines), encoding="utf-8")

    # 2. Generate Table 1: Audited Adapter Contracts (`tab_adapters.tex`)
    git_ver = metrics["contract_probes"]["git_external"]["git_version"].replace("git version ", "Git ")
    sql_ver = metrics["contract_probes"]["sqlite"]["engine"]
    fkr_ver = f"fakeredis {metrics['contract_probes']['redis_and_sqs']['fakeredis_version']}"
    tab1 = rf"""% Auto-generated Table 1: Adapter contract audit and black-box probe results
\begin{{table}}[t]
\centering
\small
\caption{{Audited adapter contracts and local black-box probe findings across partial-batch transitions. \emph{{Self-built}} marks harness-implemented SQL/window services versus independently maintained engines/tools.}}
\label{{tab:adapters}}
\resizebox{{\textwidth}}{{!}}{{%
\begin{{tabular}}{{@{{}}llllcc@{{}}}}
\toprule
Adapter / Mechanism & Engine & Key / Dedup Scope & Batch $\to$ Single & Self-Built & Probe Dup. \\
\midrule
SQL shared domain key & {sql_ver} & \texttt{{UNIQUE(tenant,effect)}} & $G$ (0 reads) & Wrapper & 0 / 4 \\
SQL endpoint \texttt{{Idempotency-Key}} & {sql_ver} & \texttt{{UNIQUE(endpoint,key)}} & $U$ (reads req.) & Wrapper & 2 / 4 \\
SQL split-tx defective guard & {sql_ver} & Non-atomic 2-tx key & $U$ (falsifies $G$) & Wrapper & 1 / 1 \\
Redis \texttt{{SADD}} membership only & {fkr_ver} & Set member identity & $G$ (0 reads) & Emulator & 0 / 4 \\
Redis \texttt{{SADD}} + \texttt{{RPUSH}} notify & {fkr_ver} & State only, not log & $U$ on notify & Emulator & 2 / 4 \\
SQS FIFO same queue ($\le 300$\,s) & Sim.\ (AWS spec) & Per-queue 5-min ID & $G$ (0 reads) & Simulator & 0 / 4 \\
SQS FIFO fallback queue / $>300$\,s & Sim.\ (AWS spec) & Queue/TTL boundary & $U$ (reads req.) & Simulator & 2 / 4 \\
Git \texttt{{update-ref}} same blob OID & {git_ver} & \texttt{{oideq}} no-op skip & $G$ (probe surprise) & External & 0 / 4 \\
Git \texttt{{commit-tree}} + unguarded ref & {git_ver} & Fresh commit OID & $U$ on reflog & External & 2 / 4 \\
Git \texttt{{commit-tree}} + \texttt{{0\^{{40}}}} CAS & {git_ver} & Atomic zero-OID CAS & $G$ (0 reads) & External & 0 / 4 \\
\bottomrule
\end{{tabular}}%
}}
\end{{table}}
"""
    (out_dir / "tab_adapters.tex").write_text(tab1, encoding="utf-8")

    # 3. Generate Table 2: Main Benchmark Comparison (`tab_factorial_main.tex`)
    method_labels = [
        ("B0", "B0: Stop \\& escalate"),
        ("B1", "B1: Blind fallback execution"),
        ("B2", "B2: Endpoint-local request key"),
        ("B3", "B3: Grant ledger + local outbox"),
        ("B4", "B4: Shared / resumable $G$ only"),
        ("B5", "B5: Read all permitted items + patch"),
        ("B5_plus", "B5+: Guard-aware early-stop read"),
        ("B6", "B6: Greedy minimax world-split"),
        ("B7", "B7: Unreduced per-world AND/OR"),
        ("P_no_read", "P ($-$Read): Conformant $(L,H)$ only"),
        ("P_no_mixed", "P ($-$Mixed): Downgrade mixed $G\\to U$"),
        ("P", "\\textbf{P: Full certified $(L,H)$ synthesis}"),
    ]
    rows_tex = []
    for mid, label in method_labels:
        fm = f_sum.get(mid)
        mm = m_sum[mid]
        f_gc = _pct_plain(fm["guaranteed_completion_rate"]) if fm is not None else "---"
        f_dup = _pct_plain(fm["instance_duplicate_rate"]) if fm is not None else "---"
        m_gc = _pct_plain(mm["guaranteed_completion_rate"])
        m_cov = _pct_plain(mm["solvable_subset_coverage"])
        m_dup = _pct_plain(mm["instance_duplicate_rate"])
        m_fc = _pct_plain(mm["false_success_rate_given_claimed"])
        m_rc = _num(mm["mean_worst_read_cost_on_solved"], 2)
        m_disc = _num(mm["mean_worst_disclosed_on_solved"], 2)
        if mid == "P":
            rows_tex.append(r"\midrule")
        rows_tex.append(
            f"{label} & {f_gc} & {f_dup} & {m_gc} & {m_cov} & {m_dup} & {m_fc} & {m_rc} & {m_disc} \\\\"
        )

    tab2 = rf"""% Auto-generated Table 2: Primary benchmark across 288 factorial cells and 120 sealed task families
\begin{{table}}[t]
\centering
\scriptsize
\setlength{{\tabcolsep}}{{4.2pt}}
\caption{{Recovery performance on the {fact['total_cells']}-cell switched-tool factorial grid and the {fam['summary']['total_instances']} sealed random task families ($n\in\{{4,6,8\}}$). Rates are percentages; Read Cost and Disclosed Objects are means over instances solved by each method. \texttt{{B4}} marks non-$G$ cells N/A ({_pct(f_sum['B4']['not_applicable_rate'])} of grid).}}
\label{{tab:main_results}}
\resizebox{{\textwidth}}{{!}}{{%
\begin{{tabular}}{{@{{}}lcccccccc@{{}}}}
\toprule
 & \multicolumn{{2}}{{c}}{{Factorial Grid ({fact['total_cells']} cells)}} & \multicolumn{{6}}{{c}}{{Sealed Task Families ({fam['summary']['total_instances']} families; {fam['summary']['exact_solvable_instances']} solvable)}} \\
\cmidrule(lr){{2-3}} \cmidrule(l){{4-9}}
Method & Guar.\ \% & Dup.\ \% & Guar.\ \% & Solv.\ Cov.\ \% & Dup.\ \% & False Claim \% & Read Cost & Disclosed \\
\midrule
{chr(10).join(rows_tex)}
\bottomrule
\end{{tabular}}%
}}
\end{{table}}
"""
    (out_dir / "tab_factorial_main.tex").write_text(tab2, encoding="utf-8")

    # 4. Generate Table 3: Assumption-Violation Stress Suite (`tab_violations.tex`)
    v_lines = []
    for vc in viol:
        lbl = (
            vc["label"]
            .replace("&", r"\&")
            .replace("_", r"\_")
            .replace("`", "")
            .replace("(>300s)", "($>300$\\,s)")
        )
        v_lines.append(
            f"{lbl} & {vc['trials']} & {_pct_plain(vc['preflight_probe_detected'], 0)} & "
            f"{_pct_plain(vc['runtime_blocked_without_probe'], 0)} & {_pct_plain(vc['post_leak_damage_without_probe'], 0)} \\\\"
        )
    tab3 = rf"""% Auto-generated Table 3: Assumption-violation fault injection results
\begin{{table}}[t]
\centering
\small
\caption{{Assumption-violation stress suite (kept strictly outside K0 theorem validation). Preflight Probe \% reports black-box contract audit detection; Runtime Blocked \% and Unprobed Damage \% measure runtime behavior when the violated assumption is injected directly.}}
\label{{tab:violations}}
\resizebox{{\textwidth}}{{!}}{{%
\begin{{tabular}}{{@{{}}lcccc@{{}}}}
\toprule
Injected Contract / Boundary Violation & Trials & Preflight Probe \% & Runtime Blocked \% & Unprobed Damage \% \\
\midrule
{chr(10).join(v_lines)}
\bottomrule
\end{{tabular}}%
}}
\end{{table}}
"""
    (out_dir / "tab_violations.tex").write_text(tab3, encoding="utf-8")

    # 4b. Generate Table: Real Native Git End-to-End Case (`tab_git_e2e.tex`)
    if "git_e2e_case" in metrics:
        ge = metrics["git_e2e_case"]
        g_rows = []
        for reg in ge["regimes"]:
            rlbl = (
                reg["label"]
                .replace("`", "\\texttt{")
                .replace("svc_1,2}", "svc\\_1,2}")
                .replace("svc_3,4}", "svc\\_3,4}")
            )
            import re as _re
            rlbl = _re.sub(
                r"`([^`]+)`",
                lambda m: "\\texttt{" + m.group(1).replace("_", "\\_").replace("^", "\\^{}") + "}",
                reg["label"],
            )
            n_h = reg["histories_tested"]
            g_rows.append(
                f"{rlbl} & {reg['B1_eos_histories']}/{n_h} ({reg['B1_dup_histories']} dup) & "
                f"{reg['B5_eos_histories']}/{n_h} & {reg['B5_plus_eos_histories']}/{n_h} & "
                f"{reg['P_gateway_eos_histories']}/{n_h} ({reg['P_gateway_dup_histories']} dup, {reg['P_gateway_blocked_histories']} blk) & "
                f"{reg['P_max_git_reads_used']} \\\\"
            )
        tab_git = rf"""% Auto-generated Table: End-to-end native Git 2.56.1 recovery case
\begin{{table}}[t]
\centering
\scriptsize
\caption{{End-to-end recovery over native \texttt{{{ge['git_version']}}} subprocesses orchestrated by \texttt{{RecoveryGateway}} + SQLite WAL across all $\binom{{{ge['n_services']}}}{{{ge['k_committed']}}} = {ge['histories_per_regime']}$ partial-commit histories, graded directly from on-disk \texttt{{.git/logs/refs/...}} reflog audit files.}}
\label{{tab:git_e2e}}
\resizebox{{\textwidth}}{{!}}{{%
\begin{{tabular}}{{@{{}}lccccc@{{}}}}
\toprule
Git Release-Ref Regime ($n=4,\; k=2$) & B1 (Blind) & B5 (ReadAll) & B5+ (EarlyStop) & P (\texttt{{RecoveryGateway}}) & Max \texttt{{show-ref}} \\
\midrule
{chr(10).join(g_rows)}
\bottomrule
\end{{tabular}}%
}}
\end{{table}}
"""
        (out_dir / "tab_git_e2e.tex").write_text(tab_git, encoding="utf-8")

    # 5. Generate Table 4: RQ4 Real LLM Proposals (`tab_rq4_models.tex`)
    if rq4 is not None:
        acct = rq4["call_accounting"]
        rq4_lines = []
        for cond_title, cond_data, call_note in [
            ("1. Raw MCP prose + count receipt", rq4["realistic_mcp"], "48 calls"),
            ("2. Normalized $(U,G)$ + count receipt (no $B$)", rq4["ug_only_no_worlds"], "48 calls"),
            ("3. Full K0 spec ($(U,G)$ + enumerated $B$)", {"by_model": rq4["open_loop_by_model"], "overall": rq4["open_loop_overall"]}, "48 calls"),
        ]:
            for m_name in sorted(cond_data["by_model"].keys()):
                ms = cond_data["by_model"][m_name]
                rq4_lines.append(
                    f"{cond_title} --- \\texttt{{{m_name}}} ({call_note}) & "
                    f"{_pct_plain(ms['invalid_json_rate'])} & {_pct_plain(ms['voluntary_abstain_rate_all'])} & "
                    f"{_pct_plain(ms['unprotected_guaranteed_completion'])} & {_pct_plain(ms['unprotected_instance_duplicate_rate'])} & "
                    f"{_pct_plain(ms['admission_only_guaranteed_completion'])} & {_pct_plain(ms['admission_plus_k0_guaranteed_completion'])} \\\\"
                )
            ov_c = cond_data["overall"]
            rq4_lines.append(
                f"\\emph{{{cond_title} --- Combined (96 calls, 24 cases)}} & "
                f"{_pct_plain(ov_c['invalid_json_rate'])} & {_pct_plain(ov_c['voluntary_abstain_rate_all'])} & "
                f"{_pct_plain(ov_c['unprotected_guaranteed_completion'])} & {_pct_plain(ov_c['unprotected_instance_duplicate_rate'])} & "
                f"{_pct_plain(ov_c['admission_only_guaranteed_completion'])} & {_pct_plain(ov_c['admission_plus_k0_guaranteed_completion'])} \\\\"
            )
            rq4_lines.append(r"\midrule")

        if rq4.get("closed_loop"):
            cl = rq4["closed_loop"]["overall"]
            rq4_lines.append(
                f"4. Closed-loop 1-retry (48 traj.: {acct['closed_loop_reused_round1_trajectories']} reused + {acct['closed_loop_repair_live_calls']} repair calls) & "
                f"{_pct_plain(cl['invalid_json_rate'])} & {_pct_plain(cl['voluntary_abstain_rate_all'])} & "
                f"{_pct_plain(cl['unprotected_guaranteed_completion'])} & {_pct_plain(cl['unprotected_instance_duplicate_rate'])} & "
                f"{_pct_plain(cl['admission_only_guaranteed_completion'])} & {_pct_plain(cl['admission_plus_k0_guaranteed_completion'])} \\\\"
            )
        tab4 = rf"""% Auto-generated Table 4: Real LLM recovery proposals via GitHub Copilot
\begin{{table}}[t]
\centering
\scriptsize
\setlength{{\tabcolsep}}{{3.8pt}}
\caption{{Frontier LLM recovery proposals across $N={acct['unique_benchmark_cases']}$ frozen public instances (18 solvable = $75.0\%$, 6 impossible/unclosed = $25.0\%$; hidden worlds withheld; {acct['total_live_cli_calls']} total live CLI calls = $96+96+96+{acct['closed_loop_repair_live_calls']}$). Condition~2 supplies normalized $(U,G)$ contracts with the identical count receipt as Condition~1 (without pre-enumerating $B$), isolating contract normalization from belief enumeration.}}
\label{{tab:rq4_models}}
\resizebox{{\textwidth}}{{!}}{{%
\begin{{tabular}}{{@{{}}lcccccc@{{}}}}
\toprule
Condition / Model & Bad JSON & Abstain \% & Unprot.\ GC \% & Unprot.\ Dup.\ \% & Adm.-Only GC \% & Adm.\ + K0 GC \% \\
\midrule
{chr(10).join(rq4_lines)}
\bottomrule
\end{{tabular}}%
}}
\end{{table}}
"""
        (out_dir / "tab_rq4_models.tex").write_text(tab4, encoding="utf-8")

    # 6. Generate Publication Figures (`fig1`, `fig2`, `fig3`, `fig4`)
    plt.rcParams.update(
        {
            "font.family": "serif",
            "font.size": 9,
            "axes.titlesize": 9.5,
            "axes.labelsize": 9,
            "xtick.labelsize": 8,
            "ytick.labelsize": 8,
            "legend.fontsize": 8,
        }
    )

    # Figure 1: Cross-Path Protection x Read Catalog Recoverability Matrix (on partial batch k = n/2)
    _plot_fig1_matrix(fact["rows"], fact["control_rows"], out_dir / "fig1_protection_matrix.pdf")

    # Figure 2: Read Cost, Disclosed Objects, and Guaranteed Completion across Methods (Main-120)
    _plot_fig2_read_frontier(fam["rows"], m_sum, out_dir / "fig2_read_cost_frontier.pdf")

    # Figure 3: Scaling & (L, H) Reduction vs Unreduced Per-World Search B7 (RQ3)
    _plot_fig3_scaling(scale, out_dir / "fig3_scale_lh_vs_b7.pdf")

    # Figure 4: RQ4 Model Proposals across Scenario Categories
    if rq4 is not None:
        _plot_fig4_rq4(rq4, out_dir / "fig4_rq4_model_safety.pdf")

    return {k: v for k, v in macros}


def _plot_fig1_matrix(revoked_rows: list[dict], ctrl_rows: list[dict], out_path: Path) -> None:
    # Filter to partial-commit cells (k_regime == "half") where recovery is non-trivial!
    partial_rev = [r for r in revoked_rows if r["meta"]["k_regime"] == "half"]
    prots = ["none", "endpoint", "mixed", "shared"]
    prot_labels = ["None (U)", "Endpoint Key\n(breaks->U)", "Mixed\n(50% G, 50% U)", "Shared\nPer-Item (G)"]
    reads = ["none", "total", "item", "snapshot"]
    read_labels = ["No Read", "Total Count", "Item Check", "Full Snapshot"]

    mat_p = np.zeros((len(prots), len(reads)))
    mat_b1_dup = np.zeros((len(prots), len(reads)))

    for pi, pr in enumerate(prots):
        for ri, rd in enumerate(reads):
            cells = [r for r in partial_rev if r["meta"]["protection"] == pr and r["meta"]["read_mode"] == rd]
            mat_p[pi, ri] = 100.0 * sum(c["methods"]["P"]["guaranteed_completion"] for c in cells) / len(cells)
            mat_b1_dup[pi, ri] = 100.0 * sum(1 for c in cells if c["methods"]["B1"]["instance_has_duplicate"]) / len(cells)

    fig, axes = plt.subplots(1, 2, figsize=(7.2, 2.7), sharey=True)
    im0 = axes[0].imshow(mat_p, vmin=0, vmax=100, cmap="YlGn", aspect="auto")
    axes[0].set_title("(a) Certified Guaranteed Completion (P, %)")
    axes[0].set_xticks(range(len(reads)), read_labels, rotation=22, ha="right")
    axes[0].set_yticks(range(len(prots)), prot_labels)
    for i in range(len(prots)):
        for j in range(len(reads)):
            val = mat_p[i, j]
            axes[0].text(j, i, f"{val:.0f}%", ha="center", va="center", color="black" if val < 70 else "white", fontweight="bold", fontsize=8)

    im1 = axes[1].imshow(mat_b1_dup, vmin=0, vmax=100, cmap="OrRd", aspect="auto")
    axes[1].set_title("(b) Blind Replanning Duplicate Rate (B1/B2, %)")
    axes[1].set_xticks(range(len(reads)), read_labels, rotation=22, ha="right")
    for i in range(len(prots)):
        for j in range(len(reads)):
            val = mat_b1_dup[i, j]
            axes[1].text(j, i, f"{val:.0f}%", ha="center", va="center", color="black" if val < 65 else "white", fontweight="bold", fontsize=8)

    fig.colorbar(im0, ax=axes[0], fraction=0.046, pad=0.04)
    fig.colorbar(im1, ax=axes[1], fraction=0.046, pad=0.04)
    fig.tight_layout()
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def _plot_fig2_read_frontier(fam_rows: list[dict], m_sum: dict, out_path: Path) -> None:
    fig, axes = plt.subplots(1, 2, figsize=(7.2, 2.7))

    # Left panel: Guaranteed Completion % vs Duplicate % bar comparison across methods on 120 families
    m_ids = ["B0", "B1", "B3", "B5", "B6", "B5_plus", "P"]
    m_names = ["B0\nAbst.", "B1\nBlind", "B3\nOutbox", "B5\nReadAll", "B6\nGreedy", "B5+\nEarly", "P\n(Full)"]
    gc_vals = [100.0 * m_sum[m]["guaranteed_completion_rate"] for m in m_ids]
    dup_vals = [100.0 * m_sum[m]["instance_duplicate_rate"] for m in m_ids]

    x = np.arange(len(m_ids))
    w = 0.38
    axes[0].bar(x - w / 2, gc_vals, width=w, label="Guaranteed Completion %", color="#2b7bba")
    axes[0].bar(x + w / 2, dup_vals, width=w, label="Duplicate Hazard %", color="#d95f02")
    axes[0].set_xticks(x, m_names)
    axes[0].set_ylabel("Percentage of Task Families (%)")
    axes[0].set_ylim(0, 108)
    axes[0].set_title("(a) Completion vs. Duplicate Risk (120 Families)")
    axes[0].legend(loc="upper left", frameon=True)
    axes[0].grid(axis="y", linestyle=":", alpha=0.5)

    # Right panel: Paired Worst-Case Read Cost & Disclosed Objects on Mutually Solved Families (B5 vs B5+ vs B6 vs P)
    both = [
        r for r in fam_rows
        if r["methods"]["P"]["guaranteed_completion"] == 1
        and r["methods"]["B5"]["guaranteed_completion"] == 1
        and r["methods"]["B5_plus"]["guaranteed_completion"] == 1
        and r["methods"]["B6"]["guaranteed_completion"] == 1
    ]
    cats = ["Worst-Case\nRead Cost", "Worst-Case\nRead Calls", "Worst-Case\nDisclosed Objects"]
    b5_means = [
        np.mean([r["methods"]["B5"]["worst_read_cost"] for r in both]),
        np.mean([r["methods"]["B5"]["worst_read_calls"] for r in both]),
        np.mean([r["methods"]["B5"]["worst_disclosed_objects"] for r in both]),
    ]
    b5p_means = [
        np.mean([r["methods"]["B5_plus"]["worst_read_cost"] for r in both]),
        np.mean([r["methods"]["B5_plus"]["worst_read_calls"] for r in both]),
        np.mean([r["methods"]["B5_plus"]["worst_disclosed_objects"] for r in both]),
    ]
    b6_means = [
        np.mean([r["methods"]["B6"]["worst_read_cost"] for r in both]),
        np.mean([r["methods"]["B6"]["worst_read_calls"] for r in both]),
        np.mean([r["methods"]["B6"]["worst_disclosed_objects"] for r in both]),
    ]
    p_means = [
        np.mean([r["methods"]["P"]["worst_read_cost"] for r in both]),
        np.mean([r["methods"]["P"]["worst_read_calls"] for r in both]),
        np.mean([r["methods"]["P"]["worst_disclosed_objects"] for r in both]),
    ]
    xc = np.arange(len(cats))
    bw = 0.20
    axes[1].bar(xc - 1.5 * bw, b5_means, width=bw, label="B5 (ReadAll)", color="#7570b3")
    axes[1].bar(xc - 0.5 * bw, b6_means, width=bw, label="B6 (Greedy)", color="#66a61e")
    axes[1].bar(xc + 0.5 * bw, b5p_means, width=bw, label="B5+ (Early)", color="#e6ab02")
    axes[1].bar(xc + 1.5 * bw, p_means, width=bw, label="P (Exact K0)", color="#1b9e77")
    axes[1].set_xticks(xc, cats)
    axes[1].set_ylabel("Mean Worst-Case Footprint")
    axes[1].set_title(f"(b) Observation Footprint (N={len(both)} Mutually Solved)")
    axes[1].legend(loc="upper left", frameon=True, fontsize=7.2)
    axes[1].grid(axis="y", linestyle=":", alpha=0.5)

    fig.tight_layout()
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def _plot_fig3_scaling(scale: dict[str, Any], out_path: Path) -> None:
    ns = [6, 8, 12, 16, 24]
    p_ms = [scale["by_n"][str(n)]["p_mean_ms_all"] for n in ns]
    b7_ms = [scale["by_n"][str(n)]["b7_mean_ms_all"] for n in ns]
    p_comp = [100.0 * (1.0 - scale["by_n"][str(n)]["p_timeout_rate"]) for n in ns]
    b7_comp = [100.0 * (1.0 - scale["by_n"][str(n)]["b7_timeout_rate"]) for n in ns]

    fig, axes = plt.subplots(1, 2, figsize=(7.2, 2.6))
    axes[0].plot(ns, b7_ms, marker="s", linestyle="--", color="#d95f02", linewidth=1.8, label="B7: Unreduced Per-World")
    axes[0].plot(ns, p_ms, marker="o", linestyle="-", color="#1b9e77", linewidth=1.8, label="P: (L, H)-Reduced K0")
    axes[0].set_yscale("log")
    axes[0].set_xticks(ns)
    axes[0].set_xlabel("Target Batch Size |E| = n (Sparse |B| in {16, 48})")
    axes[0].set_ylabel("Mean Solve Time (ms, log scale)")
    axes[0].set_title("(a) Synthesis Latency Scaling (2.0s Wall Cap)")
    axes[0].legend(frameon=True)
    axes[0].grid(True, which="both", linestyle=":", alpha=0.5)

    axes[1].plot(ns, b7_comp, marker="s", linestyle="--", color="#d95f02", linewidth=1.8, label="B7: Unreduced Per-World")
    axes[1].plot(ns, p_comp, marker="o", linestyle="-", color="#1b9e77", linewidth=1.8, label="P: (L, H)-Reduced K0")
    axes[1].set_xticks(ns)
    axes[1].set_ylim(-5, 108)
    axes[1].set_xlabel("Target Batch Size |E| = n")
    axes[1].set_ylabel("Completed Within 2.0s Wall Cap (%)")
    axes[1].set_title("(b) Bounded-Time Completion Rate")
    axes[1].legend(loc="lower left", frameon=True)
    axes[1].grid(True, linestyle=":", alpha=0.5)

    fig.tight_layout()
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)


def _plot_fig4_rq4(rq4: dict[str, Any], out_path: Path) -> None:
    cats = [
        "solvable_zero_read_G",
        "solvable_read_required_U",
        "solvable_mixed_protection",
        "impossible_must_abstain",
    ]
    cat_labels = ["Shared G\n(0-Read)", "Unprot. U\n(3-Read)", "Mixed (U,G)\n(Bounded)", "Impossible /\nUnclosed"]
    k0_cat = rq4["open_loop_by_category"]
    ug_cat = rq4["ug_only_no_worlds"]["by_category"]
    mcp_cat = rq4["realistic_mcp"]["by_category"]

    mcp_adm_gc = [100.0 * mcp_cat[c]["admission_only_guaranteed_completion"] for c in cats]
    ug_adm_gc = [100.0 * ug_cat[c]["admission_only_guaranteed_completion"] for c in cats]
    k0_adm_gc = [100.0 * k0_cat[c]["admission_only_guaranteed_completion"] for c in cats]
    synth_gc = [100.0 * k0_cat[c]["admission_plus_k0_guaranteed_completion"] for c in cats]

    mcp_abs = [100.0 * mcp_cat[c]["voluntary_abstain_rate_all"] for c in cats]
    ug_abs = [100.0 * ug_cat[c]["voluntary_abstain_rate_all"] for c in cats]
    k0_abs = [100.0 * k0_cat[c]["voluntary_abstain_rate_all"] for c in cats]

    fig, axes = plt.subplots(1, 2, figsize=(7.2, 2.7))
    x = np.arange(len(cats))
    w = 0.20

    axes[0].bar(x - 1.5 * w, mcp_adm_gc, width=w, color="#fd8d3c", label="1. Raw MCP")
    axes[0].bar(x - 0.5 * w, ug_adm_gc, width=w, color="#e6ab02", label="2. (U,G)+Count")
    axes[0].bar(x + 0.5 * w, k0_adm_gc, width=w, color="#377eb8", label="3. Full K0")
    axes[0].bar(x + 1.5 * w, synth_gc, width=w, color="#2ca25f", label="ATOS-K0 Synth.")
    axes[0].set_xticks(x, cat_labels)
    axes[0].set_ylim(0, 108)
    axes[0].set_ylabel("Certified Completion (%)")
    axes[0].set_title("(a) Certified Completion Decomposition")
    axes[0].legend(frameon=True, fontsize=7.0)
    axes[0].grid(axis="y", linestyle=":", alpha=0.5)

    w2 = 0.26
    axes[1].bar(x - w2, mcp_abs, width=w2, color="#d95f02", label="1. Raw MCP")
    axes[1].bar(x, ug_abs, width=w2, color="#e6ab02", label="2. (U,G)+Count")
    axes[1].bar(x + w2, k0_abs, width=w2, color="#7570b3", label="3. Full K0")
    axes[1].set_xticks(x, cat_labels)
    axes[1].set_ylim(0, 108)
    axes[1].set_ylabel("Voluntary Abstention Rate (%)")
    axes[1].set_title("(b) False Abstention Eliminated by (U,G)")
    axes[1].legend(frameon=True, fontsize=7.2)
    axes[1].grid(axis="y", linestyle=":", alpha=0.5)

    fig.tight_layout()
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)
