"""
tranycode-core MCP 服务器 (Modular Edition)
项目语法结构地图生成与代码分析工具集 - 全量实装版
"""
import os
import sys
import re
import json
import time
import asyncio
import subprocess
import shutil
import uuid
from pathlib import Path
from typing import List, Dict, Any, Optional
from datetime import datetime

# 导入核心模块
from modules import (
    config, PROJECT_ROOT, CACHE_DIR, DB_PATH,
    task_manager, ExperimentOrchestrator, TestOrchestrator, GodotLiveBridge,
    knowledge_graph,
    vector_engine,
    FastCodeParser, GodotSceneParser, GodotProjectParser, DebugHelper, GodotResourceParser,
    ArchitecturalAuditor, CodeGuard, ImpactAnalyzer,CodeFormatter,
    NodePathVerifier, SpatialAuditor,BasicFeatures,
    WorkflowOrchestrator, HybridSearch, ContextSlicer, SuspectRecommender,
    ReportFormatter, MermaidRenderer, pagination_manager
)


from mcp.server.fastmcp import FastMCP

# 初始化 FastMCP
mcp = FastMCP("tranycode-core", log_level="INFO")

# ============== 1. 基础系统工具 (Core Management) ==============

@mcp.tool()
def set_performance_mode(mode: str) -> str:
    """
    [Config] 设置系统运行模式。
    Args:
        mode: 运行模式 ('basic', 'balanced', 'flight')
    Example:
        set_performance_mode(mode="balanced")
    """
    return config.set_mode(mode)

@mcp.tool()
def init_task(objective: str, plan: List[str], mode: str = "normal") -> str:
    """
    [State] 初始化一个新开发任务并制定步骤计划。
    Args:
        objective: 任务目标
        plan: 详细步骤列表 (List[str])
        mode: 工作流模式:
            - 'normal': 正常模式，随意调用工具 (默认)
            - 'plan_first': 方案先行，必须先 approve 方案才能修改代码 (用于新功能)
            - 'experiment': 实验模式，在隔离分支迭代 (用于重构/修复)
            - 'full_suite': 综合模式，plan + 实验 + 自动化测试验收
    Example:
        init_task(objective="实现双段跳", plan=["改脚本", "验证"], mode="plan_first")
    """
    return task_manager.init_task(objective, plan, mode)

@mcp.tool()
async def update_task(step_index: int, status: str, note: str = "") -> str:
    """
    [State] 更新当前任务特定步骤的状态。
    Args:
        step_index: 步骤索引 (支持 -1 更新最后一步)
        status: 状态 ('pending', 'in_progress', 'done', 'failed')
        note: 备注
    Example:
        update_task(step_index=0, status="done", note="基础框架已搭好")
    """
    return task_manager.update_step(step_index, status, note)

@mcp.tool()
def get_task_state() -> str:
    """[State] 查看任务进度快照及历史反馈信息。"""
    return task_manager.get_summary()

@mcp.tool()
def check_backtrack(current_query: str) -> str:
    """
    [THINK] 检查是否建议回溯之前的会话记忆。
    当您开始一个新对话或新任务时，调用此工具检查是否有相关的历史任务可以接续。
    """
    return task_manager.check_backtrack(current_query)

@mcp.tool()
def record_summary(summary: str, context_data: Optional[Dict[str, Any]] = None) -> str:
    """
    [MEMORY] 记录项目关键决策、功能实现或大 Bug 修复后的结构化摘要。
    建议在完成重要功能或结束会话前调用，用一句话概括关键变更。
    Args:
        summary: 结构化摘要（建议由 AI 加工成最易理解的一句话）
        context_data: 可选的上下文数据。支持 session_id 和 end_session (bool) 标志。
    """
    return task_manager.record_summary(summary, context_data)

@mcp.tool()
def clear_session(session_id: str) -> str:
    """
    [MEMORY] 手动结束会话并清理缓存。
    当用户明确表示要开始新话题或结束当前会话时调用。
    Args:
        session_id: 要清理的会话 ID
    """
    return task_manager.clear_session(session_id)

