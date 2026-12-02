"""반복 작업: 정해진 때가 되면 오늘의 브리핑·남은 할 일 등을 알려준다.

- after: 매일 N시 이후 앱이 처음 켜져 있을 때 하루 한 번 ("PC를 켰을 때 브리핑")
- at:    매일 N시에 (그 시각에 앱이 꺼져 있었고 1시간 넘게 지났으면 그날은 건너뜀)

알릴 내용은 모델이 아니라 코드가 캘린더·날씨에서 바로 만든다 (빠르고 틀리지 않게).
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

from . import calendar_store as cal
from .clock import WEEKDAYS

KINDS = {"after": "매일 N시 이후 처음 켜져 있을 때", "at": "매일 N시에"}
CONTENTS = {"briefing": "오늘 브리핑 (일정·할 일)", "todos_left": "오늘 남은 할 일", "custom": "직접 쓴 메시지"}
AT_GRACE = timedelta(hours=1)  # 'at'은 정각부터 1시간 안에만 알린다
ALL_DAYS = "1111111"           # 월~일


@dataclass
class Routine:
    id: int | None = None
    name: str = ""
    kind: str = "after"
    time: str = "08:00"
    days: str = ALL_DAYS        # 월화수목금토일 순서로 1/0
    content: str = "briefing"
    message: str = ""           # content == custom 일 때
    weather: bool = True        # 브리핑에 날씨 넣기
    notify: bool = True         # 윈도우 알림 팝업
    speak: bool = False         # 소리로 읽기
    popup: bool = False         # 창 띄우기
    enabled: bool = True
    last_run: str = ""          # 마지막으로 알린 날짜 (YYYY-MM-DD)

    def runs_on(self, d: date) -> bool:
        return len(self.days) == 7 and self.days[d.weekday()] == "1"

    def days_text(self) -> str:
        if self.days == ALL_DAYS:
            return "매일"
        if self.days == "1111100":
            return "평일"
        if self.days == "0000011":
            return "주말"
        picked = "·".join(WEEKDAYS[i] for i, c in enumerate(self.days) if c == "1")
        return f"매주 {picked}" if picked else "요일 없음"

    def when_text(self) -> str:
        h, m = map(int, self.time.split(":"))
        ampm, h12 = ("오전" if h < 12 else "오후"), (h % 12 or 12)
        t = f"{ampm} {h12}시" + (f" {m}분" if m else "")
        return f"{self.days_text()} {t}" + (" 이후 처음 켜져 있을 때" if self.kind == "after" else "")


def is_due(r: Routine, now: datetime) -> bool:
    """지금 알려야 하는지."""
    if not r.enabled or not r.runs_on(now.date()) or r.last_run == now.date().isoformat():
        return False
    h, m = map(int, r.time.split(":"))
    start = datetime.combine(now.date(), dtime(h, m))
    if r.kind == "after":
        return now >= start
    return start <= now < start + AT_GRACE


# ---------------------------------------------------------------- 저장
class RoutineStore:
    """대화 기록과 같은 DB 파일에 저장한다."""

    COLS = ["name", "kind", "time", "days", "content", "message", "weather", "notify", "speak", "popup", "enabled", "last_run"]

    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS routines (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL, kind TEXT NOT NULL, time TEXT NOT NULL, days TEXT NOT NULL,
                content TEXT NOT NULL, message TEXT NOT NULL DEFAULT '',
                weather INTEGER NOT NULL DEFAULT 1, notify INTEGER NOT NULL DEFAULT 1,
                speak INTEGER NOT NULL DEFAULT 0, popup INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1, last_run TEXT NOT NULL DEFAULT ''
            )"""
        )
        self.db.commit()
        if not self.db.execute("SELECT 1 FROM routines LIMIT 1").fetchone():
            # 처음엔 예시 두 개를 꺼진 채로 만들어 둔다 (시각만 고르고 켜면 됨)
            self.save(Routine(name="아침 브리핑", kind="after", time="08:00", content="briefing", enabled=False))
            self.save(Routine(name="남은 할 일 알림", kind="at", time="21:00", content="todos_left", weather=False, enabled=False))

    @staticmethod
    def _row(r: sqlite3.Row) -> Routine:
        d = dict(r)
        for k in ("weather", "notify", "speak", "popup", "enabled"):
            d[k] = bool(d[k])
        return Routine(**d)

    def all(self) -> list[Routine]:
        return [self._row(r) for r in self.db.execute("SELECT * FROM routines ORDER BY time, id")]

    def get(self, rid: int) -> Routine:
        return self._row(self.db.execute("SELECT * FROM routines WHERE id = ?", (rid,)).fetchone())

    def save(self, r: Routine) -> Routine:
        vals = [getattr(r, c) for c in self.COLS]
        vals = [int(v) if isinstance(v, bool) else v for v in vals]
        if r.id is None:
            cur = self.db.execute(
                f"INSERT INTO routines({', '.join(self.COLS)}) VALUES({', '.join('?' * len(self.COLS))})", vals)
            r.id = cur.lastrowid
        else:
            self.db.execute(f"UPDATE routines SET {', '.join(c + '=?' for c in self.COLS)} WHERE id=?", vals + [r.id])
        self.db.commit()
        return r

    def delete(self, rid: int):
        self.db.execute("DELETE FROM routines WHERE id = ?", (rid,))
        self.db.commit()

    def mark_run(self, rid: int, day: date):
        self.db.execute("UPDATE routines SET last_run = ? WHERE id = ?", (day.isoformat(), rid))
        self.db.commit()


