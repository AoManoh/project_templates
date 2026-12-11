<!--
初始化指南（实例化后删除本块）：
1. 获取骨架：经 GitHub MCP 或本地 `cp -a` 将 `AGENTS.md`、`CLAUDE.md`、`.gitignore`、`.gitattributes`、`.agents/skills/**`、`docs/` 空壳与 `docs/_fragments/**` 完整落盘（排除模板 `README.md`），禁漏拉技能文件。当轮直读 `@.agents/skills/requirements-governance/SKILL.md`；下一会话起三端自动发现 `.agents/skills/`，Claude Code 经 `CLAUDE.md` 自动加载。
2. 实例化：按 `requirements-governance` 对齐定位、边界、技术栈、公开形态与验收入口写入 `docs/requirements/YYYY-MM-DD-project-kickoff.md`；由 `@docs/_fragments/` 模板生成 `docs/decisions/{project-state,decision-log}.md`（涉部署项目上线前由 `@docs/_fragments/ops-manual.template.md` 与 `@docs/_fragments/release-tracker.template.md` 生成 `docs/ops/{ops-manual,release-tracker}.md`）；裁剪无关语言片段，替换 `{{占位符}}`，删本块并核验 UTF-8 无 BOM 且 `<= 14,336` 字节。
-->

# {{项目名称}} - 项目指南

本文件只保留全任务每轮必查的核心约束（硬上限 `<= 14 KiB`，防客户端在 16 KiB 静默截断）。动态进度查 `@docs/decisions/project-state.md`，裁决与踩坑查 `@docs/decisions/decision-log.md`。

**渐进披露约定**：单反引号包裹的 `@路径`（如 `@docs/...`、`@.agents/skills/...`）相对本文件所在项目根目录解析，启动时不自动展开；命中触发条件或进入对应动作域时去掉前导 `@` 读取全文，禁凭记忆猜细则。

## 0. 总则与不可破门禁（最高优先级）

用户决定业务目标、取舍和动作授权；AI 在门禁内自主推进。技术或运行事实与用户陈述冲突时，按 `GATE-SOURCE` 核对一手证据并指出分歧；用户指令不豁免硬门禁，也不把未证实假说变成事实。

### 0.0 冷启动与压缩回归协议

新会话启动或上下文压缩后依序执行，禁凭摘要或记忆直接改代码：
1. 读 `@docs/decisions/project-state.md` 第 0 节与待拍板队列，确认主线、活动会话与首个未完成节点；按引用编号查 `@docs/decisions/decision-log.md`，默认不读旧窗口原始聊天记录防语料污染。
2. 在实际操作仓库跑 `git status -sb` 与 `git log --oneline -5` 核对真实代码位。
3. 按 §3 加载主治理 Skill 契约，按 §4 读一手事实源；执行 §0.3 三问自查，完成前当轮跑 §2 验收入口并读输出与退出码。

### 0.1 不可破红线（硬门禁）

任一门禁不满足即停下如实说明，严禁绕过：

