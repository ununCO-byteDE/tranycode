import re
import json
import os
import sys
from pathlib import Path
from typing import List, Dict, Any, Optional, Union
from . import utils
from .config import PROJECT_ROOT

# 导出工具函数供内部使用
def sanitize_id(nid):
    return utils.sanitize_id(nid)

class CodeFormatter:
    @staticmethod
    def compact(code: str) -> str:
        """调用统一的压缩工具"""
        return utils.compact_code(code)


class MermaidRenderer:
    """
    高效 Mermaid 图表生成器。
    优化目标：极高的信息密度、美观的布局、最少的上下文令牌占用。
    """
    
    @staticmethod
    def class_diagram(classes: List[Dict]) -> str:
        """
        生成紧凑型类图。
        输入: [{name, methods:[], attributes:[], inherits: str, type: str}]
        """
        lines = ["classDiagram", "    direction BT"] # 从下往上，通常更适合继承树
        for cls in classes:
            name = cls['name']
            # 使用不同的样式区分接口/抽象类
            if cls.get('type') == 'interface':
                lines.append(f"    class {name} <<interface>>")
            
            lines.append(f"    class {name} {{")
            # 限制显示数量以缩减上下文
            attrs = cls.get('attributes', [])[:8]
            for attr in attrs:
                lines.append(f"        +{attr}")
            
            methods = cls.get('methods', [])[:8]
            for m in methods:
                # 简化方法显示，只保留名称
                m_name = m.split('(')[0]
                lines.append(f"        +{m_name}()")
            lines.append("    }")
            
            if cls.get('inherits'):
                lines.append(f"    {cls['inherits']} <|-- {name}")
        return "\n".join(lines)
    
    @staticmethod
    def flow_diagram(nodes: List[Dict], edges: List[Dict], direction: str = "LR", subgraphs: Optional[Dict[str, List[str]]] = None) -> str:
        """
        生成流程图/调用图。
        优化点：自动着色，支持 LR/TD 切换，支持子图分组。
        
        Args:
            nodes: [{id, label, type}]
            edges: [{from, to, label}]
            direction: "LR" or "TD"
            subgraphs: {subgraph_title: [node_ids]}
        """
        lines = [f"flowchart {direction}"]
        
        # 记录已在子图中定义的节点，避免重复定义
        nodes_in_subgraphs = set()
        if subgraphs:
            for title, nids in subgraphs.items():
                nodes_in_subgraphs.update(nids)
                lines.append(f"    subgraph \"{title}\"")
                for nid in nids:
                    snid = utils.sanitize_id(nid)
                    # 查找节点详情
                    node = next((n for n in nodes if n['id'] == nid), None)
                    if node:
                        label = node.get('label', nid)
                        ntype = node.get('type', 'default')
                        if ntype == 'function':
                            lines.append(f"        {snid}([\"{label}\"])")
                        elif ntype == 'class':
                            lines.append(f"        {snid}[[\"{label}\"]]")
                        else:
                            lines.append(f"        {snid}[\"{label}\"]")
                    else:
                        lines.append(f"        {snid}")
                lines.append("    end")

        # 定义不在子图中的节点
        for node in nodes:
            nid = node['id']
            if nid in nodes_in_subgraphs:
                continue
            snid = utils.sanitize_id(nid)
            label = node.get('label', nid)
            ntype = node.get('type', 'default')
            
            # 根据类型使用不同的形状
            if ntype == 'function':
                lines.append(f"    {snid}([\"{label}\"])")
            elif ntype == 'class':
                lines.append(f"    {snid}[[\"{label}\"]]")
            else:
                lines.append(f"    {snid}[\"{label}\"]")
        
        # 边定义
        for edge in edges:
            src = utils.sanitize_id(edge['from'])
            dst = utils.sanitize_id(edge['to'])
            label = edge.get('label', '')
            link = f"-->|\"{label}\"|" if label else "-->"
            lines.append(f"    {src} {link} {dst}")
            
        return "\n".join(lines)
    
    @staticmethod
    def sequence_diagram(calls: List[Dict]) -> str:
        """
        生成精简序列图。
        输入: [{from, to, message}]
        """
        lines = ["sequenceDiagram", "    autonumber"] # 自动编号节省描述文字
        participants = set()
        for call in calls:
            participants.add(call['from'])
            participants.add(call['to'])
        
        # 排序确保渲染一致性
        for p in sorted(list(participants)):
            lines.append(f"    participant {p}")
            
        for call in calls:
            f, t, m = call['from'], call['to'], call.get('message', 'call')
            # 自动添加激活标记提升立体感
            lines.append(f"    {f}->>+{t}: {m}")
            lines.append(f"    {t}-->>-{f}: ")
            
        return "\n".join(lines)

    @staticmethod
    def from_nx_graph(graph: Any, title: str = "Code Relation Graph") -> str:
        """
        直接从 NetworkX 图对象生成 Mermaid 流程图 (LR 布局)。
        """
        from .config import PROJECT_ROOT
        lines = ["flowchart LR"]
        click_events = []
        
        # 节点处理
        for nid, data in graph.nodes(data=True):
            snid = utils.sanitize_id(nid)
            # 使用更健壮的名称获取方式，避免魔法字符串
            name = data.get('name')
            if not name or name == 'unknown' or ':' in str(name):
                name = utils.get_clean_display_name(nid, data)
            
            ntype = data.get('type', 'entity')
            # 简化的节点样式
            if ntype == 'function':
                shape = f"([\"{name}\"])"
            elif ntype == 'class' or ntype == 'module':
                shape = f"[[\"{name}\"]]"
            else:
                shape = f"[\"{name}\"]"
            lines.append(f"    {snid}{shape}")
            
            # 添加点击导航逻辑
            file_path = data.get('file_path')
            if file_path:
                try:
                    # 构造绝对路径 URI
                    full_path = Path(file_path)
                    if not full_path.is_absolute():
                        full_path = PROJECT_ROOT / full_path
                    
                    # 规范化路径为 URI 格式 (Windows 需要处理盘符和分隔符)
                    uri_path = str(full_path.absolute()).replace('\\', '/')
                    if not uri_path.startswith('/'):
                        uri_path = '/' + uri_path
                    
                    line_num = data.get('line', 1)
                    uri = f"file://{uri_path}#L{line_num}"
                    
                    # 添加 Mermaid 点击指令
                    click_events.append(f"    click {snid} \"{uri}\" \"Open {os.path.basename(file_path)}\"")
                except Exception as e:
                    # 记录错误到 lines 中以便观察 (调试用)
                    lines.append(f"    %% Error generating click for {snid}: {str(e)}")
            else:
                lines.append(f"    %% No file_path for {snid}")
            
        # 边处理
        for u, v, data in graph.edges(data=True):
            su = utils.sanitize_id(u)
            sv = utils.sanitize_id(v)
            rel = data.get('rel_type', '')
            
            # 优化连接线样式
            if rel == 'contains':
                line_style = " -- \"contains\" --> "
            elif rel == 'calls':
                line_style = " -. \"calls\" .-> "
            elif rel == 'inherits':
                line_style = " -- \"inherits\" --- "
            else:
                line_style = f" -- \"{rel}\" --> "
                
            lines.append(f"    {su}{line_style}{sv}")
            
        # 合并点击事件
        lines.extend(click_events)
        return "\n".join(lines)


