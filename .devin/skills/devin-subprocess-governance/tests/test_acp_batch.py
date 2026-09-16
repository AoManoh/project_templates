from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
TESTS = Path(__file__).resolve().parent
for path in (str(SCRIPTS), str(TESTS)):
    if path not in sys.path:
        sys.path.insert(0, path)

import devin_acp
import devin_acp_batch as batch
from fake_acp import FakeAgentProc


class Spawner:
    def __init__(self, answers, **kwargs):
        self.answers = answers
        self.kwargs = kwargs
        self.processes: list[FakeAgentProc] = []
        self.lock = threading.Lock()

    def __call__(self, argv, **kwargs):
        with self.lock:
            index = len(self.processes) + 1
            values = {
                key: value(index) if callable(value) else value
                for key, value in self.kwargs.items()
            }
            process = FakeAgentProc(
                self.answers,
                session_id=f"fake-{index}",
                **values,
            )
            self.processes.append(process)
            return process


def json_answer(incoming: str) -> str:
    import re

    ids = re.findall(r"【条目 ([^】]+)】", incoming)
    if len(ids) > 1:
        return json.dumps(
            [{"id": item_id, "label": "ok"} for item_id in ids],
            ensure_ascii=False,
        )
    return json.dumps(
        {"id": ids[0] if ids else "unknown", "label": "ok"},
        ensure_ascii=False,
    )


class AcpSessionTests(unittest.TestCase):
    def test_one_session_uses_one_prompt_for_multiple_answers(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAgentProc(lambda incoming: f"ANSWER<{incoming[-4:]}>")
            session = devin_acp.AcpSession(
                "fake", Path(directory), popen=lambda *args, **kwargs: fake
            )
            self.assertEqual(session.start(), "fake-1")
            queue = iter(["第二条", "第三条"])
            segments, tail, _ = session.run_chain(
                "第一条", lambda segment: next(queue, None)
            )
            self.assertEqual(len(segments), 3)
            self.assertEqual(tail.text, "DONE")
            self.assertEqual(session.prompts_sent, 1)
            self.assertEqual(
                sum(
                    1
                    for message in fake.received
                    if message.get("method") == "session/prompt"
                ),
                1,
            )
            self.assertTrue(all(segment.usage["cached_tokens"] == 600 for segment in segments))
            with self.assertRaises(devin_acp.AcpError):
                session.run_chain("再次调用", lambda segment: None)
            session.close()

    def test_rejected_ask_mode_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeAgentProc(lambda incoming: "ANSWER", mode_error=True)
            session = devin_acp.AcpSession(
                "fake", Path(directory), popen=lambda *args, **kwargs: fake
            )
            with self.assertRaisesRegex(devin_acp.AcpError, "set_mode ask"):
                session.start()
            session.close()

    def test_long_elicitation_is_split_without_changing_content(self):
        text = "矿山企业应建立责任制。" * 1000
        parts = devin_acp.split_for_elicitation(text, max_bytes=2000)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part.encode("utf-8")) <= 2000 for part in parts))
        rebuilt = "".join(part.split("】\n", 1)[1] for part in parts)
        self.assertEqual(rebuilt, text)


class ValidationTests(unittest.TestCase):
    def test_array_requires_exact_ids_and_keys(self):
        valid = json.dumps(
            [{"id": "a", "label": "x"}, {"id": "b", "label": "y"}]
        )
        _, problems = batch.validate_output(valid, True, ["a", "b"], ["label"])
        self.assertEqual(problems, [])
        invalid = json.dumps(
            [{"id": "a", "label": "x"}, {"id": "a"}, {"id": "c", "label": "z"}]
        )
        _, problems = batch.validate_output(invalid, True, ["a", "b"], ["label"])
        self.assertTrue(any("重复 id" in problem for problem in problems))
        self.assertTrue(any("缺少条目: b" in problem for problem in problems))
        self.assertTrue(any("额外条目: c" in problem for problem in problems))
        self.assertTrue(any("缺少字段: label" in problem for problem in problems))

    def test_conversation_estimate_accounts_for_workers(self):
        self.assertEqual(batch.estimate_conversations(20, 10, 1, 1), 2)
        self.assertEqual(batch.estimate_conversations(20, 10, 4, 1), 4)
        self.assertEqual(batch.estimate_conversations(3, 10, 8, 1), 3)


