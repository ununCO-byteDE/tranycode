import os
import sys
import threading
import sqlite3
import json
import networkx as nx
from pathlib import Path
from typing import Dict, List, Any, Optional, Union, Tuple
from dataclasses import asdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from .utils import get_rel_path
from .config import config, DB_PATH, IGNORE_DIRS, PROJECT_ROOT
from .db_layer import GraphCache, FileAnalysis, calculate_priority, RelationshipType
from .parsers import FastCodeParser
from .parsersd import DeepParserAdapter

class KnowledgeGraph:
    def __init__(self):
        self.cache = GraphCache(config.DB_PATH)
        self.parser = FastCodeParser()
        self.graph = nx.DiGraph()
        self._graph_lock = threading.RLock()
        self._initialized = False
        # 建立索引以加速检索
        self._name_type_index = {} # (name, type) -> [node_ids]
        self._file_path_index = {} # file_path -> [node_ids]
        self._name_index = {}      # name -> [node_ids]
        self._initialize_graph()

    def _initialize_graph(self):
        """初始化：从数据库加载存量图谱数据"""
        with self._graph_lock:
            try:
                print("[GRAPH] Initializing memory graph from database...")
                self._name_type_index = {} 
                self._file_path_index = {}
                self._name_index = {}

                # 1. 加载所有节点 (符号)
                with sqlite3.connect(str(DB_PATH)) as conn:
                    conn.row_factory = sqlite3.Row
                    cursor = conn.cursor()
                    cursor.execute("SELECT * FROM symbol_definitions")
                    for row in cursor.fetchall():
                        metadata = {}
                        if row['metadata_json']:
                            try:
                                metadata = json.loads(row['metadata_json'])
                            except:
                                pass
                        
                        # 规范化路径
                        rel_path = get_rel_path(row['file_path'], str(PROJECT_ROOT))
                        
                        symbol_id = row['symbol_id']
                        name = row['name']
                        stype = row['type']

                        self.graph.add_node(
                            symbol_id,
                            name=name,
                            type=stype,
                            file_path=rel_path,
                            line=row['line'],
                            scope=row['scope'],
                            docstring=row['docstring'] or "",
                            metadata=metadata
                        )

                        # 更新索引
                        self._add_to_indices(symbol_id, name, stype, rel_path)
                    
                    # 2. 加载所有关系 (边)
                    # 优先从 deep_results 加载，如果不存在则尝试 quick_results
                    cursor.execute("""
                        SELECT q.file_hash, q.basic_relations, d.full_relations 
                        FROM quick_results q
                        LEFT JOIN deep_results d ON q.file_hash = d.file_hash
                    """)
                    for row in cursor.fetchall():
                        # 优先使用深度解析的关系，否则使用基础解析的关系
                        rel_json = row['full_relations'] or row['basic_relations']
                        if rel_json:
                            relations = json.loads(rel_json)
                            for rel in relations:
                                self._add_relation_to_graph(rel)
                
                self._initialized = True
                print(f"[GRAPH] Graph initialized: {self.graph.number_of_nodes()} nodes, {self.graph.number_of_edges()} edges.")
            except Exception as e:
                print(f"[ERROR] Graph initialization failed: {e}")

    def _add_to_indices(self, node_id: str, name: str, stype: str, file_path: Optional[str]):
        """辅助方法：更新索引"""
        if name:
            # name_type 索引
            idx_key = (name, stype)
            if idx_key not in self._name_type_index:
                self._name_type_index[idx_key] = []
            if node_id not in self._name_type_index[idx_key]:
                self._name_type_index[idx_key].append(node_id)
            
            # name 索引
            if name not in self._name_index:
                self._name_index[name] = []
            if node_id not in self._name_index[name]:
                self._name_index[name].append(node_id)
        
        if file_path:
            # file_path 索引
            if file_path not in self._file_path_index:
                self._file_path_index[file_path] = []
            if node_id not in self._file_path_index[file_path]:
                self._file_path_index[file_path].append(node_id)

    def _remove_from_indices(self, node_id: str, data: Dict):
        """辅助方法：从索引中移除"""
        name = data.get('name')
        stype = data.get('type')
        file_path = data.get('file_path')
        
        if name:
            idx_key = (name, stype)
            if idx_key in self._name_type_index and node_id in self._name_type_index[idx_key]:
                self._name_type_index[idx_key].remove(node_id)
            if name in self._name_index and node_id in self._name_index[name]:
                self._name_index[name].remove(node_id)
        
        if file_path:
            if file_path in self._file_path_index and node_id in self._file_path_index[file_path]:
                self._file_path_index[file_path].remove(node_id)

    def get_file_line_counts(self) -> Dict[str, int]:
        """获取所有文件的行数统计 (返回相对于项目根目录的路径)"""
        from .config import PROJECT_ROOT
        counts = {}
        with sqlite3.connect(str(DB_PATH)) as conn:
            cursor = conn.cursor()
            
            # 使用统一的辅助函数来规范化路径为相对路径
            def normalize_path(p):
                return get_rel_path(p, str(PROJECT_ROOT))

            # 兼容两个表，优先从 quick_results 取
            cursor.execute("SELECT file_path, line_count FROM quick_results")
            for row in cursor.fetchall():
                rel_p = normalize_path(row[0])
                if rel_p:
                    counts[rel_p] = row[1]
            
            cursor.execute("SELECT file_path, line_count FROM file_analysis")
            for row in cursor.fetchall():
                rel_p = normalize_path(row[0])
                if rel_p and rel_p not in counts:
                    counts[rel_p] = row[1]
        return counts

    def _add_relation_to_graph(self, rel: Dict):
        """将关系添加到内存图谱并计算权重"""
        source = rel.get("source_id")
        target = rel.get("target_id")
        if not source or not target:
            return

        # 如果节点不存在，可能是一个外部引用或尚未解析的符号
        # 我们仍然添加节点，但标记为 incomplete
        if not self.graph.has_node(source):
            self.graph.add_node(source, incomplete=True)
        if not self.graph.has_node(target):
            self.graph.add_node(target, incomplete=True)

        rel_type = rel.get("rel_type", "refers")
        weight = self._calculate_weight(rel)
        
        self.graph.add_edge(
            source, target,
            rel_type=rel_type,
            weight=weight,
            file_path=rel.get("file_path"),
            line=rel.get("line")
        )

    def _calculate_weight(self, rel: Dict) -> float:
        """计算边权重：基于关系类型和上下文"""
        base_weights = {
            RelationshipType.INHERITS.value: 5.0,
            RelationshipType.IMPORTS.value: 3.0,
            RelationshipType.CALLS.value: 2.0,
            RelationshipType.CONTAINS.value: 4.0,
            RelationshipType.ACCESSES.value: 1.5,
            RelationshipType.REFERS.value: 1.0
        }
        rel_type = rel.get("rel_type")
        weight = base_weights.get(rel_type, 1.0)
        
        # 如果是跨文件引用，增加权重（代表更强的耦合）
        # 假设 source_id 和 target_id 格式包含文件路径
        source_id = rel.get("source_id", "")
        target_id = rel.get("target_id", "")
        if ":" in source_id and ":" in target_id:
            src_file = source_id.split(":")[0]
            tgt_file = target_id.split(":")[0]
            if src_file != tgt_file:
                weight *= 1.2
                
        return weight

    def _remove_file_from_graph(self, file_path: str):
        """从图谱中移除与特定文件相关的所有节点和边"""
        # 确保输入路径是相对的
        rel_target = get_rel_path(file_path, str(PROJECT_ROOT))
        
        with self._graph_lock:
            # 找到所有属于该文件的节点 (利用索引)
            nodes_to_remove = self._file_path_index.get(rel_target, []).copy()
            
            # 兜底：检查 ID 是否以该路径开头 (针对可能没在索引里的节点)
            for n, d in self.graph.nodes(data=True):
                if n not in nodes_to_remove:
                    if n.startswith(rel_target + ":") or n == rel_target:
                        nodes_to_remove.append(n)
            
            # 从图谱和索引中移除节点
            for n in nodes_to_remove:
                if self.graph.has_node(n):
                    data = self.graph.nodes[n]
                    self._remove_from_indices(n, data)
            
            self.graph.remove_nodes_from(nodes_to_remove)
            
            # 还要移除那些 file_path 属性匹配该文件的边
            edges_to_remove = []
            for u, v, d in self.graph.edges(data=True):
                edge_fp = d.get("file_path")
                if edge_fp and get_rel_path(edge_fp, str(PROJECT_ROOT)) == rel_target:
                    edges_to_remove.append((u, v))
            
            self.graph.remove_edges_from(edges_to_remove)

    def _update_graph_for_file(self, file_path: str, symbols: List[Dict], relations: List[Dict]):
        """增量更新：更新单个文件的图谱数据"""
        with self._graph_lock:
            # 1. 先清理旧数据
            self._remove_file_from_graph(file_path)
            
            # 2. 添加新节点
            for s in symbols:
                if hasattr(s, 'to_dict'):
                    s = s.to_dict()
                elif hasattr(s, '__dict__'):
                    s = asdict(s)
                
                symbol_id = s.get('symbol_id') or f"{file_path}:{s.get('line')}:{s.get('type')}:{s.get('name')}"
                name = s.get('name')
                stype = s.get('type')
                
                self.graph.add_node(
                    symbol_id,
                    name=name,
                    type=stype,
                    file_path=file_path,
                    line=s.get('line'),
                    scope=s.get('scope', 'global'),
                    docstring=s.get('docstring', ''),
                    metadata=s.get('metadata', {})
                )

                # 同步更新索引
                self._add_to_indices(symbol_id, name, stype, file_path)
            
            # 3. 添加新关系
            for rel in relations:
                self._add_relation_to_graph(rel)

    def incremental_build(self, project_root: Path) -> Dict:
        """增量构建：阶段一（快速扫描）"""
        disk_files = []
        for root, dirs, files in os.walk(project_root):
            dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
            for file in files:
                if any(file.endswith(ext) for ext in self.parser._parsers.keys()):
                    disk_files.append(Path(root) / file)

        # 转换为相对于项目根目录的路径，以便与数据库匹配
        rel_disk_files = [get_rel_path(str(fp), str(project_root)) for fp in disk_files]
        
        changed = 0
        deleted_paths = self.cache.get_deleted_paths(rel_disk_files)
        for dp in deleted_paths:
            self._remove_file_from_graph(dp)
            
        deleted = self.cache.remove_deleted_files(rel_disk_files)

        for fp in disk_files:
            rel_path = get_rel_path(str(fp), str(project_root))
            try:
                fhash = self.cache.get_file_hash(fp)
                # 如果文件未改变，跳过快速解析
                if not fhash or not self.cache.is_file_changed(rel_path, fhash):
                    continue
                
                # 执行快速解析
                result = self.parser.parse_file(fp)
                
                # 存储快速结果 (包含关系，以便立即在图谱中可见)
                self.cache.save_quick_result(
                    file_hash=fhash,
                    file_path=rel_path,
                    symbols=[asdict(s) for s in result.get("symbols", [])],
                    relations=result.get("relationships", []), 
                    deps=result.get("dependencies", []),
                    line_count=(result.get("metadata") or {}).get("line_count", 0),
                    time_ms=int((result.get("metadata") or {}).get("parse_time", 0) * 1000),
                    size=fp.stat().st_size
                )
                
                # 同步更新内存图谱 (包含符号和关系)
                self._update_graph_for_file(
                    rel_path, 
                    [asdict(s) for s in result.get("symbols", [])], 
                    result.get("relationships", [])
                )
                
                changed += 1
            except Exception as e:
                print(f"[WARNING] Quick parse failed for {rel_path}: {e}")

        return {"total": len(disk_files), "changed": changed, "deleted": deleted}

  
    
    def start_background_analysis(self, project_root: str):
        """阶段二：异步并行全项目快速关系解析，填充 quick_results"""
        project_root_path = Path(project_root)
        
        # 获取所有待处理文件
        disk_files = []
        for root, dirs, files in os.walk(project_root_path):
            dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
            for file in files:
                if any(file.endswith(ext) for ext in self.parser._parsers.keys()):
                    disk_files.append(Path(root) / file)

        def _bg_worker():
            print("[INFO] Phase 2: Background relationship analysis started...")
            with ThreadPoolExecutor(max_workers=config.max_workers) as executor:
                # 提交所有文件的全量解析任务 (symbol_only=False)
                futures = {executor.submit(self.parser.parse_file, fp): fp for fp in disk_files}
                
                for future in as_completed(futures):
                    fp = futures[future]
                    try:
                        result = future.result()
                        # 获取文件哈希用于持久化
                        rel_path = get_rel_path(str(fp), str(project_root_path))
                        fhash = self.cache.get_file_hash(fp)
                        
                        # 存储到 quick_results
                        # result 结构: {"symbols": [], "relationships": [], "dependencies": [], "metadata": {}}
                        self.cache.save_quick_result(
                            file_hash=fhash,
                            file_path=rel_path,
                            symbols=[asdict(s) for s in result["symbols"]],
                            relations=result["relationships"],
                            deps=result["dependencies"],
                            time_ms=int((result.get("metadata") or {}).get("parse_time", 0) * 1000),
                            size=fp.stat().st_size
                        )
                        
                        # 阶段二完成一个文件后，计算并更新其深度解析优先级，为阶段三铺路
                        priority = calculate_priority(
                            file_path=rel_path,
                            size=fp.stat().st_size,
                            ref_count=len(result["relationships"]),
                            last_modified=fp.stat().st_mtime
                        )
                        self.cache.update_priority(fhash, priority)
                        
                        # 同步更新内存图谱 (Phase 2)
                        self._update_graph_for_file(
                            rel_path, 
                            [asdict(s) for s in result["symbols"]], 
                            result["relationships"]
                        )
                        
                    except Exception as e:
                        print(f"[WARNING] Background parse failed for {fp}: {e}", file=sys.stderr)
            
            print("[OK] Phase 2: Background relationship analysis complete.")
            # 阶段二完成后，可以自动触发一次阶段三的检查
            # self.process_pending_deep_tasks() # 留给阶段三实现

        # 启动后台线程
        threading.Thread(target=_bg_worker, daemon=True).start()
        
    def start_priority_deep_analysis(self, project_root: str):
        """阶段三：基于优先级的增量深度解析循环"""
        project_root_path = Path(project_root)
        
        def _deep_worker():
            import time
            print("[INFO] Phase 3: Priority-based deep analysis loop started...")
            
            while True:
                # 1. 从数据库获取待处理的深度解析任务（按优先级排序）
                # 任务包含: file_hash, file_path, priority
                pending_tasks = self.cache.get_pending_deep_tasks(limit=10)
                
                if not pending_tasks:
                    # 如果没有任务，休眠一段时间后继续检查（增量热更新的核心）
                    time.sleep(5)
                    continue
                
                print(f"[INFO] Processing {len(pending_tasks)} high-priority deep analysis tasks...")
                
                for task in pending_tasks:
                    fhash = task['file_hash']
                    rel_path = task['file_path']
                    abs_path = project_root_path / rel_path
                    
                    if not abs_path.exists():
                        self.cache.delete_file_analysis(rel_path)
                        continue
                        
                    try:
                        # 核心步骤：调用深度解析适配器 (DeepParserAdapter)
                        # 这里的解析是耗时的，会提取跨文件的关系和全量引用
                        deep_result = DeepParserAdapter.deep_parse(abs_path, self.graph)
                        
                        # 存储到 deep_results
                        self.cache.save_deep_result(
                            file_hash=fhash,
                            file_path=rel_path,
                            full_relations=deep_result["relationships"],
                            time_ms=deep_result["parse_time"]
                        )
                        
                        # 同步更新内存图谱 (Phase 3: 深度关系)
                        self._update_graph_for_file(
                            rel_path, 
                            [], # 符号在 Phase 1/2 已提取
                            deep_result["relationships"]
                        )
                        
                    except Exception as e:
                        print(f"[WARNING] Deep parse failed for {rel_path}: {e}", file=sys.stderr)
                        # 失败后可以适当降低优先级，防止死循环卡在坏文件上
                        self.cache.update_priority(fhash, max(0, task['priority'] - 20))
                
                # 每轮任务结束后稍微喘息，避免长时间占用 CPU
                time.sleep(1)

        # 启动后台常驻线程
        threading.Thread(target=_deep_worker, daemon=True).start()

    def _identify_project_type(self, project_root: Path) -> str:
        """识别项目类型 (Godot, Python, etc.)"""
        if (project_root / "project.godot").exists():
            return "godot"
        elif any((project_root / f).exists() for f in ["setup.py", "requirements.txt", "pyproject.toml"]):
            return "python"
        else:
            # 基于文件扩展名判断
            for root, dirs, files in os.walk(project_root):
                dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
                for file in files:
                    if file.endswith(".py"):
                        return "python"
                    elif file.endswith(".cs"):
                        return "csharp"
                    elif file.endswith(".js") or file.endswith(".ts"):
                        return "javascript"
            return "unknown"

    def get_entity_by_id(self, entity_id: str) -> Optional[Dict]:
        """通过 ID 获取实体信息"""
        with self._graph_lock:
            if self.graph.has_node(entity_id):
                data = self.graph.nodes[entity_id]
                if data.get('incomplete'):
                    return None
                res = data.copy()
                res['id'] = entity_id
                return res
        return None

    def get_entities_by_name(self, name: str, fuzzy: bool = False) -> List[Dict]:
        """通过名称获取实体信息"""
        results = []
        with self._graph_lock:
            if fuzzy:
                # 模糊匹配仍然需要遍历，但我们可以限制范围或优化
                for node_id, data in self.graph.nodes(data=True):
                    if data.get('incomplete'):
                        continue
                    node_name = data.get('name', '')
                    if name.lower() in node_name.lower():
                        res = data.copy()
                        res['id'] = node_id
                        results.append(res)
            else:
                # 精确匹配利用索引
                node_ids = self._name_index.get(name, [])
                for nid in node_ids:
                    data = self.graph.nodes[nid]
                    if data.get('incomplete'):
                        continue
                    res = data.copy()
                    res['id'] = nid
                    results.append(res)
        return results

    def trace_signal_topology(self, signal_name: str) -> Dict[str, List[Dict]]:
        """追踪信号的发射者与接收者拓扑关系"""
        emitters = []
        receivers = []
        
        with self._graph_lock:
            # 1. 寻找该信号的定义节点 (利用索引)
            signal_nodes = self._name_type_index.get((signal_name, 'signal'), [])
            
            for snid in signal_nodes:
                # 2. 寻找发射者 (通常是包含该信号的脚本，或者显式 emit_signal 的地方)
                for source, _, data in self.graph.in_edges(snid, data=True):
                    if data.get('rel_type') in ['defines', 'contains', 'emits']:
                        emitters.append(self.get_entity_by_id(source))
                
                # 3. 寻找接收者 (connect 到该信号的地方)
                for _, target, data in self.graph.out_edges(snid, data=True):
                    if data.get('rel_type') in ['listens_to', 'connects_to']:
                        receivers.append(self.get_entity_by_id(target))
                        
        return {
            "emitters": [e for e in emitters if e],
            "receivers": [r for r in receivers if r]
        }

    def get_scene_mountings(self, file_path: Union[str, Path]) -> List[str]:
        """获取脚本挂载的场景列表 (带超时保护)"""
        rel_path = get_rel_path(str(file_path), str(PROJECT_ROOT))
        scenes = []
        
        # 1. 首先尝试从图谱关系中查找
        with self._graph_lock:
            # 查找文件节点 (利用索引优化)
            file_nodes = self._file_path_index.get(rel_path, [])
            file_node = None
            for nid in file_nodes:
                if self.graph.nodes[nid].get('type') == 'file':
                    file_node = nid
                    break
            
            if file_node:
                for source, _, data in self.graph.in_edges(file_node, data=True):
                    if data.get('rel_type') == 'referenced_by':
                        src_data = self.graph.nodes[source]
                        if src_data.get('file_path', '').endswith('.tscn'):
                            scenes.append(os.path.basename(src_data['file_path']))

        # 2. 如果图谱中没有，尝试使用快速搜索 (原生 Python 搜索，更稳定)
        if not scenes:
            try:
                res_path = f"res://{str(rel_path).replace('\\', '/')}"
                # 遍历所有 .tscn 文件进行文本搜索
                for root, dirs, files in os.walk(PROJECT_ROOT):
                    # 排除忽略目录
                    dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
                    for file in files:
                        if file.endswith('.tscn'):
                            tscn_path = Path(root) / file
                            try:
                                with open(tscn_path, 'r', encoding='utf-8', errors='ignore') as f:
                                    if f'path="{res_path}"' in f.read():
                                        scenes.append(file)
                            except:
                                continue
            except Exception:
                pass
                
        return list(set(scenes))
    

knowledge_graph = KnowledgeGraph()
