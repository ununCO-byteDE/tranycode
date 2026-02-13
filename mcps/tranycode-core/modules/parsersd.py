import re
import ast
import time
import sys
import hashlib
import math
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple

# 导入统一的定义
from .db_layer import Relationship, RelationshipType, SymbolDefinition

# 从快速解析器导入基础类（假设在同级目录）
try:
    from .parsers import FastCodeParser
except ImportError:
    # 兼容直接运行脚本的情况
    try:
        from parsers import FastCodeParser
    except ImportError:
        FastCodeParser = None

class PythonAstDeepParser:
    """完整的Python AST解析，提取所有重点5种关系"""
    def __init__(self):
        self.current_file = ""
        self.symbol_table = {}  # 名称 -> 符号ID的映射
        self.class_stack = []   # 当前类名栈，处理嵌套类
        self.function_stack = [] # 当前函数名栈
        self.relationships = []
        self.symbols = []       # 新增：存储带文档的符号定义
    
    def _full_analyze(self, content: str, file_path: str) -> Tuple[List[Relationship], List[SymbolDefinition]]:
        """分析Python代码，返回所有关系和符号定义"""
        self.current_file = file_path
        self.symbol_table.clear()
        self.class_stack.clear()
        self.function_stack.clear()
        self.relationships.clear()
        self.symbols.clear()
        try:
            tree = ast.parse(content, filename=file_path)
            # 第一遍：收集所有符号
            self._collect_symbols(tree)
            # 第二遍：分析关系（继承、导入、类包含等）
            self._analyze_relationships(tree)
            # 第三遍：分析函数体内的调用和引用（需要符号表已建立）
            self._analyze_function_bodies(tree)
            
            # 最终：聚合关系并计算权重
            return self._finalize_relationships(), self.symbols
        except SyntaxError as e:
            print(f"Python语法错误 {file_path}:{e.lineno}: {e.msg}")
        except Exception as e:
            print(f"解析Python文件时出错 {file_path}: {e}")
        return self.relationships, self.symbols

    def _add_symbol(self, name: str, sym_type: str, line: int, node: ast.AST):
        """添加带文档的符号定义 (深度解析)"""
        doc = ast.get_docstring(node) or ""
        # 如果注释太长，截取重要语义片段 (如第一段)
        if len(doc) > 300:
            # 尝试按双换行符分割，取第一段
            paragraphs = doc.split('\n\n')
            if len(paragraphs[0]) < 300:
                doc = paragraphs[0]
            else:
                doc = doc[:297] + "..."
            
        scope = self.class_stack[-1] if self.class_stack else "global"
        
        # 提取 end_line
        end_line = getattr(node, 'end_lineno', line)
        
        sym = SymbolDefinition(
            symbol_id=self._make_id(name, sym_type, line),
            name=name,
            type=sym_type,
            file_path=self.current_file,
            line=line,
            scope=scope,
            docstring=doc,
            metadata={"end_line": end_line}
        )
        self.symbols.append(sym)
        return sym.symbol_id

    def _finalize_relationships(self) -> List[Relationship]:
        """聚合关系，计算权重，并进行最终过滤"""
        # (source_id, target_id, rel_type) -> [Relationship]
        agg = {}
        for rel in self.relationships:
            key = (rel.source_id, rel.target_id, rel.rel_type)
            if key not in agg:
                agg[key] = []
            agg[key].append(rel)
        
        final_rels = []
        for key, rels in agg.items():
            source_id, target_id, rel_type = key
            first_rel = rels[0]
            count = len(rels)
            
            # 权重计算逻辑
            if rel_type == RelationshipType.INHERITS:
                weight = 2.0
            elif rel_type == RelationshipType.CONTAINS:
                weight = 1.0
            elif rel_type == RelationshipType.IMPORTS:
                weight = 1.0
            elif rel_type == RelationshipType.CALLS:
                # 调用权重：log(次数 + 1)
                weight = math.log(count + 1)
            elif rel_type == RelationshipType.REFERS:
                weight = 0.5
            elif rel_type == RelationshipType.ACCESSES:
                weight = 0.3
            else:
                weight = 1.0
            
            # 更新权重
            first_rel.weight = weight
            # 如果是多次调用，在 metadata 中记录次数
            if count > 1:
                if first_rel.metadata is None: first_rel.metadata = {}
                first_rel.metadata["occurrence_count"] = count
                
            final_rels.append(first_rel)
            
        return final_rels
    
    def _collect_symbols(self, node: ast.AST):
        """收集所有符号定义 (Pass 1)"""
        if isinstance(node, ast.Module):
            module_id = self._make_id("__module__", "module", 0)
            self.symbol_table["__module__"] = module_id
            # 模块本身的文档
            self._add_symbol("__module__", "module", 0, node)
            for child in node.body:
                self._collect_symbols(child)
                
        elif isinstance(node, ast.ClassDef):
            class_id = self._add_symbol(node.name, "class", node.lineno, node)
            self.symbol_table[node.name] = class_id
            
            # 建立包含关系
            parent_id = self._get_current_container_id()
            self.relationships.append(Relationship(
                rel_type=RelationshipType.CONTAINS,
                source_id=parent_id,
                target_id=class_id,
                file_path=self.current_file,
                line=node.lineno
            ))
            
            # 处理装饰器 (REFERS)
            for dec in node.decorator_list:
                dec_name = self._extract_name(dec)
                if dec_name:
                    dec_id = self.symbol_table.get(dec_name, self._make_id(dec_name, "function", getattr(dec, 'lineno', node.lineno)))
                    self.relationships.append(Relationship(
                        rel_type=RelationshipType.REFERS,
                        source_id=class_id,
                        target_id=dec_id,
                        file_path=self.current_file,
                        line=getattr(dec, 'lineno', node.lineno),
                        metadata={"context": "decorator"}
                    ))
            
            self.class_stack.append(node.name)
            for item in node.body:
                self._collect_symbols(item)
            self.class_stack.pop()
            
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func_type = "method" if self.class_stack else "function"
            func_id = self._add_symbol(node.name, func_type, node.lineno, node)
            self.symbol_table[node.name] = func_id
            
            # 建立包含关系
            parent_id = self._get_current_container_id()
            self.relationships.append(Relationship(
                rel_type=RelationshipType.CONTAINS,
                source_id=parent_id,
                target_id=func_id,
                file_path=self.current_file,
                line=node.lineno
            ))

            # 处理装饰器 (REFERS)
            for dec in node.decorator_list:
                dec_name = self._extract_name(dec)
                if dec_name:
                    dec_id = self.symbol_table.get(dec_name, self._make_id(dec_name, "function", dec.lineno))
                    self.relationships.append(Relationship(
                        rel_type=RelationshipType.REFERS,
                        source_id=func_id,
                        target_id=dec_id,
                        file_path=self.current_file,
                        line=dec.lineno,
                        metadata={"context": "decorator"}
                    ))
            
            # 处理返回值类型提示 (REFERS)
            if node.returns:
                ret_type = self._extract_name(node.returns)
                if ret_type:
                    type_id = self.symbol_table.get(ret_type, self._make_id(ret_type, "class", node.returns.lineno))
                    self.relationships.append(Relationship(
                        rel_type=RelationshipType.REFERS,
                        source_id=func_id,
                        target_id=type_id,
                        file_path=self.current_file,
                        line=node.returns.lineno,
                        metadata={"context": "return_type"}
                    ))

            self.function_stack.append(node.name)
            # 收集参数及类型提示
            for arg in node.args.args:
                param_id = self._make_id(arg.arg, "parameter", node.lineno)
                self.symbol_table[arg.arg] = param_id
                self.relationships.append(Relationship(
                    rel_type=RelationshipType.CONTAINS,
                    source_id=func_id,
                    target_id=param_id,
                    file_path=self.current_file,
                    line=node.lineno
                ))
                if arg.annotation:
                    arg_type = self._extract_name(arg.annotation)
                    if arg_type:
                        type_id = self.symbol_table.get(arg_type, self._make_id(arg_type, "class", arg.annotation.lineno))
                        self.relationships.append(Relationship(
                            rel_type=RelationshipType.REFERS,
                            source_id=param_id,
                            target_id=type_id,
                            file_path=self.current_file,
                            line=arg.annotation.lineno,
                            metadata={"context": "param_type"}
                        ))

            for item in node.body:
                self._collect_symbols(item)
            self.function_stack.pop()
            
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            # 处理变量定义
            targets = [node.target] if isinstance(node, ast.AnnAssign) else node.targets
            for target in targets:
                for name_node in self._get_all_names(target):
                    var_name = name_node.id
                    var_id = self._make_id(var_name, "variable", node.lineno)
                    if var_name not in self.symbol_table:
                        self.symbol_table[var_name] = var_id
                        container_id = self._get_current_container_id()
                        self.relationships.append(Relationship(
                            rel_type=RelationshipType.CONTAINS,
                            source_id=container_id,
                            target_id=var_id,
                            file_path=self.current_file,
                            line=node.lineno
                        ))
            
            # AnnAssign 的类型提示
            if isinstance(node, ast.AnnAssign) and node.annotation:
                ann_type = self._extract_name(node.annotation)
                if ann_type:
                    type_id = self.symbol_table.get(ann_type, self._make_id(ann_type, "class", node.annotation.lineno))
                    # 这里假设第一个 target 是主变量
                    all_names = self._get_all_names(node.target)
                    main_var_name = all_names[0].id if all_names else None
                    if main_var_name:
                        self.relationships.append(Relationship(
                            rel_type=RelationshipType.REFERS,
                            source_id=self._make_id(main_var_name, "variable", node.lineno),
                            target_id=type_id,
                            file_path=self.current_file,
                            line=node.annotation.lineno,
                            metadata={"context": "var_type"}
                        ))

    def _get_current_container_id(self) -> str:
        """获取当前所在容器的ID"""
        if self.function_stack:
            return self._make_id(self.function_stack[-1], "method" if self.class_stack else "function")
        if self.class_stack:
            return self._make_id(self.class_stack[-1], "class")
        return self._make_id("__module__", "module")

    def _get_all_names(self, node: ast.AST) -> List[ast.Name]:
        """递归获取赋值目标中的所有名称节点"""
        names = []
        if isinstance(node, ast.Name):
            names.append(node)
        elif isinstance(node, (ast.Tuple, ast.List)):
            for elt in node.elts:
                names.extend(self._get_all_names(elt))
        elif isinstance(node, ast.Attribute):
            # 处理 self.x 形式，这里我们只关注简单的名称
            pass
        return names
    
    def _analyze_relationships(self, node: ast.AST):
        """分析类级关系：继承、导入"""
        if isinstance(node, ast.ClassDef):
            # 分析继承关系
            for base in node.bases:
                base_name = self._extract_name(base)
                if base_name:
                    class_id = self.symbol_table.get(node.name) or self._make_id(node.name, "class", node.lineno)
                    # 尝试从符号表找，找不到则创建跨文件引用ID
                    base_id = self.symbol_table.get(base_name, self._make_id(base_name, "class", getattr(base, "lineno", node.lineno)))
                    self.relationships.append(Relationship(
                        rel_type=RelationshipType.INHERITS,
                        source_id=class_id,
                        target_id=base_id,
                        file_path=self.current_file,
                        line=node.lineno,
                        metadata={"base_type": type(base).__name__}
                    ))
        
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            # 分析导入关系
            module_node = node.module if isinstance(node, ast.ImportFrom) else None
            for alias in node.names:
                imported_name = alias.name
                # 完整导入路径
                full_import = f"{module_node}.{imported_name}" if module_node else imported_name
                # 导入关系：当前模块导入目标模块/符号
                self.relationships.append(Relationship(
                    rel_type=RelationshipType.IMPORTS,
                    source_id=self._make_id("__module__", "module", 0),
                    target_id=self._make_id(full_import, "module", 0),
                    file_path=self.current_file,
                    line=node.lineno,
                    metadata={
                        "original_name": imported_name,
                        "alias": alias.asname or imported_name,
                        "import_type": "from" if module_node else "import"
                    }
                ))
        
        # 递归分析
        for child in ast.iter_child_nodes(node):
            self._analyze_relationships(child)
    
    def _analyze_function_bodies(self, node: ast.AST):
        """分析函数体内的调用和引用关系"""
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func_type = "method" if self.class_stack else "function"
            func_id = self._make_id(node.name, func_type, node.lineno)
            analyzer = FunctionBodyAnalyzer(
                current_file=self.current_file,
                current_function_id=func_id,
                symbol_table=self.symbol_table,
                relationships=self.relationships
            )
            analyzer.visit(node)
        
        # 递归遍历，确保处理嵌套函数
        for child in ast.iter_child_nodes(node):
            self._analyze_function_bodies(child)

    def _make_id(self, name: str, entity_type: str, line: int = 0) -> str:
        """生成实体唯一ID，包含行号以确保唯一性"""
        return f"{self.current_file}:{line}:{entity_type}:{name}"
    
    def _extract_name(self, node) -> str:
        """从AST节点提取名称"""
        if isinstance(node, ast.Name):
            return node.id
        elif isinstance(node, ast.Attribute):
            value_name = self._extract_name(node.value)
            return f"{value_name}.{node.attr}" if value_name else node.attr
        return ""