class PlantUMLRenderer:
    """
    PlantUML 图表生成器。
    用于生成更适合文档展示和复杂逻辑的可视化。
    """
    
    @staticmethod
    def class_diagram(classes: List[Dict]) -> str:
        """生成 PlantUML 类图数据"""
        lines = ["@startuml", "skinparam monochrome true", "skinparam shadowing false"]
        for cls in classes:
            name = cls['name']
            ctype = "class"
            if cls.get('type') == 'interface': ctype = "interface"
            elif cls.get('type') == 'enum': ctype = "enum"
            
            lines.append(f"{ctype} {name} {{")
            for attr in cls.get('attributes', [])[:10]:
                lines.append(f"    +{attr}")
            for m in cls.get('methods', [])[:10]:
                lines.append(f"    +{m}()")
            lines.append("}")
            
            if cls.get('inherits'):
                lines.append(f"{cls['inherits']} <|-- {name}")
        lines.append("@enduml")
        return "\n".join(lines)

    @staticmethod
    def component_diagram(nodes: List[Dict], edges: List[Dict]) -> str:
        """生成 PlantUML 组件图"""
        lines = ["@startuml", "skinparam componentStyle uml2"]
        for node in nodes:
            label = node.get('label', node['id'])
            lines.append(f"[{label}] as {node['id']}")
        
        for edge in edges:
            lines.append(f"{edge['from']} --> {edge['to']} : {edge.get('label', '')}")
        lines.append("@enduml")
        return "\n".join(lines)

    @staticmethod
    def from_nx_graph(graph: Any, title: str = "Architecture") -> str:
        """从 NetworkX 图对象生成 PlantUML 关系图"""
        lines = ["@startuml", f"title {title}", "skinparam monochrome true", "skinparam shadowing false"]
        
        for nid, data in graph.nodes(data=True):
            snid = utils.sanitize_id(nid)
            name = data.get('name') or utils.get_clean_display_name(nid, data)
            ntype = data.get('type', 'entity')
            
            if ntype == 'function':
                lines.append(f"entity \"{name}\" as {snid} <<function>>")
            elif ntype in ('class', 'module'):
                lines.append(f"class \"{name}\" as {snid}")
            else:
                lines.append(f"object \"{name}\" as {snid}")
        
        for u, v, data in graph.edges(data=True):
            su = utils.sanitize_id(u)
            sv = utils.sanitize_id(v)
            rel = data.get('rel_type', 'rel')
            lines.append(f"{su} --> {sv} : {rel}")
            
        lines.append("@enduml")
        return "\n".join(lines)


