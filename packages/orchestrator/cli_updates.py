"""Keep the Codex and OpenCode CLIs current in the shared ANA state volume.

The image contains tested fallback binaries. New releases are installed into
versioned directories, checked, then exposed with an atomic symlink swap. A
failed download or incompatible command line leaves the previous CLI in use.
"""

import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

logger = logging.getLogger(__name__)
ROOT = Path(os.environ.get("ANA_CLI_UPDATE_DIR", "/home/ana/.ana/cli"))
PACKAGES = {
    "codex": ("@openai/codex", ("exec", "--help"), ("--json", "--dangerously-bypass-hook-trust")),
    "opencode": ("@opencode/cli", ("run", "--help"), ("--format", "--auto", "--standalone")),
}
VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?$")


def _run(args: list[str], timeout: int = 120, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(args, text=True, capture_output=True, timeout=timeout, check=True, env=env)
    return result.stdout.strip()


def update_once() -> None:
    bin_dir = ROOT / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for command, (package, help_args, flags) in PACKAGES.items():
        try:
            latest = _run(["npm", "view", package, "version"], timeout=30)
            if not VERSION.fullmatch(latest):
                raise ValueError(f"unexpected {package} version: {latest!r}")
            current = shutil.which(command)
            if current and latest in _run([current, "--version"], timeout=20):
                logger.info("%s is current (%s)", command, latest)
                continue
            release = ROOT / "releases" / command / latest
            executable = release / "node_modules" / ".bin" / command
            if not executable.exists():
                release.mkdir(parents=True, exist_ok=True)
                _run(["npm", "install", "--prefix", str(release), "--no-save", f"{package}@{latest}"], timeout=300)
            help_text = _run([str(executable), *help_args], timeout=30)
            if not all(flag in help_text for flag in flags):
                raise RuntimeError(f"{command} {latest} changed required CLI flags")
            if command == "opencode":
                # Exercise JSON event parsing and the AI Route provider against
                # a local fake HTTP API before switching production traffic.
                env = {**os.environ, "OPENCODE_EXECUTABLE": str(executable)}
                _run([
                    sys.executable, "-m", "pytest", "-q",
                    "apps/server/tests/test_ai_route_adapter.py::test_ai_route_uses_chat_completions_with_open_code",
                ], timeout=90, env=env)
            link = bin_dir / command
            replacement = bin_dir / f".{command}.new"
            replacement.unlink(missing_ok=True)
            replacement.symlink_to(executable)
            replacement.replace(link)
            logger.info("%s updated to %s", command, latest)
        except Exception:
            logger.exception("%s update failed; keeping the current binary", command)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    interval = max(3600, int(os.environ.get("ANA_CLI_UPDATE_INTERVAL_SECONDS", "21600")))
    while True:
        update_once()
        if "--once" in sys.argv:
            return
        time.sleep(interval)


if __name__ == "__main__":
    main()
