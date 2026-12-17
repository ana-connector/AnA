"""Conventional git branch names (`feat/config-ui-improve`).

Two separate jobs, kept apart on purpose:

- `conventional_problem` / `is_conventional` check a name. Every branch ANA
  creates has to pass, so whoever supplies a name — the lead model, a person
  in the UI — gets a precise reason instead of a silently invented name.
- `suggest_branch_name` is a last-resort, offline helper that *proposes* a name
  from a title. It renders ASCII words as they are and Korean ones through a
  small dictionary, and returns None when it cannot do so faithfully (a Korean
  word it does not know, a title with nothing readable). It never fills the
  gap with `feat/work` or a digest: a missing name is asked for, not made up.
"""
import re
from typing import Optional

DEFAULT_TYPE = "feat"
MAX_WORDS = 5
MAX_DESCRIPTOR = 40
MAX_NAME = 60
TYPES = ("feat", "fix", "docs", "refactor", "test", "chore", "hotfix", "release")
FORMAT_HELP = (
    "형식은 <type>/<kebab-case> 이다. type은 " + ", ".join(TYPES) + " 중 하나, "
    "뒤는 소문자 영문·숫자를 하이픈으로 이은 의미 있는 영어 설명이다 "
    "(예: feat/config-ui-improve, fix/docs-bugs, refactor/auth-module)."
)
_NAME = re.compile(r"(?:%s)/[a-z0-9]+(?:-[a-z0-9]+)*" % "|".join(TYPES))
_PLACEHOLDERS = frozenset({"work", "branch", "task", "tmp", "temp", "misc", "wip", "name"})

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
# Words and endings that carry no topic. Whole filler words are dropped only as
# a complete word; endings only after a word the dictionary knows, so an
# unknown word made of such syllables is still reported as unknown.
_FILLER_WORDS = frozenset({"전체", "및", "새", "새로운", "좀", "관련", "대한", "위한", "해줘", "해주세요",
                           "하기", "하게", "만들기", "만들어줘", "만들어", "제대로"})
_ENDINGS = frozenset({"별", "의", "을", "를", "은", "는", "이", "가", "에", "에서", "로", "으로", "와", "과",
                      "도", "만", "용", "시", "들", "하기", "하게", "화", "해줘", "해주세요"})
_TOKEN = re.compile(r"[a-z0-9]+|[가-힣]+")


def _hangul_words(run: str) -> Optional[list[str]]:
    """The English words for a Korean run, or None if any part is unknown."""
    if run in _FILLER_WORDS:
        return []
    words, index = [], 0
    while index < len(run):
        if index and run[index:] in _ENDINGS:
            break
        key = next((key for key in _KOREAN_KEYS if run.startswith(key, index)), "")
        if not key:
            return None
        if _KOREAN[key]:
            words.append(_KOREAN[key])
        index += len(key)
    return words


def infer_type(title: str) -> str:
    text = (title or "").lower()
    ascii_words = set(re.findall(r"[a-z0-9]+", text))
    for kind, korean, english in _TYPE_RULES:
        if ascii_words & english or any(word in text for word in korean):
            return kind
    return DEFAULT_TYPE


def _words(title: str) -> Optional[list[str]]:
    words: list[str] = []
    for token in _TOKEN.findall((title or "").lower()):
        rendered = _hangul_words(token) if "가" <= token[0] <= "힣" else [token]
        if rendered is None:
            return None
        for word in rendered:
            if word not in _STOPWORDS and word not in words:
                words.append(word)
    return words


def _looks_opaque(word: str) -> bool:
    return len(word) >= 7 and re.fullmatch(r"[0-9a-f]+", word) is not None and any(
        c.isdigit() for c in word) and any(c.isalpha() for c in word)


def conventional_problem(name: str) -> str:
    """"" when `name` is a conventional branch name, otherwise why not.

    Written for the one who has to fix it — a lead model reading a tool error
    or a person reading the form — so it names the exact rule that failed and
    repeats the format."""
    if not isinstance(name, str) or not name.strip():
        return f"브랜치 이름이 비어 있다. {FORMAT_HELP}"
    if name != name.strip():
        return f"「{name}」 앞뒤에 공백이 있다. {FORMAT_HELP}"
    if len(name) > MAX_NAME:
        return f"「{name}」이 {MAX_NAME}자보다 길다. {FORMAT_HELP}"
    kind, slash, topic = name.partition("/")
    if not slash or "/" in topic:
        return f"「{name}」에는 슬래시가 정확히 하나 있어야 한다. {FORMAT_HELP}"
    if kind not in TYPES:
        return f"「{name}」의 type 「{kind}」은 허용되지 않는다. {FORMAT_HELP}"
    if not _NAME.fullmatch(name):
        return (f"「{name}」의 설명 부분은 소문자 영문·숫자를 하이픈 하나로 이어야 한다 "
                f"(한글, 대문자, 공백, 밑줄, 연속·끝 하이픈 금지). {FORMAT_HELP}")
    words = topic.split("-")
    if not any(c.isalpha() for c in topic):
        return f"「{name}」의 설명에 영어 단어가 없다. {FORMAT_HELP}"
    if any(_looks_opaque(word) for word in words):
        return f"「{name}」에 해시처럼 읽을 수 없는 조각이 있다. {FORMAT_HELP}"
    if all(word in _PLACEHOLDERS for word in words):
        return f"「{name}」은 무엇을 하는 브랜치인지 알 수 없다. 요청 내용을 설명하는 단어를 써라. {FORMAT_HELP}"
    return ""


def is_conventional(name: str) -> bool:
    return not conventional_problem(name)


def suggest_branch_name(title: str, hint: str = "") -> Optional[str]:
    """`<type>/<kebab-descriptor>` for a title, or None when it cannot be done
    faithfully.

    A last-resort offline suggestion, not a guarantee: a Korean word outside
    the dictionary, or a title with nothing readable, gives None so the caller
    asks for a name instead of making one up. `hint` (a task prompt, say) is
    read only when the title cannot be rendered."""
    for text in (title, hint.strip().splitlines()[0][:120] if hint and hint.strip() else ""):
        words = _words(text)
        if not words:
            continue
        kind = infer_type(text)
        words = ([word for word in words if word != kind] or words)[:MAX_WORDS]
        descriptor = ""
        for word in words:
            candidate = f"{descriptor}-{word}" if descriptor else word
            if len(candidate) > MAX_DESCRIPTOR:
                break
            descriptor = candidate
        name = f"{kind}/{descriptor}"
        if is_conventional(name):
            return name
    return None
