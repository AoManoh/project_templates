---
name: multi-agent-orchestration
description: >-
  在需要将复杂任务拆分为多会话并行调研、多角色开发与独立审查，或由用户指示使用 Herdr 派活面板调度多 Agent 时使用。
  默认禁用进程内不可见的黑盒内置 subagent，统一在 Herdr 新建可视会话窗格并显式指定模型，通过落盘任务书（docs/dispatch/）、
  回执锚点与派活面板脚本通信监控。单线程 2-3 次工具读取即可完成的局部任务不使用；用户显式点名 codex exec 或 Devin ACP 子进程时分别转交对应执行器技能。
---

# 多会话编排与派活面板治理 Skill

**skill_id**: `multi-agent-orchestration`
**版本**: 1.0.0
**output_dir**: `docs/dispatch/`
**SPEC**: [SPEC.md](./SPEC.md)

## 1. 角色边界与启用门槛

本 Skill 定义主控会话在多 Agent 协作中的分工、可视窗格启动、任务书通信、上下文缓存保护与回收清场规范。它负责**怎么拆单、怎么派活、怎么监工和清场**；子会话接单后具体执行开发、调试、审查或 Git 操作时，仍须遵守对应领域的主治理 Skill。

### 1.1 何时启用 vs 何时禁用

- **严禁滥用**：单会话 2–3 次搜索或文件读取即可查清的局部修复、简单问答，严禁开启子会话（每多开一个交互会话会拉起一整套伴生 MCP 进程，消耗数百 MB 内存与额外前缀成本）。
- **应当启用**：
  1. 跨 3 个以上正交模块或长历史语料的并行只读取证；
  2. 高风险方案、跨层改动或上线前的**异构模型独立对抗审查**（写代码与做审查分属不同会话/不同模型家族）；
  3. 经用户批准预算与范围的多工作树并行实现或基准评测。

### 1.2 与底层单 CLI 执行器的分工

- 本 Skill 是**跨客户端顶层编排协议**（兼容 `agy`、`codex`、`devin`、`claude` 在 `herdr` 可视窗格内协同）。
- `@.agents/skills/codex-orchestration/SKILL.md` 与 `@.devin/skills/devin-subprocess-governance/SKILL.md` 属于 `explicit-only` 底层单工具执行器，仅在用户明确点名调用 `codex exec` 非交互批处理或 Devin ACP / `devin -p` 子进程时按需加载。

## 2. 四条核心硬红线

1. **禁用黑盒内置 subagent，统一走 Herdr 可视窗格**：
   - 默认禁止调用宿主进程内不可见的内置 `invoke_subagent` / `run_subagent` / `Task` 工具（黑盒后台运行让用户看不到实时进度、卡死无感知且无法中途介入）。
   - 必须在 `herdr` 中新建可视标签页或分屏窗格（带 `--no-focus` 不抢用户焦点），启动子 Agent 会话，并在单独窗格运行派活面板脚本 `[scripts/dispatch-board.py](./scripts/dispatch-board.py)`。若当前不在 Herdr 环境（`HERDR_ENV != 1`），先向用户说明并确认执行方式。
2. **显式锁定模型与递归深度**：
   - 启动任何子会话必须在命令行显式传入 `--model <模型全名>`（或 `-m`），**严禁省略模型参数依赖客户端当前全局默认配置**；启动后立即读取窗格底部状态栏核对实际生效的模型名。
   - 锁定**递归深度 = 1**：任务书明令禁止子会话再次派生下级子会话或内置子代理。
3. **项目目录硬隔离与宿主机内存预检**：
   - 启动新会话前先跑 `free -h`，可用内存低于约 `2 GiB` 时禁止增开会话，须先回收闲置窗格。
   - 查询 Herdr 会话列表或宿主机进程时，**必须按当前项目工作目录（`cwd`）过滤**，严禁读取、打断、压缩或关闭本机其他项目的会话，严禁运行无差别 `pkill -f` / `killall`。
4. **落盘任务书通信，禁读子窗口全量日志**：
   - 总控不干重活（不跑全量慢测试、不整读几十 MB 原始日志）；完整上下文写入任务书 `docs/dispatch/YYYY-MM-DD-<batch>-<role>.md`，窗格只发一行指向任务书的简短指令；验收只读回执小节、交付报告与窗格末尾数行状态，严禁把子窗格完整工具调用流拉进总控上下文。

