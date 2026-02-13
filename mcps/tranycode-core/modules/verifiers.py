import re
import ast
from pathlib import Path
from typing import List, Dict, Any, Optional
from .utils import get_rel_path, CodePatterns

# 延迟导入以避免循环依赖或路径问题
def get_bridge():
    from .bridge import GodotLiveBridge
    return GodotLiveBridge

class CodeGuard:
    """[GUARD] 负责基础语法和风格校验"""
    
    @staticmethod
    def verify_syntax(file_path: Path, new_content: str) -> Dict[str, Any]:
        """[GUARD] 极速语法校验 + Godot 影子编译 + 方案审批校验"""
        # [PLAN-FIRST] 方案审批校验
        from .state import task_manager
        plan_approved = task_manager.state.get("plan_approved", False)
        workflow_mode = task_manager.state.get("workflow_mode", "normal")
        
        # 允许修改非核心代码（如 .trany 内部工具）
        is_trany_internal = ".trany" in str(file_path)
        
        # 仅在 'plan_first' 或 'full_suite' 模式下强制要求审批
        if workflow_mode in ("plan_first", "full_suite"):
            if not plan_approved and not is_trany_internal:
                return {
                    "is_valid": False, 
                    "errors": [f"🚫 [{workflow_mode} 模式] 当前开发方案尚未获得批准。请先调用 manage_experiment(action='approve') 以解锁代码修改权限。"]
                }

        suffix = file_path.suffix.lower()
        errors = []
        
        lines = new_content.splitlines()
        stack = []
        brackets = {'(': ')', '[': ']', '{': '}'}
        for i, line in enumerate(lines, 1):
            # 仅检查前导缩进部分的混合使用
            leading_whitespace = line[:len(line) - len(line.lstrip())]
            if ' ' in leading_whitespace and '\t' in leading_whitespace:
                errors.append(f"第 {i} 行: 混合使用了空格和制表符(Tabs)。")
            for char in line:
                if char in brackets.keys(): stack.append((char, i))
                elif char in brackets.values():
                    if not stack:
                        errors.append(f"第 {i} 行: 发现多余的关闭括号 '{char}'。")
                    else:
                        opening_char, opening_line = stack.pop()
                        if brackets[opening_char] != char:
                            errors.append(f"第 {i} 行: 括号不匹配。预期是 '{brackets[opening_char]}'，但实际是 '{char}' (对应第 {opening_line} 行的 '{opening_char}')。")

        if stack:
            for char, line in stack:
                errors.append(f"第 {line} 行: 括号 '{char}' 未关闭。")

        if suffix == '.py':
            try:
                ast.parse(new_content)
            except SyntaxError as e:
                errors.append(f"Python 语法错误 (行 {e.lineno}): {e.msg}")
        elif suffix == '.gd':
            bridge = get_bridge()
            resp = bridge.send_command({"command": "validate_script", "content": new_content})
            if "error" in resp:
                # 检查是否为 Godot 4 环境下的旧版 connect 语法
                if ".connect(" in new_content and not re.search(r'\.connect\(.*?(?:Callable|func)', new_content):
                    errors.append("检测到可能的 Godot 3 旧版 connect 语法，建议升级为 Godot 4 语法。")
            elif not resp.get("is_valid"):
                errors.append(f"Godot 编译器错误: {resp.get('msg')}")
        
        return {"is_valid": len(errors) == 0, "errors": errors}

    @staticmethod
    def audit_project_style(file_path: Path, content: str) -> List[str]:
        """[GUARD] 代码风格审计，返回建议列表"""
        suffix = file_path.suffix.lower()
        violations = []
        
        # 1. 基础规范 (Tab/Space)
        lines = content.splitlines()
        for i, line in enumerate(lines, 1):
            leading_whitespace = line[:len(line) - len(line.lstrip())]
            if ' ' in leading_whitespace and '\t' in leading_whitespace:
                violations.append(f"第 {i} 行: 混合使用了空格和制表符(Tabs)。")
        
        # 2. 命名规范
        from .utils import CodePatterns
        symbols = CodePatterns.extract_symbols(content, suffix)
        
        # 变量命名规范 (snake_case)
        for var in symbols.get("variables", []):
            if any(c.isupper() for c in var) and not var.isupper():
                violations.append(f"变量 `{var}` 建议使用 snake_case。")
        
        # 类名规范 (PascalCase)
        for cls in symbols.get("classes", []):
            if cls[0].islower() or '_' in cls:
                violations.append(f"类名 `{cls}` 建议使用 PascalCase。")
                
        # 3. 魔数检查
        magic_numbers = re.findall(r'=\s*(\d{2,})', content)
        if len(magic_numbers) > 5:
            violations.append(f"检测到大量魔数 ({', '.join(magic_numbers[:3])}...)，建议定义为常量。")
            
        return violations[:5] # 最多返回5条建议