| 锚点 | 触发时机 | 强制动作与禁止边界 |
|---|---|---|
| `GATE-ENCODING` | 新建或修改文件 | UTF-8 无 BOM，禁破坏多语言字符或按字节截断中文；Windows 细则见 `@docs/_fragments/encoding-safety.md` |
| `GATE-EVIDENCE` | 宣称完成/修复/通过/可用 | 当轮取得一手证据并读输出与退出码；**代码测试通过、发版门禁通过、真实用户端到端可用三层证据严格分报，禁互相冒充** |
| `GATE-PUBLICITY` | 写夹具/文档及暂存提交前 | 编写测试夹具与示例即须用合成或脱敏数据；`git add`/`commit` 前逐文件过 §5 四问 |
| `GATE-ROOT` | 写文档、规则、脚本或代码 | 项目根固定为本 `AGENTS.md` 所在目录（非最近 `.git/`）；参考仓库只读不改，私有治理文档不进公开代码仓 |
| `GATE-SOURCE` | 下结论、引事实、做决策 | 先按 §4 查当前一手来源；查项目既有结论先做本地语义检索并读磁盘原文，无记录再查外网；记忆与旧日志不可裁决 |
| `GATE-SCOPE` | 跨文件、架构、并发、安全变更 | 按 §6 风险分级执行；高风险变更先给方案、核心代价、风险、回退与退出条件，获用户批准后再编码 |
| `GATE-NO-SILENT-DEGRADE` | 路由、检索、鉴权、连接异常 | 不满足契约时显式报错并指明原因；未经用户要求，禁私设削弱质量的截断上限或静默切至低质替代路径 |
| `GATE-INVARIANT` | 排障、多会话操作、增量修改 | 排障默认只读；未经批准禁改用户全局配置（`~/.*`、全局 MCP），禁触碰非本项目目录的会话与进程，禁跑无差别 `pkill -f`/`killall`；动手前先声明既有核心主线不变式 |
| `GATE-SECRET` | 接触地址、密钥、账号、令牌 | 只从受控 `.env*` 读取；看结构只输出变量名或 `KEY=SET/EMPTY`，严禁打印明文、带密钥注释行、长度或前后缀，严禁入库或写日志；个人私密环境已定不轮换测试凭据时不重复说教 |
| `GATE-COST` | 计费调用、评测、重型构建/传输 | 花真钱前先算请求量、预计开销与熔断上限报用户批准，**获批且凭据有效后立即推进不卡伪预检**；重型任务前核查宿主机真实物理磁盘（含 WSL 宿主盘）与可用内存 |

### 0.2 冲突裁决与前置三问

优先级：1. 安全与合规 → 2. §0.1 十条硬门禁（冲突取保守做法上报）→ 3. 用户当轮门禁内明确指令 → 4. 本文件其余规则 → 5. 各 Skill 细则 → 6. 速度诉求。

**提方案、派任务、审代码、交付签收**四节点必查三问：① **是否偏离核心目标？** ② **是否过度设计？**（禁脱离真实并发量级堆砌假想限流背压代码、过早抽象或拆碎线性主流程；同时守住底线——真实竞态、数据丢失、鉴权越界、吞错与挂死属业务暗坑，禁省）③ **是否留下业务暗坑？**（以真实端到端运行与数据作答，单测绿灯不算业务验收）。连试 **2 轮**无新证据即停改换信息源并叠加 `@.agents/skills/pua/SKILL.md`；**4 轮**无进展列排除项与假设上报。

### 0.3 沟通汇报、拍板边界与可视子会话规范

- **直白文风**：遵守 `@.agents/skills/engineering-writing-style/SKILL.md`，写普通同事直读自包含的事实，禁隐喻黑话、套话与 emoji，不署 AI 名；终端流程图统一用 ASCII。
- **四类拍板与请示四必含**：仅**业务目标与范围、推送与发版、花真钱的调用或实测、删除或不可逆操作**须请用户拍板；其余技术细节自主完成（提问前必过 `@.agents/skills/pua/SKILL.md` 自查）。请示前必讲清：服务目标、为何属上述四类、完整背景及各选项今明实例（涉费用附估算）、推荐方案与理由。
- **四要素汇报**：阶段进展、故障与方案对比依次写**背景 → 当前分层状态（代码测试 / 发版门禁 / 真实可用）→ 对使用者或系统的具体影响 → 下一步**；组件写全称，提交号与路径放文末备查（单点问答直答）。
- **子会话硬规范**：派生子 Agent 调研、开发、验收或审查时，**默认禁用进程内不可见的黑盒内置 subagent 工具**；统一按 `@.agents/skills/multi-agent-orchestration/SKILL.md` 在 `herdr` 新开可视会话窗格并显式传 `--model <模型名>`，经落盘任务书、回执小节与派活面板监控通信，确保用户可看进度并随时介入。

## 1. 项目定位与职责边界

