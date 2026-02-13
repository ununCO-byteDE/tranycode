import sqlite3
import hashlib
import json
import threading
import sys
import time
from pathlib import Path
from typing import Set, Dict, Any, List, Union, Optional
from dataclasses import dataclass, asdict
from enum import Enum

class RelationshipType(Enum):
    CALLS = "calls"
    IMPORTS = "imports"
    CONTAINS = "contains"
    REFERS = "refers"
    INHERITS = "inherits"
    ACCESSES = "accesses"

def calculate_priority(file_path: Union[str, Path], is_focused: bool = False, size: int = 0, ref_count: int = 0, last_modified: float = 0.0) -> int:
    """计算深度解析优先级"""
    import time
    score = 0
    # 确保是字符串
    file_path_str = str(file_path).replace("\\", "/")
    # 1. 窗口聚焦 (权重最高)
    if is_focused: score += 100
    # 2. 核心目录 (如 modules, core, scripts)
    core_dirs = ["modules", "core", "scripts", "scenes"]
    if any(d in file_path_str for d in core_dirs): score += 30
    # 3. 引用计数
    score += min(ref_count * 10, 200)
    # 4. 文件大小 (大文件通常包含更多逻辑)
    score += min(size // 1024, 50)
    # 5. 时间新鲜度 (最近修改的优先)
    days_since_mod = (time.time() - last_modified) / 86400
    score += max(0, int(30 - days_since_mod))
    return score

@dataclass
class SymbolDefinition:
    symbol_id: str 
    name: str
    type: str
    file_path: str
    line: int
    scope: str = "global"
    signature: str = ""
    docstring: str = ""
    metadata: Dict[str, Any] = None

@dataclass
class FileAnalysis:
    file_hash: str
    symbols: List[SymbolDefinition]
    references: List[Dict[str, Any]]
    dependencies: List[str]
    parse_time: float
    last_modified: float

@dataclass
class Entity:
    id: str                  # 统一使用字符串ID (格式: file:type:name)
    name: str
    type: str
    file_path: str
    line_num: int
    metadata: str = None

@dataclass
class Relationship:
    source_id: str           # 统一使用字符串ID
    target_id: str           # 统一使用字符串ID
    rel_type: RelationshipType
    file_path: str           # 所在文件
    line: int                # 行号
    weight: float = 1.0
    metadata: Dict = None    # 额外信息 
       
@dataclass
class GitHistory:
    commit_hash: str
    entity_id: int
    change_type: str
    timestamp: str = None

@dataclass
class QuickResult:
    file_hash: str
    symbols: str  # JSON 存储
    basic_relations: str  # JSON 存储

@dataclass
class DeepResult:
    file_hash: str
    full_relations: str  # JSON 存储
    call_graph: str  # JSON 存储
    inheritance_hierarchy: str  # JSON 存储

@dataclass
class FileStatus:
    file_hash: str
    quick_done: bool = False
    deep_done: bool = False
    deep_priority: int = 0
    last_updated: float = 0.0

class GraphCache:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._init_db()
        self._write_lock = threading.RLock()
        # 启动时执行一次清理，确保过期数据和冗余数据被移除
        self.clear_expired_sessions()
        
    def _init_db(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with sqlite3.connect(str(self.db_path), timeout=60) as conn:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                conn.execute("PRAGMA foreign_keys=ON;")
                
                cursor = conn.cursor()
                
                # 1. 基础分析结果表
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS file_analysis (
                        file_path TEXT PRIMARY KEY,
                        file_hash TEXT NOT NULL,
                        symbols_json TEXT NOT NULL,
                        references_json TEXT NOT NULL,
                        dependencies_json TEXT NOT NULL,
                        line_count INTEGER DEFAULT 0,
                        parse_time REAL NOT NULL,
                        last_modified REAL NOT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                
                # 2. 符号定义表
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS symbol_definitions (
                        symbol_id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        type TEXT NOT NULL,
                        file_path TEXT NOT NULL,
                        line INTEGER NOT NULL,
                        scope TEXT,
                        signature TEXT,
                        docstring TEXT,
                        metadata_json TEXT,
                        FOREIGN KEY (file_path) REFERENCES file_analysis(file_path) ON DELETE CASCADE
                    )
                """)
                
                # 3. 符号引用表
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS symbol_references (
                        reference_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        symbol_name TEXT NOT NULL,
                        file_path TEXT NOT NULL,
                        line INTEGER NOT NULL,
                        context TEXT,
                        caller TEXT,
                        FOREIGN KEY (file_path) REFERENCES file_analysis(file_path) ON DELETE CASCADE
                    )
                """)
                
                # 4. Git 历史表
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS git_history (
                        commit_hash TEXT PRIMARY KEY,
                        author TEXT,
                        date TIMESTAMP,
                        message TEXT,
                        files_changed TEXT
                    )
                """)
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_git_history_commit ON git_history(commit_hash)")
                
                # 5. 快速结果表 (三阶段解析专用)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS quick_results (
                        file_hash TEXT PRIMARY KEY,
                        file_path TEXT NOT NULL,
                        symbols TEXT NOT NULL,
                        basic_relations TEXT NOT NULL,
                        dependencies TEXT NOT NULL,
                        line_count INTEGER DEFAULT 0,
                        parse_time_ms INTEGER,
                        file_size INTEGER,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                
                # 6. 深度结果表 (三阶段解析专用)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS deep_results (
                        file_hash TEXT PRIMARY KEY,
                        full_relations TEXT,
                        call_graph TEXT,
                        inheritance_hierarchy TEXT,
                        analysis_time_ms INTEGER,
                        priority INTEGER,
                        analyzed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        FOREIGN KEY (file_hash) REFERENCES quick_results(file_hash) ON DELETE CASCADE
                    )
                """)
                
                # 7. 任务状态表
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS file_status (
                        file_hash TEXT PRIMARY KEY,
                        quick_done INTEGER DEFAULT 0,
                        deep_done INTEGER DEFAULT 0,
                        deep_priority INTEGER DEFAULT 0,
                        last_updated REAL DEFAULT 0.0
                    )
                """)
                
                # 8. 项目摘要表 (MEMORY)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS project_summaries (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        summary TEXT NOT NULL,
                        objective TEXT,
                        context_json TEXT,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                
                # 9. 会话级缓存表 (SESSION CACHE)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS session_cache (
                        session_id TEXT NOT NULL,
                        cache_key TEXT NOT NULL,
                        result_json TEXT NOT NULL,
                        expires_at REAL NOT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (session_id, cache_key)
                    )
                """)
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_session_cache_expiry ON session_cache(expires_at)")
                
                # 10. 分页缓存表 (持久化存储，解决重载失效)
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS pagination_cache (
                        result_id TEXT PRIMARY KEY,
                        header TEXT,
                        lines_json TEXT NOT NULL,
                        timestamp REAL NOT NULL
                    )
                """)
                cursor.execute("CREATE INDEX IF NOT EXISTS idx_pagination_timestamp ON pagination_cache(timestamp)")
                
                # --- 迁移逻辑：确保 line_count 字段存在 ---
                # 检查 quick_results 表
                cursor.execute("PRAGMA table_info(quick_results)")
                columns = [info[1] for info in cursor.fetchall()]
                if 'line_count' not in columns:
                    print("[INFO] Adding 'line_count' column to quick_results table...")
                    cursor.execute("ALTER TABLE quick_results ADD COLUMN line_count INTEGER DEFAULT 0")
                
                # 检查 file_analysis 表
                cursor.execute("PRAGMA table_info(file_analysis)")
                columns = [info[1] for info in cursor.fetchall()]
                if 'line_count' not in columns:
                    print("[INFO] Adding 'line_count' column to file_analysis table...")
                    cursor.execute("ALTER TABLE file_analysis ADD COLUMN line_count INTEGER DEFAULT 0")
                
                conn.commit()
        except sqlite3.Error as e:
            print(f"[ERROR] Database initialization error: {e}", file=sys.stderr)
    
    def get_file_hash(self, file_path: Path) -> str:
        if not file_path.exists(): return ""
        hasher = hashlib.sha256()
        try:
            with open(file_path, 'rb') as f:
                while chunk := f.read(8192):
                    hasher.update(chunk)
            return hasher.hexdigest()
        except Exception:
            return ""
    
    def is_file_changed(self, file_path: str, current_hash: str) -> bool:
        if not current_hash: return True
        try:
            with sqlite3.connect(str(self.db_path), timeout=10) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT file_hash FROM file_analysis WHERE file_path = ?", (file_path,))
                result = cursor.fetchone()
                return result is None or result[0] != current_hash
        except sqlite3.Error:
            return True

    def get_deleted_paths(self, current_files_list: List[str]) -> List[str]:
        """获取数据库中存在但磁盘上已不存在的文件路径"""
        current_files = set(current_files_list)
        try:
            with sqlite3.connect(str(self.db_path), timeout=10) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT file_path FROM quick_results")
                db_files = {row[0] for row in cursor.fetchall()}
                return list(db_files - current_files)
        except sqlite3.Error:
            return []

    def remove_deleted_files(self, current_files_list: List[str]) -> int:
        """从数据库中移除磁盘上已不存在的文件（涵盖所有相关表）"""
        deleted_count = 0
        current_files = set(current_files_list)
        
        with self._write_lock:
            try:
                with sqlite3.connect(str(self.db_path), timeout=30) as conn:
                    cursor = conn.cursor()
                    
                    # 1. 查找不再存在的路径
                    # 兼容旧的 file_analysis 和新的 quick_results
                    cursor.execute("SELECT file_path FROM file_analysis")
                    old_db_files = {row[0] for row in cursor.fetchall()}
                    
                    cursor.execute("SELECT file_path, file_hash FROM quick_results")
                    new_db_data = {row[0]: row[1] for row in cursor.fetchall()}
                    
                    # 需要删除的旧路径
                    old_to_delete = old_db_files - current_files
                    # 需要删除的新路径
                    new_to_delete_paths = set(new_db_data.keys()) - current_files
                    new_to_delete_hashes = [new_db_data[p] for p in new_to_delete_paths]
                    
                    # 2. 执行删除
                    if old_to_delete:
                        placeholders = ','.join(['?'] * len(old_to_delete))
                        cursor.execute(f"DELETE FROM file_analysis WHERE file_path IN ({placeholders})", list(old_to_delete))
                    
                    if new_to_delete_hashes:
                        placeholders = ','.join(['?'] * len(new_to_delete_hashes))
                        cursor.execute(f"DELETE FROM quick_results WHERE file_hash IN ({placeholders})", new_to_delete_hashes)
                        cursor.execute(f"DELETE FROM file_status WHERE file_hash IN ({placeholders})", new_to_delete_hashes)
                    
                    conn.commit()
                    deleted_count = len(old_to_delete | new_to_delete_paths)
            except sqlite3.Error as e:
                print(f"[WARNING] Failed to remove deleted files: {e}", file=sys.stderr)
        return deleted_count
    
    def save_analysis(self, file_path: str, analysis: FileAnalysis, line_count: int = 0):
        with self._write_lock:
            try:
                with sqlite3.connect(str(self.db_path), timeout=30) as conn:
                    cursor = conn.cursor()
                    cursor.execute("DELETE FROM file_analysis WHERE file_path = ?", (file_path,))
                    
                    cursor.execute("""
                        INSERT INTO file_analysis 
                        (file_path, file_hash, symbols_json, references_json, dependencies_json, line_count, parse_time, last_modified)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        file_path, analysis.file_hash, 
                        json.dumps([asdict(s) for s in analysis.symbols], ensure_ascii=False),
                        json.dumps(analysis.references, ensure_ascii=False), 
                        json.dumps(analysis.dependencies, ensure_ascii=False),
                        line_count, analysis.parse_time, analysis.last_modified
                    ))
                    
                    if analysis.symbols:
                        symbol_data = [
                            (f"{file_path}:{s.line}:{s.type}:{s.name}", s.name, s.type, file_path, s.line, 
                             s.scope, s.signature, s.docstring, json.dumps(s.metadata or {}))
                            for s in analysis.symbols
                        ]
                        cursor.executemany("INSERT OR REPLACE INTO symbol_definitions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", symbol_data)
                    
                    if analysis.references:
                        ref_data = [
                            (r.get('name', ''), file_path, r.get('line', 0), r.get('context', ''))
                            for r in analysis.references
                        ]
                        cursor.executemany("INSERT INTO symbol_references (symbol_name, file_path, line, context) VALUES (?, ?, ?, ?)", ref_data)
                    
                    conn.commit()
            except sqlite3.Error as e:
                print(f"[ERROR] Failed to save analysis for {file_path}: {e}", file=sys.stderr)

    # --- 新增：支持分层解析策略的存储方法 ---

    def save_quick_result(self, file_hash: str, file_path: str, symbols: List[Any], relations: List[Any], deps: List[str], line_count: int = 0, time_ms: int = 0, size: int = 0):
        """保存全项目快速解析结果，并同步更新符号定义表"""
        with self._write_lock:
            try:
                with sqlite3.connect(str(self.db_path), timeout=30) as conn:
                    cursor = conn.cursor()
                    
                    # 1. 清理该路径下的所有旧版本 (确保一个文件只有一个版本在 quick_results 中)
                    # 同时也清理关联的 file_status 和 deep_results 以防孤立数据
                    cursor.execute("SELECT file_hash FROM quick_results WHERE file_path = ?", (file_path,))
                    old_hashes = [row[0] for row in cursor.fetchall() if row[0] != file_hash]
                    if old_hashes:
                        h_placeholders = ','.join(['?'] * len(old_hashes))
                        cursor.execute(f"DELETE FROM quick_results WHERE file_hash IN ({h_placeholders})", old_hashes)
                        cursor.execute(f"DELETE FROM deep_results WHERE file_hash IN ({h_placeholders})", old_hashes)
                        cursor.execute(f"DELETE FROM file_status WHERE file_hash IN ({h_placeholders})", old_hashes)

                    # 2. 保存到 quick_results
                    cursor.execute("""
                        INSERT OR REPLACE INTO quick_results 
                        (file_hash, file_path, symbols, basic_relations, dependencies, line_count, parse_time_ms, file_size, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """, (
                        file_hash, file_path,
                        json.dumps(symbols, ensure_ascii=False),
                        json.dumps(relations, ensure_ascii=False),
                        json.dumps(deps, ensure_ascii=False),
                        line_count, time_ms, size
                    ))
                    
                    # 2. 同步更新 symbol_definitions (为了兼容搜索)
                    # 先删除该文件的旧符号
                    cursor.execute("DELETE FROM symbol_definitions WHERE file_path = ?", (file_path,))
                    if symbols:
                        symbol_data = [
                            (s.get('symbol_id', f"{file_path}:{s.get('line', 0)}:{s.get('type', 'unknown')}:{s.get('name')}"), 
                             s.get('name'), s.get('type'), file_path, s.get('line'), 
                             s.get('scope'), s.get('signature'), s.get('docstring'), 
                             json.dumps(s.get('metadata') or {}))
                            for s in symbols
                        ]
                        cursor.executemany("INSERT OR REPLACE INTO symbol_definitions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", symbol_data)
                    
                    # 3. 更新状态
                    cursor.execute("""
                        INSERT OR REPLACE INTO file_status (file_hash, quick_done, last_updated)
                        VALUES (?, 1, ?)
                    """, (file_hash, time_ms))
                    conn.commit()
            except sqlite3.Error as e:
                print(f"[ERROR] Failed to save quick result: {e}", file=sys.stderr)

    def save_deep_result(self, file_hash: str, relations: List[Any], call_graph: Dict, hierarchy: Dict, time_ms: int = 0):
        """保存增量深度解析结果"""
        with self._write_lock:
            try:
                with sqlite3.connect(str(self.db_path), timeout=30) as conn:
                    conn.execute("""
                        INSERT OR REPLACE INTO deep_results 
                        (file_hash, full_relations, call_graph, inheritance_hierarchy, analysis_time_ms, analyzed_at)
                        VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """, (
                        file_hash,
                        json.dumps(relations, ensure_ascii=False),
                        json.dumps(call_graph, ensure_ascii=False),
                        json.dumps(hierarchy, ensure_ascii=False),
                        time_ms
                    ))
                    # 更新深度解析状态
                    conn.execute("UPDATE file_status SET deep_done = 1 WHERE file_hash = ?", (file_hash,))
                    conn.commit()
            except sqlite3.Error as e:
                print(f"[ERROR] Failed to save deep result: {e}", file=sys.stderr)

    def update_priority(self, file_hash: str, priority: int):
        """更新任务优先级"""
        with self._write_lock:
            try:
                with sqlite3.connect(str(self.db_path), timeout=10) as conn:
                    conn.execute("UPDATE file_status SET deep_priority = ? WHERE file_hash = ?", (priority, file_hash))
                    conn.commit()
            except sqlite3.Error:
                pass

    # --- 新增：项目摘要管理 (MEMORY) ---

    def add_summary(self, summary: str, objective: str = "", context: Dict = None):
        """记录项目关键决策与状态摘要"""
        with self._write_lock:
            try:
                with sqlite3.connect(str(self.db_path), timeout=30) as conn:
                    cursor = conn.cursor()
                    cursor.execute("""
                        INSERT INTO project_summaries (summary, objective, context_json)
                        VALUES (?, ?, ?)
                    """, (summary, objective, json.dumps(context or {}, ensure_ascii=False)))
                    conn.commit()
            except sqlite3.Error as e:
                print(f"[ERROR] Failed to save summary to DB: {e}", file=sys.stderr)

    # --- 新增：会话级缓存管理 ---

    def set_session_cache(self, session_id: str, key: str, value: Any, ttl_seconds: int = 1800):
        """设置会话级缓存 (默认 30 分钟过期)"""
        if not session_id: return
        expires_at = time.time() + ttl_seconds
        with self._write_lock:
            try:
                with sqlite3.connect(str(self.db_path), timeout=10) as conn:
                    cursor = conn.cursor()
                    cursor.execute("""
                        INSERT OR REPLACE INTO session_cache (session_id, cache_key, result_json, expires_at)
                        VALUES (?, ?, ?, ?)
                    """, (session_id, key, json.dumps(value, ensure_ascii=False), expires_at))
                    conn.commit()
            except sqlite3.Error as e:
                print(f"[ERROR] Failed to set session cache: {e}", file=sys.stderr)

    def get_session_cache(self, session_id: str, key: str, ttl_seconds: int = 1800) -> Optional[Any]:
        """获取有效的会话级缓存，并延长其有效期 (滑动窗口)"""
        if not session_id: return None
        now = time.time()
        try:
            with sqlite3.connect(str(self.db_path), timeout=10) as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    SELECT result_json FROM session_cache 
                    WHERE session_id = ? AND cache_key = ? AND expires_at > ?
                """, (session_id, key, now))
                row = cursor.fetchone()
                if row:
                    # 延长有效期 (滑动窗口)
                    new_expiry = now + ttl_seconds
                    cursor.execute("""
                        UPDATE session_cache SET expires_at = ? 
                        WHERE session_id = ? AND cache_key = ?
                    """, (new_expiry, session_id, key))
                    conn.commit()
                    return json.loads(row[0])
        except sqlite3.Error:
            pass
        return None

    def clear_expired_sessions(self, max_pagination_items: int = 500):
        """清理所有已过期的会话缓存，并强制执行分页缓存数量上限"""
        now = time.time()
        with self._write_lock:
            try:
                with sqlite3.connect(str(self.db_path), timeout=10) as conn:
                    cursor = conn.cursor()
                    # 1. 清理过期的常规会话 (TTL: 1h)
                    cursor.execute("DELETE FROM session_cache WHERE expires_at < ?", (now,))
                    
                    # 2. 清理超过 24 小时的分页缓存 (TTL: 24h)
                    cursor.execute("DELETE FROM pagination_cache WHERE timestamp < ?", (now - 86400,))
                    
                    # 3. 强制限制分页缓存总量 (LRU 策略)
                    cursor.execute("""
                        DELETE FROM pagination_cache 
                        WHERE result_id IN (
                            SELECT result_id FROM pagination_cache 
                            ORDER BY timestamp DESC 
                            LIMIT -1 OFFSET ?
                        )
                    """, (max_pagination_items,))
                    
                    conn.commit()
            except sqlite3.Error:
                pass

    # --- 新增：分页持久化管理 ---

    def set_pagination_cache(self, result_id: str, header: str, lines: List[str]):
        """持久化分页结果到数据库"""
        if not result_id: return
        with self._write_lock:
            try:
                with sqlite3.connect(str(self.db_path), timeout=10) as conn:
                    cursor = conn.cursor()
                    cursor.execute("""
                        INSERT OR REPLACE INTO pagination_cache (result_id, header, lines_json, timestamp)
                        VALUES (?, ?, ?, ?)
                    """, (result_id, header, json.dumps(lines, ensure_ascii=False), time.time()))
                    conn.commit()
            except sqlite3.Error as e:
                print(f"[ERROR] Failed to set pagination cache: {e}", file=sys.stderr)

    def get_pagination_cache(self, result_id: str) -> Optional[Dict[str, Any]]:
        """从数据库读取分页结果"""
        if not result_id: return None
        try:
            with sqlite3.connect(str(self.db_path), timeout=10) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT header, lines_json, timestamp FROM pagination_cache WHERE result_id = ?", (result_id,))
                row = cursor.fetchone()
                if row:
                    return {
                        "header": row[0],
                        "lines": json.loads(row[1]),
                        "timestamp": row[2]
                    }
        except sqlite3.Error:
            pass
        return None

    def get_summaries(self, limit: int = 50) -> List[Dict]:
        """获取历史摘要记录"""
        try:
            with sqlite3.connect(str(self.db_path), timeout=10) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute("SELECT * FROM project_summaries ORDER BY timestamp DESC LIMIT ?", (limit,))
                return [dict(row) for row in cursor.fetchall()]
        except sqlite3.Error as e:
            print(f"[ERROR] Failed to fetch summaries from DB: {e}", file=sys.stderr)
            return []

    def get_pending_deep_tasks(self, limit: int = 10) -> List[Dict[str, Any]]:
        """获取待深度解析的高优先级任务 (包含 file_hash 和 file_path)"""
        try:
            with sqlite3.connect(str(self.db_path), timeout=10) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                # 联合 file_status 和 quick_results 获取路径
                cursor.execute("""
                    SELECT s.file_hash, q.file_path, s.deep_priority as priority
                    FROM file_status s
                    JOIN quick_results q ON s.file_hash = q.file_hash
                    WHERE s.quick_done = 1 AND s.deep_done = 0 
                    ORDER BY s.deep_priority DESC, s.last_updated ASC 
                    LIMIT ?
                """, (limit,))
                return [dict(row) for row in cursor.fetchall()]
        except sqlite3.Error as e:
            print(f"[ERROR] Error getting pending deep tasks: {e}")
            return []

    def get_quick_result(self, file_hash: str) -> Optional[Dict[str, Any]]:
        """获取文件的快速解析结果"""
        try:
            with sqlite3.connect(str(self.db_path), timeout=10) as conn:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                cursor.execute("SELECT * FROM quick_results WHERE file_hash = ?", (file_hash,))
                row = cursor.fetchone()
                if row:
                    data = dict(row)
                    # 解析 JSON 字段
                    data['symbols'] = json.loads(data['symbols'])
                    data['relationships'] = json.loads(data['basic_relations'])
                    data['dependencies'] = json.loads(data['dependencies'])
                    return data
                return None
        except sqlite3.Error as e:
            print(f"[ERROR] Error getting quick result for {file_hash}: {e}")
            return None

    def get_status(self, file_hash: str) -> Dict[str, Any]:
        """查询文件解析进度"""
        try:
            with sqlite3.connect(str(self.db_path), timeout=10) as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT * FROM file_status WHERE file_hash = ?", (file_hash,))
                row = cursor.fetchone()
                if row:
                    return {
                        "file_hash": row[0],
                        "quick_done": bool(row[1]),
                        "deep_done": bool(row[2]),
                        "priority": row[3]
                    }
        except sqlite3.Error:
            pass
        return {"quick_done": False, "deep_done": False}
