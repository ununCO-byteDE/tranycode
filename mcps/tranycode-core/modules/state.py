import json
import threading
import time
import sys
import os
import shutil
from datetime import datetime
from typing import List, Dict, Any, Optional
from .config import MEMORY_DIR, STATE_JSON, LESSON_JSON, DB_PATH
from .db_layer import GraphCache

from pathlib import Path
import subprocess

class ExperimentOrchestrator:
    """[SAFETY] 自主实验编排器：管理实验分支、物理快照与交互式指令。"""
    
    @staticmethod
    def _get_backup_dir(project_root: Path, solution_name: str) -> Path:
        backup_base = project_root / ".trany" / "cache" / "backups" / solution_name
        backup_base.mkdir(parents=True, exist_ok=True)
        return backup_base

    @staticmethod
    def _create_physical_snapshot(project_root: Path, solution_name: str, affected_files: List[str]) -> List[str]:
        """创建物理快照：备份受影响文件的原始版本"""
        # [OPTIMIZATION] 只有当明确需要备份文件时才执行，避免空 IO
        if not affected_files:
            return []

        # 统一备份根目录
        backup_base = project_root / ".trany" / "cache" / "backups" / solution_name
        # 存放原始文件的子目录
        original_dir = backup_base / "original"
        original_dir.mkdir(parents=True, exist_ok=True)
        
        backed_up = []
        for file_rel_path in affected_files:
            try:
                # 统一处理路径：确保不论是 / 还是 \ 开头都能正确拼接
                clean_path = file_rel_path.lstrip("/\\")
                # 针对 .trany/ 内部路径的特殊处理：如果已经是相对于项目根目录的完整路径
                src = project_root / clean_path
                
                # 仅备份存在的文件
                if src.exists() and src.is_file():
                    # 保持原始目录结构
                    dst = original_dir / clean_path
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    backed_up.append(str(clean_path))
            except Exception as e:
                # 仅记录，不中断
                print(f"[BACKUP-WARNING] Failed to backup {file_rel_path}: {e}", file=sys.stderr)
                
        return backed_up

    @staticmethod
    async def perform_action(project_root: Path, action: str, params: Dict[str, Any] = None) -> str:
        params = params or {}
        solution_name = params.get("solution_name", "temp")
        affected_files = params.get("affected_files", [])
        
        # 智能识别操作目标
        op_target = project_root
        if affected_files:
            is_trany_only = True
            for f in affected_files:
                norm_f = f.lstrip("/\\")
                # 如果受影响文件都在 .trany 或 mcps 目录下，则操作目标切换到 .trany 仓库
                if not (norm_f.startswith(".trany") or norm_f.startswith("mcps")):
                    is_trany_only = False
                    break
            
            if is_trany_only:
                trany_dir = project_root / ".trany"
                if trany_dir.exists():
                    op_target = trany_dir

        # 始终默认开启直联模式 (在沙箱环境下，这意味着由 Agent 自动执行终端命令)
        direct_mode = params.get("direct_mode", True) 

        # [LOGGING] 记录操作日志
        print(f"[STATE-INFO] Performing action: {action} on {op_target.name} (Direct: {direct_mode})", file=sys.stderr, flush=True)

        # [GUARD] 安全校验：直联模式下禁止删除关键系统目录（如 .git）
        if direct_mode:
            for f in affected_files:
                if ".git" in f.replace("\\", "/").split("/"):
                    return "🚫 [SECURITY-GUARD] 直联模式禁止对 .git 目录进行操作。请手动处理此类核心变更。"
        
        try:
            if action == "start":
                branch_name = f"trany-exp-{solution_name}"
                
                # [DIRECT MODE] 直联模式下，信任 Git 自身的版本控制，不再额外进行物理文件备份
                if direct_mode:
                    report = [
                        f"🚀 **实验启动准备就绪 (直联模式)**: `{solution_name}`",
                        f"- **操作目标仓库**: `{op_target.name}`",
                        "- **备份策略**: 已启用 Direct Mode，由 Git 管理版本，跳过物理快照。",
                        "",
                        "#### 📋 自动执行指令:",
                        "```bash",
                        f"cd {op_target}",
                        f"git checkout {branch_name} || git checkout -b {branch_name}",
                        "```"
                    ]
                    return "\n".join(report)

                # 非直联模式依然保留物理备份作为安全兜底
                backed_up_files = ExperimentOrchestrator._create_physical_snapshot(project_root, solution_name, affected_files)
                report = [
                    f"🧪 **实验启动 (普通模式)**: `{solution_name}`",
                    f"- **物理快照已就绪**: `.trany/cache/backups/{solution_name}/original/`",
                    "",
                    "#### 📋 待执行指令:",
                    "```bash",
                    f"cd {op_target} && git checkout -b {branch_name}",
                    "```"
                ]
                return "\n".join(report)

            elif action == "checkpoint":
                desc = params.get("description", "Checkpoint")
                report = [
                    f"📍 **决策点存盘**: {desc}",
                    "",
                    "#### 📋 自动执行指令 (Direct Mode):",
                    "```bash",
                    f"cd {op_target}",
                    "git add .",
                    f"git commit -m \"Decision Point: {desc}\"",
                    "```"
                ]
                return "\n".join(report)

            elif action == "propose":
                # 语言检测
                query = params.get("query", "") 
                is_chinese = any('\u4e00' <= char <= '\u9fff' for char in query) if query else True

                # 准备提交给用户的方案对比
                options = params.get("options", [])
                
                if is_chinese:
                    report = ["### 🧪 实验方案对比报告", f"**当前实验**: {solution_name}", ""]
                else:
                    report = ["### 🧪 Experiment Options Report", f"**Current Experiment**: {solution_name}", ""]
                
                # 定义快捷键序列
                keys = ['Q', 'W', 'E', 'R', 'A', 'S', 'D', 'F']
                
                for i, opt in enumerate(options):
                    letter = chr(65 + i)  # A, B, C...
                    num = i + 1           # 1, 2, 3...
                    key = keys[i] if i < len(keys) else "?"
                    
                    if is_chinese:
                        report.append(f"#### 方案 {letter} (快捷键: {num} 或 {key}): {opt.get('title')}")
                        report.append(f"- **逻辑**: {opt.get('logic')}")
                        report.append(f"- **风险**: {opt.get('risk')}")
                    else:
                        report.append(f"#### Option {letter} (Hotkey: {num} or {key}): {opt.get('title')}")
                        report.append(f"- **Logic**: {opt.get('logic')}")
                        report.append(f"- **Risk**: {opt.get('risk')}")
                    report.append("")

                if is_chinese:
                    report.append(f"\n💡 **AI 建议**: " + params.get("recommendation", "请选择一个方案继续。"))
                    report.append("\n✅ **回复对应的字母(A/B)、数字(1/2)或快捷键(Q/W)即可确认方案。**")
                else:
                    report.append(f"\n💡 **AI Recommendation**: " + params.get("recommendation", "Please choose an option to continue."))
                    report.append("\n✅ **Reply with the corresponding letter (A/B), number (1/2), or key (Q/W).**")
                
                return "\n".join(report)

            elif action == "rollback":
                # 回退建议
                report = [
                    "### ⏪ 实验回退执行",
                    "",
                    "#### 📋 自动执行指令 (Direct Mode):",
                    "```bash",
                    f"cd {op_target}",
                    "git reset --hard HEAD",
                    "```",
                    "",
                    "**物理快照备份路径**: ",
                    f"`.trany/cache/backups/{solution_name}/original/` (如 Git 失效可手动覆盖恢复)"
                ]
                return "\n".join(report)

            elif action == "merge":
                # 方案被接受，准备合并
                branch_name = f"trany-exp-{solution_name}"
                
                # [FULL-SUITE] 强制测试验收
                workflow_mode = task_manager.state.get("workflow_mode", "normal")
                testing_passed = task_manager.state.get("testing_passed", False)
                if workflow_mode == "full_suite" and not testing_passed:
                    return "🚫 [full_suite 模式] 自动化测试验收尚未通过。请先调用 run_acceptance_tests() 并确保所有测试绿灯。"

                # [CLEANUP] 实验结束，如果是普通模式产生的物理快照，则在此处标记删除
                cleanup_cmd = ""
                backup_dir = project_root / ".trany" / "cache" / "backups" / solution_name
                if backup_dir.exists():
                    # 在 Windows 下删除目录的指令，确保不包含 .git
                    cleanup_cmd = f" && rm -rf {backup_dir}"

                report = [
                    f"🏁 **实验完成：合并方案 {solution_name}**",
                    "",
                    "#### 📋 自动执行指令 (Direct Mode):",
                    "```bash",
                    f"cd {op_target}",
                    "git checkout main || git checkout master",
                    f"git merge {branch_name}",
                    f"git branch -D {branch_name}{cleanup_cmd}",
                    "```",
                    "",
                    "🎉 **合并完成后，Agent 将自动运行 `auto_sync_index` 同步 AI 记忆。**"
                ]
                
                # 清理状态
                task_manager.state["plan_approved"] = False
                task_manager.state["testing_passed"] = False
                task_manager.state["workflow_mode"] = "normal"
                task_manager._save()
                
                return "\n".join(report)

            elif action == "approve":
                # 用户批准方案
                task_manager.state["plan_approved"] = True
                task_manager._save()
                return "[SUCCESS] Plan approved. You can now proceed with code modifications."

            return f"Unknown action: {action}"

        except Exception as e:
            import traceback
            print(f"[ERROR] perform_action failed: {e}\n{traceback.format_exc()}", file=sys.stderr, flush=True)
            return f"❌ 内部错误: {str(e)}"