## 3. 标准派活与派活面板闭环流程

```text
1. 预检资源与面板：查 free -h >= 2GiB；核对派活面板窗格正在刷新且唤醒目标指向当前总控窗格（重启面板前必跑 selftest）
   |
2. 编写落盘任务书：写入 docs/dispatch/YYYY-MM-DD-<batch>-<role>.md（含六段契约、绝对路径、禁区、验收命令、## 回执 锚点）
   |
3. 开可视窗格起会话：herdr tab create / pane split (--no-focus) -> herdr agent start <tag> --kind <cli> --pane <id> -- --model <model>
   |
4. 登记面板并派发：dispatch-board.py add <TASK_ID> <ROLE> <tag_or_session> "<任务书>#回执 X" -> dispatch-board.py send <TASK_ID> "<短指针指令>"
   |
5. 监控与缓存保护：总控空闲等待面板自动唤醒；遇瞬时断网/429 对原会话发 continue 保缓存，遇额度耗尽连发 3 次未恢复即停发上报
   |
6. 三查验收与清场：按“产物、用量、行为”三查核对回执 -> 面板 close & ack -> 子会话 /exit 并关窗格释内存 -> 清理一次性会话记录与废弃 worktree
```

## 4. 任务书六段契约与回执防误判纪律

每份任务书必须交代清楚以下六项（模板见 [SPEC.md](./SPEC.md) §2）：
- **WHY & WHAT**：背景目标与交付物精确路径；
- **WHERE**：全部使用**绝对路径**（区分项目治理根与代码子仓库/独占 worktree 路径）；涉及写代码时必须分配独立分支与 worktree，并按 `@.agents/skills/git-governance/SPEC.md` §11.1 取得 write claim；
- **HOW MUCH**：单命令限时（`<= 3` 分钟）、单次输出行数上限（约 100 行内，大输出存临时文件筛选读取）、费用或请求条数上限；
- **DONE**：可执行的验证命令、退出码要求与回执必填项；
- **DON'T**：禁调用内置 subagent、禁读 `.env*` 明文值、禁在子窗格弹选择题干等用户、禁私自 `git push` 或越界改任务书外文件；
- **回执写入铁律（防派活面板误判完工）**：
  - 子会话开工第一步用 `date '+%F %T'` 取实测时间，在自己负责的 `## 回执` 小节下**只写唯一一行 `- 开始时间：YYYY-MM-DD HH:MM:SS`**，完工前严禁在该小节写任何其他占位文字；
  - 全部任务与验证做完后，再用 `date '+%F %T'` 写入 `- 完成时间：YYYY-MM-DD HH:MM:SS`、结果摘要、验证退出码与四项改进反馈，随后停机待命。

## 5. 渐进加载路由

| 当前动作 | 按需读取章节 |
|---|---|
| 首次搭建或重启 Herdr 派活面板、排查面板不唤醒 | [SPEC.md](./SPEC.md) §1 + `python3 .agents/skills/multi-agent-orchestration/scripts/dispatch-board.py --help` |
| 编写开发 / 只读调研 / 异构独立审查任务书 | [SPEC.md](./SPEC.md) §2 |
| 选择模型档位、控制上下文缓存悬崖（300k–400k）与错误恢复 | [SPEC.md](./SPEC.md) §3–§4 |
| 子会话交回后的“产物、用量、行为”三查验收与彻底清场回收 | [SPEC.md](./SPEC.md) §5 |

## 6. 退出门禁

1. 所有派出的子会话均已交回含实测 `- 完成时间：` 的回执，且经总控完成产物、用量、行为三项核查（含独立重跑或核对关键验证退出码）。
2. 派活面板中已完成任务均已 `close`，未读提醒均已 `ack`。
3. 一次性子会话均已退出、对应临时窗格已关闭（伴生 MCP 进程已随窗格释放）、本地一次性会话存储记录与不再保留的临时目录/worktree 已按授权清理并复核不存在；需跨批次保留的分支或 worktree 已在 `@docs/decisions/project-state.md` 登记责任人与退出条件。
