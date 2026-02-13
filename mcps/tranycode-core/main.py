#!/usr/bin/env python3
"""
tranycode-core MCP 服务器主入口
Trae Agent 会调用此文件作为入口点
"""
import sys
import os
from pathlib import Path

# 添加当前目录到 Python 路径
sys.path.insert(0, str(Path(__file__).parent))

# 导入 server 模块
try:
    from core import mcp
except ImportError as e:
    print(f"[ERROR] 导入 core 模块失败: {e}", file=sys.stderr)
    print("请确保 core.py 文件在同一目录下", file=sys.stderr)
    sys.exit(1)

if __name__ == "__main__":
    # 设置环境变量（如果需要）
    os.environ.setdefault("PYTHONUTF8", "1")
    
    # 打印启动信息到 stderr（不影响 MCP 通信）
    print(f"[START] tranycode-core MCP 服务器已启动 (RELOADED)", file=sys.stderr)
    print(f"[DIR] 工作目录: {Path('.').resolve()}", file=sys.stderr)
    print(f"[INFO] MCP 工具已加载", file=sys.stderr)
    
    # 运行 MCP 服务器
    mcp.run()