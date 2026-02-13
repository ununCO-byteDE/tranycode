import os
import sys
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

class GodotTestRunner:
    """[LIVE] Godot GUT 自动化测试运行器 (支持 CLI)"""
    
    @staticmethod
    def run(test_suite: str = "all", test_file: str = "") -> Dict[str, Any]:
        start_time = time.time()
        
        # 1. 尝试通过 Bridge 运行 (如果 Godot 正在运行并开启了插件)
        bridge_resp = GodotLiveBridge.run_test(test_suite, test_file)
        if "error" not in bridge_resp and "triggered" in bridge_resp.get("status", ""):
            print(f"[DEBUG] Godot test run via bridge success.", file=sys.stderr)
            return bridge_resp
            
        # 2. 如果 Bridge 不在线或不支持该命令，尝试通过命令行 (CLI) 运行 Godot GUT
        # 需要用户在环境变量中配置了 'godot' 命令
        print(f"[DEBUG] Bridge not active, trying Godot CLI...", file=sys.stderr)
        
        godot_bin = os.environ.get("GODOT_BIN", "godot")
        # GUT 命令行参数参考: https://github.com/bitwes/Gut/wiki/Command-Line
        # -gdir: 搜索目录, -gtest: 指定测试文件, -gexit: 完成后退出
        # 注意：GUT 4.x 命令行入口通常是 res://addons/gut/gut_cmdln.gd
        cmd = [godot_bin, "--headless", "-s", "res://addons/gut/gut_cmdln.gd", "-gexit"]
        
        if test_file:
            # 确保路径是 res:// 格式
            res_path = test_file
            if not res_path.startswith("res://"):
                # 尝试相对于项目根目录转换为 res://
                try:
                    rel_path = os.path.relpath(test_file, PROJECT_ROOT).replace("\\", "/")
                    res_path = f"res://{rel_path}"
                except:
                    pass
            cmd.extend(["-gtest=" + res_path])
        else:
            # 默认搜索 res://test 目录
            cmd.extend(["-gdir=res://test"])

        try:
            # GUT 运行可能需要较长时间，设置 120s 超时
            # 使用 shell=True 在 Windows 下可能更稳定，但为了安全我们先不用
            # 明确指定编码为 utf-8，并处理解码错误
            process = subprocess.run(cmd, cwd=PROJECT_ROOT, capture_output=True, text=False, timeout=120)
            duration = round(time.time() - start_time, 2)
            
            # 手动解码以处理编码问题
            stdout = process.stdout.decode('utf-8', errors='replace') if process.stdout else ""
            stderr = process.stderr.decode('utf-8', errors='replace') if process.stderr else ""
            output = stdout + stderr
            success = process.returncode == 0
            
            # 解析 GUT 输出
            # GUT 输出示例: "Tests finished.  Passed: 5, Failed: 0, Errors: 0"
            results = {
                "status": "success" if success else "failed",
                "duration": duration,
                "summary": f"Godot GUT CLI finished with exit code {process.returncode}",
                "tests": [],
                "raw_output": output
            }
            
            # 使用正则提取统计信息
            import re
            stats_match = re.search(r'Tests finished\.\s+Passed:\s+(\d+),\s+Failed:\s+(\d+),\s+Errors:\s+(\d+)', output)
            if stats_match:
                passed, failed, errors = map(int, stats_match.groups())
                results["summary"] = f"GUT finished. Passed: {passed}, Failed: {failed}, Errors: {errors}"
                results["status"] = "success" if failed == 0 and errors == 0 else "failed"
            
            # 尝试提取失败的测试用例
            # GUT 失败示例: "[失败] test_name: error message"
            fail_matches = re.findall(r'\[FAILED\]\s+(.*?):\s+(.*?)(?=\n|$)', output)
            for name, msg in fail_matches:
                results["tests"].append({
                    "name": name.strip(),
                    "success": False,
                    "message": msg.strip()
                })
            
            # 如果没有检测到具体的测试，但命令失败了，记录通用错误
            if not results["tests"] and not success:
                results["tests"].append({
                    "name": "Godot GUT Execution",
                    "success": False,
                    "message": output[-1000:] # 取最后1000个字符，方便调试
                })
            elif not results["tests"] and success:
                results["tests"].append({
                    "name": "All GUT Tests",
                    "success": True,
                    "message": "Passed"
                })

            return results

        except subprocess.TimeoutExpired:
            return {
                "status": "failed",
                "duration": 120,
                "summary": "Godot GUT timed out after 120s",
                "error": "Timeout"
            }
        except Exception as e:
            return {
                "status": "failed",
                "duration": 0,
                "summary": f"Error running Godot GUT CLI: {str(e)}",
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
                return GodotTestRunner.run(test_suite, test_file)
        
        # 2. 如果没指定文件，根据项目主导语言识别
        # 检查是否有 project.godot
        if (PROJECT_ROOT / "project.godot").exists():
            return GodotTestRunner.run(test_suite, test_file)
            
        # 3. 默认回退到 Python
        return PythonTestRunner.run(test_suite, test_file)
