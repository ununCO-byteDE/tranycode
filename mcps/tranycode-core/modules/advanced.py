import os
import asyncio
import re
import ast
from typing import List, Dict, Any, Optional, Union,Tuple
from collections import defaultdict
from .engine_graph import KnowledgeGraph
from .engine_vector import VectorEngine
from .formatter import MermaidRenderer, PlantUMLRenderer
from .db_layer import RelationshipType
from .utils import get_rel_path, sanitize_id, compact_code, make_entity_id
from .config import DB_PATH, PROJECT_ROOT, COLLECTION_NAME
from .basic import BasicFeatures
from .state import task_manager, ExperimentOrchestrator
from .verifiers import CodeGuard, ImpactAnalyzer, ArchitecturalAuditor, NodePathVerifier, SpatialAuditor
import sqlite3
import networkx as nx
import math
from datetime import datetime, timedelta
import subprocess
from pathlib import Path


class AdvancedFeatures:
    def __init__(self, knowledge_graph: KnowledgeGraph, vector_engine: VectorEngine):
        self.graph = knowledge_graph
        self.vector = vector_engine
        self.recommender = SuspectRecommender(knowledge_graph, knowledge_graph.cache.db_path.parent.parent.parent)

    def recommend_suspects(self, error_function: str, stack_trace: Optional[List[str]] = None):
        """代理调用推荐引擎"""
        return self.recommender.recommend(error_function, stack_trace)


