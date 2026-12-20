"""全量无损归档与时光机管理模块（带严格拷贝失败中止、SHA-256 清单、子目录边界锁与强二次确认删除）。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .audit import utc_now_iso
from .fs_ops import rmtree_safe, write_json_atomic
from .paths import PathGuard, validate_platform_id

ARCHIVE_KIND_LIVE = "live_snapshot"
ARCHIVE_KIND_DELETED_SLOT = "deleted_slot_backup"


class ArchiveIncompleteError(RuntimeError):
    """严格模式下归档存在文件拷贝失败时抛出，坚决阻止上层在残缺备份后执行清空。"""

    def __init__(self, message: str, *, failed_files: List[Dict[str, Any]]) -> None:
        super().__init__(message)
        self.failed_files = failed_files


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_segment(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", text.strip()).strip("-")
    return cleaned[:40] or "snapshot"


class ArchiveManager:
    """严格锁死于 archives_dir 边界的归档仓库。"""

    def __init__(self, archives_dir: Path, path_guard: PathGuard) -> None:
        self.archives_dir = archives_dir
        self.path_guard = path_guard
        self.path_guard.assert_writable(self.archives_dir)

    def create_archive(
        self,
        *,
        platform: str,
        reason: str,
        account_id: Optional[str],
        account_name: str,
        sources: List[Tuple[str, Path]],
        archive_kind: str = ARCHIVE_KIND_LIVE,
        strict: bool = True,
        extra_metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        pid = validate_platform_id(platform)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        archive_id = f"{ts}_{_safe_segment(reason)}_{_safe_segment(account_id or account_name)}"
        archive_dir = self.archives_dir / pid / archive_id
        self.path_guard.assert_writable(archive_dir, must_within=self.archives_dir)

        payload_dir = archive_dir / "payload"
        payload_dir.mkdir(parents=True, exist_ok=True)

        files_manifest: List[Dict[str, Any]] = []
        failed_files: List[Dict[str, Any]] = []
        source_records: List[Dict[str, Any]] = []
        total_bytes = 0

        for logical_key, src_path in sources:
            if not src_path.exists() or src_path.is_symlink():
                continue

            dest_base = payload_dir / logical_key
            self.path_guard.assert_writable(dest_base, must_within=archive_dir)

            if src_path.is_file():
                dest_base.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.copy2(src_path, dest_base)
                    size = dest_base.stat().st_size
                    total_bytes += size
                    files_manifest.append(
                        {
                            "logical_key": logical_key,
                            "rel_path": logical_key,
                            "original_path": str(src_path),
                            "size": size,
                            "sha256": sha256_file(dest_base),
                        }
                    )
                    source_records.append(
                        {"logical_key": logical_key, "original_path": str(src_path), "is_dir": False}
                    )
                except OSError as exc:
                    failed_files.append({"rel_path": logical_key, "original_path": str(src_path), "error": str(exc)})
            elif src_path.is_dir():
                dest_base.mkdir(parents=True, exist_ok=True)
                source_records.append(
                    {"logical_key": logical_key, "original_path": str(src_path), "is_dir": True}
                )
                def _on_walk_error(exc: OSError, lkey: str = logical_key, base_src: Path = src_path) -> None:
                    failed_files.append(
                        {
                            "rel_path": lkey,
                            "original_path": str(getattr(exc, "filename", None) or base_src),
                            "error": str(exc),
                        }
                    )

                for root, dirs, filenames in os.walk(src_path, followlinks=False, onerror=_on_walk_error):
                    root_path = Path(root)
                    dirs[:] = [d for d in dirs if not (root_path / d).is_symlink()]
                    for fname in filenames:
                        src_file = root_path / fname
                        if src_file.is_symlink():
                            continue
                        rel = src_file.relative_to(src_path)
                        dst_file = dest_base / rel
                        dst_file.parent.mkdir(parents=True, exist_ok=True)
                        rel_str = str(Path(logical_key) / rel).replace("\\", "/")
                        try:
                            shutil.copy2(src_file, dst_file)
                            size = dst_file.stat().st_size
                            total_bytes += size
                            files_manifest.append(
                                {
                                    "logical_key": logical_key,
                                    "rel_path": rel_str,
                                    "original_path": str(src_file),
                                    "size": size,
                                    "sha256": sha256_file(dst_file),
                                }
                            )
                        except OSError as exc:
                            failed_files.append({"rel_path": rel_str, "original_path": str(src_file), "error": str(exc)})

        if strict and failed_files:
            # 清理残缺归档目录，防止误以为是完整备份
            rmtree_safe(archive_dir, ignore_errors=True)
            sample = failed_files[0]
            raise ArchiveIncompleteError(
                f"归档中止：有 {len(failed_files)} 个文件因被占用或权限受限无法备份"
                f"（例如 {sample['original_path']}：{sample['error']}）。为保护数据安全，已停止后续清理操作。",
                failed_files=failed_files,
            )

        manifest: Dict[str, Any] = {
            "archive_id": archive_id,
            "platform": pid,
            "archive_kind": archive_kind,
            "restorable_to_live": archive_kind == ARCHIVE_KIND_LIVE,
            "reason": reason,
            "account_id": account_id,
            "account_name": account_name,
            "created_at": utc_now_iso(),
            "file_count": len(files_manifest),
            "failed_count": len(failed_files),
            "total_bytes": total_bytes,
            "archive_dir": str(archive_dir),
            "sources": source_records,
            "metadata": extra_metadata or {},
            "files": files_manifest,
            "failed_files": failed_files,
        }
        write_json_atomic(archive_dir / "manifest.json", manifest, self.path_guard, must_within=self.archives_dir)
        return manifest

    def list_archives(self, platform: Optional[str] = None) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        if not self.archives_dir.exists():
            return results
        if platform is not None:
            pid = validate_platform_id(platform)
            platform_dirs = [self.archives_dir / pid]
        else:
            platform_dirs = [p for p in self.archives_dir.iterdir() if p.is_dir()]

        for pdir in platform_dirs:
            if not pdir.exists():
                continue
            for adir in pdir.iterdir():
                manifest_file = adir / "manifest.json"
                if (not manifest_file.is_file() or manifest_file.is_symlink() or adir.is_symlink()
                        or manifest_file.resolve().parent != adir.absolute()):
                    continue
                try:
                    data = json.loads(manifest_file.read_text(encoding="utf-8"))
                    if not isinstance(data, dict) or data.get("archive_id") != adir.name or data.get("platform") != pdir.name:
                        continue
                    summary = {k: v for k, v in data.items() if k != "files"}
                    summary["archive_dir"] = str(adir)
                    summary.setdefault("archive_kind", ARCHIVE_KIND_LIVE)
                    summary.setdefault("restorable_to_live", summary["archive_kind"] == ARCHIVE_KIND_LIVE)
                    results.append(summary)
                except (OSError, json.JSONDecodeError):
                    continue
        results.sort(key=lambda item: (item.get("created_at", ""), item.get("archive_id", "")), reverse=True)
        return results

    def get_archive(self, platform: str, archive_id: str) -> Dict[str, Any]:
        archive_dir = self._resolve_archive_dir(platform, archive_id)
        manifest_file = archive_dir / "manifest.json"
        if not manifest_file.is_file():
            raise FileNotFoundError(f"未找到归档：{archive_id}")
        data = json.loads(manifest_file.read_text(encoding="utf-8"))
        data["archive_dir"] = str(archive_dir)
        data.setdefault("archive_kind", ARCHIVE_KIND_LIVE)
        data.setdefault("restorable_to_live", data["archive_kind"] == ARCHIVE_KIND_LIVE)
        return data

    def _resolve_archive_dir(self, platform: str, archive_id: str) -> Path:
        pid = validate_platform_id(platform)
        cleaned_id = str(archive_id or "").strip()
        if not cleaned_id or cleaned_id in (".", "..") or "/" in cleaned_id or "\\" in cleaned_id or ".." in cleaned_id:
            raise ValueError("非法的归档 ID")
        candidate = self.archives_dir / pid / cleaned_id
        self.path_guard.assert_writable(candidate, must_within=self.archives_dir)
        return candidate

    def verify_payload(self, manifest: dict) -> None:
        """Reject missing, modified or unlisted files before touching a live environment."""
        payload = Path(manifest["archive_dir"]) / "payload"
        expected = {f["rel_path"].replace("\\", "/"): f["sha256"] for f in manifest["files"]}
        if not expected or manifest.get("failed_count") or len(expected) != manifest["file_count"]:
            raise ValueError("归档为空或不完整")
        if payload.resolve() != payload.absolute():
            raise ValueError("归档目录无效")
        for path in payload.rglob("*"):
            if path.is_symlink() or path.resolve() != path.absolute():
                raise ValueError("归档中包含链接")
            if path.is_file() and sha256_file(path) != expected.pop(path.relative_to(payload).as_posix(), None):
                raise ValueError("归档内容已发生变化")
        if expected:
            raise ValueError("归档文件缺失")
        keys = {f["logical_key"] for f in manifest["files"]}
        sources = {item["logical_key"] for item in manifest["sources"]}
        if not keys.issubset(sources) or len(sources) != len(manifest["sources"]):
            raise ValueError("归档来源缺失")
        for item in manifest["sources"]:
            target = Path(item["original_path"])
            self.path_guard.assert_writable(target)
            key = item["logical_key"]
            if not key or Path(key).name != key or key in {".", ".."}:
                raise ValueError("归档来源无效")
            if item["is_dir"] and key not in keys and not (payload / key).exists():
                # Legacy manifests included empty directories without payload entries.
                continue
            if not (payload / key).exists() or (payload / key).is_dir() != item["is_dir"]:
                raise ValueError("归档来源无效")

    def delete_archive(self, platform: str, archive_id: str, confirm_text: str) -> Dict[str, Any]:
        detail = self.get_archive(platform, archive_id)
        expected_tokens = {detail.get("account_name", "").strip(), archive_id}
        expected_tokens.discard("")
        if confirm_text.strip() not in expected_tokens:
            raise ValueError(f"二次确认不匹配：请输入账号名「{detail.get('account_name')}」或归档 ID。")
        archive_dir = self._resolve_archive_dir(platform, archive_id)
        rmtree_safe(archive_dir)
        return {
            "deleted": True,
            "archive_id": archive_id,
            "account_name": detail.get("account_name"),
            "archive_dir": str(archive_dir),
        }
