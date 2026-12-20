"""结构化本地审计日志模块（JSON Lines 格式，仅存储于本机用户数据目录）。"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class AuditLogger:
    """将初始化、归档、换卡、IP 校验、删除等关键操作追加记录到本地 audit.log。"""

    def __init__(self, log_file: Path) -> None:
        self.log_file = log_file
        self._lock = threading.Lock()

    def record(
        self,
        action: str,
        status: str,
        *,
        platform: str = "system",
        account_id: Optional[str] = None,
        account_name: Optional[str] = None,
        ip_checked: Optional[str] = None,
        touched_paths: Optional[List[str]] = None,
        message: str = "",
        details: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            "timestamp": utc_now_iso(),
            "action": action,
            "status": status,
            "platform": platform,
            "account_id": account_id,
            "account_name": account_name,
            "ip_checked": ip_checked,
            "touched_paths": touched_paths or [],
            "message": message,
            "details": details or {},
        }
        with self._lock:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def read_recent(self, limit: int = 100) -> List[Dict[str, Any]]:
        if not self.log_file.exists():
            return []
        with self._lock:
            lines = self.log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        entries: List[Dict[str, Any]] = []
        for line in reversed(lines):
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
            if len(entries) >= limit:
                break
        return entries
