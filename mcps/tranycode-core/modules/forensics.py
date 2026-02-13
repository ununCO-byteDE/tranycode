import re
import subprocess
import os
from pathlib import Path
from typing import List, Dict, Any, Optional
from .parsers import FastCodeParser



class DebugHelper:
    @staticmethod
    def get_global_oracle(project_type: str) -> str:
        """[ORACLE] 全局状态诊断提示"""
        if project_type == "godot": return "[SEARCH] Checking Autoloads and Live State..."
        elif project_type == "python": return "[SEARCH] Scanning module-level state..."
        return "[SEARCH] Checking general state..."

    @staticmethod
    def analyze_log_chain(log_segment: str, project_root: Path, basic: Any) -> str:
        """
        [FORENSICS] 分析日志链，结合堆栈上下文与符号图谱。
        (由原 graph 参数改为 basic 实例以利用集成后的检索能力)
        """
        base_analysis = DebugHelper.analyze_log(log_segment, project_root)
        
        # 提取可能的符号
        symbols = re.findall(r'(\w+)', log_segment)
        suspects = [s for s in symbols if len(s) > 4 and s not in ['Node', 'Object', 'Error', 'Script', 'Line']]
        
        chain_output = []
        if base_analysis.strip():
            chain_output.append(base_analysis)
        
        seen_suspects = set()
        for s in suspects[:3]:
            if s in seen_suspects: continue
            seen_suspects.add(s)
            
            # 使用 basic.structural_search 替代原 graph 直接搜索
            matches = basic.structural_search(s)
            if matches:
                m = matches[0]
                chain_output.append(f"\n[INFO] Symbol Context: '{s}' ({m['type']})")
                chain_output.append(f"   Defined in: {m['file_path']}:L{m['line']}")
                
                # 如果是信号，追加拓扑信息
                if m['type'] == 'signal' and hasattr(basic.kg, 'trace_signal_topology'):
                    topo = basic.kg.trace_signal_topology(s)
                    chain_output.append(f"   Topology: {len(topo.get('emitters', []))} emitters, {len(topo.get('receivers', []))} listeners")
            
        return "\n".join(chain_output)

    @staticmethod
    def analyze_log(log_segment: str, project_root: Path) -> str:
        godot_matches = re.findall(r'at \(res://(.*?):(\d+)\)', log_segment)
        python_matches = re.findall(r'File "(.*?)", line (\d+)', log_segment)
        
        results = ["Base Stack Context:"]
        all_matches = []
        for path, line in godot_matches: all_matches.append((project_root / path, int(line)))
        for path, line in python_matches: all_matches.append((Path(path), int(line)))
        
        has_context = False
        for fp, line in all_matches[:3]:
            if fp.exists():
                has_context = True
                lines = fp.read_text(encoding='utf-8', errors='ignore').splitlines()
                start, end = max(0, line - 3), min(len(lines), line + 2)
                results.append(f"\n{fp.name}:{line}")
                for i in range(start, end): results.append(f"{'>>> ' if i+1 == line else '    '}{i+1}: {lines[i]}")
        
        if not has_context:
            return "" # Return empty if no context found to avoid empty header
            
        return "\n".join(results)

    @staticmethod
    def trace_variable(variable_name: str, project_root: Path) -> str:
        pattern = rf'\b{variable_name}\s*[+\-*/%]?='
        results = [f"Tracing modifications for '{variable_name}':"]
        try:
            cmd = ["grep", "-rnE", pattern, str(project_root), "--exclude-dir=.git", "--exclude-dir=.godot", "--exclude-dir=.trany"]
            output = subprocess.check_output(cmd, stderr=subprocess.STDOUT).decode(errors='ignore')
            for line in output.splitlines()[:15]: results.append(f"  - {line.strip()}")
        except Exception: results.append("  (No direct assignments found)")
        return "\n".join(results)

    @staticmethod
    def analyze_runtime_errors(bridge_data: Dict[str, Any], project_root: Path, basic: Any) -> List[Dict[str, Any]]:
        """[STRATEGY] 分析从 Godot 桥接获取的运行时错误流"""
        if not bridge_data or not isinstance(bridge_data, dict):
            return []
            
        errors = bridge_data.get("errors")
        if not isinstance(errors, list):
            return []
            
        analysis_results = []
        
        for err in errors:
            if not isinstance(err, dict):
                continue
            content = err.get("content", "")
            stack = err.get("stack") or []
            
            # 1. 基础链式分析
            analysis = DebugHelper.analyze_log_chain(content, project_root, basic)
            
            # 2. 堆栈回溯分析
            stack_context = []
            for frame in stack[:3]: # 只取前三层堆栈
                file = frame.get("source", "")
                line = frame.get("line", 0)
                if file.startswith("res://"):
                    file_path = project_root / file.replace("res://", "")
                    if file_path.exists():
                        lines = file_path.read_text(encoding='utf-8', errors='ignore').splitlines()
                        if 0 < line <= len(lines):
                            stack_context.append({
                                "file": file,
                                "line": line,
                                "code": lines[line-1].strip()
                            })
            
            analysis_results.append({
                "time": err.get("time"),
                "type": err.get("type"),
                "content": content,
                "analysis": analysis,
                "stack_context": stack_context
            })
            
        return analysis_results
