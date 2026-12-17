"""Conventional git branch names (`feat/config-ui-improve`) from a plain title.

Pure and offline on purpose: a branch is created in the middle of a request, so
there is no network or model call here. The type comes from keywords, the
descriptor from an English kebab-case rendering of the words that can be read —
ASCII words as they are, Korean ones through a small dictionary. Words the
dictionary does not know are left out rather than replaced with a digest.
"""
import re

DEFAULT_TYPE = "feat"
FALLBACK_TOPIC = "work"
MAX_WORDS = 5
MAX_DESCRIPTOR = 40

# First match wins, so a hotfix is not filed as a plain fix.
_TYPE_RULES: tuple[tuple[str, tuple[str, ...], frozenset[str]], ...] = (
    ("hotfix", ("긴급", "핫픽스"), frozenset({"hotfix", "urgent"})),
    ("release", ("릴리즈", "릴리스", "출시"), frozenset({"release"})),
    ("fix", ("수정", "버그", "오류", "에러", "고쳐", "고치", "해결", "장애", "복구"),
     frozenset({"fix", "fixes", "fixed", "bug", "bugs", "bugfix", "error", "errors", "crash"})),
    ("test", ("테스트",), frozenset({"test", "tests", "testing", "spec"})),
    ("docs", ("문서", "독스", "리드미", "주석"), frozenset({"doc", "docs", "documentation", "readme"})),
    ("refactor", ("리팩", "정리"), frozenset({"refactor", "refactoring", "cleanup", "restructure"})),
    ("chore", ("의존성", "빌드", "린트"),
     frozenset({"chore", "deps", "dependency", "dependencies", "bump", "lint", "ci", "build", "upgrade"})),
)

_STOPWORDS = frozenset({
    "a", "an", "the", "to", "of", "for", "and", "or", "in", "on", "with", "add", "adds",
    "implement", "create", "make", "new", "some", "please",
})

# Longest key wins at each position, so 저장소 is not read as 저장 + a stray 소.
# An empty value consumes the word without saying anything.
_KOREAN = {
    "세션": "session", "라우팅": "routing", "단계": "tier", "저장소": "repo", "저장": "save",
    "기억": "persist", "복원": "restore", "채팅": "chat", "대화": "chat", "메시지": "message",
    "입력창": "composer", "입력": "input", "초시계": "stopwatch", "타이머": "timer", "시간": "time",
    "작업": "task", "브랜치": "branch", "이름": "name", "규칙": "convention", "병합": "merge",
    "머지": "merge", "충돌": "conflict", "커밋": "commit", "푸시": "push", "태그": "tag",
    "릴리즈": "release", "릴리스": "release", "배포": "deploy", "버전": "version",
    "설정": "config", "구성": "config", "화면": "screen", "페이지": "page", "버튼": "button",
    "목록": "list", "메뉴": "menu", "사이드바": "sidebar", "헤더": "header", "디자인": "design",
    "스타일": "style", "테마": "theme", "다크": "dark", "모드": "mode", "아이콘": "icon",
    "로그인": "login", "로그아웃": "logout", "인증": "auth", "권한": "permission", "회원": "user",
    "사용자": "user", "계정": "account", "비밀번호": "password", "토큰": "token", "키": "key",
    "보안": "security", "시크릿": "secret", "서버": "server", "클라이언트": "client",
    "데이터베이스": "database", "데이터": "data", "캐시": "cache", "스키마": "schema",
    "마이그레이션": "migration", "컨테이너": "container", "도커": "docker", "환경": "env",
    "파일": "file", "폴더": "folder", "경로": "path", "이미지": "image", "음성": "voice",
    "검색": "search", "알림": "notify", "로그": "log", "오류": "error", "에러": "error",
    "버그": "bug", "문서": "docs", "테스트": "test", "성능": "perf", "속도": "speed",
    "최적화": "optimize", "개선": "improve", "향상": "improve", "변경": "change", "수정": "fix",
    "삭제": "delete", "제거": "remove", "생성": "create", "추가": "", "기능": "", "구현": "",
    "적용": "apply", "지원": "support", "연동": "integration", "연결": "connect", "접속": "connect",
    "인터페이스": "interface", "컴포넌트": "component", "모델": "model", "에이전트": "agent",
    "워커": "worker", "위임": "delegate", "프롬프트": "prompt", "컨텍스트": "context",
    "제한": "limit", "한도": "limit", "상태": "status", "표시": "display", "출력": "output",
    "실행": "run", "중지": "stop", "취소": "cancel", "재시도": "retry", "재접속": "reconnect",
    "새로고침": "reload", "업데이트": "update", "의존성": "deps", "빌드": "build", "린트": "lint",
    "리팩터링": "refactor", "리팩토링": "refactor", "리팩터": "refactor", "리팩": "refactor",
    "정리": "cleanup", "구조": "structure", "코드": "code", "모듈": "module", "패키지": "package",
    "깃허브": "github", "깃": "git", "원격": "remote", "복제": "clone", "프로젝트": "project",
    "워크스페이스": "workspace", "체크아웃": "checkout", "긴급": "", "핫픽스": "hotfix",
    "출시": "launch", "해결": "", "고쳐": "", "고치": "", "장애": "outage", "복구": "recover",
}
_KOREAN_KEYS = sorted(_KOREAN, key=len, reverse=True)
_TOKEN = re.compile(r"[a-z0-9]+|[가-힣]+")


def _hangul_words(run: str) -> list[str]:
    words, index = [], 0
    while index < len(run):
        key = next((key for key in _KOREAN_KEYS if run.startswith(key, index)), "")
        if key:
            if _KOREAN[key]:
                words.append(_KOREAN[key])
            index += len(key)
        else:
            index += 1
    return words


def infer_type(title: str) -> str:
    text = (title or "").lower()
    ascii_words = set(re.findall(r"[a-z0-9]+", text))
    for kind, korean, english in _TYPE_RULES:
        if ascii_words & english or any(word in text for word in korean):
            return kind
    return DEFAULT_TYPE


def _words(title: str) -> list[str]:
    words: list[str] = []
    for token in _TOKEN.findall((title or "").lower()):
        for word in (_hangul_words(token) if "가" <= token[0] <= "힣" else [token]):
            if word not in _STOPWORDS and word not in words:
                words.append(word)
    return words


def branch_name_for(title: str, hint: str = "") -> str:
    """`<type>/<kebab-descriptor>` for a title in Korean, English or both.

    `hint` (a task prompt, say) is read only when the title has nothing the
    dictionary can render. Always ends in something git accepts: with nothing
    readable at all the result is `<type>/work`, never a digest."""
    words = _words(title)
    if not words and hint:
        title = hint.strip().splitlines()[0][:120] if hint.strip() else ""
        words = _words(title)
    kind = infer_type(title)
    words = ([word for word in words if word != kind] or words)[:MAX_WORDS]
    descriptor = ""
    for word in words:
        candidate = f"{descriptor}-{word}" if descriptor else word
        if len(candidate) > MAX_DESCRIPTOR:
            break
        descriptor = candidate
    return f"{kind}/{descriptor or FALLBACK_TOPIC}"
