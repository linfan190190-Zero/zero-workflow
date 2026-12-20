"""Read-only environment projections. Never initialize storage, touch the CLI or copy secrets into the UI."""
import hashlib
import json
import re
from pathlib import Path

from .core.paths import EnvironmentPaths

from ..client_runtime import PLATFORMS, proxy_address
_STATUS = {"standby": "备用", "active": "可用", "cooldown": "冷却中", "disabled": "已停用", "locked": "已锁定"}


def environment() -> EnvironmentPaths:
    from ..client_runtime import data_directory
    return EnvironmentPaths.from_system(Path(__file__).resolve().parents[3], data_root=data_directory())


def reference(ident: str) -> str:
    return hashlib.sha256(ident.encode()).hexdigest()


def _name(value: str) -> str:
    name = " ".join(str(value or "").split())
    return (name[:64] + "…" if len(name) > 64 else name) or "未命名账号"


def _safe_quota(value) -> dict | None:
    if not isinstance(value, dict) or not value.get("available"):
        return None
    windows = []
    for w in value.get("windows") or []:
        if not isinstance(w, dict):
            continue
        used = w.get("used_pct")
        rem = w.get("remaining_pct")
        if type(used) is not int or type(rem) is not int:
            continue
        windows.append({
            "id": str(w.get("id") or "")[:40],
            "group": str(w.get("group") or "")[:32],
            "window": str(w.get("window") or "")[:16],
            "label": str(w.get("label") or "")[:40],
            "used_pct": max(0, min(100, used)),
            "remaining_pct": max(0, min(100, rem)),
            "resets_at": str(w.get("resets_at") or "")[:40],
        })
    if not windows:
        return None
    is_cached = bool(value.get("cached"))
    return {
        "available": True,
        "plan": str(value.get("plan") or "")[:24],
        "windows": windows,
        "fetched_at": str(value.get("fetched_at") or "")[:40],
        "source": str(value.get("source") or "")[:24],
        "cached": is_cached,
        "live": bool(value.get("live", not is_cached)),
        "stale_reason": str(value.get("stale_reason") or "")[:32],
    }


def _client(platform: dict, pid: str) -> dict:
    current = ""
    rows = []
    raw_accounts = platform.get("accounts", [])
    active_private = any(
        row["id"] == platform.get("active_account_id") and row.get("login_mode") == "private"
        for row in raw_accounts
    )
    ip_owners: dict[str, list[str]] = {}
    for row in raw_accounts:
        if not row.get("login_mode") or row.get("archived_at"):
            continue
        ip = str(row.get("last_verified_ip") or "").strip()
        if ip:
            ip_owners.setdefault(ip, []).append(row.get("name") or "未命名账号")

    for row in raw_accounts:
        ident = row["id"]
        is_legacy = not bool(row.get("login_mode"))
        label = row["name"] if not is_legacy else _name(row["name"])
        active = ident == platform.get("active_account_id")
        if active:
            current = label
        ip = str(row.get("last_verified_ip") or "").strip()
        conflicts = [n for n in ip_owners.get(ip, []) if n != label] if (ip and not is_legacy and not row.get("archived_at")) else []
        info = {"mode": "legacy"} if is_legacy else dict(
            mode=row["login_mode"], email=row.get("email", ""), notes=row.get("notes", ""),
            proxy=proxy_address(row.get("proxy_url", "")), last=row.get("last_used_at"),
            checked=row.get("checked_at"), ip=ip,
            country=row.get("country", ""), source=row.get("source", ""),
            verified=bool(row.get("verified", row.get("email") and not row.get("identity_unverified"))),
            identity_unverified=bool(row.get("identity_unverified")),
            auth_state=row.get("auth_state", ""),
            quota=_safe_quota(row.get("quota")),
            ip_conflict=conflicts,
        )
        if pid == "antigravity" and not active and info.get("quota"):
            # A previous live reading becomes historical as soon as the slot is inactive.
            info["quota"].update(cached=True, live=False, stale_reason="standby_cached")
        rows.append({**info, "archived": row.get("archived_at", ""),
            "ref": reference(ident),
            "name": label, "active": active, "legacy": is_legacy,
            "switchable": (not active_private and row.get("login_mode") != "private"
                           and not row.get("archived_at") and not is_legacy and not active
                           and row.get("status") not in ("locked", "disabled")),
            "status": _STATUS.get(row.get("status"), "未标记"),
            "snapshot": row.get("has_snapshot") is True,
        })
    return {"current": current, "accounts": rows}


def read_registry(source: Path) -> tuple[dict, str]:
    if source.is_symlink():
        raise ValueError
    if not source.exists():
        return {}, "empty"
    if not source.is_file() or source.resolve().parent != source.parent.resolve():
        raise ValueError
    with source.open("rb") as file:
        raw = file.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError
    state = json.loads(raw)
    if state["schema_version"] != 2 or not isinstance(state["platforms"],dict):
        raise ValueError
    return state["platforms"], hashlib.sha256(raw).hexdigest()


def pending_cleanup(env, pid, platform):
    """Never offer to purge a staged folder if registry rollback is still possible."""
    registered = {row["id"] for row in platform.get("accounts", [])}
    parent = env.profiles_dir / pid
    if parent.resolve() != parent.absolute():
        return
    for path in parent.glob(".deleting-*"):
        match = re.fullmatch(r"\.deleting-([a-z0-9_-]{1,48})-[0-9a-f]{16}", path.name)
        if match and match[1] not in registered and path.is_dir() and not path.is_symlink():
            yield reference(path.name), path


def box_summary() -> dict:
    try:
        env = environment()
        platforms, revision = read_registry(env.state_file)
        clients = [_client(platforms.get(pid, {}), pid) for pid in PLATFORMS]
        for pid, client in zip(PLATFORMS, clients):
            client["cleanup"] = [ticket for ticket, _ in pending_cleanup(env, pid, platforms.get(pid, {}))]
        return dict(available=True, clients=clients, revision=revision, error="")
    except (OSError, ValueError, KeyError, AttributeError, TypeError, RuntimeError):
        return dict(available=False, clients=[_client({}, pid) for pid in PLATFORMS],
                    error="无法安全读取账号记录，请检查本机数据目录与版本。")