class FunctionBodyAnalyzer(ast.NodeVisitor):
    """分析函数体内的调用和引用关系 (Pass 3)"""
    def __init__(self, current_file: str, current_function_id: str, 
                 symbol_table: Dict, relationships: List[Relationship]):
        self.current_file = current_file
        self.current_function_id = current_function_id
        self.symbol_table = symbol_table
        self.relationships = relationships
        
    def visit_Call(self, node: ast.Call):
        """分析函数调用"""
        called_name = self._extract_full_name(node.func)
        if called_name:
            # 优先从符号表找，找不到则按函数/方法生成ID (外部库使用行号0)
            called_id = self.symbol_table.get(called_name, f"external:0:function:{called_name}")
            
            self.relationships.append(Relationship(
                rel_type=RelationshipType.CALLS,
                source_id=self.current_function_id,
                target_id=called_id,
                file_path=self.current_file,
                line=node.lineno
            ))
        self.generic_visit(node)
    
    def visit_Name(self, node: ast.Name):
        """分析名称引用"""
        if isinstance(node.ctx, ast.Load):
            name = node.id
            # 排除当前函数名本身和常见内置关键字
            if name in self.symbol_table and not self.current_function_id.endswith(f":{name}"):
                self.relationships.append(Relationship(
                    rel_type=RelationshipType.REFERS,
                    source_id=self.current_function_id,
                    target_id=self.symbol_table[name],
                    file_path=self.current_file,
                    line=node.lineno
                ))
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute):
        """分析属性访问 (e.g., self.data, obj.method)"""
        full_name = self._extract_full_name(node)
        if full_name:
            # 如果是 self.xxx，可能是对类成员的引用
            if full_name.startswith("self."):
                member_name = full_name[5:]
                # 尝试从符号表获取完整的 ID (包含正确的定义行号)
                member_id = self.symbol_table.get(member_name)
                
                if not member_id:
                    # 如果找不到定义，退而求其次生成一个基于 0 行的 ID
                    member_id = f"{self.current_file}:0:variable:{member_name}"
                
                self.relationships.append(Relationship(
                    rel_type=RelationshipType.ACCESSES,
                    source_id=self.current_function_id,
                    target_id=member_id,
                    file_path=self.current_file,
                    line=node.lineno,
                    metadata={"context": "member_access"}
                ))
            
            # 通用属性引用记录
            if full_name in self.symbol_table:
                self.relationships.append(Relationship(
                    rel_type=RelationshipType.ACCESSES,
                    source_id=self.current_function_id,
                    target_id=self.symbol_table[full_name],
                    file_path=self.current_file,
                    line=node.lineno
                ))
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import):
        # 已经在 Pass 2 处理过，这里跳过
        pass

    def visit_ImportFrom(self, node: ast.ImportFrom):
        # 已经在 Pass 2 处理过，这里跳过
        pass

    def _extract_full_name(self, node: ast.AST) -> str:
        """提取完整的引用名称 (a.b.c)"""
        if isinstance(node, ast.Name):
            return node.id
        elif isinstance(node, ast.Attribute):
            value_name = self._extract_full_name(node.value)
            if value_name:
                return f"{value_name}.{node.attr}"
            return node.attr
        elif isinstance(node, ast.Call):
            # 处理 a().b 这种形式，目前只返回属性名
            return self._extract_full_name(node.func)
        return ""

