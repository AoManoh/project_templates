---
name: devin-subprocess-governance
description: >-
  用户明确要求通过 Devin 子进程分发任务时使用。批量、同类、无需仓库工具且可机械校验的文本或 JSON
  条目使用 batch-inference 模式，由一个 ACP session/prompt 通过 ask_user_question 连续处理；读取仓库、
  修改代码或运行命令的作业使用 development-job 模式，每项作业独占 worktree 和 devin -p session。
  本 Skill 负责公共 prompt 前缀、并发上限、用量与 Cached Input 回执、session 归属和显式回收，
  不替代 development-governance、code-review 或 git-governance。未获用户明确委派授权时不触发。
argument-hint: "[batch-inference|development-job|cleanup]"
allowed-tools:
  - read
  - grep
  - glob
  - exec
triggers:
  - user
  - model
---

# Devin 子进程治理 Skill

**skill_id**: `devin-subprocess-governance`
**版本**: 1.0.1
**output_dir**: `docs/devin-subprocess/`
**SPEC**: [SPEC.md](./SPEC.md)

## 1. 角色与边界

本 Skill 是 Devin 子进程执行提供器。当前需求、开发、调试、审查或 Git owner 继续决定业务目标、验收、代码质量和提交内容；子进程输出只是候选实现或支持证据，必须由当前 owner 读取真实文件和运行结果后裁决。

只处理两种模式：

| 模式 | 适用条件 | 执行通道 |
|---|---|---|
| `batch-inference` | 多个同类条目互相独立；只输出文本或 JSON；不读写仓库、不运行命令；单条结果可机械校验 | `devin acp` 的单次 `session/prompt` 加 `ask_user_question` 续答链 |
| `development-job` | 一项作业需要读取仓库、修改代码或运行命令；一项作业可以包含一组成因相关的改动 | 独立 worktree 中的单次 `devin -p` 子进程 |

不同角色、不同判据或不同代码作业不得为了减少对话数塞进同一 ACP 续答链。主 Agent 可以按需求并发启动多个 `development-job`；每项作业独占 worktree、运行目录和 session 记录。

内置 `run_subagent` 和其他模型提供器不属于本 Skill。常规需向用户展示实时进度、支持人工随时介入的交互式多会话协作，统一走 `@.agents/skills/multi-agent-orchestration/SKILL.md`（Herdr 可视窗格 + 派活面板），仅在用户显式点名调用 Devin ACP 批量推理或 `devin -p` 子进程时才进入本 Skill。

## 2. 进入门禁

执行前必须同时满足：

1. 用户已明确要求使用 Devin 子进程；不得仅因任务较大自行产生模型费用。
2. 已选择唯一模式；需要仓库工具的作业不得使用 `batch-inference`。
3. 已明确模型、最大对话数、并发数、超时和输出目录。
4. 公共 prompt 与作业特有内容已经分离；相同角色和模型使用字节一致的公共前缀。
5. `development-job` 已由当前 owner 定义任务和验收，并按 `git-governance` 为每项写任务分配独立 worktree；子进程不得创建 commit。
6. 真实收益试验已确定 `sudo -n windsurf-gate usage` 的前后取样点。

进入任何 Git 写入、暂存或提交动作前，必须加载 `git-governance` 的对应规范；本 Skill 不授权 Git 动作。

## 3. 最小工作流

### 3.1 `batch-inference`

1. 准备任务说明和 JSONL 条目。
2. 先执行 `--dry-run`，读取预计对话数；超过用户预算时不启动。
3. 每个 ACP session 只发送一次 `session/prompt`；后续条目全部通过 ask 回答通道送入。
4. 每段记录输入、输出、Cached Input、实际模型、延迟、格式问题和工具调用。
5. 达到轮数、上下文或实际对话上限时关闭当前 session；剩余条目由新 session 继续。
6. 输出逐条结果、回执、session 清单和汇总；默认保留 session。

### 3.2 `development-job`

1. 当前 owner 准备公共角色说明和单项作业说明，并提供 clean、独占的 worktree。
2. 包装器记录 worktree 的基线 OID 和运行前 session 集合。
3. 在该 worktree 中执行一次 `devin -p`；子进程可以修改文件和运行已授权命令，但不得 commit、push、创建其他子代理或接管其他 worktree。
4. 包装器记录退出码、stdout、stderr、最终 HEAD、改动路径和运行后新增 session。
5. 最终 HEAD 与基线不同，或无法唯一识别本作业 session 时，本次 handoff 失败；不得自动 reset、删除提交或猜测 session 归属。
6. 主 Agent 读取真实 diff 和验证结果，决定接受、返工或进入提交系列组装。

## 4. 缓存与对话计量

ask 续答只减少对话次数，不减少上下文 token。缓存优化只针对供应商 Prompt Prefix Cache：

- 公共角色、治理约束和输出契约放在 prompt 前部；
- job ID、worktree、基线、具体条目和具体需求放在公共前缀之后；
- 相同角色和模型使用完全一致的公共前缀，不在其中写时间戳、随机数或运行路径；
- 不为追求缓存加入无业务内容的填充文本，也不在没有实测证据时增加预热或延迟并发；
- 运行摘要保留原始 Input、Output 和 Cached Input 计数；真实收益由 ACP 回执和 WindsurfGate 前后差值共同判断；
- 注意供应商超长上下文计费阶梯断崖（例如部分模型在单会话总上下文跨过 200K–272K tokens 后单价翻倍）：`--session-max-context-tokens` 应设在该模型超长计费阈值安全线以内，触发阈值即主动切新 ACP session，避免为省一次对话而触发整链高倍率计费。

## 5. 开发作业的提交系列门禁

子进程只交付未提交的成组变更，并提供 baseline OID、改动范围和验证结果。主 Agent 接收 handoff 后必须加载 `git-governance` SPEC §8.3，由该节唯一裁决中心变化拆分、集成 worktree、逐 commit 编译与全量测试、系列决定记录和末尾整组验收。

缺少 `git-governance` 要求的逐 commit 证据时，不得把整组变更压成一个 commit，也不得声明子进程结果已经整合。

## 6. Session 回收

运行结束只关闭进程并记录 session，不自动删除。需要回收时：

1. 从本次运行的 `sessions.jsonl` 或 `run.json` 读取准确 session ID；
2. 向用户列出待删除 ID；
3. 用户针对该列表确认后执行 cleanup 子命令；
4. cleanup 只调用 `devin rm <id> --force` 删除清单内 session，并逐项记录结果；
5. 再次执行 `devin list --format json`，确认成功项已经不存在。

不得通过标题、时间范围或模糊前缀批量删除 session。

## 7. 退出门禁

只有以下证据齐全时，本 Skill 才能退出：

- 模式、模型、公共前缀哈希、实际对话数和 session ID 可追溯；
- 批量条目均有结果或明确失败码，实际对话数未超过上限；
- 开发作业的 HEAD 未被子进程改变，真实改动可由主 Agent审查；
- Cached Input 只按实际计数汇报，没有把理论优化写成已命中；
- Git 提交系列满足对应 owner 和 `git-governance` 门禁；
- session 已明确保留，或已在用户确认后定向回收并验证。
