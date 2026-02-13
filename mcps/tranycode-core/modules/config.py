import os
import sys
import json
import threading
from pathlib import Path
from enum import Enum
from typing import Set, Dict, Any

# --- Paths (Moved to top for initialization) ---
CURRENT_FILE = Path(__file__).resolve()
# 默认向上找 5 级作为兜底
PROJECT_ROOT = CURRENT_FILE.parent.parent.parent.parent.parent

# 智能查找项目根目录：避免将 .trany 自身识别为根目录
for parent in CURRENT_FILE.parents:
    # 如果当前目录名是 .trany，根目录应该是它的父目录
    if parent.name == ".trany":
        PROJECT_ROOT = parent.parent
        break
    # 如果当前目录下有 .trany 文件夹，说明当前目录是根目录
    if (parent / ".trany").exists() and parent.name != ".trany":
        PROJECT_ROOT = parent
        break
    # 如果有 .git 但不是在 .trany 内部，也可以认为是根目录
    if (parent / ".git").exists() and parent.name != ".trany":
        PROJECT_ROOT = parent
        break

CONFIG_JSON_PATH = PROJECT_ROOT / ".trany" / "mcps" / "tranycode-core" / "trany_config.json"

def load_external_config() -> Dict[str, Any]:
    if CONFIG_JSON_PATH.exists():
        try:
            with open(CONFIG_JSON_PATH, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            # 此时 logging 可能还未初始化，使用 print
            print(f"⚠️ Warning: Failed to load config from {CONFIG_JSON_PATH}: {e}")
    return {}

_ext_config = load_external_config()

CACHE_DIR = PROJECT_ROOT / ".trany" / "cache"
MEMORY_DIR = CACHE_DIR / "memory" 
LESSON_JSON = MEMORY_DIR / "code_lessons.json"
STATE_JSON = MEMORY_DIR / "task_state.json" 
GRAPH_DIR = CACHE_DIR / "graph"
VECTOR_DIR = CACHE_DIR / "vector"
DB_PATH = GRAPH_DIR / "code_graph_v02.db"

# --- Global Constants ---
IGNORE_DIRS = set(_ext_config.get("filters", {}).get("ignore_dirs", [
    '.git', '.trae', '__pycache__', 'node_modules', '.import', 
    'build', 'dist', 'venv', '.venv', '.mypy_cache', '.godot', 
    '.idea', '.vscode', '.pytest_cache', 'bin', 'obj', 'addons'
]))

CODE_EXTENSIONS = set(_ext_config.get("filters", {}).get("code_extensions", [
    '.gd', '.py', '.js', '.ts', '.cs', '.java', '.cpp', 
    '.h', '.hpp', '.tscn', '.tres', '.go', '.rs'
]))

class PerformanceMode(Enum):
    BASIC = "basic"
    BALANCED = "balanced"
    FLIGHT = "flight"

class SystemConfig:
    def __init__(self):
        perf_cfg = _ext_config.get("performance", {})
        try:
            self.mode = PerformanceMode(perf_cfg.get("mode", "balanced"))
        except ValueError:
            self.mode = PerformanceMode.BALANCED
            
        self.max_workers = perf_cfg.get("max_workers")
        self.batch_size = perf_cfg.get("batch_size", 64)
        self.use_vector = True
        self.use_graph = True
        self.IGNORE_DIRS = IGNORE_DIRS
        self.PROJECT_ROOT = PROJECT_ROOT
        self.DB_PATH = DB_PATH
        self.VECTOR_DIR = VECTOR_DIR
        self._setup_resources()

    def _setup_resources(self):
        # 确保必要的目录存在
        for d in [CACHE_DIR, MEMORY_DIR, GRAPH_DIR, VECTOR_DIR]:
            d.mkdir(parents=True, exist_ok=True)
            
        cpu_count = os.cpu_count() or 4
        if self.max_workers is None:
            self.max_workers = max(2, cpu_count // 2)

    def set_mode(self, mode_str: str) -> str:
        try:
            new_mode = PerformanceMode(mode_str.lower())
            self.mode = new_mode
        except ValueError:
            return f"Invalid mode '{mode_str}'. Available: {[m.value for m in PerformanceMode]}. Using {self.mode.value}"
            
        cpu_count = os.cpu_count() or 4
        if self.mode == PerformanceMode.BASIC:
            self.max_workers = 1
            self.use_vector = False
            self.use_graph = True  # 允许在基础模式下使用图谱 (SQLite + NetworkX)
        elif self.mode == PerformanceMode.BALANCED:
            self.max_workers = max(2, cpu_count // 2)
            self.batch_size = 64
            self.use_vector = True
            self.use_graph = True
        elif self.mode == PerformanceMode.FLIGHT:
            self.max_workers = cpu_count
            self.batch_size = 128
            self.use_vector = True
            self.use_graph = True
        
        return f"Mode set to {self.mode.value.upper()}"

config = SystemConfig()

# --- Vector Config ---
vec_cfg = _ext_config.get("vector", {})
EMBEDDING_MODEL_NAME = os.getenv("EMBEDDING_MODEL", vec_cfg.get("embedding_model_name", "all-MiniLM-L6-v2"))
LOCAL_MODEL_PATH = Path(os.getenv("LOCAL_MODEL_PATH", vec_cfg.get("local_model_path", r"D:\models\all-MiniLM-L6-v2")))
QDRANT_URL = os.getenv("QDRANT_URL", vec_cfg.get("qdrant_url", "http://localhost:6333"))
COLLECTION_NAME = vec_cfg.get("collection_name", "code_vector_v02")
VECTOR_SIZE = vec_cfg.get("vector_size", 384)
MIN_CHUNK_SIZE = vec_cfg.get("min_chunk_size", 50)

# --- Dependency Check ---
Distance = VectorParams = PointStruct = Filter = FieldCondition = MatchValue = None

try:
    from qdrant_client.models import Distance as D, VectorParams as V, PointStruct as P, Filter as F, FieldCondition as FC, MatchValue as M
    Distance, VectorParams, PointStruct, Filter, FieldCondition, MatchValue = D, V, P, F, FC, M
    QDRANT_AVAILABLE = True
except ImportError:
    QDRANT_AVAILABLE = False

try:
    from sentence_transformers import SentenceTransformer
    SENTENCE_TRANSFORMERS_AVAILABLE = True
except ImportError:
    SENTENCE_TRANSFORMERS_AVAILABLE = False
