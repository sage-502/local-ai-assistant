"""첨부 파일(txt, md) 읽기와 메시지에 넣는 형식."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

ALLOWED_EXTS = {".txt", ".md", ".markdown"}
MAX_CHARS = 20_000  # 이보다 길면 잘라낸다 (4B 모델과 이 PC 메모리를 고려)
ENCODINGS = ("utf-8-sig", "cp949", "utf-16")

START = "<<<첨부 파일: {name}>>>"
END = "<<<첨부 파일 끝>>>"
BLOCK_RE = re.compile(r"<<<첨부 파일: (.+?)>>>\n.*?\n<<<첨부 파일 끝>>>\n*", re.S)


class FileReadError(Exception):
    pass


@dataclass
class Attachment:
    name: str
    text: str
    truncated: bool
    original_chars: int


def is_supported(path: str | Path) -> bool:
    return Path(path).suffix.lower() in ALLOWED_EXTS


def read_attachment(path: str | Path) -> Attachment:
    p = Path(path)
    if not is_supported(p):
        raise FileReadError(f"{p.name}: txt, md 파일만 읽을 수 있어요.")
    try:
        data = p.read_bytes()
    except OSError as e:
        raise FileReadError(f"{p.name}: 파일을 열 수 없어요 ({e.strerror}).") from e
    if b"\x00" in data[:4096] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise FileReadError(f"{p.name}: 텍스트 파일이 아닌 것 같아요.")
    for enc in ENCODINGS:
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise FileReadError(f"{p.name}: 글자 인코딩을 알아볼 수 없어요.")
    text = text.replace("\r\n", "\n").strip()
    if not text:
        raise FileReadError(f"{p.name}: 빈 파일이에요.")
    original = len(text)
    truncated = original > MAX_CHARS
    if truncated:
        text = text[:MAX_CHARS]
    return Attachment(p.name, text, truncated, original)


def compose_message(question: str, attachments: list[Attachment]) -> str:
    """모델에게 보낼 메시지: 파일 내용 블록들 + 사용자 질문."""
    parts = []
    for a in attachments:
        body = a.text
        if a.truncated:
            body += f"\n\n(파일이 길어서 앞부분 {MAX_CHARS:,}자만 넣었어요. 전체 {a.original_chars:,}자)"
        parts.append(f"{START.format(name=a.name)}\n{body}\n{END}")
    parts.append(question)
    return "\n\n".join(parts)


def display_text(message: str) -> str:
    """화면에는 파일 내용 대신 파일 이름만 보여준다."""
    names = BLOCK_RE.findall(message)
    if not names:
        return message
    rest = BLOCK_RE.sub("", message).strip()
    chips = "  ".join(f"📄 **{n}**" for n in names)
    return f"{chips}\n\n{rest}" if rest else chips


def estimate_tokens(text: str) -> int:
    """대략적인 토큰 수 (한글은 글자당 약 1토큰, 영어는 4글자당 약 1토큰)."""
    korean = len(re.findall(r"[가-힣]", text))
    return korean + (len(text) - korean) // 3
