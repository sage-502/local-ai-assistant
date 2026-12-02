"""캘린더: 일정(event)과 날짜별 할 일(TODO 체크리스트) 저장, 변경 실행, 시스템 프롬프트용 요약.

할 일은 날짜에 속한다 (todos.due_date = 그 할 일이 들어 있는 날짜).

스레드마다 따로 연결을 열 수 있도록 Storage와 같은 DB 파일을 쓰되 연결은 따로 만든다.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from .clock import WEEKDAYS

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
REPEATS = {"": "반복 안 함", "daily": "매일", "weekly": "매주", "monthly": "매월", "yearly": "매년"}
MAX_OCCURRENCES = 800  # 한 번에 펼칠 반복 일정 수 상한 (아주 긴 기간을 물어도 느려지지 않게)
TIME_RE = re.compile(r"^\d{1,2}:\d{2}$")


class CalendarError(ValueError):
    pass


def _check_date(s: str | None, field: str = "date", required: bool = True) -> str | None:
    if s in (None, ""):
        if required:
            raise CalendarError(f"{field}가 필요해요 (YYYY-MM-DD).")
        return None
    s = str(s).strip()
    if not DATE_RE.match(s):
        raise CalendarError(f"{field} 형식이 잘못됐어요: {s!r} (YYYY-MM-DD 형식으로)")
    try:
        date.fromisoformat(s)
    except ValueError:
        raise CalendarError(f"없는 날짜예요: {s}")
    return s


def _check_time(s: str | None, field: str = "time") -> str | None:
    if s in (None, ""):
        return None
    s = str(s).strip()
    if s in ("00:00", "0:00"):
        return None  # 작은 모델이 '시간 모름'을 00:00으로 넣는 경우가 많아서 시간 없음으로 본다
    if not TIME_RE.match(s):
        raise CalendarError(f"{field} 형식이 잘못됐어요: {s!r} (24시간제 HH:MM 형식으로)")
    h, m = map(int, s.split(":"))
    if not (0 <= h < 24 and 0 <= m < 60):
        raise CalendarError(f"없는 시각이에요: {s}")
    return f"{h:02d}:{m:02d}"


def fmt_date(d: str) -> str:
    x = date.fromisoformat(d)
    return f"{x.month}/{x.day}({WEEKDAYS[x.weekday()]})"


def repeat_label(e: dict) -> str:
    """'매주 화', '매월 25일', '매년 3/5', '매일' (반복이 아니면 빈 문자열)."""
    r = e.get("repeat") or ""
    if not r:
        return ""
    d = date.fromisoformat(e.get("base_date") or e["date"])
    label = {"daily": "매일", "weekly": f"매주 {WEEKDAYS[d.weekday()]}", "monthly": f"매월 {d.day}일",
             "yearly": f"매년 {d.month}/{d.day}"}.get(r, "")
    if e.get("repeat_until"):
        label += f", {fmt_date(e['repeat_until'])}까지"
    return label


def fmt_event(e: dict) -> str:
    t = ""
    if e.get("time"):
        t = " " + e["time"] + (f"~{e['end_time']}" if e.get("end_time") else "")
    note = f" — {e['note']}" if e.get("note") else ""
    rep = f" [{repeat_label(e)}]" if e.get("repeat") else ""
    return f"#{e['id']} {fmt_date(e['date'])}{t} {e['title']}{rep}{note}"


def _add_months(d: date, n: int) -> date | None:
    m = d.month - 1 + n
    y, m = d.year + m // 12, m % 12 + 1
    try:
        return d.replace(year=y, month=m)
    except ValueError:  # 31일이 없는 달 등은 건너뛴다
        return None


def occurrences(e: dict, start: str, end: str) -> list[str]:
    """반복 일정 e가 start~end 안에서 열리는 날짜들 (ISO). 빠진 날(skip_dates)은 뺀다."""
    first = date.fromisoformat(e["date"])
    lo, hi = date.fromisoformat(start), date.fromisoformat(end)
    if e.get("repeat_until"):
        hi = min(hi, date.fromisoformat(e["repeat_until"]))
    skips = set(filter(None, (e.get("skip_dates") or "").split(",")))
    out: list[str] = []
    r = e.get("repeat")
    if hi < first or hi < lo:
        return out
    if r == "daily":
        d = max(first, lo)
        step = timedelta(days=1)
    elif r == "weekly":
        d = first if lo <= first else first + timedelta(days=((lo - first).days + 6) // 7 * 7)
        step = timedelta(days=7)
    else:
        step = None
    if step:
        while d <= hi and len(out) < MAX_OCCURRENCES:
            if d.isoformat() not in skips:
                out.append(d.isoformat())
            d += step
        return out
    months = 1 if r == "monthly" else 12
    n = 0
    if lo > first:  # 앞부분 건너뛰기
        n = max(0, ((lo.year - first.year) * 12 + lo.month - first.month) // months - 1)
    while len(out) < MAX_OCCURRENCES:
        d = _add_months(first, n * months)
        n += 1
        if d is None:
            if n > 2400:
                break
            continue
        if d > hi:
            break
        if d >= lo and d.isoformat() not in skips:
            out.append(d.isoformat())
    return out


def fmt_todo(t: dict) -> str:
    due = f" ({fmt_date(t['due_date'])})" if t.get("due_date") else ""
    mark = "✔ " if t.get("done") else ""
    note = f" — {t['note']}" if t.get("note") else ""
    return f"#{t['id']} {mark}{t['title']}{due}{note}"


class CalendarStore:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                date TEXT NOT NULL,
                time TEXT,
                end_time TEXT,
                note TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS events_date ON events(date);
            CREATE TABLE IF NOT EXISTS todos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                due_date TEXT,
                done INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                done_at REAL
            );
            """
        )
        # 반복 일정 칸 (예전 DB에는 없어서 추가)
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(events)")}
        for col, ddl in (("repeat", "TEXT NOT NULL DEFAULT ''"), ("repeat_until", "TEXT"),
                         ("skip_dates", "TEXT NOT NULL DEFAULT ''")):
            if col not in cols:
                self.db.execute(f"ALTER TABLE events ADD COLUMN {col} {ddl}")
        # 예전에 날짜 없이 만든 할 일은 만든 날짜로 옮긴다
        self.db.execute(
            "UPDATE todos SET due_date = date(created_at, 'unixepoch', 'localtime') WHERE due_date IS NULL"
        )
        self.db.commit()

    def close(self):
        self.db.close()

    # ---- 일정 ----
    def add_event(self, title: str, date: str, time: str | None = None, end_time: str | None = None, note: str = "",
                  repeat: str = "", repeat_until: str | None = None) -> dict:
        title = (title or "").strip()
        if not title:
            raise CalendarError("일정 제목이 필요해요.")
        d, t, et = _check_date(date), _check_time(time), _check_time(end_time, "end_time")
        rep = _check_repeat(repeat)
        until = _check_date(repeat_until, "repeat_until", required=False) if rep else None
        if until and until < d:
            raise CalendarError("반복 끝나는 날이 시작 날짜보다 빨라요.")
        cur = self.db.execute(
            "INSERT INTO events(title, date, time, end_time, note, created_at, repeat, repeat_until) VALUES(?,?,?,?,?,?,?,?)",
            (title, d, t, et, (note or "").strip(), time_now(), rep, until),
        )
        self.db.commit()
        return self.get_event(cur.lastrowid)

    def get_event(self, event_id: int) -> dict:
        row = self.db.execute("SELECT * FROM events WHERE id = ?", (int(event_id),)).fetchone()
        if not row:
            raise CalendarError(f"#{event_id} 일정을 찾을 수 없어요.")
        return dict(row)

    def update_event(self, event_id: int, **fields) -> dict:
        e = self.get_event(event_id)
        if fields.get("title") is not None:
            if not str(fields["title"]).strip():
                raise CalendarError("일정 제목은 비울 수 없어요.")
            e["title"] = str(fields["title"]).strip()
        if fields.get("date") is not None:
            e["date"] = _check_date(fields["date"])
        if "time" in fields and fields["time"] is not None:
            e["time"] = _check_time(fields["time"])  # 빈 문자열이면 시간 지우기
        if "end_time" in fields and fields["end_time"] is not None:
            e["end_time"] = _check_time(fields["end_time"], "end_time")
        if fields.get("note") is not None:
            e["note"] = str(fields["note"]).strip()
        if fields.get("repeat") is not None:
            e["repeat"] = _check_repeat(fields["repeat"])
        if "repeat_until" in fields and fields["repeat_until"] is not None:
            e["repeat_until"] = _check_date(fields["repeat_until"], "repeat_until", required=False)  # ""면 끝 없음
        if not e["repeat"]:
            e["repeat_until"], e["skip_dates"] = None, ""
        if e["repeat_until"] and e["repeat_until"] < e["date"]:
            raise CalendarError("반복 끝나는 날이 시작 날짜보다 빨라요.")
        self.db.execute(
            "UPDATE events SET title=?, date=?, time=?, end_time=?, note=?, repeat=?, repeat_until=?, skip_dates=? WHERE id=?",
            (e["title"], e["date"], e["time"], e["end_time"], e["note"], e["repeat"], e["repeat_until"],
             e["skip_dates"], e["id"]),
        )
        self.db.commit()
        return e

    def skip_occurrence(self, event_id: int, day: str) -> dict:
        """반복 일정에서 그날 하루만 뺀다."""
        e = self.get_event(event_id)
        day = _check_date(day)
        if not e["repeat"]:
            raise CalendarError("반복 일정이 아니에요.")
        if day not in occurrences(e, day, day):
            raise CalendarError(f"{fmt_date(day)}에는 그 일정이 없어요.")
        skips = [x for x in (e["skip_dates"] or "").split(",") if x] + [day]
        e["skip_dates"] = ",".join(sorted(set(skips)))
        self.db.execute("UPDATE events SET skip_dates=? WHERE id=?", (e["skip_dates"], e["id"]))
        self.db.commit()
        return dict(e, date=day, base_date=e["date"])

    def delete_event(self, event_id: int) -> dict:
        e = self.get_event(event_id)
        self.db.execute("DELETE FROM events WHERE id = ?", (e["id"],))
        self.db.commit()
        return e

    def events_between(self, start: str, end: str, keyword: str | None = None) -> list[dict]:
        """기간 안의 일정. 반복 일정은 열리는 날마다 한 줄씩 (date=그날, base_date=처음 날짜)."""
        kw, args_kw = "", []
        if keyword:
            kw = " AND (title LIKE ? OR note LIKE ?)"
            args_kw = [f"%{keyword}%", f"%{keyword}%"]
        out = [dict(r) for r in self.db.execute(
            "SELECT * FROM events WHERE repeat = '' AND date BETWEEN ? AND ?" + kw, [start, end] + args_kw)]
        rows = self.db.execute(
            "SELECT * FROM events WHERE repeat != '' AND date <= ? AND (repeat_until IS NULL OR repeat_until >= ?)" + kw,
            [end, start] + args_kw)
        for r in rows:
            e = dict(r)
            for d in occurrences(e, start, end):
                out.append(dict(e, date=d, base_date=e["date"]))
        out.sort(key=lambda e: (e["date"], e["time"] or "99:99", e["id"]))
        return out

    def recurring(self) -> list[dict]:
        """끝나지 않은 반복 일정 (시작 순)."""
        today = date.today().isoformat()
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM events WHERE repeat != '' AND (repeat_until IS NULL OR repeat_until >= ?) "
            "ORDER BY date, COALESCE(time, '99:99'), id", (today,))]

    def event_dates(self, start: str, end: str) -> set[str]:
        return {e["date"] for e in self.events_between(start, end)}

    # ---- 할 일 ----
    def add_todo(self, title: str, due_date: str | None = None, note: str = "") -> dict:
        """due_date: 그 할 일이 들어갈 날짜. 없으면 오늘."""
        title = (title or "").strip()
        if not title:
            raise CalendarError("할 일 내용이 필요해요.")
        day = _check_date(due_date, "date", required=False) or date.today().isoformat()
        cur = self.db.execute(
            "INSERT INTO todos(title, note, due_date, created_at) VALUES(?,?,?,?)",
            (title, (note or "").strip(), day, time_now()),
        )
        self.db.commit()
        return self.get_todo(cur.lastrowid)

    def get_todo(self, todo_id: int) -> dict:
        row = self.db.execute("SELECT * FROM todos WHERE id = ?", (int(todo_id),)).fetchone()
        if not row:
            raise CalendarError(f"#{todo_id} 할 일을 찾을 수 없어요.")
        return dict(row)

    def update_todo(self, todo_id: int, **fields) -> dict:
        t = self.get_todo(todo_id)
        if fields.get("title") is not None:
            if not str(fields["title"]).strip():
                raise CalendarError("할 일 내용은 비울 수 없어요.")
            t["title"] = str(fields["title"]).strip()
        if fields.get("due_date"):  # 다른 날짜로 옮기기
            t["due_date"] = _check_date(fields["due_date"], "date")
        if fields.get("note") is not None:
            t["note"] = str(fields["note"]).strip()
        if fields.get("done") is not None:
            done = bool(fields["done"])
            if done != bool(t["done"]):
                t["done_at"] = time_now() if done else None
            t["done"] = int(done)
        self.db.execute(
            "UPDATE todos SET title=?, note=?, due_date=?, done=?, done_at=? WHERE id=?",
            (t["title"], t["note"], t["due_date"], t["done"], t["done_at"], t["id"]),
        )
        self.db.commit()
        return t

    def delete_todo(self, todo_id: int) -> dict:
        t = self.get_todo(todo_id)
        self.db.execute("DELETE FROM todos WHERE id = ?", (t["id"],))
        self.db.commit()
        return t

    def todos(self, include_done: bool = False) -> list[dict]:
        sql = "SELECT * FROM todos"
        if not include_done:
            sql += " WHERE done = 0"
        sql += " ORDER BY due_date, id"
        return [dict(r) for r in self.db.execute(sql)]

    def todos_between(self, start: str, end: str) -> list[dict]:
        """기간 안의 할 일 (완료한 것 포함), 날짜순·만든 순."""
        rows = self.db.execute(
            "SELECT * FROM todos WHERE due_date BETWEEN ? AND ? ORDER BY due_date, id", (start, end)
        )
        return [dict(r) for r in rows]

    # ---- 시스템 프롬프트용 요약 ----
    def snapshot(self, today: date | None = None, limit: int = 40) -> str:
        today = today or date.today()
        past = [e for e in self.events_between((today - timedelta(days=30)).isoformat(),
                                               (today - timedelta(days=1)).isoformat()) if not e.get("repeat")][-15:]
        events = [e for e in self.events_between(today.isoformat(), (today + timedelta(days=366)).isoformat())
                  if not e.get("repeat")][:limit]
        week = [e for e in self.events_between(today.isoformat(), (today + timedelta(days=6)).isoformat())
                if e.get("repeat")]
        series = self.recurring()
        todos = self.todos()[:limit]
        lines = ["[캘린더 — 사용자의 실제 일정 (#번호는 수정·삭제할 때 쓰는 번호)]"]
        lines.append("지난 30일 일정:")
        lines += [f"- {fmt_event(e)}" for e in past] or ["- (없음)"]
        more = " — 더 있을 수 있음" if len(events) >= limit else ""
        lines.append(f"오늘부터 앞으로의 일정 (가까운 순 최대 {limit}개{more}):")
        lines += [f"- {fmt_event(e)}" for e in events] or ["- (없음)"]
        if series:
            lines.append("반복 일정 (#번호는 반복 전체, 날짜는 처음 날짜):")
            lines += [f"- {fmt_event(e)}" for e in series[:limit]]
            lines.append("앞으로 7일 안에 열리는 반복 일정:")
            lines += [f"- {fmt_event(e)}" for e in week[:limit]] or ["- (없음)"]
        lines.append("남은(안 끝낸) 할 일 — 괄호는 그 할 일의 날짜:")
        lines += [f"- {fmt_todo(t)}" for t in todos] or ["- (없음)"]
        return "\n".join(lines)


