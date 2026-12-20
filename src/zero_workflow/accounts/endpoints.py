"""Public, fixed network test destinations. No account data is sent."""
from typing import NamedTuple


class Endpoints(NamedTuple):
    urls: tuple[str, ...]
    precision: str
    connectivity: str = ""


PROBES = {
    "codex": Endpoints((
        "https://api.openai.com/cdn-cgi/trace",
        "https://auth.openai.com/cdn-cgi/trace",
        "https://platform.openai.com/cdn-cgi/trace",
    ), "domain_exact"),
    "claude": Endpoints((
        "https://api.anthropic.com/cdn-cgi/trace",
        "https://claude.ai/cdn-cgi/trace",
        "https://platform.claude.com/cdn-cgi/trace",
    ), "domain_exact"),
    "antigravity": Endpoints((
        "https://cloudflare.com/cdn-cgi/trace",
        "https://api.ipify.org?format=json",
        "https://ifconfig.me/ip",
    ), "generic_proxy", "https://antigravity.google/"),
}
