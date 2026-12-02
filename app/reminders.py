"""한 번만 울리는 알림("30분 뒤에 빨래 꺼내라고 알려줘")과 일정 시작 전 알림.

알림 말은 모델이 아니라 코드가 알아듣는다 (빠르고, 시각을 지어내지 않게).
- 상대 시각: "30분 뒤에", "1시간 반 후에", "두 시간 있다가"
- 정한 시각: "3시에", "오후 3시 반에", "내일 아침 9시에", "금요일 14:30에"
여기에 "알려줘 / 알림 / 깨워줘 / 리마인드" 같은 부탁 말이 함께 있어야 알림으로 본다.
"""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

from . import calendar_store as cal
from .clock import WEEKDAYS

# ---------------------------------------------------------------- 알아듣기
_NUM = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7, "여덟": 8, "아홉": 9, "열": 10,
        "열한": 11, "열두": 12, "삼십": 30, "십": 10, "이십": 20, "사십": 40, "오십": 50}
_N = r"(\d+|열한|열두|다섯|여섯|일곱|여덟|아홉|삼십|이십|사십|오십|십|한|두|세|네|열)"

ASK_RE = re.compile(r"알려\s?줘|알려\s?주세요|알려\s?줄래|알려\s?줄\s?수|알림\s?(?:줘|해|설정|맞춰|좀|부탁|등록)|"
                    r"리마인드|리마인더|깨워\s?줘|깨워\s?주세요|말해\s?줘|상기시켜|잊지\s?않게|까먹지\s?않게")
QUERY_RE = re.compile(r"뭐|무슨|있는지|있어\??$|있나|있니|언제|몇\s?시|\?")

REL_RE = re.compile(
    rf"(?:{_N}\s*시간\s*(반)?\s*)?(?:{_N}\s*분\s*)?(?:{_N}\s*초\s*)?(뒤|후|있다가|지나서|이따가)(?:에)?"
)
DAY_RE = r"(오늘|내일|모레|글피|(?:다음\s?주\s?|이번\s?주\s?)?[월화수목금토일]요일|\d{1,2}\s*월\s*\d{1,2}\s*일|\d{1,2}\s*일)?"
PART_RE = r"(오전|오후|아침|점심|낮|저녁|밤|새벽)?"
ABS_RE = re.compile(
    DAY_RE + r"\s*" + PART_RE + r"\s*"
    r"(?:(\d{1,2}):(\d{2})|" + _N + r"\s*시\s*(?:(반)|(\d{1,2})\s*분)?)"
    r"\s*(?:정각\s*)?(?:에|쯤에?|되면|정각)"
)
LIST_RE = re.compile(r"(알림|리마인더|리마인드)\s*(목록|뭐|뭐\s?있|있어|있나|보여|알려|확인|남은|예약된)|예약된\s*알림|남은\s*알림")
CANCEL_RE = re.compile(r"(알림|리마인더|리마인드)\S*\s*(취소|지워|삭제|없애|빼|꺼)")


def _num(s: str | None) -> int:
    if not s:
        return 0
    return int(s) if s.isdigit() else _NUM.get(s, 0)


def _hour_24(h: int, part: str | None, day_given: bool, now: datetime) -> list[int]:
    """'3시'가 몇 시인지 후보를 가까운 순으로. 오전/오후를 안 말하면 생활 시간에 맞춰 짐작한다."""
    if part in ("오전", "아침", "새벽"):
        return [h % 12]
    if part in ("오후", "저녁", "점심", "낮"):
        return [h if h == 12 else (h % 12) + 12]
    if part == "밤":
        return [0 if h == 12 else (h if h >= 18 or h < 5 else (h % 12) + 12)]
    if h >= 13 or h == 0:
        return [h]
    if 1 <= h <= 6:  # '3시'는 보통 오후 3시
        return [h + 12]
    if h == 12:
        return [12]
    return [h, h + 12] if not day_given else [h]


