# -*- coding: utf-8 -*-
"""防篡改控制操作审计链（SHA-256 哈希链持久化）。

独立承载审计日志的落盘、跨重启链尾恢复与查询统计，供
`智能层/device_control.py` 委托使用，保持内存队列与磁盘文件严格一致。
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class ControlAuditTrail:
    """带哈希链完整性校验的控制审计写入器。"""

    def __init__(self, audit_file: Path, capacity: int = 50000):
        self.audit_file = Path(audit_file)
        self.lock = threading.Lock()
        self.entries: deque[dict[str, Any]] = deque(maxlen=capacity)
        self.last_hash = self.load_last_hash()

    def load_last_hash(self) -> str:
        """从落盘日志尾部 8KB 恢复链尾哈希，保持跨重启哈希链连续。"""
        try:
            if not self.audit_file.exists():
                return ''
            size = self.audit_file.stat().st_size
            if size <= 0:
                return ''
            with open(self.audit_file, 'rb') as f:
                f.seek(max(0, size - 8192))
                tail = f.read().decode('utf-8', 'replace')
            for line in reversed([ln for ln in tail.splitlines() if ln.strip()]):
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                h = entry.get('hash')
                if isinstance(h, str) and h:
                    return h
        except Exception as e:      # noqa: BLE001 —— 恢复失败不应阻断启动
            logger.warning("恢复审计链尾失败，本次以空 prev 起链: %s", e)
        return ''

    def record(self, action: str, operator: str, detail: str) -> bool:
        """写入一条审计记录；落盘失败不入内存、不推进链尾，返回是否成功。"""
        with self.lock:
            prev_hash = self.last_hash
            entry = {
                'timestamp': datetime.now().isoformat(timespec='milliseconds'),
                'action': action,
                'operator': operator,
                'detail': detail,
                'prev': prev_hash,
            }
            entry['hash'] = hashlib.sha256(
                (prev_hash + json.dumps(entry, ensure_ascii=False, sort_keys=True))
                .encode('utf-8')
            ).hexdigest()[:16]

            try:
                self.audit_file.parent.mkdir(parents=True, exist_ok=True)
                with open(self.audit_file, 'a', encoding='utf-8') as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + '\n')
            except Exception as e:
                logger.critical(
                    "【自证缺口】审计写入失败 —— 本次操作**不会留下任何记录**: "
                    "action=%s operator=%s detail=%s — %s",
                    action, operator, detail, e,
                )
                return False

            self.entries.append(entry)
            self.last_hash = entry['hash']
            return True

    def query(self, limit: int = 100, action_filter: str | None = None) -> list[dict[str, Any]]:
        """倒序查询近期审计日志。"""
        logs = list(self.entries)
        if action_filter:
            logs = [entry for entry in logs if entry.get('action') == action_filter]
        return list(reversed(logs[-limit:]))

    def stats(self, *, estop_active: bool, active_interlocks: int,
              bypassed_interlocks: int) -> dict[str, Any]:
        """汇总审计与当前安全态计数。"""
        logs = list(self.entries)
        action_counts: dict[str, int] = {}
        for entry in logs:
            action = entry.get('action', 'unknown')
            action_counts[action] = action_counts.get(action, 0) + 1
        return {
            'total_entries': len(logs),
            'by_action': action_counts,
            'estop_active': estop_active,
            'active_interlocks': active_interlocks,
            'bypassed_interlocks': bypassed_interlocks,
        }