class BatchRunnerTests(unittest.TestCase):
    def make_files(self, directory: Path, count: int) -> tuple[Path, Path]:
        items = directory / "items.jsonl"
        items.write_text(
            "\n".join(
                json.dumps({"id": f"item-{index}", "text": f"正文 {index}"})
                for index in range(1, count + 1)
            ),
            encoding="utf-8",
        )
        system = directory / "task.md"
        system.write_text("输出包含 id 和 label 的 JSON。", encoding="utf-8")
        return items, system

    def arguments(self, directory: Path, count: int, extra=()):
        items, system = self.make_files(directory, count)
        argv = [
            "run",
            "--model",
            "fake",
            "--items",
            str(items),
            "--system-file",
            str(system),
            "--out-dir",
            str(directory / "out"),
            "--max-conversations",
            "10",
            "--expect-json",
            "--require-keys",
            "id,label",
            *extra,
        ]
        return batch.build_parser().parse_args(argv)

    def run_silently(self, args, spawner):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return batch.cmd_run(args, popen=spawner)

    def read_jsonl(self, path: Path):
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_three_items_share_one_conversation_and_sessions_are_kept(self):
        with tempfile.TemporaryDirectory() as value:
            directory = Path(value)
            spawner = Spawner(json_answer)
            code = self.run_silently(self.arguments(directory, 3), spawner)
            self.assertEqual(code, 0)
            summary = json.loads((directory / "out" / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["conversations"], 1)
            self.assertEqual(summary["sessions_opened"], 1)
            self.assertEqual(summary["items_valid"], 3)
            self.assertEqual(summary["usage_tokens"]["cached_tokens"], 2400)
            self.assertEqual(len(spawner.processes), 1)
            prompts = [
                message
                for message in spawner.processes[0].received
                if message.get("method") == "session/prompt"
            ]
            self.assertEqual(len(prompts), 1)
            self.assertFalse((directory / "out" / "cleanup.json").exists())

    def test_concurrent_sessions_use_identical_prefix_hash(self):
        with tempfile.TemporaryDirectory() as value:
            directory = Path(value)
            spawner = Spawner(json_answer)
            args = self.arguments(
                directory,
                4,
                extra=("--workers", "2", "--session-turns", "1"),
            )
            code = self.run_silently(args, spawner)
            self.assertEqual(code, 0)
            sessions = self.read_jsonl(directory / "out" / "sessions.jsonl")
            self.assertEqual(len(sessions), 4)
            self.assertEqual(len({item["prompt_prefix_sha256"] for item in sessions}), 1)
            self.assertTrue(all(item["prompts_sent"] == 1 for item in sessions))
            first_prompts = [
                next(
                    message["params"]["prompt"][0]["text"]
                    for message in process.received
                    if message.get("method") == "session/prompt"
                )
                for process in spawner.processes
            ]
            prefixes = [prompt.split("【条目 ", 1)[0] for prompt in first_prompts]
            self.assertEqual(len(set(prefixes)), 1)

    def test_estimate_over_limit_does_not_start_acp(self):
        with tempfile.TemporaryDirectory() as value:
            directory = Path(value)
            spawner = Spawner(json_answer)
            args = self.arguments(
                directory,
                5,
                extra=("--session-turns", "2", "--max-conversations", "2"),
            )
            code = self.run_silently(args, spawner)
            self.assertEqual(code, 2)
            self.assertEqual(spawner.processes, [])
            self.assertFalse((directory / "out").exists())

    def test_runtime_limit_stops_context_driven_extra_sessions(self):
        with tempfile.TemporaryDirectory() as value:
            directory = Path(value)
            spawner = Spawner(json_answer)
            args = self.arguments(
                directory,
                3,
                extra=(
                    "--session-turns",
                    "3",
                    "--session-max-context-tokens",
                    "1",
                    "--max-conversations",
                    "2",
                ),
            )
            code = self.run_silently(args, spawner)
            self.assertEqual(code, 3)
            summary = json.loads((directory / "out" / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["estimated_conversations"], 1)
            self.assertEqual(summary["conversations"], 2)
            self.assertEqual(summary["sessions_opened"], 2)
            self.assertEqual(summary["items_done"], 2)
            self.assertEqual(summary["items_not_run"], ["item-3"])
            self.assertTrue(summary["stopped_by_conversation_cap"])

    def test_invalid_json_is_rewritten_in_same_conversation(self):
        with tempfile.TemporaryDirectory() as value:
            directory = Path(value)
            state = {"failed": False}

            def answer(incoming):
                if "【条目 item-2】" in incoming and not state["failed"]:
                    state["failed"] = True
                    return "not json"
                return json_answer(incoming)

            spawner = Spawner(answer)
            code = self.run_silently(self.arguments(directory, 3), spawner)
            self.assertEqual(code, 0)
            summary = json.loads((directory / "out" / "summary.json").read_text(encoding="utf-8"))
            outputs = self.read_jsonl(directory / "out" / "outputs.jsonl")
            second = next(item for item in outputs if item["id"] == "item-2")
            self.assertEqual(summary["conversations"], 1)
            self.assertTrue(second["valid"])
            self.assertEqual(second["attempts"], 2)

    def test_protocol_failure_retries_batch_in_new_session(self):
        with tempfile.TemporaryDirectory() as value:
            directory = Path(value)
            spawner = Spawner(
                json_answer,
                fail_once_on=lambda index: "【条目 item-2】" if index == 1 else None,
            )
            code = self.run_silently(self.arguments(directory, 3), spawner)
            self.assertEqual(code, 0)
            summary = json.loads((directory / "out" / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["conversations"], 2)
            self.assertEqual(summary["sessions_opened"], 2)
            self.assertEqual(summary["acp_retries"], 1)
            self.assertEqual(summary["items_valid"], 3)
            self.assertTrue(
                all(
                    sum(
                        1
                        for message in process.received
                        if message.get("method") == "session/prompt"
                    )
                    == 1
                    for process in spawner.processes
                )
            )

    def test_tool_call_marks_item_invalid_without_rewrite(self):
        with tempfile.TemporaryDirectory() as value:
            directory = Path(value)
            spawner = Spawner(json_answer, tool_call_on="【条目 item-2】")
            code = self.run_silently(self.arguments(directory, 2), spawner)
            self.assertEqual(code, 0)
            outputs = self.read_jsonl(directory / "out" / "outputs.jsonl")
            second = next(item for item in outputs if item["id"] == "item-2")
            self.assertFalse(second["valid"])
            self.assertEqual(second["failure_code"], "TOOL_POLICY_VIOLATION")
            self.assertEqual(second["attempts"], 1)

    def test_cleanup_deletes_only_recorded_sessions_and_verifies_absence(self):
        with tempfile.TemporaryDirectory() as value:
            directory = Path(value)
            spawner = Spawner(json_answer)
            self.assertEqual(self.run_silently(self.arguments(directory, 2), spawner), 0)
            summary = json.loads((directory / "out" / "summary.json").read_text(encoding="utf-8"))
            calls: list[list[str]] = []
            call_workdirs: list[str | None] = []

            def runner(command, **kwargs):
                calls.append(command)
                call_workdirs.append(kwargs.get("cwd"))
                if command[:2] == ["devin", "rm"]:
                    return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()
                return type(
                    "Result",
                    (),
                    {"returncode": 0, "stdout": "[]", "stderr": ""},
                )()

            cleanup_args = batch.build_parser().parse_args(
                [
                    "cleanup",
                    "--out-dir",
                    str(directory / "out"),
                    "--confirm-run-id",
                    summary["run_id"],
                ]
            )
            with contextlib.redirect_stdout(io.StringIO()):
                code = batch.cmd_cleanup(cleanup_args, runner=runner)
            self.assertEqual(code, 0)
            self.assertEqual(
                [command for command in calls if command[:2] == ["devin", "rm"]],
                [["devin", "rm", "fake-1", "--force"]],
            )
            expected_workdir = str((directory / "out" / "workdir").resolve())
            self.assertEqual(call_workdirs, [expected_workdir, expected_workdir])


if __name__ == "__main__":
    unittest.main()
