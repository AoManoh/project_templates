# Devin 子进程治理规范

**版本**: 1.0.1
**适用范围**: Devin CLI 3000.10.27 下的 ACP 批量推理、`devin -p` 开发作业、Prompt Prefix Cache 观测、session 归属与显式回收

## 1. Owner 与模式选择

本 Skill 只拥有 Devin 子进程调用链和运行证据，不取得需求、开发、调试、审查或 Git owner。

| 条件 | 模式或处理 |
|---|---|
| 多个同类条目、无仓库工具、只输出文本或 JSON、可机械校验 | `batch-inference` |
| 读取仓库、修改文件或运行命令的一项开发作业 | `development-job` |
| 不同角色、判据、模型或输出契约 | 分开运行，不共享 ACP 链 |
| 多个不同开发作业 | 每项作业独立调用 `development-job`，可在不同 worktree 并发 |
| 用户未明确授权 Devin 子进程和模型费用 | 不运行（交互式可视多会话协作统一走 `@.agents/skills/multi-agent-orchestration/SKILL.md`） |

`batch-inference` 的 ask 链降低对话次数；`development-job` 的并发作业保持隔离。每次 `development-job` 调用占用一次 `devin -p` 对话，主 Agent 在并发启动前必须列出作业数并核对用户批准的总对话上限。两种模式都通过稳定公共前缀争取供应商 Prompt Prefix Cache，但不得为了缓存把不同作业合并成一个上下文。

## 2. 公共 Prompt 合约

公共 prompt 必须按以下顺序构造：

```text
固定执行边界
固定角色与判据
固定输出契约或 schema
固定续答/交付协议
--- 以下为作业特有内容 ---
job、worktree、基线、条目或需求
```

约束：

1. 公共前缀使用 UTF-8 编码和 `\n` 换行；同一运行内按字节计算 SHA-256。
2. 时间戳、run ID、session ID、worktree 路径、条目 ID 和具体需求不得出现在公共前缀。
3. 同一批次的每个 session 都记录 `prompt_prefix_sha256`；出现多个哈希时运行失败。
4. 不添加无业务含义的缓存填充，不对缓存最小长度作未经实测的假设。
5. `cached_tokens` 保留 ACP `usage_update` 暴露的原始值；不把自定义比例命名为供应商缓存命中率。

## 3. `batch-inference` 输入与命令

条目文件使用 JSONL，每行至少包含：

```json
{"id":"item-1","text":"待处理内容"}
```

其他字段原样写入最终输出的 `meta`。

运行命令：

```bash
python3 .devin/skills/devin-subprocess-governance/scripts/devin_acp_batch.py run \
  --model <model> \
  --items <items.jsonl> \
  --system-file <task.md> \
  --out-dir <docs/devin-subprocess/run-id> \
  --workers <n> \
  --session-turns <n> \
  --session-max-context-tokens <n> \
  --max-conversations <n> \
  [--expect-json] \
  [--require-keys key1,key2] \
  [--batch-size <n>] \
  [--dry-run]
```

输入门禁：

- `workers`、`session-turns`、`session-max-context-tokens`、`max-conversations` 和 `batch-size` 必须是正整数；
- ID 必须唯一；
- 输出目录在非 dry-run 时必须不存在或为空，防止不同运行的回执混合；
- `batch-size > 1` 时强制要求 JSON 数组；
- 预计对话数超过 `max-conversations` 时退出码为 2，且不得启动 ACP；
- 输入中含有需要仓库读取、文件修改或命令执行的指令时，调用方必须改用 `development-job`。

## 4. ACP 会话与对话计数

一个 ACP session 的正常生命周期固定为：

```text
启动 devin acp
→ initialize
→ session/new
→ session/set_mode ask
→ 一次 session/prompt
→ 零到多次 ask 回答
→ 发送“结束”
→ 关闭进程
```

强制条件：

1. `session/set_mode ask` 被拒绝时立即失败，不在未知模式继续。
2. 每个 `AcpSession` 最多调用一次 `run_chain`，因此最多发送一次 `session/prompt`。
3. `conversations` 按实际发送的 `session/prompt` 次数记录；`sessions_opened` 单独记录成功取得 ID 的 session 数。
4. 每次准备新建 session 前以锁保护对话预算；达到上限后不再启动。
5. 正常链中格式错误可以通过下一次 ask 回答要求重写一次，不增加 `session/prompt`。
6. ACP 协议错误或超时允许把当前批次放回队列，在新 session 中重做一次；重试会占用新的对话预算。
7. 模型没有调用 ask 而提前结束时，链尾文本只处理当前批次；剩余批次由新 session 处理，不在原 session 发送第二个 prompt。