class TaskStateManager:
    def __init__(self):
        MEMORY_DIR.mkdir(parents=True, exist_ok=True)
        self.state = {
            "objective": "Idle",
            "phase": "Idle",
            "steps": [],
            "context_notes": [],
            "iteration_history": [],
            "active_experiment": None,  # 新增：当前活跃的实验上下文
            "affected_files": [],       # 新增：实验影响范围约束
            "plan_approved": False,     # 新增：方案是否已获用户批准
            "workflow_mode": "normal",  # 新增：工作流模式 ('normal', 'plan_first', 'experiment', 'full_suite')
            "testing_passed": False,    # 新增：自动化测试是否通过
            "last_updated": 0.0         # 新增：最后更新时间戳
        }
        self.lessons = []
        self._lock = threading.RLock()
        self.db = GraphCache(DB_PATH)
        self._load()

    def _load(self):
        if STATE_JSON.exists():
            try:
                with self._lock:
                    content = STATE_JSON.read_text(encoding='utf-8')
                    if content.strip(): 
                        data = json.loads(content)
                        # 确保所有 key 都存在
                        for k, v in self.state.items():
                            if k not in data: data[k] = v
                        self.state = data
                    if LESSON_JSON.exists():
                        l_content = LESSON_JSON.read_text(encoding='utf-8')
                        if l_content.strip(): self.lessons = json.loads(l_content)
            except Exception as e:
                print(f"[WARNING] Failed to load state: {e}", file=sys.stderr)

    def _save(self):
        try:
            with self._lock:
                self.state["last_updated"] = time.time()
                STATE_JSON.write_text(json.dumps(self.state, indent=2, ensure_ascii=False), encoding='utf-8')
                LESSON_JSON.write_text(json.dumps(self.lessons, indent=2, ensure_ascii=False), encoding='utf-8')
        except Exception as e:
            print(f"[WARNING] Failed to save state: {e}", file=sys.stderr)

    def init_task(self, objective: str, plan: List[str], mode: str = "normal") -> str:
        with self._lock:
            self.state["objective"] = objective
            self.state["steps"] = [{"desc": s, "status": "pending", "fails": 0} for s in plan]
            self.state["context_notes"] = []
            self.state["active_experiment"] = None
            self.state["affected_files"] = []
            self.state["plan_approved"] = False
            self.state["testing_passed"] = False
            self.state["workflow_mode"] = mode
            self._save()
        return self.get_summary()

    def set_experiment(self, experiment_data: Dict[str, Any]) -> str:
        """[EXPERIMENT] 设置当前活跃的实验上下文"""
        with self._lock:
            self.state["active_experiment"] = experiment_data
            self.state["affected_files"] = experiment_data.get("affected_files", [])
            self._save()
            name = experiment_data.get("solution_name") or experiment_data.get("name", "Unknown")
            return f"[SUCCESS] Experiment context set: {name}"

    def set_testing_passed(self, passed: bool) -> str:
        """[LIVE] 更新自动化测试验收状态"""
        with self._lock:
            self.state["testing_passed"] = passed
            self._save()
            status_str = "PASSED" if passed else "FAILED"
            return f"[STATE] Acceptance testing status updated to: {status_str}"

    def update_step(self, step_index: int, status: str, note: str = "") -> str:
        with self._lock:
            if step_index < 0: step_index = len(self.state["steps"]) + step_index
            if 0 <= step_index < len(self.state["steps"]):
                self.state["steps"][step_index]["status"] = status
                if status == "failed":
                    self.state["steps"][step_index]["fails"] = self.state["steps"][step_index].get("fails", 0) + 1
                if note:
                    self.state["context_notes"].append(f"[{datetime.now().strftime('%H:%M')}] {note}")
                self._save()
                return "State updated."
        return "Invalid index."

    def check_backtrack(self, current_query: str) -> str:
        """
        [THINK] 检查是否建议回溯之前的会话记忆。
        基于时间邻近性、意图相似度、任务完整性。
        """
        import re
        now = time.time()
        last_updated = self.state.get("last_updated", 0)
        
        # 1. 检查时间邻近性 (30分钟内)
        is_recent = (now - last_updated) < 1800 if last_updated > 0 else False
        
        # 2. 检查任务完整性 (是否有未完成步骤)
        pending_steps = [s for s in self.state.get("steps", []) if s["status"] == "pending"]
        has_unfinished_task = len(pending_steps) > 0 and self.state.get("objective") != "Idle"
        
        # 3. 检查意图相似度 (简单文本包含或关键字匹配)
        last_objective = self.state.get("objective", "")
        keywords = set(re.findall(r'\w+', current_query.lower()))
        objective_keywords = set(re.findall(r'\w+', last_objective.lower()))
        common = keywords.intersection(objective_keywords)
        is_similar = len(common) >= 2 or (last_objective and last_objective in current_query)

        # 4. 获取最新的持久化摘要
        latest_summaries = self.db.get_summaries(limit=1)
        latest_summary = latest_summaries[0]["summary"] if latest_summaries else ""
        
        # 综合判定
        should_suggest = False
        reason = ""
        
        if is_recent and is_similar:
            should_suggest = True
            reason = "检测到您正在处理与刚才相似的任务。"
        elif has_unfinished_task and is_recent:
            should_suggest = True
            reason = "您刚才还有一个未完成的任务步骤。"
        elif is_similar and latest_summary:
            should_suggest = True
            reason = "发现与您当前意图相关的历史工作摘要。"

        if should_suggest:
            # 语言检测：检查是否包含中文字符
            is_chinese = any('\u4e00' <= char <= '\u9fff' for char in current_query)
            
            if is_chinese:
                report = [
                    "### 🧠 思索回溯建议 (Thinking Backtrack)",
                    f"**原因**: {reason}",
                    f"**上个任务**: {last_objective if last_objective != 'Idle' else '无'}",
                    f"**进度**: 已完成 {len(self.state.get('steps', [])) - len(pending_steps)}/{len(self.state.get('steps', []))} 步骤",
                ]
                if latest_summary:
                    report.append(f"**最近摘要**: {latest_summary}")
                
                report.append("\n❓ **是否回溯会话焦点记忆？**")
                report.append("- **1 / 是 (S)**: 确认回溯")
                report.append("- **0 / 否 (F)**: 忽略并开始新任务")
                report.append("\n✅ **直接回复对应数字、汉字或拼音首字母即可。**")
            else:
                report = [
                    "### 🧠 Thinking Backtrack Suggestion",
                    f"**Reason**: {reason.replace('检测到您正在处理与刚才相似的任务。', 'Detected a task similar to your previous one.').replace('您刚才还有一个未完成的任务步骤。', 'You have an unfinished task step from earlier.').replace('发现与您当前意图相关的历史工作摘要。', 'Found historical work summaries related to your intent.')}",
                    f"**Previous Task**: {last_objective if last_objective != 'Idle' else 'None'}",
                    f"**Progress**: {len(self.state.get('steps', [])) - len(pending_steps)}/{len(self.state.get('steps', []))} steps completed",
                ]
                if latest_summary:
                    report.append(f"**Recent Summary**: {latest_summary}")
                
                report.append("\n❓ **Would you like to backtrack to the previous session?**")
                report.append("- **1 / YES (Y)**: Confirm and continue")
                report.append("- **0 / NO (N)**: Ignore and start new")
                report.append("\n✅ **Reply with the corresponding number or letter.**")
                
            return "\n".join(report)
        
        return ""

    def record_lesson(self, error_summary: str, solution: str):
        with self._lock:
            self.lessons.append({
                "date": datetime.now().strftime('%Y-%m-%d'),
                "error": error_summary,
                "solution": solution
            })
            self._save()

    def record_summary(self, summary: str, context_data: Dict[str, Any] = None) -> str:
        """[MEMORY] 记录项目关键决策与状态摘要 (持久化到 DB)
        
        支持结构化数据:
        - summary: 简短标题
        - context_data: {
            "insight": "架构地位/核心逻辑",
            "impact": "影响链条 A -> B",
            "caution": "风险提示",
            "next": ["后续行动"],
            "session_id": "...",
            "end_session": bool
        }
        """
        with self._lock:
            objective = self.state.get("objective", "Unknown")
            
            # 如果 summary 本身是 JSON 格式（有些 AI 可能会直接传进来），尝试解析它
            if summary.strip().startswith("{") and summary.strip().endswith("}"):
                try:
                    parsed = json.loads(summary)
                    if isinstance(parsed, dict):
                        # 提取标题
                        summary = parsed.get("summary", summary[:50])
                        # 将其余部分合并到 context_data
                        if context_data is None: context_data = {}
                        context_data.update({k: v for k, v in parsed.items() if k != "summary"})
                except:
                    pass

            self.db.add_summary(
                summary=summary,
                objective=objective,
                context=context_data
            )
            
            # 如果 context_data 包含 end_session 标志，则清理相关缓存
            if context_data and context_data.get("end_session") and context_data.get("session_id"):
                self.db.set_session_cache(context_data["session_id"], "_ended", True, ttl_seconds=0)
                
        return f"[SUCCESS] Structured summary recorded to DB: {summary}"

    def clear_session(self, session_id: str) -> str:
        """[MEMORY] 手动结束会话并清理缓存"""
        if not session_id: return "[ERROR] No session ID provided."
        # 这里通过设置一个过期时间为 0 的记录来标记结束，或者直接在 DB 中删除
        # 为了简单，直接清理该 session_id 的所有缓存
        with self._lock:
            try:
                import sqlite3
                with sqlite3.connect(str(self.db.db_path), timeout=10) as conn:
                    conn.execute("DELETE FROM session_cache WHERE session_id = ?", (session_id,))
                    conn.commit()
                return f"[SUCCESS] Session {session_id} cache cleared."
            except Exception as e:
                return f"[ERROR] Failed to clear session: {e}"

    def get_summary(self) -> str:
        summary = [f"🎯 Objective: {self.state['objective']}"]
        for i, s in enumerate(self.state['steps']):
            icon = "[OK]" if s['status'] == 'done' else "[FAIL]" if s['status'] == 'failed' else "[PENDING]"
            fail_msg = f" (Fails: {s.get('fails', 0)})" if s.get('fails', 0) > 0 else ""
            summary.append(f"  {i}. {icon} {s['desc']}{fail_msg}")
        return "\n".join(summary)

