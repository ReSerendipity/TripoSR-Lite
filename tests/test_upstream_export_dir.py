"""Contract test: upstream ``run.py`` must prepare per-image output dirs unconditionally.

Regression for the ``--no-remove-bg`` path: the upstream script used to create
``output_dir/<i>/`` only inside the ``else`` branch (background removal enabled),
while mesh/texture/render export always writes into that directory. This test
pins the structural fix without requiring GPU or model weights.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

RUN_PY = (
    Path(__file__).resolve().parents[1]
    / "external"
    / "TripoSR"
    / "run.py"
)
requires_upstream = pytest.mark.skipif(
    not RUN_PY.is_file(), reason="external/TripoSR 第三方检出不入库"
)


def _image_loop(tree: ast.Module) -> ast.For:
    for node in ast.walk(tree):
        if not isinstance(node, ast.For):
            continue
        target = node.target
        names = (
            [elt.id for elt in target.elts if isinstance(elt, ast.Name)]
            if isinstance(target, ast.Tuple)
            else [target.id] if isinstance(target, ast.Name) else []
        )
        if "i" in names and "image_path" in names:
            return node
    raise AssertionError("for i, image_path in ... loop not found in run.py")


@requires_upstream
def test_per_image_dir_created_before_no_remove_bg_branch() -> None:
    tree = ast.parse(RUN_PY.read_text(encoding="utf-8"))
    loop = _image_loop(tree)

    mkdir_positions: list[int] = []
    for index, statement in enumerate(loop.body):
        for node in ast.walk(statement):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute) or func.attr != "makedirs":
                continue
            if not isinstance(func.value, ast.Name) or func.value.id != "os":
                continue
            mkdir_positions.append(index)

    assert mkdir_positions, "output_dir/<i>/ must be created inside the image loop"

    # The makedirs call must be a top-level statement of the loop body, before
    # the ``if args.no_remove_bg:`` branch that skips the old creation site.
    branch_index = next(
        index
        for index, statement in enumerate(loop.body)
        if isinstance(statement, ast.If)
        and isinstance(statement.test, ast.Attribute)
        and statement.test.attr == "no_remove_bg"
    )
    assert any(pos < branch_index for pos in mkdir_positions), (
        "per-image output dir must be created before the no_remove_bg branch"
    )


@requires_upstream
def test_no_remove_bg_branch_has_no_own_makedirs() -> None:
    """Guard against reintroducing the branch-local creation that caused the bug."""
    tree = ast.parse(RUN_PY.read_text(encoding="utf-8"))
    loop = _image_loop(tree)
    branch = next(
        statement
        for statement in loop.body
        if isinstance(statement, ast.If)
        and isinstance(statement.test, ast.Attribute)
        and statement.test.attr == "no_remove_bg"
    )
    for node in ast.walk(branch):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            assert node.func.attr != "makedirs", (
                "branch-local makedirs reintroduces the --no-remove-bg export bug"
            )
