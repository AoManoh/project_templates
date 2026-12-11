# project_templates

这是我自己的 AI 开发 workflow 模板仓库。

它不是业务代码脚手架，也不是一个“开箱即用的产品”。它是我在实际做项目时，持续沉淀出来的一套 AI 协作开发范式：先把项目约束写清楚，再让 AI 在约束内工作，并把需求、决策、开发、调试、重构、评测、审查、部署运维、派活与日志等过程持续落盘，避免开发过程只存在于聊天上下文里。

## 这个仓库解决什么问题

我不希望 AI 在一个长对话里自由发散式地开发项目，也不希望“人推一下 AI 才动一下，甚至在同一个错误方向上原地打转”。

我更希望 AI：

- 先和我讨论需求，确认业务边界，而不是直接开写代码
- 先把项目级规范写成紧凑的 `AGENTS.md`（控制在 `<= 14 KiB`，防止部分客户端在 `16 KiB` 处静默截断），细则通过单反引号 `` `@相对路径` `` 按需渐进加载
- 在需求、调研、开发、重构、调试、评测、审查、上线运维、多会话派活等不同阶段，按单一 owner 的治理规则工作
- 需要派生子会话时，在 `herdr` 中打开我看得见的终端窗格并接入派活面板，而不是跑在看不见进度的黑盒后台里
- 把关键决策、验证证据与运维台账沉淀到 `docs/`，让跨会话恢复与线上排障都有据可查

所以这个仓库本质上提供的不是“代码模板”，而是“跨客户端通用的 AI 研发与上线运维治理骨架”。

## 我怎么用这套 workflow

### 方式一：让 AI 通过 GitHub MCP 拉取初始化（最常用）

当我启动一个新项目时，通常直接让 AI 调用 GitHub MCP 从本仓库拉取治理骨架：

1. 让 AI 将 `AGENTS.md`、`CLAUDE.md`、`.gitignore`、`.gitattributes`、`.agents/skills/**`（按需含 `.devin/skills/**`）、`docs/` 目录空壳（`.gitkeep`）以及 `docs/_fragments/**` **完整写入新项目根目录**（排除本模板自身的 `README.md`，严禁只挑部分文件漏拉技能）。
2. 由于主流客户端仅在会话启动时扫描 `.agents/skills/` 构建原生 Skill Catalog，拉取当轮 AI 直接按路径读取 `.agents/skills/requirements-governance/SKILL.md` 进入需求对齐；从下一个会话起，Codex CLI、Devin CLI、Antigravity CLI 会自动原生发现 `.agents/skills/`，Claude Code 会通过 `CLAUDE.md`（`@AGENTS.md`）自动加载根约束。
3. 我和 AI 对齐项目定位、职责边界、技术栈、公开形态与验收入口，写入 `docs/requirements/YYYY-MM-DD-project-kickoff.md`。
4. AI 根据确认结果替换 `AGENTS.md` 中的 `{{占位符}}`、裁剪无关语言环境片段、删除顶部初始化注释块，并基于 `docs/_fragments/` 中的模板初始化 `docs/decisions/project-state.md` 与 `docs/decisions/decision-log.md`（涉及线上部署的项目，上线前再由模板初始化 `docs/ops/ops-manual.md` 与 `docs/ops/release-tracker.md`）。
5. 我审核实例化后的 `AGENTS.md`（确认 UTF-8 无 BOM 且总大小 `<= 14,336` 字节），之后所有开发与运维动作都在这套规则内推进。

### 方式二：本地直接复制初始化

本机已有模板克隆时，也可以直接复制除 `.git/` 与 `README.md` 外的骨架文件到新项目根目录，再按上述第 3–5 步由 AI 完成实例化。

### 既有下游项目如何增量升级

已有项目同步本模板的新增或升级范式时，分两类处理：

- **可直接覆盖同步的无状态治理层**：`.agents/skills/`、`.devin/skills/`、`docs/_fragments/`、`CLAUDE.md`、`.gitattributes`，以及新增的 `docs/*/.gitkeep` 空槽位可以直接同步更新。
- **需保留项目专属事实的实例层**：下游项目已实例化的 `AGENTS.md`、`.gitignore`、`docs/decisions/`、`docs/ops/` 保留项目自身的架构、环境与决定记录，只将新版 `AGENTS.md` 中的增量门禁、可视子会话规范与新增技能入口按差异合并进去，并复核合并后 `AGENTS.md <= 14,336` 字节。

