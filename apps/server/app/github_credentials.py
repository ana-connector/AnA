"""Ephemeral GitHub HTTPS credentials shared by clone and remote operations."""
from contextlib import contextmanager
from pathlib import Path
import tempfile


@contextmanager
def github_credentials(token: str):
    if not token:
        yield {}
        return
    with tempfile.TemporaryDirectory(prefix="ana-github-") as directory:
        askpass = Path(directory) / "askpass"
        askpass.write_text('''#!/bin/sh
case "$1" in
  *"Username for 'https://github.com':"*) printf '%s\\n' x-access-token ;;
  *"Password for 'https://x-access-token@github.com':"*) printf '%s\\n' "$ANA_GIT_PASSWORD" ;;
  *) exit 1 ;;
esac
''')
        askpass.chmod(0o700)
        yield {"GIT_ASKPASS": str(askpass), "ANA_GIT_PASSWORD": token, "LC_ALL": "C"}