class SuspectRecommender:
    """
    生产级嫌疑人推荐引擎：集成调用关系、历史变更、复杂度、异常模式。
    输出排序后的嫌疑人列表，附带置信度和解释。
    """
    
    def __init__(self, knowledge_graph: KnowledgeGraph, repo_path: Optional[Path] = None):
        self.kg = knowledge_graph
        self.graph = knowledge_graph.graph  # NetworkX DiGraph
        self.repo_path = repo_path
    
    def recommend(self, 
                 error_function: str, 
                 stack_trace: Optional[List[str]] = None,
                 max_depth: int = 2,
                 min_weight: float = 0.5) -> List[Dict]:
        """
        推荐可能的问题源头。
        """
        # 1. 定位错误实体 (从内存图谱中找)
        entities = []
        for node_id, data in self.graph.nodes(data=True):
            if data.get('name') == error_function:
                ent = data.copy()
                ent['id'] = node_id
                entities.append(ent)
        
        if not entities:
            # 尝试模糊匹配
            for node_id, data in self.graph.nodes(data=True):
                if error_function.lower() in data.get('name', '').lower():
                    ent = data.copy()
                    ent['id'] = node_id
                    entities.append(ent)
                    
        if not entities:
            return []
        
        # 如果提供了堆栈，尝试匹配更精确的实体（行号/文件）
        target_entity = self._resolve_entity_from_stack(entities, stack_trace)
        if not target_entity:
            target_entity = entities[0]
        
        error_id = target_entity.get('id')
        if not error_id:
            return []
        
        # 2. 上游调用者分析（CALLS 关系）
        caller_candidates = self._analyze_upstream(error_id, max_depth, min_weight)
        
        # 3. 下游依赖分析（被调用者，有时问题出在被调用函数）
        callee_candidates = self._analyze_downstream(error_id, max_depth, min_weight)
        
        # 4. 结合 Git 历史（高频共变）
        co_change_candidates = self._analyze_co_changes(error_function, error_id)
        
        # 5. 合并、去重、计算综合置信度
        merged = self._merge_candidates(
            caller_candidates + callee_candidates + co_change_candidates
        )
        
        # 6. 按置信度排序
        merged.sort(key=lambda x: x['confidence'], reverse=True)
        return merged[:10]
    
    def _resolve_entity_from_stack(self, entities: List[Dict], stack_trace: Optional[List[str]]) -> Optional[Dict]:
        """根据堆栈信息选择最匹配的实体"""
        if not stack_trace:
            return entities[0] if entities else None
            
        for entity in entities:
            file_path = entity.get('file_path', '')
            line = entity.get('line', 0)
            for frame in stack_trace:
                # 统一路径分隔符进行匹配
                norm_frame = str(frame).replace('\\', '/')
                norm_file = get_rel_path(file_path, str(PROJECT_ROOT))
                if (norm_file in norm_frame or file_path in norm_frame) and (str(line) in frame or f":{line}" in frame):
                    return entity
        return entities[0] if entities else None
    
    def _analyze_upstream(self, entity_id: Any, max_depth: int, min_weight: float) -> List[Dict]:
        """向上游追溯调用者，并计算权重贡献"""
        from collections import deque
        candidates = []
        visited = {entity_id}
        queue = deque([(entity_id, 0, 1.0)])  # (node_id, depth, cumulative_weight)
        
        while queue:
            node, depth, cum_weight = queue.popleft()
            if depth >= max_depth:
                continue
            
            # 使用 NetworkX 的 in_edges 获取调用者 (u -> node)
            for caller_id, _, edge_data in self.graph.in_edges(node, data=True):
                if edge_data.get('rel_type') != RelationshipType.CALLS.value:
                    continue
                    
                if caller_id in visited:
                    continue
                visited.add(caller_id)
                
                weight = edge_data.get('weight', 1.0)
                new_cum = cum_weight * weight
                if new_cum < min_weight:
                    continue
                
                caller_info = self.kg.get_entity_by_id(caller_id)
                if not caller_info:
                    continue
                
                # 获取该调用者的复杂度
                meta = caller_info.get('metadata')
                if not isinstance(meta, dict):
                    meta = {}
                complexity = meta.get('cyclomatic_complexity', 1)
                
                candidates.append({
                    "symbol": caller_info.get('name', 'unknown'),
                    "type": caller_info.get('type', 'unknown'),
                    "file": caller_info.get('file_path', ''),
                    "line": caller_info.get('line', 0),
                    "role": "caller",
                    "depth": depth + 1,
                    "weight": weight,
                    "cumulative_weight": new_cum,
                    "complexity": complexity,
                    "recent_commits": self._get_recent_commit_count(caller_info.get('file_path', ''))
                })
                
                queue.append((caller_id, depth+1, new_cum))
        
        return candidates
    
    def _analyze_downstream(self, entity_id: Any, max_depth: int, min_weight: float) -> List[Dict]:
        """分析被调用的下游函数"""
        from collections import deque
        candidates = []
        visited = {entity_id}
        queue = deque([(entity_id, 0, 1.0)])
        
        while queue:
            node, depth, cum_weight = queue.popleft()
            if depth >= max_depth:
                continue
            
            # 使用 NetworkX 的 out_edges 获取被调用者 (node -> v)
            for _, callee_id, edge_data in self.graph.out_edges(node, data=True):
                if edge_data.get('rel_type') != RelationshipType.CALLS.value:
                    continue
                    
                if callee_id in visited:
                    continue
                visited.add(callee_id)
                
                weight = edge_data.get('weight', 1.0)
                new_cum = cum_weight * weight
                if new_cum < min_weight:
                    continue
                
                callee_info = self.kg.get_entity_by_id(callee_id)
                if not callee_info:
                    continue
                
                candidates.append({
                    "symbol": callee_info.get('name', 'unknown'),
                    "type": callee_info.get('type', 'unknown'),
                    "file": callee_info.get('file_path', ''),
                    "line": callee_info.get('line', 0),
                    "role": "callee",
                    "depth": depth + 1,
                    "weight": weight,
                    "cumulative_weight": new_cum,
                    "complexity": (callee_info.get('metadata') if isinstance(callee_info.get('metadata'), dict) else {}).get('cyclomatic_complexity', 1),
                    "recent_commits": self._get_recent_commit_count(callee_info.get('file_path', ''))
                })
                
                queue.append((callee_id, depth+1, new_cum))
        
        return candidates
    def _analyze_co_changes(self, error_function: str, error_entity_id: Any) -> List[Dict]:
        """通过 Git 历史查找经常与错误函数一起修改的符号"""
        # 1. 强制类型检查：如果不是 int，记录并跳过 Git 关联分析
        try:
            error_entity_id = int(error_entity_id)
        except (ValueError, TypeError):
            # print(f"[DEBUG] Skipping Git co-change analysis due to non-int ID: {error_entity_id}")
            return []
            
        if not self.repo_path:
            return []
        
        candidates = []
        try:
            # 使用 git log --grep 或 --pickaxe 查找同时修改的记录
            # 这里简化为查找最近100个commit中同时出现的函数
            cmd = [
                "git", "-C", str(self.repo_path),
                "log", "-n", "100", "--format=%H", f"-S{error_function}"
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            commits = result.stdout.strip().split('\n')
            
            # 对每个commit，找出同时修改的其他符号
            for commit in commits[:10]:  # 只分析前10个commit
                if not commit:
                    continue
                cmd2 = [
                    "git", "-C", str(self.repo_path),
                    "show", "--name-only", "--format=", commit
                ]
                files = subprocess.run(cmd2, capture_output=True, text=True, timeout=5)
                changed_files = set(files.stdout.strip().split('\n'))
                
                # 从数据库中查找这些文件中定义的函数/类
                with sqlite3.connect(str(DB_PATH)) as conn:
                    conn.row_factory = sqlite3.Row
                    placeholders = ','.join(['?'] * len(changed_files))
                    cursor = conn.execute(f"""
                        SELECT name, type, file_path, line
                        FROM symbol_definitions
                        WHERE file_path IN ({placeholders}) AND name != ?
                    """, list(changed_files) + [error_function])
                    
                    for row in cursor:
                        candidates.append({
                            "symbol": row['name'],
                            "type": row['type'],
                            "file": row['file_path'],
                            "line": row['line'],
                            "role": "co_change",
                            "depth": 0,
                            "weight": 0.8,  # 基础权重
                            "cumulative_weight": 0.8,
                            "complexity": 1,
                            "recent_commits": 1,
                            "commit": commit[:8]
                        })
        except Exception as e:
            # 记录日志，不中断推荐
            print(f"Git history analysis failed: {e}")
        
        return candidates
    
    def _get_recent_commit_count(self, file_path: str, days: int = 30) -> int:
        """获取文件最近修改次数"""
        if not self.repo_path:
            return 0
        try:
            cmd = [
                "git", "-C", str(self.repo_path),
                "log", "--oneline", f"--since={days}.days", "--", file_path
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=2)
            return len(result.stdout.strip().split('\n')) if result.stdout.strip() else 0
        except:
            return 0
    
    def _merge_candidates(self, candidates: List[Dict]) -> List[Dict]:
        """合并不同来源的候选人，去重，计算置信度"""
        from collections import defaultdict
        
        merged = defaultdict(lambda: {
            "symbol": None,
            "type": None,
            "file": None,
            "line": 0,
            "roles": set(),
            "max_weight": 0.0,
            "max_depth": 99,
            "complexity": 0,
            "recent_commits": 0,
            "reasons": []
        })
        
        for cand in candidates:
            key = (cand['file'], cand['symbol'], cand['line'])
            rec = merged[key]
            rec["symbol"] = cand["symbol"]
            rec["type"] = cand["type"]
            rec["file"] = cand["file"]
            rec["line"] = cand["line"]
            rec["roles"].add(cand["role"])
            rec["max_weight"] = max(rec["max_weight"], cand.get("cumulative_weight", cand.get("weight", 1.0)))
            rec["max_depth"] = min(rec["max_depth"], cand.get("depth", 99))
            rec["complexity"] = max(rec["complexity"], cand.get("complexity", 0))
            rec["recent_commits"] += cand.get("recent_commits", 0)
            rec["reasons"].append(cand.get("role", "unknown"))
        
        results = []
        for key, rec in merged.items():
            # 置信度公式：权重 * (1 / (depth+1)) * (1 + 0.1*commits) * (1 + 0.05*complexity) 归一化
            base = rec["max_weight"] / (rec["max_depth"] + 1)
            commit_bonus = 1 + min(0.1 * rec["recent_commits"], 0.5)
            complexity_bonus = 1 + min(0.05 * rec["complexity"], 0.5)
            role_bonus = 1.2 if "co_change" in rec["roles"] else 1.0
            confidence = base * commit_bonus * complexity_bonus * role_bonus
            # 归一化到 0-1（假设最大可能值10）
            confidence = min(confidence / 10.0, 1.0)
            
            results.append({
                "symbol": rec["symbol"],
                "type": rec["type"],
                "file": get_rel_path(rec["file"], str(PROJECT_ROOT)),
                "line": rec["line"],
                "role": ",".join(rec["roles"]),
                "confidence": round(confidence, 2),
                "reason": f"{rec['max_weight']:.1f}权重, {rec['recent_commits']}次最近修改",
                "depth": rec["max_depth"],
                "weight": round(rec["max_weight"], 1),
                "recent_commits": rec["recent_commits"],
                "complexity": rec["complexity"]
            })
        
        return results



import numpy as np
from typing import List, Dict, Any, Optional
from qdrant_client import QdrantClient
from qdrant_client.http import models
import re
from sklearn.feature_extraction.text import TfidfVectorizer
from functools import lru_cache

class HybridSearch:
    """
    混合检索：Qdrant 语义向量 + SQLite/NetworkX 结构信号。
    支持查询重写、多路召回融合、意图重排。
    """
    
    def __init__(self, 
                 knowledge_graph: KnowledgeGraph,
                 vector_engine: VectorEngine,
                 collection_name: str = COLLECTION_NAME,
                 embedding_dim: int = 384,
                 semantic_weight: float = 0.6,
                 structural_weight: float = 0.4,
                 enable_rerank: bool = True):
        self.kg = knowledge_graph
        self.graph = knowledge_graph.graph
        self.vector_engine = vector_engine
        self.collection = collection_name
        self.semantic_weight = semantic_weight
        self.structural_weight = structural_weight
        self.enable_rerank = enable_rerank
        
        # 本地 TF-IDF 向量器（用于快速文本匹配）
        self.tfidf = TfidfVectorizer(max_features=10000, stop_words='english')
        self._tfidf_fitted = False
        
        # 确保 Qdrant collection 存在
        if self.qdrant and hasattr(self.qdrant, 'get_collections'):
            self._ensure_collection(embedding_dim)

    @property
    def qdrant(self):
        """动态获取 Qdrant 客户端，确保与 VectorEngine 同步"""
        return getattr(self.vector_engine, 'qdrant', None)
    
    def _ensure_collection(self, dim: int):
        """检查并创建 Qdrant collection"""
        if not self.qdrant:
            return
        try:
            collections = self.qdrant.get_collections().collections
            if not any(c.name == self.collection for c in collections):
                self.qdrant.recreate_collection(
                    collection_name=self.collection,
                    vectors_config=models.VectorParams(
                        size=dim,
                        distance=models.Distance.COSINE
                    )
                )
        except Exception as e:
            print(f"[WARNING] connection failed or incompatible: {e}")
            self.qdrant = None
    
    def hybrid_search(self, query: str, top_k: int = 10, intent: Optional[str] = None, session_id: Optional[str] = None) -> List[Dict]:
        print(f"[DEBUG] HybridSearch.hybrid_search called for query: '{query}'")
        
        # 0. 检查会话级缓存
        if session_id:
            cache_key = f"hybrid_search:{query}:{intent}:{top_k}"
            cached = self.kg.db.get_session_cache(session_id, cache_key)
            if cached:
                # print(f"[CACHE HIT] Hybrid Search: {query}")
                return cached

        # 1. 意图检测（若未提供）
        if intent is None:
            intent = self._detect_intent(query)
        
        # 2. 语义检索（Qdrant）
        semantic_results = self._semantic_search(query, top_k * 2)
        
        # 3. 结构检索（SQLite + NetworkX）
        structural_results = self._structural_search(query, top_k * 2)
        
        # 4. 结果融合（加权合并）
        merged = self._fuse_results(semantic_results, structural_results)
        
        # 5. 意图重排（根据意图调整顺序）
        if self.enable_rerank:
            merged = self._rerank_by_intent(merged, intent)
        
        final_results = merged[:top_k]
        
        # 6. 存入会话级缓存
        if session_id:
            cache_key = f"hybrid_search:{query}:{intent}:{top_k}"
            self.kg.db.set_session_cache(session_id, cache_key, final_results)
            
        return final_results
    
    def _detect_intent(self, query: str) -> str:
        """基于简单规则检测用户意图"""
        q = query.lower()
        # 调试意图
        if any(k in q for k in ['bug', 'error', 'crash', 'fix', 'debug', 'wrong', 'issue', '错误', '崩溃', '修复', '调试', '问题', '报错', '异常', '不工作', '无效', '卡死', '同步问题', '失败', '为什么', '分析', '查错']):
            return 'debugging'
        # 架构探索意图
        elif any(k in q for k in ['architecture', 'design', 'module', 'component', 'structure', 'overview', 'signal', 'connect', 'scene', 'tscn', 'tres', 'resource', 'node', '架构', '设计', '模块', '组件', '结构', '概览', '类图', '调用链', '依赖关系', '组件图', '关系', '结构图', '拓扑', '整体', '逻辑图', '信号', '连接', '场景', '资源', '节点']):
            return 'architecture_exploration'
        # 代码搜索意图 (明确的搜索关键词)
        elif any(k in q for k in ['find', 'search', 'lookup', 'where', 'get', '定位', '查找', '搜索', '哪里', '在哪里', '获取']):
            return 'code_search'
        # 实现辅助意图
        elif any(k in q for k in ['implement', 'add', 'create', 'write', 'code', 'function', 'how to', 'example', 'sample', '实现', '添加', '创建', '编写', '代码', '函数', '怎么写', '范例', '模版', '怎么用', '示例', 'demo', '例子', '写法', '开发', '增加', '补全']):
            return 'implementation'
        else:
            return 'code_search'
    
    def _semantic_search(self, query: str, limit: int) -> List[Dict]:
        """Qdrant 向量检索 (兼容不同版本的 qdrant-client)"""
        if not self.qdrant:
            return []
            
        try:
            # 1. 查询预处理
            processed_query = self._preprocess_query(query)
            
            # 2. 生成向量
            vector = self._embed(processed_query)
            if not vector:
                return []
            
            # 3. 执行检索 (兼容 search 和 query_points)
            hits = []
            if hasattr(self.qdrant, 'search'):
                hits = self.qdrant.search(
                    collection_name=self.collection,
                    query_vector=vector,
                    limit=limit,
                    with_payload=True
                )
            elif hasattr(self.qdrant, 'query_points'):
                # 兼容新版本 qdrant-client
                res = self.qdrant.query_points(
                    collection_name=self.collection,
                    query=vector,
                    limit=limit,
                    with_payload=True
                )
                hits = res.points
            
            results = []
            for hit in hits:
                if not hit:
                    continue
                payload = hit.payload or {}
                results.append({
                    "id": hit.id,
                    "symbol": payload.get("name"),
                    "type": payload.get("chunk_type") or payload.get("type"),
                    "file": get_rel_path(payload.get("file_path"), str(PROJECT_ROOT)),
                    "line": payload.get("lines") or payload.get("line") or payload.get("line_number"),
                    "docstring": payload.get("text", "")[:200],  # 使用 text 前 200 字作为预览
                    "semantic_score": getattr(hit, 'score', 0.0),
                    "source": "semantic"
                })
            return results
        except Exception as e:
            print(f"[WARNING] Semantic search execution failed: {e}")
            return []

    def _embed(self, text: str) -> Optional[List[float]]:
        """
        生成文本向量。优先使用 VectorEngine 的 encoder。
        """
        # 1. 尝试使用真正的模型
        if hasattr(self.vector_engine, 'encoder') and self.vector_engine.encoder:
            try:
                embedding = self.vector_engine.encoder.encode(text)
                return embedding.tolist()
            except Exception as e:
                print(f"[WARNING] Encoding failed: {e}")
        
        # 2. 回退：模拟向量（仅用于演示或模型未加载时）
        try:
            seed = sum(ord(c) for c in text) % 10000
            np.random.seed(seed)
            return np.random.randn(384).tolist()
        except Exception:
            return None
    
    def _preprocess_query(self, query: str) -> str:
        """改进的查询预处理：支持中英文停用词去除"""
        # 停用词列表
        stop_words = {
            'how', 'to', 'find', 'where', 'is', 'the', 'implementation', 'of', 'show', 'me',
            '查找', '搜索', '展示', '如何', '怎么', '实现', '一个', '新的', '的代码', '代码', '哪里', '在哪里', '获取'
        }
        
        # 1. 简单的分词（针对中文：提取可能的关键字）
        # 如果包含中文，我们不进行简单的 split，而是尝试提取核心词
        if any('\u4e00' <= char <= '\u9fff' for char in query):
            # 提取英文标识符
            identifiers = re.findall(r'[a-zA-Z_][a-zA-Z0-9_]*', query)
            # 移除停用词后的剩余部分
            clean_query = query
            for sw in stop_words:
                clean_query = clean_query.replace(sw, "")
            
            # 合并结果
            result = " ".join(identifiers) + " " + clean_query
            return result.strip() if result.strip() else query
            
        # 2. 纯英文处理
        words = query.lower().split()
        filtered = [w for w in words if w not in stop_words]
        return " ".join(filtered) if filtered else query
    
    def _extract_keywords(self, text: str) -> List[str]:
        """提取核心关键词，用于结构检索回退"""
        # 1. 尝试匹配代码标识符 (snake_case, camelCase, PascalCase)
        identifiers = re.findall(r'[a-zA-Z_][a-zA-Z0-9_]{3,}', text)
        
        # 2. 简单的中文分词模拟（按非中文字符分割）
        # 如果包含中文，尝试按常见游戏术语提取
        game_terms = [
            '棋盘', '玩家', '点击', '卡牌', '战斗', '抽牌', '回合', '技能', '效果',
            '血量', '能量', '卡组', '弃牌堆', '手牌', '抽牌堆', '数值', '配置', 
            '关卡', '怪物', '道具', '装备', '动画', '特效', 'UI', '界面',
            '状态', 'Buff', '伤害', '防御', '洗牌', '结算', '事件', '订阅'
        ]
        terms = [t for t in game_terms if t in text]
        
        return list(set(identifiers + terms))

    def _structural_search(self, query: str, limit: int) -> List[Dict]:
        """
        基于图谱的结构检索
        """
        results = []
        
        # 核心关键词提取
        keywords = self._extract_keywords(query)
        if not keywords:
            keywords = [query]
            
        # 1. 对每个关键词进行名称匹配
        for kw in keywords:
            entities = self.kg.get_entities_by_name(kw)
            for ent in entities:
                eid = ent.get('id')
                if not eid: continue
                if any(r.get('id') == eid for r in results): continue
                results.append({
                    "id": eid,
                    "symbol": ent.get('name', 'unknown'),
                    "type": ent.get('type', 'unknown'),
                    "file": ent.get('file_path', 'unknown'),
                    "line": ent.get('line', 0),
                    "structural_score": 1.0 if kw == query else 0.8,
                    "match_type": "exact_name",
                    "source": "structural"
                })
            
            # 模糊匹配
            with sqlite3.connect(str(DB_PATH)) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.execute(
                    "SELECT symbol_id, name, type, file_path, line FROM symbol_definitions WHERE name LIKE ? LIMIT 20",
                    (f"%{kw}%",)
                )
                for row in cursor:
                    sid = row['symbol_id']
                    if not sid: continue
                    if any(r.get('id') == sid for r in results): continue
                    results.append({
                        "id": sid,
                        "symbol": row['name'],
                        "type": row['type'],
                        "file": row['file_path'],
                        "line": row['line'],
                        "structural_score": 0.7,
                        "match_type": "fuzzy_name",
                        "source": "structural"
                    })
        
        # 2. 调用关系扩展
        expanded = []
        for res in results[:20]:  # 只扩展前20个
            node_id = res.get('id')
            if not node_id or not self.graph.has_node(node_id):
                continue
                
            # 出边（被调用）
            for _, target_id, edge_data in self.graph.out_edges(node_id, data=True):
                if edge_data.get('rel_type') != RelationshipType.CALLS.value:
                    continue
                target_info = self.kg.get_entity_by_id(target_id)
                if target_info and not any(r.get('id') == target_id for r in results + expanded):
                    expanded.append({
                        "id": target_id,
                        "symbol": target_info.get('name', 'unknown'),
                        "type": target_info.get('type', 'unknown'),
                        "file": target_info.get('file_path', 'unknown'),
                        "line": target_info.get('line', 0),
                        "structural_score": edge_data.get('weight', 0.5) * 0.5,
                        "match_type": "callee",
                        "source": "structural"
                    })
            # 入边（调用者）
            for source_id, _, edge_data in self.graph.in_edges(node_id, data=True):
                if edge_data.get('rel_type') != RelationshipType.CALLS.value:
                    continue
                source_info = self.kg.get_entity_by_id(source_id)
                if source_info and not any(r.get('id') == source_id for r in results + expanded):
                    expanded.append({
                        "id": source_id,
                        "symbol": source_info.get('name', 'unknown'),
                        "type": source_info.get('type', 'unknown'),
                        "file": source_info.get('file_path', 'unknown'),
                        "line": source_info.get('line', 0),
                        "structural_score": edge_data.get('weight', 0.5) * 0.5,
                        "match_type": "caller",
                        "source": "structural"
                    })
        
        results.extend(expanded)
        
        # 4. 结构权重加权（PageRank 或 节点度数）
        # 优化：优先使用节点已有的 metadata 分数，避免实时计算 PageRank
        for res in results:
            node_id = res.get('id')
            if not node_id or not self.graph.has_node(node_id):
                continue
            
            node_data = self.graph.nodes[node_id]
            # 尝试获取预计算的 centrality 或使用简单的度数作为权重
            meta = node_data.get('metadata') or {}
            centrality = meta.get('centrality')
            if centrality is None:
                # 实时回退：使用度数作为重要性指标 (in_degree 表示被引用次数)
                centrality = min(self.graph.in_degree(node_id) / 20.0, 1.0)
            
            res['structural_score'] = res.get('structural_score', 0.0) * 0.8 + centrality * 0.2
        
        # 按结构分排序
        results.sort(key=lambda x: x['structural_score'], reverse=True)
        return results[:limit]
    
    def _fuse_results(self, semantic: List[Dict], structural: List[Dict]) -> List[Dict]:
        """
        多路召回融合（加权合并、去重）
        """
        fused = {}
        
        # 处理语义结果
        for item in semantic:
            eid = item.get('id')
            if not eid:
                continue
            fused[eid] = {
                "id": eid,
                "symbol": item.get('symbol', 'unknown'),
                "type": item.get('type', 'unknown'),
                "file": item.get('file', 'unknown'),
                "line": item.get('line', 0),
                "semantic_score": item.get('semantic_score', 0.0),
                "structural_score": 0.0,
                "docstring": item.get('docstring', '')
            }
        
        # 处理结构结果
        for item in structural:
            eid = item.get('id')
            if not eid:
                continue
            if eid in fused:
                fused[eid]['structural_score'] = max(fused[eid]['structural_score'], item.get('structural_score', 0.0))
                # 补充字段
                if not fused[eid].get('docstring'):
                    fused[eid]['docstring'] = item.get('docstring', '')
            else:
                fused[eid] = {
                    "id": eid,
                    "symbol": item.get('symbol', 'unknown'),
                    "type": item.get('type', 'unknown'),
                    "file": item.get('file', 'unknown'),
                    "line": item.get('line', 0),
                    "semantic_score": 0.0,
                    "structural_score": item.get('structural_score', 0.0),
                    "docstring": item.get('docstring', '')
                }
        
        # 计算融合得分
        results = []
        for eid, data in fused.items():
            # 归一化语义分数（假设最高1.0）
            sem = data['semantic_score']
            struc = data['structural_score']
            # 如果某一路缺失，使用默认权重
            if sem == 0:
                score = struc * self.structural_weight
            elif struc == 0:
                score = sem * self.semantic_weight
            else:
                score = sem * self.semantic_weight + struc * self.structural_weight
            data['score'] = round(score, 3)
            data['match_type'] = 'hybrid'
            results.append(data)
        
        # 按融合得分排序
        results.sort(key=lambda x: x['score'], reverse=True)
        return results
    
    def _rerank_by_intent(self, results: List[Dict], intent: str) -> List[Dict]:
        """
        根据查询意图重排结果。
        - debugging: 最近修改过的、复杂度高的优先
        - architecture: 中心性高的（类、模块）优先
        - implementation: 相似度高的、有文档的优先
        """
        if intent == 'debugging':
            # 获取最近修改时间（需要额外数据源）
            # 此处简单：优先选择文件最近修改的（通过 Git）
            for res in results:
                # 暂设随机增量
                res['rerank_score'] = res['score'] + 0.1 * (res.get('recent_commits', 0) % 10) / 10
            results.sort(key=lambda x: x.get('rerank_score', x['score']), reverse=True)
        
        elif intent == 'architecture_exploration':
            # 优先类、模块，并且权重高
            for res in results:
                boost = 0.2 if res['type'] in ('class', 'module', 'interface') else 0
                res['rerank_score'] = res['score'] + boost
            results.sort(key=lambda x: x.get('rerank_score', x['score']), reverse=True)
        
        elif intent == 'implementation':
            # 优先有文档字符串、函数签名完整的
            for res in results:
                boost = 0.15 if res.get('docstring') and len(res['docstring']) > 20 else 0
                res['rerank_score'] = res['score'] + boost
            results.sort(key=lambda x: x.get('rerank_score', x['score']), reverse=True)
        
        return results


from pathlib import Path
import ast
import re
from typing import List, Dict, Optional, Tuple
from .utils import get_rel_path, sanitize_id, compact_code
from .config import PROJECT_ROOT

class ContextSlicer:
    """
    上下文切片器：根据意图返回精准的代码片段（不返回完整文件）。
    支持 Python/GDScript，缓存文件读取，压缩 Token。
    """
    
    def __init__(self, knowledge_graph: KnowledgeGraph, cache_dir: Optional[Path] = None):
        self.kg = knowledge_graph
        self.graph = knowledge_graph.graph
        self.cache_dir = cache_dir
        self._file_cache = {}  # 简单内存缓存
    
    def fetch_intelligent_slice(self, 
                               symbol_name: str,
                               context_type: str = "implementation",
                               context_lines: int = 10,
                               include_docstring: bool = True,
                               file_hint: Optional[str] = None,
                               session_id: Optional[str] = None) -> Dict:
        """
        获取智能代码切片。
        [SESSION CACHE] 如果提供了 session_id，则对同一实体的查询进行短期缓存。
        """
        # 0. 检查会话级缓存
        if session_id:
            cache_key = f"entity:{symbol_name}:{context_type}"
            cached = self.kg.db.get_session_cache(session_id, cache_key)
            if cached:
                # print(f"[CACHE HIT] Entity Slice: {symbol_name}")
                return {**cached, "_cached": True}

        # 1. 定位符号
        entities = self.kg.get_entities_by_name(symbol_name)
        if not entities:
            # 尝试按路径名搜索（处理文件名作为符号的情况）
            entities = []
            for node_id, node in self.graph.nodes(data=True):
                if node.get('incomplete'):
                    continue
                file_path = node.get('file_path')
                if file_path and symbol_name in file_path:
                    ent = node.copy()
                    ent['id'] = node_id
                    entities.append(ent)
            
        if not entities:
            return {"error": f"Symbol {symbol_name} not found"}
        
        # 优先选择匹配度最高或类型最核心的实体
        # 优化：如果提供了 file_hint，优先匹配对应文件中的实体
        entity = entities[0]
        if file_hint:
            # 规范化 hint 路径
            norm_hint = str(file_hint).replace("\\", "/").lower()
            for ent in entities:
                ent_file = str(ent.get('file_path', '')).replace("\\", "/").lower()
                if norm_hint in ent_file or ent_file in norm_hint:
                    entity = ent
                    break
        else:
            for ent in entities:
                if ent.get('type') in ('class', 'function'):
                    entity = ent
                    break

        # 根据场景调整上下文行数
        if context_type == 'debugging':
            context_lines = max(context_lines, 20)
        elif context_type == 'implementation':
            context_lines = max(context_lines, 5)
            
        file_path = Path(entity['file_path'])
        if not file_path.is_absolute():
            file_path = PROJECT_ROOT / entity['file_path']
            
        if not file_path.exists():
            # 尝试回退到 metadata 中的 docstring
            if entity.get('docstring'):
                return {
                    "symbol": entity['name'],
                    "type": entity['type'],
                    "file": entity['file_path'],
                    "line": entity['line'],
                    "slice": f"# 代码不可见。描述: {entity['docstring']}",
                    "signature": entity.get('name', ''),
                    "docstring": entity['docstring'],
                    "tags": ["no-source"],
                    "tokens_saved": 0
                }
            return {"error": f"File not found: {file_path}"}
        
        # 2. 读取文件（带缓存）
        content = self._read_file(file_path)
        lines = content.splitlines()
        
        # 3. 根据符号类型和语言提取精确片段
        if file_path.suffix == '.py':
            slice_info = self._slice_python(entity, lines, context_lines, context_type)
        elif file_path.suffix in ('.gd', '.gdscript'):
            slice_info = self._slice_gdscript(entity, lines, context_lines, context_type)
        else:
            # 回退：取上下文行
            slice_info = self._fallback_slice(entity, lines, context_lines)
        
        # 4. 获取相关关系
        callers = []
        callees = []
        if context_type in ('debugging', 'understanding'):
            # 入边 (caller -> entity)
            eid = entity.get('id')
            if eid and self.graph.has_node(eid):
                for caller_id, _, edge_data in self.graph.in_edges(eid, data=True):
                    if edge_data.get('rel_type') == RelationshipType.CALLS.value:
                        caller = self.kg.get_entity_by_id(caller_id)
                        if caller:
                            callers.append(caller['name'])
                # 出边 (entity -> callee)
                for _, callee_id, edge_data in self.graph.out_edges(eid, data=True):
                    if edge_data.get('rel_type') == RelationshipType.CALLS.value:
                        callee = self.kg.get_entity_by_id(callee_id)
                        if callee:
                            callees.append(callee['name'])
        
        # 5. 构造返回
        result = {
            "symbol": entity['name'],
            "type": entity['type'],
            "file": get_rel_path(str(file_path), str(PROJECT_ROOT)),
            "line": entity['line'],
            "slice": slice_info.get('slice', ''),
            "signature": slice_info.get('signature', ''),
            "docstring": slice_info.get('docstring', '') if include_docstring else '',
            "calls": list(set(callees))[:5],
            "callers": list(set(callers))[:5],
            "tags": self._generate_tags(entity, slice_info),
            "tokens_saved": self._estimate_tokens_saved(len(lines), len(slice_info.get('slice', '').splitlines()))
        }
        
        # 6. 存入会话级缓存
        if session_id and "error" not in result:
            cache_key = f"entity:{symbol_name}:{context_type}"
            self.kg.db.set_session_cache(session_id, cache_key, result)
            
        return result
    
    def _read_file(self, file_path: Path) -> str:
        """带缓存的文件读取"""
        key = str(file_path)
        if key in self._file_cache:
            return self._file_cache[key]
        content = file_path.read_text(encoding='utf-8', errors='ignore')
        self._file_cache[key] = content
        return content
    
    def _slice_python(self, entity: Dict, lines: List[str], context_lines: int, context_type: str) -> Dict:
        """Python 精确切片"""
        # 使用 AST 提取完整函数/类定义
        try:
            content = "\n".join(lines)
            tree = ast.parse(content)
            target_node = None
            
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if node.name == entity['name'] and node.lineno == entity['line']:
                        target_node = node
                        break
            
            if target_node:
                # 提取源码片段
                start = target_node.lineno - 1
                # Python 3.8+ 支持 end_lineno
                end = getattr(target_node, 'end_lineno', start + 10)
                slice_lines = lines[start:end]
                
                # 提取签名和 docstring
                signature = lines[start].strip()
                docstring = ast.get_docstring(target_node) or ""
                
                return {
                    "slice": "\n".join(slice_lines),
                    "signature": signature,
                    "docstring": docstring
                }
        except Exception:
            pass
        
        return self._fallback_slice(entity, lines, context_lines)
    
    def _slice_gdscript(self, entity: Dict, lines: List[str], context_lines: int, context_type: str) -> Dict:
        """GDScript 精确切片（基于缩进和装饰器识别）"""
        line_idx = entity['line'] - 1
        if line_idx < 0 or line_idx >= len(lines):
            return self._fallback_slice(entity, lines, context_lines)

        # 1. 处理函数/类定义
        if entity['type'] in ('function', 'class'):
            # 向上查找装饰器 (@export, @onready 等)
            start = line_idx
            while start > 0:
                prev_line = lines[start-1].strip()
                if prev_line.startswith('@'):
                    start -= 1
                else:
                    break
            
            # 确定基础缩进
            def get_indent(line: str) -> int:
                return len(line) - len(line.lstrip())
            
            base_indent = get_indent(lines[line_idx])
            
            # 向下查找直到缩进变小（忽略空行）
            end = line_idx
            for i in range(line_idx + 1, len(lines)):
                line = lines[i]
                if not line.strip(): # 跳过空行
                    end = i
                    continue
                if get_indent(line) > base_indent:
                    end = i
                else:
                    break
            
            slice_lines = lines[start:end+1]
            return {
                "slice": "\n".join(slice_lines),
                "signature": lines[line_idx].strip(),
                "docstring": "" # GDScript docstring 通常在 func 上方，已被包含在 slice 中
            }
        
        return self._fallback_slice(entity, lines, context_lines)

    def _fallback_slice(self, entity: Dict, lines: List[str], context_lines: int) -> Dict:
        """通用的降级切片方案：提取上下文行"""
        start = max(0, entity['line'] - context_lines - 1)
        end = min(len(lines), entity['line'] + context_lines)
        slice_lines = []
        for i in range(start, end):
            prefix = "→ " if i+1 == entity['line'] else "  "
            slice_lines.append(f"{prefix}{i+1}: {lines[i].rstrip()}")
        
        return {
            "slice": "\n".join(slice_lines),
            "signature": lines[entity['line']-1].strip() if 0 <= entity['line']-1 < len(lines) else "",
            "docstring": ""
        }
    
    def _generate_tags(self, entity: Dict, slice_info: Dict) -> List[str]:
        """基于元数据生成标签"""
        tags = []
        # 类型
        tags.append(entity['type'])
        # 可见性（简单启发）
        if entity['name'].startswith('_'):
            tags.append('private')
        else:
            tags.append('public')
        # 是否包含异常
        if 'raise' in slice_info.get('slice', '') or 'throw' in slice_info.get('slice', ''):
            tags.append('throws')
        # 是否异步
        if 'async ' in slice_info.get('signature', ''):
            tags.append('async')
        # 从metadata获取
        if entity.get('metadata'):
            if entity['metadata'].get('is_test'):
                tags.append('test')
            if entity['metadata'].get('deprecated'):
                tags.append('deprecated')
        return tags[:5]  # 最多5个
    
    def _estimate_tokens_saved(self, total_lines: int, slice_lines: int) -> int:
        """粗略估算节省的Token数（假设每行10 token）"""
        return (total_lines - slice_lines) * 10



class WorkflowOrchestrator:
    """
    工作流编排器：意图识别、多工具协同、结果聚合。
    支持同步/异步执行，可插拔组件。
    """
    
    def __init__(self,
                 code_graph: KnowledgeGraph,
                 retrieval: HybridSearch,
                 slicer: ContextSlicer,
                 visualizer: MermaidRenderer,
                 suspect_recommender: Optional[SuspectRecommender] = None,
                 basic_features: Optional[BasicFeatures] = None,
                 plantuml_visualizer: Optional[PlantUMLRenderer] = None):
        self.kg = code_graph
        self.retrieval = retrieval
        self.slicer = slicer
        self.visualizer = visualizer
        self.plantuml_visualizer = plantuml_visualizer or PlantUMLRenderer()
        self.suspect_recommender = suspect_recommender
        self.intent_classifier = None  # 可接入 ML 模型
        self.basic = basic_features or BasicFeatures(code_graph) # 集成基础检索能力
    
    def process_query(self, query: str, context: Optional[Dict] = None) -> Dict:
        """
        同步处理入口。
        """
        try:
            # 1. 环境准备与热重载
            import importlib
            import sys
            from . import utils, formatter, verifiers, basic
            importlib.reload(utils)
            importlib.reload(formatter)
            importlib.reload(verifiers)
            importlib.reload(basic)
            
            self.visualizer = formatter.MermaidRenderer()
            self.plantuml_visualizer = formatter.PlantUMLRenderer()
            self.basic = basic.BasicFeatures(self.kg)
            
            # 2. 会话管理
            session_id = context.get('session_id') if context else None
            is_new_session = False
            
            # 自动清理过期缓存 (10% 概率触发，避免每次查询都清理)
            import random
            if random.random() < 0.1:
                self.kg.db.clear_expired_sessions()

            # 3. 意图识别
            intent = self._classify_intent(query, context)
            
            # 4. 会话级缓存检查与新会话检测
            if session_id:
                cache_key = f"{intent}:{query}"
                cached_result = self.kg.db.get_session_cache(session_id, cache_key)
                if cached_result:
                    print(f"[CACHE HIT] Returning cached result for session {session_id}")
                    return {**cached_result, "_cached": True, "session_id": session_id}
                
                # 检查是否是该 session 的第一次有效查询 (简单启发：检查 session_cache 是否有任何该 session_id 的记录)
                # 如果没有记录，说明是新会话或已过期
                # 这里我们通过检查 '_session_init' 标记来判断
                if not self.kg.db.get_session_cache(session_id, "_session_init"):
                    is_new_session = True
                    self.kg.db.set_session_cache(session_id, "_session_init", {"started_at": datetime.now().isoformat()})

            # 5. 思索回溯检查 (Thinking Backtrack)
            backtrack_suggestion = ""
            if is_new_session:
                from .state import task_manager
                backtrack_suggestion = task_manager.check_backtrack(query)

            # 6. 任务状态更新
            if context and context.get('task_id'):
                from .state import task_manager
                task_manager.update_step(-1, "running", f"Processing query: {query}")

            # 6. 路由与执行
            try:
                # [PLAN-FIRST] 检查方案审批状态
                from .state import task_manager
                plan_approved = task_manager.state.get("plan_approved", False)
                workflow_mode = task_manager.state.get("workflow_mode", "normal")
                
                if intent == "code_search":
                    result = self.handle_code_search(query, context)
                elif intent == "debugging":
                    result = self.handle_debugging(query, context)
                elif intent == "architecture_exploration":
                    result = self.handle_architecture_exploration(query, context)
                elif intent == "implementation":
                    # 如果意图是实现，且在特定模式下方案未获批准，则在结果中注入警告
                    result = self.handle_implementation(query, context)
                    if workflow_mode in ("plan_first", "full_suite") and not plan_approved:
                        result["_plan_warning"] = f"⚠️ 注意：当前处于 '{workflow_mode}' 模式，且方案尚未获得用户批准。在此模式下，请先提供路线图并调用 manage_experiment(action='approve')。"
                    elif workflow_mode == "full_suite" and plan_approved:
                        result["_testing_reminder"] = "💡 提示：当前处于 'full_suite' 综合模式。在完成代码修改后，请记得调用 run_acceptance_tests() 进行测试验收，否则将无法合并代码。"
                else:
                    result = {"error": f"Unknown intent: {intent}", "query": query}
                
                if isinstance(result, dict):
                    result["session_id"] = session_id
                    if is_new_session:
                        result["_new_session"] = True
                    
                    if backtrack_suggestion:
                        result["_backtrack_suggestion"] = backtrack_suggestion

                    # 7. [SUMMARY TRIGGER] 检查是否需要提示摘要
                    if intent in ("implementation", "debugging") and "error" not in result:
                        if any(k in query.lower() for k in ['finish', 'done', 'complete', 'fixed', '完成', '好了', '修复']):
                            # 语言检测
                            is_chinese = any('\u4e00' <= char <= '\u9fff' for char in query)
                            
                            if is_chinese:
                                result["_summary_recommendation"] = {
                                    "message": "检测到任务可能已完成，建议记录本次变更的结构化摘要。\n\n**快速确认**: 回复 '1'、'是' 或 'S' 自动生成草案。",
                                    "template": {
                                        "summary": "[类型] 简短描述",
                                        "context_data": {
                                            "insight": "该模块在架构中的核心逻辑和地位",
                                            "impact": "关键影响链路 (例如: A -> B -> C)",
                                            "caution": "本次变更引入的潜在风险或副作用",
                                            "next": ["后续待办事项"]
                                        }
                                    }
                                }
                            else:
                                result["_summary_recommendation"] = {
                                    "message": "Task seems completed. It is recommended to record a structured summary of this change.\n\n**Quick Confirm**: Reply with '1', 'YES', or 'Y' to auto-generate a draft.",
                                    "template": {
                                        "summary": "[Type] Short description",
                                        "context_data": {
                                            "insight": "Core logic and position of this module in the architecture",
                                            "impact": "Key impact chain (e.g., A -> B -> C)",
                                            "caution": "Potential risks or side effects introduced",
                                            "next": ["Future todo items"]
                                        }
                                    }
                                }
                
                return result
            except AttributeError as e:
                # 自动修复常见的重命名导致的 AttributeError
                method_map = {
                    "handle_diagnose_code": "handle_debugging",
                    "handle_search_implementation": "handle_implementation",
                    "handle_explore_architecture": "handle_architecture_exploration"
                }
                for old_name, new_name in method_map.items():
                    if old_name in str(e):
                        print(f"[RECOVERY] Mapping {old_name} -> {new_name}")
                        method = getattr(self, new_name)
                        return method(query, context)
                raise e
        except Exception as e:
            # 捕获所有异常，确保 MCP 不崩溃
            import traceback
            error_msg = f"Workflow error: {str(e)}"
            print(f"[ERROR] {error_msg}\n{traceback.format_exc()}")
            return {
                "error": error_msg,
                "query": query,
                "intent": "unknown",
                "traceback": traceback.format_exc() if context and context.get('debug') else None
            }
    
    async def process_query_async(self, query: str, context: Optional[Dict] = None) -> Dict:
        """异步处理（适合 MCP 服务）"""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self.process_query, query, context)
    
    def _classify_intent(self, query: str, context: Optional[Dict]) -> str:
        """意图分类（规则+ML）"""
        # 记录查询以便调试
        # print(f"[DEBUG] Classifying intent for query: {query}")
        
        # 简单规则
        q = query.lower()
        if context and context.get('file_path'):
            # 可能是在编辑器中触发的查询
            pass
        
        # 1. 架构探索意图 (关键词最丰富且特定)
        if any(k in q for k in ['architecture', 'design', 'module', 'component', 'structure', 'overview', 'panorama', 'omniscient', '架构', '设计', '模块', '组件', '结构', '概览', '类图', '调用链', '依赖关系', '组件图', '关系', '结构图', '拓扑', '整体', '逻辑图', '图表', '全景', '透视']):
            return 'architecture_exploration'
        # 2. 调试意图
        elif any(k in q for k in ['bug', 'error', 'crash', 'fix', 'debug', 'wrong', 'issue', '错误', '崩溃', '修复', '调试', '问题', '报错', '异常', '不工作', '无效', '卡死', '同步问题', '失败', '为什么', '分析', '查错', '诊断']):
            return 'debugging'
        # 3. 代码搜索意图 (明确的搜索关键词)
        elif any(k in q for k in ['find', 'search', 'lookup', 'where', 'get', '定位', '查找', '搜索', '哪里', '在哪里', '获取']):
            return 'code_search'
        # 4. 实现辅助意图
        elif any(k in q for k in ['implement', 'add', 'create', 'write', 'code', 'function', '实现', '添加', '创建', '编写', '代码', '函数', '怎么写', '范例', '模版', '怎么用', '示例', 'demo', '例子', '写法', '开发', '增加', '补全']):
            return 'implementation'
        else:
            return 'code_search'
    
    def _with_cache(self, intent: str, query: str, context: Optional[Dict], handler_func, *args, **kwargs):
        """缓存装饰器逻辑"""
        session_id = context.get('session_id') if context else None
        if session_id:
            cache_key = f"{intent}:{query}"
            cached = self.kg.db.get_session_cache(session_id, cache_key)
            if cached:
                print(f"[CACHE HIT] {intent} -> {query}")
                return {**cached, "_cached": True}
        
        result = handler_func(*args, **kwargs)
        
        if session_id and result and "error" not in result:
            self.kg.db.set_session_cache(session_id, f"{intent}:{query}", result)
        return result

    def handle_code_search(self, query: str, context: Optional[Dict]) -> Dict:
        """代码搜索工作流：结合语义检索与结构检索"""
        return self._with_cache("code_search", query, context, self._handle_code_search_impl, query, context)

    def _handle_code_search_impl(self, query: str, context: Optional[Dict]) -> Dict:
        """代码搜索工作流内部实现"""
        error_msg = None
        session_id = context.get('session_id') if context else None
        
        # 1. 结构检索 (精确匹配)
        structural_results = self.basic.structural_search(query)
        
        # 2. 语义/混合检索 (模糊匹配)
        semantic_results = self.retrieval.hybrid_search(query, top_k=5, session_id=session_id)
        
        # 3. 结果去重与合并
        seen_ids = set()
        combined_results = []
        
        for res in structural_results:
            rid = res.get('id')
            if rid: seen_ids.add(rid)
            combined_results.append({**res, "search_type": "structural"})
            
        for res in semantic_results:
            rid = res.get('id')
            if rid not in seen_ids:
                combined_results.append({**res, "search_type": "semantic"})
        
        # 4. 如果查询涉及调用链，执行流追踪
        flow = []
        if any(k in query.lower() for k in ['flow', 'call', 'trace', '调用', '流程']):
            topic = self._extract_topic(query, context)
            if topic:
                flow = self.basic.trace_flow(topic, depth=2)
        
        # 5. 为每个结果获取代码切片
        if not combined_results:
            error_msg = f"未找到与查询 `{query}` 相关的代码结果。"
            
        for res in combined_results[:5]:
            # 优先获取 symbol 或 name，如果没有则使用 ID 或 "未知符号"
            symbol = res.get('symbol') or res.get('name') or res.get('id') or "未知符号"
            res['symbol'] = symbol
            
            # 确保 file 字段存在，优先使用 file 或 file_path
            file = res.get('file') or res.get('file_path') or "未知文件"
            res['file'] = file
            
            slice_info = self.slicer.fetch_intelligent_slice(
                symbol,
                context_type="implementation",
                context_lines=5,
                session_id=session_id
            )
            if not slice_info.get('slice'):
                print(f"[DEBUG] Could not fetch slice for symbol: {symbol}")
            res['slice'] = slice_info.get('slice', '')
            
            # 如果 slice 为空但 res 有 content，保留 content
            if not res['slice'] and res.get('content'):
                res['slice'] = res['content']
        
        return {
            "intent": "code_search",
            "query": query,
            "error_msg": error_msg,
            "results": combined_results or [],
            "flow_trace": flow or [],
            "total": len(combined_results or [])
        }
    
    def handle_debugging(self, query: str, context: Optional[Dict]) -> Dict:
        """调试辅助工作流：包含嫌疑人推荐、代码审计与风格校验"""
        return self._with_cache("debugging", query, context, self._handle_debugging_impl, query, context)

    def handle_diagnose_code(self, query: str, context: Optional[Dict]) -> Dict:
        """[DEPRECATED] 调试辅助工作流的旧名称，保留以兼容旧调用"""
        return self.handle_debugging(query, context)

    def _handle_debugging_impl(self, query: str, context: Optional[Dict]) -> Dict:
        """调试辅助工作流实现"""
        error_msg = None
        session_id = context.get('session_id') if context else None
        
        # 1. 优先使用传入的 file_context
        provided_file = context.get('file_path') if context else None
        
        # 2. 提取可能的错误函数名
        error_function = self._extract_error_function(query, context)
        
        # 3. 获取基础上下文
        error_context = None
        if error_function:
            # 如果有 provided_file，尝试在特定文件中寻找符号
            slice_opts = {"file_hint": provided_file} if provided_file else {}
            error_context = self.slicer.fetch_intelligent_slice(
                error_function,
                context_type="debugging",
                context_lines=10,
                session_id=session_id,
                **slice_opts
            )
        
        # 4. 如果还是没找到上下文，但有 provided_file，直接分析该文件
        if not error_context and provided_file:
            error_context = {
                "file": provided_file,
                "line": 1,
                "slice": "", # 将由后续逻辑读取全文件
                "symbol": provided_file
            }

        # 5. 如果没有明确函数也没有文件，先用混合检索找到相关代码
        if not error_context and not error_function:
            search_results = self.retrieval.hybrid_search(query, top_k=3, session_id=session_id)
            if search_results:
                error_function = search_results[0].get('symbol') or search_results[0].get('name')
                error_context = self.slicer.fetch_intelligent_slice(
                    error_function,
                    context_type="debugging",
                    context_lines=10,
                    session_id=session_id
                )
            else:
                error_msg = f"未能从查询中识别出故障点，且混合检索未发现相关代码。"
        
        # 6. [策略分流] 优先进行语法校验
        syntax_check = {"is_valid": True, "errors": [], "status": "no_context"}
        style_violations = []
        suspects = []
        path_issues = []
        call_chain = []
        
        if error_context and error_context.get('file'):
            # 确保使用绝对路径
            raw_path = error_context['file']
            if os.path.isabs(raw_path):
                file_path = Path(raw_path)
            else:
                file_path = Path(PROJECT_ROOT) / raw_path
                
            if file_path.exists():
                try:
                    content = file_path.read_text(encoding='utf-8')
                    # A. 语法校验
                    syntax_check = CodeGuard.verify_syntax(file_path, content)
                    
                    # B. 风格审计
                    style_violations = CodeGuard.audit_project_style(file_path, content)
                    
                    # C. [策略判断] 只有在语法通过时，才进行深度的嫌疑人分析和路径校验
                    if syntax_check.get("is_valid"):
                        # 推荐嫌疑人 (逻辑错误分析)
                        if self.suspect_recommender and error_function:
                            suspects = self.suspect_recommender.recommend(error_function)
                        
                        # 调用链追踪 (协助理解上下文)
                        if error_function:
                            call_chain = self.basic.trace_flow(error_function, depth=1, direction="both")
                        
                        # 路径校验 (Godot 特有逻辑错误)
                        if file_path.suffix == ".gd":
                            scene_nodes = context.get('scene_nodes', []) if context else []
                            path_issues = NodePathVerifier.verify_paths_with_fixes(content, scene_nodes)
                except Exception as e:
                    error_msg = f"分析文件 `{file_path}` 时发生异常: {str(e)}"
            else:
                error_msg = f"上下文指向的文件不存在: `{file_path}`"
        
        return {
            "intent": "debugging",
            "query": query,
            "error_function": error_function or provided_file,
            "error_msg": error_msg,
            "suspects": (suspects or [])[:5],
            "error_context": error_context or {},
            "style_violations": style_violations or [],
            "syntax_check": syntax_check or {"is_valid": True, "errors": []},
            "path_issues": path_issues or [],
            "call_chain": call_chain or [],
            "suggestions": self._generate_debug_suggestions(
                suspects or [], 
                error_context or {}, 
                style_violations or [], 
                syntax_check or {"is_valid": True, "errors": []}, 
                path_issues or []
            )
        }
    
    def handle_architecture_exploration(self, query: str, context: Optional[Dict]) -> Dict:
        """架构探索工作流：包含图谱展示、深度审计与依赖分析"""
        return self._with_cache("architecture_exploration", query, context, self._handle_architecture_exploration_impl, query, context)

    def handle_explore_architecture(self, query: str, context: Optional[Dict]) -> Dict:
        """[DEPRECATED] 架构探索工作流的旧名称"""
        return self.handle_architecture_exploration(query, context)

    def _handle_architecture_exploration_impl(self, query: str, context: Optional[Dict]) -> Dict:
        """架构探索工作流实现"""
        error_msg = None
        # 1. 识别是否为“全景透视”请求
        is_panorama = any(k in query.lower() for k in ['panorama', 'omniscient', '全景', '透视'])
        
        # 2. 提取主题（模块名、类名等）
        topic = self._extract_topic(query, context)
        if not topic:
            error_msg = f"未能从查询中提取到架构探索的主题（如模块名或类名）。"
        
        # 优化：优先精确搜索，失败则模糊搜索（针对没有 class_name 的 Godot 脚本）
        entities = self.kg.get_entities_by_name(topic) if topic else []
        if not entities and topic:
            # 尝试模糊搜索或去掉扩展名
            clean_topic = str(topic).replace(".gd", "").replace(".py", "")
            entities = self.kg.get_entities_by_name(clean_topic, fuzzy=True)
            if not entities:
                # 尝试通过文件名匹配
                for node_id, node in self.kg.graph.nodes(data=True):
                    file_path = node.get('file_path', '')
                    if clean_topic.lower() in file_path.lower() and node.get('type') == 'class':
                        ent = node.copy()
                        ent['id'] = node_id
                        entities = [ent]
                        break
            
            if entities:
                topic = entities[0].get('name')
            else:
                error_msg = f"未能在知识图谱中找到关于 `{topic}` 的任何实体信息。"
        
        # 3. 如果是全景请求且有明确文件
        if is_panorama:
            if not entities:
                # 如果没有找到指定主题，尝试寻找项目中的核心组件进行演示
                core_candidates = ['EventBus', 'BattleSystem', 'GameRegistry', 'PlayerController']
                for cand in core_candidates:
                    entities = self.kg.get_entities_by_name(cand)
                    if entities:
                        topic = cand
                        break
            
            if entities:
                focus_node = entities[0].get('id')
                node_data = self.kg.graph.nodes[focus_node]
                file_path = node_data.get('file_path')
                if file_path:
                    report = self.basic.get_file_summary(file_path)
                    return {
                        "intent": "architecture_exploration",
                        "subtype": "panorama",
                        "query": query,
                        "topic": topic,
                        "file_path": file_path,
                        "report": report
                    }
        
        # 4. 获取组件摘要 (降级到普通架构探索)
        component_summary = self._get_component_summary(topic) if topic else "未指定探索主题"
        
        # 3. 生成架构图
        mermaid_diagram = ""
        plantuml_diagram = ""
        audits = []
        if topic and entities:
            # 尝试找到相关节点
            focus_node = entities[0].get('id')
            if focus_node and self.kg.graph.has_node(focus_node):
                # 提取 2 阶子图
                subgraph = nx.ego_graph(self.kg.graph, focus_node, radius=2)
                
                # 优化：过滤子图，只保留架构相关的核心节点
                nodes_to_keep = []
                
                # 分类收集节点
                classes_modules = []
                public_functions = []
                exported_vars = []
                
                for n, d in subgraph.nodes(data=True):
                    ntype = d.get('type', '')
                    name = d.get('name', '')
                    
                    if ntype in ('class', 'module', 'component'):
                        classes_modules.append(n)
                    elif ntype == 'function' and not name.startswith('_'):
                        public_functions.append(n)
                    elif ntype == 'variable' and d.get('metadata', {}).get('export'):
                        exported_vars.append(n)
                
                # 核心逻辑：如果函数太多（>15），则只保留被外部调用或调用外部的函数，或者限制数量
                if len(public_functions) > 15:
                    # 启发式：保留度数较高的函数（更有可能是核心接口）
                    core_functions = []
                    for f in public_functions:
                        # 检查是否有非 contains 关系（如 calls, uses 等）
                        has_real_rel = False
                        # f 作为起点
                        for u, v, edata in subgraph.out_edges(f, data=True):
                            if edata.get('rel_type') != 'contains':
                                has_real_rel = True
                                break
                        if not has_real_rel:
                            # f 作为终点
                            for u, v, edata in subgraph.in_edges(f, data=True):
                                if edata.get('rel_type') != 'contains':
                                    has_real_rel = True
                                    break
                        
                        if has_real_rel:
                            core_functions.append(f)
                    
                    # 如果过滤后还是太多，取度数前 15
                    if len(core_functions) > 15:
                        core_functions = sorted(core_functions, key=lambda x: subgraph.degree(x), reverse=True)[:15]
                    # 如果过滤后太少，补充一些度数高的
                    elif len(core_functions) < 5 and len(public_functions) > 5:
                        remaining = [f for f in public_functions if f not in core_functions]
                        core_functions.extend(sorted(remaining, key=lambda x: subgraph.degree(x), reverse=True)[:(10-len(core_functions))])
                    
                    public_functions = core_functions
                
                nodes_to_keep = classes_modules + public_functions + exported_vars

                # 创建过滤后的子图
                filtered_subgraph = subgraph.subgraph(nodes_to_keep).copy()
                
                # 移除孤立的 contains 边（如果没有其他连接，且不是 focus_node 的直接子节点，可以考虑移除，但这里先保留核心架构）

                try:
                    # 1. 生成 Mermaid 图 (基础视图)
                    mermaid_diagram = self.visualizer.from_nx_graph(
                        filtered_subgraph,
                        title=f"{topic} Architecture Overview"
                    )
                    
                    # 2. 如果子图节点数较多 (> 8) 或包含复杂依赖，生成 PlantUML 作为补充
                    if len(filtered_subgraph.nodes()) > 8:
                        plantuml_diagram = self.plantuml_visualizer.from_nx_graph(
                            filtered_subgraph,
                            title=f"{topic} Detailed Logic"
                        )
                except Exception as e:
                    error_msg = f"生成架构图时发生错误: {str(e)}"
                
                # 4. [集成 verifiers] 深度架构审计与节点验证
                file_path_str = entities[0].get('file_path')
                if file_path_str:
                    file_path = Path(file_path_str)
                    if not file_path.is_absolute():
                        file_path = PROJECT_ROOT / file_path
                    
                    if file_path.exists():
                        auditor = ArchitecturalAuditor()
                        # 基础审计
                        audits = auditor.audit_file(file_path)
                        # 解耦方案
                        decoupling = auditor.propose_decoupling_strategy(file_path, PROJECT_ROOT)
                        if decoupling.get('clusters'):
                            audits.append({"severity": "INFO", "message": f"Detected logic clusters: {list(decoupling['clusters'].keys())}"})
                        
                        # 如果是 GDScript，验证节点路径
                        if file_path.suffix == ".gd":
                            try:
                                content = file_path.read_text(encoding='utf-8', errors='ignore')
                                # 这里需要 scene_nodes，暂时模拟为空或从 context 获取
                                scene_nodes = context.get('scene_nodes', []) if context else []
                                path_issues = NodePathVerifier.verify_paths_with_fixes(content, scene_nodes)
                                for issue in path_issues:
                                    audits.append({"severity": "WARN", "message": issue['issue'], "fix": issue['suggested_node']})
                            except Exception as e:
                                print(f"Error auditing GDScript node paths: {e}")
        
        # 5. [集成 verifiers] UI 布局审计 (如果涉及 UI)
        spatial_issues = []
        if any(k in query.lower() for k in ['ui', 'layout', 'overlap', '布局', '重叠']):
            nodes_rects = context.get('ui_nodes_rects', []) if context else []
            if nodes_rects:
                spatial_issues = SpatialAuditor.audit_ui_layout(nodes_rects)
        
        return {
            "intent": "architecture_exploration",
            "query": query,
            "topic": topic,
            "component_summary": component_summary or "未指定探索主题",
            "architecture_diagram": mermaid_diagram or "",
            "plantuml_diagram": plantuml_diagram or "",
            "architectural_audits": audits or [],
            "spatial_issues": spatial_issues or [],
            "key_interfaces": self._identify_key_interfaces(topic) or [],
            "key_signals": self._identify_key_signals(topic) or [],
            "logic_clusters": self._analyze_logic_clusters(topic) or {},
            "dependencies": self._analyze_dependencies(topic) or {}
        }

    def _get_component_summary(self, topic: str) -> str:
        """根据主题生成组件摘要"""
        from .engine_godot import GodotProjectParser
        entities = self.kg.get_entities_by_name(topic)
        if not entities and topic:
            clean_topic = str(topic).replace(".gd", "").replace(".py", "")
            entities = self.kg.get_entities_by_name(clean_topic, fuzzy=True)
            if not entities:
                # 尝试通过文件名匹配
                for node_id, node in self.kg.graph.nodes(data=True):
                    file_path = node.get('file_path', '')
                    if clean_topic.lower() in file_path.lower() and node.get('type') == 'class':
                        ent = node.copy()
                        ent['id'] = node_id
                        entities = [ent]
                        break
            
        if not entities:
            return f"未找到关于 {topic} 的详细信息。"
        
        entity = entities[0]
        file_path = entity.get('file_path', '')
        summary = [f"组件名称: {entity.get('name')}", f"类型: {entity.get('type')}"]
        
        # 检查是否为 Autoload
        godot_data = GodotProjectParser.get_config_data(PROJECT_ROOT)
        is_autoload = False
        autoload_name = ""
        # 规范化文件路径进行比较
        norm_file_path = str(file_path).replace("\\", "/").lower()
        for name, path in godot_data.get("autoloads", {}).items():
            # 移除 res:// 前缀进行比较
            clean_path = str(path).replace("res://", "").lower()
            if norm_file_path and (clean_path in norm_file_path or norm_file_path in clean_path):
                is_autoload = True
                autoload_name = name
                break
        
        if is_autoload:
            summary.append(f"Autoload (全局单例): 是 (名称: {autoload_name})")
        
        if entity.get('docstring'):
            summary.append(f"描述: {entity['docstring'].splitlines()[0]}")
            
        # 统计关联度
        node_id = entity.get('id')
        if node_id and self.kg.graph.has_node(node_id):
            out_degree = self.kg.graph.out_degree(node_id)
            in_degree = self.kg.graph.in_degree(node_id)
            
            # 如果是 Autoload，计算全局引用（可能被直接通过名称调用）
            # 注意：这里的 in_degree 仅包含显式的图连接
            summary.append(f"关联度: 导出依赖 {out_degree}, 被显式引用 {in_degree} 次")
            if is_autoload:
                summary.append(f"> 提示: 该组件作为 Autoload，可能在全项目范围内被直接使用。")
            
        return "\n".join(summary)
    
    def handle_implementation(self, query: str, context: Optional[Dict]) -> Dict:
        """实现辅助工作流：包含范例搜索、依赖分析与影子编写"""
        return self._with_cache("implementation", query, context, self._handle_implementation_impl, query, context)

    def handle_search_implementation(self, query: str, context: Optional[Dict]) -> Dict:
        """[DEPRECATED] 实现辅助工作流的旧名称"""
        return self._handle_implementation_impl(query, context)

    def _handle_implementation_impl(self, query: str, context: Optional[Dict]) -> Dict:
        """实现辅助工作流实现"""
        error_msg = None
        session_id = context.get('session_id') if context else None
        
        # 0. 优先使用传入的 file_context
        provided_file = context.get('file_path') if context else None
        
        # 1. 尝试直接定位查询中的核心符号
        topic = self._extract_topic(query, context)
        precise_entity = None
        if topic:
            entities = self.kg.get_entities_by_name(topic)
            if entities:
                # 优化：如果有 file_hint，优先匹配
                precise_entity = entities[0]
                if provided_file:
                    norm_hint = str(provided_file).replace("\\", "/").lower()
                    for ent in entities:
                        ent_file = str(ent.get('file_path', '')).replace("\\", "/").lower()
                        if norm_hint in ent_file or ent_file in norm_hint:
                            precise_entity = ent
                            break
        
        # 2. 搜索类似实现
        similar = self.retrieval.hybrid_search(query, top_k=5, session_id=session_id)
        
        # 如果有精确匹配的实体且不在搜索结果中，将其加入
        if precise_entity:
            is_present = False
            for r in (similar or []):
                if r.get('id') == precise_entity.get('id') or r.get('symbol') == precise_entity.get('name'):
                    is_present = True
                    break
            
            if not is_present:
                new_res = {
                    "id": precise_entity.get('id'),
                    "symbol": precise_entity.get('name'),
                    "type": precise_entity.get('type'),
                    "file": precise_entity.get('file_path'),
                    "line": precise_entity.get('line'),
                    "score": 1.0,
                    "match_type": "precise_topic"
                }
                if similar:
                    similar.insert(0, new_res)
                else:
                    similar = [new_res]

        if not similar:
            error_msg = f"未能在项目中找到与 `{query}` 相似的实现范例。"
        
        # 3. 提取最佳示例
        prime_examples = []
        for res in (similar or [])[:3]:
            symbol = res.get('symbol') or res.get('name')
            # 优化：传递 file_hint
            slice_info = self.slicer.fetch_intelligent_slice(
                symbol,
                context_type="implementation",
                context_lines=15,
                file_hint=provided_file,
                session_id=session_id
            )
            if not slice_info.get('slice'):
                print(f"[DEBUG] Could not fetch implementation slice for: {symbol}")
            prime_examples.append({
                "symbol": symbol,
                "file_path": slice_info.get('file', res.get('file', '')),
                "line": slice_info.get('line', res.get('line', 1)),
                "slice": slice_info.get('slice', ''),
                "signature": slice_info.get('signature', ''),
                "docstring": slice_info.get('docstring', '')
            })
        
        # 3. [集成 state] 创建沙盒实验分支 (如果 context 允许)
        sandbox_msg = ""
        if context and context.get('use_sandbox'):
            sandbox_msg = ExperimentOrchestrator.perform_action(PROJECT_ROOT, "start", {"solution_name": context.get('task_name', 'impl_experiment')})
        
        # 4. [集成 verifiers] 模式建议与架构影响分析
        patterns = self._suggest_design_patterns(query)
        impact_preview = "No changes to analyze yet."
        if context and context.get('proposed_code') and context.get('file_path'):
            file_path = Path(context['file_path'])
            if file_path.exists():
                try:
                    old_content = file_path.read_text(encoding='utf-8')
                    impact_preview = ImpactAnalyzer.analyze_change(file_path, old_content, context['proposed_code'])
                except Exception as e:
                    error_msg = f"影响分析时发生异常: {str(e)}"

        return {
            "intent": "implementation",
            "query": query,
            "error_msg": error_msg,
            "prime_examples": prime_examples or [],
            "sandbox_status": sandbox_msg or "",
            "impact_preview": impact_preview or "No changes to analyze yet.",
            "related_symbols": [r['symbol'] for r in (similar or [])],
            "suggested_patterns": patterns or []
        }
    
    def _suggest_design_patterns(self, query: str) -> List[str]:
        """基于查询意图推荐设计模式"""
        patterns = []
        q = query.lower()
        if any(k in q for k in ['event', 'subscribe', 'listen', '事件']):
            patterns.append("Observer Pattern (观察者模式): 用于解耦事件发布者和订阅者")
        if any(k in q for k in ['create', 'factory', 'new', '创建']):
            patterns.append("Factory Pattern (工厂模式): 封装对象的创建过程")
        if any(k in q for k in ['state', 'status', '状态']):
            patterns.append("State Pattern (状态模式): 处理对象在不同状态下的行为变化")
        
        if not patterns:
            patterns.append("Composition over Inheritance (组合优于继承): 提高代码灵活性")
            
        return patterns
    
    def _extract_error_function(self, query: str, context: Optional[Dict] = None) -> Optional[str]:
        """从自然语言或上下文中提取可能的函数名"""
        # 1. 尝试从查询中提取
        patterns = [
            r'\b([a-zA-Z_][a-zA-Z0-9_]*)\s*(?:\(|is|was|threw|failed|崩溃|报错|错误)',
            r'([a-z0-9]+(?:_[a-z0-9]+)+)',  # snake_case
            r'([A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+)', # PascalCase
            r'(?:函数|方法)\s*([a-zA-Z_][a-zA-Z0-9_]*)' # 显式指定
        ]
        for p in patterns:
            match = re.search(p, query)
            if match:
                return match.group(1)
        
        # 2. 尝试从上下文中提取（例如当前编辑的文件名）
        if context and context.get('file_path'):
            path = Path(context['file_path'])
            return path.stem
            
        return None
    
    def _extract_topic(self, query: str, context: Optional[Dict] = None) -> Optional[str]:
        """从查询或上下文中提取架构主题"""
        # 1. 尝试从查询中提取
        patterns = [
            r'(?:module|component|class|system|模块|组件|类|系统)\s+([a-zA-Z_][a-zA-Z0-9_]*)',
            r'([a-zA-Z_][a-zA-Z0-9_]*)\s+(?:module|component|class|system|模块|组件|类|系统)',
            r'\b([A-Z][a-zA-Z0-9_]*)\b',  # 大写开头的可能是类名
            r'([a-zA-Z0-9_/]+\.(?:gd|py|tres|tscn))', # 文件名或路径
            r'(?:整个|所有|整体|全面)\s*(系统|架构|项目|代码库)' # 宽泛主题
        ]
        for pat in patterns:
            match = re.search(pat, query)
            if match:
                res = match.group(1) or match.group(0)
                # 移除 res:// 前缀
                res = res.replace("res://", "")
                if res in ['系统', '架构', '项目', '代码库']:
                    return "System" # 统一映射为系统级别
                return res
        
        # 3. 针对中文查询的特殊处理：提取第一个可能是标识符的词
        cn_keywords = re.findall(r'([a-zA-Z_][a-zA-Z0-9_]*)', query)
        if cn_keywords:
            # 过滤掉常见的无意义词（如 '展示', '架构图' 等，如果它们被误识别为标识符）
            meaningless = {'show', 'display', 'view', 'architecture', 'diagram', 'system', 'class'}
            for kw in cn_keywords:
                if kw.lower() not in meaningless and len(kw) > 2:
                    return kw
            return cn_keywords[0]

        # 2. 尝试从上下文中提取
        if context and context.get('file_path'):
            path = Path(context['file_path'])
            return path.stem
            
        return None
    
    def _generate_debug_suggestions(self, suspects: List[Dict], error_context: Optional[Dict], 
                                   style_violations: List[str] = None, 
                                   syntax_check: Dict = None, 
                                   path_issues: List[Dict] = None) -> List[str]:
        """生成调试建议"""
        suggestions = []
        
        # 1. 语法错误优先级最高
        if syntax_check and not syntax_check.get("is_valid"):
            for err in syntax_check.get("errors", []):
                suggestions.append(f"❌ 修复语法错误: {err}")
            suggestions.append("💡 提示: 语法错误会阻塞逻辑执行，请先修复上述红字部分。")
            return suggestions # 直接返回，不进行后续分析
            
        # 2. 路径/逻辑错误
        if path_issues:
            for issue in path_issues:
                suggestions.append(f"⚠️ 节点路径错误: {issue['issue']} (建议修复为: `{issue['suggested_node']}`)")
        
        if suspects:
            top = suspects[0]
            suggestions.append(f"🔍 检查逻辑嫌疑点: {top['symbol']} 的调用参数，该处最近修改过 {top.get('recent_commits', 0)} 次")
        
        if error_context:
            suggestions.append(f"📍 检查上下文: {error_context.get('file')} 第 {error_context.get('line')} 行附近的逻辑")
            
        if style_violations:
            suggestions.append(f"📝 规范建议: 该文件存在 {len(style_violations)} 处代码规范问题，可能会影响可读性")
            
        if not suggestions:
            suggestions.append("✅ 未发现明显错误，建议添加日志输出以追踪数据流")
            
        return suggestions
    
    def _identify_key_interfaces(self, topic: Optional[str]) -> List[Dict[str, str]]:
        """识别关键接口（寻找公共方法）"""
        if not topic: return []
        entities = self.kg.get_entities_by_name(topic)
        if not entities: return []
        
        node_id = entities[0].get('id')
        interfaces = []
        if node_id and self.kg.graph.has_node(node_id):
            # 寻找该类的导出函数或公共函数
            for _, target_id, edge_data in self.kg.graph.out_edges(node_id, data=True):
                if edge_data.get('rel_type') == RelationshipType.CONTAINS.value:
                    target = self.kg.get_entity_by_id(target_id)
                    if target and target.get('type') == 'function' and not target.get('name', '').startswith('_'):
                        interfaces.append({
                            "name": target['name'],
                            "type": target.get('type', 'function')
                        })
        return interfaces[:10]

    def _identify_key_signals(self, topic: Optional[str]) -> List[Dict[str, str]]:
        """识别组件定义的信号"""
        if not topic: return []
        entities = self.kg.get_entities_by_name(topic)
        if not entities: return []
        
        node_id = entities[0].get('id')
        signals = []
        if node_id and self.kg.graph.has_node(node_id):
            for _, target_id, edge_data in self.kg.graph.out_edges(node_id, data=True):
                if edge_data.get('rel_type') == RelationshipType.CONTAINS.value:
                    target = self.kg.get_entity_by_id(target_id)
                    if target and target.get('type') == 'signal':
                        signals.append({
                            "name": target['name'],
                            "type": "signal"
                        })
        return signals[:10]

    def _analyze_logic_clusters(self, topic: Optional[str]) -> Dict[str, List[str]]:
        """[LOGIC] 自动化逻辑簇分类"""
        if not topic: return {}
        entities = self.kg.get_entities_by_name(topic)
        if not entities: return {}
        
        node_id = entities[0].get('id')
        if not (node_id and self.kg.graph.has_node(node_id)):
            return {}

        clusters = {
            "初始化与生命周期": [],
            "战斗逻辑": [],
            "移动与位置": [],
            "数据与状态": [],
            "信号处理": [],
            "UI与交互": [],
            "其他": []
        }
        
        # 关键词映射
        mappings = {
            "初始化与生命周期": ["init", "ready", "initialize", "setup", "reset"],
            "战斗逻辑": ["attack", "damage", "combat", "hit", "kill", "hurt", "die", "effect"],
            "移动与位置": ["move", "pos", "grid", "place", "coordinate", "range", "area"],
            "数据与状态": ["get_", "set_", "is_", "has_", "check_", "update_", "state", "find", "calc"],
            "信号处理": ["_on_", "callback", "handle_"],
            "UI与交互": ["ui", "click", "press", "button", "menu", "show", "hide", "display"]
        }

        # 获取类中的所有函数
        for _, target_id, edge_data in self.kg.graph.out_edges(node_id, data=True):
            if edge_data.get('rel_type') == RelationshipType.CONTAINS.value:
                target = self.kg.get_entity_by_id(target_id)
                if target and target.get('type') == 'function':
                    name = target['name'].lower()
                    assigned = False
                    for category, keywords in mappings.items():
                        if any(kw in name for kw in keywords):
                            clusters[category].append(target['name'])
                            assigned = True
                            break
                    if not assigned:
                        clusters["其他"].append(target['name'])
        
        # 移除空的分类并限制每个分类的数量
        return {k: v[:8] for k, v in clusters.items() if v}

    def _analyze_dependencies(self, topic: Optional[str]) -> Dict[str, List[str]]:
        """分析模块依赖关系"""
        if not topic: return {"upstream": [], "downstream": []}
        entities = self.kg.get_entities_by_name(topic)
        if not entities: return {"upstream": [], "downstream": []}
        
        node_id = entities[0].get('id')
        upstream = []
        downstream = []
        
        if node_id and self.kg.graph.has_node(node_id):
            # 依赖我的 (upstream)
            for source_id, _, edge_data in self.kg.graph.in_edges(node_id, data=True):
                if edge_data.get('rel_type') in (RelationshipType.CALLS.value, RelationshipType.IMPORTS.value):
                    source = self.kg.get_entity_by_id(source_id)
                    if source: upstream.append(source['name'])
            
            # 我依赖的 (downstream)
            for _, target_id, edge_data in self.kg.graph.out_edges(node_id, data=True):
                if edge_data.get('rel_type') in (RelationshipType.CALLS.value, RelationshipType.IMPORTS.value):
                    target = self.kg.get_entity_by_id(target_id)
                    if target: downstream.append(target['name'])
                    
        return {
            "upstream": list(set(upstream))[:10],
            "downstream": list(set(downstream))[:10]
        }
