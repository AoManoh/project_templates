#!/usr/bin/env python3
"""跨项目通用 Herdr 派活面板脚本（零第三方依赖）。

功能：
  1. 只监控当前项目工作目录（PROJECT_ROOT）下已登记的 Herdr 会话窗格，绝不触碰本机其他项目的会话；
  2. 同时兼容按 Herdr agent 标签名与 agent_session UUID 双键匹配，自动识别 agy 后台任务运行态；
  3. 识别任务书对应「## 回执...」小节中的「- 完成时间：」锚点（忽略开工「- 开始时间：」单行），监控异常停机、审批阻塞与超长命令；
  4. 仅对未到达服务端的瞬时断网错误自动延迟发送 continue；遇到额度耗尽或登录失效停止刷重试并记事件；
  5. 当存在未读事件、总控窗格处于空闲满宽限期且输入框无人正在打字时，自动向总控窗格发送汇总唤醒提醒。

环境变量：
  PROJECT_ROOT : 当前项目根目录（默认取当前工作目录 pwd）
  BOARD_STATE  : 面板状态 JSON 文件路径（默认 $PROJECT_ROOT/docs/dispatch/board-state.json）
  BOARD_ME     : 当前总控会话在 Herdr 中的 agent_session ID 或 agent 标签名（必填，用于唤醒）
  BOARD_TICK   : 刷新间隔秒数（默认 15）
  BOARD_GRACE  : 总控空闲多少秒后才允许唤醒，留给用户接话窗口（默认 120）
  BOARD_GAP    : 两次自动唤醒之间的最小间隔秒数（默认 300）

用法：
  python3 dispatch-board.py run
  python3 dispatch-board.py selftest
  python3 dispatch-board.py add <任务ID> <角色> <会话ID或标签名> <任务书路径>[#回执小节关键字] [已发指令数]
  python3 dispatch-board.py send <任务ID> <发送给子会话的指令文本>
  python3 dispatch-board.py close <任务ID>
  python3 dispatch-board.py ack [all]
  python3 dispatch-board.py wake on|off
"""
from __future__ import annotations

import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.abspath(os.environ.get("PROJECT_ROOT") or os.getcwd())
STATE = os.path.abspath(os.environ.get("BOARD_STATE") or os.path.join(ROOT, "docs", "dispatch", "board-state.json"))
ME = os.environ.get("BOARD_ME", "")
TICK = int(os.environ.get("BOARD_TICK", "15"))
GRACE = int(os.environ.get("BOARD_GRACE", "120"))
GAP = int(os.environ.get("BOARD_GAP", "300"))
SEND_GRACE = 60
GPT_ALERT_K = 400
COMPACT_K = 600
LONG_CMD_MIN = 5
AGY_WAIT_MIN = 30
NET_ERR_WAIT = 120
NET_GAP = 20
ERR_STABLE = 120
FAIL_ALERT = 8
HERDR_TIMEOUT = int(os.environ.get("BOARD_HERDR_TIMEOUT", "15"))
CLAIM_TTL = max(75, HERDR_TIMEOUT + 15)
DRY = False

NET_ERR_KEYS = ("Therewasanetworkissueconnectingtotheserver",)
QUOTA_ERR_KEYS = ("Quotaexhausted", "usagequotahasbeenexhausted", "Authenticationrequired", "nolongerauthenticated")
RECEIPT_RE = re.compile(r"^- 完成时间：[ \t]*(\S.*)$", re.M)
UI_LINE_RE = re.compile(r"^\s*$|^\s*[─━]{3,}|^\s*[❭❯]|^\s*>\s*$|^\s*⏺ /|\s·\s")
PROMPT_CHARS = ("❭", "❯", ">", "›")
PROMPT_HINTS = ("Ask Devin", "Ask Codex", "Type a message")
AGY_TASK_RE = re.compile(r"^\s*● \[(\d{2}):(\d{2}):(\d{2})\] .* running\s*$", re.M)
AGY_BG_RE = re.compile(r"\[后台[1-9][0-9]*\]")