# ---------------------------------------------------------------- 알릴 내용
def _greeting(now: datetime, nickname: str) -> str:
    who = f", {nickname}" if nickname else ""
    if 5 <= now.hour < 11:
        return f"좋은 아침이에요{who}! ☀"
    if 18 <= now.hour or now.hour < 5:
        return f"좋은 저녁이에요{who}! 🌙"
    return f"안녕하세요{who}!"


def _date_text(d: date) -> str:
    return f"{d.month}월 {d.day}일 ({WEEKDAYS[d.weekday()]})"


def _todo_lines(todos: list[dict]) -> list[str]:
    return [f"{'☑' if t['done'] else '☐'} {t['title']}" for t in todos]


def compose(r: Routine, store: cal.CalendarStore, now: datetime, nickname: str = "",
            weather_text: str | None = None) -> str:
    """알림 내용 (말풍선에 그대로 들어갈 글)."""
    today = now.date().isoformat()
    if r.content == "custom":
        return r.message.strip() or r.name

    todos = store.todos_between(today, today)
    left = [t for t in todos if not t["done"]]
    overdue = [t for t in store.todos() if t["due_date"] < today]

    if r.content == "todos_left":
        if not todos:
            body = "오늘은 정해 둔 할 일이 없어요."
        elif not left:
            body = f"오늘 할 일 {len(todos)}개를 모두 끝냈어요! 🎉 수고했어요."
        else:
            body = f"오늘 남은 할 일이 {len(left)}개 있어요.\n" + "\n".join(_todo_lines(left))
        if overdue:
            body += f"\n\n지난 날 못 끝낸 할 일도 {len(overdue)}개 있어요.\n" + "\n".join(
                f"☐ {t['title']} ({cal.fmt_date(t['due_date'])})" for t in overdue[:10])
        return f"🔔 {body}"

    # 오늘 브리핑
    parts = [f"{_greeting(now, nickname)} {_date_text(now.date())} 브리핑이에요."]
    if weather_text:
        parts.append("**날씨**\n" + weather_text)
    events = store.events_between(today, today)
    if events:
        parts.append("**오늘 일정**\n" + "\n".join(
            f"- {e['time'] + ' ' if e.get('time') else ''}{e['title']}" + (f" ({e['note']})" if e.get("note") else "")
            for e in events))
    else:
        parts.append("**오늘 일정**\n오늘은 일정이 없어요.")
    if todos:
        parts.append(f"**오늘 할 일** ({len(todos)}개 중 {len(left)}개 남음)\n" + "\n".join(_todo_lines(todos)))
    else:
        parts.append("**오늘 할 일**\n오늘은 정해 둔 할 일이 없어요.")
    if overdue:
        parts.append(f"**지난 날 못 끝낸 할 일** ({len(overdue)}개)\n" + "\n".join(
            f"☐ {t['title']} ({cal.fmt_date(t['due_date'])})" for t in overdue[:10]))
    return "\n\n".join(parts)


def summary_line(text: str, limit: int = 120) -> str:
    """윈도우 알림 팝업에 넣을 짧은 글 (마크다운 기호 빼고 앞부분만)."""
    flat = " ".join(text.replace("**", "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