class ReportFormatter:
    """
    工作流结果格式化器。
    将各工作流（架构、搜索、实现等）返回的结构化 JSON 转换为美观的 Markdown。
    """
    
    @staticmethod
    def _make_clickable_link(name: str, file_path: str, line: int = 1) -> str:
        """统一生成可点击的本地文件链接 (支持 Windows 绝对路径)"""
        if not file_path or file_path == "未知文件":
            return name
            
        try:
            # 规范化路径
            clean_path = file_path.replace('\\', '/')
            if not os.path.isabs(clean_path):
                abs_path = os.path.abspath(os.path.join(PROJECT_ROOT, clean_path)).replace('\\', '/')
            else:
                abs_path = clean_path
                
            # 构造 file:/// 协议路径 (Windows 盘符前需要一个斜杠)
            if not abs_path.startswith('/'):
                abs_path = '/' + abs_path
            
            return f"[{name}](file://{abs_path}#L{line})"
        except Exception:
            return name

    @staticmethod
    def format_search_results(results: List[Dict]) -> List[Dict]:
        """格式化搜索结果，用于返回给 MCP"""
        formatted = []
        for res in results:
            symbol = res.get("symbol") or res.get("name") or "未知符号"
            file_path = res.get("file") or res.get("file_path") or "未知文件"
            
            # 优化路径显示
            if file_path and file_path != "未知文件":
                file_path = os.path.normpath(file_path).replace('\\', '/')

            formatted.append({
                "symbol": symbol,
                "type": res.get("type") or "entity",
                "file": file_path,
                "line": res.get("line") or 1,
                "content": res.get("content", "") or res.get("slice", ""), # 添加代码内容
                "score": round(res.get("score", 0.0), 3),
                "match_type": res.get("match_type") or "semantic"
            })
        return formatted

    @staticmethod
    def format_omniscient_report(res: Dict) -> str:
        """格式化全景上帝视角报告"""
        # print(f"[DEBUG] Formatting omniscient report for {res.get('session_id')}", file=sys.stderr)
        if "error" in res:
            return res["error"]
            
        # 统一处理路径链接，确保 Markdown 格式正确
        header = res.get("header", "### 📄 文件全景报告")
        if ":" in header and "(ID:" in header:
            parts = header.split(":", 1)
            main_title = parts[0]
            path_and_id = parts[1].strip()
            path_part = path_and_id.split(" (ID:")[0]
            id_part = path_and_id.split(" (ID:")[1]
            
            # 使用统一链接生成器
            link = ReportFormatter._make_clickable_link(path_part, path_part)
            header = f"{main_title}: {link} (ID:{id_part}"
            
        output = [header]
        output.append(res.get("content", "无内容"))
        
        if res.get("has_more"):
            output.append("\n---")
            output.append(f"#### 📖 分页导航")
            current_page = res.get('current_page', 0)
            total_items = res.get('total_items', 0)
            
            # 计算总页数
            # 注意：这里的 30 应该与 PaginationManager.default_page_size 保持一致
            # 为了严谨，如果 res 中能带回 page_size 最好，目前先硬编码
            page_size = 30 
            total_pages = (total_items - 1) // page_size + 1 if total_items > 0 else 1
            
            output.append(f"- 当前显示: 第 {current_page + 1} / {total_pages} 页")
            # 新增页码详细说明
            output.append(f"- 总条目数: {total_items}")
            output.append(f"- 查看下一页: `expand_panorama(session_id='{res.get('session_id', 'unknown')}', page={current_page + 1})`")
            output.append(f"- 💡 提示: 全景报告包含 API 定义、信号拓扑与场景挂载分析。")
            
        return "\n".join(output)

    @staticmethod
    def format_smart_search_markdown(query: str, results: List[Dict]) -> str:
        """将智能搜索结果格式化为美观的 Markdown 表格"""
        if not results:
            return f"### 🔍 搜索结果: {query}\n> ⚠️ 未发现匹配项。"

        # 默认按分值降序排序
        sorted_results = sorted(results, key=lambda x: x.get("score", 0.0), reverse=True)

        output = [f"### 🔍 智能搜索结果: {query}\n"]
        output.append("| 符号 | 类型 | 文件路径 |")
        output.append("| :--- | :--- | :--- |")

        for res in sorted_results:
            symbol = res.get("symbol", "未知符号")
            stype = res.get("type", "entity")
            file_path = res.get("file", "未知文件")
            line = res.get("line", 1)

            # 使用统一链接生成器
            symbol_link = ReportFormatter._make_clickable_link(symbol, file_path, line)
            file_link = ReportFormatter._make_clickable_link(os.path.basename(file_path), file_path)

            output.append(f"| {symbol_link} | `{stype}` | {file_link} |")

        return "\n".join(output)

    @staticmethod
    def format_trace_chain_markdown(target_symbol: str, results: Dict) -> str:
        """将追踪链结果格式化为美观的列表和 Mermaid 图表"""
        if "error" in results:
            return f"### 🔗 追踪链: {target_symbol}\n> ❌ {results['error']}"

        chain_data = results.get("关系链", [])
        if not chain_data:
            return f"### 🔗 追踪链: {target_symbol}\n> ⚠️ 未发现关联关系。"

        direction = results.get("追踪方向", "未知方向")
        output = [f"### 🔗 追踪链分析: {target_symbol}\n", f"**追踪方向**: {direction}\n"]
        
        # 分类关系
        # 对于 trace_chain，我们通常关注直接相连的节点
        output.append("#### 📊 关系列表")
        
        mermaid = ["flowchart TD"]
        snid_target = utils.sanitize_id(target_symbol)
        mermaid.append(f"    {snid_target}[[\"{target_symbol}\"]]")
        mermaid.append(f"    style {snid_target} fill:#f9f,stroke:#333,stroke-width:4px")
        
        processed_edges = set()

        for item in chain_data:
            f_name = item["from"]
            t_name = item["to"]
            rel = item["relationship"]
            
            # 使用统一链接生成器
            f_link = ReportFormatter._make_clickable_link(f_name, item.get("from_file"), item.get("from_line", 1))
            t_link = ReportFormatter._make_clickable_link(t_name, item.get("to_file"), item.get("to_line", 1))
            
            output.append(f"- {f_link} --({rel})--> {t_link}")
            
            # Mermaid 边
            edge_id = f"{f_name}->{t_name}"
            if edge_id not in processed_edges:
                sf = utils.sanitize_id(f_name)
                st = utils.sanitize_id(t_name)
                mermaid.append(f"    {sf}(\"{f_name}\") -- \"{rel}\" --> {st}(\"{t_name}\")")
                processed_edges.add(edge_id)

        output.append("\n### � 关系图谱")
        output.append(f"```mermaid\n" + "\n".join(mermaid) + "\n```")
        
        return "\n".join(output)

    @staticmethod
    def format_live_scene_tree(resp: Dict) -> str:
        """将实时场景树 JSON 转换为树状 Markdown"""
        # 兼容性处理：如果 resp 本身就是根节点（包含 children 且没有 nodes 键）
        if "nodes" not in resp and "children" in resp:
            root_node = resp
        elif "nodes" in resp:
            nodes = resp["nodes"]
            root_node = nodes[0] if isinstance(nodes, list) and nodes else nodes
        else:
            return f"### 🌳 场景树快照\n> ⚠️ 数据格式异常: {json.dumps(resp)}"

        output = ["### 🌳 实时场景树快照\n"]
        output.append("```text")
        
        def render_node(node, prefix="", is_last=True):
            name = node.get("name", "Unknown")
            type_name = node.get("class") or node.get("type") or "Node"
            
            # 构造当前行的连接符
            marker = "└── " if is_last else "├── "
            if prefix == "": # 根节点特殊处理
                output.append(f" {name} ({type_name})")
            else:
                output.append(f"{prefix}{marker}{name} ({type_name})")
            
            # 准备子节点的通用前缀
            new_prefix = prefix + ("    " if is_last else "│   ")
            
            children = node.get("children", [])
            for i, child in enumerate(children):
                render_node(child, new_prefix, i == len(children) - 1)
        
        render_node(root_node, "", True)
            
        output.append("```")
        output.append("\n💡 **提示**: 场景树反映了当前 Godot 编辑器中运行/编辑的节点层级。")
        return "\n".join(output)

    @staticmethod
    def format_test_results(resp: Dict[str, Any]) -> str:
        """格式化 Godot/Python 测试结果"""
        status = resp.get("status", "unknown")
        icon = "✅" if status == "success" else "❌"
        
        output = [
            f"### {icon} 自动化测试验收报告",
            f"**状态**: {status.upper()}",
            f"**耗时**: {resp.get('duration', 'unknown')}s",
            ""
        ]
        
        # 如果有摘要信息，显示在状态下方
        if "summary" in resp:
            output.append(f"> 📊 **执行摘要**: {resp['summary']}\n")

        tests = resp.get("tests", [])
        if tests:
            output.append("| 测试用例 | 结果 | 错误信息 |")
            output.append("| :--- | :--- | :--- |")
            for test in tests:
                t_status = "OK" if test.get("success") else "FAIL"
                t_icon = "🟢" if test.get("success") else "🔴"
                # 对错误信息进行简单的换行处理，避免表格过宽
                msg = test.get('message', '').replace('\n', '<br>')
                output.append(f"| {test.get('name')} | {t_icon} {t_status} | {msg} |")
        else:
            output.append("> ⚠️ 未发现详细的测试用例执行记录。")
            
        # 如果是 CLI 运行且失败了，可能需要展示一部分原始输出以便调试
        if status != "success" and "raw_output" in resp:
            raw = resp["raw_output"]
            if len(raw) > 1000:
                raw = "..." + raw[-1000:]
            output.append(f"\n#### 📄 原始输出片段 (用于诊断)")
            output.append(f"```text\n{raw}\n```")
            
        return "\n".join(output)

    @staticmethod
    def format_intelligent_slice(result: Dict) -> str:
        """将代码切片结果格式化为 Markdown"""
        if "error" in result:
            return f"### 🧩 代码切片失败\n> ❌ {result['error']}"

        symbol = result.get("symbol", "未知符号")
        file_path = result.get("file", "未知文件")
        line = result.get("line", 1)
        stype = result.get("type", "entity")
        
        # 使用统一链接生成器
        file_link = ReportFormatter._make_clickable_link(file_path, file_path, line)
        
        output = [f"### 🧩 代码智能切片: {symbol}\n"]
        output.append(f"- **位置**: {file_link}")
        output.append(f"- **类型**: `{stype}`")
        
        tags = result.get("tags", [])
        if tags:
            output.append(f"- **标签**: " + " ".join([f"`{t}`" for t in tags]))

        doc = result.get("docstring", "")
        if doc:
            output.append(f"\n#### 📝 文档说明\n{doc}")

        code = result.get("slice", "")
        lang = "gdscript" if file_path.endswith(('.gd', '.gdscript')) else "python"
        output.append(f"\n#### 💻 代码片段\n```{lang}\n{code}\n```")

        callers = result.get("callers", [])
        callees = result.get("calls", [])
        
        if callers or callees:
            output.append("\n#### 🔗 关联上下文")
            if callers: output.append(f"- **上游调用者**: " + ", ".join([f"`{c}`" for c in callers]))
            if callees: output.append(f"- **下游被调用**: " + ", ".join([f"`{c}`" for c in callees]))

        output.append(f"\n> ⚡ 节省了约 {result.get('tokens_saved', 0)} tokens 的上下文占用。")
        return "\n".join(output)

    @staticmethod
    def format_workflow_result(result: Dict) -> str:
        """将工作流结果格式化为美观的 Markdown，确保图形能直接渲染"""
        if not isinstance(result, dict):
            return f"Error: Workflow result is not a dictionary. Got: {type(result)}"
            
        intent = result.get("intent", "unknown")
        error_msg = result.get("error_msg")
        output = []
        
        # 如果有用户可见的错误信息，显著展示在最上方
        if error_msg:
            output.append(f"### ⚠️ 注意\n> {error_msg}\n")
        
        if intent == "architecture_exploration":
            # 特殊处理：全景透视子类型
            if result.get("subtype") == "panorama":
                report = result.get("report", {})
                
                # 统一处理路径链接，确保 Markdown 格式正确
                header = report.get("header", "## 文件全景报告")
                if ":" in header and "(ID:" in header:
                    parts = header.split(":", 1)
                    main_title = parts[0]
                    path_and_id = parts[1].strip()
                    path_part = path_and_id.split(" (ID:")[0]
                    id_part = path_and_id.split(" (ID:")[1]
                    
                    # 规范化路径
                    clean_path = path_part.replace('\\', '/')
                    abs_path = os.path.abspath(os.path.join(PROJECT_ROOT, clean_path)).replace('\\', '/')
                    if not abs_path.startswith('/'):
                        abs_path = '/' + abs_path
                    
                    header = f"{main_title}: [{path_part}](file://{abs_path}) (ID:{id_part}"

                output.append(header)
                output.append(f"\n{report.get('content', '无内容')}")
                
                if report.get("has_more"):
                    output.append("\n---")
                    output.append(f"#### 📖 分页导航")
                    output.append(f"- 当前显示: 第 {report.get('current_page', 0) + 1} 页")
                    output.append(f"- 查看下一页: `expand_panorama(session_id='{report.get('session_id', 'unknown')}', page={report.get('current_page', 0) + 1})`")
                    output.append(f"- 💡 提示: 全景报告包含 API 定义、信号拓扑与场景挂载分析。")
                return "\n".join(output)

            topic = result.get("topic", "未知组件")
            output.append(f"## 架构分析报告: {topic}")
            
            # 组件概览
            summary = result.get('component_summary', '')
            if summary:
                output.append(f"\n### 组件概览\n{summary}")
            
            # 核心：Mermaid 渲染块
            diagram = result.get("architecture_diagram", "")
            if diagram:
                output.append("\n### 依赖关系图")
                output.append(f"```mermaid\n{diagram}\n```")
                
                # 为 Trae IDE 侧边栏提供直接的文本链接，作为点击跳转的补充
                output.append("\n#### 快速导航")
                
                # 从图中提取节点并生成链接
                nodes_info = []
                
                # 尝试从原始结果中获取更多元数据
                # 改进提取逻辑，支持更多格式
                lines = diagram.split('\n')
                for line in lines:
                    # 匹配 Mermaid 中的 click 指令
                    # click snid "file:///path#L123" "Open file"
                    match = re.search(r'click\s+(\w+)\s+"file:///(.*?)"\s+"Open\s+(.*?)"', line)
                    if match:
                        snid = match.group(1)
                        raw_path = match.group(2)
                        display_name = match.group(3).replace('"', '')
                        
                        line_num = "1"
                        if '#L' in raw_path:
                            raw_path, line_num = raw_path.split('#L')
                        
                        # 优化名称提取
                        actual_name = display_name
                        if actual_name.startswith("Open "):
                            actual_name = actual_name[5:]
                        
                        # 如果 display_name 只是文件名，尝试从 ID 恢复更有意义的名称
                        if '.' in actual_name and snid.startswith('n_'):
                            parts = snid.split('_')
                            if len(parts) > 2:
                                actual_name = "_".join(parts[2:])
                            elif len(parts) == 2:
                                actual_name = parts[1]

                        # 转换为 URI 链接
                        try:
                            abs_path = Path(raw_path)
                            if not abs_path.is_absolute():
                                abs_path = (PROJECT_ROOT / raw_path).resolve()
                            link_url = abs_path.as_uri() + f"#L{line_num}"
                            link = f"- [{actual_name}]({link_url})"
                        except Exception:
                            link = f"- [{actual_name}](file:///{raw_path}#L{line_num})"
                        
                        if link not in nodes_info:
                            nodes_info.append(link)
                
                if nodes_info:
                    output.append("\n".join(nodes_info[:20])) # 适当增加显示上限
                else:
                    output.append("- (未提取到可跳转节点)")
            
            # 接口
            interfaces = result.get("key_interfaces", [])
            if interfaces:
                output.append("\n### 关键接口/方法")
                for iface in interfaces:
                    name = iface.get('name') or 'unknown'
                    itype = iface.get('type') or 'member'
                    output.append(f"- `{name}`: {itype}")
            
            # 信号
            signals = result.get("key_signals", [])
            if signals:
                output.append("\n### 定义的信号 (Signals)")
                for sig in signals:
                    output.append(f"- `signal {sig.get('name')}`")
            
            # 逻辑簇
            clusters = result.get("logic_clusters", {})
            if isinstance(clusters, dict) and clusters:
                output.append("\n### 功能逻辑簇 (Logic Clusters)")
                for category, funcs in clusters.items():
                    if funcs and category:
                        output.append(f"- **{category}**: {', '.join([f'`{f}`' for f in funcs])}")
            
            # 审计与建议
            audits = result.get("architectural_audits", [])
            if audits:
                output.append("\n### 架构健康度审计")
                for audit in audits:
                    severity = audit.get('severity', 'INFO')
                    icon = "🔴" if severity == "ERROR" else "🟡" if severity == "WARN" else "🔵"
                    output.append(f"- {icon} **[{severity}]** {audit.get('message')}")
                    
        elif intent == "debugging":
            error_func = result.get('error_function') or '未知故障点'
            output.append(f"## 诊断报告: {error_func}")
            output.append(f"\n> **故障查询**: {result.get('query') or '无查询内容'}")
            
            # 1. 运行时错误
            runtime_errors = result.get("runtime_errors")
            if isinstance(runtime_errors, list) and runtime_errors:
                output.append("\n### 🔴 运行时错误捕获 (Live Console)")
                for err in runtime_errors:
                    if not isinstance(err, dict): continue
                    time_str = err.get('time') or '未知时间'
                    type_str = (err.get('type') or 'ERROR').upper()
                    output.append(f"#### [{time_str}] {type_str}")
                    output.append(f"**错误内容**: `{err.get('content') or '无内容'}`")
                    
                    stack_ctx = err.get('stack_context')
                    if isinstance(stack_ctx, list) and stack_ctx:
                        output.append("**堆栈上下文**:")
                        for s in stack_ctx:
                            if not isinstance(s, dict): continue
                            f = s.get('file', 'unknown')
                            l = s.get('line', 1)
                            c = s.get('code', 'unknown')
                            output.append(f"- `{f}:{l}` -> `{c}`")
                    
                    analysis_str = err.get('analysis')
                    if analysis_str:
                        output.append(f"\n**深度分析**:\n{analysis_str}")
            
            # 2. 语法检查结果
            syntax = result.get("syntax_check")
            if isinstance(syntax, dict):
                if syntax.get("is_valid"):
                    output.append("\n### ✅ 语法校验: 通过")
                else:
                    output.append("\n### ❌ 语法校验: 失败")
                    errors = syntax.get("errors")
                    if isinstance(errors, list):
                        for err in errors:
                            output.append(f"- {err}")
            
            # 3. 调试建议
            suggestions = result.get("suggestions")
            if isinstance(suggestions, list) and suggestions:
                output.append("\n### 💡 调试建议")
                for s in suggestions:
                    output.append(f"- {s}")
            
            # 4. 风格审计详情
            style = result.get("style_violations")
            if isinstance(style, list) and style:
                output.append("\n### 🎨 代码风格建议")
                for v in style:
                    output.append(f"- {v}")
            
            # 5. 嫌疑人推荐
            suspects = result.get("suspects")
            if isinstance(suspects, list) and suspects:
                output.append("\n### 🕵️ 逻辑嫌疑人分析")
                for s in suspects:
                    if not isinstance(s, dict): continue
                    symbol = s.get('symbol') or '未知符号'
                    commits = s.get('recent_commits', 0)
                    score = s.get('score', 0)
                    output.append(f"- **{symbol}**: 修改频次 {commits} | 相关性 {score:.2f}")
            
            # 6. 调用上下文可视化
            call_chain = result.get("call_chain")
            if isinstance(call_chain, list) and len(call_chain) > 1:
                output.append("\n### 🔗 调用上下文分析")
                diagram_lines = ["flowchart LR"]
                for edge in call_chain:
                    u = edge.get('from', 'unknown')
                    v = edge.get('to', 'unknown')
                    rel = edge.get('label', 'calls')
                    su = utils.sanitize_id(u)
                    sv = utils.sanitize_id(v)
                    diagram_lines.append(f"    {su}([\"{u}\"]) -- \"{rel}\" --> {sv}([\"{v}\"])")
                output.append(f"```mermaid\n" + "\n".join(diagram_lines) + "\n```")

            # 7. 故障上下文切片
            ctx = result.get("error_context")
            if isinstance(ctx, dict) and ctx:
                output.append("\n### 📍 故障代码上下文")
                file_path = ctx.get('file', '')
                line = ctx.get('line', 1)
                if file_path:
                    try:
                        abs_path = (PROJECT_ROOT / file_path).resolve()
                        link_url = abs_path.as_uri() + f"#L{line}"
                        output.append(f"文件: [{os.path.basename(file_path)}]({link_url}) 第 {line} 行")
                    except Exception:
                        output.append(f"文件: {file_path} 第 {line} 行")
                output.append(f"```gdscript\n{ctx.get('slice') or ''}\n```")
                
        elif intent == "implementation":
            output.append("## 核心实现逻辑抽取")
            output.append(f"\n> **查询意图**: {result.get('query') or '未知意图'}")
            
            prime_examples = result.get("prime_examples", [])
            if prime_examples:
                # 1. 逻辑步骤总结
                output.append("\n### 实现步骤分解")
                for i, ex in enumerate(prime_examples, 1):
                    symbol = ex.get('symbol') or '未知符号'
                    doc = ex.get('docstring', '')
                    step_desc = doc.split('\n')[0] if doc else f"执行 {symbol} 相关逻辑"
                    output.append(f"{i}. **{symbol}**: {step_desc}")

                # 2. 核心代码切片
                output.append("\n### 核心代码切片")
                for ex in prime_examples:
                    symbol = ex.get('symbol') or '未知符号'
                    file_path = ex.get('file_path') or ''
                    line_num = ex.get('line', 1)
                    
                    if file_path:
                        try:
                            abs_path = (PROJECT_ROOT / file_path).resolve()
                            link_url = abs_path.as_uri() + f"#L{line_num}"
                            link_text = f"[{symbol}]({link_url})"
                        except Exception:
                            link_text = symbol
                    else:
                        link_text = symbol
                    
                    output.append(f"\n#### {link_text}")
                    output.append(f"```gdscript\n{ex.get('slice', '')}\n```")
            else:
                output.append("\n> ⚠️ 未发现直接匹配的参考实现。建议调整关键词或使用更基础的符号进行搜索。")
            
            # 3. 架构建议
            patterns = result.get("suggested_patterns", [])
            if patterns:
                output.append("\n### 专家建议与设计模式")
                for p in patterns:
                    output.append(f"- {p}")
                
        elif intent == "code_search":
            output.append(f"## 代码搜索结果: {result.get('query')}")
            results = result.get("results", [])
            if not results:
                output.append("未找到相关代码。")
            else:
                for i, res in enumerate(results[:5], 1):
                    symbol = res.get('symbol') or res.get('name') or "未知符号"
                    file = res.get('file') or res.get('file_path') or "未知文件"
                    code_content = res.get('content') or res.get('slice') or ''
                    output.append(f"\n### {i}. {symbol} ({file})")
                    output.append(f"```gdscript\n{code_content}\n```")
                    
        elif intent == "implementation_assistant":
            output.append("## 实现辅助建议")
            output.append(f"\n### 类似参考实现")
            examples = result.get("prime_examples", [])
            if examples:
                for ex in examples:
                    symbol = ex.get('symbol') or '未知符号'
                    output.append(f"- **{symbol}**: \n```gdscript\n{ex.get('slice', '')}\n```")
            else:
                output.append("- 无相关参考实现")
            
            impact = result.get("impact_analysis", {})
            if impact:
                output.append("\n### 变更影响预估")
                output.append(f"- **耦合风险**: {impact.get('coupling_risk', '未知')}")
                affected = impact.get('affected_files', [])
                output.append(f"- **受影响文件**: {', '.join(affected) if affected else '无'}")

        else:
            # 兜底：返回原始 JSON 的格式化版本
            return f"```json\n{json.dumps(result, indent=2, ensure_ascii=False)}\n```"
            
        return "\n".join(output)

    @staticmethod
    def generate_dynamic_hint(query: str, results: List[Any], tool_name: str) -> str:
        """根据工具执行结果动态生成引导提示信息 (Dynamic Intent-based Hint)"""
        q = query.lower()
        # 1. 意图识别
        intent = "general"
        if any(k in q for k in ['bug', 'error', 'crash', 'fix', 'debug', '错误', '报错', '崩溃', '不生效']):
            intent = "debugging"
        elif any(k in q for k in ['architecture', 'design', 'structure', '架构', '结构', '依赖', '关系', '调用']):
            intent = "architecture"
        elif any(k in q for k in ['implement', 'add', 'create', '实现', '创建', '怎么写', '增加']):
            intent = "implementation"

        # 2. 结果摘要
        if not results:
            summary = "未发现直接匹配的关联项。"
        else:
            if tool_name == "trace":
                # 针对 trace_chain 的摘要
                if isinstance(results, dict):
                    # 处理 BasicFeatures.trace_chain 返回的字典格式 (全中文键名)
                    chain = results.get("关系链", [])
                    summary = f"追踪到符号 `{results.get('目标符号', '未知')}` 的 {len(chain)} 条直接关联。"
                elif isinstance(results, list):
                    # 处理可能的列表格式
                    try:
                        rel_count = sum(len(r.get('relations', [])) if isinstance(r, dict) else 0 for r in results)
                        summary = f"追踪到 {len(results)} 个起始节点的 {rel_count} 条关联链路。"
                    except Exception:
                        summary = f"追踪到 {len(results)} 个相关实体。"
                else:
                    summary = "追踪结果格式未知。"
            else:
                # 针对 smart_search 的摘要
                if isinstance(results, list):
                    types = set(r.get('type') for r in results if isinstance(r, dict) and r.get('type'))
                    summary = f"识别到 {len(results)} 个高相关性符号 (类型: {', '.join(types) if types else '未知'})。"
                else:
                    summary = "搜索结果格式未知。"

        # 3. 针对性建议
        hints = [f"\n\n---"]
        hints.append(f"💡 **AI 洞察**: {summary}")
        
        if intent == "debugging":
            hints.append("🔍 **调试建议**: 检测到故障分析意图。建议进一步使用 `trace_chain` 检查受影响函数的上游调用者，或者查看 `get_runtime_diagnostics` 获取实时错误堆栈。")
        elif intent == "architecture":
            hints.append("🏗️ **架构建议**: 正在探索系统结构。建议使用 `get_file_omniscient_report` 查看核心脚本的上帝视角报告，了解其在全局中的依赖权重。")
        elif intent == "implementation":
            hints.append("🛠️ **开发建议**: 正在准备功能实现。建议使用 `precheck_code_integrity` 在正式写入代码前进行影子编译校验，确保不会引入语法错误。")
        else:
            hints.append("✨ **下一步建议**: 你可以尝试点击搜索结果中的代码链接直接跳转，或询问“谁调用了这个函数？”来深入探索。")
            
        return "\n".join(hints)


