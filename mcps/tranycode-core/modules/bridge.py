import json
import socket
from typing import Dict, Any

class GodotLiveBridge:
    @staticmethod
    def send_command(command: Dict[str, Any], port: int = 11411) -> Dict[str, Any]:
        """[LIVE] 通过本地 TCP 与 Godot 编辑器插件通信"""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(2.0)
                s.connect(("127.0.0.1", port))
                s.sendall(json.dumps(command).encode('utf-8'))
                
                # 1. Read 4-byte length header (Little Endian)
                header = s.recv(4)
                if not header: return {"error": "No response from Godot"}
                data_len = int.from_bytes(header, byteorder='little')
                
                # 2. Read payload
                data = b""
                while len(data) < data_len:
                    chunk = s.recv(min(4096, data_len - len(data)))
                    if not chunk: break
                    data += chunk
                    
                return json.loads(data.decode('utf-8'))
        except (ConnectionRefusedError, socket.timeout):
            return {"error": "Godot Editor Bridge not active."}
        except Exception as e:
            return {"error": f"Bridge error: {e}"}

    @staticmethod
    def get_runtime_errors() -> Dict[str, Any]:
        """[LIVE] 获取 Godot 运行时捕获的错误"""
        response = GodotLiveBridge.send_command({"command": "get_errors"})
        if not isinstance(response, dict):
            return {"errors": [], "error": "Invalid response format from bridge"}
        return response

    @staticmethod
    def clear_runtime_errors() -> Dict[str, Any]:
        """[LIVE] 清空错误缓存"""
        return GodotLiveBridge.send_command({"command": "clear_errors"})

    @staticmethod
    def run_test(test_suite: str = "all", test_file: str = "") -> Dict[str, Any]:
        """[LIVE] 触发 Godot 内部测试验收"""
        return GodotLiveBridge.send_command({
            "command": "run_test",
            "data": {
                "test_suite": test_suite,
                "test_file": test_file
            }
        })