## 四个核心组成部分

### 1. `AGENTS.md`（配 `CLAUDE.md` 跨端入口）

`AGENTS.md` 是项目级唯一总约束母版（硬上限 `<= 14 KiB`）。

它只保留每轮任务都必须遵守的十条硬门禁、前置三问（是否偏离目标 / 是否过度设计 / 是否留有业务暗坑）、冷启动回归顺序、四类需用户拍板的边界、四要素直白汇报规范、Herdr 可视子会话规范、技能渐进披露索引和单一事实源表。语言细则、模板与长表全部通过单反引号 `` `@路径` `` 下沉到 `docs/_fragments/` 与各 Skill 的 `SPEC.md`，避免启动时预处理器递归内联撑爆上下文。同目录的 `CLAUDE.md` 仅保留一行 `@AGENTS.md`，使默认只读 `CLAUDE.md` 的客户端共享同一份事实源。

### 2. `.agents/skills/`（及 `.devin/skills/`）

`.agents/skills/` 存放跨客户端原生自动发现的 18 个共享治理技能，每个技能由精炼入口 `SKILL.md`（含标准化路由 YAML frontmatter）与权威细则 `SPEC.md`（必要时配 `scripts/`、`references/`、`fixtures/`）组成：

- `requirements-governance`：新项目启动入口；业务范围、预期结果、验收标准与风险取舍对齐
- `search-planning`：先查本地既有结论、再做 6 阶段多步外部调研规划与信源归档
- `openace-mcp`：基于 openACE 的本地源码与决策文档语义检索（命中线索必回读磁盘原文件）
- `development-governance`：中高风险开发任务拆解、小步试点、构建产物安装级验真与文档同步
- `refactor-governance`：阶段性架构迁移、实现替换、兼容层清理与失效旧事实源淘汰
- `systematic-debugging`：未知根因故障的可复现判定器（failure oracle）、证据链定位与最小修复
- `code-review`：变更前对抗性设计风险预审、静态代码审查、API/E2E 实测与增量定向复核
- `eval-driven-engineering`：真实噪声基准题库、练习集与保留考试集防泄题隔离、单变量对照实验与五层错因归因
- `git-governance`：分支与 worktree 占用登记（claim）、双端同步、四档公开性检查与中文四段提交信息校验
- `release-and-ops-governance`：首次上线准备核查、暂存目录隔离、备份快照与原地原子升级、发版门禁自检、影子重建与只读运维排障
- `multi-agent-orchestration`：基于 Herdr 可视窗格、显式模型锁定、落盘任务书/回执与派活面板（`dispatch-board.py`）的多会话并行编排与清场
- `chrome-cdp`：基于原生 Node.js WebSocket/CDP 的本地 Chrome 共享登录态复用、独立实例调试与写操作前置核验
- `work-logs`：按中国上海时间记录开发、部署与运维按日工作日志及换班/压缩交接记录
- `knowledge-sedimentation`（仅显式触发）：先搜后写、按主题树归位更新公开可读技术文章并同步 `.evidence.json` 事实边车
- `deepwiki`（仅显式触发）：基于源码核实生成自包含中文项目架构技术文档
- `codex-orchestration`（仅显式触发）：Codex CLI（`codex exec`）非交互批处理执行、重试与失败归档
- `pua`（行为叠加）：消除企业黑话的工程主动性约束——提问前五项自查、同轮延伸验证、两轮无新证据强制换信息源破局
- `engineering-writing-style`（行为叠加）：一切供人阅读文字（含技术文档、汇报与非研发分享课件）的直白自包含表达约束

此外，`.devin/skills/devin-subprocess-governance/` 作为 Devin CLI 专属的仅显式触发执行提供器，负责 `devin acp` 批量续答推理、`devin -p` 独立 worktree 开发作业、缓存计量与会话定向回收（附带 20 项离线单元测试）。

### 3. `docs/_fragments/`（受版本控制的可复用模板与环境片段）

`docs/_fragments/` 随模板仓库公开跟踪，提供两类可复用资产：

- **项目实例化模板**：
  - `project-state.template.md`：项目当前主线状态、活动会话与待拍板队列模板（实例化至 `docs/decisions/project-state.md`）
  - `decision-log.template.md`：关键业务与架构裁决、踩坑编号索引模板（实例化至 `docs/decisions/decision-log.md`）
  - `ops-manual.template.md`：产品上线准备与日常稳定运行运维手册模板（实例化至 `docs/ops/ops-manual.md`）
  - `release-tracker.template.md`：发版与线上变更追踪台账模板（实例化至 `docs/ops/release-tracker.md`）
