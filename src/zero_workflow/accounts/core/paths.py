"""跨平台环境路径模型、平台 ID 白名单校验与防符号链接逃逸的 PathGuard 物理守卫。

安全边界：
1. 代码目录与运行数据物理分离：默认数据存于 OS 原生用户数据目录（Windows %LOCALAPPDATA%\\ZeroBox、
   macOS ~/Library/Application Support/ZeroBox、Linux ~/.local/share/zero-box）。
2. PathGuard 同时校验规范逻辑路径与解析祖先/目标符号链接后的真实路径，彻底阻断祖先软链与悬空软链逃逸。
3. 本模块保持 100% 平台无关：各 AI 工具专属目录与禁区由对应 Provider 在 register_managed_paths() 中自行声明。
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

APP_DATA_DIR_NAME = "ZeroBox"
_PLATFORM_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


class PathSecurityError(PermissionError):
    """越界写入、路径穿越、符号链接逃逸或触碰绝对禁区时抛出的硬性安全异常。"""


def validate_platform_id(platform: str) -> str:
    """严格校验平台标识格式，杜绝路径穿越字符（/、\\、..）。"""
    pid = str(platform or "").strip().lower()
    if not _PLATFORM_ID_RE.fullmatch(pid):
        raise PathSecurityError(f"安全拦截：非法的平台标识符 -> {platform!r}")
    return pid


def _norm(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _is_within(target: Path, root: Path) -> bool:
    t = _norm(target)
    r = _norm(root)
    if t == r:
        return True
    sep = os.path.sep
    if not r.endswith(sep):
        r += sep
    return t.startswith(r)


def _resolve_with_symlinks(target: Path) -> Path:
    """迭代解析路径中的祖先软链、多跳/悬空末级软链，不提前做词法 .. 折叠，彻底阻断协同软链绕过。"""
    current = target if target.is_absolute() else (Path.cwd() / target)
    seen: set[str] = set()
    for _ in range(40):
        try:
            parent_real = current.parent.resolve(strict=False)
        except OSError as exc:
            raise PathSecurityError(f"安全拦截：无法安全解析目标父路径 -> {target} ({exc})") from exc
        candidate = (parent_real / current.name) if current != current.parent else parent_real
        if candidate.is_symlink():
            key = _norm(candidate)
            if key in seen:
                raise PathSecurityError(f"安全拦截：检测到循环符号链接 -> {target}")
            seen.add(key)
            try:
                raw_link = Path(os.readlink(candidate))
            except OSError as exc:
                raise PathSecurityError(f"安全拦截：检测到不可解析的符号链接 -> {target} ({exc})") from exc
            current = raw_link if raw_link.is_absolute() else (parent_real / raw_link)
            continue
        try:
            return candidate.resolve(strict=False)
        except OSError as exc:
            raise PathSecurityError(f"安全拦截：无法安全解析目标路径 -> {target} ({exc})") from exc
    raise PathSecurityError(f"安全拦截：符号链接嵌套层级过深 -> {target}")


def default_user_data_root(
    *,
    user_home: Path,
    appdata_local: Path,
    platform_name: Optional[str] = None,
    xdg_data_home: Optional[Path] = None,
) -> Path:
    """纯参数化计算各操作系统规范的独立用户数据目录（不隐式读取宿主机环境变量）。"""
    plat = platform_name or sys.platform
    if plat.startswith("win"):
        return Path(os.path.abspath(str(appdata_local / APP_DATA_DIR_NAME)))
    if plat == "darwin":
        return Path(os.path.abspath(str(user_home / "Library" / "Application Support" / APP_DATA_DIR_NAME)))
    base = xdg_data_home if xdg_data_home is not None else (user_home / ".local" / "share")
    return Path(os.path.abspath(str(base / "zero-box")))


@dataclass(frozen=True)
class EnvironmentPaths:
    """跨平台环境路径模型，支持在自动化测试中完全注入临时沙盒根目录。"""

    app_root: Path
    data_root: Path
    user_home: Path
    appdata_roaming: Path
    appdata_local: Path
    os_name: str = sys.platform

    @classmethod
    def from_system(cls, app_root: Path, data_root: Optional[Path] = None) -> "EnvironmentPaths":
        plat = sys.platform
        if plat.startswith("win"):
            home = Path(os.environ.get("USERPROFILE") or str(Path.home())).resolve()
            roaming = Path(os.environ.get("APPDATA") or str(home / "AppData" / "Roaming")).resolve()
            local = Path(os.environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")).resolve()
            xdg_data: Optional[Path] = None
        elif plat == "darwin":
            home = Path.home().resolve()
            roaming = (home / "Library" / "Application Support").resolve()
            local = (home / "Library" / "Caches").resolve()
            xdg_data = None
        else:
            home = Path.home().resolve()
            roaming = Path(os.environ.get("XDG_CONFIG_HOME") or str(home / ".config")).resolve()
            local = Path(os.environ.get("XDG_DATA_HOME") or str(home / ".local" / "share")).resolve()
            xdg_env = (os.environ.get("XDG_DATA_HOME") or "").strip()
            xdg_data = Path(xdg_env).expanduser().resolve() if xdg_env else None

        resolved_app = app_root.resolve()
        env_override = (os.environ.get("ZEROBOX_DATA_DIR") or "").strip()
        if data_root is not None:
            resolved_data = data_root.resolve()
        elif env_override:
            resolved_data = Path(env_override).expanduser().resolve()
        else:
            resolved_data = default_user_data_root(
                user_home=home,
                appdata_local=local,
                platform_name=plat,
                xdg_data_home=xdg_data,
            )

        return cls(
            app_root=resolved_app,
            data_root=resolved_data,
            user_home=home,
            appdata_roaming=roaming,
            appdata_local=local,
            os_name=plat,
        )

    @property
    def archives_dir(self) -> Path:
        return self.data_root / "archives"

    @property
    def profiles_dir(self) -> Path:
        return self.data_root / "profiles"

    @property
    def shared_dir(self) -> Path:
        return self.data_root / "shared"

    @property
    def state_file(self) -> Path:
        return self.data_root / "state.json"

    @property
    def audit_log_file(self) -> Path:
        return self.data_root / "audit.log"

    def discover_protected_ecosystems(
        self,
        extra_protected: Optional[List[Dict[str, str]]] = None,
    ) -> List[Dict[str, Any]]:
        """只读发现本机存在的通用跨工具共享目录与 Provider 注册的受保护目录。"""
        candidates: List[Dict[str, str]] = [
            {
                "label": "跨工具公共 Skills / Agents 目录",
                "path": str(self.user_home / ".agents"),
                "description": "多 AI 工具共享技能目录，物理禁止改动",
            },
            {
                "label": "Zero Workflow 全局配置",
                "path": str(self.user_home / ".zero-workflow"),
                "description": "跨账号共享工作流与宿主绑定，物理禁止改动",
            },
        ]
        if extra_protected:
            candidates.extend(extra_protected)

        detected: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for item in candidates:
            p = Path(item["path"])
            norm_p = _norm(p)
            if norm_p in seen or not p.exists():
                continue
            seen.add(norm_p)
            detected.append({"label": item["label"], "path": str(p), "description": item["description"]})
        return detected


class PathGuard:
    """严格白名单 + 绝对禁区 + 完整符号链接解析的物理路径守卫。"""

    def __init__(self, env: EnvironmentPaths, allowed_roots: Optional[Iterable[Path]] = None) -> None:
        self.env = env
        self._allowed_roots: List[Path] = [Path(os.path.abspath(str(env.data_root)))]
        self._forbidden_roots: List[Path] = [
            Path(os.path.abspath(str(env.user_home / ".zero-workflow"))),
            Path(os.path.abspath(str(env.user_home / ".agents"))),
        ]
        self._broad_reject_roots: set[str] = {
            _norm(env.user_home),
            _norm(env.appdata_roaming),
            _norm(env.appdata_local),
            _norm(env.app_root),
        }

        # 当数据目录位于源码目录外部时，保护开源仓库源码自身不被任何写删误伤
        if not _is_within(env.data_root, env.app_root):
            self._forbidden_roots.append(Path(os.path.abspath(str(env.app_root))))

        if env.os_name.startswith("win"):
            self._forbidden_roots.extend(
                [
                    Path(os.environ.get("SystemRoot", r"C:\Windows")),
                    Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
                    Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
                ]
            )
        else:
            self._forbidden_roots.extend([Path("/System"), Path("/usr"), Path("/etc"), Path("/bin"), Path("/sbin")])

        if allowed_roots:
            for root in allowed_roots:
                self.register_allowed_root(root)

    def register_broad_reject_root(self, path: Path) -> None:
        """供 Provider 登记不可整目录纳入白名单的宽泛父目录（如 ~/.gemini）。"""
        self._broad_reject_roots.add(_norm(path))

    def register_forbidden_root(self, path: Path) -> None:
        candidate = Path(os.path.abspath(str(path)))
        if not any(_norm(existing) == _norm(candidate) for existing in self._forbidden_roots):
            self._forbidden_roots.append(candidate)

    def register_allowed_root(self, path: Path) -> None:
        candidate = Path(os.path.abspath(str(path)))
        anchor_norm = _norm(Path(candidate.anchor)) if candidate.anchor else ""
        if _norm(candidate) in self._broad_reject_roots or (anchor_norm and _norm(candidate) == anchor_norm):
            raise PathSecurityError(f"安全拦截：禁止将宽泛根目录加入写入白名单 -> {candidate}")

        for forbidden in self._forbidden_roots:
            if _is_within(candidate, forbidden):
                raise PathSecurityError(f"安全拦截：禁止将受保护目录加入写入白名单 -> {candidate}")

        if not any(_norm(existing) == _norm(candidate) for existing in self._allowed_roots):
            self._allowed_roots.append(candidate)

    @property
    def allowed_roots(self) -> List[Path]:
        return list(self._allowed_roots)

    @property
    def forbidden_roots(self) -> List[Path]:
        return list(self._forbidden_roots)

    def _assert_single_path_ok(self, candidate: Path, *, original: Path, label: str) -> None:
        for forbidden in self._forbidden_roots:
            if _is_within(candidate, forbidden):
                raise PathSecurityError(f"安全拦截：禁止触碰受保护路径（{label}）-> {original} => {candidate}")
        if not any(_is_within(candidate, allowed) for allowed in self._allowed_roots):
            raise PathSecurityError(
                f"安全拦截：路径不在托管白名单内（{label}）-> {original} => {candidate}"
            )

    def assert_writable(self, target: Path, *, must_within: Optional[Path] = None) -> Path:
        """同时校验逻辑路径与展开全部符号链接后的真实路径，可选额外限定必须位于 must_within 内部。"""
        logical = Path(os.path.abspath(str(target)))
        self._assert_single_path_ok(logical, original=target, label="逻辑路径")

        real_path = _resolve_with_symlinks(target)
        self._assert_single_path_ok(real_path, original=target, label="真实解析路径")

        # 若目标本身是符号链接且指向白名单外部，上面 real_path 已拦截；再校验可选子范围边界
        if must_within is not None:
            bound_logical = Path(os.path.abspath(str(must_within)))
            bound_real = _resolve_with_symlinks(bound_logical)
            if not _is_within(logical, bound_logical) or not _is_within(real_path, bound_real):
                raise PathSecurityError(f"安全拦截：路径超出限定子目录边界 -> {target}（允许范围：{must_within}）")

        return logical

    def is_writable(self, target: Path, *, must_within: Optional[Path] = None) -> bool:
        try:
            self.assert_writable(target, must_within=must_within)
            return True
        except PathSecurityError:
            return False
