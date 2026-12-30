"""Offline coverage for batch imports, reference isolation and report metrics."""

import shutil
import subprocess
from pathlib import Path

import pytest

from waku.ops import batch_eval as batch


def test_excel_input_contract():
    pytest.importorskip("openpyxl")
    data = batch.workbook_bytes({"Cases": [batch.HEADERS, ["=1-1", 0, ""]]})
    assert batch.read_cases(data) == [{"row": 2, "question": "=1-1", "reference": "0", "rule": ""}]
    with pytest.raises(ValueError, match="参考答案"):
        batch.read_cases(batch.workbook_bytes({"Cases": [["评测用例", "参考回答", "评分标准"]]}))
    with pytest.raises(ValueError, match="Row 2"):
        batch.read_cases(batch.workbook_bytes({"Cases": [batch.HEADERS, ["Question", "", ""]]}))


def test_answer_and_judge_are_separate(monkeypatch):
    calls = []
    responses = iter(["Paris", "", '{"score":10,"correct":true,"reason":"Matches."}'])

    def fake(spec, prompt, system, limit):
        calls.append((spec, prompt))
        return {"reply": next(responses), "tokens": 10, "cost": 0.001}

    monkeypatch.setattr(batch, "call_model", fake)
    case = {"model": "local:a", "judge": "local:b", "question": "Capital of France?",
            "reference": "Paris", "rule": "", "rubric": "Factual correctness"}
    answer = batch.batch_action({**case, "action": "answer"})
    assert calls == [("local:a", case["question"])]
    grade = batch.batch_action({**case, "action": "grade", "reply": answer["reply"]})
    assert grade["score"] == 10 and grade["correct"] and grade["judge_tokens"] == 20
    assert calls[1][0] == "local:b" and "Factual correctness" in calls[1][1]


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_batch_metrics_exclude_missing_grades():
    script = Path(batch.__file__).parent / "static/js/batch.js"
    check = """
const assert = require("node:assert/strict");
assert.equal(batchRubric({rule:"Case only"}, "  "), "");
assert.equal(batchRubric({rule:""}, " Custom "), "Custom");
assert.match(batchRubric({rule:" "}, ""), /correctness .6 points/);
const run = {models:["a"], repeats:2, cases:[{},{}], threshold:7, rows:[
  {model:"a",index:0,row:2,score:10,correct:true,reply:"x",seconds:1},
  {model:"a",index:0,row:2,score:0,correct:false,reply:"y",seconds:3},
  {model:"a",index:1,row:3,error:"Failed"},
  {model:"a",index:1,row:3,error:"Failed"},
]};
const s = batchSummary(run)[0];
assert.equal(s.average, 5);
assert.equal(s.seconds, 2);
assert.equal(s.accuracy, .5);
assert.equal(s.coverage, .5);
assert.equal(s.stability, 0);
assert.equal(batchSheets(run)["Bad Cases"].length, 4);
"""
    subprocess.run([shutil.which("node"), "-e", script.read_text(encoding="utf-8") + check], check=True, timeout=10)
