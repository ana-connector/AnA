"""Ephemeral GitHub HTTPS credentials shared by clone and remote operations."""
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile


GITHUB_TOKEN_NAMES = ("ANA_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "GITHUB_PERSONAL_ACCESS_TOKEN")
# Git omits the repository from its askpass prompt unless useHttpPath is set.
GITHUB_CREDENTIAL_CONFIG = (
    "-c", "credential.helper=", "-c", "credential.username=x-access-token",
    "-c", "credential.useHttpPath=true", "-c", "http.followRedirects=false",
)


@contextmanager
def github_credentials(url: str, token: str):
    if not token:
        yield {}
        return
    with tempfile.TemporaryDirectory(prefix="ana-github-") as directory:
        askpass = Path(directory) / "askpass"
        # Avoid passing the password in Git's environment, which hooks inherit.
        password = askpass.with_name("password")
        with open(password, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as handle:
            handle.write(token + "\n")
        askpass.write_text('''#!/bin/sh
case "$1" in
  "Password for 'https://x-access-token@github.com/$ANA_GIT_REPOSITORY': ")
    cat "${0%/*}/password" ;;
  *) exit 1 ;;
esac
''')
        askpass.chmod(0o700)
        yield {
            "GIT_ASKPASS": str(askpass),
            "ANA_GIT_REPOSITORY": url.removeprefix("https://github.com/").rstrip("/"),
            "GIT_ALLOW_PROTOCOL": "https",
            "GIT_TRACE_REDACT": "1",
            "LC_ALL": "C",
        }
