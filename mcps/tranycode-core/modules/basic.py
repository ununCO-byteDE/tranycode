import os
import sys
import json
import time
import textwrap
import sqlite3
import subprocess
import re
import ast
import networkx as nx
from pathlib import Path
from typing import List, Dict, Any, Optional, Union
from collections import defaultdict
import math
from .formatter import MermaidRenderer
from .engine_graph import KnowledgeGraph
from .config import DB_PATH, PROJECT_ROOT

from .utils import (
    get_rel_path, sanitize_id, get_clean_display_name, 
    compact_code, infer_entity_type, CodePatterns
)
from .parsers import FastCodeParser
from .state import task_manager, pagination_manager
import hashlib

class BasicFeatures:
    def __init__(self, kg: KnowledgeGraph):
        self.kg = kg
        self.graph = kg.graph
        self.repo_path = PROJECT_ROOT
        self.parser = FastCodeParser() # 用于实时提取 API
        
        # 缓存辅助索引以加速检索
        self._last_graph_version = 0
        self.name_to_entity_ids = {}
        self.entity_id_to_name = {}
        self._rebuild_indices()

    def _rebuild_indices(self, force: bool = False):
        """构建名称到 ID 的映射，用于快速检索 (增量或跳过)"""
        # 如果图谱没有变化，跳过重建
        # 注意：这里我们简单地检查节点数量，更完善的做法是使用版本号
        current_version = self.graph.number_of_nodes() + self.graph.number_of_edges()
        if not force and current_version == self._last_graph_version:
            return
            
        self.name_to_entity_ids = {}
        self.entity_id_to_name = {}
        
        # 利用 KnowledgeGraph 已有的索引加速
        if hasattr(self.kg, '_name_index'):
            self.name_to_entity_ids = self.kg._name_index.copy()
            # entity_id_to_name 仍然需要遍历一次，或者从 graph 节点获取
            for nid, data in self.graph.nodes(data=True):
                name = get_clean_display_name(nid, data)
                if name and name != "unknown":
                    self.entity_id_to_name[nid] = name
        else:
            # 降级方案：全量遍历
            for nid, data in self.graph.nodes(data=True):
                name = get_clean_display_name(nid, data)
                if name and name != "unknown":
                    if name not in self.name_to_entity_ids:
                        self.name_to_entity_ids[name] = []
                    self.name_to_entity_ids[name].append(nid)
                    self.entity_id_to_name[nid] = name
                
                raw_name = data.get('name')
                if raw_name and raw_name not in ("unknown", "__file__", "__module__", "__script__", name):
                    if raw_name not in self.name_to_entity_ids:
                        self.name_to_entity_ids[raw_name] = []
                    self.name_to_entity_ids[raw_name].append(nid)
        
        self._last_graph_version = current_version

    def structural_search(self, query: str) -> List[Dict]:
        """
        基于图谱的结构检索 (支持中文返回)
        """
        results = []
        self._rebuild_indices()
        
        # 精确匹配
        exact_ids = self.name_to_entity_ids.get(query, [])
        for eid in exact_ids:
            node_data = self.graph.nodes[eid]
            clean_name = self.entity_id_to_name.get(eid, node_data.get("name", "unknown"))
            results.append({
                "id": eid,
                "名称": clean_name,
                "类型": infer_entity_type(eid, clean_name, node_data),
                "文件路径": get_rel_path(node_data.get("file_path", ""), self.repo_path),
                "行号": node_data.get("line"),
                "匹配类型": "精确匹配"
            })
        
        # 模糊匹配
        if len(results) < 5:
            for name, ids in self.name_to_entity_ids.items():
                if query.lower() in name.lower() and name != query:
                    for eid in ids:
                        node_data = self.graph.nodes[eid]
                        results.append({
                            "id": eid,
                            "名称": name,
                            "类型": infer_entity_type(eid, name, node_data),
                            "文件路径": get_rel_path(node_data.get("file_path", ""), self.repo_path),
                            "行号": node_data.get("line"),
                            "匹配类型": "模糊匹配"
                        })
                        
        return results[:20]

    def trace_flow(self, start_symbol: str, direction: str = "down", depth: int = 3) -> List[str]:
        """追踪数据/调用流 (支持中文标注)"""
        start_ids = self.name_to_entity_ids.get(start_symbol, [])
        if not start_ids:
            return [f"未找到符号: {start_symbol}"]
        
        all_paths = []
        for sid in start_ids:
            g = self.graph if direction == "down" else self.graph.reverse(copy=False)
            if sid not in g: continue
                
            bfs_edges = list(nx.bfs_edges(g, sid, depth_limit=depth))
            # 重建路径并转换为中文描述
            parent_map = {t: s for s, t in bfs_edges}
            leaf_nodes = {t for _, t in bfs_edges} - {s for s, _ in bfs_edges}
            
            for leaf in leaf_nodes:
                path = []
                curr = leaf
                while curr in parent_map:
                    path.insert(0, curr)
                    curr = parent_map[curr]
                path.insert(0, sid)
                
                names = []
                for i, nid in enumerate(path):
                    name = self.entity_id_to_name.get(nid, "未知节点")
                    if i > 0:
                        edge_data = self.graph.get_edge_data(path[i-1], nid) or {}
                        rel = edge_data.get("rel_type", "关联")
                        rel_cn = {'calls': '调用', 'refers': '引用', 'defines': '定义', 'inherits': '继承'}.get(rel.lower(), rel)
                        names.append(f" --({rel_cn})--> {name}")
                    else:
                        names.append(name)
                all_paths.append("".join(names))
                
        return all_paths[:20]

    def trace_chain(self, target_symbol: str, direction: str = "down", depth: int = 2) -> Dict[str, Any]:
        """追踪符号的引用链/继承链 (全中文支持)"""
        results = self.structural_search(target_symbol)
        if not results:
            return {"error": f"未找到符号: {target_symbol}"}
            
        target_id = results[0]["id"]
        
        # 使用图谱进行追踪
        g = self.graph if direction == "down" else self.graph.reverse(copy=False)
        if target_id not in g:
            return {"symbol": target_symbol, "chain": []}
            
        # 获取子图
        nodes = {target_id}
        current_layer = {target_id}
        for _ in range(depth):
            next_layer = set()
            for n in current_layer:
                next_layer.update(g.successors(n))
            nodes.update(next_layer)
            current_layer = next_layer
            
        subgraph = g.subgraph(nodes)
        
        # 转换为可视化友好的格式
        chain_data = []
        for u, v, data in subgraph.edges(data=True):
            rel = data.get("rel_type", "关联")
            rel_cn = {'calls': '调用', 'refers': '引用', 'defines': '定义', 'inherits': '继承'}.get(rel.lower(), rel)
            
            u_data = self.graph.nodes[u]
            v_data = self.graph.nodes[v]
            
            chain_data.append({
                "from": self.entity_id_to_name.get(u, u),
                "from_file": get_rel_path(u_data.get("file_path", ""), self.repo_path),
                "from_line": u_data.get("line", 1),
                "to": self.entity_id_to_name.get(v, v),
                "to_file": get_rel_path(v_data.get("file_path", ""), self.repo_path),
                "to_line": v_data.get("line", 1),
                "relationship": rel_cn
            })
            
        return {
            "目标符号": target_symbol,
            "追踪方向": "下游 (谁用了我)" if direction == "down" else "上游 (我用了谁)",
            "关系链": chain_data
        }

    def extract_api_view(self, file_path: Path) -> str:
        """[OPTIMIZED] 提取文件的 API 概览 (仅签名和文档字符串)"""
        if not file_path.exists(): return "File not found."
        suffix = file_path.suffix.lower()
        content = file_path.read_text(encoding='utf-8', errors='ignore')
        output = []
        if suffix == '.py':
            try:
                tree = ast.parse(content)
                for node in ast.iter_child_nodes(tree):
                    if isinstance(node, ast.ClassDef):
                        doc = ast.get_docstring(node) or "No docstring."
                        output.append(f"\nclass {node.name}:\n    \"\"\"{doc}\"\"\"")
                        for subnode in ast.iter_child_nodes(node):
                            if isinstance(subnode, (ast.FunctionDef, ast.AsyncFunctionDef)):
                                args = [a.arg for a in subnode.args.args]
                                sdoc = ast.get_docstring(subnode) or ""
                                sig = f"    def {subnode.name}({', '.join(args)}):"
                                output.append(f"{sig}\n        \"\"\"{sdoc}\"\"\"" if sdoc else sig)
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        args = [a.arg for a in node.args.args]
                        doc = ast.get_docstring(node) or ""
                        sig = f"def {node.name}({', '.join(args)}):"
                        output.append(f"{sig}\n    \"\"\"{doc}\"\"\"" if doc else sig)
            except Exception as e:
                return f"Python parse error: {e}"
        elif suffix == '.gd':
            lines = content.splitlines()
            for i, line in enumerate(lines, 1):
                stripped = line.strip()
                if stripped.startswith("func ") or stripped.startswith("static func "):
                    sig_line = line.strip()
                    if ":" in sig_line:
                        if sig_line.endswith(":"):
                            output.append(sig_line[:-1].strip())
                        else:
                            parts = sig_line.split(":")
                            # 处理带返回类型的 func name() -> type:
                            output.append(sig_line.rsplit(":", 1)[0].strip())
                    else:
                        output.append(sig_line)
                    if i < len(lines):
                        next_line = lines[i].strip()
                        if next_line.startswith("##"): output.append(f"    {next_line}")
                elif stripped.startswith("class_name "):
                    output.append(f"\n{stripped}")
                elif stripped.startswith("signal "):
                    output.append(stripped)
        return "\n".join(output)

    def get_file_summary(self, file_path_str: str) -> Dict[str, Any]:
        """
        [OMNISCIENT] 生成文件的全景报告：API 视图 + 信号拓扑 + 场景挂载。
        (全中文支持，支持分页缓存)
        """
        file_path = Path(file_path_str)
        if not file_path.is_absolute():
            file_path = self.repo_path / file_path_str
            
        if not file_path.exists():
            return {"error": f"文件未找到: {file_path_str}"}
            
        rel_path = get_rel_path(str(file_path), str(self.repo_path))
        
        # 收集所有行
        all_report_lines = []
        
        # 0. 文件基础信息
        try:
            if file_path.exists():
                content = file_path.read_text(encoding='utf-8', errors='ignore')
                lines_count = len(content.splitlines())
                file_size = len(content) / 1024 # KB
                suffix = file_path.suffix.lstrip('.')
                mtime = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(file_path.stat().st_mtime))
                
                all_report_lines.append(f"**[文件基础信息]**")
                all_report_lines.append(f"  - 规模: {lines_count} 行 ({file_size:.1f} KB)")
                all_report_lines.append(f"  - 类型: {suffix.upper() if suffix else 'UNKNOWN'}")
                all_report_lines.append(f"  - 最后修改: {mtime}")
                
                # 统计引用
                incoming = 0
                outgoing = 0
                for nid, data in self.graph.nodes(data=True):
                    if data.get('file_path') == str(file_path):
                        incoming += self.graph.in_degree(nid)
                        outgoing += self.graph.out_degree(nid)
                all_report_lines.append(f"  - 关联度: 入站引用 {incoming}, 出站依赖 {outgoing}")
            else:
                all_report_lines.append(f"**[文件基础信息]** (文件不存在)")
        except Exception as e:
            all_report_lines.append(f"**[文件基础信息]** (提取失败: {str(e)})")

        # 1. API 定义 (改进：分类显示)
        all_report_lines.append("\n**[API 定义视图]**")
        try:
            api_view = self.extract_api_view(file_path)
            if api_view:
                signals = []
                public_methods = []
                private_methods = []
                classes = []
                
                for line in api_view.splitlines():
                    stripped = line.strip()
                    if stripped.startswith("signal "):
                        signals.append(line)
                    elif stripped.startswith("class_name ") or stripped.startswith("class "):
                        classes.append(line)
                    elif stripped.startswith("func ") or stripped.startswith("static func "):
                        if stripped.startswith("func _") or stripped.startswith("static func _"):
                            private_methods.append(line)
                        else:
                            public_methods.append(line)
                    else:
                        public_methods.append(line)
                
                if classes:
                    all_report_lines.append("  [类定义]")
                    all_report_lines.extend([f"    {l}" for l in classes])
                if signals:
                    all_report_lines.append("  [信号]")
                    all_report_lines.extend([f"    {l}" for l in signals])
                if public_methods:
                    all_report_lines.append("  [公开方法]")
                    all_report_lines.extend([f"    {l}" for l in public_methods[:15]])
                    if len(public_methods) > 15:
                        all_report_lines.append(f"    ... 还有 {len(public_methods)-15} 个公开方法")
                if private_methods:
                    all_report_lines.append("  [私有方法]")
                    all_report_lines.extend([f"    {l}" for l in private_methods[:10]])
                    if len(private_methods) > 10:
                        all_report_lines.append(f"    ... 还有 {len(private_methods)-10} 个私有方法")
            else:
                all_report_lines.append("  (无公开 API 定义)")
        except Exception as e:
            all_report_lines.append(f"  [ERROR] API 提取失败: {e}")
        
        # 2. 信号通信拓扑
        all_report_lines.append("\n**[信号通信拓扑]**")
        try:
            content = file_path.read_text(encoding='utf-8', errors='ignore')
            symbols = CodePatterns.extract_symbols(content, file_path.suffix)
            signals = symbols.get("signals", [])
            
            if signals:
                import concurrent.futures
                for sig in signals:
                    try:
                        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                            future = executor.submit(self.kg.trace_signal_topology, sig)
                            topo = future.result(timeout=1.0) # 信号拓扑分析限制 1 秒
                            emitters = len(topo.get('emitters', []))
                            receivers = len(topo.get('receivers', []))
                            all_report_lines.append(f"- 信号 `{sig}`: {emitters} 个发射源, {receivers} 个接收者")
                    except concurrent.futures.TimeoutError:
                        all_report_lines.append(f"- 信号 `{sig}`: 分析超时 (跳过)")
                    except Exception as e:
                        all_report_lines.append(f"- 信号 `{sig}`: 分析失败 ({e})")
            else:
                all_report_lines.append("- (该文件未定义信号)")
        except Exception as e:
            all_report_lines.append(f"- [ERROR] 信号分析失败: {e}")
            
        # 3. 场景挂载分析
        all_report_lines.append("\n**[场景挂载分析]**")
        try:
            # 添加超时保护 (2秒)
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(self.kg.get_scene_mountings, file_path)
                try:
                    mountings = future.result(timeout=2.0)
                    if mountings:
                        all_report_lines.append(f"- 已挂载到 {len(mountings)} 个场景:")
                        for m in mountings:
                            all_report_lines.append(f"  - {m}")
                    else:
                        all_report_lines.append("- (未在任何场景中发现挂载)")
                except concurrent.futures.TimeoutError:
                    all_report_lines.append("- [ERROR] 场景分析超时 (跳过)")
        except Exception as e:
            all_report_lines.append(f"- [ERROR] 场景分析失败: {e}")
            
        # 生成唯一 Session ID
        session_id = hashlib.md5(f"panorama:{rel_path}:{time.time()}".encode()).hexdigest()[:8]
        header = f"### 📄 文件全景报告: {rel_path} (ID: {session_id})"
        
        # 注册到分页管理器
        return pagination_manager.register_result(session_id, all_report_lines, header)

    def get_module_summary(self, module_name: Union[str, Path]) -> str:
        """生成组件/模块的高级摘要 (中文)"""
        target = str(module_name).replace('\\', '/').strip('/')
        module_entities = []
        
        # 优化：利用 file_path_index
        if hasattr(self.kg, '_file_path_index'):
            for fp, nids in self.kg._file_path_index.items():
                if target in str(fp).replace('\\', '/'):
                    for nid in nids:
                        module_entities.append((nid, self.graph.nodes[nid]))
        else:
            # 降级：全量遍历
            for nid, data in self.graph.nodes(data=True):
                fp = data.get('file_path', '').replace('\\', '/')
                if target in fp:
                    module_entities.append((nid, data))
        
        if not module_entities:
            return f"[警告] 未找到模块: `{module_name}`"

        output = [f"### 📦 模块架构摘要: {module_name}"]
        
        # 统计信息
        types = defaultdict(int)
        for _, data in module_entities:
            types[data.get('type', 'unknown')] += 1
        
        output.append("\n**[组成成分]**")
        for t, count in types.items():
            t_cn = {'file': '文件', 'class': '类', 'function': '函数', 'signal': '信号'}.get(t, t)
            output.append(f"- {t_cn}: {count}")
            
        # 核心节点 (按入度排序)
        output.append("\n**[核心实体]**")
        core_nodes = sorted(module_entities, key=lambda x: self.graph.in_degree(x[0]), reverse=True)[:5]
        for nid, data in core_nodes:
            name = get_clean_display_name(nid, data)
            output.append(f"- `{name}` (被引用次数: {self.graph.in_degree(nid)})")
            
        return "\n".join(output)
