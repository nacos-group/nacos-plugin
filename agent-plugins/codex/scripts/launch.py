#!/usr/bin/env python3
# Copyright 2026 Alibaba Group Holding Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Bootstrap with older Python 3; run the plugin only under a verified Python 3.11+."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

RUNTIME = "nacos-registry.pyz"
PROBE = "import sys, json; assert sys.version_info >= (3, 11); import tomllib, fcntl; print(json.dumps(list(sys.version_info[:3])))"


def candidates():
    names = ["python3"] + ["python3." + str(minor) for minor in range(15, 10, -1)]
    found = [sys.executable]
    found.extend(shutil.which(name) for name in names)
    # Desktop apps on macOS often omit Homebrew from PATH. These are executable
    # locations only; we never alter the host PATH, download Python or inspect credentials.
    if sys.platform == "darwin":
        found.extend(str(Path(directory) / name) for directory in ("/opt/homebrew/bin", "/usr/local/bin") for name in names)
    seen = set()
    for path in found:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            real = os.path.realpath(path)
            if real not in seen:
                seen.add(real)
                yield path


def select_runtime(paths):
    for path in paths:
        try:
            result = subprocess.run([path, "-I", "-S", "-c", PROBE], capture_output=True, text=True, timeout=5)
            version = json.loads(result.stdout) if result.returncode == 0 else None
            if (isinstance(version, list) and len(version) == 3
                    and all(type(x) is int for x in version) and tuple(version) >= (3, 11)):
                return path, version
        except (OSError, ValueError, subprocess.TimeoutExpired):
            continue
    return None, None


def main(arguments=None):
    arguments = sys.argv[1:] if arguments is None else arguments
    python, version = select_runtime(candidates())
    if python is None:
        print("Nacos AI Registry cannot start: a working Python 3.11+ with tomllib and POSIX fcntl is required. "
              "Install Python 3.11+ for the plugin's execution environment, then reload the plugin. "
              "On macOS, a Homebrew installation in /opt/homebrew/bin or /usr/local/bin is also detected. "
              "Run this launcher with --check-runtime to verify. Native Windows is not supported.", file=sys.stderr)
        return 1
    if arguments == ["--check-runtime"]:
        print(json.dumps({"status": "ready", "python": python, "version": ".".join(map(str, version))}))
        return 0
    runtime = Path(__file__).resolve().with_name(RUNTIME)
    if not runtime.is_file():
        print("Nacos AI Registry runtime archive is missing. Reinstall the complete verified plugin package.", file=sys.stderr)
        return 1
    # stdout belongs exclusively to the MCP protocol; subprocess probes are captured.
    try:
        os.execv(python, [python, "-I", "-S", str(runtime)] + arguments)
    except OSError:
        print("Nacos AI Registry could not launch the verified Python. Check executable permissions and reload the plugin.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
