from __future__ import annotations

import json
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

__version__ = "1.0.0"

END_MARKER = "结束"
ELICIT_MAX_BYTES = 6000
ACK_PREFIX = "收到"
ASK_TOOL_TITLE_PREFIX = "Asked user"
USAGE_META_KEYS = {
    "cognition.ai/inputTokens": "prompt_tokens",
    "cognition.ai/outputTokens": "completion_tokens",
    "cognition.ai/cachedReadTokens": "cached_tokens",
}


@dataclass
class Segment:
    index: int
    text: str = ""
    usage: dict[str, int] = field(
        default_factory=lambda: {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cached_tokens": 0,
        }
    )
    requests: int = 0
    started: float = field(default_factory=time.monotonic)
    elapsed: float = 0.0
    model_label: Optional[str] = None
    context_used: int = 0
    stop_reason: Optional[str] = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    asks: int = 0


class AcpError(RuntimeError):
    pass


def split_for_elicitation(text: str, max_bytes: int = ELICIT_MAX_BYTES) -> list[str]:
    if len(text.encode("utf-8")) <= max_bytes:
        return [text]
    if max_bytes <= 512:
        raise ValueError("max_bytes 必须大于 512")
    payload_limit = max_bytes - 512
    raw_parts: list[str] = []
    current: list[str] = []
    current_bytes = 0
    for char in text:
        char_bytes = len(char.encode("utf-8"))
        if current and current_bytes + char_bytes > payload_limit:
            raw_parts.append("".join(current))
            current = []
            current_bytes = 0
        current.append(char)
        current_bytes += char_bytes
    if current:
        raw_parts.append("".join(current))
    count = len(raw_parts)
    parts: list[str] = []
    for index, part in enumerate(raw_parts, 1):
        if index < count:
            header = (
                f"【以下内容共 {count} 段，这是第 {index}/{count} 段，内容尚未完整。"
                f"请只回复“{ACK_PREFIX} {index}/{count}”，然后再次调用 ask_user_question 要下一段；不要作答。】\n"
            )
        else:
            header = f"【第 {count}/{count} 段（最后一段）。以上内容按顺序拼接即为完整输入，请据此作答。】\n"
        delivered = header + part
        if len(delivered.encode("utf-8")) > max_bytes:
            raise ValueError("分段说明超过预留空间")
        parts.append(delivered)
    return parts