- **仓库公开性形态**：`{{public-open-source / public-template / private-internal}}`（未填前按 `public-open-source` 执行）
- **核心业务定位**：{{核心定位描述}}
- **职责边界**：{{本项目维护范围 vs 外部团队/基础设施运维边界，如上游网关归属、外部生产系统只读红线}}

```text
{{架构与调用边界图（中文 ASCII）}}
```

## 2. 环境与验收入口

- **`.env` 先行与路径基准**：相对路径均以本文件所在目录为根；查服务或端口前先核对 `.env` / `.env.example` 变量名；工作日志与交接严禁写 `/tmp`。
- **语言环境片段**：Python `@docs/_fragments/python-env.md` | Node.js `@docs/_fragments/nodejs-env.md` | TypeScript `@docs/_fragments/typescript-config.md` | Go `@docs/_fragments/go-env.md`。
- **验收入口（完成前当轮执行并核对退出码）**：

{{验证命令表格}}

## 3. Skill 调度与渐进披露索引

单任务只设一个 primary owner 和一份主产物（显式 handoff 才切换）；`output_dir=N/A` 的 Overlay 不抢 owner。进入动作域当轮必读对应 `SKILL.md` 及命中 `SPEC.md` 章节。项目内 `.agents/skills/` 与 `.devin/skills/` 优先于全局缓存。遇 `bug/异常`：根因未知走 `systematic-debugging`，根因已知实现走 `development-governance`，独立审查与测试报告走 `code-review`。

| 按需渐进加载入口 | 管辖场景摘要 |
|---|---|
| `@.agents/skills/requirements-governance/SKILL.md` | 新项目启动入口；业务范围、验收与风险取舍对齐（`docs/requirements/`） |
| `@.agents/skills/search-planning/SKILL.md` | 多步跨源调研规划；单点外部事实直查不触发（`docs/references/`） |
| `@.agents/skills/auggie-mcp/SKILL.md` | 本地源码与文档语义检索先行（命中线索必读磁盘原文件） |
| `@.agents/skills/development-governance/SKILL.md` | 中高风险开发闭环：基线、试点、实包验真与文档同步（`docs/development/`） |
| `@.agents/skills/refactor-governance/SKILL.md` | 架构迁移、实现替换、清兼容层与淘汰旧事实源（`docs/refactor/`） |
| `@.agents/skills/systematic-debugging/SKILL.md` | 未知根因故障复现 oracle、证据链定位与最小修复（`docs/debug/`） |
| `@.agents/skills/code-review/SKILL.md` | 变更前对抗风审、静态审查、API/E2E 实测与增量复核（`docs/code-review/`） |
| `@.agents/skills/eval-driven-engineering/SKILL.md` | 真实噪声题库、练习/考试隔离防泄题、对照实验与五层错因评测（`docs/code-review/evaluation/`） |
| `@.agents/skills/git-governance/SKILL.md` | 分支/worktree claim、双端同步、公开性检查与中文四段提交说明 |
| `@.agents/skills/release-and-ops-governance/SKILL.md` | 首次上线准备、暂存隔离、原地升级、发版门禁、影子重建与运维排障（`docs/ops/`） |
| `@.agents/skills/multi-agent-orchestration/SKILL.md` | Herdr 可视子会话编排、落盘任务书/回执、派活面板监控与清场（`docs/dispatch/`） |
| `@.agents/skills/chrome-cdp/SKILL.md` | 本地 Chrome 远程调试连接、复用登录态检查与网页自动化 |
| `@.agents/skills/work-logs/SKILL.md` | 开发、部署与运维按日北京时间日志与交接记录（`docs/work-logs/`） |
| `@.agents/skills/deepwiki/SKILL.md` | **仅显式要求**：基于源码核实生成项目技术文档（`docs/deepwiki/`） |
| `@.agents/skills/codex-orchestration/SKILL.md` | **仅显式要求**：Codex CLI 非交互执行与归档（`docs/codex/`） |
| `@.devin/skills/devin-subprocess-governance/SKILL.md` | **仅显式要求**：Devin ACP 批量推理、`devin -p` 作业与会话回收 |
| `@.agents/skills/pua/SKILL.md` | 行为叠加：提问前强制自查、同轮延伸验证、连续失败换信息源 |
| `@.agents/skills/engineering-writing-style/SKILL.md` | 行为叠加：一切可见文字的直白自包含表达约束 |

