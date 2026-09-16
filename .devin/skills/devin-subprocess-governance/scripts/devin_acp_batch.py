#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

from devin_acp import AcpError, AcpSession, Segment
from devin_acp import __version__ as ACP_VERSION

__version__ = "1.0.0"

PROMPT_HEADER = (
    "你在一个空目录中处理批量推理条目。除 ask_user_question 外禁止使用任何工具，禁止读写文件、"
    "运行命令、联网或创建子代理。只根据收到的任务说明和条目输出答案。\n\n"
)
CHAIN_PROTOCOL = (
    "工作方式：每次只输出当前条目或当前批次的答案，不附加过程说明；随后必须调用 "
    "ask_user_question 询问“下一条？”。如果上一份答案未通过机械校验，下一次回答会要求重写同一条；"
    "收到“结束”时只回复 DONE 并停止。\n\n"
)
NEXT_PREFIX = "下一条。沿用本会话首轮的任务说明和输出契约；独立处理以下内容。\n\n"
REWRITE_PREFIX = "重写上一条答案。上一次输出的问题："
TRUNCATION_HINT = "请精简表述并确保输出结构完整。"
SEGMENT_TIMEOUT_S = 1500.0


@dataclass
class Batch:
    items: list[dict[str, Any]]
    acp_retries: int = 0
    format_attempt: int = 1
    receipt_ids: list[str] = field(default_factory=list)


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("必须是正整数")
    return parsed


def item_block(item: dict[str, Any]) -> str:
    return f"【条目 {item['id']}】\n{item['text']}"


def items_block(items: list[dict[str, Any]]) -> str:
    if len(items) == 1:
        return item_block(items[0])
    body = "\n\n".join(item_block(item) for item in items)
    return (
        f'本轮共 {len(items)} 条。输出一个 JSON 数组，每个元素对应一条并包含与输入一致的 "id"。\n\n'
        + body
    )


def strip_fences(text: str) -> str:
    stripped = text.strip()
    match = re.match(r"^```[a-zA-Z0-9_-]*\n(.*)\n```$", stripped, flags=re.S)
    return match.group(1).strip() if match else stripped


def parse_json_output(text: str, want_array: bool) -> Any:
    stripped = strip_fences(text)
    opener, closer = ("[", "]") if want_array else ("{", "}")
    start, end = stripped.find(opener), stripped.rfind(closer)
    if start < 0 or end < start:
        raise ValueError("输出中没有 JSON " + ("数组" if want_array else "对象"))
    return json.loads(stripped[start : end + 1])


def validate_output(
    text: str,
    expect_json: bool,
    expected_ids: list[str],
    require_keys: list[str],
) -> tuple[Any, list[str]]:
    if not text.strip():
        return None, ["空输出"]
    if not expect_json:
        return None, []
    want_array = len(expected_ids) > 1
    try:
        data = parse_json_output(text, want_array)
    except (ValueError, json.JSONDecodeError) as exc:
        return None, [f"JSON 解析失败: {str(exc)[:160]}"]
    problems: list[str] = []
    if want_array:
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            return data, ["应为对象数组"]
        output_ids = [str(item.get("id")) for item in data if "id" in item]
        if len(output_ids) != len(data):
            problems.append("数组元素缺少 id 字段")
        if len(set(output_ids)) != len(output_ids):
            problems.append("数组包含重复 id")
        missing_ids = sorted(set(expected_ids) - set(output_ids))
        extra_ids = sorted(set(output_ids) - set(expected_ids))
        if missing_ids:
            problems.append("缺少条目: " + ",".join(missing_ids))
        if extra_ids:
            problems.append("包含额外条目: " + ",".join(extra_ids))
        for item in data:
            missing_keys = [key for key in require_keys if key not in item]
            if missing_keys:
                problems.append(
                    f"条目 {item.get('id', '?')} 缺少字段: " + ",".join(missing_keys)
                )
    elif not isinstance(data, dict):
        problems.append("应为 JSON 对象")
    else:
        missing_keys = [key for key in require_keys if key not in data]
        if missing_keys:
            problems.append("缺少字段: " + ",".join(missing_keys))
    return data, problems


