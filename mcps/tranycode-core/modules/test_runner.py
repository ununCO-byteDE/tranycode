import os
import subprocess
import json
import time
from pathlib import Path
from typing import Dict, Any, List, Optional
from .bridge import GodotLiveBridge
from .config import PROJECT_ROOT

class PythonTestRunner:
    """[LIVE] Python 自动化测试运行器"""
    
    @staticmethod
    def run(test_suite: str = "all", test_file: str = "") -> Dict[str, Any]:
        start_time = time.time()
        
        # 确定测试路径
        test_path = PROJECT_ROOT
        if test_file:
            test_path = PROJECT_ROOT / test_file
        
        # 尝试使用 pytest (如果可用)，否则回退到 unittest
        try:
            import pytest
            has_pytest = True
        except ImportError:
            has_pytest = False
            
        report_file = PROJECT_ROOT / ".trany/test_report.json"
        cmd = []
        if has_pytest:
            # 优先使用 pytest-json-report 插件
            cmd = ["pytest", str(test_path), f"--json-report", f"--json-report-file={report_file}", "--json-report-omit", "log", "keywords"]
        else:
            if test_path.is_file():
                cmd = ["python", "-m", "unittest", str(test_path)]
            else:
                cmd = ["python", "-m", "unittest", "discover", "-s", str(test_path), "-p", "test_*.py"]

        try:
            process = subprocess.run(cmd, cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=60)
            duration = round(time.time() - start_time, 2)
            
            # 如果 pytest 生成了 JSON 报告，优先解析它
            if has_pytest and report_file.exists():
                try:
                    with open(report_file, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    
                    summary = data.get("summary", {})
                    results = {
                        "status": "success" if summary.get("failed", 0) == 0 and summary.get("error", 0) == 0 else "failed",
                        "duration": duration,
                        "summary": f"Pytest finished. Passed: {summary.get('passed', 0)}, Failed: {summary.get('failed', 0)}, Errors: {summary.get('error', 0)}",
                        "tests": []
                    }
                    
                    for test in data.get("tests", []):
                        results["tests"].append({
                            "name": test.get("nodeid", "unknown"),
                            "success": test.get("outcome") == "passed",
                            "message": test.get("call", {}).get("longrepr", "")
                        })
                    
                    return results
                except Exception as e:
                    # 解析失败则回退到正则解析
                    pass

            # 解析结果 (正则回退方案)
            success = process.returncode == 0
            output = process.stdout + process.stderr
            
            # 构造统一的测试结果格式
            results = {
                "status": "success" if success else "failed",
                "duration": duration,
                "summary": f"Python tests finished with exit code {process.returncode}",
                "tests": []
            }
            
            # 简单的正则解析输出中的测试结果
            # 例如: Ran 10 tests in 0.001s
            # OK / FAILED (failures=1, errors=1)
            import re
            test_count_match = re.search(r'Ran (\d+) tests', output)
            if test_count_match:
                count = int(test_count_match.group(1))
                results["summary"] += f". Total tests: {count}"
                
            if not success:
                # 尝试提取错误信息
                error_match = re.search(r'(FAIL|ERROR): (.*?)\n(.*?)(?=\n\n|\n---|\n$)', output, re.DOTALL)
                if error_match:
                    results["tests"].append({
                        "name": error_match.group(2),
                        "success": False,
                        "message": error_match.group(3).strip()
                    })
            
            # 如果没有检测到具体的测试，但命令失败了，记录通用错误
            if not results["tests"] and not success:
                results["tests"].append({
                    "name": "General Execution",
                    "success": False,
                    "message": output[-500:] # 取最后500个字符
                })
            elif not results["tests"] and success:
                results["tests"].append({
                    "name": "All Tests",
                    "success": True,
                    "message": "Passed"
                })

            return results
            
        except subprocess.TimeoutExpired:
            return {
                "status": "failed",
                "duration": 60,
                "summary": "Python tests timed out after 60s",
                "error": "Timeout"
            }
        except Exception as e:
            return {
                "status": "failed",
                "duration": 0,
                "summary": f"Error running Python tests: {str(e)}",
                "error": str(e)
            }

class TestOrchestrator:
    """[LIVE] 测试编排器：根据上下文自动选择测试引擎"""
    
    @staticmethod
    def run_tests(test_suite: str = "all", test_file: str = "") -> Dict[str, Any]:
        # 1. 自动识别引擎
        # 如果指定了文件，根据后缀识别
        if test_file:
            if test_file.endswith('.py'):
                return PythonTestRunner.run(test_suite, test_file)
            elif test_file.endswith(('.gd', '.tscn')):
                return GodotLiveBridge.run_test(test_suite, test_file)
        
        # 2. 如果没指定文件，根据项目主导语言识别
        # 检查是否有 project.godot
        if (PROJECT_ROOT / "project.godot").exists():
            # 优先使用 Godot 引擎，但如果 bridge 不在线且有大量的 .py 文件，可以尝试 Python
            resp = GodotLiveBridge.run_test(test_suite, test_file)
            if "error" in resp and "not active" in resp["error"]:
                # 如果 Godot Bridge 没开，尝试看看是不是在跑 Python 测试
                # 这里可以加更复杂的逻辑
                pass
            return resp
            
        # 3. 默认回退到 Python
        return PythonTestRunner.run(test_suite, test_file)
