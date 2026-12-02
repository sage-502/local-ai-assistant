"""복사한 글 빠른 작업: 요약·번역·다듬기·쉽게 설명.

복사한 글은 첨부 파일과 같은 방식(<<<첨부 파일: 복사한 글>>>)으로 메시지에 넣는다.
화면에는 '📄 복사한 글'과 부탁 말만 보이고, 기억 추출·캘린더·웹 판단은 건너뛴다.
"""
from __future__ import annotations

import re

from . import files

NAME = "복사한 글"
MIN_CHARS = 2

ACTIONS = {
    "summary": ("요약", "위 글의 핵심을 3~5줄로 한국어로 요약해줘."),
    "translate": ("번역", None),  # 글의 언어를 보고 정한다
    "polish": ("다듬기", "위 글의 맞춤법, 띄어쓰기, 어색한 문장을 다듬어줘. 먼저 다듬은 글 전체를 보여주고, "
                         "그 아래에 바뀐 부분을 짧게 정리해줘. 글의 언어는 바꾸지 마."),
    "explain": ("쉽게 설명", "위 글을 중학생도 이해할 수 있게 쉬운 한국어로 풀어서 설명해줘."),
}


def is_korean(text: str) -> bool:
    hangul = len(re.findall(r"[가-힣]", text))
    letters = len(re.findall(r"[A-Za-z가-힣]", text))
    return letters > 0 and hangul / letters >= 0.3


def instruction(key: str, text: str) -> str:
    label, prompt = ACTIONS[key]
    if key == "translate":
        target = "영어" if is_korean(text) else "한국어"
        return f"위 글을 자연스러운 {target}로 번역해줘. 번역한 글만 보여줘."
    return prompt


def attachment(text: str) -> files.Attachment:
    text = text.replace("\r\n", "\n").strip()
    original = len(text)
    truncated = original > files.MAX_CHARS
    return files.Attachment(NAME, text[: files.MAX_CHARS], truncated, original)


def preview(text: str, limit: int = 40) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