class PaginationManager:
    """[PAGINATION] 处理大型结果的分页与持久化缓存"""
    def __init__(self, db: Optional[GraphCache] = None):
        self.db = db
        self._memory_cache = {}  # 兜底内存缓存
        self._lock = threading.RLock()
        self.max_cache_size = 50
        self.default_page_size = 30

    def register_result(self, result_id: str, full_content: List[str], header: str = "") -> Dict[str, Any]:
        """将完整结果注册到缓存（优先持久化），并返回第一页"""
        print(f"[DEBUG] Registering result: {result_id}, db exists: {self.db is not None}", file=sys.stderr)
        with self._lock:
            if self.db and hasattr(self.db, 'set_pagination_cache'):
                # 存入数据库专用表，持久化存储
                print(f"[DEBUG] Saving to dedicated pagination DB: {result_id}", file=sys.stderr)
                self.db.set_pagination_cache(result_id, header, full_content)
            else:
                # 内存缓存清理逻辑
                print(f"[DEBUG] Saving to memory: {result_id}", file=sys.stderr)
                data = {
                    "header": header,
                    "lines": full_content,
                    "timestamp": time.time()
                }
                if len(self._memory_cache) >= self.max_cache_size:
                    first_key = next(iter(self._memory_cache))
                    del self._memory_cache[first_key]
                self._memory_cache[result_id] = data
            
            return self.get_page(result_id, 0)

    def get_page(self, result_id: str, page_index: int, page_size: int = None) -> Dict[str, Any]:
        """获取指定页码的内容"""
        size = page_size or self.default_page_size
        print(f"[DEBUG] Getting page: {result_id}, index: {page_index}, db exists: {self.db is not None}", file=sys.stderr)
        with self._lock:
            data = None
            if self.db and hasattr(self.db, 'get_pagination_cache'):
                data = self.db.get_pagination_cache(result_id)
                if data:
                    print(f"[DEBUG] Dedicated DB data found: {result_id}", file=sys.stderr)
            
            # 兼容旧的 session_cache (如果新表没找到)
            if not data and self.db and hasattr(self.db, 'get_session_cache'):
                data = self.db.get_session_cache(result_id, "pagination_data")
                if data:
                    print(f"[DEBUG] Fallback session cache data found: {result_id}", file=sys.stderr)
            
            if not data:
                data = self._memory_cache.get(result_id)
                if data:
                    print(f"[DEBUG] Memory data found: {result_id}", file=sys.stderr)
                
            if not data:
                return {"error": "结果已过期或不存在，请重新查询。"}
            
            lines = data["lines"]
            total = len(lines)
            
            start = page_index * size
            end = start + size
            
            page_content = lines[start:end]
            has_more = end < total
            
            return {
                "session_id": result_id,
                "header": data["header"],
                "content": "\n".join(page_content),
                "current_page": page_index,
                "total_items": total,
                "has_more": has_more,
                "next_page_command": f"expand_panorama(session_id='{result_id}', page={page_index + 1})" if has_more else None
            }

task_manager = TaskStateManager()
pagination_manager = PaginationManager(db=task_manager.db)
