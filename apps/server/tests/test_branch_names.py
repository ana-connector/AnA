"""Conventional branch names derived from a plain title, offline."""
import subprocess

import pytest

from packages.orchestrator.branch_names import branch_name_for, infer_type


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
def test_titles_become_type_prefixed_kebab_names(title, expected):
    assert branch_name_for(title) == expected


@pytest.mark.parametrize("title", [
    "!!!", "", "   ", "가나다", "Weird/..name~^:?*[x]", "한글 only Ünïcode", "a" * 300,
    "../../etc", "release.lock", "-leading", "feat/x y z",
])
def test_every_derived_name_is_valid_to_git_and_readable(title, tmp_path):
    name = branch_name_for(title)

    assert subprocess.run(["git", "check-ref-format", "--branch", name]).returncode == 0
    kind, _, topic = name.partition("/")
    assert kind in {"feat", "fix", "docs", "refactor", "test", "chore", "hotfix", "release"}
    assert topic and topic == topic.lower() and "--" not in topic and len(topic) <= 40
    assert not topic.startswith("-") and not topic.endswith(("-", ".lock"))


def test_an_unreadable_title_never_becomes_a_digest():
    assert branch_name_for("가나다") == "feat/work"
    assert branch_name_for("!!!") == "feat/work"


def test_the_hint_is_used_only_when_the_title_says_nothing():
    assert branch_name_for("가나다", "Fix docs bugs\nmore") == "fix/docs-bugs"
    assert branch_name_for("로그인 개선", "Fix docs bugs") == "feat/login-improve"


def test_type_inference_prefers_the_more_specific_type():
    assert infer_type("긴급 버그 수정") == "hotfix"
    assert infer_type("릴리즈 버그 수정") == "release"
    assert infer_type("테스트 추가") == "test"
    assert infer_type("something new") == "feat"