@mcp.tool()
async def manage_experiment(action: str, params: Optional[Dict[str, Any]] = None) -> str:
    """
    [EXPERIMENT] 自主实验管理工具。支持开启实验、创建决策点、提交方案对比、回退、合并及批准。
    Args:
        action: 动作 ('start', 'checkpoint', 'propose', 'rollback', 'merge', 'approve')
        params: 参数字典。
            - start: { "solution_name": "...", "affected_files": ["..."] }
            - checkpoint: { "description": "..." }
            - propose: { "options": [{"title": "...", "logic": "...", "risk": "..."}], "recommendation": "..." }
            - approve: {} # 批准当前方案，允许后续代码改动
    """
    _reload_components()
    if action == "start" and params:
        task_manager.set_experiment(params)
    
    return await ExperimentOrchestrator.perform_action(PROJECT_ROOT, action, params)

# ============== 2. 核心工作流与检索 (Core Workflow & Retrieval) ==============

# 初始化编排器 (Workflow Components)
# 优化：使用模块引用以支持 reload
retrieval = HybridSearch(knowledge_graph, vector_engine)
slicer = ContextSlicer(knowledge_graph)
recommender = SuspectRecommender(knowledge_graph, PROJECT_ROOT)
basic_features = BasicFeatures(knowledge_graph)
orchestrator = WorkflowOrchestrator(
    code_graph=knowledge_graph,
    retrieval=retrieval,
    slicer=slicer,
    visualizer=MermaidRenderer,
    suspect_recommender=recommender,
    basic_features=basic_features
)

def _reload_components():
    """统一重载组件逻辑"""
    print("[DEBUG] Reloading MCP components...", file=sys.stderr)
    import importlib
    from modules import advanced, basic, formatter, verifiers, state
    # 先重载基础依赖
    importlib.reload(verifiers)
    importlib.reload(basic)
    importlib.reload(advanced)
    importlib.reload(formatter)
    importlib.reload(state)
    
    global orchestrator, basic_features, retrieval, slicer, recommender, ReportFormatter, ExperimentOrchestrator
    
    ExperimentOrchestrator = state.ExperimentOrchestrator
    
    importlib.reload(formatter)
    
    retrieval = advanced.HybridSearch(knowledge_graph, vector_engine)
    slicer = advanced.ContextSlicer(knowledge_graph)
    recommender = advanced.SuspectRecommender(knowledge_graph, PROJECT_ROOT)
    basic_features = basic.BasicFeatures(knowledge_graph)
    
    orchestrator = advanced.WorkflowOrchestrator(
        code_graph=knowledge_graph,
        retrieval=retrieval,
        slicer=slicer,
        visualizer=formatter.MermaidRenderer(),
        suspect_recommender=recommender,
        basic_features=basic_features
    )
    ReportFormatter = formatter.ReportFormatter

@mcp.tool()
async def workflow_analyze(query: str, file_context: Optional[str] = None, session_id: Optional[str] = None) -> str:
    """
    [ULTRA-ORCHESTRATOR] 全能代码分析工作流。
    """
    _reload_components()
    
    context = {"file_path": file_context} if file_context else {}
    if session_id:
        context["session_id"] = session_id
    
    # 针对调试意图，尝试获取运行时错误
    runtime_errors = []
    if any(k in query.lower() for k in ['runtime', 'console', 'error', 'bug', '报错', '运行时', '控制台']):
        bridge_data = GodotLiveBridge.get_runtime_errors()
        if "errors" in bridge_data:
            runtime_errors = DebugHelper.analyze_runtime_errors(bridge_data, PROJECT_ROOT, basic_features)
    
    # 使用主编排器进行分析
    result = await orchestrator.process_query_async(query, context)
    
    # 注入运行时错误分析
    if runtime_errors:
        if isinstance(result, dict):
            result["runtime_errors"] = runtime_errors
            # 如果是调试模式，强制设置意图
            if result.get("intent") != "debugging":
                result["intent"] = "debugging"
    
    return ReportFormatter.format_workflow_result(result)