class GDScriptDeepParser:
    """GDScript深度解析，支持完整关系分析"""
    def __init__(self):
        self.current_file = ""
        self.symbol_table = {}
        self.relationships = []
        self.symbols = [] # 新增：存储带文档和行号范围的符号
        self.current_class = ""
        self.current_function = ""
        self.lines = []
        
    def _full_analyze(self, content: str, file_path: str) -> Tuple[List[Relationship], List[SymbolDefinition]]:
        """深度解析GDScript代码 (Pass 1-3)"""
        self.current_file = file_path
        self.symbol_table.clear()
        self.relationships.clear()
        self.symbols.clear()
        self.lines = content.splitlines()
        self.current_class = ""
        self.current_function = ""
        
        # 0. 提取脚本级注释 (作为 pseudo-symbol)
        self._add_symbol("__script__", "script", 0)
        
        # 1. 提取脚本主类
        self._extract_main_class()
        # 2. 扫描所有符号定义 (Pass 1: class, var, func, signal, enum, const)
        self._extract_symbols()
        # 3. 分析逻辑流与关系 (Pass 2-3: extends, calls, refers, accesses, connects, imports)
        self._analyze_logic_flow()
        # 3.5 补充详细函数调用扫描
        self._analyze_function_calls()
        
        # 4. 估算 end_line
        self._estimate_end_lines()
        
        # 5. 最终聚合与权重计算 (复用 Python 逻辑)
        return self._finalize_relationships(), self.symbols

    def _get_docstring_above(self, line_idx: int) -> str:
        """获取指定行上方的注释块作为文档说明 (深度解析专用)"""
        doc_lines = []
        
        # 如果是第 0 行，说明是获取脚本级全局注释（文件开头的注释）
        if line_idx <= 0:
            idx = 0
            while idx < len(self.lines):
                l = self.lines[idx].strip()
                if l.startswith("#"):
                    doc_lines.append(l.lstrip("#").strip())
                    idx += 1
                elif not l:
                    idx += 1
                else:
                    break
            return "\n".join(doc_lines)

        idx = line_idx - 2 # line_idx is 1-based, so line_idx-1 is current line, line_idx-2 is line above
        while idx >= 0:
            l = self.lines[idx].strip()
            if l.startswith("#"): # 修改为支持单 # 也可以作为文档，## 优先
                # 记录注释行
                comment_text = l.lstrip("#").strip()
                doc_lines.insert(0, comment_text)
                idx -= 1
            elif not l:
                idx -= 1
            else:
                break
        return "\n".join(doc_lines)

    def _add_symbol(self, name: str, sym_type: str, line: int, scope: str = "global"):
        """添加带文档的符号定义"""
        doc = self._get_docstring_above(line)
        # 如果注释太长，截取重要语义片段 (如第一段)
        if len(doc) > 300:
            # 尝试按双换行符分割，取第一段
            paragraphs = doc.split('\n\n')
            if len(paragraphs[0]) < 300:
                doc = paragraphs[0]
            else:
                doc = doc[:297] + "..."
            
        sym_id = self._make_id(name, sym_type, line)
        sym = SymbolDefinition(
            symbol_id=sym_id,
            name=name,
            type=sym_type,
            file_path=self.current_file,
            line=line,
            scope=scope,
            docstring=doc,
            metadata={}
        )
        self.symbols.append(sym)
        return sym_id

    def _estimate_end_lines(self):
        """基于下一个符号的起始行估算当前符号的结束行"""
        sorted_syms = sorted(self.symbols, key=lambda s: s.line)
        for i, sym in enumerate(sorted_syms):
            if sym.type in ["function", "class", "method", "enum"]:
                if i + 1 < len(sorted_syms):
                    sym.metadata["end_line"] = sorted_syms[i+1].line - 1
                else:
                    sym.metadata["end_line"] = len(self.lines)
            else:
                sym.metadata["end_line"] = sym.line

    def _finalize_relationships(self) -> List[Relationship]:
        """聚合关系，计算权重 (复用逻辑)"""
        agg = {}
        for rel in self.relationships:
            key = (rel.source_id, rel.target_id, rel.rel_type)
            if key not in agg:
                agg[key] = []
            agg[key].append(rel)
        
        final_rels = []
        for key, rels in agg.items():
            source_id, target_id, rel_type = key
            first_rel = rels[0]
            count = len(rels)
            
            # 权重计算逻辑 (与 Python 同步)
            if rel_type == RelationshipType.INHERITS:
                weight = 2.0
            elif rel_type == RelationshipType.CONTAINS:
                weight = 1.0
            elif rel_type == RelationshipType.IMPORTS:
                weight = 1.0
            elif rel_type == RelationshipType.CALLS:
                weight = math.log(count + 1)
            elif rel_type == RelationshipType.REFERS:
                weight = 0.5
            elif rel_type == RelationshipType.ACCESSES:
                weight = 0.3
            else:
                weight = 1.0
            
            first_rel.weight = weight
            if count > 1:
                if first_rel.metadata is None: first_rel.metadata = {}
                first_rel.metadata["occurrence_count"] = count
            final_rels.append(first_rel)
        return final_rels
    
    def _extract_main_class(self):
        """识别主类名（class_name）"""
        for i, line in enumerate(self.lines, 1):
            stripped = line.strip()
            if stripped.startswith("class_name"):
                match = re.match(r'class_name\s+(\w+)', stripped)
                if match:
                    self.current_class = match.group(1)
                    class_id = self._add_symbol(self.current_class, "class", i)
                    self.symbol_table[self.current_class] = class_id
                    # 文件包含主类
                    self.relationships.append(Relationship(
                        rel_type=RelationshipType.CONTAINS,
                        source_id=self._make_id("__file__", "file", 0),
                        target_id=class_id,
                        file_path=self.current_file,
                        line=i
                    ))
                break

    def _extract_symbols(self):
        """扫描所有显式定义的符号 (变量, 函数, 信号, 枚举, 常量, 内部类)"""
        file_id = self._make_id("__file__", "file", 0)
        container_id = self.symbol_table.get(self.current_class, file_id) if self.current_class else file_id
        
        for i, line in enumerate(self.lines, 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"): continue
            
            # 1. 变量 (var/onready var/export var)
            var_match = re.match(r'^(?:@?\w+\s+)*var\s+(\w+)(?:\s*:\s*(\w+))?', stripped)
            if var_match:
                name = var_match.group(1)
                type_hint = var_match.group(2)
                var_id = self._add_symbol(name, "variable", i, self.current_class or "global")
                self.symbol_table[name] = var_id
                self.relationships.append(Relationship(
                    rel_type=RelationshipType.CONTAINS,
                    source_id=container_id,
                    target_id=var_id,
                    file_path=self.current_file,
                    line=i
                ))
                if type_hint:
                    self._add_refers_relation(var_id, type_hint, i, "type_hint")
                continue

            # 2. 函数 (func/static func)
            func_match = re.match(r'^(?:static\s+)?func\s+(\w+)\s*\(([^)]*)\)', stripped)
            if func_match:
                name = func_match.group(1)
                params_str = func_match.group(2)
                func_id = self._add_symbol(name, "function", i, self.current_class or "global")
                self.symbol_table[name] = func_id
                self.relationships.append(Relationship(
                    rel_type=RelationshipType.CONTAINS,
                    source_id=container_id,
                    target_id=func_id,
                    file_path=self.current_file,
                    line=i
                ))
                # 使用更健壮的参数解析
                if params_str.strip():
                    params = self._parse_parameters(params_str)
                    for p_name, p_type in params:
                        p_id = self._make_id(p_name, "parameter", i)
                        self.symbol_table[p_name] = p_id
                        self.relationships.append(Relationship(
                            rel_type=RelationshipType.CONTAINS,
                            source_id=func_id,
                            target_id=p_id,
                            file_path=self.current_file,
                            line=i
                        ))
                        if p_type and p_type != "any":
                            self._add_refers_relation(p_id, p_type, i, "param_type")
                continue

            # 3. 信号 (signal)
            sig_match = re.match(r'^signal\s+(\w+)', stripped)
            if sig_match:
                name = sig_match.group(1)
                sig_id = self._add_symbol(name, "signal", i, self.current_class or "global")
                self.symbol_table[name] = sig_id
                self.relationships.append(Relationship(
                    rel_type=RelationshipType.CONTAINS,
                    source_id=container_id,
                    target_id=sig_id,
                    file_path=self.current_file,
                    line=i
                ))
                continue

            # 4. 枚举 (enum)
            enum_match = re.match(r'^enum\s+(\w+)?\s*\{', stripped)
            if enum_match:
                name = enum_match.group(1) or f"AnonymousEnum_{i}"
                enum_id = self._add_symbol(name, "enum", i, self.current_class or "global")
                self.symbol_table[name] = enum_id
                self.relationships.append(Relationship(
                    rel_type=RelationshipType.CONTAINS,
                    source_id=container_id,
                    target_id=enum_id,
                    file_path=self.current_file,
                    line=i
                ))
                continue

            # 5. 常量 (const)
            const_match = re.match(r'^const\s+(\w+)', stripped)
            if const_match:
                name = const_match.group(1)
                const_id = self._add_symbol(name, "variable", i, self.current_class or "global") # 常量视为特殊变量
                self.symbol_table[name] = const_id
                self.relationships.append(Relationship(
                    rel_type=RelationshipType.CONTAINS,
                    source_id=container_id,
                    target_id=const_id,
                    file_path=self.current_file,
                    line=i,
                    metadata={"is_constant": True}
                ))
                continue

            # 6. 内部类 (class)
            class_match = re.match(r'^class\s+(\w+)', stripped)
            if class_match:
                name = class_match.group(1)
                inner_class_id = self._add_symbol(name, "class", i, self.current_class or "global")
                self.symbol_table[name] = inner_class_id
                self.relationships.append(Relationship(
                    rel_type=RelationshipType.CONTAINS,
                    source_id=container_id,
                    target_id=inner_class_id,
                    file_path=self.current_file,
                    line=i
                ))
                continue

    def _analyze_logic_flow(self):
        """分析代码块内部逻辑：继承、调用、引用、信号发射、节点访问、单例调用、导入、信号连接"""
        current_func_id = None
        container_id = self.symbol_table.get(self.current_class, self._make_id("__file__", "file", 0))
        
        for i, line in enumerate(self.lines, 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"): continue
            
            # 1. 继承 (extends)
            extends_match = re.match(r'^extends\s+([\w./"\' ]+)', stripped)
            if extends_match:
                base = extends_match.group(1).strip().replace('"', '').replace("'", "")
                self.relationships.append(Relationship(
                    rel_type=RelationshipType.INHERITS,
                    source_id=container_id,
                    target_id=self.symbol_table.get(base, f"external:0:class:{base}"),
                    file_path=self.current_file,
                    line=i
                ))
                continue

            # 2. 跟踪函数上下文
            func_match = re.match(r'^(?:static\s+)?func\s+(\w+)', stripped)
            if func_match:
                self.current_function = func_match.group(1)
                current_func_id = self.symbol_table.get(self.current_function, self._make_id(self.current_function, "function", i))
                continue
            
            # 3. 导入关系 (load, preload)
            if "load(" in stripped or "preload(" in stripped:
                self._parse_load_statement(stripped, i)
                
            # 4. 信号连接 (connect)
            if ".connect(" in stripped or "connect(" in stripped:
                self._parse_signal_connection(stripped, i)

            # 5. 函数体内的逻辑分析
            if current_func_id:
                # 5.1 节点访问 ($NodePath 或 get_node)
                node_access_matches = re.findall(r'\$(\w+(?:/\w+)*)|get_node\s*\(\s*["\']([^"\']+)["\']\s*\)', stripped)
                for node_path_match in node_access_matches:
                    node_path = node_path_match[0] or node_path_match[1]
                    self.relationships.append(Relationship(
                        rel_type=RelationshipType.REFERS,
                        source_id=current_func_id,
                        target_id=f"node:{node_path}",
                        file_path=self.current_file,
                        line=i,
                        metadata={"context": "node_access"}
                    ))

                # 5.2 单例/类静态调用 (Singleton.method 或 Class.method)
                singleton_matches = re.findall(r'\b([A-Z]\w*)\.(\w+)\s*\(', stripped)
                for singleton_name, method_name in singleton_matches:
                    if singleton_name in ["Input", "JSON", "Engine", "OS", "Geometry2D", "Geometry3D"]: 
                        target_id = f"engine:class:{singleton_name}"
                    else:
                        target_id = f"singleton:{singleton_name}"
                    
                    self.relationships.append(Relationship(
                        rel_type=RelationshipType.CALLS,
                        source_id=current_func_id,
                        target_id=f"{target_id}:{method_name}",
                        file_path=self.current_file,
                        line=i,
                        metadata={"context": "singleton_call"}
                    ))

                # 5.3 EventBus / 跨对象信号发射 (Object.signal.emit)
                event_bus_matches = re.findall(r'\b([A-Z]\w*)\.(\w+)\.emit\s*\(', stripped)
                for bus_name, signal_name in event_bus_matches:
                    self.relationships.append(Relationship(
                        rel_type=RelationshipType.CALLS,
                        source_id=current_func_id,
                        target_id=f"singleton:{bus_name}:signal:{signal_name}",
                        file_path=self.current_file,
                        line=i,
                        metadata={"context": "event_bus_publish"}
                    ))

                # 5.4 本地信号发射: signal_name.emit(...) 或 emit_signal("name")
                self._parse_signal_emission(stripped, i)
                
                # 5.5 常规函数调用: func_name(...)
                calls = re.findall(r'(?<!\.)\b(\w+)\b\s*\(', stripped)
                for called in calls:
                    if called in ["if", "for", "while", "return", "match", "emit", "emit_signal", "connect", "get_node"]: continue
                    if called not in self.symbol_table:
                        target_id = f"external:0:function:{called}"
                    else:
                        target_id = self.symbol_table[called]
                        
                    self.relationships.append(Relationship(
                        rel_type=RelationshipType.CALLS,
                        source_id=current_func_id,
                        target_id=target_id,
                        file_path=self.current_file,
                        line=i
                    ))
                
                # 5.6 变量引用
                refs = re.findall(r'(?<![\.\$])\b([a-zA-Z_]\w*)\b(?!\()', stripped)
                for ref_name in refs:
                    if ref_name in ["var", "func", "extends", "self", "static", "onready", "export", "signal", "enum"]: continue
                    if ref_name in self.symbol_table and not current_func_id.endswith(f":{ref_name}"):
                        self.relationships.append(Relationship(
                            rel_type=RelationshipType.REFERS,
                            source_id=current_func_id,
                            target_id=self.symbol_table[ref_name],
                            file_path=self.current_file,
                            line=i,
                            weight=0.5
                        ))
                
                # 5.7 属性访问 (e.g., self.data, obj.property)
                attrs = re.findall(r'\b(\w+)\.(\w+)\b(?!\()', stripped)
                for obj_name, attr_name in attrs:
                    if obj_name == "self":
                        target_id = self.symbol_table.get(attr_name, self._make_id(attr_name, "variable", 0))
                        self.relationships.append(Relationship(
                            rel_type=RelationshipType.ACCESSES,
                            source_id=current_func_id,
                            target_id=target_id,
                            file_path=self.current_file,
                            line=i,
                            weight=0.3
                        ))
                    elif obj_name[0].isupper():
                        self.relationships.append(Relationship(
                            rel_type=RelationshipType.ACCESSES,
                            source_id=current_func_id,
                            target_id=f"singleton:{obj_name}:variable:{attr_name}",
                            file_path=self.current_file,
                            line=i,
                            weight=0.3
                        ))

    def _add_refers_relation(self, source_id: str, target_name: str, line: int, context: str):
        target_id = self.symbol_table.get(target_name, f"external:0:class:{target_name}")
        self.relationships.append(Relationship(
            rel_type=RelationshipType.REFERS,
            source_id=source_id,
            target_id=target_id,
            file_path=self.current_file,
            line=line,
            metadata={"context": context}
        ))

    def _make_id(self, name: str, entity_type: str, line: int = 0) -> str:
        return f"{self.current_file}:{line}:{entity_type}:{name}"
    
    def _parse_parameters(self, params_str: str) -> List[Tuple[str, str]]:
        """解析参数列表"""
        params = []
        # 简单分割，处理: type和= default
        param_items = [p.strip() for p in params_str.split(",") if p.strip()]
        for item in param_items:
            # 分割参数名和类型/默认值
            if ":" in item:
                name_part, rest = item.split(":", 1)
                param_name = name_part.strip()
                # 提取类型（可能包含默认值）
                type_part = rest.strip()
                if "=" in type_part:
                    type_name = type_part.split("=")[0].strip()
                else:
                    type_name = type_part
            else:
                # 无类型注解
                if "=" in item:
                    param_name = item.split("=")[0].strip()
                    type_name = "any"
                else:
                    param_name = item
                    type_name = "any"
            params.append((param_name, type_name))
        return params
    
    def _parse_load_statement(self, line_content: str, line: int):
        """解析load/preload语句"""
        # 匹配: load("res://path/to/scene.tscn")
        # 匹配: preload("res://path/to/script.gd")
        pattern = r'(?:load|preload)\s*\(\s*["\']([^"\']+)["\']'
        match = re.search(pattern, line_content)
        if match:
            resource_path = match.group(1)
            # 提取资源名（文件名不带扩展名）
            import_name = Path(resource_path).stem
            # 导入关系
            self.relationships.append(Relationship(
                rel_type=RelationshipType.IMPORTS,
                source_id=self._make_id("__file__", "file", 0),
                target_id=self._make_id(import_name, "resource", 0),
                file_path=self.current_file,
                line=line,
                metadata={"resource_path": resource_path}
            ))
    
    def _parse_signal_connection(self, line_content: str, line: int):
        """解析信号连接 (Godot 3 & 4 风格)"""
        # 1. 现代风格: Object.signal.connect(target_function)
        pattern1 = r'\b(?:([A-Z]\w*)\.)?(\w+)\.connect\s*\(\s*([\w\.]+)'
        match1 = re.search(pattern1, line_content)
        if match1:
            bus_name = match1.group(1)
            signal_name = match1.group(2)
            target_func = match1.group(3)
            
            if bus_name:
                source_id = f"singleton:{bus_name}:signal:{signal_name}"
            else:
                source_id = self.symbol_table.get(signal_name, f"external:0:signal:{signal_name}")
                
            self.relationships.append(Relationship(
                rel_type=RelationshipType.REFERS,
                source_id=source_id,
                target_id=self.symbol_table.get(target_func, f"external:0:function:{target_func}"),
                file_path=self.current_file,
                line=line,
                metadata={"context": "signal_connection", "bus": bus_name}
            ))
            return

        # 2. 传统/底层风格: connect("signal", target, "method") 或 connect("signal", callable)
        pattern2 = r'connect\s*\(\s*["\'](\w+)["\']\s*,\s*([\w\.]+)(?:\s*,\s*["\'](\w+)["\']\s*)?'
        match2 = re.search(pattern2, line_content)
        if match2:
            signal_name = match2.group(1)
            target_obj_or_callable = match2.group(2)
            target_method = match2.group(3)
            
            source_id = self.symbol_table.get(signal_name, f"external:0:signal:{signal_name}")
            
            # 如果提供了 target_method，则是 Godot 3 风格
            if target_method:
                target_id = self.symbol_table.get(target_method, f"external:0:function:{target_method}")
            else:
                # 否则可能是 Godot 4 的 Callable 或变量
                target_id = self.symbol_table.get(target_obj_or_callable, f"external:0:variable:{target_obj_or_callable}")
                
            self.relationships.append(Relationship(
                rel_type=RelationshipType.REFERS,
                source_id=source_id,
                target_id=target_id,
                file_path=self.current_file,
                line=line,
                metadata={"context": "signal_connection_legacy", "target": target_obj_or_callable}
            ))

    def _analyze_function_calls(self):
        """分析函数体内的函数调用 (备用/详细扫描)"""
        # 构建函数调用正则表达式
        # 匹配: function_name(arg1, arg2)
        # 排除: if, while, for, func等关键词
        call_pattern = re.compile(
            r'\b(?!if|while|for|func|class|extends|signal|var|const|return|break|continue|pass|yield|await|match)\b(\w+)\s*\('
        )
        current_func = None
        in_func_body = False
        brace_count = 0
        for i, line in enumerate(self.lines, 1):
            stripped = line.strip()
            # 检测函数开始/结束
            if stripped.startswith("func"):
                match = re.match(r'(?:static\s+)?func\s+(\w+)', stripped)
                if match:
                    current_func = match.group(1)
                    in_func_body = True
                    brace_count = 0
                    # 查找函数体开始（第一个冒号）
                    if ":" in stripped:
                        # 单行函数定义
                        pass
                    else:
                        # 多行函数定义，等待冒号
                        continue
            # 如果不在函数体内，跳过
            if not in_func_body:
                continue
            
            # 在函数体内，分析调用
            if current_func and current_func in self.symbol_table:
                # 查找所有函数调用
                for match in call_pattern.finditer(line):
                    called_func = match.group(1)
                    # 排除self.、super.等前缀
                    if line[match.start()-5:match.start()].endswith("."):
                        continue
                    if called_func in self.symbol_table and called_func != current_func:
                        # 添加调用关系
                        self.relationships.append(Relationship(
                            rel_type=RelationshipType.CALLS,
                            source_id=self.symbol_table[current_func],
                            target_id=self.symbol_table[called_func],
                            file_path=self.current_file,
                            line=i,
                            weight=1.0 # 初始权重，后续会被 _finalize_relationships 重新计算
                        ))

    def _parse_signal_emission(self, line_content: str, line: int):
        """解析信号发射"""
        # 两种形式：
        # 1. signal_name.emit(args)
        # 2. emit_signal("signal_name", args)
        pattern1 = r'(\w+)\.emit\s*\('
        pattern2 = r'emit_signal\s*\(\s*["\'](\w+)["\']'
        for pattern in [pattern1, pattern2]:
            match = re.search(pattern, line_content)
            if match:
                signal_name = match.group(1)
                if signal_name in self.symbol_table:
                    # 找到调用者（当前函数）
                    if self.current_function:
                        self.relationships.append(Relationship(
                            rel_type=RelationshipType.CALLS,
                            source_id=self.symbol_table[self.current_function],
                            target_id=self.symbol_table[signal_name],
                            file_path=self.current_file,
                            line=line,
                            metadata={"context": "signal_emission"}
                        ))
                    break

class DeepParserAdapter:
    """深度解析适配器：将深度AST解析器结果转换为你的格式"""
    @staticmethod
    def enhance_with_deep_analysis(file_path: Path, quick_result: Dict) -> Dict:
        """
        用深度解析增强快速解析结果
        返回格式与你的解析器完全兼容
        """
        try:
            # 运行深度解析器
            content = file_path.read_text(encoding='utf-8', errors='ignore')
            if file_path.suffix == '.py':
                analyzer = PythonAstDeepParser()
                deep_relationships, deep_symbols = analyzer._full_analyze(content, str(file_path))
            elif file_path.suffix == '.gd':
                parser = GDScriptDeepParser()
                deep_relationships, deep_symbols = parser._full_analyze(content, str(file_path))
            else:
                return quick_result
            # 转换深度关系为你的格式，并确保 Enum 被序列化为字符串
            enhanced_rels = []
            for rel in deep_relationships:
                enhanced_rels.append({
                    "rel_type": rel.rel_type.value if hasattr(rel.rel_type, 'value') else rel.rel_type,
                    "source_id": rel.source_id,
                    "target_id": rel.target_id,
                    "file_path": rel.file_path,
                    "line": rel.line,
                    "weight": rel.weight,
                    "metadata": {
                        **(rel.metadata or {}),
                        "source": "deep_parser",
                        "timestamp": time.time()
                    }
                })
            
            # 合并关系（深度覆盖快速）
            merged_relationships = DeepParserAdapter._merge_relationships(
                quick_result["relationships"], 
                enhanced_rels
            )

            # 合并符号 (深度解析带有 docstring 和 line range)
            merged_symbols = DeepParserAdapter._merge_symbols(
                quick_result.get("symbols", []),
                deep_symbols
            )

            # 返回增强结果
            return {
                **quick_result,
                "symbols": merged_symbols,
                "relationships": merged_relationships,
                "metadata": {
                    **quick_result.get("metadata", {}),
                    "parser_mode": "deep_enhanced",
                    "deep_relationships_count": len(enhanced_rels),
                    "deep_symbols_count": len(deep_symbols),
                    "merge_timestamp": time.time()
                }
            }
        except Exception as e:
            print(f"深度解析失败 {file_path}: {e}")
            return quick_result  # 失败时返回原结果
    
    @staticmethod
    def _merge_symbols(quick_syms: List[Any], deep_syms: List[SymbolDefinition]) -> List[Any]:
        """合并符号列表，深度解析优先"""
        # 使用 symbol_id 作为唯一标识
        # 注意：quick_syms 是 dict 列表，deep_syms 是 SymbolDefinition 对象列表
        merged_map = {}
        
        # 先存快速解析的
        for sym in quick_syms:
            sid = sym.get("symbol_id") or f"{sym.get('file_path')}:{sym.get('line')}:{sym.get('type')}:{sym.get('name')}"
            merged_map[sid] = sym
            
        # 深度解析覆盖快速解析
        for sym in deep_syms:
            # 转换为 dict 格式以保持一致
            sym_dict = {
                "symbol_id": sym.symbol_id,
                "name": sym.name,
                "type": sym.type,
                "file_path": sym.file_path,
                "line": sym.line,
                "scope": sym.scope,
                "docstring": sym.docstring,
                "metadata": sym.metadata or {}
            }
            merged_map[sym.symbol_id] = sym_dict
            
        return list(merged_map.values())

    @staticmethod
    def _merge_relationships(quick_rels: List[Dict], deep_rels: List[Dict]) -> List[Dict]:
        """合并关系列表，深度解析优先"""
        # 使用 (source, target, type) 作为唯一标识
        seen = set()
        merged = []
        
        # 先添加深度解析结果
        for rel in deep_rels:
            key = (rel["source_id"], rel["target_id"], rel["rel_type"])
            if key not in seen:
                merged.append(rel)
                seen.add(key)
        
        # 再添加快速解析中不存在的关系
        for rel in quick_rels:
            key = (rel["source_id"], rel["target_id"], rel["rel_type"])
            if key not in seen:
                merged.append(rel)
                seen.add(key)
                
        return merged

class DualModeParser:
    """双模式解析器：快速模式 + 深度增强"""
    def __init__(self):
        self.quick_parser = FastCodeParser()  
        self.deep_adapter = DeepParserAdapter()
        self.cache = {}  # 文件路径 -> 解析结果
        
    def parse_file(self, file_path: Path, mode: str = "quick") -> Dict:
        """
        双模式解析
        mode: "quick" | "deep" | "auto"
        """
        cache_key = f"{file_path}_{mode}_{self._file_signature(file_path)}"
        if cache_key in self.cache:
            return self.cache[cache_key]
        # 总是先运行快速解析
        quick_result = self.quick_parser.parse_file(file_path)
        if mode == "quick":
            result = quick_result
        elif mode == "deep":
            # 深度模式：用深度解析增强
            result = self.deep_adapter.enhance_with_deep_analysis(file_path, quick_result)
        elif mode == "auto":
            # 自动模式：大文件用深度，小文件用快速
            if self._should_use_deep(file_path):
                result = self.deep_adapter.enhance_with_deep_analysis(file_path, quick_result)
            else:
                result = quick_result
        # 缓存结果
        self.cache[cache_key] = result
        return result
    
    def _should_use_deep(self, file_path: Path) -> bool:
        """根据你的业务逻辑决定是否用深度解析"""
        # 示例：大文件、核心文件、最近修改的文件用深度
        stats = file_path.stat()
        return (
            stats.st_size > 5000 or  # 大于5KB
            "core" in str(file_path) or  # 包含"core"关键词
            (time.time() - stats.st_mtime) < 86400  # 24小时内修改过
        )
    
    def _file_signature(self, file_path: Path) -> str:
        """生成文件签名，用于缓存校验"""
        stats = file_path.stat()
        return f"{stats.st_mtime}_{stats.st_size}"
