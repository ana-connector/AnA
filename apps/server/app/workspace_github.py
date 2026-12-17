"""GitHub context and pull requests for the checkout's origin repository."""
import asyncio
import os
import re
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

from apps.server.app.workspace_git import git

REPO_NAME = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")


async def repository(path: str) -> str:
    origin = (await git(path, "remote", "get-url", "origin")).strip()
    if origin.startswith("git@github.com:"):
        repo = origin.removeprefix("git@github.com:")
    else:
        parsed = urlsplit(origin)
        if parsed.scheme not in ("https", "ssh") or parsed.hostname != "github.com":
            raise HTTPException(422, "GitHub origin이 연결된 체크아웃이 필요합니다.")
        repo = parsed.path.strip("/")
    repo = repo.removesuffix(".git")
    if not REPO_NAME.fullmatch(repo) or any(part in (".", "..") for part in repo.split("/")):
        raise HTTPException(422, "GitHub origin을 확인할 수 없습니다.")
    return repo


async def github(method: str, route: str, *, payload: dict | None = None, authenticated: bool = False, token: str = ""):
    token = token or os.environ.get("ANA_GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if method != "GET" and not token:
        raise HTTPException(503, "GitHub 변경 작업에는 서버의 ANA_GITHUB_TOKEN 설정이 필요합니다.")
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token and (authenticated or method != "GET"):
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with httpx.AsyncClient(base_url="https://api.github.com", headers=headers, timeout=12) as client:
            response = await client.request(method, route, json=payload)
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, "GitHub 응답을 읽지 못했습니다.") from exc
    if not response.is_success:
        detail = data.get("message", "GitHub 요청 실패") if isinstance(data, dict) else "GitHub 요청 실패"
        raise HTTPException(409 if response.status_code == 422 else response.status_code, str(detail)[:500])
    return data


def item_info(item: dict) -> dict:
    return {"number": item["number"], "title": item["title"], "url": item["html_url"],
            "state": "merged" if item.get("merged") else item["state"], "body": item.get("body") or ""}


async def describe(repo: str, issue: int | None, pull: int | None, *, authenticated: bool = False) -> dict:
    root = f"/repos/{repo}"
    result: dict = {"repo": repo, "issue": None, "pull": None, "checks": [], "comments": []}
    if issue:
        result["issue"] = item_info(await github("GET", f"{root}/issues/{issue}", authenticated=authenticated))
    if not pull:
        return result
    data = await github("GET", f"{root}/pulls/{pull}", authenticated=authenticated)
    result["pull"] = {**item_info(data), "head": data["head"]["sha"],
                      "base": data["base"]["ref"], "branch": data["head"]["ref"]}
    commit = data["head"]["sha"]
    comment_paths = (f"issues/{pull}/comments", f"pulls/{pull}/comments", f"pulls/{pull}/reviews")
    checks, statuses, *groups = await asyncio.gather(
        github("GET", f"{root}/commits/{commit}/check-runs?per_page=30", authenticated=authenticated),
        github("GET", f"{root}/commits/{commit}/status", authenticated=authenticated),
        *(github("GET", f"{root}/{rel}?per_page=25", authenticated=authenticated) for rel in comment_paths),
        return_exceptions=True,
    )
    if isinstance(checks, dict):
        result["checks"].extend({"name": check["name"], "status": check["conclusion"] or check["status"],
                                 "url": check.get("details_url")} for check in checks.get("check_runs", []))
    if isinstance(statuses, dict):
        result["checks"].extend({"name": check["context"], "status": check["state"],
                                 "url": check.get("target_url")} for check in statuses.get("statuses", []))
    for group in groups:
        if isinstance(group, list):
            result["comments"].extend({
                "author": (note.get("user") or {}).get("login", ""), "body": note.get("body") or "",
                "url": note.get("html_url"), "path": note.get("path"), "line": note.get("line"),
                "state": note.get("state"),
            } for note in group if note.get("body"))
    result["partial"] = any(isinstance(group, Exception) for group in (checks, statuses, *groups))
    return result
