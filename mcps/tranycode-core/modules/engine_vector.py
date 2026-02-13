import uuid
import time
import sys
import threading
import re
import os
os.environ["TRANSFORMERS_VERBOSITY"] = "error"
os.environ["SENTENCE_TRANSFORMERS_DISABLE_PROGRESS_BAR"] = "true"
os.environ["TOKENIZERS_PARALLELISM"] = "false"
import logging
logging.getLogger("transformers").setLevel(logging.WARNING)
logging.getLogger("sentence_transformers").setLevel(logging.WARNING)
logging.getLogger("qdrant_client").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)
import contextlib
from pathlib import Path
from typing import List, Optional, Tuple, Dict, Any
from .config import config, QDRANT_AVAILABLE, COLLECTION_NAME, VECTOR_SIZE, Distance, VectorParams, PointStruct, Filter, FieldCondition, MatchValue, QDRANT_URL, EMBEDDING_MODEL_NAME, LOCAL_MODEL_PATH, CODE_EXTENSIONS

class SmartCodeChunker:
    def chunk_file(self, file_path: Path, content: str) -> List[Dict[str, Any]]:
        """[OPTIMIZED] 基于语义边界(func/class)的智能分块器"""
        suffix = file_path.suffix.lower()
        if suffix not in ['.gd', '.py']:
            return self._basic_chunking(file_path, content)
            
        lines = content.splitlines()
        chunks = []
        current_chunk = []
        start_line = 1
        
        # 语义识别正则
        boundary_re = re.compile(r'^(func|class|def|static func)\s+(\w+)')
        
        for i, line in enumerate(lines, 1):
            if boundary_re.match(line.strip()) and current_chunk:
                chunks.append(self._create_chunk(file_path, current_chunk, start_line, i-1))
                current_chunk = []
                start_line = i
            
            current_chunk.append(line)
            
            if len(current_chunk) > 100:
                chunks.append(self._create_chunk(file_path, current_chunk, start_line, i))
                current_chunk = []
                start_line = i + 1
        
        if current_chunk:
            chunks.append(self._create_chunk(file_path, current_chunk, start_line, len(lines)))
        return chunks

    def _create_chunk(self, file_path: Path, lines: List[str], start: int, end: int) -> Dict[str, Any]:
        text = "\n".join(lines)
        name = "init_block"
        if lines:
            first_line = lines[0].strip()
            match = re.search(r'(func|class|def)\s+(\w+)', first_line)
            if match: name = match.group(2)
        
        return {
            "id": str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{file_path}:{start}")),
            "text": text,
            "name": name,
            "lines": f"{start}-{end}",
            "chunk_type": "semantic"
        }

    def _basic_chunking(self, file_path: Path, content: str) -> List[Dict[str, Any]]:
        lines = content.splitlines()
        chunks = []
        for i in range(0, len(lines), 50):
            chunk_content = "\n".join(lines[i:i+50])
            if not chunk_content.strip(): continue
            chunks.append({
                "id": str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{file_path}:{i}")),
                "text": chunk_content,
                "lines": f"{i+1}-{i+len(lines[i:i+50])}",
                "chunk_type": "basic",
                "name": "chunk"
            })
        return chunks