- **环境约束与治理参考**：
  - `python-env.md`、`nodejs-env.md`、`typescript-config.md`、`go-env.md`：各语言工具链与配置片段
  - `encoding-safety.md`：跨平台 UTF-8 无 BOM 与 Windows 写文件安全细则
  - `skill-engineering-manual.md`：维护本模板技能与 `AGENTS.md` 时的准入、命名、体积预算与同步核查手册

### 4. `docs/` 治理产物槽位

`.gitignore` 默认保留 `docs/` 各子目录的 `.gitkeep` 骨架与 `docs/_fragments/**` 公开模板，同时默认忽略下游项目运行期生成的私有过程文档（防止内部排障记录、工作日志或运维细节误入公开代码仓）：

- `docs/decisions/`：项目当前状态（`project-state.md`）与决定记录（`decision-log.md`）
- `docs/requirements/`：需求对齐与业务契约文档
- `docs/development/`：开发任务计划、分步实施与提交业务说明
- `docs/refactor/`：阶段性重构方案、进入/退出门禁与旧事实源清理清单
- `docs/debug/`：未知根因故障的复现判定器、排查证据链与修复验证
- `docs/code-review/`：风险预审、静态审查、接口/界面测试与评测基准（`evaluation/`）报告
- `docs/ops/`：产品上线准备与稳定运行运维手册（`ops-manual.md`）及发版变更台账（`release-tracker.md`）
- `docs/dispatch/`：Herdr 多会话并行派活任务书、回执与看板状态
- `docs/references/`：多步外部调研规划与信源核验归档
- `docs/work-logs/`：按日工作日志与跨会话交接记录
- `docs/经验沉淀/`：长期复用的学习型公开技术文章与内部 `_evidence/` 事实边车
- `docs/deepwiki/`、`docs/codex/`、`docs/devin-subprocess/`：对应显式触发技能的专用产物目录

## 仓库结构概览

```text
project_templates/
├── AGENTS.md
├── CLAUDE.md
├── README.md
├── .gitignore
├── .gitattributes
├── .agents/skills/
│   ├── requirements-governance/
│   ├── search-planning/
│   ├── openace-mcp/
│   ├── development-governance/
│   ├── refactor-governance/
│   ├── systematic-debugging/
│   ├── code-review/
│   ├── eval-driven-engineering/
│   ├── git-governance/
│   ├── release-and-ops-governance/
│   ├── multi-agent-orchestration/
│   ├── chrome-cdp/
│   ├── work-logs/
│   ├── knowledge-sedimentation/
│   ├── deepwiki/
│   ├── codex-orchestration/
│   ├── pua/
│   └── engineering-writing-style/
├── .devin/skills/
│   └── devin-subprocess-governance/
└── docs/
    ├── _fragments/
    ├── decisions/
    ├── requirements/
    ├── development/
    ├── refactor/
    ├── debug/
    ├── code-review/
    ├── ops/
    ├── dispatch/
    ├── references/
    ├── work-logs/
    ├── 经验沉淀/
    ├── deepwiki/
    ├── codex/
    └── devin-subprocess/
```

## 使用边界与设计偏好

- **治理骨架而非业务脚手架**：本仓库提供的是 AI 研发与运维协作约束，复制到具体项目后需先按实际业务实例化 `AGENTS.md` 并补齐 `.env.example` 等项目事实文件。
- **单一事实源与渐进披露**：高层红线只放 `AGENTS.md`（`<= 14 KiB`），场景细则归口各 Skill 的 `SPEC.md`，项目进度归口 `docs/decisions/project-state.md`，线上运维归口 `docs/ops/ops-manual.md`，旧事实源失效即清理或标明淘汰。
- **三层证据严格分报**：代码单元测试通过、服务器发版门禁自检通过、真实用户端到端实测可用，三类证据各报各的，绝不互相冒充。
- **可视可控的多会话协作**：子会话跑在用户看得见的 Herdr 窗格里并登记到派活面板，不把关键决策和执行藏进不可见的黑盒调用。

## 总结

这个仓库记录的不是某个具体项目，而是我自己的项目启动、日常研发、多 Agent 派活与上线运维方式。

它的核心思想不是“让 AI 更快写代码”，而是“让 AI 在一个主次清晰、主动排障、证据可查、上线稳妥的工程框架里工作”。
