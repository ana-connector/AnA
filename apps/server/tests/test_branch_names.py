"""Conventional branch names: strict validation, and an honest offline suggestion."""
import subprocess

import pytest

from packages.orchestrator.branch_names import (
    conventional_problem, infer_type, is_conventional, suggest_branch_name,
)


@pytest.mark.parametrize("name", [
    "feat/config-ui-improve", "fix/docs-bugs", "docs/readme-update", "refactor/auth-module",
    "test/login-flow", "chore/bump-deps", "hotfix/login-outage", "release/v2-beta",
    "feat/oauth2-login", "fix/" + "a" * 40,
])
def test_valid_names_pass(name):
    assert conventional_problem(name) == ""
    assert subprocess.run(["git", "check-ref-format", "--branch", name]).returncode == 0


@pytest.mark.parametrize("name", [
    "", "   ", "feat", "feat/", "/config", "Feat/config-ui", "feat/Config-UI", "feat/config ui",
    "feat/로그인-개선", "feat/로그인", "feature/config-ui", "wip/config-ui", "bugfix/x-y",
    "feat//config-ui", "feat/config/ui", "feat/config--ui", "feat/-config", "feat/config-",
    "feat/config_ui", "feat/config.lock", "feat/" + "a" * 70, " feat/config-ui",
    "ana/branch/branch-cea7cfb8", "feat/1a2b3c4d5e", "feat/branch-1a2b3c4d", "feat/work",
    "fix/misc-tmp", "feat/123", "feat/a..b", None,
])
def test_invalid_names_are_refused_with_the_format(name):
    problem = conventional_problem(name)
    assert problem
    assert "feat/config-ui-improve" in problem
    assert not is_conventional(name)


@pytest.mark.parametrize("title,expected", [
    ("세션별 라우팅 단계 저장", "feat/session-routing-tier-save"),
    ("전체 작업 초시계 수정", "fix/task-stopwatch"),
    ("로그인 화면 개선", "feat/login-screen-improve"),
    ("README 문서 업데이트", "docs/readme-update"),
    ("리팩터링: 인증 모듈 정리", "refactor/auth-module-cleanup"),
    ("긴급 로그인 장애 수정", "hotfix/login-outage-fix"),
    ("Fix docs bugs", "fix/docs-bugs"),
    ("Add config UI improve", "feat/config-ui-improve"),
    ("Update the CI build", "chore/update-ci-build"),
])
def test_faithful_titles_become_conventional_names(title, expected):
    assert suggest_branch_name(title) == expected


@pytest.mark.parametrize("title", [
    "", "   ", "!!!", "가나다", "한글 only Ünïcode", "버전 태그 쿼카",
])
def test_an_unfaithful_title_gives_no_name_instead_of_a_poor_one(title):
    assert suggest_branch_name(title) is None


@pytest.mark.parametrize("title", [
    "Weird/..name~^:?*[x]", "a" * 300, "release.lock", "-leading", "feat/x y z", "Fix docs bugs 로그인",
])
def test_any_suggestion_is_conventional_and_valid_to_git(title):
    name = suggest_branch_name(title)
    if name is not None:
        assert is_conventional(name)
        assert subprocess.run(["git", "check-ref-format", "--branch", name]).returncode == 0


def test_the_hint_is_used_only_when_the_title_cannot_be_rendered():
    assert suggest_branch_name("가나다", "Fix docs bugs\nmore") == "fix/docs-bugs"
    assert suggest_branch_name("로그인 개선", "Fix docs bugs") == "feat/login-improve"
    assert suggest_branch_name("가나다", "") is None


def test_type_inference_prefers_the_more_specific_type():
    assert infer_type("긴급 버그 수정") == "hotfix"
    assert infer_type("릴리즈 버그 수정") == "release"
    assert infer_type("테스트 추가") == "test"
    assert infer_type("something new") == "feat"