class AcpSession:
    def __init__(
        self,
        model: str,
        workdir: Path,
        request_timeout_s: float = 120.0,
        segment_timeout_s: float = 1200.0,
        popen: Callable[..., Any] = subprocess.Popen,
    ):
        self.model = model
        self.workdir = Path(workdir)
        self.request_timeout_s = request_timeout_s
        self.segment_timeout_s = segment_timeout_s
        self._popen = popen
        self.proc: Any = None
        self.session_id: Optional[str] = None
        self.prompts_sent = 0
        self._lock = threading.Lock()
        self._pending: dict[int, dict[str, Any]] = {}
        self._next_id = 1
        self._reader: Optional[threading.Thread] = None
        self._chain: Optional[dict[str, Any]] = None
        self._last_model_label: Optional[str] = None
        self._ask_call_ids: set[Any] = set()
        self.transcript: list[str] = []

    def start(self) -> str:
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.proc = self._popen(
            ["devin", "acp", "--model", self.model],
            cwd=str(self.workdir),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        initialized = self.request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                    "elicitation": {"form": {}},
                },
            },
        )
        if "error" in initialized:
            raise AcpError(f"initialize 失败: {initialized['error']}")
        created = self.request("session/new", {"cwd": str(self.workdir), "mcpServers": []})
        session_id = (created.get("result") or {}).get("sessionId")
        if "error" in created or not session_id:
            raise AcpError(f"session/new 失败: {created.get('error')}")
        self.session_id = str(session_id)
        mode = self.request(
            "session/set_mode", {"sessionId": self.session_id, "modeId": "ask"}
        )
        if "error" in mode:
            raise AcpError(f"session/set_mode ask 失败: {mode['error']}")
        return self.session_id

    def close(self) -> None:
        proc = self.proc
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                pass
        self.proc = None

    def _send(self, payload: dict[str, Any]) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise AcpError("ACP 进程未启动")
        line = json.dumps(payload, ensure_ascii=False)
        with self._lock:
            self.proc.stdin.write(line + "\n")
            self.proc.stdin.flush()

    def request(
        self, method: str, params: dict[str, Any], timeout_s: Optional[float] = None
    ) -> dict[str, Any]:
        with self._lock:
            request_id = self._next_id
            self._next_id += 1
        event = threading.Event()
        self._pending[request_id] = {"event": event}
        self._send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params,
            }
        )
        if not event.wait(timeout_s if timeout_s is not None else self.request_timeout_s):
            self._pending.pop(request_id, None)
            raise AcpError(f"{method} 超时")
        return self._pending.pop(request_id)["response"]

    def _read_loop(self) -> None:
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except ValueError:
                    self.transcript.append("非 JSON 行: " + line[:200])
                    continue
                self._dispatch(message)
        except Exception as exc:
            self.transcript.append(f"读线程异常: {exc!r}")
        finally:
            for slot in list(self._pending.values()):
                slot.setdefault(
                    "response", {"error": {"code": -1, "message": "连接已关闭"}}
                )
                slot["event"].set()

    def _dispatch(self, message: dict[str, Any]) -> None:
        request_id = message.get("id")
        if (
            request_id in self._pending
            and ("result" in message or "error" in message)
        ):
            slot = self._pending[request_id]
            slot["response"] = message
            slot["event"].set()
            return
        method = message.get("method")
        params = message.get("params") or {}
        if method == "session/update":
            self._on_update(params.get("update") or {})
        elif method == "elicitation/create" and request_id is not None:
            self._on_elicitation(request_id, params)
        elif method == "session/request_permission" and request_id is not None:
            self.transcript.append(
                "拒绝工具权限请求: "
                + json.dumps(params.get("toolCall") or {}, ensure_ascii=False)[:200]
            )
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {"outcome": {"outcome": "cancelled"}},
                }
            )
        elif method == "_cognition.ai/agent_stopped":
            label = (params.get("stats") or {}).get("modelLabel")
            if label:
                self._last_model_label = str(label)
                if self._chain is not None:
                    self._chain["segment"].model_label = str(label)
        elif method and request_id is not None:
            self.transcript.append(f"拒绝未支持的请求: {method}")
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32601, "message": "not supported"},
                }
            )

    def _on_update(self, update: dict[str, Any]) -> None:
        chain = self._chain
        if chain is None:
            return
        kind = update.get("sessionUpdate")
        segment: Segment = chain["segment"]
        if kind == "agent_message_chunk":
            content = update.get("content") or {}
            if content.get("type") == "text":
                segment.text += str(content.get("text") or "")
                chain["last_activity"] = time.monotonic()
        elif kind == "usage_update":
            meta = update.get("_meta") or {}
            if "cognition.ai/subagent_context" in meta:
                return
            for key, name in USAGE_META_KEYS.items():
                segment.usage[name] += int(meta.get(key) or 0)
            segment.requests += 1
            segment.context_used = int(update.get("used") or segment.context_used)
            chain["last_activity"] = time.monotonic()
        elif kind in ("tool_call", "tool_call_update"):
            call_id = update.get("toolCallId")
            title = str(update.get("title") or "")
            if kind == "tool_call" and title.startswith(ASK_TOOL_TITLE_PREFIX):
                self._ask_call_ids.add(call_id)
                segment.asks += 1
                return
            if call_id in self._ask_call_ids:
                return
            call = {
                "event": kind,
                "id": call_id,
                "title": title[:120],
                "kind": update.get("kind"),
                "status": update.get("status"),
            }
            segment.tool_calls.append(call)
            chain["last_activity"] = time.monotonic()

    def _on_elicitation(self, request_id: Any, params: dict[str, Any]) -> None:
        chain = self._chain
        if chain is None:
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {"action": "cancel"},
                }
            )
            return
        segment: Segment = chain["segment"]
        segment.elapsed = time.monotonic() - segment.started
        segment.model_label = segment.model_label or self._last_model_label
        properties = (params.get("requestedSchema") or {}).get("properties") or {}
        delivery: list[str] = chain["delivery"]
        if delivery:
            text = delivery.pop(0)
            next_segment = Segment(index=segment.index)
            next_segment.usage = dict(segment.usage)
            next_segment.requests = segment.requests
            next_segment.tool_calls = list(segment.tool_calls)
            next_segment.asks = segment.asks
        else:
            try:
                next_text = chain["next_message"](segment)
            except Exception as exc:
                self.transcript.append(f"next_message 回调异常: {exc!r}")
                next_text = None
            chain["segments"].append(segment)
            next_segment = Segment(index=segment.index + 1)
            if next_text is None:
                text = END_MARKER
            else:
                pieces = split_for_elicitation(next_text)
                text = pieces[0]
                delivery.extend(pieces[1:])
        content = {name: text for name in properties} or {"q0": text}
        chain["segment"] = next_segment
        chain["last_activity"] = time.monotonic()
        self._send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"action": "accept", "content": content},
            }
        )

    def run_chain(
        self, first_text: str, next_message: Callable[[Segment], Optional[str]]
    ) -> tuple[list[Segment], Segment, dict[str, Any]]:
        if self.proc is None or self.session_id is None:
            raise AcpError("会话未启动")
        if self.prompts_sent:
            raise AcpError("每个 ACP session 只允许一次 session/prompt")
        self._chain = {
            "segment": Segment(index=1),
            "segments": [],
            "next_message": next_message,
            "last_activity": time.monotonic(),
            "delivery": [],
        }
        self.prompts_sent = 1
        with self._lock:
            request_id = self._next_id
            self._next_id += 1
        event = threading.Event()
        self._pending[request_id] = {"event": event}
        self._send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "session/prompt",
                "params": {
                    "sessionId": self.session_id,
                    "prompt": [{"type": "text", "text": first_text}],
                },
            }
        )
        while not event.wait(5.0):
            idle = time.monotonic() - self._chain["last_activity"]
            if idle > self.segment_timeout_s:
                self.transcript.append(f"段超时 {idle:.0f}s，取消本轮")
                try:
                    self._send(
                        {
                            "jsonrpc": "2.0",
                            "method": "session/cancel",
                            "params": {"sessionId": self.session_id},
                        }
                    )
                except Exception:
                    pass
                if not event.wait(30.0):
                    self._pending.pop(request_id, None)
                    chain, self._chain = self._chain, None
                    tail: Segment = chain["segment"]
                    tail.stop_reason = "timeout"
                    return (
                        chain["segments"],
                        tail,
                        {"error": {"message": "segment timeout"}},
                    )
        response = self._pending.pop(request_id)["response"]
        chain, self._chain = self._chain, None
        tail = chain["segment"]
        tail.elapsed = time.monotonic() - tail.started
        tail.model_label = tail.model_label or self._last_model_label
        tail.stop_reason = ((response.get("result") or {}).get("stopReason")) or (
            "error" if "error" in response else None
        )
        if "error" in response:
            self.transcript.append(
                "session/prompt 返回错误: "
                + json.dumps(response["error"], ensure_ascii=False)[:300]
            )
        label = tail.model_label
        if label:
            for segment in chain["segments"]:
                segment.model_label = segment.model_label or label
        return chain["segments"], tail, response
