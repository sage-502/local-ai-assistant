"""대화 기록과 설정을 SQLite에 저장한다 (PC 안에만 저장됨)."""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path


def default_db_path() -> Path:
    base = Path(os.environ.get("APPDATA", Path.home())) / "LocalAssistant"
    base.mkdir(parents=True, exist_ok=True)
    return base / "data.db"


DEFAULT_SETTINGS = {
    "model": "qwen3:4b-instruct",
    "host": "http://127.0.0.1:11434",
    "system_prompt": (
        "당신은 사용자의 PC에서 실행되는 친절한 개인 비서입니다. "
        "기본적으로 한국어로, 간결하고 정확하게 답하세요. 모르는 것은 모른다고 말하세요."
    ),
    "temperature": 0.7,
    "num_ctx": 4096,
    "think": False,
    "auto_memory": True,
    "voice_auto_send": False,
    "auto_tts": False,
    "tts_voice": "",
    "tts_rate": 0,
    "web_enabled": True,
    "weather_place": "서울",
    "user_nickname": "",   # 비서가 나를 부르는 이름
    "assistant_name": "",  # 비서 애칭 (비어 있으면 '로컬 AI 비서')
    "theme_mode": "light",       # light | dark
    "theme_accent": "#2563eb",
    "theme_font": "Malgun Gothic",
    "theme_font_size": 14,
    "close_to_tray": False,      # 창을 닫아도 트레이에서 계속 실행 (반복 알림용)
    "routine_conv_id": None,
    "event_alert_minutes": 10,
    "global_hotkey": "Ctrl+Shift+Space",  # 어디서든 비서 부르기 (비우면 끔)
    "clipboard_bar": True,       # 복사한 글이 있으면 요약·번역 버튼 보여주기   # 일정 시작 N분 전 알림 카드 (0이면 끔)     # '🔔 반복 알림' 대화 번호
    "ui_mode": "full",  # full | mini — 마지막에 쓴 모드로 다시 연다
    "mini_geometry": None,
    "mini_collapsed": False,
}


class Storage:
    def __init__(self, path: Path | None = None):
        self.path = path or default_db_path()
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        self.db.commit()

    # ---- 설정 ----
    def get_settings(self) -> dict:
        s = dict(DEFAULT_SETTINGS)
        for row in self.db.execute("SELECT key, value FROM settings"):
            s[row["key"]] = json.loads(row["value"])
        return s

    def save_settings(self, settings: dict) -> None:
        self.db.executemany(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            [(k, json.dumps(v, ensure_ascii=False)) for k, v in settings.items()],
        )
        self.db.commit()

    # ---- 대화 ----
    def list_conversations(self) -> list[sqlite3.Row]:
        return list(self.db.execute("SELECT * FROM conversations ORDER BY updated_at DESC"))

    def create_conversation(self, title: str = "새 대화") -> int:
        now = time.time()
        cur = self.db.execute(
            "INSERT INTO conversations(title, created_at, updated_at) VALUES(?, ?, ?)",
            (title, now, now),
        )
        self.db.commit()
        return cur.lastrowid

    def rename_conversation(self, conv_id: int, title: str) -> None:
        self.db.execute("UPDATE conversations SET title = ? WHERE id = ?", (title, conv_id))
        self.db.commit()

    def delete_conversation(self, conv_id: int) -> None:
        self.db.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
        self.db.commit()

    def get_messages(self, conv_id: int) -> list[dict]:
        rows = self.db.execute(
            "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id",
            (conv_id,),
        )
        return [{"role": r["role"], "content": r["content"]} for r in rows]

    def add_message(self, conv_id: int, role: str, content: str) -> None:
        now = time.time()
        self.db.execute(
            "INSERT INTO messages(conversation_id, role, content, created_at) VALUES(?, ?, ?, ?)",
            (conv_id, role, content, now),
        )
        self.db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conv_id))
        self.db.commit()

    # ---- 기억 (사용자에 대한 사실) ----
    def list_memories(self) -> list[sqlite3.Row]:
        return list(self.db.execute("SELECT id, content, created_at FROM memories ORDER BY id"))

    def add_memory(self, content: str) -> int:
        cur = self.db.execute(
            "INSERT INTO memories(content, created_at) VALUES(?, ?)", (content, time.time())
        )
        self.db.commit()
        return cur.lastrowid

    def update_memory(self, mem_id: int, content: str) -> None:
        self.db.execute("UPDATE memories SET content = ? WHERE id = ?", (content, mem_id))
        self.db.commit()

    def delete_memory(self, mem_id: int) -> None:
        self.db.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
        self.db.commit()