预计对话数按当前队列、并发 worker、每会话轮数和每轮条目数计算。上下文提前达到上限或协议重试可能增加实际对话数，因此运行时上限以实际计数为准。设置 `--session-max-context-tokens` 时必须低于目标模型的超长上下文高倍率计费阶梯阈值（如 200K/272K tokens 安全线内），避免续答链膨胀越过计费断崖。

## 5. ACP 输出校验

文本输出只检查非空；JSON 输出检查：

- 能解析为要求的对象或对象数组；
- 单对象包含全部 `require_keys`；
- 数组中每个元素包含 `id` 和全部 `require_keys`；
- 数组 ID 与本批输入 ID 集合完全相同；
- 不允许重复、缺失或额外 ID。

ACP session 中出现除 `ask_user_question` 之外的工具调用时，对应批次标记 `TOOL_POLICY_VIOLATION`，不得把格式正确当作有效结果，也不得在同一 session 要求重写。

`valid` 仅表示通过上述机械校验和工具策略，不表示业务判断正确。当前 owner 必须按任务验收处理结果。

## 6. ACP 运行产物

每次运行写入：

```text
<out-dir>/
├── outputs.jsonl
├── receipts.jsonl
├── sessions.jsonl
├── summary.json
├── raw/
├── transcripts/
└── workdir/
```

`receipts.jsonl` 每次回答或失败至少记录：

```text
receipt_id、item_ids、session_id、turn_index、attempt、model、served_model、
input_sha256、output_sha256、prompt_prefix_sha256、usage、requests、context_used、
latency_s、tool_calls、valid、problems、failure_code、ts
```

`summary.json` 至少记录：

```text
run_id、model、items_total、items_done、items_valid、items_invalid、items_not_run、
estimated_conversations、max_conversations、conversations、sessions_opened、segments、
usage_tokens、served_models、failure_codes、prompt_prefix_sha256、session_ids、elapsed_s
```

## 7. ACP Session 回收

运行命令默认不删除 session。回收命令：

```bash
python3 .devin/skills/devin-subprocess-governance/scripts/devin_acp_batch.py cleanup \
  --out-dir <run-dir> \
  --confirm-run-id <summary.json 中的 run_id>
```

`sessions.jsonl` 必须同时记录准确 session ID 和创建该 session 的 workdir。调用方先向用户展示待删除 ID；cleanup 只处理该文件中的 ID，在各自 workdir 执行 `devin rm` 和 `devin list --format json`，写出 `cleanup.json` 并检查成功删除的 ID 已不存在。不能从旧记录取得 workdir 时，只允许回退到该运行的 `<out-dir>/workdir`。确认值不匹配时拒绝执行。

## 8. `development-job` 输入与命令

主 Agent 必须先按 `git-governance` 准备 clean、独占的 worktree。子进程包装器不创建或删除 worktree、branch、claim 或 commit。

运行命令：

```bash
python3 .devin/skills/devin-subprocess-governance/scripts/devin_job.py run \
  --model <model> \
  --workdir <worktree> \
  --common-file <stable-role-and-contract.md> \
  --task-file <job-specific-task.md> \
  --out-dir <docs/devin-subprocess/run-id> \
  --permission-mode <mode> \
  --timeout <seconds>
```

进入门禁：

1. `workdir` 必须是 Git worktree，且 staged、unstaged 和 untracked 状态为空。
2. `out-dir` 必须位于子进程 worktree 之外，防止 prompt、stdout 和运行记录混入待交付 diff。
3. `common-file` 只放相同角色作业共用的稳定指令；`task-file` 放当前作业的全部可变信息。
4. 当前 owner 已明确子进程允许修改的范围、验证入口和禁止操作。
5. 子进程公共契约明确禁止 commit、push、创建子代理和修改其他 worktree。
6. `permission-mode` 必须由当前 owner 根据作业授权显式选择，不由脚本扩大权限。

包装器按以下顺序执行：

1. 读取 baseline HEAD 和 clean 状态；
2. 执行 `devin list --format json` 保存运行前 session ID；
3. 生成公共前缀哈希和完整 prompt 文件；
4. 在 worktree 中执行一次 `devin -p`；
5. 读取最终 HEAD、完整工作树状态和运行后 session 集合；
6. 以运行前后 ID 集合差和 canonical worktree 路径识别本作业 session；
7. 写出 `run.json`、`stdout.txt`、`stderr.txt` 和生成的 prompt。

