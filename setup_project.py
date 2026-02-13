# setup_project.py
import os
import sys
import subprocess
import json
from pathlib import Path

# Author: 柚琅（Trae 和 Gemini、DeepSeek）
# Description: TranyCode 一键初始化脚本 - 适配 Godot/Python AI 辅助环境

def run_command(command, cwd=None):
    """执行终端命令"""
    print(f"🚀 正在执行: {command}")
    try:
        subprocess.run(command, shell=True, check=True, cwd=cwd)
        return True
    except subprocess.CalledProcessError as e:
        print(f"❌ 命令执行失败: {e}")
        return False

def setup_dependencies():
    """安装项目依赖"""
    print("\n📦 步骤 1: 安装依赖...")
    dependencies = [
        "fastmcp",
        "sentence-transformers",
        "torch",
        "requests",
        "tqdm",
        "networkx",
        "qdrant-client",
        "numpy",
        "httpx"
    ]
    command = f"{sys.executable} -m pip install " + " ".join(dependencies) + " -i https://pypi.tuna.tsinghua.edu.cn/simple"
    return run_command(command)

def configure_mcp(project_root):
    """自动配置 .trae/mcp.json (仅当文件不存在或需要修复时)"""
    print("\n🛠️ 步骤 2: 检查并配置 .trae/mcp.json...")
    mcp_json_path = project_root / ".trae" / "mcp.json"
    
    # 如果 .trae 目录不存在，说明不是 Trae 项目或环境未就绪，跳过
    if not mcp_json_path.parent.exists():
        print(f"ℹ️ 未检测到 .trae 目录，跳过配置。")
        return True

    # 读取现有配置
    config = {"mcpServers": {}}
    if mcp_json_path.exists():
        with open(mcp_json_path, 'r', encoding='utf-8') as f:
            content = f.read()
            import re
            content = re.sub(r'//.*', '', content)
            try:
                config = json.loads(content)
            except json.JSONDecodeError:
                print("⚠️ 无法解析现有的 mcp.json，将尝试覆盖。")
    
    # 检查是否已经存在 tranycode-core 配置
    if "mcpServers" in config and "tranycode-core" in config["mcpServers"]:
        # 简单检查路径是否正确，如果正确则跳过
        current_args = config["mcpServers"]["tranycode-core"].get("args", [])
        expected_path = str(project_root / ".trany" / "mcps" / "tranycode-core" / "main.py").replace("\\", "/")
        if any(expected_path in arg for arg in current_args):
            print("✅ tranycode-core 配置已存在且路径正确，无需更新。")
            return True

    # 执行更新逻辑
    main_py_path = project_root / ".trany" / "mcps" / "tranycode-core" / "main.py"
    python_path = sys.executable.replace("\\", "/")
    
    mcp_config = {
        "command": python_path,
        "args": [str(main_py_path).replace("\\", "/")],
        "cwd": str(main_py_path.parent).replace("\\", "/"),
        "env": {
            "PYTHONPATH": str(project_root).replace("\\", "/")
        }
    }
    
    if "mcpServers" not in config:
        config["mcpServers"] = {}
    
    config["mcpServers"]["tranycode-core"] = mcp_config
    
    try:
        with open(mcp_json_path, 'w', encoding='utf-8') as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
        print(f"✅ 已成功更新 MCP 服务配置: {mcp_json_path}")
    except Exception as e:
        print(f"⚠️ 无法写入 mcp.json (可能是权限问题): {e}")
    
    return True

def setup_skills(project_root):
    """部署技能库 (仅当目标目录不存在时)"""
    print("\n📚 步骤 3: 检查技能库...")
    trae_dir = project_root / ".trae"
    if not trae_dir.exists():
        print("ℹ️ 未检测到 .trae 目录，跳过技能库部署。")
        return True

    skills_dir = trae_dir / "skills" / "tranycode-core-guide"
    if skills_dir.exists():
        print("✅ 技能库已存在，跳过。")
        return True

    skills_dir.mkdir(parents=True, exist_ok=True)
    skill_md_path = skills_dir / "SKILL.md"
    
    content = """# TranyCode Core Guide
... (内容省略) ...
"""
    # ... 原有写入逻辑 ...

def setup_godot_addons(project_root):
    """部署 Godot Addons 插件 (仅当目标目录不存在时)"""
    print("\n🔌 步骤 4: 检查 Godot Addons 插件...")
    addons_src = project_root / ".trany" / "addons" / "trany_bridge"
    addons_dst = project_root / "addons" / "trany_bridge"
    
    if not addons_src.exists():
        print("ℹ️ 未在 .trany 中发现插件源码，跳过。")
        return True
        
    if addons_dst.exists():
        print("✅ Godot 插件 trany_bridge 已存在，跳过。")
        return True
        
    print(f"📥 正在部署插件到: {addons_dst}")
    try:
        import shutil
        addons_dst.mkdir(parents=True, exist_ok=True)
        for item in addons_src.iterdir():
            if item.is_file():
                shutil.copy2(item, addons_dst / item.name)
            elif item.is_dir():
                shutil.copytree(item, addons_dst / item.name)
        print("✅ Godot 插件部署成功！请在 Godot 编辑器中启用该插件。")
        return True
    except Exception as e:
        print(f"❌ 插件部署失败: {e}")
        return False

def main():
    # 自动获取项目根目录
    current_file = Path(__file__).resolve()
    # 适配逻辑：如果脚本在 .trany 内部，则根目录是上一级
    if current_file.parent.name == ".trany":
        project_root = current_file.parent.parent
    else:
        project_root = current_file.parent
    
    print(f"🏗️ 开始初始化项目: {project_root}")
    print("=" * 50)
    
    # 1. 安装依赖
    if not setup_dependencies():
        print("❌ 依赖安装过程中出现错误。")
    
    # 2. 配置 MCP
    if not configure_mcp(project_root):
        print("❌ MCP 配置失败。")
        
    # 3. 部署技能
    if not setup_skills(project_root):
        print("❌ 技能部署失败。")
        
    # 4. 部署插件
    if not setup_godot_addons(project_root):
        print("❌ 插件部署失败。")
        
    print("\n" + "=" * 50)
    print("🎉 项目初始化完成！")
    print("💡 请重新启动 Trae 以加载最新的 MCP 服务和技能库。")
    print("⚠️ 注意: 模型下载已跳过。若需使用语义检索，请手动运行 setupmodel.py 或确保 D:\\models\\all-MiniLM-L6-v2 存在。")

if __name__ == "__main__":
    main()
