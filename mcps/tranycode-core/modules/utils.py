import os
import re
import hashlib
from typing import List, Dict, Any, Optional, Union
from pathlib import Path

def get_rel_path(path_str: Union[str, Path], root_path: Union[str, Path]) -> str:
    """获取相对路径，优化显示"""
    if not path_str or str(path_str) == "None" or str(path_str) == "external":
        return str(path_str)
    
    path_str = str(path_str).replace('\\', '/')
    root_path = str(root_path).replace('\\', '/')
    
    # 优先处理 Godot 特有的 res:// 路径
    if "res://" in path_str:
        return path_str.replace("res://", "").lstrip("/")
    
    if path_str.startswith(root_path) and root_path:
        rel = os.path.relpath(path_str, root_path).replace('\\', '/')
        return rel
    
    # [GODOT OPTIMIZATION] 处理 Godot 常见的 /root/ 路径引用
    if path_str.startswith("/root/"):
        return path_str.split("/")[-1]
        
    return path_str

def sanitize_id(nid: Any, root_path: Optional[str] = None) -> str:
    """为 Mermaid/图表准备合法的 ID，确保唯一且尽量简短"""
    sid = str(nid)
    
    # 1. 处理路径
    if root_path and ":" in sid and ("\\" in sid or "/" in sid):
        parts = sid.split(':')
        if len(parts) > 0:
            potential_path = parts[0]
            if os.path.isabs(potential_path):
                rel_path = get_rel_path(potential_path, root_path)
                sid = sid.replace(potential_path, rel_path)

    # 只保留字母、数字和下划线
    sid = re.sub(r'[^a-zA-Z0-9_]', '_', sid)
    
    # 2. 尝试提取核心名称（即使长度不长，也清理魔法标记）
    # 常见格式：..._function_name, ..._class_name, ..._variable_name, ...:name
    
    # 优先匹配明确的标记
    markers = [
        '_static_variable_', '_function_', '_variable_', '_constant_', 
        '_component_', '_module_', '_signal_', '_class_', '_enum_',
        '_func_', '_var_', '_cls_'
    ]
    
    for marker in markers:
        if marker in sid:
            # 尝试提取名称部分
            parts = sid.split(marker)
            name_part = parts[-1]
            
            # 尝试提取上下文（如文件名），增加可读性并减少冲突
            context_part = ""
            if len(parts) > 1:
                # 从前面的部分提取最后一个有意义的段落（通常是文件名）
                prefix_parts = [p for p in parts[0].split('_') if p and not p.isdigit()]
                if prefix_parts:
                    # 排除常见的路径前缀
                    for p in reversed(prefix_parts):
                        if len(p) > 3 and p.lower() not in ['scripts', 'battle', 'logic', 'gd', 'py']:
                            context_part = p
                            break
            
            # 进一步清理可能存在的数字/符号前缀
            if '_' in name_part and any(c.isdigit() for c in name_part.split('_')[0]):
                sub_parts = name_part.split('_')
                for i, p in enumerate(sub_parts):
                    if not any(c.isdigit() for c in p):
                        name_part = '_'.join(sub_parts[i:])
                        break
            
            # 去除首尾下划线
            name_part = name_part.strip('_')
            if name_part:
                if context_part and context_part.lower() != name_part.lower():
                    # 组合文件名和函数名，如 BattleSystem_place_unit
                    combined = f"{context_part}_{name_part}"[:30]
                    return f"n_{combined}"
                return f"n_{name_part[:30]}"

    # 3. 如果太长且没找到标记，使用哈希缩减
    if len(sid) > 40:
        h = hashlib.md5(str(nid).encode()).hexdigest()[:6]
        
        # 尝试根据常见的命名分隔符取最后一段
        parts = [p for p in sid.split('_') if p]
        if parts:
            result_parts = []
            # 从后往前找最多两段
            for i in range(len(parts)-1, -1, -1):
                p = parts[i]
                if not p.isdigit() and len(p) >= 2:
                    result_parts.insert(0, p)
                if len(result_parts) >= 2:
                    break
            
            if result_parts:
                name_part = '_'.join(result_parts)
                return f"n_{h}_{name_part[:25]}"
            
            return f"n_{h}_{parts[-1][:25]}"
        
        return f"n_{h}"
        
    return f"n_{sid}"

def get_clean_display_name(nid: str, data: Dict) -> str:
    """从节点数据中提取人类友好的显示名称"""
    name = data.get('name', 'unknown')
    if name and name != 'unknown' and not name.startswith('__'):
        return name
        
    # 如果名字是 unknown，尝试从 ID 中解析
    sid = str(nid)
    
    # 1. 尝试从标准冒号分隔的 ID 中解析 (path:line:type:name)
    if ":" in sid:
        parts = sid.split(':')
        if len(parts) >= 4:
            return parts[3]
        return parts[-1]
    
    # 2. 尝试从带标记的 ID 中解析 (如 _function_name)
    markers = [
        '_static_variable_', '_function_', '_variable_', '_constant_', 
        '_component_', '_module_', '_signal_', '_class_', '_enum_',
        '_func_', '_var_', '_cls_'
    ]
    for marker in markers:
        if marker in sid:
            name_part = sid.split(marker)[-1].strip('_')
            # 清理可能的数字前缀
            if '_' in name_part and any(c.isdigit() for c in name_part.split('_')[0]):
                sub_parts = name_part.split('_')
                for i, p in enumerate(sub_parts):
                    if not any(c.isdigit() for c in p):
                        name_part = '_'.join(sub_parts[i:])
                        break
            if name_part:
                return name_part

    # 3. 处理路径 ID
    if sid.endswith('.gd') or sid.endswith('.py'):
        return os.path.basename(sid)
        
    return name

