"""Build a standalone local ZIP from the source allowlist, excluding runtime and user data."""
from __future__ import annotations

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

SOURCE = Path(__file__).resolve().parents[1]
INCLUDE = (
    "README.md", "ARCHITECTURE.md", "LICENSE", "start-panel.cmd", "start-panel.sh",
    "cli/open_panel.py", "cli/zero_workflow.py", "src/zero_workflow/*.py",
    "src/zero_workflow/accounts/LICENSE.md",
    *("src/zero_workflow/accounts/"+name+".py" for name in
      ("__init__", "profiles", "cleanup", "archives", "inventory", "locking", "endpoints",
       "quota", "env_switch",
       "core/__init__", "core/audit", "core/fs_ops", "core/network", "core/os_adapter",
       "core/paths", "core/provider_contract", "core/store",
       "providers/__init__", "providers/base", "providers/claude", "providers/codex",
       "providers/antigravity", "providers/registry")),
    "core/panel/*", "core/roles/*.md", "core/templates/*.md", "core/schema/*.json",
    "core/skills/zero-workflow/**/*.md", "adapters/*/adapter.py",
    "adapters/antigravity/plugin.template.json", "adapters/legacy-1.2.1.json",
)


def build(destination):
    files = {}
    for pattern in INCLUDE:
        for path in SOURCE.glob(pattern):
            rel = path.relative_to(SOURCE)
            if not path.is_file() or any(part.startswith(".") for part in rel.parts):
                continue
            if path.resolve() != path or (pattern=="core/panel/*" and
                    path.suffix not in (".js", ".css", ".svg", ".ico", ".html", ".md")):
                raise ValueError(f"Unexpected asset: {rel}")
            files["Zero Dex/"+rel.as_posix()] = path
    with ZipFile(destination,"x",compression=ZIP_DEFLATED) as bundle:
        for key, path in sorted(files.items()):
            if key.endswith(".sh"):
                info = ZipInfo(key)
                info.external_attr = 0o100755 << 16
                bundle.writestr(info, path.read_bytes().replace(b"\r\n", b"\n"))
            else:
                bundle.write(path,key)
        bundle.writestr("Zero Dex/Zero Dex.cmd", b'@echo off\r\n"%~dp0start-panel.cmd"\r\n')
        cmd_info = ZipInfo("Zero Dex/Zero Dex.command")
        cmd_info.external_attr = 0o100755 << 16
        bundle.writestr(cmd_info, b'#!/usr/bin/env bash\ncd "$(dirname "$0")"\nexec bash "./start-panel.sh" "$@"\n')
    with ZipFile(destination) as bundle:
        for key, path in files.items():
            expected = path.read_bytes().replace(b"\r\n", b"\n") if key.endswith(".sh") else path.read_bytes()
            if bundle.read(key)!=expected:
                raise ValueError(f"Packaging mismatch: {key}")
    print(f"{len(files)+2} entries verified: {destination}")


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    build(parser.parse_args().output)