def _check_repeat(r: str | None) -> str:
    r = (r or "").strip()
    if r not in REPEATS:
        raise CalendarError(f"반복 방식이 잘못됐어요: {r!r}")
    return r


def time_now() -> float:
    return time.time()


# ---------------------------------------------------------------- 변경 실행
def _clean_args(args: dict) -> dict:
    return {k: v for k, v in (args or {}).items() if v is not None}


def run_tool(store: CalendarStore, name: str, args: dict) -> tuple[dict, str | None]:
    """도구를 실행하고 (모델에게 돌려줄 결과, 화면에 보여줄 변경 요약 또는 None)을 돌려준다."""
    a = _clean_args(args)
    try:
        if name == "add_event":
            e = store.add_event(a.get("title", ""), a.get("date", ""), a.get("time"), a.get("end_time"), a.get("note", ""),
                                a.get("repeat", ""), a.get("repeat_until"))
            return {"ok": True, "event": fmt_event(e)}, f"📅 일정 추가: {fmt_event(e)}"
        if name == "update_event":
            e = store.update_event(a.pop("id"), **a)
            return {"ok": True, "event": fmt_event(e)}, f"📅 일정 수정: {fmt_event(e)}"
        if name == "delete_event":
            e = store.delete_event(a["id"])
            return {"ok": True, "deleted": fmt_event(e)}, f"📅 일정 삭제: {fmt_event(e)}"
        if name == "skip_occurrence":
            e = store.skip_occurrence(a["id"], a["date"])
            return ({"ok": True, "skipped": fmt_event(e)},
                    f"📅 반복 일정에서 하루 빼기: {fmt_date(e['date'])} {e['title']} (다른 날은 그대로)")
        if name == "find_events":
            s = _check_date(a.get("start_date"), "start_date")
            e = _check_date(a.get("end_date"), "end_date")
            found = store.events_between(s, e, a.get("keyword"))
            return {"ok": True, "events": [fmt_event(x) for x in found[:50]] or "일정 없음"}, None
        if name == "add_todo":
            t = store.add_todo(a.get("title", ""), a.get("due_date"), a.get("note", ""))
            return {"ok": True, "todo": fmt_todo(t)}, f"✅ 할 일 추가: {fmt_todo(t)}"
        if name == "update_todo":
            t = store.update_todo(a.pop("id"), **a)
            verb = "완료" if a.get("done") is True else ("되돌림" if a.get("done") is False else "수정")
            return {"ok": True, "todo": fmt_todo(t)}, f"✅ 할 일 {verb}: {fmt_todo(t)}"
        if name == "delete_todo":
            t = store.delete_todo(a["id"])
            return {"ok": True, "deleted": fmt_todo(t)}, f"✅ 할 일 삭제: {fmt_todo(t)}"
        if name == "list_todos":
            ts = store.todos(bool(a.get("include_done")))
            return {"ok": True, "todos": [fmt_todo(t) for t in ts] or "할 일 없음"}, None
        return {"ok": False, "error": f"모르는 도구: {name}"}, None
    except (CalendarError, KeyError, TypeError, ValueError) as e:
        return {"ok": False, "error": str(e)}, None


def result_json(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False)