def estimate_conversations(
    item_count: int, session_turns: int, workers: int, batch_size: int
) -> int:
    turns = math.ceil(item_count / batch_size)
    if not turns:
        return 0
    return max(min(workers, turns), math.ceil(turns / session_turns))


class JsonlWriter:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def write(self, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")


class RunState:
    def __init__(
        self,
        args: argparse.Namespace,
        items: list[dict[str, Any]],
        system_text: str,
    ):
        self.args = args
        self.run_id = datetime.now().strftime("%Y%m%dT%H%M%S") + f"-{os.getpid()}"
        self.out_dir = Path(args.out_dir)
        self.raw_dir = self.out_dir / "raw"
        self.transcript_dir = self.out_dir / "transcripts"
        self.workdir = Path(args.workdir) if args.workdir else self.out_dir / "workdir"
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.transcript_dir.mkdir(parents=True, exist_ok=True)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.common_prefix = PROMPT_HEADER + CHAIN_PROTOCOL + system_text.rstrip() + "\n\n"
        self.prefix_hash = hashlib.sha256(self.common_prefix.encode("utf-8")).hexdigest()
        self.queue: deque[Batch] = deque(
            Batch(items[i : i + args.batch_size])
            for i in range(0, len(items), args.batch_size)
        )
        self.outputs = JsonlWriter(self.out_dir / "outputs.jsonl")
        self.receipts = JsonlWriter(self.out_dir / "receipts.jsonl")
        self.sessions = JsonlWriter(self.out_dir / "sessions.jsonl")
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.conversations_reserved = 0
        self.prompts_sent = 0
        self.sessions_opened = 0
        self.segments = 0
        self.overhead_segments = 0
        self.acp_retries = 0
        self.usage: Counter[str] = Counter()
        self.requests = 0
        self.served_models: Counter[str] = Counter()
        self.failure_codes: Counter[str] = Counter()
        self.tool_call_events = 0
        self.items_done: list[str] = []
        self.items_valid = 0
        self.items_invalid = 0
        self.session_ids: list[str] = []
        self.stopped_by_cap = False
        self._receipt_seq = 0

    def take(self) -> Optional[Batch]:
        with self.lock:
            if self.stop_event.is_set() or not self.queue:
                return None
            return self.queue.popleft()

    def take_back(self, batch: Batch) -> None:
        with self.lock:
            self.queue.appendleft(batch)

    def remaining_ids(self) -> list[str]:
        with self.lock:
            return [str(item["id"]) for batch in self.queue for item in batch.items]

    def reserve_conversation(self) -> bool:
        with self.lock:
            if self.conversations_reserved >= self.args.max_conversations:
                self.stopped_by_cap = True
                self.stop_event.set()
                return False
            self.conversations_reserved += 1
            return True

    def record_session_opened(self, session_id: str) -> None:
        with self.lock:
            self.sessions_opened += 1
            self.session_ids.append(session_id)

    def record_prompt_sent(self) -> None:
        with self.lock:
            self.prompts_sent += 1

    def _record_segment_usage(self, segment: Segment) -> None:
        for key, value in segment.usage.items():
            self.usage[key] += value
        self.requests += segment.requests
        if segment.model_label:
            self.served_models[segment.model_label] += 1
        self.tool_call_events += len(segment.tool_calls)

    def record_overhead(self, segment: Segment) -> None:
        with self.lock:
            self.overhead_segments += 1
            self._record_segment_usage(segment)

    def write_receipt(
        self,
        batch: Batch,
        sent: str,
        segment: Segment,
        problems: list[str],
        failure_code: Optional[str],
        session: AcpSession,
    ) -> str:
        with self.lock:
            self._receipt_seq += 1
            sequence = self._receipt_seq
            self.segments += 1
            self._record_segment_usage(segment)
            if failure_code:
                self.failure_codes[failure_code] += 1
        receipt_id = f"receipt-{sequence:05d}"
        item_ids = [str(item["id"]) for item in batch.items]
        self.receipts.write(
            {
                "receipt_id": receipt_id,
                "item_ids": item_ids,
                "model": self.args.model,
                "served_model": segment.model_label,
                "session_id": session.session_id,
                "turn_index": segment.index,
                "attempt": len(batch.receipt_ids) + 1,
                "input_sha256": hashlib.sha256(sent.encode("utf-8")).hexdigest(),
                "output_sha256": hashlib.sha256(segment.text.encode("utf-8")).hexdigest(),
                "prompt_prefix_sha256": self.prefix_hash,
                "usage": dict(segment.usage),
                "requests": segment.requests,
                "context_used": segment.context_used,
                "latency_s": round(segment.elapsed, 3),
                "tool_calls": segment.tool_calls,
                "valid": not problems,
                "problems": problems,
                "failure_code": failure_code,
                "ts": datetime.now().isoformat(timespec="seconds"),
            }
        )
        (self.raw_dir / f"{receipt_id}.txt").write_text(
            f"ITEMS {item_ids}\nSESSION {session.session_id} TURN {segment.index}\n\n"
            f"SENT\n{sent}\n\nOUTPUT\n{segment.text}\n",
            encoding="utf-8",
            newline="\n",
        )
        return receipt_id

    def write_outputs(
        self,
        batch: Batch,
        segment: Segment,
        data: Any,
        problems: list[str],
        session: AcpSession,
        failure_code: Optional[str],
    ) -> None:
        by_id = (
            {str(item["id"]): item for item in data}
            if isinstance(data, list) and not problems
            else {}
        )
        for item in batch.items:
            item_id = str(item["id"])
            meta = {key: value for key, value in item.items() if key not in ("id", "text")}
            self.outputs.write(
                {
                    "id": item_id,
                    "model": self.args.model,
                    "valid": not problems,
                    "problems": problems,
                    "failure_code": failure_code,
                    "attempts": len(batch.receipt_ids),
                    "text": segment.text,
                    "json": by_id.get(item_id) if by_id else (data if not problems else None),
                    "receipt_ids": list(batch.receipt_ids),
                    "session_id": session.session_id,
                    "turn_index": segment.index,
                    "meta": meta,
                }
            )
            with self.lock:
                self.items_done.append(item_id)
                if problems:
                    self.items_invalid += 1
                else:
                    self.items_valid += 1

    def save_session(self, session: AcpSession, served_model: Optional[str]) -> None:
        if not session.session_id:
            return
        self.sessions.write(
            {
                "run_id": self.run_id,
                "session_id": session.session_id,
                "model": self.args.model,
                "served_model": served_model,
                "workdir": str(self.workdir.resolve()),
                "prompts_sent": session.prompts_sent,
                "prompt_prefix_sha256": self.prefix_hash,
                "deleted": False,
                "ts": datetime.now().isoformat(timespec="seconds"),
            }
        )
        (self.transcript_dir / f"{session.session_id}.txt").write_text(
            "\n".join(session.transcript) + ("\n" if session.transcript else ""),
            encoding="utf-8",
            newline="\n",
        )


class Worker:
    def __init__(self, state: RunState, popen: Callable[..., Any]):
        self.state = state
        self.args = state.args
        self.popen = popen
        self.current: Optional[Batch] = None
        self.sent = ""
        self.processed_turns = 0

    def _failure_code(self, problems: list[str], segment: Segment) -> Optional[str]:
        if segment.tool_calls:
            return "TOOL_POLICY_VIOLATION"
        return "INVALID_OUTPUT" if problems else None

    def _process_current(self, session: AcpSession, segment: Segment) -> str:
        if self.current is None:
            return "done"
        expected_ids = [str(item["id"]) for item in self.current.items]
        data, problems = validate_output(
            segment.text,
            self.args.expect_json,
            expected_ids,
            self.args.require_keys,
        )
        if segment.tool_calls:
            problems.append("模型调用了 ask_user_question 之外的工具")
        failure_code = self._failure_code(problems, segment)
        receipt_id = self.state.write_receipt(
            self.current, self.sent, segment, problems, failure_code, session
        )
        self.current.receipt_ids.append(receipt_id)
        if problems and self.current.format_attempt == 1 and not segment.tool_calls:
            self.current.format_attempt = 2
            self.sent = (
                REWRITE_PREFIX
                + "；".join(problems)
                + "。"
                + TRUNCATION_HINT
                + "\n\n"
                + items_block(self.current.items)
            )
            return "rewrite"
        self.state.write_outputs(
            self.current, segment, data, problems, session, failure_code
        )
        self.current = None
        self.processed_turns += 1
        return "done"

    def _next_message(self, session: AcpSession, segment: Segment) -> Optional[str]:
        action = self._process_current(session, segment)
        if action == "rewrite":
            return self.sent
        if (
            self.processed_turns >= self.args.session_turns
            or segment.context_used >= self.args.session_max_context_tokens
            or self.state.stop_event.is_set()
        ):
            return None
        self.current = self.state.take()
        if self.current is None:
            return None
        self.sent = NEXT_PREFIX + items_block(self.current.items)
        return self.sent

    def _record_protocol_failure(
        self, session: AcpSession, segment: Segment, reason: str
    ) -> None:
        batch = self.current
        if batch is None:
            return
        code = "ACP_" + re.sub(r"\W+", "_", reason).strip("_")[:40].upper()
        problems = [f"ACP 会话异常: {reason}"]
        receipt_id = self.state.write_receipt(
            batch, self.sent, segment, problems, code, session
        )
        batch.receipt_ids.append(receipt_id)
        if batch.acp_retries < 1 and not self.state.stop_event.is_set():
            batch.acp_retries += 1
            batch.format_attempt = 1
            with self.state.lock:
                self.state.acp_retries += 1
            self.state.take_back(batch)
        else:
            self.state.write_outputs(batch, segment, None, problems, session, code)
        self.current = None

    def run_one_session(self, first: Batch) -> None:
        if not self.state.reserve_conversation():
            self.state.take_back(first)
            return
        self.current = first
        self.processed_turns = 0
        session = AcpSession(
            self.args.model,
            self.state.workdir,
            segment_timeout_s=self.args.segment_timeout_s,
            popen=self.popen,
        )
        tail = Segment(index=0)
        response: dict[str, Any] = {}
        served_model: Optional[str] = None
        try:
            session_id = session.start()
            self.state.record_session_opened(session_id)
            self.sent = self.state.common_prefix + items_block(first.items)
            self.state.record_prompt_sent()
            _, tail, response = session.run_chain(
                self.sent, lambda segment: self._next_message(session, segment)
            )
            served_model = tail.model_label
            if self.current is not None:
                if "error" in response or tail.stop_reason in ("error", "timeout"):
                    reason = (
                        (response.get("error") or {}).get("message")
                        or tail.stop_reason
                        or "no_answer"
                    )
                    self._record_protocol_failure(session, tail, str(reason))
                elif tail.text.strip() and tail.text.strip() != "DONE":
                    action = self._process_current(session, tail)
                    if action == "rewrite" and self.current is not None:
                        self._record_protocol_failure(
                            session, Segment(index=tail.index), "early_stop_before_rewrite"
                        )
                else:
                    self._record_protocol_failure(session, tail, "early_stop_without_answer")
            else:
                self.state.record_overhead(tail)
        except AcpError as exc:
            self._record_protocol_failure(session, tail, f"session_error {exc}")
        finally:
            session.close()
            self.state.save_session(session, served_model)

    def loop(self) -> None:
        while not self.state.stop_event.is_set():
            batch = self.state.take()
            if batch is None:
                return
            self.run_one_session(batch)


def load_items(path: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        item = json.loads(line)
        if not isinstance(item, dict) or "id" not in item or "text" not in item:
            raise SystemExit(f"{path}:{line_number} 每行必须是含 id 与 text 的对象")
        item["id"] = str(item["id"])
        items.append(item)
    if len({item["id"] for item in items}) != len(items):
        raise SystemExit(f"{path} 包含重复 id")
    return items


def ensure_empty_output(path: Path) -> None:
    if path.exists() and any(path.iterdir()):
        raise SystemExit(f"输出目录不是空目录: {path}")
    path.mkdir(parents=True, exist_ok=True)


def build_summary(
    state: RunState,
    item_count: int,
    estimate: int,
    started: float,
) -> dict[str, Any]:
    return {
        "tool": "devin_acp_batch",
        "version": __version__,
        "devin_acp_version": ACP_VERSION,
        "run_id": state.run_id,
        "model": state.args.model,
        "items_total": item_count,
        "items_done": len(state.items_done),
        "items_valid": state.items_valid,
        "items_invalid": state.items_invalid,
        "items_not_run": state.remaining_ids(),
        "batch_size": state.args.batch_size,
        "session_turns": state.args.session_turns,
        "session_max_context_tokens": state.args.session_max_context_tokens,
        "workers": state.args.workers,
        "estimated_conversations": estimate,
        "max_conversations": state.args.max_conversations,
        "conversations": state.prompts_sent,
        "conversations_reserved": state.conversations_reserved,
        "sessions_opened": state.sessions_opened,
        "session_ids": list(state.session_ids),
        "workdir": str(state.workdir.resolve()),
        "segments": state.segments,
        "overhead_segments": state.overhead_segments,
        "acp_retries": state.acp_retries,
        "tool_call_events": state.tool_call_events,
        "requests": state.requests,
        "usage_tokens": dict(state.usage),
        "served_models": dict(state.served_models),
        "failure_codes": dict(state.failure_codes),
        "prompt_prefix_sha256": state.prefix_hash,
        "stopped_by_conversation_cap": state.stopped_by_cap,
        "sessions_deleted": [],
        "elapsed_s": round(time.monotonic() - started, 3),
        "finished_at": datetime.now().isoformat(timespec="seconds"),
    }


def cmd_run(
    args: argparse.Namespace,
    popen: Callable[..., Any] = subprocess.Popen,
) -> int:
    started = time.monotonic()
    items = load_items(Path(args.items))
    if args.batch_size > 1:
        args.expect_json = True
    estimate = estimate_conversations(
        len(items), args.session_turns, args.workers, args.batch_size
    )
    plan = {
        "items_total": len(items),
        "estimated_conversations": estimate,
        "max_conversations": args.max_conversations,
    }
    if args.dry_run:
        print(json.dumps(plan, ensure_ascii=False))
        return 0
    if estimate > args.max_conversations:
        print(
            f"拒绝启动：预计至少 {estimate} 个对话 > 上限 {args.max_conversations}",
            file=sys.stderr,
        )
        return 2
    out_dir = Path(args.out_dir)
    ensure_empty_output(out_dir)
    system_text = Path(args.system_file).read_text(encoding="utf-8")
    state = RunState(args, items, system_text)
    worker_count = min(args.workers, max(1, math.ceil(len(items) / args.batch_size)))
    workers = [Worker(state, popen) for _ in range(worker_count)]
    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        list(pool.map(lambda worker: worker.loop(), workers))
    summary = build_summary(state, len(items), estimate, started)
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(
        json.dumps(
            {
                key: summary[key]
                for key in (
                    "run_id",
                    "items_done",
                    "items_valid",
                    "items_invalid",
                    "conversations",
                    "sessions_opened",
                    "usage_tokens",
                    "stopped_by_conversation_cap",
                )
            },
            ensure_ascii=False,
        )
    )
    return 3 if state.stopped_by_cap and summary["items_not_run"] else 0


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def cmd_cleanup(
    args: argparse.Namespace,
    runner: Callable[..., Any] = subprocess.run,
) -> int:
    out_dir = Path(args.out_dir)
    summary_path = out_dir / "summary.json"
    sessions_path = out_dir / "sessions.jsonl"
    if not summary_path.exists() or not sessions_path.exists():
        raise SystemExit("缺少 summary.json 或 sessions.jsonl")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    if args.confirm_run_id != summary.get("run_id"):
        raise SystemExit("confirm-run-id 与运行记录不一致")
    default_workdir = str(
        Path(summary.get("workdir") or (out_dir / "workdir")).resolve()
    )
    targets: dict[str, str] = {}
    for record in read_jsonl(sessions_path):
        if record.get("session_id"):
            targets.setdefault(
                str(record["session_id"]),
                str(Path(record.get("workdir") or default_workdir).resolve()),
            )
    session_ids = list(targets)
    results: list[dict[str, Any]] = []
    for session_id, workdir in targets.items():
        try:
            result = runner(
                ["devin", "rm", session_id, "--force"],
                cwd=workdir,
                capture_output=True,
                text=True,
                timeout=60,
            )
            results.append(
                {
                    "session_id": session_id,
                    "workdir": workdir,
                    "deleted": result.returncode == 0,
                    "returncode": result.returncode,
                    "stderr": (result.stderr or "")[:300],
                }
            )
        except Exception as exc:
            results.append(
                {
                    "session_id": session_id,
                    "workdir": workdir,
                    "deleted": False,
                    "error": repr(exc)[:300],
                }
            )
    remaining_by_workdir: dict[str, Optional[set[str]]] = {}
    list_returncodes: dict[str, int] = {}
    for workdir in dict.fromkeys(targets.values()):
        listed = runner(
            ["devin", "list", "--format", "json"],
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=60,
        )
        list_returncodes[workdir] = listed.returncode
        remaining_by_workdir[workdir] = (
            {
                str(record.get("id"))
                for record in json.loads(listed.stdout or "[]")
                if record.get("id")
            }
            if listed.returncode == 0
            else None
        )
    for result in results:
        remaining = remaining_by_workdir[result["workdir"]]
        result["verified_absent"] = (
            result["session_id"] not in remaining if remaining is not None else None
        )
    cleanup = {
        "run_id": summary["run_id"],
        "session_ids": session_ids,
        "results": results,
        "list_returncodes": list_returncodes,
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
    parser = argparse.ArgumentParser(description="Devin ACP 批量推理执行器")
    subparsers = parser.add_subparsers(dest="command", required=True)
    run = subparsers.add_parser("run")
    run.add_argument("--model", required=True)
    run.add_argument("--items", required=True)
    run.add_argument("--system-file", required=True)
    run.add_argument("--out-dir", required=True)
    run.add_argument("--workdir")
    run.add_argument("--workers", type=positive_int, default=1)
    run.add_argument("--session-turns", type=positive_int, default=25)
    run.add_argument(
        "--session-max-context-tokens", type=positive_int, default=120_000
    )
    run.add_argument("--max-conversations", type=positive_int, required=True)
    run.add_argument("--batch-size", type=positive_int, default=1)
    run.add_argument("--expect-json", action="store_true")
    run.add_argument(
        "--require-keys",
        type=lambda value: [key for key in value.split(",") if key],
        default=[],
    )
    run.add_argument("--segment-timeout-s", type=float, default=SEGMENT_TIMEOUT_S)
    run.add_argument("--dry-run", action="store_true")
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
