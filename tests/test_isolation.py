"""AST-level enforcement of Spec §5.1 architectural separation bans."""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _imported_top_packages(py_dir: Path) -> set[str]:
    found: set[str] = set()
    for py_file in py_dir.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                found.add(node.module.split(".")[0])
    return found


def test_verifier_never_imports_kernel_or_runtime() -> None:
    imports = _imported_top_packages(REPO_ROOT / "verifier")
    assert "kernel" not in imports, f"verifier imported kernel: {imports}"
    assert "runtime" not in imports, f"verifier imported runtime: {imports}"
    assert "fixtures" not in imports, f"verifier imported fixtures: {imports}"


def test_kernel_never_imports_fixtures_truth() -> None:
    kernel_dir = REPO_ROOT / "kernel"
    if any(kernel_dir.glob("*.py")):
        imports = _imported_top_packages(kernel_dir)
        assert "fixtures" not in imports, f"kernel imported fixtures: {imports}"