最终 HEAD 与 baseline 不同，说明子进程创建了 commit。本次运行标记 `CHILD_CREATED_COMMIT` 并停止 handoff；包装器不得 reset、revert 或删除该 commit。

同一 worktree 新增 session 不是恰好一个时，运行标记 `SESSION_ID_AMBIGUOUS`。所有候选 ID 都写入记录，但不得猜测哪一个属于本作业。

## 9. 开发作业运行产物与回收

`run.json` 至少记录：

```text
run_id、model、workdir、baseline_oid、final_oid、changed_paths、process_exit_code、
prompt_prefix_sha256、session_ids、status、failure_codes、started_at、finished_at
```

回收命令：

```bash
python3 .devin/skills/devin-subprocess-governance/scripts/devin_job.py cleanup \
  --out-dir <run-dir> \
  --confirm-run-id <run.json 中的 run_id>
```

只有 `run.json` 中唯一归属或由用户逐项确认的 session 才能进入 cleanup。session 删除不代表 worktree 或 branch 可以删除；其生命周期继续由 `git-governance` 裁决。

## 10. 子进程成组变更的 Git handoff

子进程 handoff 必须提供未提交变更所在 worktree、baseline OID、最终 HEAD、完整改动路径和子进程验证结果。最终 HEAD 与 baseline 不同时停止 handoff，不替主 Agent改写历史。

主 Agent 接收 handoff 后必须加载 `.agents/skills/git-governance/SPEC.md` §8.3。中心变化拆分、集成 worktree、逐 commit 编译与全量测试、系列决定记录和末尾整组验收只由该节裁决，本 Skill 不维护第二份 Git 流程。

## 11. 缓存与真实收益验收

缓存验收针对 WindsurfGate `Cached Input` 和 ACP `cached_tokens`，对话验收针对 WindsurfGate `对话次数`。

真实试验必须：

1. 用户先确认模型、条目或作业、最大对话数和可接受费用。
2. 立即执行 `sudo -n windsurf-gate usage`，保存时间和完整输出。
3. 执行受控 Skill 运行，不穿插其他已知模型任务。
4. 立即再次执行同一命令。
5. 记录总量及目标模型行的 `对话次数`、`Agent Messages`、Input、Output、Cached Input 和成本差值。
6. 与 `summary.json`、`receipts.jsonl` 或 `run.json` 对账。
7. ACP 批量收益只在“处理 N 个条目，实际增加 K 次对话且 K < N”时成立。
8. 缓存收益只按实际 Cached Input 增量和逐请求 `cached_tokens` 陈述；没有对照证据时只报告观测值，不声明某项模板改动降低了费用。
9. 试验后列出新增 session；获得用户确认后 cleanup，并用 `devin list --format json` 验证删除结果。

## 12. 本地验证

不调用真实模型的验证入口：

```bash
python3 -m py_compile \
  .devin/skills/devin-subprocess-governance/scripts/*.py \
  .devin/skills/devin-subprocess-governance/tests/*.py

python3 -m unittest discover \
  -s .devin/skills/devin-subprocess-governance/tests \
  -p 'test_*.py' -v

devin skills show devin-subprocess-governance
```

本地测试必须覆盖：

- 一个 ACP session 中多个条目只发送一次 prompt；
- 公共前缀哈希在并发 session 中一致；
- 实际对话上限；
- JSON 数组 ID 和字段校验；
- 工具调用违规；
- 默认保留与定向 cleanup；
- development-job 的 clean 基线、HEAD 不变、session 识别和 commit 违规；
- 相同公共文件、不同任务文件生成相同公共前缀哈希。

## 13. 版本边界

本实现以 Devin CLI 3000.10.27 和 2026-09-15 至 2026-09-16 的本机 ACP/WindsurfGate 观测为当前事实。升级 Devin CLI 后，首次真实运行前必须重新执行本地协议测试和小规模对话计量，不把旧阈值直接外推为新版本事实。

## 14. 版本历史

| 版本 | 日期 | 变更说明 |
|------|------|----------|
| 1.0.0 | 2026-09-16 | 初始版本，定义 `devin acp` 批量续答链、`devin -p` 隔离开发作业、公共前缀哈希、用量对账与定向回收契约 |
| 1.0.1 | 2026-12-11 | 明确与 `multi-agent-orchestration`（Herdr 可视子会话）的路由边界；补充 `--session-max-context-tokens` 防超长上下文高倍率计费阶梯断崖说明 |