class ImpactAnalyzer:
    """[REFACTOR-INSIGHT] 核心分析器：整合了原 CodeGuard、ArchitecturalAuditor 及 basic 模块的类似实现"""

    @staticmethod
    def analyze_change(file_path: Path, old_content: str, new_content: str, kg: Any = None) -> str:
        """分析代码更改对架构的影响，并提供优化建议"""
        suffix = file_path.suffix.lower()
        report = [f"### 🏗️ 架构变更影响报告: {file_path.name}"]
        
        old_symbols = CodePatterns.extract_symbols(old_content, suffix)
        new_symbols = CodePatterns.extract_symbols(new_content, suffix)
        
        # 1. 基础架构变化分析
        if suffix == '.gd':
            report.append("**技术栈:** Godot/GDScript")
            
            # 信号 (Signals) 拓扑分析
            old_sigs, new_sigs = set(old_symbols.get("signals", [])), set(new_symbols.get("signals", []))
            if old_sigs != new_sigs:
                added = new_sigs - old_sigs
                removed = old_sigs - new_sigs
                if added: report.append(f"- ✨ **新增信号:** `{', '.join(added)}`")
                if removed: 
                    report.append(f"- ⚠️ **移除信号:** `{', '.join(removed)}` (请检查是否有其他节点正在监听)")
                    # 深度分析：利用知识图谱查找受影响的监听者
                    if kg and hasattr(kg, 'trace_signal_topology'):
                        for sig in removed:
                            topo = kg.trace_signal_topology(sig)
                            receivers = topo.get('receivers', [])
                            if receivers:
                                report.append(f"  - 🔴 **受影响的监听者:** {', '.join([r.get('name', 'unknown') for r in receivers[:3]])}")

            # 导出变量 (Exports)
            old_exp, new_exp = set(old_symbols.get("exports", [])), set(new_symbols.get("exports", []))
            if old_exp != new_exp:
                added_count = len(new_exp - old_exp)
                removed_count = len(old_exp - new_exp)
                report.append(f"- 📦 **导出变量变更:** 新增 {added_count} 个，移除 {removed_count} 个 (注意：移除变量可能导致场景中的配置丢失)")
            
            # 场景挂载深度分析 (原 basic.get_file_summary 逻辑)
            if kg and hasattr(kg, 'get_scene_mountings'):
                mountings = kg.get_scene_mountings(file_path)
                if mountings:
                    report.append(f"- 🎬 **场景挂载:** 该脚本已被 {len(mountings)} 个场景引用 (如: {', '.join(mountings[:2])})")

            # 性能与耦合度实时扫描 (原 ArchitecturalAuditor 逻辑)
            new_lines = new_content.splitlines()
            in_process = False
            perf_issues = []
            coupling_issues = []
            old_syntax_issues = []
            
            for i, line in enumerate(new_lines, 1):
                stripped = line.strip()
                # 追踪是否在 process 循环中
                if "func _process" in stripped or "func _physics_process" in stripped: in_process = True
                elif stripped.startswith("func "): in_process = False
                
                # 性能：process 循环中直接访问节点
                if in_process and ("$" in stripped or "get_node(" in stripped):
                    perf_issues.append(i)
                
                # 耦合：过度使用 get_parent()
                if "get_parent()." in stripped:
                    coupling_issues.append(i)
                
                # 旧语法：Godot 3 connect 语法
                if re.search(r'\.connect\(\s*["\']\w+["\']\s*,\s*(.*?)\s*,\s*["\']\w+["\']', stripped):
                    old_syntax_issues.append(i)

            if perf_issues:
                report.append(f"- ⚡ **性能预警:** 第 {perf_issues[0]} 行等处在 `process` 循环中直接访问节点，建议在 `_ready` 中缓存节点引用。")
            if coupling_issues:
                report.append(f"- 🧩 **解耦建议:** 第 {coupling_issues[0]} 行等处检测到 `get_parent()` 调用，建议通过信号(Signals)或依赖注入实现通信。")
            if old_syntax_issues:
                report.append(f"- 🛠️ **版本迁移:** 第 {old_syntax_issues[0]} 行检测到 Godot 3 的旧版连接语法，建议更新为 Godot 4 风格。")

        elif suffix == '.py':
            report.append("**技术栈:** Python")
            old_cls, new_cls = set(old_symbols.get("classes", [])), set(new_symbols.get("classes", []))
            if old_cls != new_cls:
                report.append(f"- 🏛️ **类结构变更:** 新增 {len(new_cls - old_cls)} 个类，移除 {len(old_cls - new_cls)} 个类")
            
            if "import " in new_content and "import " not in old_content:
                report.append("- 📦 **模块依赖:** 引入了新的 Python 模块，请确保 requirements.txt 已更新。")
        
        # 2. 代码风格与规范扫描 (原 CodeGuard 逻辑)
        style_report = []
        # 变量命名规范 (snake_case)
        for var in new_symbols.get("variables", []):
            if any(c.isupper() for c in var) and not var.isupper(): # 排除全大写的常量
                style_report.append(f"变量 `{var}` 命名不规范，建议使用 snake_case (如 `my_variable`)。")
        
        # 类名规范 (PascalCase)
        for cls in new_symbols.get("classes", []):
            if cls[0].islower() or '_' in cls:
                style_report.append(f"类名 `{cls}` 命名不规范，建议使用 PascalCase (如 `MyClassName`)。")
        
        # 魔数 (Magic Numbers) 检查
        magic_numbers = re.findall(r'=\s*(\d{2,})', new_content)
        if len(magic_numbers) > 5:
            style_report.append(f"检测到大量魔数 ({', '.join(magic_numbers[:3])}...)，建议将其定义为具名常量。")
            
        if style_report:
            report.append("\n**📝 代码规范建议:**")
            for issue in style_report[:5]: # 限制展示条数，保持报告简洁
                report.append(f"- {issue}")
                
        return "\n".join(report)

    @staticmethod
    def propose_decoupling_strategy(file_path: Path, project_root: Path) -> Dict[str, Any]:
        """[ARCHITECT-ULTRA] 分析大文件并提出模块化解耦方案 (支持中文)"""
        if not file_path.exists(): return {"error": "文件未找到"}
        content = file_path.read_text(encoding='utf-8', errors='ignore')
        lines = content.splitlines()
        
        # 功能聚类分析
        clusters = {
            "战斗系统": ["hit", "damage", "attack", "health", "die", "kill", "combat"],
            "移动控制": ["velocity", "speed", "move", "input", "direction", "jump"],
            "界面交互": ["button", "label", "display", "ui", "menu", "click"],
            "核心逻辑": ["state", "phase", "next", "handle", "manager", "logic"]
        }
        
        detected_clusters = {}
        found_funcs = re.findall(r'func\s+(\w+)', content)
        for func in found_funcs:
            for cluster_name, keywords in clusters.items():
                if any(kw in func.lower() for kw in keywords):
                    if cluster_name not in detected_clusters: detected_clusters[cluster_name] = []
                    detected_clusters[cluster_name].append(func)
                    break
                    
        rel_path = get_rel_path(str(file_path), str(project_root))
        return {
            "文件路径": rel_path,
            "总行数": len(lines),
            "功能模块聚类": detected_clusters,
            "建议重构方案": [
                {"名称": "组件化 (基于 Node)", "优势": "提高代码复用性与性能", "动作": "将逻辑提取到独立的子节点脚本中。"},
                {"名称": "数据驱动 (基于 Resource)", "优势": "解耦属性与逻辑，便于配置", "动作": "将配置项和计算逻辑移动到 Resource 脚本中。"},
                {"名称": "静态工具类", "优势": "减少内存开销", "动作": "将无状态的辅助方法移动到静态脚本中。"}
            ]
        }

