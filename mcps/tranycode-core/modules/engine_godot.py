import re
from pathlib import Path
from typing import List, Dict, Any, Set

class GodotProjectParser:
    @staticmethod
    def get_config_data(project_root: Path) -> Dict[str, Any]:
        """[DATA] 解析 project.godot 并返回结构化数据"""
        config_path = project_root / "project.godot"
        if not config_path.exists(): return {"error": "project.godot not found"}
        content = config_path.read_text(encoding='utf-8')
        
        data = {
            "autoloads": {},
            "input_actions": [],
            "display": {}
        }
        
        # 解析 Autoloads
        autoload_section = re.search(r'\[autoload\](.*?)(?=\n\[|$)', content, re.DOTALL)
        if autoload_section:
            for line in autoload_section.group(1).strip().splitlines():
                if '*res://' in line:
                    parts = line.split('=')
                    if len(parts) == 2:
                        name, path = parts[0].strip(), parts[1].strip().replace('*', '').strip('"')
                        data["autoloads"][name] = path
                        
        # 解析 Input
        input_section = re.search(r'\[input\](.*?)(?=\n\[|$)', content, re.DOTALL)
        if input_section:
            data["input_actions"] = re.findall(r'(\w+)=\{', input_section.group(1))
            
        # 解析 Display
        width = re.search(r'window/size/viewport_width=(\d+)', content)
        height = re.search(r'window/size/viewport_height=(\d+)', content)
        if width and height:
            data["display"] = {"width": int(width.group(1)), "height": int(height.group(1))}
            
        return data

    @staticmethod
    def map_blueprint(project_root: Path) -> str:
        """[ARCHITECT] 解析 project.godot 核心配置并生成报告"""
        data = GodotProjectParser.get_config_data(project_root)
        if "error" in data: return f"[ERROR] {data['error']}"
        
        output = ["[BLUEPRINT] Godot Project Blueprint:"]
        if data["autoloads"]:
            output.append("Autoloads (Singletons):")
            for name, path in data["autoloads"].items():
                output.append(f"  - {name}: \"{path}\"")
                
        if data["input_actions"]:
            output.append(f"\n[INPUT] Custom Input Actions: {', '.join(data['input_actions'][:15])}...")
            
        if data["display"]:
            output.append(f"\n[CONFIG] System Config: {data['display']['width']}x{data['display']['height']}")
            
        return "\n".join(output)

