from __future__ import annotations

import json
import os
import threading

import devin_acp


class FakeAgentProc:
    def __init__(
        self,
        answers,
        usage_per_request=(1000, 50, 600),
        fail_once_on=None,
        session_id="fake-1",
        tool_call_on=None,
        mode_error=False,
    ):
        read_in, write_in = os.pipe()
        read_out, write_out = os.pipe()
        self.stdin = os.fdopen(write_in, "w", buffering=1, encoding="utf-8")
        self._agent_in = os.fdopen(read_in, "r", encoding="utf-8")
        self.stdout = os.fdopen(read_out, "r", encoding="utf-8")
        self._agent_out = os.fdopen(write_out, "w", buffering=1, encoding="utf-8")
        self.answers = answers
        self.usage = usage_per_request
        self.fail_once_on = fail_once_on
        self.session_id = session_id
        self.tool_call_on = tool_call_on
        self.mode_error = mode_error
        self.received: list[dict] = []
        self.received_answers: list[str] = []
        self.returncode = None
        self._elicitation_id = 1000
        self._waiting: dict[int, threading.Event] = {}
        self._replies: dict[int, dict] = {}
        threading.Thread(target=self._loop, daemon=True).start()

    def wait(self, timeout=None):
        self.returncode = 0
        return 0

    def terminate(self):
        self.returncode = -15

    def _emit(self, payload):
        self._agent_out.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def _segment(self, session_id, text, model_label="Fake Model"):
        self._emit(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": text},
                    },
                },
            }
        )
        prompt, completion, cached = self.usage
        metadata = {
            "cognition.ai/inputTokens": prompt,
            "cognition.ai/outputTokens": completion,
            "cognition.ai/cachedReadTokens": cached,
        }
        for extra in ({}, {"cognition.ai/subagent_context": {"parentAgentId": "root"}}):
            self._emit(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": session_id,
                        "update": {
                            "sessionUpdate": "usage_update",
                            "used": 7000 + prompt,
                            "size": 200000,
                            "_meta": {**metadata, **extra},
                        },
                    },
                }
            )

    def _tool_call(self, session_id):
        for event, status in (("tool_call", "pending"), ("tool_call_update", "completed")):
            self._emit(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": session_id,
                        "update": {
                            "sessionUpdate": event,
                            "toolCallId": "call-1",
                            "title": "Read a file",
                            "kind": "read",
                            "status": status,
                        },
                    },
                }
            )

    def _ask(self, session_id):
        self._elicitation_id += 1
        request_id = self._elicitation_id
        call_id = f"ask-{request_id}"
        self._emit(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "tool_call",
                        "toolCallId": call_id,
                        "title": "Asked user 下一条？",
                    },
                },
            }
        )
        event = threading.Event()
        self._waiting[request_id] = event
        self._emit(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "elicitation/create",
                "params": {
                    "mode": "form",
                    "sessionId": session_id,
                    "message": "下一条？",
                    "requestedSchema": {
                        "type": "object",
                        "properties": {"q0": {"type": "string"}},
                        "required": ["q0"],
                    },
                },
            }
        )
        event.wait(10)
        answer = (
            (self._replies.pop(request_id, {}).get("result") or {})
            .get("content", {})
            .get("q0")
        )
        if answer is not None:
            self.received_answers.append(answer)
        self._emit(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": session_id,
                    "update": {
                        "sessionUpdate": "tool_call_update",
                        "toolCallId": call_id,
                        "title": "",
                        "status": "completed",
                    },
                },
            }
        )
        return answer

    def _reply_for(self, incoming):
        if "内容尚未完整" in incoming[:100]:
            self._parts.append(incoming.split("】\n", 1)[1])
            return "收到"
        if "最后一段" in incoming[:100]:
            self._parts.append(incoming.split("】\n", 1)[1])
            joined = "".join(self._parts)
            self._parts = []
            return self.answers(joined)
        return self.answers(incoming)

    def _run_prompt(self, request_id, params):
        session_id = params["sessionId"]
        incoming = params["prompt"][0]["text"]
        self._parts = []
        while True:
            if self.fail_once_on and self.fail_once_on in incoming:
                self.fail_once_on = None
                self._emit(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "error": {"code": -32000, "message": "simulated failure"},
                    }
                )
                return
            if self.tool_call_on and self.tool_call_on in incoming:
                self._tool_call(session_id)
            self._segment(session_id, self._reply_for(incoming))
            incoming = self._ask(session_id)
            if incoming is None or incoming == devin_acp.END_MARKER:
                self._segment(session_id, "DONE")
                break
        self._emit(
            {
                "jsonrpc": "2.0",
                "method": "_cognition.ai/agent_stopped",
                "params": {"sessionId": session_id, "stats": {"modelLabel": "Fake Model"}},
            }
        )
        self._emit(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {"stopReason": "end_turn"},
            }
        )

    def _loop(self):
        for line in self._agent_in:
            message = json.loads(line)
            if "method" not in message:
                self._replies[message["id"]] = message
                event = self._waiting.pop(message["id"], None)
                if event:
                    event.set()
                continue
            self.received.append(message)
            method = message["method"]
            request_id = message.get("id")
            params = message.get("params") or {}
            if method == "initialize":
                self._emit(
                    {"jsonrpc": "2.0", "id": request_id, "result": {"protocolVersion": 1}}
                )
            elif method == "session/new":
                self._emit(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "result": {"sessionId": self.session_id},
                    }
                )
            elif method == "session/set_mode":
                if self.mode_error:
                    self._emit(
                        {
                            "jsonrpc": "2.0",
                            "id": request_id,
                            "error": {"code": -1, "message": "mode rejected"},
                        }
                    )
                else:
                    self._emit({"jsonrpc": "2.0", "id": request_id, "result": {}})
            elif method == "session/prompt":
                threading.Thread(
                    target=self._run_prompt,
                    args=(request_id, params),
                    daemon=True,
                ).start()
            elif method == "session/cancel":
                continue
            else:
                self._emit(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "error": {"code": -32601, "message": method},
                    }
                )