def _day(token: str | None, now: datetime) -> date | None:
    if not token:
        return None
    token = token.replace(" ", "")
    today = now.date()
    rel = {"오늘": 0, "내일": 1, "모레": 2, "글피": 3}
    if token in rel:
        return today + timedelta(days=rel[token])
    m = re.match(r"(다음주|이번주)?([월화수목금토일])요일", token)
    if m:
        idx = "월화수목금토일".index(m.group(2))
        if m.group(1) == "다음주":
            return today - timedelta(days=today.weekday()) + timedelta(days=7 + idx)
        if m.group(1) == "이번주":
            return today - timedelta(days=today.weekday()) + timedelta(days=idx)
        return today + timedelta(days=(idx - today.weekday()) % 7)
    m = re.match(r"(\d{1,2})월(\d{1,2})일", token)
    try:
        if m:
            d = date(today.year, int(m.group(1)), int(m.group(2)))
            return d if d >= today else date(today.year + 1, d.month, d.day)
        m = re.match(r"(\d{1,2})일", token)
        if m:
            d = today.replace(day=int(m.group(1)))
            if d < today:
                nxt = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
                d = nxt.replace(day=int(m.group(1)))
            return d
    except ValueError:
        return None
    return None


_ENDINGS = [
    (re.compile(r"(?<=\S)이라고$"), ""),        # 약 먹을 시간이라고 → 약 먹을 시간
    (re.compile(r"으?라고$"), "기"),             # 꺼내라고 → 꺼내기, 전화하라고 → 전화하기, 먹으라고 → 먹기
    (re.compile(r"다고$"), "다"),                # 회의 있다고 → 회의 있다
    (re.compile(r"\s?(?:하는|할)\s?(?:거|것)$"), "하기"),
    (re.compile(r"(?:하)?(?:게|도록)$"), ""),
]


def _clean_text(rest: str) -> str:
    t = ASK_RE.sub(" ", rest)
    t = re.sub(r"(?:^|\s)(?:좀|꼭|제발|나한테|저한테|내게|나에게)(?=\s)", " ", " " + t + " ")
    t = re.sub(r"[.!~?]+", " ", t)
    t = " ".join(t.split())
    t = re.sub(r"^(?:에|쯤|되면)\s+", "", t)
    for rx, repl in _ENDINGS:
        if rx.search(t):
            t = rx.sub(repl, t)
            break
    return t.strip(" ,")


@dataclass
class Parsed:
    due: datetime
    text: str


def parse(message: str, now: datetime | None = None, recurring: bool = False) -> Parsed | None:
    """알림 부탁이면 (울릴 때, 알릴 말), 아니면 None. recurring: 매일처럼 반복이면 지금 시각과 상관없이 시각을 정한다."""
    now = (now or datetime.now()).replace(microsecond=0)
    msg = message.strip()
    if not ASK_RE.search(msg):
        return None
    m = REL_RE.search(msg)
    if m and any(m.group(i) for i in (1, 3, 4)):
        h, half, mi, sec = _num(m.group(1)), m.group(2), _num(m.group(3)), _num(m.group(4))
        delta = timedelta(hours=h, minutes=mi + (30 if half else 0), seconds=sec)
        if delta.total_seconds() <= 0:
            return None
        rest = (msg[: m.start()] + " " + msg[m.end():])
        return Parsed(now + delta, _clean_text(rest) or _default_text(msg))
    m = ABS_RE.search(msg)
    if not m:
        return None
    day_tok, part = m.group(1), m.group(2)
    fixed = bool(day_tok) or recurring
    if m.group(3):
        hours, minute = [int(m.group(3))], int(m.group(4))
        if not part and hours[0] <= 12:
            hours = _hour_24(hours[0], None, fixed, now)
        elif part:
            hours = _hour_24(hours[0], part, fixed, now)
    else:
        h = _num(m.group(5))
        minute = 30 if m.group(6) else int(m.group(7) or 0)
        hours = _hour_24(h, part, fixed, now)
    if not (0 <= minute < 60) or any(not 0 <= h < 24 for h in hours):
        return None
    rest = msg[: m.start()] + " " + msg[m.end():]
    if QUERY_RE.search(_clean_text(rest)) and "라고" not in rest and "다고" not in rest:
        return None  # "3시에 뭐 있는지 알려줘" 같은 질문은 알림이 아니다
    day = _day(day_tok, now)
    if day:
        due = datetime.combine(day, dtime(hours[0], minute))
        if due <= now:
            return None
    else:
        due = None
        for h in hours:  # 오늘 아직 안 지난 첫 후보, 다 지났으면 내일
            cand = datetime.combine(now.date(), dtime(h, minute))
            if cand > now:
                due = cand
                break
        if due is None:
            due = datetime.combine(now.date() + timedelta(days=1), dtime(hours[0], minute))
    return Parsed(due, _clean_text(rest) or _default_text(msg))


