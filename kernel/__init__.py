"""K0 recovery synthesis kernel, baselines, and conflict analysis."""

from .baseline_b7 import synthesize_b7_unreduced
from .baselines import (
    BaselineDecision,
    run_ablation_no_mixed,
    run_ablation_no_query,
    run_baseline_b0_abstain,
    run_baseline_b1_blind_alternative,
    run_baseline_b2_endpoint_key,
    run_baseline_b3_local_outbox,
    run_baseline_b4_shared_or_resumable_key,
    run_baseline_b5_plus_early_stop,
    run_baseline_b5_read_all_then_patch,
    run_baseline_b6_greedy_world_split,
)
from .bitset import CompiledInstance, compile_instance
from .conflicts import enumerate_minimal_conflicts_bounded, extract_one_minimal_conflict
from .policy_synth import enumerate_minimal_permission_sets, synthesize
from .write_search import PlanCheckResult, ResourceExhaustedError, check_plan, solve_fixed_write_lh

__all__ = [
    "BaselineDecision",
    "CompiledInstance",
    "PlanCheckResult",
    "ResourceExhaustedError",
    "check_plan",
    "compile_instance",
    "enumerate_minimal_conflicts_bounded",
    "enumerate_minimal_permission_sets",
    "extract_one_minimal_conflict",
    "run_ablation_no_mixed",
    "run_ablation_no_query",
    "run_baseline_b0_abstain",
    "run_baseline_b1_blind_alternative",
    "run_baseline_b2_endpoint_key",
    "run_baseline_b3_local_outbox",
    "run_baseline_b4_shared_or_resumable_key",
    "run_baseline_b5_plus_early_stop",
    "run_baseline_b5_read_all_then_patch",
    "run_baseline_b6_greedy_world_split",
    "solve_fixed_write_lh",
    "synthesize",
    "synthesize_b7_unreduced",
]
