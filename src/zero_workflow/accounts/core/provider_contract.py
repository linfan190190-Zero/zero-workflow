"""核心层拥有的平台适配器与注册表抽象契约（保证严格单向依赖：providers/ -> core/）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Tuple


class ProviderContract(ABC):
    """单个 AI 工具适配器的最小业务契约。"""

    platform_id: str = ""
    short_name: str = ""
    display_name: str = ""
    description: str = ""
    process_names: List[str] = []
    cli_cmdline_patterns: List[str] = []
    credential_keywords: List[str] = []
    ip_probe_endpoints: List[str] = []
    ip_probe_precision: str = "generic_proxy"
    ip_probe_note: str = ""
    connectivity_probe_url: str = ""

    @abstractmethod
    def register_managed_paths(self) -> List[Path]:
        """向 PathGuard 登记本平台允许读写的白名单与受保护禁区。"""

    @abstractmethod
    def is_detected(self) -> bool:
        """只读检测本机是否安装了该 AI 工具。"""

    def get_meta(self) -> Dict[str, Any]:
        return {
            "platform_id": self.platform_id,
            "short_name": self.short_name or self.display_name,
            "display_name": self.display_name,
            "description": self.description,
            "detected": self.is_detected(),
            "ip_probe": {
                "default_endpoints": list(self.ip_probe_endpoints),
                "precision": self.ip_probe_precision,
                "note": self.ip_probe_note,
                "connectivity_url": self.connectivity_probe_url,
            },
        }

    def protected_ecosystem_entries(self) -> List[Dict[str, str]]:
        """返回本平台需展示在“只读保护目录”中的专属禁区说明。"""
        return []

    @abstractmethod
    def inspect_live_state(self) -> Dict[str, Any]:
        """只读体检当前本机隔离层、身份标记与公共资产状态。"""

    @abstractmethod
    def preview_plan(self, action: str) -> Dict[str, Any]:
        """生成面向用户的分组可读预览清单（只读）。"""

    @abstractmethod
    def collect_archive_sources(self) -> List[Tuple[str, Path]]:
        """返回全量归档源列表 [(logical_key, path), ...]。"""

    @abstractmethod
    def extract_shared_assets(self, shared_dir: Path) -> Dict[str, Any]:
        """提取公共继承资产到共享库（不含凭证/设备指纹）。"""

    @abstractmethod
    def inspect_shared_assets(self, shared_dir: Path) -> Dict[str, Any]:
        """检视共享库中当前沉淀的资产清单。"""

    @abstractmethod
    def save_isolated_slot(self, slot_dir: Path) -> List[str]:
        """原子保存当前账号隔离层到目标槽位。"""

    @abstractmethod
    def wipe_isolated_state(self) -> List[str]:
        """清空当前账号隔离层，保留公共资产与运行时组件。"""

    @abstractmethod
    def prepare_slot(self, slot_dir: Path, expected: bool) -> list:
        """在改动本机环境前验证目标快照。"""

    @abstractmethod
    def restore_isolated_slot(self, slot_dir: Path, *, plan=None) -> List[str]:
        """恢复账号隔离层；全新空槽位则保持空白态。"""

    @abstractmethod
    def apply_shared_assets(self, shared_dir: Path, *, refresh=frozenset()) -> List[str]:
        """将共享资产回注到当前活跃环境。"""

    @abstractmethod
    def restore_from_archive(self, archive_dir: Path, manifest: Dict[str, Any]) -> List[str]:
        """从实时环境归档包精准回滚。"""


class ProviderRegistryContract(ABC):
    """内核依赖的注册表抽象，支持依赖注入与动态插件注册。"""

    @abstractmethod
    def has(self, platform_id: str) -> bool:
        pass

    @abstractmethod
    def get(self, platform_id: str) -> ProviderContract:
        pass

    @abstractmethod
    def list_platforms(self) -> List[Dict[str, Any]]:
        pass

    @abstractmethod
    def default_platform_id(self) -> str:
        pass
