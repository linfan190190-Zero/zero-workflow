"""Account metadata only. Login and token storage belong to the installed CLI."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import ipaddress
import secrets

from ..client_runtime import HOME_KEYS, profile_dir, proxy_address
from ..errors import ZeroWorkflowError
from ..quota_parser import clear_quota_cache
from .archives import (
    _assert_no_links_within,
    create_profile_archive,
    delete_archive,
    find_archive_id,
    list_archives,
    restore_profile_archive,
    rmtree_guarded,
    staged_reset_profile,
)
from .core.audit import utc_now_iso
from .core.network import NetworkGuard
from .core.paths import PathGuard
from .core.store import AppStore
from .endpoints import PROBES
from .env_switch import inspect_running_processes, switch_live_environment
from .inventory import PLATFORMS, environment, read_registry, reference
from .locking import BoxBusy, exclusive_store

ACTIONS = {
    "profile-add", "profile-edit", "profile-delete", "profile-logout",
    "profile-shelve", "profile-unshelve", "profile-cleanup",
    "profile-login", "profile-verify", "profile-activate",
    "profile-network", "profile-check",
    "profile-archives", "profile-archive", "profile-archive-restore",
    "profile-archive-delete", "profile-reset",
    "profile-switch", "profile-quota", "profile-adopt",
}


def _text(value, limit):
    if not isinstance(value, str) or len(value) > limit or (value and not value.isprintable()):
        raise ZeroWorkflowError("请检查账号名称和备注。")
    return value.strip()


def _new(mode, name, proxy="", notes=""):
    return dict(
        id=secrets.token_hex(12), login_mode=mode, name=name, proxy_url=proxy,
        notes=notes, status="standby", created_at=utc_now_iso(), has_snapshot=False,
        email="", verified=False, identity_unverified=False,
        auth_state="pending" if mode in ("private", "live") else "",
    )


def _auth_state_message(state):
    return {
        "missing": "未检测到 CLI，请先安装对应的命令行工具。",
        "out": "CLI 尚未登录，请先完成官方登录。",
        "expired": "该账号登录已过期，请重新登录。",
        "error": "检测 CLI 登录状态失败，请稍后重试。",
        "unknown": "暂未确认 CLI 登录状态，请在客户端核对后重试。",
    }.get(state, "暂未确认 CLI 登录状态。")


def _test_network(pid, proxy):
    provider = PROBES[pid]
    result = NetworkGuard().check_exit_ip(
        proxy, network_mode="proxy" if proxy else "system", timeout=4,
        endpoints=list(provider.urls), platform=pid,
        probe_precision=provider.precision,
        connectivity_url=provider.connectivity)
    if not result["ok"]:
        raise ZeroWorkflowError("未能检测出口 IP。请检查网络连接、代理地址和端口后重试。")
    return dict(last_verified_ip=str(ipaddress.ip_address(result["ip"])),
                country=result.get("country", ""), source=result.get("endpoint_host", ""),
                reachable=(result.get("connectivity") or {}).get("ok"), checked_at=utc_now_iso())


def _find(platform, ref, *, allow_legacy=False):
    active = platform.get("active_account_id")
    if ref == "current":
        for row in platform.get("accounts", []):
            if row["id"] == active and row.get("login_mode"):
                return row
        return None
    for row in platform.get("accounts", []):
        if reference(row["id"]) == ref:
            if not row.get("login_mode") and not allow_legacy:
                raise ZeroWorkflowError("旧版账号记录与独立 CLI 账号分开管理，不支持此操作。")
            return row
    raise ZeroWorkflowError("这个账号已变更，请刷新列表。")


def _check_identity(platform, row, email):
    if row.get("login_mode") != "default" and row.get("email"):
        if not email:
            raise ZeroWorkflowError("未能读取登录邮箱，无法核实是否为原绑定账号，已阻止切换。")
        if row["email"].casefold() != email.casefold():
            raise ZeroWorkflowError("登录身份与目标账号不一致，请核对邮箱后重试。")
    if email and any(
        r is not row and r.get("login_mode") and r.get("email", "").casefold() == email.casefold()
        for r in platform.get("accounts", [])
    ):
        raise ZeroWorkflowError("这个邮箱已在账号列表中，请选择对应账号。")


def _change(platform, data, pid, env, guard, verified, network, created_slots):
    op, ref = data["action"], data.get("ref", "current")
    rows = platform["accounts"]
    row = _find(platform, ref, allow_legacy=op in ("profile-delete", "profile-adopt"))
    if not row and op not in ("profile-add", "profile-edit", "profile-network", "profile-check"):
        raise ZeroWorkflowError("请先选择账号。")

    if op == "profile-adopt":
        row["login_mode"] = "live"
        if row.get("status") in ("locked", "disabled") and data.get("unlock", True):
            row["status"] = "standby"
        row.setdefault("email", "")
        row.setdefault("verified", False)
        row.setdefault("identity_unverified", False)
        row.setdefault("auth_state", "unknown" if row.get("has_snapshot") else "pending")
        return dict(ref=reference(row["id"]), mode="live", message="已启用该账号管理")

    if op in ("profile-shelve", "profile-unshelve"):
        if row["id"] == platform.get("active_account_id"):
            raise ZeroWorkflowError("请先切换到其他账号。")
        if op == "profile-shelve":
            row["archived_at"] = utc_now_iso()
        else:
            row.pop("archived_at", None)
            row.update(verified=False, identity_unverified=True, auth_state="unknown")
        return {"ref": reference(row["id"])}

    if op == "profile-logout":
        row.update(verified=False, identity_unverified=False, auth_state=verified["state"])
        if row["login_mode"] == "default":
            row["email"] = ""
        return {"state": verified["state"]}

    if op == "profile-delete":
        if row["id"] == platform.get("active_account_id"):
            raise ZeroWorkflowError("请先切换到其他账号。")
        rows.remove(row)
        return {"message": "已删除本机账号记录"}

    if op == "profile-reset":
        if row.get("login_mode") != "private" or pid not in HOME_KEYS:
            raise ZeroWorkflowError("仅支持重置 Zero Dex 管理的独立 CLI 账号。")
        if row["id"] == platform.get("active_account_id"):
            raise ZeroWorkflowError("无法重置当前正在使用的账号，请先切换到其他账号。")
        row.update(
            email="", verified=False, identity_unverified=False,
            auth_state="pending", last_used_at=None, status="standby",
        )
        return dict(ref=reference(row["id"]), message="账号已初始化，请重新登录。")

    if row is None:
        row = _new("default", "本机默认账号")
        known = verified.get("email", "")
        row.update(status="active", email=known, verified=bool(known),
                   auth_state="in" if known else "")
        platform.update(active_account_id=row["id"], initialized=True)
        rows.append(row)

    if op == "profile-add":
        env_mode = data.get("env_mode")
        if env_mode == "live":
            mode = "live"
        else:
            mode = "private" if pid in HOME_KEYS else "manual"
        row = _new(mode, "", proxy_address(data.get("proxy", "")))
        rows.append(row)
    if op in ("profile-add", "profile-edit"):
        name = _text(data.get("name", ""), 40) or row["name"]
        if not name:
            names = {r["name"] for r in rows}
            name = next(f"账号 {n}" for n in range(2, len(rows) + 3) if f"账号 {n}" not in names)
        if any(r is not row and r.get("login_mode") and r["name"].casefold() == name.casefold() for r in rows):
            raise ZeroWorkflowError("已存在同名账号，请换一个名称。")
        row.update(name=name, notes=_text(data.get("notes", row.get("notes", "")), 160))
    if op == "profile-add" and row["login_mode"] == "private":
        folder = profile_dir(env.data_root, pid, row)
        _assert_no_links_within(folder, env.profiles_dir, guard)
        folder.mkdir(mode=0o700, parents=True, exist_ok=False)
        created_slots.append(folder.parent)
    if op == "profile-network":
        row.update(proxy_url=proxy_address(data.get("proxy", "")), last_verified_ip="",
                   country="", checked_at=None, source="")
    if op == "profile-check":
        row.update(network)
    if op == "profile-verify":
        email = verified.get("email", "")
        if email:
            _check_identity(platform, row, email)
            row.update(email=email, verified=True, identity_unverified=False,
                       auth_state="in", verified_at=utc_now_iso())
        else:
            row.update(auth_state="unverified_identity", verified=False)
        return dict(ref=reference(row["id"]), verified=bool(email), state="in", email=email)
    if op == "profile-activate":
        email = verified.get("email", "")
        _check_identity(platform, row, email)
        for other in rows:
            if other["id"] == platform.get("active_account_id") and other.get("login_mode") and other.get("status") == "active":
                other["status"] = "standby"
        row.update(last_used_at=utc_now_iso(), status="active")
        if email:
            row.update(email=email, verified=True, identity_unverified=False, auth_state="in")
        else:
            row.update(verified=False, identity_unverified=True, auth_state="unverified_identity")
        platform["active_account_id"] = row["id"]
    return dict(ref=reference(row["id"]), mode=row["login_mode"], message="已更新账号")


def profile_action(
    data,
    *,
    login,
    verify,
    known_email=None,
    logout=None,
    prepare_removal=None,
    quota_fn=None,
    invalidate_cache=None,
):
    """I/O outside the lock. Recheck revision under lock before any mutation."""
    idx, op = data.get("client"), data.get("action")
    if type(idx) is not int or idx not in range(len(PLATFORMS)) or op not in ACTIONS:
        raise ZeroWorkflowError("请确认账号操作。")
    pid = PLATFORMS[idx]
    try:
        env = environment()
        guard = PathGuard(env)
        if op == "profile-archives":
            return {"items": list_archives(env, guard, pid)}

        if op == "profile-quota":
            if quota_fn is None:
                raise ZeroWorkflowError("当前环境不支持实时额度查询。")
            platforms, _ = read_registry(env.state_file)
            platform = platforms.get(pid, {})
            active_id = platform.get("active_account_id")
            scope = data.get("scope", "single")
            force = bool(data.get("force", True))
            targets: list[tuple[str | None, dict, bool]] = []
            if scope == "all":
                real_rows = [r for r in platform.get("accounts", []) if r.get("login_mode") and not r.get("archived_at")]
                if not real_rows:
                    targets.append((None, _new("default", "本机默认账号"), True))
                else:
                    for r in real_rows:
                        targets.append((r["id"], r, r["id"] == active_id))
            else:
                row = _find(platform, data.get("ref", "current"))
                if row is None:
                    targets.append((None, _new("default", "本机默认账号"), True))
                else:
                    targets.append((row["id"], row, row["id"] == active_id))

            fetched: dict[str | None, dict] = {}
            out: dict[str, dict] = {}
            if len(targets) > 1:
                def _run_one(item):
                    ident, target_row, is_active = item
                    return ident, quota_fn(idx, target_row, env.data_root, active=is_active, force=force)
                with ThreadPoolExecutor(max_workers=min(4, len(targets))) as pool:
                    results_list = list(pool.map(_run_one, targets))
            else:
                results_list = [
                    (ident, quota_fn(idx, target_row, env.data_root, active=is_active, force=force))
                    for ident, target_row, is_active in targets
                ]
            cached_count = 0
            for ident, q in results_list:
                ref_key = reference(ident) if ident else "current"
                out[ref_key] = q
                if q.get("available"):
                    if q.get("cached"):
                        cached_count += 1
                    else:
                        fetched[ident] = q

            if fetched:
                guard.assert_writable(env.data_root)
                with exclusive_store(env.data_root):
                    store = AppStore(env.state_file, env.profiles_dir, guard)

                    def _save_quotas(p):
                        if p.get("active_account_id") != active_id:
                            raise ZeroWorkflowError("账号已变更，请刷新后再操作。")
                        rows = p["accounts"]
                        if None in fetched and not any(r.get("login_mode") for r in rows):
                            default_row = _new("default", "本机默认账号")
                            default_row.update(status="active", quota=fetched[None])
                            if known_email:
                                em = known_email(idx)
                                if em:
                                    default_row.update(email=em, verified=True, auth_state="in")
                            p.update(active_account_id=default_row["id"], initialized=True)
                            rows.append(default_row)
                        for r in rows:
                            if r["id"] in fetched:
                                r["quota"] = fetched[r["id"]]
                        return {"updated": len(fetched)}

                    store.profile_change(pid, _save_quotas)
            return {"results": out, "updated": len(fetched), "cached_count": cached_count}

        if data.get("confirm") is not True:
            raise ZeroWorkflowError("请确认账号操作。")

        def current():
            platforms, revision = read_registry(env.state_file)
            if data.get("revision") != revision:
                raise ZeroWorkflowError("账号已变更，请刷新后再操作。")
            return platforms.get(pid, {})

        platform = current()
        ref = data.get("ref", "current")
        row = None if op == "profile-archive-delete" else _find(platform, ref, allow_legacy=op in ("profile-delete", "profile-adopt"))
        if row and row.get("archived_at") and op not in ("profile-delete", "profile-unshelve"):
            raise ZeroWorkflowError("请先恢复已归档的账号。")
        auth, network = {}, {}
        if not row and known_email and op in ("profile-add", "profile-edit", "profile-network"):
            auth["email"] = known_email(idx)

        if op == "profile-switch":
            if not row or row.get("status") in ("locked", "disabled"):
                raise ZeroWorkflowError("账号未就绪或已停用。")
            if row["id"] == platform.get("active_account_id"):
                raise ZeroWorkflowError("已经是当前正在使用的账号。")
            if row.get("login_mode") == "private":
                raise ZeroWorkflowError("旧版独立 CLI 环境暂不支持整机切换，请保留原账号数据。")
            auto_close = bool(data.get("auto_close", False))
            force_close = bool(data.get("force_close", False))
            guard.assert_writable(env.data_root)
            with exclusive_store(env.data_root):
                platform_now = current()
                target_now = _find(platform_now, ref)
                if not target_now:
                    raise ZeroWorkflowError("目标账号不存在，请刷新列表。")
                if target_now.get("login_mode") == "private":
                    raise ZeroWorkflowError("旧版独立 CLI 环境暂不支持整机切换，请保留原账号数据。")
                store = AppStore(env.state_file, env.profiles_dir, guard)
                current_id = platform_now.get("active_account_id")
                active_row = next(
                    (r for r in platform_now.get("accounts", []) if r["id"] == current_id and r.get("login_mode")),
                    None,
                )
                if active_row and active_row.get("login_mode") == "private":
                    raise ZeroWorkflowError("当前处于旧版独立 CLI 账号，不支持整机环境切换。")

                pending_default: dict | None = None
                if not active_row:
                    known = known_email(idx) if known_email else ""
                    pending_default = _new("default", "本机默认账号")
                    pending_default.update(
                        status="active",
                        email=known,
                        verified=bool(known),
                        auth_state="in" if known else "",
                    )
                    current_id = pending_default["id"]

                def _commit_on_switch(sw_res):
                    def _commit_switch(p):
                        if pending_default is not None and not any(r["id"] == pending_default["id"] for r in p["accounts"]):
                            p["accounts"].insert(0, dict(pending_default))
                        for other in p["accounts"]:
                            if other["id"] == current_id:
                                other["has_snapshot"] = sw_res["saved_current"]
                                if other.get("status") == "active":
                                    other["status"] = "standby"
                            if other["id"] == target_now["id"]:
                                other["status"] = "active"
                                other["last_used_at"] = utc_now_iso()
                                other["has_snapshot"] = sw_res["restored_snapshot"]
                                other["inherited_configs"] = sw_res["inherited_configs"]
                                if sw_res["is_fresh_blank_slot"]:
                                    other.update(auth_state="pending", verified=False)
                                    other.pop("quota", None)
                                elif other.get("auth_state") == "pending":
                                    other["auth_state"] = "unknown"
                        p["active_account_id"] = target_now["id"]
                        p["initialized"] = True
                        return dict(ref=reference(target_now["id"]), name=target_now["name"])

                    return store.profile_change(pid, _commit_switch)

                sw = switch_live_environment(
                    env,
                    guard,
                    pid,
                    current_id=current_id,
                    target_id=target_now["id"],
                    target_expected_snapshot=bool(target_now.get("has_snapshot")),
                    target_inherited=target_now.get("inherited_configs"),
                    target_auth_state=target_now.get("auth_state", ""),
                    auto_close=auto_close,
                    force_close=force_close,
                    clear_credentials=True,
                    on_commit=_commit_on_switch,
                )
                if sw.get("needs_close"):
                    return sw
                committed = sw["committed"]
            clear_quota_cache(pid)
            if invalidate_cache:
                invalidate_cache(idx)
            shared_ok = bool(sw.get("shared_preserved"))
            if sw.get("is_fresh_blank_slot"):
                msg = (
                    "已切入干净的新账号环境，Skills 与规则已保留，请登录新账号。"
                    if shared_ok
                    else "已切入干净的新账号环境，但部分共享配置未能完整恢复，请查看提醒后登录新账号。"
                )
            else:
                msg = (
                    f"已切换到「{committed['name']}」，Skills 与规则已自动保留。"
                    if shared_ok
                    else f"已切换到「{committed['name']}」，但部分共享配置未能完整恢复，请查看提醒。"
                )
            return {
                **committed,
                "switched": True,
                "needs_close": False,
                "needs_force_close": False,
                "is_fresh_blank_slot": bool(sw.get("is_fresh_blank_slot")),
                "shared_preserved": shared_ok,
                "warnings": sw.get("warnings", []),
                "message": msg,
            }

        if op == "profile-add" and data.get("env_mode") == "live" and data.get("switch_now") is True:
            auto_close = bool(data.get("auto_close", False))
            force_close = bool(data.get("force_close", False))
            running = inspect_running_processes(env, guard, pid)
            if running and not auto_close:
                return {
                    "needs_close": True,
                    "needs_force_close": False,
                    "switched": False,
                    "processes": [{"pid": p.get("pid"), "name": p.get("name") or pid} for p in running],
                    "platform_name": ("Codex", "Claude Code", "Antigravity")[idx],
                }
            guard.assert_writable(env.data_root)
            with exclusive_store(env.data_root):
                platform_now = current()
                store = AppStore(env.state_file, env.profiles_dir, guard)
                existing_rows = list(platform_now.get("accounts", []))
                active_id = platform_now.get("active_account_id")
                active_row = next(
                    (r for r in existing_rows if r["id"] == active_id and r.get("login_mode")),
                    None,
                )
                if active_row and active_row.get("login_mode") == "private":
                    raise ZeroWorkflowError("当前处于旧版独立 CLI 账号，不支持整机环境切换。")

                pending_default = None
                if not active_row:
                    known = auth.get("email", "")
                    pending_default = _new("default", "本机默认账号")
                    pending_default.update(
                        status="active",
                        email=known,
                        verified=bool(known),
                        auth_state="in" if known else "",
                    )
                    active_id = pending_default["id"]
                    existing_rows.append(pending_default)

                new_row = _new("live", "", proxy_address(data.get("proxy", "")))
                name = _text(data.get("name", ""), 40)
                if not name:
                    names = {r["name"] for r in existing_rows}
                    name = next(f"账号 {n}" for n in range(2, len(existing_rows) + 3) if f"账号 {n}" not in names)
                if any(r.get("login_mode") and r["name"].casefold() == name.casefold() for r in existing_rows):
                    raise ZeroWorkflowError("已存在同名账号，请换一个名称。")
                new_row.update(name=name, notes=_text(data.get("notes", ""), 160))
                new_id, new_name = new_row["id"], new_row["name"]

                def _commit_add_and_switch(sw_res):
                    def _activate_new(p):
                        rows = p["accounts"]
                        if pending_default is not None and not any(r["id"] == pending_default["id"] for r in rows):
                            rows.insert(0, dict(pending_default))
                        if any(r.get("login_mode") and r["name"].casefold() == new_name.casefold() for r in rows):
                            raise ZeroWorkflowError("已存在同名账号，请换一个名称。")
                        created = dict(new_row)
                        created["status"] = "active"
                        created["last_used_at"] = utc_now_iso()
                        created["auth_state"] = "pending"
                        created["inherited_configs"] = sw_res["inherited_configs"]
                        rows.append(created)
                        for r in rows:
                            if r["id"] == active_id:
                                r["has_snapshot"] = sw_res["saved_current"]
                                if r.get("status") == "active":
                                    r["status"] = "standby"
                        p["active_account_id"] = new_id
                        p["initialized"] = True

                    store.profile_change(pid, _activate_new)
                    return dict(ref=reference(new_id), name=new_name)

                sw = switch_live_environment(
                    env,
                    guard,
                    pid,
                    current_id=active_id,
                    target_id=new_id,
                    target_expected_snapshot=False,
                    auto_close=auto_close,
                    force_close=force_close,
                    clear_credentials=True,
                    on_commit=_commit_add_and_switch,
                )
                if sw.get("needs_close"):
                    return sw
            clear_quota_cache(pid)
            if invalidate_cache:
                invalidate_cache(idx)
            shared_ok = bool(sw.get("shared_preserved"))
            return {
                "ref": reference(new_id),
                "name": new_name,
                "mode": "live",
                "switched": True,
                "needs_close": False,
                "needs_force_close": False,
                "is_fresh_blank_slot": True,
                "shared_preserved": shared_ok,
                "warnings": sw.get("warnings", []),
                "message": (
                    f"已创建「{new_name}」并切入干净环境，Skills 与规则已保留，请登录新账号。"
                    if shared_ok
                    else f"已创建「{new_name}」并切入干净环境，但部分共享配置未能完整恢复，请查看提醒后登录新账号。"
                ),
            }

        if op == "profile-login":
            target_row = row or _new("default", "本机默认账号")
            if target_row.get("status") in ("locked", "disabled"):
                raise ZeroWorkflowError("账号未就绪或已停用。")
            return login(idx, target_row, env.data_root)

        if op == "profile-verify":
            target_row = row or _new("default", "本机默认账号")
            if target_row.get("status") in ("locked", "disabled"):
                raise ZeroWorkflowError("账号未就绪或已停用。")
            auth = verify(idx, target_row, env.data_root)
            state = auth.get("state", "unknown")
            if state != "in":
                return dict(verified=False, state=state, email="", message=_auth_state_message(state))
            email = auth.get("email", "")
            if email:
                if row and row.get("login_mode") != "default" and row.get("email") and row["email"].casefold() != email.casefold():
                    return dict(verified=False, state="mismatch", email=email,
                                message="检测到的邮箱与该账号已绑定邮箱不一致，请核对后重试。")
                if any(r is not row and r.get("login_mode") and r.get("email", "").casefold() == email.casefold()
                       for r in platform.get("accounts", [])):
                    return dict(verified=False, state="duplicate", email=email,
                                message="这个邮箱已在账号列表中，请选择对应账号。")
            if not row:
                if not email:
                    return dict(verified=False, state="in", email="", needs_identity=True,
                                message="CLI 已登录，但未返回邮箱，请在客户端核对身份。")
                return dict(verified=True, state="in", email=email, message="已确认当前 CLI 登录状态。")
            guard.assert_writable(env.data_root)
            with exclusive_store(env.data_root):
                current()
                store = AppStore(env.state_file, env.profiles_dir, guard)
                res = store.profile_change(pid, lambda p: _change(p, data, pid, env, guard, auth, {}, []))
            if not email:
                return dict(verified=False, state="in", email="", needs_identity=True,
                            message="检测到 CLI 已登录，但未返回邮箱，无法自动核实身份，请手动核对后再切换。")
            return dict(**res, message="已确认登录身份，可点击「切换」启用此账号。")

        if op == "profile-activate":
            if not row or row.get("status") in ("locked", "disabled"):
                raise ZeroWorkflowError("账号未就绪或已停用。")
            auth = verify(idx, row, env.data_root)
            if auth.get("state") != "in":
                raise ZeroWorkflowError(_auth_state_message(auth.get("state", "unknown")))
            email = auth.get("email", "")
            if row.get("login_mode") != "default" and row.get("email"):
                if not email:
                    raise ZeroWorkflowError("未能读取登录邮箱，无法核实是否为原绑定账号，已阻止切换。")
                if row["email"].casefold() != email.casefold():
                    raise ZeroWorkflowError("登录身份与目标账号不一致，请核对邮箱后重试。")
            if not email and data.get("acknowledge") is not True:
                return dict(needs_confirmation=True, verified_identity=False)
            if email and any(
                r is not row and r.get("login_mode") and r.get("email", "").casefold() == email.casefold()
                for r in platform.get("accounts", [])
            ):
                raise ZeroWorkflowError("这个邮箱已在账号列表中，请选择对应账号。")

        if op == "profile-check":
            draft = "proxy" in data
            proxy = proxy_address(data["proxy"] if draft else (row or {}).get("proxy_url", ""))
            network = _test_network(pid, proxy)
            if draft:
                return network

        guard.assert_writable(env.data_root)
        with exclusive_store(env.data_root):
            platform_now = current()
            if op == "profile-cleanup":
                from .cleanup import retry_cleanup
                return retry_cleanup(env, guard, pid, platform_now, data.get("ticket"))
            if op == "profile-logout":
                if logout is None or data.get("confirm_logout") is not True:
                    raise ZeroWorkflowError("请确认退出 CLI 登录。")
                target = row or _new("default", "本机默认账号")
                if target["login_mode"] != "private" and row and row["id"] != platform_now.get("active_account_id"):
                    raise ZeroWorkflowError("只能退出当前使用的共享登录。")
                expected = _text(data.get("expected_email", ""), 254)
                if target["login_mode"] == "private" and target.get("email") and expected.casefold() != target["email"].casefold():
                    raise ZeroWorkflowError("登录账号已变化，请刷新后重试。")
                state = logout(idx, target, env.data_root, expected)
                clear_quota_cache(pid)
                if invalidate_cache:
                    invalidate_cache(idx)
                if not row:
                    return {"state": state}
                store = AppStore(env.state_file, env.profiles_dir, guard)
                return store.profile_change(pid, lambda p: _change(p, data, pid, env, guard, {"state":state}, {}, []))
            if op == "profile-archive":
                target = _find(platform_now, ref)
                if not target:
                    raise ZeroWorkflowError("请先选择要归档的独立 CLI 账号。")
                return create_profile_archive(env, guard, pid, target, reason="manual_backup", allow_empty=False)
            if op == "profile-archive-restore":
                target = _find(platform_now, ref)
                if not target or target.get("archived_at"):
                    raise ZeroWorkflowError("请先选择要恢复到的独立 CLI 账号。")
                if target["id"] == platform_now.get("active_account_id"):
                    raise ZeroWorkflowError("无法直接恢复到当前正在使用的账号，请先切换到其他账号。")
                archive_id = find_archive_id(env, guard, pid, data.get("archive_ref", ""))
                return restore_profile_archive(env, guard, pid, archive_id, target)
            if op == "profile-archive-delete":
                archive_id = find_archive_id(env, guard, pid, data.get("archive_ref", ""))
                return delete_archive(env, guard, pid, archive_id)

            store = AppStore(env.state_file, env.profiles_dir, guard)
            if op == "profile-delete":
                target = _find(platform_now, ref, allow_legacy=True)
                if not target:
                    raise ZeroWorkflowError("请先选择账号。")
                if target["id"] == platform_now.get("active_account_id"):
                    raise ZeroWorkflowError("请先切换到其他账号。")
                from .cleanup import remove_profile
                def commit():
                    return store.profile_change(pid, lambda p: _change(p, data, pid, env, guard, auth, network, []))
                with prepare_removal(idx, target, env.data_root) if prepare_removal else nullcontext():
                    return remove_profile(env, guard, pid, target, commit)

            if op == "profile-reset":
                target = _find(platform_now, ref)
                if not target:
                    raise ZeroWorkflowError("请先选择账号。")
                if target.get("login_mode") != "private" or pid not in HOME_KEYS:
                    raise ZeroWorkflowError("仅支持重置 Zero Dex 管理的独立 CLI 账号。")
                if target["id"] == platform_now.get("active_account_id"):
                    raise ZeroWorkflowError("无法重置当前正在使用的账号，请先切换到其他账号。")
                with prepare_removal(idx, target, env.data_root) if prepare_removal else nullcontext():
                    with staged_reset_profile(env, guard, pid, target) as pre_backup:
                        result = store.profile_change(pid, lambda p: _change(p, data, pid, env, guard, auth, network, []))
                if pre_backup:
                    result["pre_backup_ref"] = pre_backup["ref"]
                return result

            created_slots = []
            try:
                result = store.profile_change(pid, lambda p: _change(p, data, pid, env, guard, auth, network, created_slots))
            except Exception:
                for slot in created_slots:
                    try:
                        rmtree_guarded(slot, guard, must_within=env.profiles_dir)
                    except (OSError, ZeroWorkflowError):
                        pass
                raise
            return {**result, **network}
    except ZeroWorkflowError:
        raise
    except BoxBusy:
        raise ZeroWorkflowError("账号正在更新，请稍后重试。") from None
    except OSError:
        raise ZeroWorkflowError("账号数据不可读写，请检查目录权限或文件占用。") from None
    except (ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        raise ZeroWorkflowError("无法完成操作，请检查本机账号记录与目录权限。") from None
