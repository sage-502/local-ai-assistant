"""음성 입력: 마이크 녹음 + faster-whisper로 PC 안에서 받아쓰기."""
from __future__ import annotations

import os
import threading

import numpy as np

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

SAMPLE_RATE = 16_000  # Whisper가 쓰는 샘플레이트
MAX_SECONDS = 60
DEFAULT_MODEL = "small"  # tiny/base는 한국어가 약하고, medium 이상은 이 PC에서 너무 느리다


class VoiceError(Exception):
    pass


class Recorder:
    """start()로 녹음 시작, stop()으로 끝내고 오디오(float32, 16kHz 모노)를 돌려준다."""

    def __init__(self):
        self._chunks: list[np.ndarray] = []
        self._stream = None
        self._lock = threading.Lock()
        self.level = 0.0  # 현재 소리 크기 (0~1), 화면 표시용

    @property
    def recording(self) -> bool:
        return self._stream is not None

    @property
    def seconds(self) -> float:
        with self._lock:
            return sum(len(c) for c in self._chunks) / SAMPLE_RATE

    def start(self):
        import sounddevice as sd

        self._chunks = []
        try:
            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=self._callback
            )
            self._stream.start()
        except Exception as e:
            self._stream = None
            raise VoiceError(f"마이크를 열 수 없어요: {e}") from e

    def _callback(self, indata, frames, time_info, status):
        mono = indata[:, 0].copy()
        with self._lock:
            self._chunks.append(mono)
        self.level = min(1.0, float(np.sqrt(np.mean(mono**2))) * 8)

    def stop(self) -> np.ndarray:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        self.level = 0.0
        with self._lock:
            audio = np.concatenate(self._chunks) if self._chunks else np.zeros(0, dtype=np.float32)
            self._chunks = []
        return audio


class Transcriber:
    """Whisper 모델을 처음 쓸 때 한 번만 불러온다 (첫 사용 때 모델을 내려받음)."""

    def __init__(self, model_size: str = DEFAULT_MODEL):
        self.model_size = model_size
        self._model = None
        self._lock = threading.Lock()

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def load(self):
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                # GPU(4GB)는 대화 모델이 쓰고 있어서, 음성 인식은 CPU로 돌린다
                self._model = WhisperModel(self.model_size, device="cpu", compute_type="int8")
        return self._model

    def transcribe(self, audio: np.ndarray, language: str = "ko") -> str:
        if len(audio) < SAMPLE_RATE * 0.3:
            return ""
        model = self.load()
        segments, _info = model.transcribe(
            audio,
            language=language,
            beam_size=5,
            vad_filter=True,  # 말 없는 구간을 걸러서 엉뚱한 문장이 생기는 것을 줄인다
            condition_on_previous_text=False,
        )
        return " ".join(s.text.strip() for s in segments).strip()