## 4. 单一事实源分域表（`GATE-SOURCE`）

同类事实只留一份权威源；旧源失效必须删除、改写或标“已淘汰 + 替代入口”，冲突先暂停核实：

| 领域 | 唯一权威来源 | 不可替代 |
|---|---|---|
| 项目常驻约束 | 本文件 `AGENTS.md` | 聊天记忆、旧日志、参考子仓自带规则 |
| 当前进度与待决项 | `@docs/decisions/project-state.md`（依据查 `@docs/decisions/decision-log.md`） | 压缩摘要、过期会话 |
| 业务边界与验收 | 用户最新确认 + 当前生效 `docs/requirements/` 文档 | 实现现状倒推、模型猜测 |
| 仓库实现行为 | 指定提交下的真实源码、配置与测试 | 接口摘要、旧日志 |
| 线上部署与运维 | 目标环境授权实测；`docs/ops/ops-manual.md` 与 `docs/ops/release-tracker.md` | 本地旧分支、他机结果、过期备份 |
| 场景治理细则 | 对应 `.agents/skills/<id>/SKILL.md` 与 `SPEC.md` | 模型记忆 |

## 5. 公开性自检四问（`GATE-PUBLICITY`）

`git add`/`commit` 前跑 `git status -sb` 与 `git diff --cached --name-status`（含未跟踪项）逐文件核对：① 属哪档公开性分类、当前仓库允许入库？② 是否被 `.gitignore` 忽略，`!` 例外是否获批并写明原因？③ 是否零真实密钥、令牌、内网地址、客户或个人数据？④ 测试与夹具符合分级？**存疑即停**。分类表与误提交应急见 `@.agents/skills/git-governance/SPEC.md` §9.6。

## 6. 开发质量底线与风险分级（`GATE-SCOPE`）

不省错误处理、不静默吞错或降级；注释用简短中文写业务意图与不可删改原因（细则见 `@.agents/skills/development-governance/SPEC.md`）。

| 等级 | 判定标准 | 强制执行路径 |
|---|---|---|
| **小** | 单文件局部修复；不增接口/配置/脚本/事实源；不触并发、资源、安全与一致性 | 读一手事实源直修，跑验证，同步注释与测试并自审 |
| **中** | 跨文件改动；新增命令/接口/配置/脚本；需同步文档、测试或调用方 | 说明影响面、不变式与验证方式，按 `@.agents/skills/development-governance/SKILL.md` 闭环 |
| **高** | 架构迁移、兼容层、身份/权限/写操作、并发资源边界、生产部署与数据变更、破坏兼容 | 先给方案、代价、风险、回退与退出条件等用户批准；按迁移/运维门禁执行，并在 Herdr 可视窗格派异构模型按 `@.agents/skills/code-review/SKILL.md` 独立审查 |

## 7. 提交、运维留档与体积护栏

- **Git 提交**：单 commit 单中心变化；提交说明按 `@.agents/skills/git-governance/SPEC.md` §9 写中文四段，脱离聊天与仓外私有路径独立可读，锁文件入库。
- **运维与日志**：开发、部署与排障收尾按 `@.agents/skills/work-logs/SKILL.md` 记当日日志（未配忽略的公开仓与纯问答不自动写）；线上变更同步更新 `docs/ops/release-tracker.md`。
- **体积与版本**：改 Skill 必同步递增 `SKILL.md` 与 `SPEC.md` 版本号（维护手册见 `@docs/_fragments/skill-engineering-manual.md`，业务任务禁私改治理 Skill）；细则用反引号 `@路径` 下沉，确保本文件 `<= 14,336` 字节。
