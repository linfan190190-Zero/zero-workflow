"""Build a standalone local ZIP from the source allowlist, excluding runtime and user data."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / "src"))
from zero_workflow.distribution import distribution_files


def build(destination):
    files = {"Zero Dex/"+rel: path for rel,path in distribution_files(SOURCE).items()}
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
