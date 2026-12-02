"""Ollama 로컬 API와 통신하는 얇은 클라이언트."""
from __future__ import annotations

import json
from typing import Iterator

import requests

DEFAULT_HOST = "http://127.0.0.1:11434"


class OllamaError(RuntimeError):
    pass


def split_thinking(text: str) -> tuple[str, bool]:
    """답변에 섞여 나온 <think>…</think> 생각 과정을 걷어낸다.

    (보여줄 답변, 아직 생각 중인지)를 돌려준다. 여는 태그 없이
    닫는 태그만 나오는 모델도 있어서, 닫는 태그 앞부분은 모두 버린다.
    """
    if "</think>" in text:
        return text.split("</think>", 1)[1].lstrip(), False
    if text.lstrip().startswith("<think>"):
        return "", True
    return text, False


class OllamaClient:
    """num_ctx(기억 길이)가 호출마다 다르면 Ollama가 모델을 통째로 다시 불러온다(이 PC에서 15~20초).
    그래서 따로 지정하지 않은 호출은 모두 같은 num_ctx를 쓰고, 모델은 30분 동안 올려둔다."""

    KEEP_ALIVE = "30m"

    def __init__(self, host: str = DEFAULT_HOST, num_ctx: int = 4096):
        self.host = host.rstrip("/")
        self.num_ctx = num_ctx

    def _options(self, options: dict | None) -> dict:
        opts = dict(options or {})
        opts.setdefault("num_ctx", self.num_ctx)
        return opts

    def warm_up(self, model: str) -> None:
        """모델을 미리 GPU에 올려둔다 (앱 시작 때 백그라운드에서)."""
        try:
            requests.post(f"{self.host}/api/generate", timeout=(5, 300), json={
                "model": model, "keep_alive": self.KEEP_ALIVE, "options": {"num_ctx": self.num_ctx},
            })
        except requests.RequestException:
            pass

    def is_running(self) -> bool:
        try:
            return requests.get(f"{self.host}/api/version", timeout=2).ok
        except requests.RequestException:
            return False

    def list_models(self) -> list[str]:
        try:
            r = requests.get(f"{self.host}/api/tags", timeout=5)
            r.raise_for_status()
        except requests.RequestException as e:
            raise OllamaError(f"Ollama에 연결할 수 없어요: {e}") from e
        return sorted(m["name"] for m in r.json().get("models", []))

    def chat(self, model: str, messages: list[dict], options: dict | None = None, format=None) -> str:
        """스트리밍 없이 한 번에 답을 받는다. format에 JSON 스키마를 주면 그 형식으로 답한다."""
        payload: dict = {"model": model, "messages": messages, "stream": False,
                         "keep_alive": self.KEEP_ALIVE, "options": self._options(options)}
        if format is not None:
            payload["format"] = format
        try:
            r = requests.post(f"{self.host}/api/chat", json=payload, timeout=(5, 300))
        except requests.RequestException as e:
            raise OllamaError(f"Ollama에 연결할 수 없어요: {e}") from e
        if r.status_code >= 400:
            raise OllamaError(r.text)
        content = (r.json().get("message") or {}).get("content", "")
        return split_thinking(content)[0]

    def chat_stream(
        self,
        model: str,
        messages: list[dict],
        options: dict | None = None,
        think: bool | None = False,
        tools: list[dict] | None = None,
    ) -> Iterator[tuple[str, object]]:
        """("content" | "thinking", 텍스트 조각) 또는 ("tool_calls", [호출...])을 차례로 돌려준다."""
        payload: dict = {"model": model, "messages": messages, "stream": True,
                         "keep_alive": self.KEEP_ALIVE, "options": self._options(options)}
        if think is not None:
            payload["think"] = think
        if tools:
            payload["tools"] = tools

        try:
            r = requests.post(f"{self.host}/api/chat", json=payload, stream=True, timeout=(5, 600))
        except requests.RequestException as e:
            raise OllamaError(f"Ollama에 연결할 수 없어요: {e}") from e

        if r.status_code >= 400:
            try:
                msg = r.json().get("error", r.text)
            except ValueError:
                msg = r.text
            # 생각 모드를 지원하지 않는 모델이면 think 옵션 없이 다시 시도
            if think is not None and "think" in msg.lower():
                yield from self.chat_stream(model, messages, options, think=None, tools=tools)
                return
            raise OllamaError(msg)

        with r:
            for line in r.iter_lines():
                if not line:
                    continue
                data = json.loads(line)
                if "error" in data:
                    raise OllamaError(data["error"])
                msg = data.get("message") or {}
                if msg.get("thinking"):
                    yield "thinking", msg["thinking"]
                if msg.get("content"):
                    yield "content", msg["content"]
                if msg.get("tool_calls"):
                    yield "tool_calls", msg["tool_calls"]
                if data.get("done"):
                    break
