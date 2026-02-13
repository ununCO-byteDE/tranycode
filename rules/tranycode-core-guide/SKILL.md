---
name: "tranycode-core-guide"
description: "Comprehensive guide for TranyCode Core tools (workflow_analyze, diagnose_code, etc.). Invoke when you need to understand tool usage, orchestration, or system diagnostic capabilities."
---

# TranyCode Core 工具使用指南 (SKILL)

## 🎯 技能速查表

| 类别 | 工具名称 | 核心用途 | 位置 (core.py) |
| :--- | :--- | :--- | :--- |
| **智能编排** | `workflow_analyze` | 全能入口 / 意图识别 | L128 |
| **深度诊断** | `diagnose_code` | 强制调试流 / 嫌疑人推荐 | L157 |
| **架构探索** | `explore_architecture` | 架构分析 / 生成类图 | L172 |
| **实现辅助** | `search_implementation` | 寻找相似代码范例 | L184 |
| **全景感知** | `get_file_omniscient_report` | 单文件上帝视角报告 | L268 |
| **全景展开** | `expand_panorama` | 翻页阅读全景报告 | L280 |
| **关系追踪** | `trace_chain` | 调用/继承/依赖链追踪 | L233 |
| **深度搜索** | `code_search` | 上下文关联智能检索 | L196 |
| **混合搜索** | `hybrid_search` | 语义 + 图谱混合搜索 | L250 |
| **任务初始化** | `init_task` | 初始化开发任务与计划 | L51 |
| **任务更新** | `update_task` | 更新步骤状态与备注 | L63 |
| **任务审计** | `get_task_state` | 查看任务历史进度 | L76 |
| **摘要记录** | `record_summary` | 记录关键决策与项目摘要 | L82 |
| **思索回溯** | `check_backtrack` | 检测最近会话并建议回溯 | L95 |
| **安全守护** | `precheck_code_integrity` | 影子编译 / 语法校验 | L319 |
| **场景快照** | `get_live_scene_tree` | Godot 实时节点树快照 | L312 |
| **运行时诊断** | `get_runtime_diagnostics` | 实时分析控制台报错 | L210 |
| **记忆同步** | `auto_sync_index` | 一键更新全量索引 | L294 |
| **性能调控** | `set_performance_mode` | 调整系统运行模式 | L40 |

---

## 🛠️ 详细工具指南

### 1. 意图编排入口: `workflow_analyze`
这是你的**全能首选工具**，内置意图分类器。它会自动识别你是需要搜索、调试还是架构探索。

### 2. 深度诊断与调试
*   **`diagnose_code`**: 针对已知报错，提供嫌疑人推荐和影子编译验证。
*   **`get_runtime_diagnostics`**: 直接抓取 Godot 编辑器的实时错误日志进行因果链分析。

### 3. 架构与全景报告
*   **`explore_architecture`**: 生成类图、分析模块复杂度。
*   **`get_file_omniscient_report`**: 提供文件的 360 度视角报告。
*   **`expand_panorama`**: 翻页阅读长篇全景报告。

### 4. Relation 链追踪: `trace_chain`
分析代码间的网状联系，支持 `up` (谁用了我) 和 `down` (我用了谁)。用于定位信号源头或评估修改风险。

### 5. 高级检索功能
*   **`code_search`**: 提供智能代码切片和关联调用链。
*   **`hybrid_search`**: 结合语义向量和图谱结构。
*   **`search_implementation`**: 寻找项目内类似的逻辑实现范例。

### 6. 任务与状态管理
*   **`init_task` / `update_task`**: 确保开发过程透明，记录每步心得。支持多种**工作模式**:
    *   `normal`: 正常模式，随意调用工具 (默认)。
    *   `plan_first`: **方案先行**，必须先 approve 方案才能修改代码 (用于新功能)。
    *   `experiment`: **实验模式**，在隔离分支迭代 (用于重构/修复)。
    *   `full_suite`: **综合模式**，plan + 实验 + 自动化测试验收。
*   **`get_task_state`**: 快速回顾任务进度。
*   **`check_backtrack`**: **核心功能**。当用户开启新对话时，用于检测是否需要从最近的相似会话中恢复记忆、摘要或未完成的任务步骤。

### 7. 安全与实时同步
*   **`precheck_code_integrity`**: 影子编译校验，防止非法语法写入。
*   **`get_live_scene_tree`**: 实时获取 Godot 节点树状态。
*   **`auto_sync_index`**: 一键刷新全项目知识记忆。

### 8. 系统配置: `set_performance_mode`
调整运行模式 (`basic`, `balanced`, `flight`)。