class GodotSceneParser:
    @staticmethod
    def parse_scene(file_path: Path, visited: Set[str] = None, depth: int = 0, max_depth: int = 5) -> Dict[str, Any]:
        """递归解析 Godot 场景树，带有循环引用保护和深度限制。"""
        if visited is None: visited = set()
        
        abs_path = str(file_path.resolve())
        if abs_path in visited:
            return {"name": f"{file_path.name} (Circular Ref)", "type": "Circular", "nodes": []}
        if depth > max_depth:
            return {"name": f"{file_path.name} (Max Depth)", "type": "DepthLimit", "nodes": []}
        
        if not file_path.exists(): 
            return {"error": f"Scene file not found: {file_path}"}
            
        visited.add(abs_path)
        content = file_path.read_text(encoding='utf-8', errors='ignore')
        
        # 1. 解析外部资源
        ext_res_pattern = re.compile(r'\[ext_resource type="([^"]+)" path="([^"]+)" id="([^"]+)"\]')
        resources = {m[2]: {"path": m[1], "type": m[0]} for m in ext_res_pattern.findall(content)}
        
        # 2. 解析节点 (兼容 Godot 4 额外属性且不限制顺序)
        nodes = []
        root_node_name = None
        # 使用更健壮的正则分割节点，处理 \r\n 且不丢失第一个节点
        parts = re.split(r'\n(?=\[node )', content.replace('\r\n', '\n'))
        
        # 提取属性的辅助正则 (增加对空格的容忍度)
        name_re = re.compile(r'name\s*=\s*"([^"]+)"')
        type_re = re.compile(r'type\s*=\s*"([^"]+)"')
        parent_re = re.compile(r'parent\s*=\s*"([^"]+)"')
        instance_re = re.compile(r'instance\s*=\s*ExtResource\(\s*"([^"]+)"\s*\)')
        script_re = re.compile(r'script\s*=\s*ExtResource\(\s*"([^"]+)"\s*\)')
        
        for part in parts:
            part = part.strip()
            if not part.startswith('[node'): continue
            
            # 提取核心属性
            name_match = name_re.search(part)
            if not name_match: continue
            name = name_match.group(1)
            
            if root_node_name is None:
                root_node_name = name
            
            node_type = type_re.search(part).group(1) if type_re.search(part) else ""
            parent = parent_re.search(part).group(1) if parent_re.search(part) else ""
            
            # 查找实例 ID (可能是 instance=ExtResource("...") 或在属性行里)
            instance_match = instance_re.search(part)
            instance_id = instance_match.group(1) if instance_match else ""
            
            # 查找脚本引用 (可能在节点定义行，也可能在随后的属性行)
            script_path = ""
            script_match = script_re.search(part)
            if script_match:
                res_id = script_match.group(1)
                if res_id in resources:
                    script_path = resources[res_id]["path"]
            
            final_parent = "root"
            if parent == ".":
                final_parent = root_node_name if root_node_name else "root"
            elif parent:
                final_parent = parent

            node_data = {
                "name": name,
                "type": node_type or "Node",
                "parent": final_parent,
                "script": script_path,
                "children": []
            }

            # 处理实例化场景 (递归)
            if instance_id and instance_id in resources:
                res_path_str = resources[instance_id]['path']
                node_data["type"] = f"InstancedScene ({res_path_str.split('/')[-1]})"
                
                from .config import PROJECT_ROOT
                sub_scene_path = PROJECT_ROOT / res_path_str.replace("res://", "")
                
                if sub_scene_path.exists() and sub_scene_path.suffix == ".tscn":
                    # 递归解析子场景，深度限制由 parse_scene 内部处理
                    sub_data = GodotSceneParser.parse_scene(sub_scene_path, visited.copy(), depth + 1, max_depth)
                    if "nodes" in sub_data:
                        node_data["children"] = sub_data["nodes"]
                    
                    # 标记循环引用或深度限制
                    if sub_data.get("type") in ["Circular", "DepthLimit"]:
                        node_data["type"] = f"{node_data['type']} [WARNING]({sub_data['type']})"
            
            nodes.append(node_data)

        # 3. 构建层级结构 (Build Tree)
        node_map = {}
        root_nodes = []
        
        # 首先填充 map 并处理实例化场景递归
        for node_data in nodes:
            name = node_data['name']
            # 注意：Godot 路径使用 name，但重复名会有索引，这里简化处理，假设 name 是唯一的或已包含在路径中
            node_map[name] = node_data
            
        # 根据 parent 建立连接
        for node_data in nodes:
            parent_path = node_data.get('parent', 'root')
            if parent_path == 'root':
                root_nodes.append(node_data)
            else:
                # 提取父节点名称 (最后一级)
                parent_name = parent_path.split('/')[-1]
                if parent_name in node_map:
                    node_map[parent_name]['children'].append(node_data)
                else:
                    # 如果找不到父节点（可能是外部引用的节点或解析错误），归为根节点
                    root_nodes.append(node_data)

        # 4. 解析连接
        conn_pattern = re.compile(r'\[connection signal="([^"]+)" from="([^"]+)" to="([^"]+)" method="([^"]+)"\]')
        connections = [{"signal": m[0], "from": m[1], "to": m[2], "method": m[3]} for m in conn_pattern.findall(content)]
        
        return {"scene_name": file_path.name, "nodes": root_nodes, "connections": connections}

    @staticmethod
    def format_nodes(nodes: List[Dict[str, Any]], prefix: str = "", is_root_level: bool = False) -> List[str]:
        lines = []
        count = len(nodes)
        for i, node in enumerate(nodes):
            is_last = (i == count - 1)
            
            if is_root_level:
                line = f"{node['name']} [{node['type']}]"
                child_prefix = ""
            else:
                connector = "└── " if is_last else "├── "
                line = f"{prefix}{connector}{node['name']} [{node['type']}]"
                child_prefix = prefix + ("    " if is_last else "│   ")

            if node.get('script'):
                line += f" ({node['script'].split('/')[-1]})"
            lines.append(line)
            
            if node.get('children'):
                lines.extend(GodotSceneParser.format_nodes(node['children'], child_prefix, is_root_level=False))
        return lines

class GodotResourceParser:
    @staticmethod
    def parse_resource(file_path: Path) -> Dict[str, Any]:
        """[DATA-EXPERT] 解析 .tres 资源文件，提取元数据与属性"""
        if not file_path.exists(): return {"error": "Resource file not found"}
        content = file_path.read_text(encoding='utf-8', errors='ignore')
        res_type_match = re.search(r'\[gd_resource type="([^"]+)"', content)
        res_type = res_type_match.group(1) if res_type_match else "Unknown"
        ext_res_pattern = re.compile(r'\[ext_resource type="([^"]+)" path="([^"]+)" id="([^"]+)"\]')
        dependencies = [{"type": m[0], "path": m[1], "id": m[2]} for m in ext_res_pattern.findall(content)]
        properties = {}
        resource_start = content.find("[resource]")
        if resource_start != -1:
            res_body_start = resource_start + 10
            # Do not strip to preserve offsets for line calculation
            res_body = content[res_body_start:]
            prop_pattern = re.compile(r'^(\w+)\s*=\s*(.*?)(?=\n\w+\s*=| \n\[|$)', re.MULTILINE | re.DOTALL)
            for m in prop_pattern.finditer(res_body):
                key, val = m.groups()
                # Calculate line number
                match_abs_start = res_body_start + m.start()
                line_num = content[:match_abs_start].count('\n') + 1
                properties[key] = {
                    "value": val.strip(),
                    "line": line_num
                }
        return {"name": file_path.name, "type": res_type, "dependencies": dependencies, "properties": properties}