class VectorEngine:
    def __init__(self):
        self.qdrant = None
        self.encoder = None
        self._initialized = False
        self._lock = threading.RLock()
        
    def initialize(self) -> bool:
        if not config.use_vector: return False
        with self._lock:
            if self._initialized: return True
            if not QDRANT_AVAILABLE: return False
            try:
                with self.silence_search_logs():
                    from sentence_transformers import SentenceTransformer
                    from qdrant_client import QdrantClient
                    
                    model_path = str(LOCAL_MODEL_PATH) if LOCAL_MODEL_PATH.exists() and any(LOCAL_MODEL_PATH.iterdir()) else EMBEDDING_MODEL_NAME
                    
                    print(f"[CONFIG] Loading Vector Encoder: {model_path}...", file=sys.stderr)
                    self.encoder = SentenceTransformer(model_path)
                    
                    # 使用本地存储路径
                    vector_path = str(config.VECTOR_DIR)
                    if not os.path.exists(vector_path):
                        os.makedirs(vector_path, exist_ok=True)
                        
                    print(f"[CONFIG] Initializing Local Vector DB at: {vector_path}", file=sys.stderr)
                    self.qdrant = QdrantClient(path=vector_path)
                    
                    if not self.qdrant.collection_exists(COLLECTION_NAME):
                        print(f"[INFO] Creating Collection: {COLLECTION_NAME}", file=sys.stderr)
                        self.qdrant.create_collection(
                            collection_name=COLLECTION_NAME,
                            vectors_config=VectorParams(size=VECTOR_SIZE, distance=Distance.COSINE)
                        )
                    
                self._initialized = True
                return True
            except Exception as e:
                print(f"[ERROR] Vector init failed: {e}", file=sys.stderr)
                return False


    @staticmethod
    @contextlib.contextmanager
    def silence_search_logs():
        """
        [UPGRADED] 强力静默上下文管理器。
        拦截所有 stdout/stderr 以及 logging StreamHandler，确保 BertModel/Transformers 等库的底层输出被完全屏蔽。
        """
        # 1. 设置环境变量 (第一道防线)
        old_env_state = {}
        env_vars_to_silence = {
            'TRANSFORMERS_VERBOSITY': 'error',
            'SENTENCE_TRANSFORMERS_DISABLE_PROGRESS_BAR': 'true',
            'QDANT_VERBOSE': 'false'
        }
        for key, new_value in env_vars_to_silence.items():
            old_env_state[key] = os.environ.get(key)
            os.environ[key] = new_value

        # 2. 压制日志级别 (第二道防线)
        logger_names = [
            "transformers", "sentence_transformers", "bert", "huggingface_hub",
            "qdrant_client", "httpx", "httpcore", "urllib3", "openai"
        ]
        old_levels = {}
        for name in logger_names:
            logger = logging.getLogger(name)
            old_levels[name] = logger.level
            logger.setLevel(logging.CRITICAL)

        # 3. 物理重定向 IO (最终防线 - 解决底层C++打印或未托管的流)
        with open(os.devnull, "w", encoding="utf-8", errors="ignore") as devnull:
            old_stdout = sys.stdout
            old_stderr = sys.stderr
            sys.stdout = devnull
            sys.stderr = devnull
            
            # 4. 劫持现有的 StreamHandler
            handlers_to_restore = []
            def targets_std(handler):
                if not isinstance(handler, logging.StreamHandler): return False
                stream = getattr(handler, 'stream', None)
                return stream is old_stdout or stream is old_stderr

            # 检查 root logger
            for handler in logging.root.handlers:
                 if targets_std(handler):
                     handlers_to_restore.append((handler, handler.stream))
                     handler.stream = devnull
            # 检查其他 logger
            for name in logging.root.manager.loggerDict:
                logger = logging.getLogger(name)
                if hasattr(logger, 'handlers'):
                    for handler in logger.handlers:
                        if targets_std(handler):
                             handlers_to_restore.append((handler, handler.stream))
                             handler.stream = devnull

            try:
                yield
            finally:
                # 恢复 IO
                sys.stdout = old_stdout
                sys.stderr = old_stderr
                # 恢复 Handlers
                for handler, stream in handlers_to_restore:
                    handler.stream = stream
                # 恢复日志级别
                for name, level in old_levels.items():
                    logging.getLogger(name).setLevel(level)
                # 恢复环境变量
                for key, old_value in old_env_state.items():
                    if old_value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = old_value
    

    def semantic_search(self, query: str, limit: int = 5, filters: Dict[str, Any] = None) -> List[Dict[str, Any]]:
        
        """[OPTIMIZED] 深度语义搜索 + 关键词加权重排"""
        with self.silence_search_logs():  # 使用修正后的管理器
            if not self.initialize(): return []
            try:
               
                query_vector = self.encoder.encode(query).tolist()
                
                search_limit = limit * 2
                hits = self.qdrant.query_points(
                    collection_name=COLLECTION_NAME,
                    query=query_vector,
                    limit=search_limit
                ).points
                
                results = []
                keywords = [k.lower() for k in query.split() if len(k) > 2]
                
                for hit in hits:
                    payload = hit.payload
                    if payload is None: continue
                    score = hit.score
                    content = payload.get("text", "").lower()
                    name = payload.get("name", "").lower()
                    
                    for kw in keywords:
                        if kw in name: score += 0.15
                        elif kw in content: score += 0.05
                    
                    results.append({
                        "score": round(float(score), 4),
                        "file_path": payload.get("file_path"),
                        "name": payload.get("name"),
                        "chunk_type": payload.get("chunk_type"),
                        "content": payload.get("text"),
                        "lines": payload.get("lines")
                    })
                
                results.sort(key=lambda x: x["score"], reverse=True)
                return results[:limit]
            except Exception as e:
                print(f"[ERROR] Semantic search error: {e}", file=sys.stderr)
                return []

    def incremental_index_project(self, root_path: Path) -> str:
        """[AUTO] 自动增量索引全项目向量 (Batch Optimized)"""
        if not self.initialize(): return "Vector engine not ready."
        if self.encoder is None or self.qdrant is None: return "Engine components missing."
        
        chunker = SmartCodeChunker()
        total_chunks = 0
        batch_points = []
        BATCH_SIZE = 64  # 批量大小，平衡内存与网络
        
        print(f"[INDEX] Starting incremental index for {root_path}...", file=sys.stderr)
        
        for root, dirs, files in os.walk(root_path):
            dirs[:] = [d for d in dirs if d not in config.IGNORE_DIRS]
            for file in files:
                if any(file.endswith(ext) for ext in CODE_EXTENSIONS):
                    fp = Path(root) / file
                    try:
                        content = fp.read_text(encoding='utf-8', errors='ignore')
                        chunks = chunker.chunk_file(fp, content)
                        
                        for c in chunks:
                            # 编码单个 chunk (可优化为 batch encode，但需重构 chunker 循环)
                            vector = self.encoder.encode(c['text']).tolist()
                            batch_points.append(PointStruct(
                                id=c['id'],
                                vector=vector,
                                payload={
                                    "text": c['text'],
                                    "file_path": str(fp.relative_to(root_path)).replace('\\', '/'),
                                    "name": c['name'],
                                    "lines": c['lines'],
                                    "chunk_type": c['chunk_type']
                                }
                            ))
                        
                        # Batch Upsert
                        if len(batch_points) >= BATCH_SIZE:
                            self.qdrant.upsert(collection_name=COLLECTION_NAME, points=batch_points)
                            total_chunks += len(batch_points)
                            print(f"[INFO] Indexed {total_chunks} chunks...", file=sys.stderr)
                            batch_points = []
                            
                    except Exception as e:
                        print(f"[ERROR] Error indexing {file}: {e}", file=sys.stderr)
                        continue
                        
        # Process remaining
        if batch_points:
            self.qdrant.upsert(collection_name=COLLECTION_NAME, points=batch_points)
            total_chunks += len(batch_points)
        
        return f"[SUCCESS] Auto-index complete. {total_chunks} chunks indexed."

vector_engine = VectorEngine()