def _default_text(msg: str) -> str:
    return "일어날 시간이에요" if "깨워" in msg else "알림"


def when_text(due: datetime, now: datetime | None = None) -> str:
    now = now or datetime.now()
    days = (due.date() - now.date()).days
    day = {0: "오늘", 1: "내일", 2: "모레"}.get(days, f"{due.month}월 {due.day}일 ({WEEKDAYS[due.weekday()]})")
    ampm, h12 = ("오전" if due.hour < 12 else "오후"), (due.hour % 12 or 12)
    return f"{day} {ampm} {h12}:{due.minute:02d}"


# ---------------------------------------------------------------- 저장
class ReminderStore:
    """대화 기록과 같은 DB 파일. 일정 알림을 이미 보냈는지도 여기에 적는다."""

    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                due_at REAL NOT NULL,
                created_at REAL NOT NULL,
                done INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS event_alerts (
                key TEXT PRIMARY KEY,
                at REAL NOT NULL
            );
            """
        )
        self.db.commit()

    def close(self):
        self.db.close()

    def add(self, text: str, due: datetime) -> dict:
        cur = self.db.execute("INSERT INTO reminders(text, due_at, created_at) VALUES(?,?,?)",
                              (text.strip() or "알림", due.timestamp(), time.time()))
        self.db.commit()
        return self.get(cur.lastrowid)

    def get(self, rid: int) -> dict:
        row = self.db.execute("SELECT * FROM reminders WHERE id = ?", (rid,)).fetchone()
        return dict(row) if row else {}

    def pending(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM reminders WHERE done = 0 ORDER BY due_at, id")]

    def due(self, now: datetime | None = None) -> list[dict]:
        ts = (now or datetime.now()).timestamp()
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM reminders WHERE done = 0 AND due_at <= ? ORDER BY due_at, id", (ts,))]

    def mark_done(self, rid: int):
        self.db.execute("UPDATE reminders SET done = 1 WHERE id = ?", (rid,))
        self.db.commit()

    def delete(self, rid: int):
        self.db.execute("DELETE FROM reminders WHERE id = ?", (rid,))
        self.db.commit()

    # ---- 일정 시작 전 알림: 같은 일정(같은 날·시각)은 한 번만 ----
    def alerted(self, key: str) -> bool:
        return bool(self.db.execute("SELECT 1 FROM event_alerts WHERE key = ?", (key,)).fetchone())

    def mark_alerted(self, key: str):
        self.db.execute("INSERT OR IGNORE INTO event_alerts(key, at) VALUES(?, ?)", (key, time.time()))
        # 오래된 기록은 정리 (2일 지난 것)
        self.db.execute("DELETE FROM event_alerts WHERE at < ?", (time.time() - 2 * 86400,))
        self.db.commit()


def due_event_alerts(cal_store: cal.CalendarStore, rem_store: ReminderStore, minutes: int,
                     now: datetime | None = None) -> list[tuple[str, dict, datetime]]:
    """지금 알려야 할 일정들: 시작 N분 전부터 시작 전까지, 아직 안 알린 것. (key, 일정, 시작 시각)"""
    if minutes <= 0:
        return []
    now = now or datetime.now()
    today = now.date()
    out = []
    for e in cal_store.events_between(today.isoformat(), (today + timedelta(days=1)).isoformat()):
        if not e.get("time"):
            continue
        h, m = map(int, e["time"].split(":"))
        start = datetime.combine(date.fromisoformat(e["date"]), dtime(h, m))
        if start - timedelta(minutes=minutes) <= now < start:
            key = f"{e['id']}|{e['date']}|{e['time']}"
            if not rem_store.alerted(key):
                out.append((key, e, start))
    return out


def event_alert_text(e: dict, start: datetime, now: datetime | None = None) -> str:
    now = now or datetime.now()
    left = max(1, round((start - now).total_seconds() / 60))
    t = e["time"] + (f"~{e['end_time']}" if e.get("end_time") else "")
    note = f"\n{e['note']}" if e.get("note") else ""
    return f"📅 **{left}분 뒤** 일정이 있어요.\n{t} {e['title']}{note}"


def _repeat_days(msg: str) -> str:
    """반복해서 알려달라는 말이면 요일 표시(월~일 1/0), 아니면 빈 문자열."""
    if re.search(r"매일|날마다", msg):
        return "1111111"
    if re.search(r"평일", msg):
        return "1111100"
    if re.search(r"주말", msg):
        return "0000011"
    m = re.findall(r"매주\s*([월화수목금토일])요일", msg)
    if m:
        return "".join("1" if d in m else "0" for d in "월화수목금토일")
    return ""


# ---------------------------------------------------------------- 대화에서 처리 (ChatWorker가 부른다)
def handle(message: str, db_path: Path, now: datetime | None = None) -> str | None:
    """알림 예약·목록·취소 말이면 처리하고 답을 돌려준다. 아니면 None."""
    now = now or datetime.now()
    msg = message.strip()
    if LIST_RE.search(msg) and not CANCEL_RE.search(msg):
        store = ReminderStore(db_path)
        try:
            items = store.pending()
        finally:
            store.close()
        if not items:
            return "예약된 알림이 없어요."
        lines = [f"- {when_text(datetime.fromtimestamp(r['due_at']), now)} · {r['text']}" for r in items]
        return f"예약된 알림 {len(items)}개예요:\n" + "\n".join(lines)
    if CANCEL_RE.search(msg):
        store = ReminderStore(db_path)
        try:
            items = store.pending()
            if not items:
                return "취소할 알림이 없어요."
            if re.search(r"전부|모두|다\s|싹|전체", msg + " "):
                hits = items
            else:
                words = [w for w in re.findall(r"[가-힣A-Za-z0-9]{2,}", msg)
                         if not re.match(r"알림|리마인|취소|지워|삭제|없애|해줘|줘|빼줘", w)]
                hits = [r for r in items if any(w in r["text"] or r["text"] in w for w in words)]
                if not hits and len(items) == 1:
                    hits = items
            if not hits:
                lines = [f"- {when_text(datetime.fromtimestamp(r['due_at']), now)} · {r['text']}" for r in items]
                return "어떤 알림을 취소할지 모르겠어요. 알림 이름을 넣어서 다시 말해 주세요.\n" + "\n".join(lines)
            if len(hits) > 1 and hits is not items:
                lines = [f"- {when_text(datetime.fromtimestamp(r['due_at']), now)} · {r['text']}" for r in hits]
                return "해당하는 알림이 여러 개예요. 하나만 골라서 다시 말해 주세요.\n" + "\n".join(lines)
            for r in hits:
                store.delete(r["id"])
        finally:
            store.close()
        lines = [f"> ⏰ 알림 취소: {when_text(datetime.fromtimestamp(r['due_at']), now)} · {r['text']}  " for r in hits]
        return f"알림 {len(hits)}개를 취소했어요.\n\n" + "\n".join(lines)
    days = _repeat_days(msg)
    p = parse(msg, now, recurring=bool(days))
    if not p:
        return None
    if days:  # "매일 9시에 약 먹으라고 알려줘" → 반복 작업으로 등록
        from . import routines
        text = re.sub(r"매일|날마다|평일(?:마다)?|주말(?:마다)?|매주\s*", "", p.text).strip() or "알림"
        r = routines.Routine(name=text[:20], kind="at", time=p.due.strftime("%H:%M"), days=days,
                             content="custom", message=f"⏰ {text}", weather=False)
        if p.due.strftime("%H:%M") <= now.strftime("%H:%M"):
            r.last_run = now.date().isoformat()  # 오늘 시각이 이미 지났으면 내일부터 (등록하자마자 울리지 않게)
        rs = routines.RoutineStore(db_path)
        try:
            rs.save(r)
        finally:
            rs.db.close()
        return (f"네, **{r.when_text()}**마다 알려드릴게요. 바꾸거나 끄려면 '알림·반복 작업'에서 할 수 있어요.\n\n"
                f"> ⏰ 반복 알림 등록: {r.when_text()} · {text}  ")
    store = ReminderStore(db_path)
    try:
        store.add(p.text, p.due)
    finally:
        store.close()
    return (f"네, **{when_text(p.due, now)}**에 알려드릴게요.\n\n"
            f"> ⏰ 알림 예약: {when_text(p.due, now)} · {p.text}  ")
