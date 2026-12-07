"""Zero Workflow — product-grade multi-agent orchestration and continuity engine."""

__version__ = "1.2.1"

SUPPORTED_HOSTS = ("antigravity", "claude-code", "codex")
SUPPORTED_ENGINES = ("native", "claude-cli", "codex-cli", "agy-cli")
VALID_ROLES = ("brain", "researcher", "builder", "reviewer")
REQUIRED_ROLES = ("brain", "researcher", "builder", "reviewer")
VALID_MODES = ("orchestrator", "read-only", "workspace-write")
