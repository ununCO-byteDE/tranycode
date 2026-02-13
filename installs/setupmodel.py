# setup_model_complete.py
import os
import sys
import requests
import hashlib
from pathlib import Path
from tqdm import tqdm
import json

class ModelDownloader:
    def __init__(self):
        self.model_name = "all-MiniLM-L6-v2"
        self.repo_id = "sentence-transformers/all-MiniLM-L6-v2"
        self.model_dir = Path(f"./{self.model_name}")
        self.model_dir.mkdir(parents=True, exist_ok=True)
        
        # 文件清单和预期哈希（用于验证）
        self.files = {
            "pytorch_model.bin": {
                "size_mb": 86.7,
                "url": "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/main/pytorch_model.bin"
            },
            "config.json": {
                "size_mb": 0.01,
                "url": "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/main/config.json"
            },
            "tokenizer.json": {
                "size_mb": 0.44,
                "url": "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/main/tokenizer.json"
            },
            "tokenizer_config.json": {
                "size_mb": 0.01,
                "url": "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/main/tokenizer_config.json"
            },
            "vocab.txt": {
                "size_mb": 0.22,
                "url": "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/main/vocab.txt"
            },
            "special_tokens_map.json": {
                "size_mb": 0.01,
                "url": "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/main/special_tokens_map.json"
            },
            "sentence_bert_config.json": {
                "size_mb": 0.01,
                "url": "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/main/sentence_bert_config.json"
            },
            "modules.json": {
                "size_mb": 0.01,
                "url": "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/main/modules.json"
            },
            "README.md": {
                "size_mb": 0.01,
                "url": "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/main/README.md"
            },
            "1_Pooling/config.json": {
                "size_mb": 0.01,
                "url": "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/main/1_Pooling/config.json"
            }
        }
    
    def download_file(self, url, filename, expected_size_mb):
        """下载单个文件"""
        filepath = self.model_dir / filename
        filepath.parent.mkdir(parents=True, exist_ok=True)
        
        # 如果文件已存在且大小正确，跳过
        if filepath.exists():
            actual_size = filepath.stat().st_size / (1024 * 1024)  # MB
            if abs(actual_size - expected_size_mb) < 0.1:
                print(f"✅ {filename} 已存在 ({actual_size:.1f} MB)")
                return True
        
        print(f"📥 下载: {filename} (约{expected_size_mb} MB)")
        
        try:
            # 使用流式下载
            response = requests.get(url, stream=True, timeout=30)
            response.raise_for_status()
            
            total_size = int(response.headers.get('content-length', 0))
            
            # 使用tqdm显示进度
            with open(filepath, 'wb') as f, tqdm(
                desc=filename,
                total=total_size,
                unit='B',
                unit_scale=True,
                unit_divisor=1024,
            ) as pbar:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
                        pbar.update(len(chunk))
            
            # 验证文件大小
            actual_size = filepath.stat().st_size / (1024 * 1024)
            if abs(actual_size - expected_size_mb) > 1.0:
                print(f"⚠️  文件大小异常: {actual_size:.1f} MB (预期: {expected_size_mb} MB)")
                return False
            
            print(f"✅ {filename} 下载完成 ({actual_size:.1f} MB)")
            return True
            
        except Exception as e:
            print(f"❌ 下载失败 {filename}: {e}")
            if filepath.exists():
                filepath.unlink()  # 删除不完整的文件
            return False
    
    def download_all(self):
        """下载所有文件"""
        print(f"🚀 开始下载模型: {self.model_name}")
        print(f"📁 保存到: {self.model_dir}")
        print("=" * 50)
        
        success_count = 0
        failed_files = []
        
        for filename, info in self.files.items():
            url = info["url"]
            size_mb = info["size_mb"]
            
            # 尝试多个镜像
            mirrors = [
                url.replace("huggingface.co", "hf-mirror.com"),
                url
            ]
            
            success = False
            for mirror_url in mirrors:
                if self.download_file(mirror_url, filename, size_mb):
                    success = True
                    success_count += 1
                    break
            
            if not success:
                failed_files.append(filename)
        
        # 统计结果
        print("\n" + "=" * 50)
        print("📊 下载统计:")
        print(f"  成功: {success_count}/{len(self.files)}")
        print(f"  失败: {len(failed_files)}")
        
        if failed_files:
            print(f"❌ 失败文件: {', '.join(failed_files)}")
            print("\n💡 解决方案:")
            print("  1. 检查网络连接")
            print("  2. 运行: pip install --upgrade requests")
            print("  3. 手动下载: https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2")
            return False
        else:
            total_size = sum(f.stat().st_size for f in self.model_dir.glob("*")) / (1024 * 1024)
            print(f"✅ 所有文件下载完成！总大小: {total_size:.1f} MB")
            
            # 创建验证文件
            self.create_verification()
            return True
    
    def create_verification(self):
        """创建验证文件"""
        verif_file = self.model_dir / "verification.json"
        verif_data = {
            "model": self.model_name,
            "dimension": 384,
            "files": [],
            "timestamp": __import__("datetime").datetime.now().isoformat()
        }
        
        for filepath in self.model_dir.rglob("*"):
            if filepath.is_file() and filepath.name != "verification.json":
                md5 = hashlib.md5(filepath.read_bytes()).hexdigest()[:8]
                verif_data["files"].append({
                    "name": str(filepath.relative_to(self.model_dir)),
                    "size": filepath.stat().st_size,
                    "md5": md5
                })
        
        with open(verif_file, "w", encoding="utf-8") as f:
            json.dump(verif_data, f, indent=2, ensure_ascii=False)
        
        print(f"📝 验证文件已创建: {verif_file}")
    
    def test_model(self):
        """测试模型加载"""
        try:
            from sentence_transformers import SentenceTransformer
            import torch
            
            print("\n🧪 测试模型加载...")
            print(f"PyTorch版本: {torch.__version__}")
            print(f"CUDA可用: {torch.cuda.is_available()}")
            
            # 测试加载
            model_path = str(self.model_dir.absolute())
            print(f"从 {model_path} 加载模型...")
            
            model = SentenceTransformer(model_path, local_files_only=True)
            
            # 测试推理
            sentences = ["这是一个测试句子", "This is a test sentence"]
            embeddings = model.encode(sentences)
            
            print(f"✅ 模型加载成功！")
            print(f"  模型维度: {embeddings.shape[1]}")
            print(f"  批次大小: {len(sentences)}")
            print(f"  设备: {model.device}")
            
            # 计算相似度
            similarity = embeddings[0] @ embeddings[1].T
            print(f"  相似度测试: {similarity:.4f}")
            
            return True
            
        except Exception as e:
            print(f"❌ 模型测试失败: {e}")
            import traceback
            traceback.print_exc()
            return False

def main():
    downloader = ModelDownloader()
    
    # 检查依赖
    print("🔍 检查依赖...")
    try:
        import requests
        import torch
        import sentence_transformers
        print("✅ 所有依赖已安装")
    except ImportError as e:
        print(f"❌ 缺少依赖: {e}")
        print("\n安装依赖:")
        print("  pip install torch sentence-transformers requests tqdm")
        return
    
    # 下载模型
    if downloader.download_all():
        # 测试模型
        downloader.test_model()
        
        print("\n🎉 模型部署完成！")
        print(f"📁 模型路径: {downloader.model_dir}")
        print("\n💡 使用方法:")
        print("  from sentence_transformers import SentenceTransformer")
        print(f"  model = SentenceTransformer('{downloader.model_dir}')")
        print("  embeddings = model.encode(['你的文本'])")
    else:
        print("\n❌ 模型部署失败，请检查上述错误信息")

if __name__ == "__main__":
    main()