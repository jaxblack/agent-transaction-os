"""Bitmask compilation of K0 belief instances, actions, and queries."""

from __future__ import annotations

from dataclasses import dataclass

from contracts import ActionSpec, BeliefInstance, QuerySpec


@dataclass(frozen=True)
class CompiledAction:
    id: str
    u_mask: int
    g_mask: int
    ug_mask: int
    has_extra: bool
    cost: float
    permission: str | None


@dataclass(frozen=True)
class CompiledQuery:
    id: str
    kind: str  # "has" | "count_of" | "snapshot_of"
    scope_mask: int
    exposes_mask: int
    cost: float
    permission: str | None
    scope_indices: tuple[int, ...]

    def evaluate_mask(self, world_mask: int, effect_names: tuple[str, ...]) -> str:
        if self.kind == "has":
            return "true" if (world_mask & self.scope_mask) else "false"
        if self.kind == "count_of":
            return str((world_mask & self.scope_mask).bit_count())
        if self.kind == "snapshot_of":
            sub = world_mask & self.scope_mask
            if sub == 0:
                return ""
            present = [effect_names[i] for i in self.scope_indices if (sub >> i) & 1]
            return ",".join(sorted(present))
        raise ValueError(f"Unknown query kind: {self.kind}")


@dataclass(frozen=True)
class CompiledInstance:
    raw: BeliefInstance
    n_effects: int
    all_mask: int
    effect_names: tuple[str, ...]
    effect_to_idx: dict[str, int]
    world_masks: tuple[int, ...]
    actions: tuple[CompiledAction, ...]
    queries: tuple[CompiledQuery, ...]

    def mask_to_world_list(self, mask: int) -> list[str]:
        return sorted(self.effect_names[i] for i in range(self.n_effects) if (mask >> i) & 1)

    def lh_bounds(self, world_indices: tuple[int, ...]) -> tuple[int, int]:
        l_mask = self.all_mask
        h_mask = 0
        for idx in world_indices:
            wm = self.world_masks[idx]
            l_mask &= wm
            h_mask |= wm
        return l_mask, h_mask


def compile_instance(inst: BeliefInstance) -> CompiledInstance:
    effect_names = inst.effects
    n = len(effect_names)
    idx_map = {e: i for i, e in enumerate(effect_names)}
    all_mask = (1 << n) - 1

    def set_to_mask(items) -> int:
        m = 0
        for e in items:
            m |= 1 << idx_map[e]
        return m

    world_masks = tuple(set_to_mask(w) for w in inst.worlds)

    c_actions: list[CompiledAction] = []
    for a in inst.actions:
        um = set_to_mask(a.U)
        gm = set_to_mask(a.G)
        c_actions.append(
            CompiledAction(
                id=a.id,
                u_mask=um,
                g_mask=gm,
                ug_mask=um | gm,
                has_extra=bool(a.extra_effects),
                cost=a.cost,
                permission=a.permission,
            )
        )
    # Sort actions deterministically by id for reproducible tie-breaking
    c_actions.sort(key=lambda x: x.id)

    c_queries: list[CompiledQuery] = []
    for q in inst.queries:
        sm = set_to_mask(q.scope_effects)
        em = set_to_mask(q.exposes)
        s_indices = tuple(sorted(idx_map[e] for e in q.scope_effects))
        c_queries.append(
            CompiledQuery(
                id=q.id,
                kind=q.kind,
                scope_mask=sm,
                exposes_mask=em,
                cost=q.cost,
                permission=q.permission,
                scope_indices=s_indices,
            )
        )
    c_queries.sort(key=lambda x: x.id)

    return CompiledInstance(
        raw=inst,
        n_effects=n,
        all_mask=all_mask,
        effect_names=effect_names,
        effect_to_idx=idx_map,
        world_masks=world_masks,
        actions=tuple(c_actions),
        queries=tuple(c_queries),
    )
