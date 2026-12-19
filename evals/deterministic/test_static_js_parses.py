"""DETERMINISTIC EVAL — the dashboard's JavaScript actually parses.

Written the moment it was needed. A `title=` attribute added to a button
contained the word waku wrapped in backticks, inside a template literal:

    title="... the `waku` partition is never named ..."

The backticks closed the template literal early and the file stopped parsing.
Not the button, not the panel — the WHOLE file. Every view compare.js renders
went blank, and the only symptom was a page that looked like it had not
reloaded. It cost a full round of "is the browser caching?" before anyone
checked the console.

Python has ruff and 580 tests standing between a typo and a broken dashboard.
The JavaScript, which is most of what a user actually touches, had nothing.
`node --check` is a syntax check and no more — it will not catch a wrong
selector or a bad fetch — but this class of bug turns the entire page off,
which is the loudest possible failure for the cheapest possible test.

Skips when node is absent rather than failing: a contributor without node
should still get a green suite, and CI has it.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess

import pytest

JS_DIR = pathlib.Path(__file__).resolve().parents[2] / "waku" / "ops" / "static" / "js"
SCRIPTS = sorted(JS_DIR.glob("*.js"))


def test_there_are_scripts_to_check():
    """A guard whose glob silently matches nothing passes forever and protects
    nothing. If the frontend moves, this fails and says so."""
    assert SCRIPTS, f"no .js found under {JS_DIR} — did the frontend move?"


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
@pytest.mark.parametrize("script", SCRIPTS, ids=[s.name for s in SCRIPTS])
def test_every_dashboard_script_parses(script: pathlib.Path):
    result = subprocess.run(  # noqa: S603 — fixed argv, path from our own glob
        [shutil.which("node"), "--check", str(script)],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, (
        f"{script.name} does not parse — the dashboard will render nothing.\n"
        f"{result.stderr.strip()}"
    )


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_model_race_can_restore_and_use_a_pinned_referee():
    script = """
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(process.argv[1], "utf8");
const values = new Map();
const spec = "local:gateway-model:v2";
let request;
const context = vm.createContext({
    VIEWS: {},
    editing: false,
    render() {},
    localStorage: {
        getItem(key) { return values.get(key) ?? null; },
        setItem(key, value) { values.set(key, value); },
    },
    postJSON(path, payload) {
        request = {path, payload};
        return {runs: [], aggregate: []};
    },
});
vm.runInContext(source, context);
assert.equal(vm.runInContext(
    'judgeOptions([{provider: "local", model: "gateway-model:v2"}])'
    + '.get("local:gateway-model:v2")', context), "gateway-model:v2 (local)");
vm.runInContext(`setJudgeModel("${spec}")`, context);

const reloaded = vm.createContext({...context, VIEWS: {}});
vm.runInContext(source, reloaded);
vm.runInContext("regradeCompare()", reloaded).then(() => {
    assert.equal(request.path, "/api/compare/regrade");
    assert.equal(request.payload.judge_model, spec);
});
"""
    result = subprocess.run(  # noqa: S603 — fixed argv and local test script
        [shutil.which("node"), "-e", script, str(JS_DIR / "compare.js")],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
