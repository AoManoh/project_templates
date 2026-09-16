#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

__version__ = "1.0.0"

JOB_HEADER = (
    "你是由主 Agent 分配单项开发作业的 Devin 子进程。只在当前 worktree 中完成给定任务；"
    "可以修改任务范围内的文件并运行已授权验证，但不得创建 Git commit、push、创建子代理、"
    "切换或修改其他 worktree，也不得扩大业务范围。完成后只汇报实际改动、验证结果、失败和未完成项。\n\n"
)
TASK_MARKER = "--- 以下为当前作业特有内容 ---\n"


def positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("必须大于 0")
    return parsed


def ensure_empty_output(path: Path) -> None:
    if path.exists() and any(path.iterdir()):
        raise SystemExit(f"输出目录不是空目录: {path}")
    path.mkdir(parents=True, exist_ok=True)


def run_checked(
    runner: Callable[..., Any], command: list[str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    result = runner(
        command,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        raise SystemExit(
            f"命令失败 ({result.returncode}): {' '.join(command)}\n{(result.stderr or '').strip()}"
        )
    return result


def git_value(
    runner: Callable[..., Any], workdir: Path, *arguments: str
) -> str:
    result = run_checked(runner, ["git", *arguments], workdir)
    return (result.stdout or "").rstrip("\r\n")


def list_sessions(
    runner: Callable[..., Any], cwd: Path
) -> list[dict[str, Any]]:
    result = run_checked(runner, ["devin", "list", "--format", "json"], cwd)
    payload = json.loads(result.stdout or "[]")
    if not isinstance(payload, list):
        raise SystemExit("devin list 未返回 JSON 数组")
    return [record for record in payload if isinstance(record, dict)]


def canonical_path(value: str | Path) -> str:
    return str(Path(value).expanduser().resolve())


def build_prompt(common_text: str, task_text: str) -> tuple[str, str, str]:
    prefix = JOB_HEADER + common_text.rstrip() + "\n\n" + TASK_MARKER
    prompt = prefix + task_text.strip() + "\n"
    prefix_hash = hashlib.sha256(prefix.encode("utf-8")).hexdigest()
    return prefix, prompt, prefix_hash


def changed_paths(status_text: str) -> list[str]:
    paths: list[str] = []
    for line in status_text.splitlines():
        if len(line) >= 4:
            paths.append(line[3:])
    return paths


def identify_new_sessions(
    before: list[dict[str, Any]],
    after: list[dict[str, Any]],
    workdir: Path,
) -> list[str]:
    before_ids = {str(record.get("id")) for record in before if record.get("id")}
    expected_workdir = canonical_path(workdir)
    matches: list[str] = []
    for record in after:
        session_id = record.get("id")
        record_workdir = record.get("working_directory")
        if not session_id or not record_workdir or str(session_id) in before_ids:
            continue
        if canonical_path(str(record_workdir)) == expected_workdir:
            matches.append(str(session_id))
    return list(dict.fromkeys(matches))


def cmd_run(
    args: argparse.Namespace,
    runner: Callable[..., Any] = subprocess.run,
) -> int:
    started = time.monotonic()
    started_at = datetime.now().isoformat(timespec="seconds")
    workdir = Path(args.workdir).expanduser().resolve()
    if not workdir.is_dir():
        raise SystemExit(f"workdir 不存在: {workdir}")
    git_root = canonical_path(git_value(runner, workdir, "rev-parse", "--show-toplevel"))
    if git_root != str(workdir):
        raise SystemExit(f"workdir 必须是 Git worktree 根目录: {git_root}")
    baseline_oid = git_value(runner, workdir, "rev-parse", "HEAD")
    initial_status = git_value(
        runner, workdir, "status", "--porcelain=v1", "--untracked-files=all"
    )
    if initial_status:
        raise SystemExit("development-job 要求 clean worktree")
    sessions_before = list_sessions(runner, workdir)
    out_dir = Path(args.out_dir).expanduser().resolve()
    try:
        out_dir.relative_to(workdir)
    except ValueError:
        pass
    else:
        raise SystemExit("out-dir 必须位于 development-job worktree 之外")
    ensure_empty_output(out_dir)
    common_text = Path(args.common_file).read_text(encoding="utf-8")
    task_text = Path(args.task_file).read_text(encoding="utf-8")
    _, prompt, prefix_hash = build_prompt(common_text, task_text)
    prompt_path = out_dir / "prompt.md"
    prompt_path.write_text(prompt, encoding="utf-8", newline="\n")
    command = [
        "devin",
        "--model",
        args.model,
        "--permission-mode",
        args.permission_mode,
        "--respect-workspace-trust",
        args.respect_workspace_trust,
        "--prompt-file",
        str(prompt_path),
        "-p",
    ]
    stdout = ""
    stderr = ""
    process_exit_code = 0
    try:
        result = runner(
            command,
            cwd=str(workdir),
            capture_output=True,
            text=True,
            timeout=args.timeout,
        )
        process_exit_code = int(result.returncode)
        stdout = result.stdout or ""
        stderr = result.stderr or ""
    except subprocess.TimeoutExpired as exc:
        process_exit_code = 124
        stdout = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else exc.stdout or ""
        )
        stderr = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else exc.stderr or ""
        )
    (out_dir / "stdout.txt").write_text(stdout, encoding="utf-8", newline="\n")
    (out_dir / "stderr.txt").write_text(stderr, encoding="utf-8", newline="\n")
    final_oid = git_value(runner, workdir, "rev-parse", "HEAD")
    final_status = git_value(
        runner, workdir, "status", "--porcelain=v1", "--untracked-files=all"
    )
    sessions_after = list_sessions(runner, workdir)
    session_ids = identify_new_sessions(sessions_before, sessions_after, workdir)
    failures: list[str] = []
    if process_exit_code != 0:
        failures.append("DEVIN_PROCESS_FAILED")
    if final_oid != baseline_oid:
        failures.append("CHILD_CREATED_COMMIT")
    if len(session_ids) != 1:
        failures.append("SESSION_ID_AMBIGUOUS")
    run_id = datetime.now().strftime("%Y%m%dT%H%M%S") + f"-{os.getpid()}"
    record = {
        "tool": "devin_job",
        "version": __version__,
        "run_id": run_id,
        "model": args.model,
        "permission_mode": args.permission_mode,
        "workdir": str(workdir),
        "baseline_oid": baseline_oid,
        "final_oid": final_oid,
        "changed_paths": changed_paths(final_status),
        "process_exit_code": process_exit_code,
        "prompt_prefix_sha256": prefix_hash,
        "session_ids": session_ids,
        "status": "ok" if not failures else "failed",
        "failure_codes": failures,
        "started_at": started_at,
        "finished_at": datetime.now().isoformat(timespec="seconds"),
        "elapsed_s": round(time.monotonic() - started, 3),
    }
    (out_dir / "run.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(json.dumps(record, ensure_ascii=False))
    return 0 if not failures else 5


def cmd_cleanup(
    args: argparse.Namespace,
    runner: Callable[..., Any] = subprocess.run,
) -> int:
    out_dir = Path(args.out_dir).expanduser().resolve()
    run_path = out_dir / "run.json"
    if not run_path.exists():
        raise SystemExit("缺少 run.json")
    record = json.loads(run_path.read_text(encoding="utf-8"))
    if args.confirm_run_id != record.get("run_id"):
        raise SystemExit("confirm-run-id 与运行记录不一致")
    session_ids = [str(value) for value in record.get("session_ids") or []]
    if not session_ids:
        raise SystemExit("运行记录中没有可回收 session")
    results: list[dict[str, Any]] = []
    for session_id in session_ids:
        try:
            result = runner(
                ["devin", "rm", session_id, "--force"],
                cwd=record.get("workdir"),
                capture_output=True,
                text=True,
                timeout=60,
            )
            results.append(
                {
                    "session_id": session_id,
                    "deleted": result.returncode == 0,
                    "returncode": result.returncode,
                    "stderr": (result.stderr or "")[:300],
                }
            )
        except Exception as exc:
            results.append(
                {"session_id": session_id, "deleted": False, "error": repr(exc)[:300]}
            )
    listed = runner(
        ["devin", "list", "--format", "json"],
        cwd=record.get("workdir"),
        capture_output=True,
        text=True,
        timeout=60,
    )
    remaining: set[str] = set()
    if listed.returncode == 0:
        remaining = {
            str(item.get("id"))
            for item in json.loads(listed.stdout or "[]")
            if item.get("id")
        }
    for result in results:
        result["verified_absent"] = (
            result["session_id"] not in remaining if listed.returncode == 0 else None
        )
    cleanup = {
        "run_id": record["run_id"],
        "session_ids": session_ids,
        "results": results,
        "list_returncode": listed.returncode,
        "finished_at": datetime.now().isoformat(timespec="seconds"),
    }
    (out_dir / "cleanup.json").write_text(
        json.dumps(cleanup, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(json.dumps(cleanup, ensure_ascii=False))
    return 0 if all(
        result.get("deleted") and result.get("verified_absent") for result in results
    ) else 4


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Devin development-job 子进程包装器")
    subparsers = parser.add_subparsers(dest="command", required=True)
    run = subparsers.add_parser("run")
    run.add_argument("--model", required=True)
    run.add_argument("--workdir", required=True)
    run.add_argument("--common-file", required=True)
    run.add_argument("--task-file", required=True)
    run.add_argument("--out-dir", required=True)
    run.add_argument("--permission-mode", required=True)
    run.add_argument(
        "--respect-workspace-trust", choices=("true", "false"), default="true"
    )
    run.add_argument("--timeout", type=positive_float, default=1800.0)
    cleanup = subparsers.add_parser("cleanup")
    cleanup.add_argument("--out-dir", required=True)
    cleanup.add_argument("--confirm-run-id", required=True)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "run":
        return cmd_run(args)
    if args.command == "cleanup":
        return cmd_cleanup(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
