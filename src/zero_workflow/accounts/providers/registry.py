"""可扩展平台适配器注册表（实现 core.provider_contract.ProviderRegistryContract）。"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Type

from ..core.paths import EnvironmentPaths, PathGuard, validate_platform_id
from ..core.provider_contract import ProviderContract, ProviderRegistryContract
from .antigravity import AntigravityProvider
from .claude import ClaudeProvider
from .codex import CodexProvider

BUILTIN_PROVIDERS: List[Type[ProviderContract]] = [
    ClaudeProvider,
    CodexProvider,
    AntigravityProvider,
]


class ProviderRegistry(ProviderRegistryContract):
    """支持默认内置适配器 + 运行时动态 register() 扩展任意社区 AI 工具。"""

    def __init__(
        self,
        env: EnvironmentPaths,
        path_guard: PathGuard,
        *,
        provider_classes: Optional[Iterable[Type[ProviderContract]]] = None,
    ) -> None:
        self._env = env
        self._path_guard = path_guard
        self._providers: Dict[str, ProviderContract] = {}
        for cls in (provider_classes if provider_classes is not None else BUILTIN_PROVIDERS):
            self.register(cls(env, path_guard))  # type: ignore[call-arg]

    def register(self, provider: ProviderContract) -> None:
        pid = validate_platform_id(provider.platform_id)
        self._providers[pid] = provider

    def has(self, platform_id: str) -> bool:
        try:
            pid = validate_platform_id(platform_id)
        except Exception:  # noqa: BLE001
            return False
        return pid in self._providers

    def get(self, platform_id: str) -> ProviderContract:
        pid = validate_platform_id(platform_id)
        if pid not in self._providers:
            raise ValueError(f"未注册的平台适配器：{platform_id}")
        return self._providers[pid]

    def list_platforms(self) -> List[Dict[str, Any]]:
        return [provider.get_meta() for provider in self._providers.values()]

    def default_platform_id(self) -> str:
        if not self._providers:
            raise RuntimeError("未注册任何平台适配器")
        for provider in self._providers.values():
            if provider.is_detected():
                return provider.platform_id
        return next(iter(self._providers.keys()))