from .engine_graph import KnowledgeGraph
from .db_layer import RelationshipType

class DynamicVisualizer:
    """
    架构可视化器：生成 Mermaid、PlantUML 等多种图表。
    支持按主题动态提取子图，智能布局。
    """
    
    def __init__(self, code_graph: KnowledgeGraph):
        self.graph = code_graph
    
    def generate_diagram(self, 
                         focus_nodes: List[str],
                         engine: str = "mermaid",
                         diagram_type: str = "class",
                         max_nodes: int = 20,
                         include_external: bool = False) -> str:
        """
        统一图表生成接口。
        
        Args:
            focus_nodes: 核心节点ID
            engine: mermaid / plantuml
            diagram_type: class / sequence / flow
            max_nodes: 最大节点限制
        """
        # 1. 提取子图
        nodes = self._extract_subgraph(focus_nodes, max_nodes, include_external)
        
        # 2. 路由到不同引擎
        if engine.lower() == "plantuml":
            return self._generate_plantuml(nodes, diagram_type)
        else:
            return self._generate_mermaid(nodes, diagram_type)

    def _extract_subgraph(self, focus_nodes: List[str], max_nodes: int, include_external: bool) -> set:
        subgraph_nodes = set(focus_nodes)
        queue = list(focus_nodes)
        visited = set(focus_nodes)
        
        while queue and len(subgraph_nodes) < max_nodes:
            node = queue.pop(0)
            if not self.graph.graph.has_node(node): continue
                
            for neighbor in self.graph.graph.neighbors(node):
                if neighbor not in visited:
                    visited.add(neighbor)
                    if include_external or self._is_local_entity(neighbor):
                        subgraph_nodes.add(neighbor)
                        if len(subgraph_nodes) >= max_nodes: break
                        queue.append(neighbor)
            
            try:
                for neighbor in self.graph.graph.predecessors(node):
                    if neighbor not in visited:
                        visited.add(neighbor)
                        if include_external or self._is_local_entity(neighbor):
                            subgraph_nodes.add(neighbor)
                            if len(subgraph_nodes) >= max_nodes: break
                            queue.append(neighbor)
            except: pass
        return subgraph_nodes

    def _is_local_entity(self, node_id: str) -> bool:
        if not self.graph.graph.has_node(node_id): return False
        node_data = self.graph.graph.nodes[node_id]
        file_path = node_data.get('file_path', '')
        return file_path and 'site-packages' not in file_path and 'node_modules' not in file_path

    def _generate_mermaid(self, nodes: set, diagram_type: str) -> str:
        if diagram_type == "class":
            classes = self._collect_class_data(nodes)
            return MermaidRenderer.class_diagram(classes)
        elif diagram_type == "sequence":
            calls = self._collect_call_data(nodes)
            return MermaidRenderer.sequence_diagram(calls)
        else:
            m_nodes, m_edges = self._collect_flow_data(nodes)
            return MermaidRenderer.flow_diagram(m_nodes, m_edges)

    def _generate_plantuml(self, nodes: set, diagram_type: str) -> str:
        if diagram_type == "class":
            classes = self._collect_class_data(nodes)
            return PlantUMLRenderer.class_diagram(classes)
        else:
            m_nodes, m_edges = self._collect_flow_data(nodes)
            return PlantUMLRenderer.component_diagram(m_nodes, m_edges)

    def _collect_class_data(self, nodes: set) -> List[Dict]:
        classes = []
        for nid in nodes:
            data = self.graph.graph.nodes[nid]
            if data.get('type') not in ('class', 'struct', 'enum'): continue
            
            # 提取继承
            inherits = None
            for _, v, edata in self.graph.graph.out_edges(nid, data=True):
                if edata.get('rel_type') == RelationshipType.INHERITS.value:
                    inherits = self.graph.graph.nodes[v].get('name', v)
                    break
            
            classes.append({
                'name': data.get('name', nid),
                'type': data.get('type'),
                'methods': (data.get('metadata') or {}).get('methods', []),
                'attributes': (data.get('metadata') or {}).get('attributes', []),
                'inherits': inherits
            })
        return classes

    def _collect_call_data(self, nodes: set) -> List[Dict]:
        calls = []
        for u, v, edata in self.graph.graph.edges(data=True):
            if u in nodes and v in nodes and edata.get('rel_type') == RelationshipType.CALLS.value:
                calls.append({
                    'from': self.graph.graph.nodes[u].get('name', u),
                    'to': self.graph.graph.nodes[v].get('name', v),
                    'message': 'call'
                })
        return calls

    def _collect_flow_data(self, nodes: set) -> tuple:
        m_nodes = []
        m_edges = []
        for nid in nodes:
            data = self.graph.graph.nodes[nid]
            m_nodes.append({'id': nid, 'label': data.get('name', nid), 'type': data.get('type')})
            for _, v, edata in self.graph.graph.out_edges(nid, data=True):
                if v in nodes:
                    m_edges.append({'from': nid, 'to': v, 'label': edata.get('rel_type', '')})
        return m_nodes, m_edges
