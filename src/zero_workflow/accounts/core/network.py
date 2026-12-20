"""灵活网络出口检测与 IP 防撞车围栏（零第三方依赖，支持 HTTP/HTTPS、RFC 1928/1929 SOCKS5 与系统路由）。"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import ssl
import struct
import time
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional

from .os_adapter import SystemProxyAdapter

DEFAULT_IP_ENDPOINTS: List[str] = [
    "https://cloudflare.com/cdn-cgi/trace",
    "https://api.ipify.org?format=json",
    "https://ifconfig.me/ip",
]


def validate_http_url(url: Any) -> str:
    """校验公网 HTTP/HTTPS 检测地址：拦截非字符串、控制字符/空白、内嵌凭据与回环/内网 SSRF 地址。"""
    if not isinstance(url, str):
        raise ValueError("检测地址必须为字符串")
    cleaned = url.strip()
    if not cleaned:
        raise ValueError("检测地址不能为空")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("检测地址包含非法空白或控制字符")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"仅支持有效的 http:// 或 https:// 检测地址：{cleaned}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("检测地址不允许内嵌用户名或密码")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError(f"检测地址端口无效：{cleaned}") from exc
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ValueError(f"安全拦截：检测地址不允许指向本地或内网域名（{host}）")
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        ip_obj = None
    if ip_obj is not None and (
        not ip_obj.is_global
        or ip_obj.is_loopback
        or ip_obj.is_private
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
        or ip_obj.is_reserved
    ):
        raise ValueError(f"安全拦截：检测地址不允许指向回环或内网 IP（{host}）")
    return cleaned


def _valid_ip(candidate: str) -> str:
    text = (candidate or "").strip()
    if not text:
        return ""
    try:
        ipaddress.ip_address(text)
        return text
    except ValueError:
        return ""


def parse_ip_probe_body(text: str) -> Dict[str, str]:
    """解析出口 IP 响应体：支持 Cloudflare /cdn-cgi/trace、JSON 与纯文本 IP。"""
    cleaned = (text or "").strip()
    result = {"ip": "", "country": "", "colo": "", "trace_host": ""}
    if not cleaned:
        return result

    # 1. Cloudflare /cdn-cgi/trace key=value 文本格式（排除 JSON 与 HTML 错误页）
    kv: Dict[str, str] = {}
    if not cleaned.startswith(("{", "<")):
        for line in cleaned.splitlines():
            if "=" in line:
                key, val = line.split("=", 1)
                k = key.strip().lower()
                if k in ("ip", "loc", "colo", "h", "fl", "ts"):
                    kv[k] = val.strip()
    if "ip" in kv:
        ip = _valid_ip(kv["ip"])
        if ip:
            result["ip"] = ip
            loc = kv.get("loc", "").upper()
            result["country"] = loc if re.fullmatch(r"[A-Z]{2}", loc) else ""
            colo = kv.get("colo", "").upper()
            result["colo"] = colo if re.fullmatch(r"[A-Z0-9]{2,6}", colo) else ""
            result["trace_host"] = kv.get("h", "")
            return result

    # 2. JSON 格式（如 api.ipify.org?format=json）
    if cleaned.startswith("{"):
        try:
            obj = json.loads(cleaned)
            if isinstance(obj, dict):
                for key in ("ip", "origin", "query", "address"):
                    val = obj.get(key)
                    if isinstance(val, str):
                        ip = _valid_ip(val.split(",")[0])
                        if ip:
                            result["ip"] = ip
                            cc = str(obj.get("country") or obj.get("countryCode") or "").strip().upper()
                            result["country"] = cc if re.fullmatch(r"[A-Z]{2}", cc) else ""
                            return result
        except json.JSONDecodeError:
            pass

    # 3. 纯文本兜底：逐个候选段校验，避开非 IP 十六进制串或 HTML
    if not cleaned.lstrip().startswith("<"):
        for match in re.finditer(r"([0-9a-fA-F:.]{3,45})", cleaned):
            ip = _valid_ip(match.group(1))
            if ip:
                result["ip"] = ip
                return result
    return result


def extract_ip_from_body(text: str) -> Optional[str]:
    ip = parse_ip_probe_body(text).get("ip", "")
    return ip or None


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    """循环读取精确 n 字节，防止 TCP 半包或提前 EOF 导致解析错位/越界。"""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError(f"SOCKS5 代理提前断开连接（期望 {n} 字节，仅收到 {len(buf)} 字节）")
        buf.extend(chunk)
    return bytes(buf)


def decode_chunked_body(raw_body: str) -> str:
    """解码 HTTP/1.1 Transfer-Encoding: chunked 响应体。"""
    pos = 0
    out: List[str] = []
    length = len(raw_body)
    while pos < length:
        crlf = raw_body.find("\r\n", pos)
        if crlf == -1:
            break
        size_line = raw_body[pos:crlf].split(";", 1)[0].strip()
        try:
            chunk_size = int(size_line, 16)
        except ValueError:
            return raw_body
        if chunk_size == 0:
            break
        start = crlf + 2
        out.append(raw_body[start : start + chunk_size])
        pos = start + chunk_size + 2
    return "".join(out)


def parse_raw_http_response(raw_response: str, *, allow_redirects: bool = False) -> str:
    """校验 HTTP 状态码（默认仅接受 2xx，连通性探测可接受 2xx/3xx）并处理 chunked 编码。"""
    header_part, sep, body_part = raw_response.partition("\r\n\r\n")
    if not sep:
        raise ConnectionError("目标服务返回了无效的 HTTP 响应")
    lines = header_part.split("\r\n")
    status_line = lines[0] if lines else ""
    parts = status_line.split(" ", 2)
    if len(parts) < 2 or not parts[1].isdigit():
        raise ConnectionError(f"无法解析 HTTP 状态行：{status_line}")
    status_code = int(parts[1])
    upper = 400 if allow_redirects else 300
    if not (200 <= status_code < upper):
        raise ConnectionError(f"IP 检测源返回 HTTP {status_code}")

    is_chunked = any(
        line.lower().startswith("transfer-encoding:") and "chunked" in line.lower()
        for line in lines[1:]
    )
    return decode_chunked_body(body_part) if is_chunked else body_part


def redact_proxy_url(proxy_url: str) -> str:
    """对代理地址中的用户名密码脱敏（含非法端口兜底），杜绝在报错、返回值或审计日志中泄漏明文密码。"""
    if not proxy_url or "@" not in proxy_url:
        return proxy_url
    try:
        parsed = urllib.parse.urlparse(proxy_url)
        if parsed.username is None and parsed.password is None:
            return proxy_url
        host = parsed.hostname or ""
        port_part = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://***@{host}{port_part}"
    except ValueError:
        return re.sub(r"://[^/@]+@", "://***@", proxy_url)


def _http_get_via_socks5(
    proxy_host: str,
    proxy_port: int,
    target_url: str,
    *,
    username: Optional[str] = None,
    password: Optional[str] = None,
    timeout: float = 8.0,
    allow_redirects: bool = False,
) -> str:
    """纯标准库 RFC 1928 + RFC 1929（用户名/密码认证）SOCKS5 客户端。"""
    parsed = urllib.parse.urlparse(target_url)
    scheme = (parsed.scheme or "https").lower()
    host = parsed.hostname
    if not host:
        raise ValueError(f"无效检测地址：{target_url}")
    port = parsed.port or (443 if scheme == "https" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    raw_sock = socket.create_connection((proxy_host, proxy_port), timeout=timeout)
    conn: socket.socket = raw_sock
    try:
        raw_sock.settimeout(timeout)
        has_auth = bool(username)
        methods = b"\x00\x02" if has_auth else b"\x00"
        raw_sock.sendall(bytes([0x05, len(methods)]) + methods)
        resp = _recv_exact(raw_sock, 2)
        if resp[0] != 0x05 or resp[1] == 0xFF:
            raise ConnectionError("SOCKS5 代理拒绝了支持的认证方式")

        if resp[1] == 0x02:
            if not has_auth:
                raise ConnectionError("SOCKS5 代理要求用户名密码认证，请在代理地址中提供 socks5://user:pass@host:port")
            u_bytes = (username or "").encode("utf-8")
            p_bytes = (password or "").encode("utf-8")
            if len(u_bytes) > 255 or len(p_bytes) > 255:
                raise ValueError("SOCKS5 用户名或密码过长")
            raw_sock.sendall(bytes([0x01, len(u_bytes)]) + u_bytes + bytes([len(p_bytes)]) + p_bytes)
            auth_resp = _recv_exact(raw_sock, 2)
            if auth_resp[1] != 0x00:
                raise ConnectionError("SOCKS5 用户名或密码认证失败")
        elif resp[1] != 0x00:
            raise ConnectionError(f"不支持的 SOCKS5 认证方法：0x{resp[1]:02x}")

        host_bytes = host.encode("idna")
        raw_sock.sendall(b"\x05\x01\x00\x03" + bytes([len(host_bytes)]) + host_bytes + struct.pack("!H", port))
        header = _recv_exact(raw_sock, 4)
        if header[0] != 0x05 or header[1] != 0x00:
            raise ConnectionError(f"SOCKS5 代理连接目标失败，状态码：0x{header[1]:02x}")

        atyp = header[3]
        if atyp == 0x01:
            _recv_exact(raw_sock, 6)
        elif atyp == 0x03:
            domain_len = _recv_exact(raw_sock, 1)[0]
            _recv_exact(raw_sock, domain_len + 2)
        elif atyp == 0x04:
            _recv_exact(raw_sock, 18)
        else:
            raise ConnectionError(f"未知 SOCKS5 地址类型：0x{atyp:02x}")

        if scheme == "https":
            conn = ssl.create_default_context().wrap_socket(raw_sock, server_hostname=host)

        http_req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}\r\n"
            f"User-Agent: ZeroBox/1.0\r\n"
            f"Accept: application/json, text/plain\r\n"
            f"Accept-Encoding: identity\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        conn.sendall(http_req)

        chunks: List[bytes] = []
        total_read = 0
        while total_read < 65536:
            chunk = conn.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
            total_read += len(chunk)
        raw_response = b"".join(chunks).decode("utf-8", errors="replace")
        return parse_raw_http_response(raw_response, allow_redirects=allow_redirects)
    finally:
        if conn is not raw_sock:
            try:
                conn.close()
            except OSError:
                pass
        try:
            raw_sock.close()
        except OSError:
            pass


def _http_get_direct_or_proxy(proxy_url: Optional[str], target_url: str, timeout: float = 8.0) -> str:
    handlers = []
    if proxy_url:
        handlers.append(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(
        target_url,
        headers={"User-Agent": "ZeroBox/1.0", "Accept": "application/json, text/plain"},
        method="GET",
    )
    with opener.open(req, timeout=timeout) as resp:
        return resp.read(4096).decode("utf-8", errors="replace")


class NetworkGuard:
    """支持 auto / proxy / system / off 四种网络模式的出口 IP 检测与防撞车围栏。"""

    def __init__(
        self,
        *,
        ip_fetcher: Optional[Callable[[str, List[str], float], Dict[str, Any]]] = None,
        proxy_adapter: Optional[SystemProxyAdapter] = None,
    ) -> None:
        self._custom_fetcher = ip_fetcher
        self._proxy_adapter = proxy_adapter or SystemProxyAdapter()

    def detect_default_proxy(self) -> str:
        return self._proxy_adapter.detect_default_proxy()

    def inspect_proxy_environment(self) -> Dict[str, Any]:
        return self._proxy_adapter.inspect_proxy_environment()

    def sync_user_proxy_env(self, proxy_url: str) -> Dict[str, Any]:
        return self._proxy_adapter.sync_user_proxy_env(proxy_url)

    def _fetch_url_text(
        self,
        url: str,
        *,
        effective_proxy: str,
        scheme: str,
        parsed_proxy: Optional[urllib.parse.ParseResult],
        proxy_port: Optional[int],
        timeout: float,
        allow_redirects: bool = False,
    ) -> str:
        safe_url = validate_http_url(url)
        if effective_proxy and scheme in ("socks5", "socks5h"):
            return _http_get_via_socks5(
                parsed_proxy.hostname,  # type: ignore[union-attr,arg-type]
                proxy_port,  # type: ignore[arg-type]
                safe_url,
                username=urllib.parse.unquote(parsed_proxy.username) if parsed_proxy and parsed_proxy.username else None,
                password=urllib.parse.unquote(parsed_proxy.password) if parsed_proxy and parsed_proxy.password else None,
                timeout=timeout,
                allow_redirects=allow_redirects,
            )
        return _http_get_direct_or_proxy(effective_proxy or None, safe_url, timeout=timeout)

    def _probe_connectivity(
        self,
        connectivity_url: str,
        *,
        effective_proxy: str,
        scheme: str,
        parsed_proxy: Optional[urllib.parse.ParseResult],
        proxy_port: Optional[int],
        timeout: float,
    ) -> Optional[Dict[str, Any]]:
        if not connectivity_url:
            return None
        try:
            safe_url = validate_http_url(connectivity_url)
        except ValueError as exc:
            return {"url": connectivity_url, "host": "", "ok": False, "latency_ms": 0, "error": str(exc)}
        host = urllib.parse.urlparse(safe_url).hostname or ""
        started = time.perf_counter()
        try:
            self._fetch_url_text(
                safe_url,
                effective_proxy=effective_proxy,
                scheme=scheme,
                parsed_proxy=parsed_proxy,
                proxy_port=proxy_port,
                timeout=min(timeout, 6.0),
                allow_redirects=True,
            )
            return {
                "url": safe_url,
                "host": host,
                "ok": True,
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "error": "",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "url": safe_url,
                "host": host,
                "ok": False,
                "latency_ms": int((time.perf_counter() - started) * 1000),
                "error": str(exc),
            }

    def check_exit_ip(
        self,
        proxy_url: str = "",
        *,
        network_mode: str = "auto",
        endpoints: Optional[List[str]] = None,
        timeout: float = 8.0,
        probe_precision: str = "generic_proxy",
        connectivity_url: str = "",
        platform: str = "",
    ) -> Dict[str, Any]:
        mode = (network_mode or "auto").strip().lower()
        proxy_clean = (proxy_url or "").strip()
        if proxy_clean and "://" not in proxy_clean:
            proxy_clean = f"http://{proxy_clean}"

        check_urls = list(endpoints) if endpoints else list(DEFAULT_IP_ENDPOINTS)

        if mode == "off":
            return {
                "ok": False,
                "ip": "",
                "country": "",
                "colo": "",
                "proxy_url": "",
                "route": "off",
                "endpoint": "",
                "endpoint_host": "",
                "probe_precision": probe_precision,
                "platform": platform,
                "connectivity": None,
                "latency_ms": 0,
                "error": "当前处于「关闭围栏（纯本地隔离）」模式，不发起联网测 IP 请求。",
            }

        if mode == "proxy" and not proxy_clean:
            return {
                "ok": False,
                "ip": "",
                "country": "",
                "colo": "",
                "proxy_url": "",
                "route": "proxy",
                "endpoint": "",
                "endpoint_host": "",
                "probe_precision": probe_precision,
                "platform": platform,
                "connectivity": None,
                "latency_ms": 0,
                "error": "当前为「仅指定代理」模式，但尚未配置代理地址（请填写代理或切换为「自动/系统路由」模式）。",
            }

        effective_proxy = "" if mode == "system" else proxy_clean
        safe_proxy = redact_proxy_url(effective_proxy)
        route_label = safe_proxy if safe_proxy else "系统默认路由 / TUN"

        if self._custom_fetcher is not None:
            res = dict(self._custom_fetcher(effective_proxy, check_urls, timeout))
            res["proxy_url"] = safe_proxy
            res.setdefault("route", route_label)
            res.setdefault("country", "")
            res.setdefault("colo", "")
            endpoint_val = str(res.get("endpoint") or "")
            res.setdefault("endpoint_host", urllib.parse.urlparse(endpoint_val).hostname or "")
            res.setdefault("probe_precision", probe_precision)
            res.setdefault("platform", platform)
            res.setdefault("connectivity", None)
            return res

        parsed_proxy = urllib.parse.urlparse(effective_proxy) if effective_proxy else None
        scheme = (parsed_proxy.scheme.lower() if parsed_proxy else "")
        try:
            proxy_port = parsed_proxy.port if parsed_proxy else None
        except ValueError:
            return {
                "ok": False,
                "ip": "",
                "country": "",
                "colo": "",
                "proxy_url": safe_proxy,
                "route": route_label,
                "endpoint": "",
                "endpoint_host": "",
                "probe_precision": probe_precision,
                "platform": platform,
                "connectivity": None,
                "latency_ms": 0,
                "error": f"代理端口格式无效：{safe_proxy}",
            }
        if effective_proxy and scheme not in ("http", "https", "socks5", "socks5h"):
            return {
                "ok": False,
                "ip": "",
                "country": "",
                "colo": "",
                "proxy_url": safe_proxy,
                "route": route_label,
                "endpoint": "",
                "endpoint_host": "",
                "probe_precision": probe_precision,
                "platform": platform,
                "connectivity": None,
                "latency_ms": 0,
                "error": f"不支持的代理协议：{scheme}（支持 http:// 或 socks5://）",
            }
        if effective_proxy and (not parsed_proxy or not parsed_proxy.hostname or not proxy_port):
            return {
                "ok": False,
                "ip": "",
                "country": "",
                "colo": "",
                "proxy_url": safe_proxy,
                "route": route_label,
                "endpoint": "",
                "endpoint_host": "",
                "probe_precision": probe_precision,
                "platform": platform,
                "connectivity": None,
                "latency_ms": 0,
                "error": f"代理地址格式无效：{safe_proxy}",
            }

        connectivity = self._probe_connectivity(
            connectivity_url,
            effective_proxy=effective_proxy,
            scheme=scheme,
            parsed_proxy=parsed_proxy,
            proxy_port=proxy_port,
            timeout=timeout,
        )

        last_error = "无法连通出口 IP 检测源"
        for url in check_urls:
            started = time.perf_counter()
            try:
                body = self._fetch_url_text(
                    url,
                    effective_proxy=effective_proxy,
                    scheme=scheme,
                    parsed_proxy=parsed_proxy,
                    proxy_port=proxy_port,
                    timeout=timeout,
                )
                parsed_body = parse_ip_probe_body(body)
                ip = parsed_body["ip"]
                latency_ms = int((time.perf_counter() - started) * 1000)
                if ip:
                    endpoint_host = parsed_body.get("trace_host") or urllib.parse.urlparse(url).hostname or ""
                    return {
                        "ok": True,
                        "ip": ip,
                        "country": parsed_body.get("country", ""),
                        "colo": parsed_body.get("colo", ""),
                        "proxy_url": safe_proxy,
                        "route": route_label,
                        "endpoint": url,
                        "endpoint_host": endpoint_host,
                        "probe_precision": probe_precision,
                        "platform": platform,
                        "connectivity": connectivity,
                        "latency_ms": latency_ms,
                        "error": "",
                    }
                last_error = f"{url} 返回内容无法解析为有效 IP"
            except Exception as exc:  # noqa: BLE001
                last_error = f"{url}: {exc}"

        return {
            "ok": False,
            "ip": "",
            "country": "",
            "colo": "",
            "proxy_url": safe_proxy,
            "route": route_label,
            "endpoint": "",
            "endpoint_host": "",
            "probe_precision": probe_precision,
            "platform": platform,
            "connectivity": connectivity,
            "latency_ms": 0,
            "error": f"通过 {route_label} 获取出口 IP 失败：{last_error}",
        }

    def evaluate_ip_fence(
        self,
        *,
        target_account: Dict[str, Any],
        all_accounts: List[Dict[str, Any]],
        settings: Dict[str, Any],
        ip_check_result: Optional[Dict[str, Any]] = None,
        endpoints: Optional[List[str]] = None,
        probe_precision: str = "generic_proxy",
        connectivity_url: str = "",
        platform: str = "",
    ) -> Dict[str, Any]:
        mode = str(settings.get("network_mode") or "auto").lower()
        fence_enabled = bool(settings.get("ip_fence_enabled", True)) and mode != "off"
        raw_proxy_url = (target_account.get("proxy_url") or settings.get("default_proxy_url") or "").strip()
        proxy_url = redact_proxy_url(raw_proxy_url)

        if not fence_enabled:
            return {
                "verdict": "DISABLED",
                "allowed": True,
                "severity": "info",
                "ip": (ip_check_result or {}).get("ip", ""),
                "proxy_url": proxy_url,
                "expected_ip": target_account.get("expected_ip", ""),
                "reason": "IP 围栏当前已关闭，仅执行本地账号隔离切换。",
                "check": ip_check_result,
            }

        check = ip_check_result or self.check_exit_ip(
            raw_proxy_url,
            network_mode=mode,
            endpoints=endpoints or settings.get("ip_check_endpoints"),
            probe_precision=probe_precision,
            connectivity_url=connectivity_url,
            platform=platform,
        )
        if not check.get("ok"):
            return {
                "verdict": "BLOCKED",
                "allowed": False,
                "severity": "danger",
                "ip": "",
                "proxy_url": proxy_url,
                "expected_ip": target_account.get("expected_ip", ""),
                "reason": check.get("error") or "无法验证当前出口 IP，已拦截切换。",
                "check": check,
            }

        current_ip = check["ip"]
        for banned in settings.get("banned_ips", []):
            if banned.get("ip") == current_ip:
                return {
                    "verdict": "BLOCKED",
                    "allowed": False,
                    "severity": "danger",
                    "ip": current_ip,
                    "proxy_url": proxy_url,
                    "expected_ip": target_account.get("expected_ip", ""),
                    "reason": f"高危拦截：当前出口 IP（{current_ip}）位于禁用黑名单（{banned.get('reason') or '已拉黑'}）。",
                    "check": check,
                }

        for other in all_accounts:
            if other["id"] == target_account["id"]:
                continue
            other_ip = (other.get("expected_ip") or "").strip()
            if other_ip and other_ip == current_ip:
                return {
                    "verdict": "BLOCKED",
                    "allowed": False,
                    "severity": "danger",
                    "ip": current_ip,
                    "proxy_url": proxy_url,
                    "expected_ip": target_account.get("expected_ip", ""),
                    "reason": f"IP 撞车拦截：当前出口 IP（{current_ip}）已绑定给「{other['name']}」，请先切换节点。",
                    "check": check,
                }

        expected_ip = (target_account.get("expected_ip") or "").strip()
        if expected_ip and expected_ip != current_ip:
            return {
                "verdict": "BLOCKED",
                "allowed": False,
                "severity": "danger",
                "ip": current_ip,
                "proxy_url": proxy_url,
                "expected_ip": expected_ip,
                "reason": f"IP 不匹配：「{target_account['name']}」绑定 IP 为 {expected_ip}，当前出口为 {current_ip}。",
                "check": check,
            }

        if not expected_ip:
            if settings.get("strict_block_unknown_ip"):
                return {
                    "verdict": "BLOCKED",
                    "allowed": False,
                    "severity": "danger",
                    "ip": current_ip,
                    "proxy_url": proxy_url,
                    "expected_ip": "",
                    "reason": f"严格模式：请先将当前干净 IP（{current_ip}）绑定给「{target_account['name']}」后再切入。",
                    "check": check,
                }
            return {
                "verdict": "ALLOW_UNBOUND",
                "allowed": True,
                "severity": "info",
                "ip": current_ip,
                "proxy_url": proxy_url,
                "expected_ip": "",
                "reason": f"校验通过（当前出口 IP {current_ip} 未命中黑名单且无撞车），切换后可自动绑定。",
                "check": check,
            }

        return {
            "verdict": "PASS",
            "allowed": True,
            "severity": "success",
            "ip": current_ip,
            "proxy_url": proxy_url,
            "expected_ip": expected_ip,
            "reason": f"出口 IP（{current_ip}）与账号绑定完全一致。",
            "check": check,
        }