class ArchitecturalAuditor:
    """[ARCH-AUDIT] 架构审计专家：分析文件中的架构模式、耦合度与解耦建议"""
    
    def audit_file(self, file_path: Path) -> List[Dict[str, str]]:
        """对单个文件执行静态架构审计"""
        if not file_path.exists(): return []
        content = file_path.read_text(encoding='utf-8', errors='ignore')
        suffix = file_path.suffix.lower()
        
        audits = []
        lines = content.splitlines()
        
        if suffix == '.gd':
            in_process = False
            for i, line in enumerate(lines, 1):
                stripped = line.strip()
                if "func _process" in stripped or "func _physics_process" in stripped: in_process = True
                elif stripped.startswith("func "): in_process = False
                
                if in_process and ("$" in stripped or "get_node(" in stripped):
                    audits.append({"severity": "WARN", "message": f"第 {i} 行: 在 _process 循环中频繁访问节点，建议缓存到变量中。"})
                if "get_parent()." in stripped:
                    audits.append({"severity": "INFO", "message": f"第 {i} 行: 检测到 get_parent()，建议改用信号或 DI 以解耦。"})
        
        return audits

    def propose_decoupling_strategy(self, file_path: Path, project_root: Path) -> Dict[str, Any]:
        """为高耦合文件建议解耦策略"""
        if not file_path.exists(): return {}
        content = file_path.read_text(encoding='utf-8', errors='ignore')
        
        # 简单逻辑：识别可能的逻辑簇
        clusters = {}
        func_matches = re.findall(r'func\s+(\w+)', content)
        if len(func_matches) > 10:
            # 简单按前缀分组模拟
            for f in func_matches:
                prefix = f.split('_')[0] if '_' in f else 'other'
                if prefix not in clusters: clusters[prefix] = []
                clusters[prefix].append(f)
        
        return {
            "file": str(file_path),
            "clusters": clusters,
            "suggestion": "建议将大型脚本按功能簇拆分为多个较小的组件或 Resource。"
        }

