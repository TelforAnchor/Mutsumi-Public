"""从真实处理路径触发诊断，不调用模型、TTS或QQ。"""
import json
from types import SimpleNamespace

import pytest
from test_pipeline import FakeSender, _message, _pipeline

from app.llm.client import ChatResult
from app.llm.diagnostics import ReplyDiagnostics


def records(pipeline):
    return [json.loads(line) for line in pipeline.diagnostics.path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize(("script", "code"), [
    (["{}", "{}"], "empty_recovery_exhausted"),
    (["{}", '{"text":"我是一个AI。"}'], "ooc_repair_budget_exhausted"),
    (['{"text":"我是一个AI。"}', '{"text":"我是一个AI。"}'], "ooc_repair_rejected"),
])
async def test_failure_has_exact_terminal_code(tmp_path, script, code):
    pipeline, models, sender = _pipeline(tmp_path, script)
    await pipeline.handle(_message())
    rows = records(pipeline)
    assert rows[0]["event"] == "start"
    assert rows[0]["trace_id"] == rows[-1]["trace_id"]
    last = rows[-1]
    assert last["outcome"] == "failed" and last["failure_code"] == code
    assert last["responses"] and last["candidates"]
    assert last["events"][-1]["stage"] == "failure_notice_result"
    assert last["elapsed_ms"] >= 0
    assert len(models.calls) == 2
    assert len(sender.sent) == 1 and sender.sent[0][1] == "（沉默）......"


async def test_final_dedup_preserves_both_sides_for_replay(tmp_path):
    pipeline, _, _ = _pipeline(tmp_path, ['{"text":"（抬起手）今天已经说过这句完整的长句。"}'])
    pipeline.history.append("private:100", "assistant", "（低下头）今天已经说过这句完整的长句。")
    await pipeline.handle(_message())
    last = records(pipeline)[-1]
    assert last["failure_code"] == "final_dedup_empty"
    assert last["recent_assistant"][0]["text"] == "（低下头）今天已经说过这句完整的长句。"
    before = next(c for c in last["candidates"] if c["stage"] == "before_finalize")
    assert before["text"]["text"] == "今天已经说过这句完整的长句。"
    assert before["action"]["text"] == "抬起手"


async def test_exception_keeps_stage_and_redacts_key(tmp_path):
    pipeline, models, _ = _pipeline(tmp_path, [])

    async def broken(*args, **kwargs):
        raise RuntimeError("Bearer secret_credential sk-abcdefghijk")

    models.chat = broken
    await pipeline.handle(_message())
    content = pipeline.diagnostics.path.read_text(encoding="utf-8")
    last = records(pipeline)[-1]
    assert last["failure_code"] == "pipeline_exception"
    failure = next(e for e in last["events"] if e["stage"] == "terminal_failure")
    assert failure["previous_stage"] == "primary_model_start"
    assert "secret_credential" not in content and "sk-abcdefghijk" not in content


async def test_success_has_summary_without_body_or_reasoning(tmp_path):
    pipeline, _, sender = _pipeline(tmp_path, ['{"text":"正文私密标记，已听到。"}'], reasoning=["推理私密标记"])
    await pipeline.handle(_message("用户私密标记"))
    content = pipeline.diagnostics.path.read_text(encoding="utf-8")
    last = records(pipeline)[-1]
    assert last["outcome"] == "complete" and not last["failure_code"]
    assert "responses" not in last and "candidates" not in last
    assert all(marker not in content for marker in ["正文私密标记", "用户私密标记", "推理私密标记"])
    assert sender.sent


async def test_plaintext_metadata_is_observed_without_changing_send(tmp_path):
    raw = "嗯。\nAffection_signal: 1"
    pipeline, _, sender = _pipeline(tmp_path, [raw])
    await pipeline.handle(_message())
    last = records(pipeline)[-1]
    assert last["outcome"] == "complete" and last["anomalies"] == ["visible_metadata_removed"]
    assert last["responses"][0]["content"]["text"] == raw
    assert "Affection_signal: 1" not in sender.sent[0][1]


@pytest.mark.parametrize("raw", ['{"text":"嗯，听到了。"}', "[PASS]"])
async def test_disabled_and_enabled_do_not_change_behavior(tmp_path, raw, monkeypatch):
    enabled, em, es = _pipeline(tmp_path / "on", [raw])
    disabled, dm, ds = _pipeline(tmp_path / "off", [raw])
    disabled.settings.reply_diagnostics_enabled = False
    moment = enabled.clock.now()
    monkeypatch.setattr(enabled.clock, "now", lambda: moment)
    monkeypatch.setattr(disabled.clock, "now", lambda: moment)
    await enabled.handle(_message())
    await disabled.handle(_message())
    assert es.sent == ds.sent and em.calls == dm.calls
    assert enabled.history.recent("private:100") == disabled.history.recent("private:100")
    assert not disabled.diagnostics.path.exists()
    assert records(enabled)[-1]["outcome"] == ("silent" if raw == "[PASS]" else "complete")


async def test_file_error_cannot_break_chat(tmp_path):
    pipeline, _, sender = _pipeline(tmp_path, ['{"text":"嗯，听到了。"}'])
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x")
    pipeline.diagnostics.path = blocker / "trace.jsonl"
    await pipeline.handle(_message())
    assert sender.sent and pipeline.diagnostics.snapshot()["writeError"]


async def test_delivery_failure_is_distinct(tmp_path):
    pipeline, _, _ = _pipeline(tmp_path, ['{"text":"嗯，听到了。"}'], sender=FakeSender(allow=False))
    await pipeline.handle(_message())
    assert records(pipeline)[-1]["failure_code"] == "delivery_failed"


def test_limits_rotation_and_midturn_disable(tmp_path):
    settings = SimpleNamespace(data_dir=tmp_path, reply_diagnostics_enabled=True)
    diag = ReplyDiagnostics(settings)
    trace = diag.start(conversation_id="private:test")
    diag._handler.maxBytes = 512
    trace.response("response", ChatResult(text="A" * 20000, model="fake", reasoning="never-save"))
    trace.fail("fixture")
    diag.finish(trace, outcome="failed")
    rows = [json.loads(line) for line in diag.path.read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["responses"][0]["content"]["truncated"]
    assert len(rows[-1]["responses"][0]["content"]["text"]) == 8192
    assert "never-save" not in diag.path.read_text(encoding="utf-8")
    assert diag.path.with_name(diag.path.name + ".1").exists()
    trace = diag.start(conversation_id="private:test")
    trace.response("response", ChatResult(text="do-not-save-after-disabled", model="fake"))
    settings.reply_diagnostics_enabled = False
    diag.finish(trace, outcome="failed")
    assert "do-not-save-after-disabled" not in diag.path.read_text(encoding="utf-8")
    diag.close()
