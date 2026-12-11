---
name: openace-mcp
description: >-
  在定位代码实现、追溯调用链与改动影响面、查询项目既有设计裁决与文档记录，或核对仓库目录符号结构时使用。
  优先调用 openACE MCP（codebase_retrieval、repo_map、workspace_status）按单一聚焦意图检索，
  所有检索命中仅作定位线索，下结论或修改前必须直接读取磁盘真实文件；服务不可用或带 [DEGRADED] 横幅时显式说明并结合本地精确搜索与读文件核实。
---

# openACE 源码与项目文档语义检索 Skill

**skill_id**: `openace-mcp`
**版本**: 1.0.0
**output_dir**: `N/A`
**SPEC**: [SPEC.md](./SPEC.md)

## 1. 定位与核心原则

本 Skill 定义 AI 在工作区内使用 `openace` MCP（本地 AST 分块 + 词法 BM25 + 语义向量融合重排引擎）检索代码、配置、测试和项目治理文档的标准边界（正式替代已退役的 `auggie-mcp`）。

1. **项目事实本地先行**：回答任何关于“项目里怎么实现的、以前怎么定的、改这里会影响谁”的问题前，或准备发起外网搜索前，**必须先按单一聚焦意图调用 `codebase_retrieval` 检索本地工作区**；确认项目无既有记录后再查外网。
2. **检索结果只是线索，磁盘原文件才是事实**：严禁仅凭检索返回的摘要片段直接修改代码或断言行为；命中候选后必须调用文件读取工具查看磁盘最新上下文与完整边界。
3. **显式对待 `[DEGRADED]` 与不可用状态**：当返回结果带有 `[DEGRADED]` 横幅（如 `index-building`、`stale-index` 或向量/重排层降级）时，必须直接读取 `[INDEX]` 提示中发生变更的磁盘文件并在必要时如实告知检索降级原因；当 MCP 未配置或报错时，显式切换至文件列表、精确文本搜索与直接读源码，不空转等待也不静默隐瞒。
4. **主动维护 `.openaceignore` 检索信噪比与防泄题边界**：合理排除大体积运行日志与评测密封考题，同时按需纳入被 `.gitignore` 忽略的项目私有决策文档。

## 2. 标准调用流程

```text
1. 陌生代码库定向（可选）：先调 repo_map(directory_path) 获取顶层目录与高权重符号概览（冷索引未就绪时调 workspace_status / start_sync_workspace）
   |
2. 拆分为单一聚焦意图：将笼统问题拆成 1~3 个独立问题，每次 codebase_retrieval 只查一个明确目的，保留原始标识符大小写与核心术语
   |
3. 读取并核验磁盘真值：检查是否有 [DEGRADED] 标记 -> 调用文件读取工具核对命中源码/文档的完整上下文（搜不到时用 git ls-files 排查忽略盲区）
```

### 2.1 `codebase_retrieval` 高效参数守则
- **`information_request`**：用完整句子描述要找的行为或目的 + 已知精确标识符（函数名/类型名/配置键名保持原样不翻译）；仅当用户明确限定只找实现代码、测试或文档时，才同时设置 `artifact_kind`（`"code" | "tests" | "docs"`）并在请求句末写明。
- **`path_prefix`**：仅在用户明确点名子目录或前序检索已确认目标位于该子树时传入（如排除其他子目录噪声）；**严禁凭截断的 `repo_map` 猜测唯一前缀**以免漏掉真实实现。
- **`detail`**：常规取 `"full"`；仅需快速定位候选路径并自行读取磁盘最新文件时取 `"paths"` 以节省上下文 token。

## 3. 索引忽略与盲区防呆（详见 [SPEC.md](./SPEC.md) §2）

- **防噪声与防泄题**：在 `.openaceignore` 中排除 `*.jsonl` 会话原始日志、大体积数据导出 CSV/JSON 以及 `docs/code-review/evaluation/exam/**` 密封评测考试集。
- **重纳入私有核心文档**：当公开代码仓在 `.gitignore` 中忽略了 `/docs/**` 时，可在本地 `.openaceignore` 中添加 `!docs/decisions/**`、`!docs/requirements/**`，使本地 `openace` 仍能检索项目决策与需求边界。
- **防嵌套 `.gitignore` 假阴性**：若子仓库 `.gitignore` 写了宽泛规则（如忽略某类后缀）但文件实际已被 `git add -f` 跟踪，`openace` 与常规搜索工具都会按 `.gitignore` 跳过它们；**搜不到不等于不存在，可疑时必须用 `git ls-files` 与 `git grep` 复核**。

## 4. 渐进加载与协同

- 工具参数矩阵、`.openaceignore` 标准模板、事实冲突裁决阶梯与灰度自用诊断协议：按需读 [SPEC.md](./SPEC.md) §1–§3。
- 本 Skill 为无固定产物目录（`output_dir: N/A`）的检索支撑能力，作为 `development-governance`、`refactor-governance`、`systematic-debugging`、`code-review`、`deepwiki` 与 `search-planning` 的前置取证工具协同工作，不抢占主任务 owner。