@mcp.tool()
async def diagnose_code(query: str, file_context: Optional[str] = None, session_id: Optional[str] = None) -> str:
    """
    [DEBUG] 深度代码诊断工具。
    强制触发调试流：推荐嫌疑人、影子编译校验、路径合法性审计。
    Args:
        query: 描述报错信息或问题现象
        file_context: 相关的代码文件路径
        session_id: 可选的会话 ID
    """
    _reload_components()
    
    context = {"file_path": file_context} if file_context else {}
    if session_id:
        context["session_id"] = session_id
    result = orchestrator.handle_debugging(query, context)
    return ReportFormatter.format_workflow_result(result)

@mcp.tool()
async def explore_architecture(topic: str, session_id: Optional[str] = None) -> str:
    """
    [ARCH] 深度架构探索工具。
    强制触发架构流：生成 Mermaid 类图、审计组件复杂度、分析模块依赖。
    Args:
        topic: 模块名、类名或文件名 (如 "EventBus" 或 "common/eventbus/EventBus.gd")
        session_id: 可选的会话 ID
    """
    _reload_components()
    context = {"session_id": session_id} if session_id else {}
    result = orchestrator.handle_architecture_exploration(topic, context)
    return ReportFormatter.format_workflow_result(result)

@mcp.tool()
async def search_implementation(query: str, session_id: Optional[str] = None) -> str:
    """
    [IMPL] 代码实现辅助工具。
    强制触发实现流：搜索项目内相似范例、分析所需依赖、提供实现指导。
    Args:
        query: 描述你想实现的功能
        session_id: 可选的会话 ID
    """
    _reload_components()
    context = {"session_id": session_id} if session_id else {}
    result = orchestrator.handle_implementation(query, context)
    return ReportFormatter.format_workflow_result(result)

@mcp.tool()
async def code_search(query: str, file_context: Optional[str] = None, session_id: Optional[str] = None) -> str:
    """
    [SEARCH] 上下文代码搜索。
    不仅定位代码位置，还提供智能代码切片与关联调用链，适合理解代码逻辑。
    Args:
        query: 搜索关键词或自然语言描述
        file_context: 可选，当前关注的文件路径
        session_id: 可选的会话 ID
    """
    _reload_components()
    context = {"file_path": file_context} if file_context else {}
    if session_id:
        context["session_id"] = session_id
    result = orchestrator.handle_code_search(query, context)
    return ReportFormatter.format_workflow_result(result)

@mcp.tool()
def get_runtime_diagnostics(clear: bool = False) -> str:
    """
    [LIVE] 获取并分析 Godot 控制台当前的运行时错误。
    Args:
        clear: 是否在获取后清空错误缓存
    """
    bridge_data = GodotLiveBridge.get_runtime_errors()
    if "error" in bridge_data:
        return f"Error connecting to Godot: {bridge_data['error']}"
    
    analysis = DebugHelper.analyze_runtime_errors(bridge_data, PROJECT_ROOT, basic_features)
    
    if clear:
        GodotLiveBridge.clear_runtime_errors()
    
    result = {
        "intent": "debugging",
        "query": "Manual Runtime Diagnostics",
        "runtime_errors": analysis
    }
    return ReportFormatter.format_workflow_result(result)

@mcp.tool()
async def trace_chain(target_symbol: str, direction: str = "down", depth: int = 2) -> str:
    """
    [TRACE] 追踪实体的链式关系（调用链、继承链、依赖链）。
    可以向上追溯（谁用了我）或向下追踪（我用了谁）。
    Args:
        target_symbol: 目标符号名称 (如 "CardEffect" 或 "_on_button_pressed")
        direction: 追踪方向 ('up', 'down', 'both')
        depth: 追踪深度 (默认 2)
    """
    _reload_components()
    results = basic_features.trace_chain(target_symbol, direction, depth)
    
    output = ReportFormatter.format_trace_chain_markdown(target_symbol, results)
    hint = ReportFormatter.generate_dynamic_hint(target_symbol, results, "trace")
    return output + "\n\n" + hint

