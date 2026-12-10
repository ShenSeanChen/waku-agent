"""DETERMINISTIC EVAL: the numbers and promises the docs make about the code.

The README sells the loop as about 95 lines, and waku/ops/README.md says the
loop does not depend on ops. Both were written once and the code kept moving.
Each test here fails when the code stops matching the sentence, so the fix
lands in the same PR as the change (hard rule 9).
"""

from __future__ import annotations

import ast
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOOP = ROOT / "waku" / "loop"
CLAIM = re.compile(r"~(\d+) lines of plain Python")


def _run_loop_body_lines() -> int:
    """Lines of run_loop after its signature and docstring: the part a reader
    steps through, which is what the docs count."""
    tree = ast.parse((LOOP / "agent.py").read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "run_loop")
    body = fn.body[1:] if ast.get_docstring(fn) else fn.body
    return fn.end_lineno - body[0].lineno + 1


def test_the_loop_is_as_short_as_the_docs_say():
    actual = _run_loop_body_lines()
    for doc in (ROOT / "README.md", ROOT / "docs" / "tour.md"):
        text = doc.read_text(encoding="utf-8")
        claims = [int(n) for n in CLAIM.findall(text)]
        claims += [int(n) for n in re.findall(r"loop is ~(\d+) lines", text)]
        assert claims, f"{doc.name} no longer says how long the loop is"
        for claimed in claims:
            assert abs(actual - claimed) <= claimed * 0.1, (
                f"{doc.name} says the loop is ~{claimed} lines and run_loop's "
                f"body is {actual}. Change the number or shorten the loop."
            )


def test_the_loop_imports_nothing_from_ops():
    for path in LOOP.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.ImportFrom):
                # `from ..ops import x` inside waku/loop/ is waku.ops too.
                prefix = "waku." if node.level == 2 else ""
                names = [prefix + (node.module or "")]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            for name in names:
                assert not name.startswith("waku.ops"), (
                    f"{path.name} imports {name}. waku/ops/README.md says the "
                    "loop does not depend on ops."
                )


def test_evals_never_send_deepeval_telemetry():
    assert os.environ.get("DEEPEVAL_TELEMETRY_OPT_OUT") == "YES"
