from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import devin_job


class FakeRunner:
    def __init__(
        self,
        workdir: Path,
        final_oid="base-oid",
        initial_status="",
        final_status=" M src/service.py\n?? tests/test_service.py",
        session_count=1,
        process_returncode=0,
    ):
        self.workdir = workdir.resolve()
        self.baseline_oid = "base-oid"
        self.final_oid = final_oid
        self.initial_status = initial_status
        self.final_status = final_status
        self.session_count = session_count
        self.process_returncode = process_returncode
        self.devin_ran = False
        self.calls: list[list[str]] = []
        self.remaining_sessions = {
            f"child-{index}" for index in range(1, session_count + 1)
        }

    def result(self, command, returncode=0, stdout="", stderr=""):
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        if command[:3] == ["git", "rev-parse", "--show-toplevel"]:
            return self.result(command, stdout=str(self.workdir) + "\n")
        if command[:3] == ["git", "rev-parse", "HEAD"]:
            oid = self.final_oid if self.devin_ran else self.baseline_oid
            return self.result(command, stdout=oid + "\n")
        if command[:2] == ["git", "status"]:
            status = self.final_status if self.devin_ran else self.initial_status
            return self.result(command, stdout=status)
        if command[:3] == ["devin", "list", "--format"]:
            records = []
            if self.devin_ran:
                records = [
                    {
                        "id": session_id,
                        "working_directory": str(self.workdir),
                        "title": "child job",
                    }
                    for session_id in sorted(self.remaining_sessions)
                ]
            return self.result(command, stdout=json.dumps(records))
        if command[:2] == ["devin", "rm"]:
            self.remaining_sessions.discard(command[2])
            return self.result(command)
        if command and command[0] == "devin":
            self.devin_ran = True
            return self.result(
                command,
                returncode=self.process_returncode,
                stdout="child summary\n",
                stderr="" if self.process_returncode == 0 else "child failed\n",
            )
        raise AssertionError(f"unexpected command: {command}")


class DevelopmentJobTests(unittest.TestCase):
    def make_args(self, root: Path, runner: FakeRunner):
        common = root / "common.md"
        task = root / "task.md"
        common.write_text("遵循项目规范并完成验证。", encoding="utf-8")
        task.write_text("修改服务并补充测试。", encoding="utf-8")
        return devin_job.build_parser().parse_args(
            [
                "run",
                "--model",
                "fake-model",
                "--workdir",
                str(runner.workdir),
                "--common-file",
                str(common),
                "--task-file",
                str(task),
                "--out-dir",
                str(root / "out"),
                "--permission-mode",
                "accept-edits",
                "--timeout",
                "60",
            ]
        )

    def run_silently(self, args, runner):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return devin_job.cmd_run(args, runner=runner)

    def test_job_records_changes_and_unique_session_without_committing(self):
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            workdir = root / "worktree"
            workdir.mkdir()
            runner = FakeRunner(workdir)
            args = self.make_args(root, runner)
            self.assertEqual(self.run_silently(args, runner), 0)
            record = json.loads((root / "out" / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(record["status"], "ok")
            self.assertEqual(record["session_ids"], ["child-1"])
            self.assertEqual(record["baseline_oid"], record["final_oid"])
            self.assertEqual(
                record["changed_paths"], ["src/service.py", "tests/test_service.py"]
            )
            devin_command = next(
                command
                for command in runner.calls
                if command and command[0] == "devin" and "--model" in command
            )
            self.assertIn("--prompt-file", devin_command)
            self.assertEqual(devin_command[-1], "-p")

    def test_child_commit_is_reported_without_rewriting_history(self):
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            workdir = root / "worktree"
            workdir.mkdir()
            runner = FakeRunner(workdir, final_oid="child-commit")
            args = self.make_args(root, runner)
            self.assertEqual(self.run_silently(args, runner), 5)
            record = json.loads((root / "out" / "run.json").read_text(encoding="utf-8"))
            self.assertIn("CHILD_CREATED_COMMIT", record["failure_codes"])
            self.assertFalse(
                any(command[:2] in (["git", "reset"], ["git", "revert"]) for command in runner.calls)
            )

    def test_ambiguous_session_is_reported(self):
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            workdir = root / "worktree"
            workdir.mkdir()
            runner = FakeRunner(workdir, session_count=2)
            args = self.make_args(root, runner)
            self.assertEqual(self.run_silently(args, runner), 5)
            record = json.loads((root / "out" / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(record["session_ids"], ["child-1", "child-2"])
            self.assertIn("SESSION_ID_AMBIGUOUS", record["failure_codes"])

    def test_dirty_worktree_is_rejected_before_devin_starts(self):
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            workdir = root / "worktree"
            workdir.mkdir()
            runner = FakeRunner(workdir, initial_status=" M existing.py")
            args = self.make_args(root, runner)
            with self.assertRaisesRegex(SystemExit, "clean worktree"):
                self.run_silently(args, runner)
            self.assertFalse(runner.devin_ran)

    def test_output_directory_inside_worktree_is_rejected(self):
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            workdir = root / "worktree"
            workdir.mkdir()
            runner = FakeRunner(workdir)
            args = self.make_args(root, runner)
            args.out_dir = str(workdir / "run-output")
            with self.assertRaisesRegex(SystemExit, "worktree 之外"):
                self.run_silently(args, runner)
            self.assertFalse(runner.devin_ran)

    def test_same_common_text_produces_same_prefix_hash(self):
        _, first_prompt, first_hash = devin_job.build_prompt("共同规则", "任务一")
        _, second_prompt, second_hash = devin_job.build_prompt("共同规则", "任务二")
        self.assertEqual(first_hash, second_hash)
        self.assertNotEqual(first_prompt, second_prompt)
        self.assertTrue(first_prompt.startswith(devin_job.JOB_HEADER))

    def test_cleanup_deletes_only_run_sessions(self):
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            workdir = root / "worktree"
            workdir.mkdir()
            runner = FakeRunner(workdir)
            args = self.make_args(root, runner)
            self.assertEqual(self.run_silently(args, runner), 0)
            record = json.loads((root / "out" / "run.json").read_text(encoding="utf-8"))
            cleanup_args = devin_job.build_parser().parse_args(
                [
                    "cleanup",
                    "--out-dir",
                    str(root / "out"),
                    "--confirm-run-id",
                    record["run_id"],
                ]
            )
            with contextlib.redirect_stdout(io.StringIO()):
                code = devin_job.cmd_cleanup(cleanup_args, runner=runner)
            self.assertEqual(code, 0)
            rm_calls = [command for command in runner.calls if command[:2] == ["devin", "rm"]]
            self.assertEqual(rm_calls, [["devin", "rm", "child-1", "--force"]])


if __name__ == "__main__":
    unittest.main()
