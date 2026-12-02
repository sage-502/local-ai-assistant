"""음성 출력: 윈도우에 내장된 음성(SAPI)으로 답변을 읽어준다. 인터넷 없이 PC 안에서 동작."""
from __future__ import annotations

import re

SVSF_ASYNC = 1
SVSF_PURGE = 2
SVSF_IS_NOT_XML = 16
RUNNING = 2

VOICE_CATEGORIES = (
    r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech_OneCore\Voices",  # 더 자연스러운 목소리
    r"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech\Voices",
)


def clean_for_speech(text: str) -> str:
    """마크다운과 기호를 걷어내서 소리 내어 읽기 좋은 글로 만든다."""
    text = re.sub(r"```.*?(```|$)", " 코드는 화면을 확인해 주세요. ", text, flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)  # 이미지
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)  # 링크 → 글자만
    text = re.sub(r"https?://\S+", " 링크 ", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.M)  # 제목
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.M)  # 글머리표
    text = re.sub(r"^\s*>\s?", "", text, flags=re.M)  # 인용
    text = re.sub(r"^\s*\|?[\s:|-]+\|[\s:|-]*$", "", text, flags=re.M)  # 표 구분선
    text = text.replace("|", ", ")
    text = re.sub(r"(\*\*|__|\*|_|~~)", "", text)
    text = re.sub(r"_\(중지됨\)_|\(중지됨\)", "", text)
    text = re.sub(r"[\U0001F000-\U0001FAFF☀-➿️]", "", text)  # 이모지
    text = re.sub(r"\n{2,}", ". ", text)
    text = re.sub(r"([^.!?。,:;\s])[ \t]*\n", r"\1. ", text)  # 줄이 끝나면 잠깐 쉬게
    text = re.sub(r"\s+", " ", text)
    return text.strip(" .")


class Speaker:
    """윈도우 SAPI 음성. 메인(GUI) 스레드에서 만들고 써야 한다. 읽기는 비동기."""

    def __init__(self):
        import win32com.client

        self._client = win32com.client
        self.voice = win32com.client.Dispatch("SAPI.SpVoice")
        self._tokens = self._find_voices()

    def _find_voices(self) -> dict[str, object]:
        tokens: dict[str, object] = {}
        for cat_id in VOICE_CATEGORIES:
            try:
                cat = self._client.Dispatch("SAPI.SpObjectTokenCategory")
                cat.SetId(cat_id, False)
                for t in cat.EnumerateTokens():
                    tokens.setdefault(t.GetDescription(), t)
            except Exception:
                continue
        return tokens

    def voice_names(self) -> list[str]:
        """한국어 목소리를 앞에 둔다."""
        names = list(self._tokens)
        return sorted(names, key=lambda n: (("Korean" not in n and "한국어" not in n), n))

    def set_voice(self, name: str) -> None:
        if not name or name not in self._tokens:
            names = self.voice_names()
            if not names:
                return
            name = names[0]
        try:
            self.voice.Voice = self._tokens[name]
        except Exception:
            pass  # 일부 목소리는 SAPI에서 고를 수 없을 수 있다 → 기본 목소리 유지

    def set_rate(self, rate: int) -> None:
        """-10(느림) ~ 10(빠름)."""
        self.voice.Rate = max(-10, min(10, int(rate)))

    def speak(self, text: str) -> bool:
        text = clean_for_speech(text)
        if not text:
            return False
        self.voice.Speak(text, SVSF_ASYNC | SVSF_PURGE | SVSF_IS_NOT_XML)
        return True

    def stop(self) -> None:
        self.voice.Speak("", SVSF_ASYNC | SVSF_PURGE)

    @property
    def speaking(self) -> bool:
        try:
            return self.voice.Status.RunningState == RUNNING
        except Exception:
            return False