def now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def herdr(*args: str) -> tuple[int, str]:
    if DRY and args[:2] in (("agent", "prompt"), ("pane", "send-keys")):
        print(f"[selftest-dry] skip send to {args[2]}: {args[3][:60]}")
        return 0, ""
    r = subprocess.run(["herdr", *args], capture_output=True, text=True, timeout=HERDR_TIMEOUT)
    return r.returncode, r.stdout


def bottom(pane: str, lines: int = 15) -> str:
    code, out = herdr("agent", "read", pane, "--source", "recent", "--lines", str(lines))
    return out if code == 0 else ""


def agents(allow: set[str] | None = None) -> dict[str, tuple[str, str, str]] | None:
    allow_set = allow or set()
    code, out = herdr("agent", "list")
    if code != 0:
        return None
    found: dict[str, tuple[str, str, str]] = {}
    for a in json.loads(out).get("result", {}).get("agents", []):
        raw_cwd = (a.get("cwd") or "").strip()
        if not raw_cwd:
            continue
        sess_val = (a.get("agent_session") or {}).get("value") or ""
        tag_name = a.get("name") or ""
        if not ((sess_val and sess_val in allow_set) or (tag_name and tag_name in allow_set)):
            continue
        pane = a["pane_id"]
        status = a.get("agent_status") or "unknown"
        kind = a.get("agent") or "unknown"
        if kind == "agy" and status not in ("working", "blocked") and " · 运行中" in bottom(pane, 4):
            status = "working"
        info = (pane, status, kind)
        if sess_val:
            found[sess_val] = info
        if tag_name:
            found[tag_name] = info
    return found


