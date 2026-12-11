#!/usr/bin/env python3
"""跨项目通用 Git 提交信息自包含与规范检查脚本（零第三方依赖）。

检查项：
  1. 标题符合 Conventional Commits 格式（<type>[可选(<scope>)][可选!]: <摘要>），不以句号结尾；
  2. 正文非空且包含「背景：」「变更：」「影响与边界：」「验证：」四个标准段落（merge/revert 特殊提交可按规豁免）；
  3. 严禁携带 AI 生成署名或客户端宣传尾注（如 Co-authored-by: Claude/Devin/Codex/Gemini、Generated with ...）；
  4. 严禁出现空洞敷衍占位（如某段仅写“无 / 见 diff / 已完成 / 已测试”）；
  5. 全模式拦截私钥头、常见 API/Bearer 令牌、带账号密码的 URL 与令牌键值串；可选 `--public-repo` 模式额外拦截未入库的日期化私有 `docs/` 路径、本机个人目录绝对路径、RFC1918 内网 IP / 内部域名后缀，以及未解释的内部短编号（如 D123/L45/K12）。

用法：
  python3 commit-msg-check.py --file <commit_msg_file> [--public-repo]
  python3 commit-msg-check.py <git_rev_range> [--public-repo]
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

HEADER_RE = re.compile(
    r"^(feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)"
    r"(\([a-zA-Z0-9_./-]+\))?(!)?:\s+\S.*$"
)
REQUIRED_SECTIONS = ("背景：", "变更：", "影响与边界：", "验证：")
AI_ATTRIBUTION_RE = re.compile(
    r"(?i)(co-authored-by:.*(claude|anthropic|openai|codex|gemini|google|devin|cognition|cursor|copilot|ai|bot)|"
    r"generated\s+(with|by)\s+(claude|devin|codex|gemini|cursor|ai)|"
    r"🤖\s*generated)"
)
EMPTY_FILLER_RE = re.compile(r"^(无|略|见\s*diff|同上|已完成|已验证|已测试|pass|ok)[。.\s]*$", re.I)
DATED_PRIVATE_DOC_RE = re.compile(
    r"\bdocs/(dispatch|work-logs|decisions|debug|code-review|codex|devin-subprocess|requirements|development|refactor|references)/\d{4}-\d{2}-\d{2}[^\s`)]*"
)
LOCAL_ABS_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_])(/home/[A-Za-z0-9_.-]+/|/Users/[A-Za-z0-9_.-]+/|/mnt/[a-z]/|[A-Za-z]:\\Users\\)"
)
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("PEM 私钥标记", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("URL 内嵌认证信息", re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@`<>]+:[^/\s@`<>]+@")),
    ("Bearer 凭据", re.compile(r"(?i)\bBearer\s+(?!<)[A-Za-z0-9._~+/=-]{8,}")),
    (
        "密钥/令牌前缀串",
        re.compile(
            r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{16,}|glpat-[A-Za-z0-9_-]{12,}|"
            r"AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|"
            r"[A-Za-z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|APIKEY|API_KEY)_[A-Za-z0-9_-]{4,})\b"
        ),
    ),
    (
        "疑似明文凭据赋值",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret|password|passwd|access[_-]?token|auth[_-]?token)\s*[:=]\s*"
            r"['\"]?(?!(?:SET|EMPTY|REDACTED|TRUE|FALSE|NONE|NULL|<))[A-Za-z0-9._~+/=-]{8,}"
        ),
    ),
)
PRIVATE_IPV4_RE = re.compile(
    r"(?<![0-9.])(?:10\.(?:\d{1,3}\.){2}\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|"
    r"172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})(?![0-9.])"
)
INTERNAL_DOMAIN_RE = re.compile(
    r"\b[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9-]+)*\.(?:internal|local|lan|corp|intranet)\b",
    re.I,
)
INTERNAL_SHORT_ID_RE = re.compile(r"(?<![A-Za-z0-9_./-])(?:[DK]\d{1,4}|[LA]\d{2,4})(?![A-Za-z0-9_.-])")


def line_of_match(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def is_git_tracked(rel_path: str) -> bool:
    r = subprocess.run(["git", "ls-files", "--error-unmatch", rel_path], capture_output=True)
    return r.returncode == 0


def check_message(text: str, label: str, public_repo: bool = False) -> list[str]:
    errors: list[str] = []
    lines = [l.rstrip("\r") for l in text.strip().splitlines()]
    if not lines:
        return [f"[{label}] 提交信息为空"]
    title = lines[0].strip()
    if title.startswith("Merge "):
        return []
    if not HEADER_RE.match(title):
        errors.append(f"[{label}] 标题不符合 '<type>[optional(scope)][!]: <具体变化>' 格式: {title!r}")
    if title.endswith(("。", ".")):
        errors.append(f"[{label}] 标题末尾不应带句号: {title!r}")
    if len(lines) < 3 or lines[1].strip() != "":
        errors.append(f"[{label}] 标题与正文之间必须保留一行空行")

    body = "\n".join(lines[2:])
    for sec in REQUIRED_SECTIONS:
        if sec not in body:
            errors.append(f"[{label}] 正文缺少必填段落「{sec}」")

    if AI_ATTRIBUTION_RE.search(text):
        errors.append(f"[{label}] 检测到禁止携带的 AI 署名或工具生成尾注")

    # Check each section content is not trivial one-word filler
    current_sec = None
    sec_buf: dict[str, list[str]] = {}
    for line in lines[2:]:
        s = line.strip()
        matched_sec = next((sec for sec in REQUIRED_SECTIONS if s.startswith(sec)), None)
        if matched_sec:
            current_sec = matched_sec
            rest = s[len(matched_sec):].strip()
            sec_buf.setdefault(current_sec, [])
            if rest:
                sec_buf[current_sec].append(rest)
        elif current_sec and s and not s.startswith(("BREAKING CHANGE:", "Fixes:", "Refs:")):
            sec_buf[current_sec].append(s.lstrip("-* ").strip())

    for sec, content_lines in sec_buf.items():
        joined = " ".join(content_lines).strip()
        if not joined or EMPTY_FILLER_RE.match(joined):
            errors.append(f"[{label}] 段落「{sec}」内容为空或仅含无信息占位词: {joined!r}")

    for desc, pat in SECRET_PATTERNS:
        m_sec = pat.search(text)
        if m_sec:
            errors.append(f"[{label}] 第 {line_of_match(text, m_sec.start())} 行疑似包含敏感凭据（{desc}，已隐去匹配值）")

    if public_repo:
        for m in DATED_PRIVATE_DOC_RE.finditer(text):
            if not is_git_tracked(m.group(0)):
                errors.append(
                    f"[{label}] --public-repo 模式下第 {line_of_match(text, m.start())} 行禁止引用未入库的私有日期产物路径（已隐去匹配值）"
                )
        m_abs = LOCAL_ABS_PATH_RE.search(text)
        if m_abs:
            errors.append(
                f"[{label}] 第 {line_of_match(text, m_abs.start())} 行禁止携带本机个人目录绝对路径（已隐去匹配值）"
            )
        m_ip = PRIVATE_IPV4_RE.search(text)
        if m_ip:
            errors.append(
                f"[{label}] --public-repo 模式下第 {line_of_match(text, m_ip.start())} 行禁止携带内网 IPv4 地址（已隐去匹配值）"
            )
        m_dom = INTERNAL_DOMAIN_RE.search(text)
        if m_dom:
            errors.append(
                f"[{label}] --public-repo 模式下第 {line_of_match(text, m_dom.start())} 行禁止携带内部域名（已隐去匹配值）"
            )
        m_id = INTERNAL_SHORT_ID_RE.search(text)
        if m_id:
            errors.append(
                f"[{label}] --public-repo 模式下第 {line_of_match(text, m_id.start())} 行禁止携带脱离外部台账不可读的内部短编号（已隐去匹配值）"
            )

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="检查 Git 提交信息四段自包含格式与公开边界")
    parser.add_argument("rev_range", nargs="?", help="Git 提交或范围，如 HEAD 或 main..HEAD")
    parser.add_argument("--file", "-f", help="待提交的 commit message 草稿文件路径")
    parser.add_argument("--public-repo", action="store_true", help="开启公开产品仓四禁检查（拦截未入库私有治理文档路径）")
    args = parser.parse_args()

    all_errors: list[str] = []
    if args.file:
        msg = Path(args.file).read_text(encoding="utf-8")
        all_errors.extend(check_message(msg, args.file, args.public_repo))
    elif args.rev_range:
        revs = subprocess.check_output(["git", "rev-list", args.rev_range], text=True).splitlines()
        if not revs and ".." not in args.rev_range:
            revs = [args.rev_range]
        for rev in revs:
            msg = subprocess.check_output(["git", "log", "-1", "--format=%B", rev], text=True)
            all_errors.extend(check_message(msg, rev[:8], args.public_repo))
    else:
        parser.print_help()
        return 2

    if all_errors:
        for e in all_errors:
            print("FAIL:", e, file=sys.stderr)
        return 1
    print("PASS: 提交信息格式与自包含基础门禁检查通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