def compact_code(code: str, max_line_length: int = 120) -> str:
    """
    压缩代码：合并短行、变量声明，去除空行，同时保留语义结构。
    """
    # 统一缩进：Tab 转 4 空格
    lines = [l.replace('\t', '    ') for l in code.splitlines()]
    # 移除空行
    lines = [l for l in lines if l.strip()]
    if not lines: return ""
    
    # 去除公共缩进
    non_empty = [l for l in lines if l.strip()]
    if non_empty:
        min_indent = min(len(l) - len(l.lstrip()) for l in non_empty)
        if min_indent > 0:
            lines = [l[min_indent:] if len(l) >= min_indent else l.lstrip() for l in lines]
    
    merged_lines = []
    if not lines: return ""
    
    current_line = lines[0]
    
    for next_line in lines[1:]:
        curr_strip = current_line.strip()
        next_strip = next_line.strip()
        merged = False
        
        curr_indent = len(current_line) - len(current_line.lstrip())
        next_indent = len(next_line) - len(next_line.lstrip())
        
        # 简单合并规则
        if (curr_indent == next_indent and 
            (curr_strip.startswith(('var ', 'const ')) and next_strip.startswith(('var ', 'const '))) and
            len(current_line) + len(next_strip) < max_line_length):
            current_line += "; " + next_strip
            merged = True
            
        if not merged:
            merged_lines.append(current_line)
            current_line = next_line
            
    merged_lines.append(current_line)
    return "\n".join(merged_lines)

def make_entity_id(name: str, entity_type: str, file_path: str, line: int = 0) -> str:
    """创建标准化的实体 ID: path:line:type:name"""
    return f"{file_path}:{line}:{entity_type}:{name}"

def infer_entity_type(nid: str, name: str, data: Dict) -> str:
    """智能推断节点类型"""
    etype = data.get('type', 'unknown')
    if etype != 'unknown':
        return etype
        
    # 从 ID 推断
    sid = str(nid).lower()
    if ":class:" in sid: return "class"
    if ":function:" in sid or ":method:" in sid or ":func:" in sid: return "function"
    if ":variable:" in sid or ":static_variable:" in sid or ":var:" in sid: return "variable"
    if ":signal:" in sid: return "signal"
    
    # 从名称推断
    if name.endswith('.gd') or name.endswith('.py'): return "module"
    if name.isupper() and len(name) > 2: return "constant"
    if name.startswith('_on_'): return "event_handler"
    if name.startswith('_') and '(' in name: return "method"
    
    return "entity"

class CodePatterns:
    """共享的代码模式正则"""
    GD_FUNC = re.compile(r'func\s+(\w+)')
    GD_SIGNAL = re.compile(r'signal\s+(\w+)')
    GD_EXPORT = re.compile(r'@export\s+var\s+(\w+)')
    GD_CLASS = re.compile(r'class_name\s+(\w+)')
    GD_VAR = re.compile(r'var\s+(\w+)')
    
    PY_FUNC = re.compile(r'def\s+(\w+)')
    PY_CLASS = re.compile(r'class\s+(\w+)')
    PY_VAR = re.compile(r'^(\w+)\s*=', re.MULTILINE)
    
    # 提取通用的符号
    @staticmethod
    def extract_symbols(content: str, suffix: str) -> Dict[str, List[str]]:
        results = {"functions": [], "classes": [], "signals": [], "exports": [], "variables": []}
        if suffix == '.gd':
            results["functions"] = CodePatterns.GD_FUNC.findall(content)
            results["signals"] = CodePatterns.GD_SIGNAL.findall(content)
            results["exports"] = CodePatterns.GD_EXPORT.findall(content)
            results["classes"] = CodePatterns.GD_CLASS.findall(content)
            results["variables"] = CodePatterns.GD_VAR.findall(content)
        elif suffix == '.py':
            results["functions"] = CodePatterns.PY_FUNC.findall(content)
            results["classes"] = CodePatterns.PY_CLASS.findall(content)
            results["variables"] = CodePatterns.PY_VAR.findall(content)
        return results

def get_docstring_from_lines(lines: List[str], start_idx: int, comment_char: str = '#') -> str:
    """从指定行向上寻找连续的注释作为文档字符串"""
    doc_lines = []
    curr = start_idx
    while curr >= 0:
        line = lines[curr].strip()
        if line.startswith(comment_char):
            doc_lines.append(line.lstrip(comment_char).strip())
            curr -= 1
        elif not line: # 跳过空行继续向上找
            curr -= 1
        else:
            break
    return "\n".join(reversed(doc_lines)) if doc_lines else ""
