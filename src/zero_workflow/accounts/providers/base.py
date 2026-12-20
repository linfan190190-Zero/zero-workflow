"""LayeredProvider 模板基类：沉淀原子槽位保存、隔离清洗、共享资产同步、预览与时光机回滚公共骨架。

社区扩展新 AI 工具只需继承 LayeredProvider 并声明平台路径与少量差异钩子，无需重复编写底层文件操作。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from ..core.fs_ops import (
    atomic_replace_dir,
    clear_dir_contents_safe,
    copy_file_safe,
    copy_tree_no_symlinks,
    copy_tree_replace,
    dir_stats,
    read_json_strict,
    remove_path_safe,
    write_json_atomic,
)
from ..core.paths import EnvironmentPaths, PathGuard
from ..core.provider_contract import ProviderContract


_SENSITIVE_MCP_KEY_TOKENS = (
    "token",
    "key",
    "secret",
    "auth",
    "cookie",
    "session",
    "password",
    "passwd",
    "credential",
    "bearer",
    "private",
)
_SENSITIVE_ARG_FLAG_RE = re.compile(
    r"^--?[a-z0-9_-]*(?:token|key|secret|auth|cookie|password|passwd|credential|bearer)[a-z0-9_-]*$",
    re.IGNORECASE,
)
_SENSITIVE_ARG_INLINE_RE = re.compile(
    r"^(?:--?[a-z0-9_-]*(?:token|key|secret|auth|cookie|password|passwd|credential|bearer)[a-z0-9_-]*=.*|bearer\s+\S+)$",
    re.IGNORECASE,
)


def _is_sensitive_key_name(key: str) -> bool:
    low = (key or "").strip().lower()
    return bool(low) and any(tok in low for tok in _SENSITIVE_MCP_KEY_TOKENS)


def sanitize_mcp_servers(servers: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """剥离 MCP 配置中的敏感密钥字段（env/headers/args/顶层敏感键），返回 (脱敏配置, 被剥离项列表)。"""
    cleaned: Dict[str, Any] = {}
    stripped: List[str] = []
    if not isinstance(servers, dict):
        return cleaned, stripped

    for name, raw_cfg in servers.items():
        if not isinstance(raw_cfg, dict):
            continue
        safe_cfg: Dict[str, Any] = {}
        for k, v in raw_cfg.items():
            if _is_sensitive_key_name(str(k)):
                stripped.append(f"{name}.{k}")
                continue
            if k in ("env", "headers") and isinstance(v, dict):
                safe_map: Dict[str, Any] = {}
                for ek, ev in v.items():
                    if _is_sensitive_key_name(str(ek)) or (
                        isinstance(ev, str) and ev.strip().lower().startswith("bearer ")
                    ):
                        stripped.append(f"{name}.{k}.{ek}")
                    else:
                        safe_map[ek] = ev
                if safe_map:
                    safe_cfg[k] = safe_map
                continue
            if k == "args" and isinstance(v, list):
                safe_args: List[Any] = []
                idx = 0
                while idx < len(v):
                    item = v[idx]
                    if isinstance(item, str):
                        trimmed = item.strip()
                        if _SENSITIVE_ARG_INLINE_RE.match(trimmed):
                            stripped.append(f"{name}.args[{idx}]")
                            idx += 1
                            continue
                        if _SENSITIVE_ARG_FLAG_RE.match(trimmed):
                            stripped.append(f"{name}.args[{idx}]")
                            idx += 2 if idx + 1 < len(v) and not str(v[idx + 1]).startswith("-") else 1
                            continue
                    safe_args.append(deepcopy(item))
                    idx += 1
                safe_cfg[k] = safe_args
                continue
            safe_cfg[k] = deepcopy(v)
        cleaned[name] = safe_cfg
    return cleaned, stripped


def merge_mcp_servers(existing: Optional[Dict[str, Any]], shared_sanitized: Dict[str, Any]) -> Dict[str, Any]:
    """合并目标账号已有 MCP 与脱敏共享 MCP：优先保留目标账号自带配置（含其自有密钥），仅补全缺失项。"""
    merged: Dict[str, Any] = deepcopy(existing) if isinstance(existing, dict) else {}
    if not isinstance(shared_sanitized, dict):
        return merged
    for name, cfg in shared_sanitized.items():
        if name not in merged:
            merged[name] = deepcopy(cfg)
    return merged


@dataclass(frozen=True)
class IsolatedTarget:
    """描述一个属于账号隔离层的受管文件或目录。"""

    key: str
    label: str
    path: Path
    keep_shell: bool = False
    skip_names: Set[str] = field(default_factory=set)
    note: str = "账号隔离数据"
    ignore_when_clean: Optional[Callable[[Path], bool]] = None


class LayeredProvider(ProviderContract):
    """基于「隔离层 vs 共享资产层」声明式模型的通用模板基类。"""

    def __init__(self, env: EnvironmentPaths, path_guard: PathGuard) -> None:
        self.env = env
        self.path_guard = path_guard
        self.register_managed_paths()

    # --- 子类需声明的精简钩子 ---

    def get_isolated_targets(self) -> List[IsolatedTarget]:
        return []

    def get_shared_dirs(self) -> List[Tuple[str, str, Path]]:
        """[(rel_key, display_name, live_path), ...]"""
        return []

    def get_shared_files(self) -> List[Tuple[str, str, Path]]:
        """[(rel_key, display_name, live_path), ...]"""
        return []

    def inspect_identity(self) -> Tuple[List[str], str]:
        """返回 (identity_markers, account_hint)。"""
        return [], ""

    def inspect_live_extra_shared(self) -> List[Dict[str, Any]]:
        return []

    def extract_extra_shared(self, shared_dir: Path) -> List[str]:
        return []

    def inspect_extra_shared(self, shared_dir: Path) -> List[Dict[str, Any]]:
        return []

    def has_login_material(self) -> bool:
        """Check for stored sign-in data. Only a client probe can verify a session."""
        return False

    def inherited_configs(self) -> Dict[str, Path]:
        return {}

    def apply_extra_shared(self, shared_dir: Path, *, refresh=frozenset()) -> List[str]:
        return []

    def extra_archive_sources(self) -> List[Tuple[str, Path]]:
        return []

    def extra_protected_preview(self) -> List[Dict[str, str]]:
        return []

    def _is_target_clean_ignored(self, target: IsolatedTarget) -> bool:
        return bool(target.ignore_when_clean and target.path.exists() and target.ignore_when_clean(target.path))

    # --- 统一模板实现（全部经过 PathGuard + 原子 staging 保护） ---

    def inspect_live_state(self) -> Dict[str, Any]:
        self.register_managed_paths()
        identity_markers, account_hint = self.inspect_identity()

        isolated_entries: List[Dict[str, Any]] = []
        total_files = 0
        total_bytes = 0

        for t in self.get_isolated_targets():
            if not t.path.exists() or self._is_target_clean_ignored(t):
                continue
            fc, fb = dir_stats(t.path, skip_names=t.skip_names)
            if fc == 0:
                continue
            total_files += fc
            total_bytes += fb
            isolated_entries.append(
                {"label": t.label, "path": str(t.path), "file_count": fc, "bytes": fb, "note": t.note}
            )

        shared_present: List[Dict[str, Any]] = []
        for _key, name, path in self.get_shared_dirs():
            if path.is_dir():
                fc, fb = dir_stats(path)
                shared_present.append({"name": name, "path": str(path), "file_count": fc, "bytes": fb})
        for _key, name, path in self.get_shared_files():
            if path.is_file():
                shared_present.append({"name": name, "path": str(path), "file_count": 1, "bytes": path.stat().st_size})
        shared_present.extend(self.inspect_live_extra_shared())

        has_identity = bool(identity_markers)
        return {
            "platform": self.platform_id,
            "detected": self.is_detected(),
            "has_identity": has_identity,
            "is_clean": not has_identity and total_files == 0,
            "account_hint": account_hint,
            "identity_markers": identity_markers,
            "isolated_entries": isolated_entries,
            "isolated_file_count": total_files,
            "isolated_bytes": total_bytes,
            "shared_present": shared_present,
        }

    def preview_plan(self, action: str) -> Dict[str, Any]:
        live = self.inspect_live_state()
        will_archive: List[Dict[str, str]] = []
        seen_paths: set[str] = set()
        for t in self.get_isolated_targets():
            if t.path.exists() and str(t.path) not in seen_paths:
                fc, _ = dir_stats(t.path, skip_names=t.skip_names)
                if fc > 0:
                    seen_paths.add(str(t.path))
                    will_archive.append({"label": t.label, "path": str(t.path)})
        for _key, p in self.extra_archive_sources():
            if p.exists() and str(p) not in seen_paths:
                seen_paths.add(str(p))
                will_archive.append({"label": p.name, "path": str(p)})

        protected = [{"label": "所有本地代码项目目录", "path": "物理禁止扫描与修改"}]
        protected.extend(self.extra_protected_preview())
        protected.extend(
            {"label": e["label"], "path": e["path"]}
            for e in self.env.discover_protected_ecosystems(self.protected_ecosystem_entries())
        )
        return {
            "action": action,
            "platform": self.platform_id,
            "will_archive": will_archive,
            "will_wipe_isolated": [{"label": it["label"], "path": it["path"]} for it in live["isolated_entries"]],
            "will_preserve_shared": [{"label": it["name"], "path": it["path"]} for it in live["shared_present"]],
            "protected_untouched": protected,
        }

    def collect_archive_sources(self) -> List[Tuple[str, Path]]:
        self.register_managed_paths()
        sources: List[Tuple[str, Path]] = []
        for t in self.get_isolated_targets():
            if not t.path.exists():
                continue
            if t.path.is_dir() and t.skip_names:
                skip = {s.lower() for s in t.skip_names}
                for child in sorted(t.path.iterdir(), key=lambda p: p.name.lower()):
                    if child.name.lower() in skip or child.is_symlink():
                        continue
                    sources.append((f"{t.key}__{child.name}", child))
            else:
                sources.append((t.key, t.path))
        for key, p in self.extra_archive_sources():
            if p.exists():
                sources.append((key, p))
        return sources

    def extract_shared_assets(self, shared_dir: Path) -> Dict[str, Any]:
        self.path_guard.assert_writable(shared_dir, must_within=self.env.shared_dir)
        shared_dir.mkdir(parents=True, exist_ok=True)
        extracted: List[str] = []

        for key, name, src in self.get_shared_dirs():
            if src.is_dir():
                copy_tree_replace(src, shared_dir / "dirs" / key, self.path_guard, must_within=self.env.shared_dir)
                extracted.append(name)
        for key, name, src in self.get_shared_files():
            if src.is_file():
                copy_file_safe(src, shared_dir / "files" / key, self.path_guard, must_within=self.env.shared_dir)
                extracted.append(name)
        extracted.extend(self.extract_extra_shared(shared_dir))
        return {"shared_dir": str(shared_dir), "extracted": extracted}

    def inspect_shared_assets(self, shared_dir: Path) -> Dict[str, Any]:
        items: List[Dict[str, Any]] = []
        if not shared_dir.exists():
            return {"shared_dir": str(shared_dir), "items": items}
        for key, name, _live in self.get_shared_dirs():
            p = shared_dir / "dirs" / key
            if p.is_dir():
                fc, fb = dir_stats(p)
                items.append(
                    {"name": name, "kind": "directory", "file_count": fc, "bytes": fb, "preview": sorted(c.name for c in p.iterdir())[:15]}
                )
        for key, name, _live in self.get_shared_files():
            p = shared_dir / "files" / key
            if p.is_file():
                items.append({"name": name, "kind": "file", "file_count": 1, "bytes": p.stat().st_size, "preview": []})
        items.extend(self.inspect_extra_shared(shared_dir))
        return {"shared_dir": str(shared_dir), "items": items}

    def save_isolated_slot(self, slot_dir: Path) -> List[str]:
        """原子保存隔离层快照：先写入同级 staging 目录，全部拷贝无误后再原子替换 slot_dir。"""
        self.register_managed_paths()
        if (slot_dir / "cli").exists() or (slot_dir / "cli").is_symlink():
            raise ValueError("该槽位包含旧版独立 CLI 目录（cli/），禁止用整机快照覆盖。")
        touched: List[str] = []

        def _populate(staging: Path) -> None:
            items_meta: List[Dict[str, Any]] = []
            payload = staging / "items"
            for t in self.get_isolated_targets():
                # Clean-state detection can ignore MCP-only files. A snapshot must
                # include them because wipe_isolated_state removes them too.
                if not t.path.exists():
                    continue
                fc, _ = dir_stats(t.path, skip_names=t.skip_names)
                if fc == 0:
                    continue
                dst = payload / t.key
                if t.path.is_file():
                    copy_file_safe(t.path, dst, self.path_guard, must_within=self.env.profiles_dir)
                    items_meta.append({"key": t.key, "path": str(t.path), "is_dir": False, "keep_shell": False, "skip_names": []})
                    touched.append(str(t.path))
                elif t.path.is_dir():
                    if t.skip_names:
                        skip = {s.lower() for s in t.skip_names}
                        dst.mkdir(parents=True, exist_ok=True)
                        for child in t.path.iterdir():
                            if child.name.lower() in skip or child.is_symlink():
                                continue
                            cdst = dst / child.name
                            if child.is_dir():
                                copy_tree_no_symlinks(child, cdst, self.path_guard, must_within=self.env.profiles_dir)
                            elif child.is_file():
                                copy_file_safe(child, cdst, self.path_guard, must_within=self.env.profiles_dir)
                    else:
                        copy_tree_no_symlinks(t.path, dst, self.path_guard, must_within=self.env.profiles_dir)
                    items_meta.append(
                        {
                            "key": t.key,
                            "path": str(t.path),
                            "is_dir": True,
                            "keep_shell": t.keep_shell,
                            "skip_names": sorted(t.skip_names),
                        }
                    )
                    touched.append(str(t.path))

            write_json_atomic(
                staging / "slot_meta.json",
                {"schema_version": 2, "platform": self.platform_id, "items": items_meta},
                self.path_guard,
                must_within=self.env.profiles_dir,
            )

        atomic_replace_dir(slot_dir, _populate, self.path_guard, must_within=self.env.profiles_dir)
        return touched

    def wipe_isolated_state(self) -> List[str]:
        self.register_managed_paths()
        touched: List[str] = []
        for t in self.get_isolated_targets():
            if not t.path.exists() and not t.path.is_symlink():
                continue
            if t.path.is_dir() and (t.keep_shell or t.skip_names):
                touched.extend(clear_dir_contents_safe(t.path, self.path_guard, skip_names=t.skip_names))
            elif remove_path_safe(t.path, self.path_guard):
                touched.append(str(t.path))
        return touched

    def prepare_slot(self, slot_dir: Path, expected: bool) -> list:
        """Validate every stored target before the caller changes the live environment."""
        self.register_managed_paths()
        if (slot_dir / "cli").exists() or (slot_dir / "cli").is_symlink():
            raise ValueError("该槽位包含旧版独立 CLI 目录（cli/），不可作为整机快照恢复。")
        manifest = slot_dir / "slot_meta.json"
        if not manifest.exists() and not expected and slot_dir.is_dir() and not any(slot_dir.iterdir()):
            return []
        self.path_guard.assert_writable(manifest, must_within=self.env.profiles_dir)
        if manifest.is_symlink():
            raise ValueError("快照清单不能指向其他位置。")
        meta = read_json_strict(manifest)
        if (not meta or meta.get("schema_version") != 2 or meta.get("platform") != self.platform_id
                or not isinstance(meta.get("items"), list) or expected != bool(meta["items"])):
            raise ValueError("快照清单缺失或不匹配。")
        payload = slot_dir / "items"
        targets = {t.key:t for t in self.get_isolated_targets()}
        plan, seen = [], set()
        for rec in meta["items"]:
            key = rec["key"]
            if not key or key in seen or Path(key).name != key or key in (".", ".."):
                raise ValueError("快照项目编号无效。")
            seen.add(key)
            target = targets.get(key) or self.missing_target(key)
            if not target or Path(rec["path"]) != target.path:
                raise ValueError("快照目标与客户端不匹配。")
            src = payload / key
            self.path_guard.assert_writable(src, must_within=slot_dir)
            self.path_guard.assert_writable(target.path)
            if src.is_symlink() or src.resolve() != src or not (src.is_dir() if rec["is_dir"] else src.is_file()):
                raise ValueError("快照文件损坏或缺失。")
            if src.is_dir() and not dir_stats(src)[0]:
                raise ValueError("快照目录缺少文件。")
            plan.append((src, target, rec["is_dir"]))
        if payload.exists() and {p.name for p in payload.iterdir()} != seen:
            raise ValueError("快照与清单不一致。")
        return plan

    @staticmethod
    def home_target(key, prefix, directory, protected):
        """Profiles can contain local files absent from the currently active account."""
        name = key.removeprefix(prefix)
        if (name != key and name and Path(name).name == name and name not in (".","..")
                and name.casefold() not in {p.casefold() for p in protected}):
            return IsolatedTarget(key=key, label=name, path=directory/name)
        return None

    def missing_target(self, key: str):
        return None

    def restore_isolated_slot(self, slot_dir: Path, *, plan=None) -> List[str]:
        if plan is None:
            plan = self.prepare_slot(slot_dir, (slot_dir / "items").exists())
        touched: List[str] = []
        for src, target, is_dir in plan:
            dst = self.path_guard.assert_writable(target.path)
            if is_dir:
                dst.mkdir(parents=True, exist_ok=True)
                if target.keep_shell or target.skip_names:
                    skip = {s.lower() for s in target.skip_names}
                    for child in src.iterdir():
                        if child.name.lower() in skip:
                            continue
                        cdst = dst / child.name
                        if child.is_dir():
                            copy_tree_replace(child, cdst, self.path_guard)
                        elif child.is_file():
                            copy_file_safe(child, cdst, self.path_guard)
                else:
                    copy_tree_replace(src, dst, self.path_guard)
            else:
                copy_file_safe(src, dst, self.path_guard)
            touched.append(str(dst))
        return touched

    def apply_shared_assets(self, shared_dir: Path, *, refresh=frozenset()) -> List[str]:
        self.register_managed_paths()
        touched: List[str] = []
        if not shared_dir.exists():
            return touched
        for key, _name, dst in self.get_shared_dirs():
            src = shared_dir / "dirs" / key
            if src.is_dir():
                copy_tree_replace(src, dst, self.path_guard)
                touched.append(str(dst))
        for key, _name, dst in self.get_shared_files():
            src = shared_dir / "files" / key
            if src.is_file():
                copy_file_safe(src, dst, self.path_guard)
                touched.append(str(dst))
        touched.extend(self.apply_extra_shared(shared_dir, refresh=refresh))
        return touched

    def restore_from_archive(self, archive_dir: Path, manifest: Dict[str, Any]) -> List[str]:
        self.register_managed_paths()
        touched: List[str] = []
        payload_dir = (archive_dir / "payload").resolve()
        target_by_path = {str(t.path).lower(): t for t in self.get_isolated_targets()}

        touched.extend(self.wipe_isolated_state())
        for rec in manifest.get("sources") or []:
            logical_key = rec.get("logical_key", "")
            orig_str = rec.get("original_path", "")
            if not logical_key or not orig_str:
                continue
            src = (payload_dir / logical_key).resolve()
            try:
                src.relative_to(payload_dir)
            except ValueError:
                continue
            if src == payload_dir or not src.exists():
                continue
            dst = Path(orig_str)
            self.path_guard.assert_writable(dst)
            matched_target = target_by_path.get(orig_str.lower())
            if rec.get("is_dir"):
                dst.mkdir(parents=True, exist_ok=True)
                if matched_target and (matched_target.keep_shell or matched_target.skip_names):
                    skip = matched_target.skip_names
                    clear_dir_contents_safe(dst, self.path_guard, skip_names=skip)
                    skip_lower = {s.lower() for s in skip}
                    for child in src.iterdir():
                        if child.name.lower() in skip_lower:
                            continue
                        cdst = dst / child.name
                        if child.is_dir():
                            copy_tree_replace(child, cdst, self.path_guard)
                        elif child.is_file():
                            copy_file_safe(child, cdst, self.path_guard)
                else:
                    copy_tree_replace(src, dst, self.path_guard)
            else:
                copy_file_safe(src, dst, self.path_guard)
            touched.append(str(dst))
        return touched