def agy_wait_minutes(text: str) -> int:
    now = datetime.datetime.now()
    waits = []
    for h, m, s in AGY_TASK_RE.findall(text):
        start = now.replace(hour=int(h), minute=int(m), second=int(s), microsecond=0)
        if start > now:
            start -= datetime.timedelta(days=1)
        waits.append(int((now - start).total_seconds() // 60))
    return max(waits, default=0)


def ctx_k(text: str) -> int | None:
    found = re.findall(r"(?:Context:\s*|Ctx\s+[0-9.]+%\()([0-9]+)(?:\.[0-9]+)?k?", text)
    return int(found[-1]) if found else None


def receipts(brief: str) -> tuple[int, str, str]:
    path, _, part = brief.partition("#")
    full_path = path if os.path.isabs(path) else os.path.join(ROOT, path)
    try:
        with open(full_path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return 0, "", ""
    found, keep, section, fence = [], False, [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
        if not fence and (line.startswith("## ") or (part and re.match(r"^#{1,6}\s*", line))):
            keep = "回执" in line and part in line
        done = RECEIPT_RE.match(line)
        if done and (keep or not part):
            found.append(done.group(1))
        if keep and line.strip() and not line.startswith("- 开始时间："):
            section.append(line)
    sig = hashlib.sha1("\n".join(section).encode("utf-8")).hexdigest()
    return len(found), (found[-1][:16] if found else ""), sig


def error_is_last(text: str, keys: tuple[str, ...]) -> bool:
    lines = [line for line in text.splitlines() if not UI_LINE_RE.search(line)]
    tail = re.sub(r"\s+", "", "".join(lines[-4:]))
    return any(key in tail for key in keys)


def input_has_text(text: str) -> bool:
    prompts = [line for line in text.splitlines() if line.lstrip().startswith(PROMPT_CHARS)]
    if not prompts:
        return False
    rest = prompts[-1].lstrip()[1:].strip()
    return bool(rest) and not any(hint in rest for hint in PROMPT_HINTS)


class State:
    def __enter__(self) -> dict:
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        self.lock = open(STATE + ".lock", "w", encoding="utf-8")
        fcntl.flock(self.lock, fcntl.LOCK_EX)
        try:
            with open(STATE, encoding="utf-8") as f:
                self.d = json.load(f)
        except FileNotFoundError:
            self.d = {}
        for k, v in (("tasks", {}), ("events", []), ("log", []), ("wake", True), ("wakes", 0), ("last_wake", 0), ("me_idle_since", None)):
            self.d.setdefault(k, v)
        return self.d

    def __exit__(self, *exc) -> None:
        self.d["events"], self.d["log"] = self.d["events"][-100:], self.d["log"][-200:]
        tmp = STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE)
        fcntl.flock(self.lock, fcntl.LOCK_UN)
        self.lock.close()


def log(d: dict, text: str) -> None:
    d["log"].append(f"{now_iso()} {text}")


def event(d: dict, tid: str, text: str) -> None:
    d["events"].append({"t": now_iso(), "task": tid, "text": text, "read": False})
    log(d, f"需处理：{tid} {text}")


def handle_transient_error(
    d: dict,
    tid: str,
    session: str,
    role: str,
    st: dict,
    pane: str,
    hs: str,
    b: str,
    actions: list[tuple[str, tuple[str, ...], dict]],
) -> bool:
    now = time.time()
    if hs in ("working", "blocked"):
        if st.get("tries") and now - st.get("sent_at", now) > ERR_STABLE:
            st.clear()
        st.pop("seen_at", None)
        return False
    if error_is_last(b, QUOTA_ERR_KEYS):
        if not st.get("quota_alerted"):
            st["quota_alerted"] = True
            event(d, tid, "子会话触发额度耗尽或登录失效，面板已停止自动重试，请主控人工介入")
        return True
    if not error_is_last(b, NET_ERR_KEYS):
        st.clear()
        return False
    if not st.get("seen_at"):
        st["seen_at"] = now
        log(d, f"{tid} 检测到未达服务端的瞬时断网，{NET_ERR_WAIT} 秒后自动发 continue")
        return True
    tries = st.get("tries", 0)
    if now - max(st["seen_at"], st.get("sent_at", 0)) < NET_ERR_WAIT or input_has_text(b):
        return True
    if (
        now - d.get("net_last_continue", 0) < NET_GAP
        or now < d.get("net_inflight_until", 0)
        or now < st.get("inflight_until", 0)
        or any(a[0] == "net_continue" for a in actions)
    ):
        return True
    token = f"{os.getpid()}-{now:.6f}-{tid}-net"
    lease_until = now + CLAIM_TTL
    d["net_inflight_until"], d["net_inflight_token"] = lease_until, token
    st["inflight_until"], st["inflight_token"] = lease_until, token
    msg = f"【总控 → {role}】continue。刚才连接服务器的网络瞬时中断，请从刚才未完成的节点继续执行（已完成部分勿重做），做完按任务书写回执。"
    actions.append(("net_continue", ("agent", "prompt", pane, msg), {"tid": tid, "session": session, "token": token}))
    return True


def tick_task(
    d: dict,
    tid: str,
    t: dict,
    found: dict[str, tuple[str, str, str]] | None,
    tails: dict[str, str],
    actions: list[tuple[str, tuple[str, ...], dict]],
) -> None:
    if found is None:
        return
    if t["session"] not in found:
        if t.get("status") != "会话不在了":
            event(d, tid, "会话在 Herdr 中已不存在")
        t["status"], t["herdr"] = "会话不在了", "-"
        return
    pane, real, kind = found[t["session"]]
    t["kind"] = kind
    b = tails.get(pane, "")
    if kind == "agy" and "Help us improve" in b and "[0] Skip" in b:
        now = time.time()
        if now >= t.get("survey_inflight_until", 0):
            token = f"{os.getpid()}-{now:.6f}-{tid}-survey"
            t["survey_inflight_until"], t["survey_inflight_token"] = now + CLAIM_TTL, token
            actions.append(("skip_survey", ("pane", "send-keys", pane, "0"), {"tid": tid, "session": t["session"], "token": token}))
        return
    waiting = real not in ("working", "blocked") and kind == "agy" and bool(AGY_TASK_RE.search(b) or AGY_BG_RE.search(b))
    hs = "working" if waiting else real
    prev, t["pane"], t["herdr"], t["herdr_prev"] = t.get("herdr_prev"), pane, real, hs
    if hs == "working":
        t["await_start"] = False
    if hs == "working" and prev != "working":
        t["receipt_in_run"], t["notified_stop"], t["done_in_run"], t["long_noted"] = False, False, False, False
    n, last, sig = receipts(t["brief"])
    if n > t.get("receipts", 0):
        t["receipts"], t["receipt_at"], t["receipt_in_run"], t["done_in_run"] = n, last, True, True
        event(d, tid, f"任务书出现第 {n} 份完成回执（{last}），请按产物、用量、行为三项验收并回收")
    elif sig != t.get("receipt_sig", sig) and not t.get("receipt_in_run"):
        t["receipt_at"], t["receipt_in_run"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), True
        event(d, tid, "任务书回执小节有新内容但未见「- 完成时间：」行，请核查是否已完工")
    t["receipt_sig"] = sig
    if handle_transient_error(d, tid, t["session"], t["role"], t.setdefault("err", {}), pane, hs, b, actions):
        t["status"] = "异常停机（见事件记录）"
        return
    if hs == "working":
        status = "工作中（压缩上下文）" if "Compacting" in b else "工作中"
        if waiting:
            wait = agy_wait_minutes(b)
            status = f"工作中（后台命令已跑 {wait} 分钟）"
            if wait >= AGY_WAIT_MIN and not t.get("long_noted"):
                t["long_noted"] = True
                event(d, tid, f"后台命令已运行 {wait} 分钟，请核查是否挂死")
        running = re.findall(r"Running · ([0-9]+)m", b)
        if running and int(running[-1]) >= LONG_CMD_MIN:
            status = f"单条命令已跑 {running[-1]} 分钟"
            if not t.get("long_noted"):
                t["long_noted"] = True
                event(d, tid, f"单条命令已运行 {running[-1]} 分钟（超 3 分钟上限），请核查是否卡死")
        k = ctx_k(b)
        if k and k > GPT_ALERT_K and "GPT-" in b and not t.get("gpt_noted"):
            t["gpt_noted"] = True
            event(d, tid, f"GPT 会话上下文已达 {k}k，逼近缓存失效拐点")
        t["status"] = status
        return
    if hs == "blocked":
        if t.get("status") != "等批准":
            event(d, tid, "子会话停在权限或提问交互框上")
        t["status"] = "等批准"
        return
    if t.get("await_start") and time.time() - t.get("sent_at", 0) < SEND_GRACE:
        t["status"] = "已发指令，等待启动"
        return
    if not t.get("notified_stop"):
        t["notified_stop"] = True
        k = ctx_k(b)
        if not t.get("receipt_in_run"):
            event(d, tid, "子会话已停下，但任务书中无新回执")
        elif not t.get("done_in_run", True):
            event(d, tid, "子会话已停下，回执有改动但缺「- 完成时间：」行")
        if k and k > COMPACT_K:
            event(d, tid, f"子会话停下时上下文已达 {k}k")
    t["status"] = ("已交回，待验收" if t.get("done_in_run", True) else "停下，回执缺完成时间") if t.get("receipt_in_run") else "停下，无新回执"


def tick_me(d: dict, found: dict[str, tuple[str, str, str]] | None) -> tuple[str, str] | None:
    if not found or not ME or ME not in found:
        return None
    pane, hs, _ = found[ME]
    if hs == "working":
        d["me_idle_since"] = None
    elif d.get("me_idle_since") is None:
        d["me_idle_since"] = time.time()
    return pane, hs


def maybe_wake(
    d: dict,
    me: tuple[str, str] | None,
    tails: dict[str, str],
    actions: list[tuple[str, tuple[str, ...], dict]],
) -> None:
    unread = [e for e in d["events"] if not e["read"]]
    if not unread or not d["wake"] or me is None:
        return
    pane, hs = me
    now = time.time()
    if hs == "working":
        return log(d, "暂缓唤醒：主控正在工作")
    idle = now - (d["me_idle_since"] or now)
    if idle < GRACE:
        return log(d, f"暂缓唤醒：主控刚空闲 {int(idle)}s（宽限期 {GRACE}s）")
    if now - d["last_wake"] < GAP:
        return log(d, f"暂缓唤醒：距上次唤醒不足 {GAP}s")
    if now < d.get("wake_inflight_until", 0):
        return
    if input_has_text(tails.get(pane, "")):
        return log(d, "暂缓唤醒：主控输入框内有人正在输入")
    token = f"{os.getpid()}-{now:.6f}-wake"
    d["wake_inflight_until"], d["wake_inflight_token"] = now + CLAIM_TTL, token
    items = "；".join(f"{e['task']} {e['text']}" for e in unread)
    script_rel = ".agents/skills/multi-agent-orchestration/scripts/dispatch-board.py"
    actions.append(
        (
            "wake",
            (
                "agent",
                "prompt",
                pane,
                f"【派活面板 → 主控】当前有 {len(unread)} 条待处理事件：{items}。"
                f"这是派活面板自动发送的监控提醒，非用户发言；请核对回执完成三查与清场，向用户简要汇报进展后执行 "
                f"BOARD_STATE={STATE} python3 {script_rel} ack。",
            ),
            {"count": len(unread), "token": token},
        )
    )


def render(d: dict, me: tuple[str, str] | None) -> None:
    unread = [e for e in d["events"] if not e["read"]]
    lines = [
        f"项目派活面板 [{os.path.basename(ROOT)}]  {now_iso()}  每 {TICK}s 刷新  Ctrl+C 停止",
        f"唤醒目标 {me[0] if me else '-'}（{ME or '未设 BOARD_ME'}）：{me[1] if me else '未找到'} | "
        f"未读事件 {len(unread)} 条 | 累计唤醒 {d['wakes']} 次 | 唤醒{'开启' if d['wake'] else '关闭'}",
        "",
        "任务ID | 角色 | 会话/标签 | 窗格 | Herdr状态 | 面板判定 | 已发指令 | 最近回执",
    ]
    for tid, t in d["tasks"].items():
        lines.append(
            f"{tid} | {t['role']} | {t['session']} | {t.get('pane', '-')} | {t.get('herdr', '-')} | "
            f"{t.get('status', '-')} | {t.get('sent', 0)} | {t.get('receipt_at') or '-'}"
        )
    lines += ["", "未读需处理事件：" + ("" if unread else "无")]
    lines += [f"  {e['t']} {e['task']} {e['text']}" for e in unread[-6:]]
    lines += ["", "最近面板记录："] + [f"  {line}" for line in d["log"][-8:]]
    sys.stdout.write(("" if DRY else "\x1b[2J\x1b[H") + "\n".join(lines) + "\n")
    sys.stdout.flush()


def allowed_keys(d: dict, extra: str = "") -> set[str]:
    return ({ME, extra, *(t["session"] for t in d.get("tasks", {}).values())} - {""})


def snapshot_tasks() -> dict[str, str]:
    if not os.path.exists(STATE):
        return {}
    with State() as d:
        return {tid: t["session"] for tid, t in d.get("tasks", {}).items()}


def apply_action_outcomes(outcomes: list[tuple[str, dict, bool, str]], found: dict[str, tuple[str, str, str]] | None) -> None:
    with State() as d:
        me = tick_me(d, found)
        for act_kind, meta, ok, err_detail in outcomes:
            now = time.time()
            token = meta.get("token")
            if act_kind == "skip_survey":
                tid, sess = meta["tid"], meta.get("session")
                t = d["tasks"].get(tid)
                if t is not None and t.get("survey_inflight_token") == token:
                    t.pop("survey_inflight_until", None)
                    t.pop("survey_inflight_token", None)
                if t is not None and (sess is None or t.get("session") == sess):
                    log(d, f"{tid} 自动跳过 CLI 问卷弹窗" if ok else f"{tid} 发送跳过问卷键失败：{err_detail}")
            elif act_kind == "net_continue":
                tid, sess = meta["tid"], meta["session"]
                if d.get("net_inflight_token") == token:
                    d.pop("net_inflight_until", None)
                    d.pop("net_inflight_token", None)
                t = d["tasks"].get(tid)
                if t is not None:
                    st_cur = t.get("err")
                    if isinstance(st_cur, dict) and st_cur.get("inflight_token") == token:
                        st_cur.pop("inflight_until", None)
                        st_cur.pop("inflight_token", None)
                if not ok:
                    log(d, f"{tid} 发送断网恢复 continue 失败（未计入重试次数）：{err_detail}")
                    continue
                if t is None or t.get("session") != sess:
                    continue
                st = t.setdefault("err", {})
                tries = st.get("tries", 0) + 1
                st["tries"], st["sent_at"] = tries, now
                d["net_last_continue"] = now
                log(d, f"{tid} 已自动发送断网恢复 continue（第 {tries} 次）")
                if tries == 3:
                    event(d, tid, "瞬时断网已连发 3 次 continue 仍未恢复，请核查网络状态")
            elif act_kind == "wake":
                if d.get("wake_inflight_token") == token:
                    d.pop("wake_inflight_until", None)
                    d.pop("wake_inflight_token", None)
                if not ok:
                    log(d, f"唤醒主控发送失败（未计入唤醒冷却）：{err_detail}")
                    continue
                d["wakes"], d["last_wake"] = d["wakes"] + 1, now
                log(d, f"已唤醒主控（第 {d['wakes']} 次），汇总 {meta['count']} 条事件")
        render(d, me)


def tick() -> None:
    snap_tasks = snapshot_tasks()
    allow = (set(snap_tasks.values()) | {ME}) - {""}
    found = agents(allow)
    tails: dict[str, str] = {}
    if found:
        panes_to_read = {found[key][0] for key in allow if key in found}
        for pane in panes_to_read:
            tails[pane] = bottom(pane, 20)
    actions: list[tuple[str, tuple[str, ...], dict]] = []
    with State() as d:
        me = tick_me(d, found)
        for tid, t in list(d["tasks"].items()):
            if snap_tasks.get(tid) != t.get("session"):
                continue
            tick_task(d, tid, t, found, tails, actions)
        maybe_wake(d, me, tails, actions)
        render(d, me)
    if not actions:
        return
    outcomes: list[tuple[str, dict, bool, str]] = []
    try:
        for act_kind, cmd_args, meta in actions:
            try:
                code, _ = herdr(*cmd_args)
                outcomes.append((act_kind, meta, code == 0, f"exit={code}" if code != 0 else ""))
            except Exception as exc:
                outcomes.append((act_kind, meta, False, type(exc).__name__))
    finally:
        if len(outcomes) < len(actions):
            for act_kind, _, meta in actions[len(outcomes):]:
                outcomes.append((act_kind, meta, False, "Interrupted"))
        apply_action_outcomes(outcomes, found)


def run() -> None:
    fails = 0
    while True:
        try:
            tick()
            fails = 0
        except Exception as exc:
            fails += 1
            print(f"{now_iso()} 面板刷新异常（连续第 {fails} 次）：{exc!r}", flush=True)
        time.sleep(TICK)


def selftest() -> None:
    global STATE, DRY
    tmp = tempfile.mkdtemp(prefix="board-selftest-")
    try:
        copy = os.path.join(tmp, "board-state.json")
        if os.path.exists(STATE):
            shutil.copy(STATE, copy)
        STATE, DRY = copy, True
        tick()
    finally:
        shutil.rmtree(tmp)
    print("selftest 通过：已按当前真实状态试跑一轮，零异常，零消息外发。")


def main() -> None:
    args = sys.argv[1:]
    if not args or args == ["run"]:
        try:
            return run()
        except KeyboardInterrupt:
            return
    if args in (["-h"], ["--help"], ["help"]):
        print(__doc__.strip())
        return
    if args == ["selftest"]:
        return selftest()
    cmd = args[0]
    pre_found: dict[str, tuple[str, str, str]] = {}
    if cmd == "add" and len(args) in (5, 6):
        pre_found = agents((set(snapshot_tasks().values()) | {ME, args[3]}) - {""}) or {}
    elif cmd == "send" and len(args) == 3:
        with State() as d:
            if args[1] not in d["tasks"]:
                sys.exit(f"发送失败：未登记任务 {args[1]}")
            target_session = d["tasks"][args[1]]["session"]
        pre_found = agents(({ME, target_session}) - {""}) or {}
        pane = pre_found.get(target_session, (None, "", ""))[0]
        if pane is None or herdr("agent", "prompt", pane, args[2])[0] != 0:
            sys.exit(f"发送失败：Herdr 中未找到 {target_session} 或 agent prompt 返回非零")
        with State() as d:
            t = d["tasks"].get(args[1])
            if t is None or t.get("session") != target_session:
                log(d, f"任务 {args[1]} 在发送指令期间已关闭或重绑，跳过状态回写")
                return
            t["sent"] = t.get("sent", 0) + 1
            t["receipt_in_run"], t["notified_stop"], t["await_start"], t["sent_at"], t["done_in_run"] = False, False, True, time.time(), False
            log(d, f"向 {args[1]} 发送第 {t['sent']} 条指令")
        return
    with State() as d:
        if cmd == "add" and len(args) in (5, 6):
            tid, role, session, brief = args[1:5]
            hs = pre_found.get(session, ("-", "unknown", "unknown"))[1]
            kind = pre_found.get(session, ("-", "unknown", "unknown"))[2]
            n, last, sig = receipts(brief)
            d["tasks"][tid] = {
                "role": role,
                "session": session,
                "brief": brief,
                "sent": int(args[5]) if len(args) == 6 else 0,
                "receipts": n,
                "receipt_at": last,
                "receipt_sig": sig,
                "herdr_prev": hs,
                "receipt_in_run": n > 0,
                "done_in_run": True,
                "notified_stop": hs != "working",
                "kind": kind,
            }
            log(d, f"登记任务 {tid}：{role} {session}（{kind}）{brief}")
        elif cmd == "close" and len(args) == 2:
            d["tasks"].pop(args[1], None)
            log(d, f"任务 {args[1]} 验收完毕，移出面板")
        elif cmd == "ack" and args[1:] in ([], ["all"]):
            cutoff = float("inf") if args[1:] == ["all"] else (d["last_wake"] or float("inf"))
            marked, left = 0, []
            for e in d["events"]:
                if e.get("read"):
                    continue
                if datetime.datetime.fromisoformat(e["t"]).timestamp() <= cutoff:
                    e["read"] = True
                    marked += 1
                else:
                    left.append(e)
            if not left:
                d["last_wake"] = 0
            log(d, f"已确认事件 {marked} 条；剩余未读 {len(left)} 条")
            for e in left:
                print(f"仍未读：{e['t']} {e['task']} {e['text']}")
        elif cmd == "wake" and len(args) == 2 and args[1] in ("on", "off"):
            d["wake"] = args[1] == "on"
            log(d, f"唤醒开关设为 {'开启' if d['wake'] else '关闭'}")
        else:
            sys.exit(__doc__.strip())


if __name__ == "__main__":
    main()