@mcp.tool()
async def hybrid_search(query: str, top_k: int = 10) -> str:
    """
    [SEARCH] 混合检索工具。
    结合向量语义与图谱结构，查找关联度最高的代码符号、文件或文档。
    Args:
        query: 搜索关键词或自然语言描述
        top_k: 返回结果数量 (默认 10)
    """
    _reload_components()
    results = retrieval.hybrid_search(query, top_k=top_k)
    formatted_results = ReportFormatter.format_search_results(results)
    
    # 使用美化后的 Markdown 格式
    output = ReportFormatter.format_smart_search_markdown(query, formatted_results)
    hint = ReportFormatter.generate_dynamic_hint(query, formatted_results, "search")
    return output + hint

@mcp.tool()
def get_file_omniscient_report(file_path: str) -> str:
    """
    [ULTRA-CONTEXT] 获取文件的全景上帝视角报告。
    集成符号定义、引用关系、修改历史及架构地位。
    """
    _reload_components()
    global basic_features, ReportFormatter
    
    res = basic_features.get_file_summary(file_path)
    return ReportFormatter.format_omniscient_report(res)

@mcp.tool()
def expand_panorama(session_id: str, page: int) -> str:
    """
    [ULTRA-CONTEXT] 继续展开全景报告的后续内容。
    Args:
        session_id: 全景报告会话 ID
        page: 页码 (从 1 开始)
    """
    _reload_components()
    global ReportFormatter
    
    res = pagination_manager.get_page(session_id, page)
    return ReportFormatter.format_omniscient_report(res)

@mcp.tool()
def auto_sync_index() -> str:
    """[AUTO] 一键同步全项目向量索引与知识图谱，更新 AI 记忆。"""
    # 同步知识图谱
    graph_res = knowledge_graph.incremental_build(PROJECT_ROOT)
    # 同步向量引擎
    vector_res = vector_engine.incremental_index_project(PROJECT_ROOT)
    
    output = [
        "### 🔄 索引同步完成",
        f"- **知识图谱**: 变更 {graph_res['changed']} 处, 删除 {graph_res['deleted']} 处",
        f"- **向量引擎**: {vector_res}",
        "\n💡 **提示**: 同步已完成，AI 现在拥有最新的项目认知。"
    ]
    return "\n".join(output)

# ============== 3. 实时桥接与质量保证 (Live & Guard) ==============

@mcp.tool()
def get_live_scene_tree() -> str:
    """[LIVE] 获取当前编辑器打开场景的实时节点树快照。"""
    resp = GodotLiveBridge.send_command({"command": "get_tree"})
    _reload_components()
    return ReportFormatter.format_live_scene_tree(resp)

@mcp.tool()
def run_acceptance_tests(test_suite: str = "all", test_file: str = "") -> str:
    """
    [LIVE] 运行自动化测试验收。
    在 'full_suite' mode 下，这是合并代码前的强制环节。
    Args:
        test_suite: 测试套件名称 (默认 'all')
        test_file: 指定测试文件路径 (可选)
    """
    _reload_components()
    resp = TestOrchestrator.run_tests(test_suite, test_file)
    
    if "error" in resp:
        return f"🚫 [TEST] Error execution: {resp['error']}"
    
    # 解析测试结果并更新状态
    passed = resp.get("status") == "success"
    task_manager.set_testing_passed(passed)
    
    return ReportFormatter.format_test_results(resp)

@mcp.tool()
def precheck_code_integrity(file_path: str, content: str) -> str:
    """
    [GUARD] 写入前的影子编译校验。
    验证语法合法性及关键依赖是否存在。
    """
    abs_path = Path(file_path) if Path(file_path).is_absolute() else PROJECT_ROOT / file_path
    res = CodeGuard.verify_syntax(abs_path, content)
    if res["is_valid"]: return "Code Integrity Check: Passed (Syntax valid)."
    return f"Code Integrity Check: Failed with errors:\n{res['errors']}"

if __name__ == "__main__":
    mcp.run()
