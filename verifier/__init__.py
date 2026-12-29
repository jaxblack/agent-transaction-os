"""Independent per-world multiset interpreter and certificate verifier.

ARCHITECTURAL INVARIANT (Spec §5.1):
This package MUST NEVER import `kernel` or `runtime`. It verifies plans,
conditional policy trees, and UNSAT_BOUNDED refutation DAGs using direct
per-world integer counting over target effects.
"""

from .interpreter import VerificationResult, check_fixed_plan_per_world, verify_certificate

__all__ = [
    "VerificationResult",
    "check_fixed_plan_per_world",
    "verify_certificate",
]
