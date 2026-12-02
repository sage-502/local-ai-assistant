"""이름 설정: 사용자 닉네임과 비서 애칭.

설정창에서 정하거나, 대화에서 "나를 ○○라고 불러줘", "네 이름은 ○○로 하자"처럼 말하면 바꾼다.
대화 속 요청은 4B 모델에 맡기지 않고 문장 패턴으로 알아듣는다 (빠르고 확실하게).
"""
from __future__ import annotations

import re

DEFAULT_ASSISTANT = "로컬 AI 비서"

_NAME = r"['\"“”‘’]?([가-힣A-Za-z0-9][가-힣A-Za-z0-9 ]{0,11}?)['\"“”‘’]?"
# "나를/날 ○○(이)라고 불러줘", "내 닉네임은 ○○(이)야", "나는 ○○(이)라고 불러"
USER_RE = re.compile(
    rf"(?:앞으로\s*)?(?:나를|날|저를|절)\s*{_NAME}\s*(?:이?라고|으?로)\s*(?:불러|부르|호칭)"
    rf"|(?:내|제)\s*(?:닉네임|별명|호칭)\s*(?:은|는|을|를)?\s*{_NAME}\s*(?:이?야|이에요|예요|입니다|으?로\s*(?:해|하자|할게|바꿔))"
)
# "네/너 이름은 ○○(이)야/로 하자", "너를/널 ○○(이)라고 부를게", "너는 이제 ○○(이)야"
ASSISTANT_RE = re.compile(
    rf"(?:네|너|너의|니)\s*(?:이름|애칭|별명)\s*(?:은|는|을|를)?\s*{_NAME}\s*(?:이?야|이에요|예요|이?고(?=\s)|이?라고\s*(?:할게|하자|부를게)|으?로\s*(?:해|하자|할게|정했어|바꿔|바꾸자))"
    rf"|(?:너를|널)\s*{_NAME}\s*(?:이?라고|으?로)\s*(?:부를게|부를래|할게|하자)"
    rf"|너는?\s*이제(?:부터)?\s*{_NAME}\s*(?:이?야|이에요|예요)(?!\?)"
)


def has_batchim(word: str) -> bool:
    """마지막 글자에 받침이 있는지 (한글이 아니면 없다고 본다)."""
    if not word:
        return False
    ch = word[-1]
    return "가" <= ch <= "힣" and (ord(ch) - 0xAC00) % 28 != 0


def call(name: str) -> str:
    """'지은' → '지은이라고', '루나' → '루나라고'"""
    return name + ("이라고" if has_batchim(name) else "라고")


def _clean(name: str | None) -> str:
    name = (name or "").strip()
    # "지은이라고"의 '이'처럼 조사가 이름에 붙어 잡힌 경우는 정규식이 이미 떼어낸다
    return name if 1 <= len(name) <= 12 else ""


def detect(message: str) -> dict:
    """대화 속 이름 바꾸기 요청. {'user_nickname': ..., 'assistant_name': ...} 중 찾은 것만."""
    out = {}
    if "?" in message:  # "나를 뭐라고 불러?" 같은 질문은 바꾸지 않는다
        return out
    m = USER_RE.search(message)
    if m:
        name = _clean(next((g for g in m.groups() if g), ""))
        if name and name not in ("뭐", "어떻게", "뭐라"):
            out["user_nickname"] = name
    m = ASSISTANT_RE.search(message)
    if m:
        name = _clean(next((g for g in m.groups() if g), ""))
        if name and name not in ("뭐", "어떻게", "뭐라"):
            out["assistant_name"] = name
    return out


def reply(changes: dict) -> str:
    """이름을 바꿨을 때 코드가 하는 답."""
    parts = []
    if "assistant_name" in changes:
        name = changes["assistant_name"]
        parts.append(f"좋아요! 이제부터 제 이름은 '{name}'{'이에요' if has_batchim(name) else '예요'}.")
    if "user_nickname" in changes:
        parts.append(f"앞으로 {call(changes['user_nickname'])} 부를게요.")
    parts.append("⚙ 설정에서 언제든 바꿀 수 있어요.")
    return " ".join(parts)


def system_prompt(user_nickname: str, assistant_name: str) -> str:
    """시스템 프롬프트 맨 앞에 붙일 이름 안내. 둘 다 없으면 빈 문자열."""
    lines = []
    if assistant_name:
        lines.append(f"당신의 이름은 '{assistant_name}'입니다. 이름을 물으면 이렇게 소개하세요.")
    if user_nickname:
        lines.append(f"사용자를 '{user_nickname}'(이)라고 부르세요. 매번 부를 필요는 없고, 인사하거나 자연스러울 때만 부르세요.")
    return "\n".join(lines)


def display_name(assistant_name: str) -> str:
    return assistant_name or DEFAULT_ASSISTANT
