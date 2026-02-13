import re
import ast
import time
import sys
import subprocess
from pathlib import Path
from typing import List, Dict, Any, Tuple
try:
    from .db_layer import SymbolDefinition, RelationshipType
    from .utils import make_entity_id, get_docstring_from_lines, get_rel_path
    from .config import PROJECT_ROOT
except ImportError:
    from db_layer import SymbolDefinition, RelationshipType
    from utils import make_entity_id, get_docstring_from_lines, get_rel_path
    from config import PROJECT_ROOT

# 补齐 subprocess 常量
STDOUT = subprocess.STDOUT

class FastCodeParser:
    def __init__(self):
        self._parsers = {
            '.py': self._parse_python_quick,
            '.gd': self._parse_gdscript_quick,
        }
        # 兼容旧的解析结构 快速解析符号（仅返回符号及引用/依赖）
    def quick_parse_symbols(self,  file_path: Path, symbol_only:bool=True)-> Tuple[List[SymbolDefinition], List[Dict], List[str]]:
        if not file_path.exists(): return [], [], []
        suffix = file_path.suffix.lower()
        parser = self._parsers.get(suffix)
        if parser:
            try:
                content = file_path.read_text(encoding='utf-8', errors='ignore')
                return parser(content, file_path, symbol_only)
            except Exception as e:
                print(f"[ERROR] Parser error {file_path}: {e}", file=sys.stderr)
        return [], [], []

    def parse_file(self, file_path: Path) -> Dict[str, Any]:
        if not file_path.exists(): 
            return self._create_empty_result()
        suffix = file_path.suffix.lower()
        parser = self._parsers.get(suffix)
        if parser:
            try:
                content = file_path.read_text(encoding='utf-8', errors='ignore')
                symbols, references, dependencies = parser(content, file_path)
                
                # 获取主类名（如果有）
                main_class = ""
                for s in symbols:
                    if s.type == "class" and s.scope == "global":
                        main_class = s.name
                        break

                # 将 references 转换为标准化关系
                relationships = self._enhance_references_to_relationships(
                    references, symbols, str(file_path), main_class
                )
                # 从关系中提取依赖（增强版）
                enhanced_deps = self._extract_deep_from_relationships(relationships, dependencies)
                return {
                    "symbols": symbols,
                    "relationships": relationships,  # 标准化关系
                    "dependencies": enhanced_deps,   # 增强依赖
                    "metadata": {
                        "parser_mode": "quick",      # 标记为快速模式
                        "relationships_count": len(relationships),
                        "has_inherits": any(r["rel_type"] == "inherits" for r in relationships),
                        "has_calls": any(r["rel_type"] == "calls" for r in relationships),
                        "line_count": len(content.splitlines())
                    }
                }
            except Exception as e:
                print(f"[ERROR] Parser error {file_path}: {e}", file=sys.stderr)
                return self._create_empty_result()
        return self._create_empty_result()

    def _enhance_references_to_relationships(self, references: List[Dict], symbols: List[SymbolDefinition], file_path: str, current_class: str = ""):
        """将 references 转换为 5 种标准关系"""
        relationships = []
        
        # 统一使用相对路径
        rel_file_path = get_rel_path(file_path, str(PROJECT_ROOT))
        
        # 建立符号查找表以确定类型和定义行
        symbol_map = {s.name: s.type for s in symbols}
        symbol_id_map = {s.name: s.symbol_id for s in symbols}
        
        if "BattleSystem.gd" in file_path:
            print(f"[DEBUG] Symbol map for BattleSystem.gd: {list(symbol_map.keys())}")
            print(f"[DEBUG] References to enhance: {len(references)}")
        
        # 第一步：转换现有 references
        for ref in references:
            rel_type = self._infer_relation_type_from_context(ref.get("context", ""))
            caller = ref.get("caller", "__file__")
            target_name = ref["name"]
            
            # [GODOT OPTIMIZATION] 处理 Godot 常见的 /root/ 路径引用
            if isinstance(target_name, str) and target_name.startswith("/root/"):
                target_name = target_name.split("/")[-1]
            
            # 确定调用者 ID
            if caller in ["__file__", "__imports__", "__top_level__", "__script__"]:
                source_id = make_entity_id("__file__", "module", rel_file_path, 0)
            else:
                # 尝试从符号表中找定义好的符号 ID
                source_id = symbol_id_map.get(caller)
                if not source_id:
                    # 兜底：如果找不到，则按当前行创建一个（可能是闭包或局部定义）
                    source_type = symbol_map.get(caller, "function")
                    source_id = make_entity_id(caller, source_type, rel_file_path, ref["line"])
            
            # 确定目标类型和路径
            target_file = "external"
            target_type = "entity"
            target_id = None
            
            # 1. 优先在本地符号表中寻找 (处理同文件调用)
            if target_name in symbol_id_map:
                target_id = symbol_id_map[target_name]
            else:
                # 2. 检查是否是当前类 (如果是 GDScript 且有文件名类名)
                if target_name == current_class:
                    target_id = make_entity_id(target_name, "class", rel_file_path, 1)
                else:
                    # 3. 如果没找到，根据上下文推断类型
                    if rel_type == RelationshipType.IMPORTS.value:
                        target_type = "module"
                        # 处理 res:// 路径
                        if target_name.startswith("res://"):
                            target_file = target_name.replace("res://", "")
                            target_name = "__file__"
                    elif rel_type == RelationshipType.INHERITS.value:
                        target_type = "class"
                    elif rel_type == RelationshipType.CALLS.value:
                        target_type = "function"
                    
                    target_id = make_entity_id(target_name, target_type, target_file, 0)

            relationships.append({
                "rel_type": rel_type.lower() if isinstance(rel_type, str) else rel_type,
                "source_id": source_id,
                "target_id": target_id,
                "file_path": rel_file_path,
                "line": ref["line"],
                "weight": 1.0,
                "metadata": {"source": "quick_parser", "context": ref.get("context", "")}
            })
        # 第二步：自动添加包含关系（基于symbols）
        file_id = make_entity_id("__file__", "module", rel_file_path, 0)
        
        # 建立符号名到 ID 的映射，方便查找容器 ID
        symbol_name_to_id = {s.name: s.symbol_id for s in symbols if s.type == "class"}
        
        for symbol in symbols:
            # 确保 symbol_id 也是相对路径
            symbol_id = symbol.symbol_id
            
            # 跳过特殊符号
            if symbol.name == "__script__":
                continue
                
            # 文件包含符号（全局符号或类定义）
            if symbol.scope == "global" or symbol.name == current_class:
                relationships.append({
                    "rel_type": "contains",
                    "source_id": file_id,
                    "target_id": symbol_id,
                    "file_path": rel_file_path,
                    "line": symbol.line,
                    "weight": 1.0,
                    "metadata": {"container_type": "file"}
                })
            else:
                # 类包含成员（方法、变量等）
                class_id = symbol_name_to_id.get(symbol.scope)
                if not class_id:
                    # 兜底：如果找不到类符号，则尝试构造一个（通常是外部类或当前解析出的隐含类）
                    class_id = make_entity_id(symbol.scope, "class", rel_file_path, 1) 
                
                relationships.append({
                    "rel_type": "contains",
                    "source_id": class_id,
                    "target_id": symbol_id,
                    "file_path": rel_file_path,
                    "line": symbol.line,
                    "weight": 1.0,
                    "metadata": {"container_type": "class"}
                })
        
        if "BattleSystem.gd" in file_path:
            print(f"[DEBUG] Relationships for BattleSystem.gd: {len(relationships)}")
            for rel in relationships[:10]:
                print(f"  {rel['source_id']} --({rel['rel_type']})--> {rel['target_id']}")
        
        return relationships

    
    def _simple_extract_call(self, node: ast.Call) -> str:
        """从 ast.Call 节点中提取被调用者名称"""
        if isinstance(node.func, ast.Name):
            return node.func.id
        elif isinstance(node.func, ast.Attribute):
            # 处理 obj.method() 形式，仅返回方法名
            return node.func.attr
        return ""

    def _infer_relation_type_from_context(self, context: str) -> str:
        """根据上下文推理关系类型"""
        if not context:
            return RelationshipType.REFERS.value
            
        ctx = context.lower()
        if "inherit" in ctx:
            return RelationshipType.INHERITS.value
        elif "call" in ctx:
            return RelationshipType.CALLS.value
        elif "import" in ctx or "load" in ctx:
            return RelationshipType.IMPORTS.value
        elif "publish" in ctx or "subscribe" in ctx:
            return RelationshipType.CALLS.value # EventBus 通信视为调用
        return RelationshipType.REFERS.value

    def _create_symbol(self, name: str, sym_type: str, file_path: str, line: int, scope: str = "global", docstring: str = "", signature: str = "", metadata: Dict = None) -> SymbolDefinition:
        """快速创建 SymbolDefinition 的辅助方法"""
        symbol_id = make_entity_id(name, sym_type, file_path, line)
        return SymbolDefinition(
            symbol_id=symbol_id,
            name=name,
            type=sym_type,
            file_path=file_path,
            line=line,
            scope=scope,
            docstring=docstring,
            signature=signature,
            metadata=metadata
        )

    def _extract_deep_from_relationships(self, relationships: List[Dict], dependencies: List[str]) -> List[str]:
        """从关系中提取增强依赖"""
        deps = set(dependencies)
        for rel in relationships:
            if rel["rel_type"] == "imports":
                # target_id 格式为 file_path:type:name
                target_parts = rel["target_id"].split(":")
                if len(target_parts) >= 3:
                    deps.add(target_parts[2])
        return list(deps)

    def _create_empty_result(self) -> Dict[str, Any]:
        """创建空结果对象"""
        return {
            "symbols": [],
            "relationships": [],
            "dependencies": [],
            "metadata": {"parser_mode": "none"}
        }

    def _parse_python_quick(self, content: str, file_path: Path, symbol_only: bool=False):
        symbols, references, dependencies = [], [], set()
        # 统一使用相对路径
        rel_path = get_rel_path(str(file_path), str(PROJECT_ROOT))
        try:
            tree = ast.parse(content)
            
            # 1. 提取符号 (极速模式仅遍历顶层)
            if symbol_only:
                for node in tree.body:
                    if isinstance(node, ast.ClassDef):
                        symbols.append(self._create_symbol(
                            name=node.name, sym_type="class", file_path=rel_path,
                            line=node.lineno, docstring=ast.get_docstring(node) or "",
                            metadata={"end_line": getattr(node, 'end_lineno', node.lineno)}
                        ))
                        # 提取类成员函数
                        for sub in node.body:
                            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                                symbols.append(self._create_symbol(
                                    name=sub.name, sym_type="method", 
                                    file_path=rel_path, line=sub.lineno, scope=node.name,
                                    metadata={"end_line": getattr(sub, 'end_lineno', sub.lineno)}
                                ))
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        symbols.append(self._create_symbol(
                            name=node.name, sym_type="function",
                            file_path=rel_path, line=node.lineno,
                            metadata={"end_line": getattr(node, 'end_lineno', node.lineno)}
                        ))
                return symbols, [], []

            # 2. 提取符号与关系 (全量模式使用 ast.walk)
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef):
                    symbols.append(self._create_symbol(
                        name=node.name, sym_type="class",
                        file_path=rel_path, line=node.lineno
                    ))
                    # 提取继承关系
                    for base in node.bases:
                        base_name = self._extract_name_simple(base)
                        if base_name:
                            references.append({
                                "name": base_name,
                                "line": node.lineno,
                                "context": "inherits_from",
                                "caller": node.name
                            })
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    symbols.append(self._create_symbol(
                        name=node.name, sym_type="function",
                        file_path=rel_path, line=node.lineno
                    ))
                    # 提取函数调用关系
                    for child in ast.walk(node):
                        if isinstance(child, ast.Call):
                            called_name = self._simple_extract_call(child)
                            if called_name:
                                references.append({
                                    "name": called_name,
                                    "line": child.lineno,
                                    "context": "calls_function",
                                    "caller": node.name
                                })
                elif isinstance(node, (ast.Import, ast.ImportFrom)):
                    module_base = node.module if isinstance(node, ast.ImportFrom) else None
                    for alias in node.names:
                        full_name = f"{module_base}.{alias.name}" if module_base else alias.name
                        references.append({
                            "name": full_name,
                            "line": node.lineno,
                            "context": "imports_module",
                            "caller": "__imports__"
                        })
            
        except Exception as e:
            print(f"[ERROR] Quick parse error for {file_path}: {e}", file=sys.stderr)
        return symbols, references, list(dependencies)

    def _extract_name_simple(self, node) -> str:
        """简单的名称提取"""
        if isinstance(node, ast.Name):
            return node.id
        elif isinstance(node, ast.Attribute):
            val = self._extract_name_simple(node.value)
            return f"{val}.{node.attr}" if val else node.attr
        return ""
    
    def _parse_gdscript_quick(self, content: str, file_path: Path, symbol_only: bool=False):
        symbols, references, dependencies = [], [], set()
        lines = content.splitlines()
        
        # 统一使用相对路径
        rel_path = get_rel_path(str(file_path), str(PROJECT_ROOT))
        
        # 提取文件名作为备选类名 (BattleSystem.gd -> BattleSystem)
        file_name_stem = file_path.stem
        current_class = ""
        
        # 0. 提取文件级注释 (Script Docstring)
        file_doc = ""
        top_comments = []
        for line in lines:
            ls = line.strip()
            if ls.startswith('#'):
                top_comments.append(ls.lstrip('#').strip())
            elif not ls:
                continue
            else:
                break
        if top_comments:
            file_doc = "\n".join(top_comments)
            # 创建一个特殊的 script 符号来承载文件注释
            symbols.append(self._create_symbol("__script__", "script", rel_path, 1, docstring=file_doc))

        # 检查是否包含 class_name
        has_explicit_class_name = "class_name" in content
        if not has_explicit_class_name:
            # 如果没有显式定义 class_name，将文件名作为类符号添加，方便搜索
            symbols.append(self._create_symbol(file_name_stem, "class", rel_path, 1, docstring=file_doc))
            current_class = file_name_stem

        current_func = "__top_level__"
        current_indent = 0

        # 定义核心正则表达式 (预编译)
        signal_def_re = re.compile(r'signal\s+(\w+)')
        var_re = re.compile(r'^\s*(?:@?export\s+|@?onready\s+|static\s+)*var\s+(\w+)')
        const_re = re.compile(r'^\s*const\s+(\w+)')
        enum_re = re.compile(r'^\s*enum\s+(\w+)')
        extends_re = re.compile(r'^\s*extends\s+([\w./"\' ]+)')
        
        # 关系解析专用正则
        load_re = re.compile(r'(?:load|preload)\s*\(\s*["\']([^"\']+)["\']')
        signal_emit_re = re.compile(r'(\w+)\.emit\(|emit_signal\(\s*["\'](\w+)["\']')
        signal_connect_re = re.compile(r'(\w+)\.connect\(|connect\(\s*["\'](\w+)["\']')
        bus_publish_re = re.compile(r'EventBus\.publish\(\s*["\']?(\w+)["\']?')
        bus_subscribe_re = re.compile(r'EventBus\.subscribe\(\s*["\']?(\w+)["\']?')
        func_call_re = re.compile(r'(?:^|[^\w])([\w.]+)\s*\(') # 改进：支持 Obj.method()
        node_path_re = re.compile(r'(?:get_node(?:_or_null)?|["\'])\s*\(\s*["\']([^"\']+)["\']') # 支持 get_node("/root/Path")

        for i, line in enumerate(lines, 1):
            if not line or line.isspace(): continue
            
            # 计算缩进 (使用 expandtabs 确保 Tab 和空格一致)
            expanded_line = line.expandtabs(4)
            indent = len(expanded_line) - len(expanded_line.lstrip())
            stripped = line.lstrip()
            
            # 处理函数退出：如果当前行缩进小于等于函数定义缩进，且不是空行/注释，则认为函数结束
            if current_func != "__top_level__" and not stripped.startswith('#'):
                 # 如果当前行缩进 <= 函数定义的缩进，说明已经退出了该函数的作用域
                 # (注意：GDScript 的函数体必须比 func 行多缩进)
                 if indent <= current_indent:
                     current_func = "__top_level__"
                     current_indent = 0 # 重置缩进记录

            # 处理注释：如果行以 # 开头，可能是 docstring
            if stripped.startswith('#'):
                continue

            # 1. 实体解析 (Symbols) - 极速分支优化
            first_word = stripped.split(' ', 1)[0].split(':', 1)[0]
            
            if first_word == "class_name":
                parts = stripped.split()
                if len(parts) >= 2:
                    name = parts[1].strip(':')
                    # 向上寻找注释
                    doc = get_docstring_from_lines(lines, i-1)
                    # 使用 1 作为类定义的固定行号，或者使用 i
                    # 注意：如果文件中没有 class_name，BattleSystem 可能被解析为 top_level
                    symbols.append(self._create_symbol(name, "class", rel_path, i, docstring=doc))
                    current_class = name
            elif first_word == "func" or (first_word == "static" and "func" in stripped):
                match = re.search(r'func\s+(\w+)', stripped)
                if match:
                    func_name = match.group(1)
                    current_func = func_name
                    current_indent = indent
                    doc = get_docstring_from_lines(lines, i-1)
                    symbols.append(self._create_symbol(func_name, "function", rel_path, i, current_class or "global", docstring=doc))
            elif first_word in ["var", "static", "const", "enum", "signal"] or stripped.startswith("@"):
                if var_re.search(stripped):
                    var_match = var_re.search(stripped)
                    # 仅当在类级别（缩进为0）且不在函数内部时，才将变量视为类成员
                    if current_func == "__top_level__" and indent == 0:
                        is_static = "static" in stripped
                        is_export = "@export" in stripped or "export " in stripped
                        sym_type = "static_variable" if is_static else "variable"
                        metadata = {"export": True} if is_export else {}
                        symbols.append(self._create_symbol(var_match.group(1), sym_type, rel_path, i, current_class or "global", metadata=metadata))
                elif const_re.search(stripped):
                    if current_func == "__top_level__" and indent == 0:
                        const_match = const_re.search(stripped)
                        symbols.append(self._create_symbol(const_match.group(1), "constant", rel_path, i, current_class or "global"))
                elif enum_re.search(stripped):
                    if current_func == "__top_level__" and indent == 0:
                        enum_match = enum_re.search(stripped)
                        symbols.append(self._create_symbol(enum_match.group(1), "enum", rel_path, i, current_class or "global"))
                elif signal_def_re.search(stripped):
                    if current_func == "__top_level__" and indent == 0:
                        sig_def = signal_def_re.search(stripped)
                        symbols.append(self._create_symbol(sig_def.group(1), "signal", rel_path, i, current_class or "global"))

            # 2. 关系解析 (References) - 仅在非极速模式下执行
            if not symbol_only:
                # 继承关系 (INHERITS)
                if first_word == "extends":
                    ext_match = extends_re.search(stripped)
                    if ext_match:
                        base = ext_match.group(1).strip().strip('"').strip("'")
                        references.append({
                            "name": base, "line": i, 
                            "context": "inherits_from", "caller": current_class or "__file__"
                        })

                # 导入关系 (IMPORTS)
                if "load" in stripped or "preload" in stripped:
                    load_matches = load_re.finditer(stripped)
                    for lm in load_matches:
                        dep_path = lm.group(1)
                        dependencies.add(dep_path)
                        references.append({
                            "name": dep_path, "line": i, 
                            "context": "imports_module", "caller": current_func
                        })

                # 信号发射 (EMIT)
                if ".emit" in stripped or "emit_signal" in stripped:
                    emit_match = signal_emit_re.search(stripped)
                    if emit_match:
                        sig_name = emit_match.group(1) or emit_match.group(2)
                        references.append({
                            "name": sig_name, "line": i, 
                            "context": "calls_function", "caller": current_func
                        })

                # 信号连接 (CONNECT)
                if ".connect" in stripped or "connect(" in stripped:
                    conn_match = signal_connect_re.search(stripped)
                    if conn_match:
                        sig_name = conn_match.group(1) or conn_match.group(2)
                        target_match = re.search(r'\.connect\(\s*([\w.]+)', stripped)
                        target = target_match.group(1) if target_match else "unknown"
                        references.append({
                            "name": sig_name, "line": i, 
                            "context": f"connect_to:{target}", "caller": current_func
                        })

                # EventBus 通信
                if "EventBus" in stripped:
                    bus_pub = bus_publish_re.search(stripped)
                    if bus_pub:
                        references.append({
                            "name": bus_pub.group(1), "line": i, 
                            "context": "bus_publish", "caller": current_func
                        })
                    bus_sub = bus_subscribe_re.search(stripped)
                    if bus_sub:
                        references.append({
                            "name": bus_sub.group(1), "line": i, 
                            "context": "bus_subscribe", "caller": current_func
                        })

                # Node 路径解析 (DEPENDS_ON)
                if "get_node" in stripped or "/root/" in stripped:
                    node_match = node_path_re.search(stripped)
                    if node_match:
                        node_path = node_match.group(1)
                        # [GODOT OPTIMIZATION] 使用 utils 中的逻辑提取名称
                        node_name = get_rel_path(node_path, str(PROJECT_ROOT))
                        references.append({
                            "name": node_name, "line": i,
                            "context": "calls_function", "caller": current_func
                        })

                # 普通函数调用 (CALLS) - 排除关键字
                if "(" in stripped and first_word not in ["if", "while", "for", "match", "func", "return", "await"]:
                    for call_match in func_call_re.finditer(stripped):
                        called = call_match.group(1)
                        # 排除常见非函数关键字和内置类型
                        if called not in ["if", "while", "for", "match", "func", "var", "const", "return", "await", "Vector2", "Vector2i", "Array", "Dictionary", "String", "int", "float", "bool"]:
                            # 处理 Object.method() -> Object
                            target_name = called.split('.')[0] if '.' in called else called
                            references.append({
                                "name": target_name, "line": i, 
                                "context": "calls_function", "caller": current_func
                            })
 
        return symbols, references, list(dependencies)

knowledge_graph = None # Placeholder for circular import avoidance
