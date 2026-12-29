"""On-demand extraction and enumeration of minimal conflict world-sets (Spec §4.2)."""

from __future__ import annotations

import itertools

from .bitset import CompiledInstance
from .write_search import SearchBudgetTracker, solve_fixed_write_lh


def extract_one_minimal_conflict(
    cinst: CompiledInstance,
    world_indices: tuple[int, ...],
    *,
    write_limit: int,
    max_write_cost: float | None,
    allowed_perms: frozenset[str] | None,
    tracker: SearchBudgetTracker | None = None,
) -> tuple[int, ...] | None:
    """Extract a single inclusion-minimal conflict subset C <= B in O(|B|) write checks.

    Returns None if B already admits a valid fixed write plan.
    Uses upward closure of write-infeasibility: greedy deletion shrinking is exact.
    """
    if not world_indices:
        return None
    l0, h0 = cinst.lh_bounds(world_indices)
    if (
        solve_fixed_write_lh(
            cinst,
            l0,
            h0,
            write_limit=write_limit,
            max_write_cost=max_write_cost,
            allowed_perms=allowed_perms,
            tracker=tracker,
        )
        is not None
    ):
        return None

    current = list(world_indices)
    for w_idx in list(world_indices):
        if len(current) <= 1:
            break
        trial = tuple(x for x in current if x != w_idx)
        lt, ht = cinst.lh_bounds(trial)
        if (
            solve_fixed_write_lh(
                cinst,
                lt,
                ht,
                write_limit=write_limit,
                max_write_cost=max_write_cost,
                allowed_perms=allowed_perms,
                tracker=tracker,
            )
            is None
        ):
            # Still infeasible without w_idx -> discard w_idx!
            current = list(trial)

    return tuple(current)


def enumerate_minimal_conflicts_bounded(
    cinst: CompiledInstance,
    world_indices: tuple[int, ...],
    *,
    write_limit: int,
    max_write_cost: float | None,
    allowed_perms: frozenset[str] | None,
    max_subset_size: int = 4,
    max_conflicts: int = 16,
) -> list[tuple[int, ...]]:
    """Bounded size-ordered search for small inclusion-minimal conflict sets (for diagnostics/tests)."""
    found: list[frozenset[int]] = []
    cap = min(len(world_indices), max_subset_size)
    for sz in range(1, cap + 1):
        for combo in itertools.combinations(world_indices, sz):
            c_set = frozenset(combo)
            if any(prev.issubset(c_set) for prev in found):
                continue
            lc, hc = cinst.lh_bounds(combo)
            res = solve_fixed_write_lh(
                cinst,
                lc,
                hc,
                write_limit=write_limit,
                max_write_cost=max_write_cost,
                allowed_perms=allowed_perms,
            )
            if res is None:
                found.append(c_set)
                if len(found) >= max_conflicts:
                    return [tuple(sorted(x)) for x in found]
    return [tuple(sorted(x)) for x in found]