class NodePathVerifier:
    """[GUARD-SELFHEAL] 节点路径校验与自愈"""
    @staticmethod
    def verify_paths_with_fixes(script_content: str, scene_nodes: List[str]) -> List[Dict[str, str]]:
        """验证路径并生成修复建议"""
        results = []
        path_patterns = [r'\$"(.*?)"', r'get_node\(\s*["\'](.*?)["\']\s*\)']
        for pattern in path_patterns:
            for match in re.finditer(pattern, script_content):
                path = match.group(1)
                if not path or path in [".", ".."]: continue
                node_name = path.split("/")[-1]
                if node_name not in scene_nodes:
                    # 模糊匹配最相似的节点名
                    best_match = ""
                    for sn in scene_nodes:
                        if node_name.lower() in sn.lower() or sn.lower() in node_name.lower():
                            best_match = sn
                            break
                    print(f"[DEBUG] Path issue found: {path}")
                    results.append({
                        "issue": f"失效的路径: {path}", 
                        "suggested_node": f"{best_match}" if best_match else "未找到匹配节点"
                    })
        return results

class SpatialAuditor:
    """[VISUAL] 视觉冲突与 UI 布局审计"""
    @staticmethod
    def audit_ui_layout(nodes_rects: List[Dict]) -> List[str]:
        """审计 UI 布局冲突 (重叠、越界)"""
        issues = []
        for i in range(len(nodes_rects)):
            a = nodes_rects[i]
            r1 = a['rect'] # [x, y, w, h]
            # 基础越界检查
            if r1[0] < 0 or r1[1] < 0 or (r1[0] + r1[2]) > 1920 or (r1[1] + r1[3]) > 1080:
                issues.append(f"布局越界: 节点 '{a['name']}' 超出了视口范围。")
            
            # 重叠检查
            for j in range(i + 1, len(nodes_rects)):
                b = nodes_rects[j]
                r2 = b['rect']
                overlap_x = max(0, min(r1[0] + r1[2], r2[0] + r2[2]) - max(r1[0], r2[0]))
                overlap_y = max(0, min(r1[1] + r1[3], r2[1] + r2[3]) - max(r1[1], r2[1]))
                if overlap_x > 0 and overlap_y > 0:
                    area = overlap_x * overlap_y
                    # 如果重叠面积超过其中一个节点的 50%，认为存在视觉冲突
                    if area > (r1[2] * r1[3] * 0.5) or area > (r2[2] * r2[3] * 0.5):
                        issues.append(f"视觉冲突: 节点 '{a['name']}' 与 '{b['name']}' 存在严重重叠。")
        return issues
