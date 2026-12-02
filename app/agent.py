"""캘린더 비서: (1) 캘린더 관련 메시지면 할 일을 판단 → (2) 코드가 걸러서 실행 → (3) 코드가 답을 만든다.

작은 모델(4B)은 대화하면서 도구를 부르게 하면 "추가했어요"라고 말만 하거나, 방금 처리한 결과를
"이미 있었다"고 거꾸로 전하는 일이 잦았다. 그래서
- 판단은 대화 기록 없이 짧은 전용 호출(JSON 출력)로 하고, 결과는 코드에서 한 번 더 거른다.
- 캘린더를 바꾸거나 보여주는 메시지의 답은 모델이 아니라 코드가 정확하게 만든다.
- 캘린더와 관계없어 보이는 메시지는 판단을 건너뛴다 (메시지마다 느려지지 않게).
"""
from __future__ import annotations

import json
from datetime import date
import re

from . import calendar_store as cal
from . import clock
from .ollama_client import OllamaClient

OPS = ["add_event", "update_event", "delete_event", "show_events",
       "add_todo", "update_todo", "delete_todo", "show_todos"]

# 칸 수를 줄여야 출력이 짧고(빠르고) 형식도 덜 망가진다. 모든 칸을 항상 쓰게 한다.
FIELDS = ["op", "id", "title", "date", "end_date", "time", "done"]
_STR = {"type": "string", "maxLength": 60}
PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "actions": {
            "type": "array",
            "maxItems": 8,
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": OPS},
                    "id": {"type": "integer"},
                    "title": _STR,
                    "date": _STR,
                    "end_date": _STR,
                    "time": _STR,
                    "done": {"type": "string", "enum": ["", "true"]},
                },
                "required": FIELDS,
            },
        }
    },
    "required": ["actions"],
}

PLAN_PROMPT = """너는 사용자의 캘린더를 관리하는 프로그램의 판단 단계다.
사용자의 마지막 메시지를 보고, 캘린더에 해야 할 작업을 JSON으로 출력한다.

작업 (각 작업은 op, id, title, date, end_date, time, done 칸을 모두 쓰고, 안 쓰는 칸은 "" 또는 id 0):
- add_event: 날짜가 정해진 약속·시험·행사 추가. title, date 필요. 시각을 말했으면 time.
- update_event: 일정 수정. id와 바뀌는 칸만 (title / date / time).
- delete_event: 일정 삭제. id.
- add_todo: 날짜별 체크리스트에 할 일 추가. title. 날짜를 말했으면 date (안 말했으면 "" → 오늘로 들어감).
- update_todo: 할 일을 끝냈으면 id와 done "true". 내용 수정이나 다른 날로 옮기기면 id와 바뀌는 칸만.
- delete_todo: 할 일 삭제. id.
- show_events: 일정을 알려달라는 질문. date=시작일, end_date=끝날 (하루면 둘이 같음). 특정 일정을 찾으면 title=검색어 (예: 치과 언제야? → title "치과", 날짜 칸은 "").
- show_todos: 할 일을 알려달라는 질문. 특정 날이면 date, end_date (예: 내일 할 일 → 둘 다 내일).

규칙:
- 날짜는 [날짜표]를 보고 YYYY-MM-DD, 시각은 24시간제 HH:MM. (오후 3시 → 15:00, 저녁 7시 → 19:00)
- 사용자가 말하지 않은 날짜·시각은 넣지 않는다.
- 수정·삭제·완료는 [캘린더]의 #번호를 id로 쓴다. 해당 항목이 없거나 애매하면 작업을 만들지 않는다.
- '이번 주'는 이번 주 월~일, '다음 주'는 다음 주 월~일이다. [날짜표]를 보라.
- '매주', '매달', '매일', '매년' 같은 반복 일정도 add_event 하나로 만든다 (반복은 프로그램이 처리). date는 처음 열리는 날.
- 캘린더와 관계없는 메시지(인사, 일반 질문, 잡담)는 작업이 없다.

예시 (오늘이 2026-03-02(월), 캘린더에 "#903 3/6(금) 14:00 치과", 할 일 "#905 보고서 쓰기"가 있을 때. 실제 번호는 [캘린더]에서 찾아라):
- "목요일 저녁 7시에 민지랑 저녁 약속" → add_event, title "민지와 저녁 약속", date "2026-03-05", time "19:00"
- "매주 수요일 오후 2시에 영어 수업" → add_event, title "영어 수업", date "2026-03-04", time "14:00"
- "치과 4시로 미뤄줘" → update_event, id 903, time "16:00"
- "보고서 다 썼어" → update_todo, id 905, done "true"
- (할 일 "#908 우유 사기"가 있을 때) "우유 샀어" → update_todo, id 908, done "true"
- "할 일에 우유 사기랑 택배 보내기 넣어줘" → add_todo "우유 사기", add_todo "택배 보내기" (date "")
- "금요일 할 일에 장보기 추가" → add_todo, title "장보기", date "2026-03-06"
- "이번 주 일정 뭐 있어?" → show_events, date "2026-03-02", end_date "2026-03-08"
- "할 일 뭐 남았어?" → show_todos
- "내일 일정이랑 할 일 알려줘" → show_events (date "2026-03-03", end_date "2026-03-03"), show_todos (date "2026-03-03", end_date "2026-03-03")
- "오늘 저녁 뭐 먹지?" / "고마워" → 작업 없음 {{"actions":[]}}

{time_context}

{snapshot}

[최근 대화]
{recent}

[사용자의 마지막 메시지]
\"\"\"{message}\"\"\"

JSON으로만 답하라."""

ACTION_LINE_RE = re.compile(r"^> (📅|✅|⚠|🌐|⏰).*$", re.M)
# 메시지에 날짜·시각을 말한 흔적이 없으면 모델이 넣은 날짜·시각은 지어낸 것으로 본다
DATE_HINT_RE = re.compile(
    r"\d+\s*(?:월|일)|\d+\s*[/.-]\s*\d+|요일|매일|매주|매달|매월|매년|오늘|내일|모레|글피|이번\s?주|다음\s?주|다다음\s?주|주말|까지|마감|월말|연말|올해|내년|이번\s?달|다음\s?달"
)
TIME_HINT_RE = re.compile(r"\d\s*시|\d{1,2}:\d{2}|정오|자정|아침|점심|저녁|밤|새벽|오전|오후|반에|[한두세네]\s?시")
# 캘린더 이야기일 수 있는 메시지 (넓게 잡는다). 여기 안 걸리면 판단 단계를 건너뛴다.
CAL_HINT_RE = re.compile(
    r"일정|약속|예약|시험|회의|미팅|면접|행사|생일|기념일|마감|데드라인|할\s?일|투두|todo|캘린더|달력|스케[줄쥴]"
    r"|추가|등록|기록|적어|잡아|넣어|빼|지워|삭제|취소|미뤄|당겨|바꿔|옮겨|변경|수정|완료|체크|끝냈|끝났|다\s?했|다\s?썼|다\s?봤|다\s?샀"
    r"|요일|오늘|내일|모레|이번\s?주|다음\s?주|주말|\d+\s*일|\d+\s*시|몇\s?시|언제|까지"
    r"|(?:했|샀|썼|봤|냈|갔|마쳤|끝냈|보냈|붙였|찾았)(?:어|다|음|지롱)",
    re.I,
)


DONE_RE = re.compile(r"(?:했|샀|썼|봤|냈|갔|왔|마쳤|끝냈|보냈|붙였|찾았|끝났)(?:어|다|음|지롱)|다\s?했|완료")
_TODO_STOP = {"하기", "쓰기", "사기", "보내기", "가기", "들르기", "준비", "정리", "확인", "완료"}


def _guess_done_todo(store: cal.CalendarStore, message: str) -> dict | None:
    """'우유 샀어'처럼 끝냈다는 말인데 판단이 놓쳤을 때, 정확히 한 할 일과 이름이 맞으면 완료로 본다."""
    if "?" in message or not DONE_RE.search(message):
        return None
    hits = []
    for t in store.todos():
        words = [w for w in re.findall(r"[가-힣A-Za-z0-9]{2,}", t["title"]) if w not in _TODO_STOP]
        if words and any(w in message for w in words):
            hits.append(t)
    if len(hits) == 1:
        return {"op": "update_todo", "id": hits[0]["id"], "done": True}
    return None


QUESTION_RE = re.compile(r"언제|뭐|무슨|있어|있나|있니|있었|알려|보여|몇\s?시|\?")
# 대화 모델이 캘린더를 바꿨다고 주장하는 말 (실제 변경이 없으면 경고를 붙인다)
CLAIM_RE = re.compile(
    r"(추가|등록|기록|저장|수정|변경|바꾸|바꿨|옮겼|삭제|지웠|제거|완료|체크|표시)"
    r"[^.\n]{0,8}?(했|됐|되었|하였|드렸|해\s?놨|해\s?두었|해\s?뒀|었어|었습니다)"
)
CAL_WORD_RE = re.compile(r"일정|할\s?일|캘린더|달력|예약|완료")
NOT_CHANGED_NOTE = "⚠ 캘린더는 바뀌지 않았어요. 바꾸려면 \"우유 사기 완료 처리해줘\"처럼 말해 주세요."


READ_NOUN_RE = re.compile(r"일정|스케[줄쥴]|약속|할\s?일|투두|todo|캘린더|달력", re.I)
READ_ASK_RE = re.compile(r"알려|뭐|무슨|있어|있나|있니|있을까|보여|확인|어때|목록|남았|남은|\?")
CHANGE_RE = re.compile(
    r"추가|등록|기록|적어|넣어|잡아|지워|삭제|취소|미뤄|당겨|바꿔|옮겨|변경|수정|완료|체크|빼"
    r"|(?:했|샀|썼|봤|냈|갔|왔|마쳤|끝냈|보냈)(?:어|다|음)"
)


def quick_read(message: str) -> list[dict] | None:
    """'이번 주 일정 알려줘', '할 일 뭐 있어?' 같은 단순 조회는 모델 없이 바로 작업을 만든다.
    확실하지 않으면 None (→ 모델 판단으로)."""
    if CHANGE_RE.search(message) or not READ_NOUN_RE.search(message) or not READ_ASK_RE.search(message):
        return None
    rng = clock.phrase_range(message)
    acts = []
    if re.search(r"일정|스케[줄쥴]|약속|캘린더|달력", message):
        if rng:
            start, end = rng
        else:  # 기간을 안 말하면 오늘부터 일주일
            today = clock.datetime.now().date()
            start, end = today.isoformat(), (today + clock.timedelta(days=6)).isoformat()
        acts.append({"op": "show_events", "start_date": start, "end_date": end})
    if re.search(r"할\s?일|투두|todo", message, re.I):
        acts.append({"op": "show_todos", **({"start_date": rng[0], "end_date": rng[1]} if rng else {})})
    return acts or None


REPEAT_RE = re.compile(r"매일|날마다|매주|주마다|매달|매월|달마다|매년|해마다")
ONE_DAY_RE = re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일")
ALL_RE = re.compile(r"전부|모두|전체|싹|통째|반복|매주|매달|매월|매일|매년|앞으로")


def detect_repeat(message: str) -> str:
    m = REPEAT_RE.search(message)
    if not m:
        return ""
    w = m.group(0)
    if w in ("매일", "날마다"):
        return "daily"
    if w in ("매주", "주마다"):
        return "weekly"
    if w in ("매년", "해마다"):
        return "yearly"
    return "monthly"


def _one_day(message: str) -> str | None:
    """메시지가 가리키는 하루 ('오늘', '다음 주 화요일', '12월 8일'). 없거나 기간이면 None."""
    rng = clock.phrase_range(message)
    if rng and rng[0] == rng[1]:
        return rng[0]
    m = ONE_DAY_RE.search(message)
    if m:
        today = clock.datetime.now().date()
        try:
            d = today.replace(month=int(m.group(1)), day=int(m.group(2)))
        except ValueError:
            return None
        return d.isoformat()
    return None


def _repeat_start(message: str, repeat: str, model_date: str) -> str:
    """반복 일정의 처음 날짜. 요일·날짜를 말했으면 코드가 계산한다 (모델이 자주 틀려서)."""
    today = clock.datetime.now().date()
    if repeat == "weekly":
        rng = clock.phrase_range(message)
        if rng and rng[0] == rng[1]:
            return rng[0]
    if repeat == "monthly":
        m = re.search(r"(?<![월\d])(\d{1,2})\s*일", message)
        if m and 1 <= int(m.group(1)) <= 31:
            day = int(m.group(1))
            for k in range(0, 3):  # 이번 달에 그날이 없으면 다음 달
                mm = today.month - 1 + k
                try:
                    return today.replace(year=today.year + mm // 12, month=mm % 12 + 1, day=day).isoformat()
                except ValueError:
                    continue
    return model_date or today.isoformat()


def might_be_calendar(message: str) -> bool:
    return bool(CAL_HINT_RE.search(message))


def false_claim(answer: str) -> bool:
    """대화 모델이 실제로는 하지 않은 캘린더 변경을 했다고 말했는지."""
    return bool(CLAIM_RE.search(answer) and CAL_WORD_RE.search(answer))


def strip_action_lines(text: str) -> str:
    """대화 기록에서 화면용 변경 기록 줄을 뺀다 (모델이 흉내 내지 않도록)."""
    return ACTION_LINE_RE.sub("", text).rstrip()


def _normalize(raw: dict, message: str) -> dict | None:
    """판단 결과를 작업별로 필요한 칸만 남겨 도구 인자로 바꾼다."""
    op = raw.get("op")
    get = lambda k: (raw.get(k) or "").strip() if isinstance(raw.get(k), str) else raw.get(k)
    title, date, time_ = get("title"), get("date"), get("time")
    if date and not DATE_HINT_RE.search(message):
        date = ""
    if time_ and not TIME_HINT_RE.search(message):
        time_ = ""
    item_id = raw.get("id") or 0
    if op in ("add_event", "add_todo") and not date:
        rng = clock.phrase_range(message)  # 모델이 '금요일' 같은 날짜를 못 채웠으면 코드가 계산
        if rng and rng[0] == rng[1]:
            date = rng[0]
    if op == "add_event":
        repeat = detect_repeat(message)
        if repeat:
            date = _repeat_start(message, repeat, date)
            title = REPEAT_RE.sub("", title).strip() or title
        return {"op": op, "title": title, "date": date, "time": time_, "repeat": repeat}
    if op == "add_todo":
        return {"op": op, "title": title, "due_date": date}
    if op in ("delete_event", "delete_todo"):
        return {"op": op, "id": item_id} if item_id else None
    if op == "update_event":
        return {"op": op, "id": item_id, "title": title, "date": date, "time": time_} if item_id else None
    if op == "update_todo":
        if not item_id:
            return None
        a = {"op": op, "id": item_id, "title": title, "due_date": date}
        if raw.get("done") == "true":
            a["done"] = True
        return a
    if op == "show_events":
        rng = clock.phrase_range(message)  # '이번 주', '다음 달' 같은 기간은 코드가 정확히 계산
        if rng:
            return {"op": op, "start_date": rng[0], "end_date": rng[1], "keyword": title}
        end = get("end_date") or date
        if not date:  # 날짜 없이 찾으면 지난 1년~앞으로 2년에서 검색
            today = clock.datetime.now().date()
            date, end = (today - clock.timedelta(days=365)).isoformat(), (today + clock.timedelta(days=730)).isoformat()
        return {"op": op, "start_date": date, "end_date": end, "keyword": title}
    if op == "show_todos":
        rng = clock.phrase_range(message)
        if rng:
            return {"op": op, "start_date": rng[0], "end_date": rng[1]}
        if date:
            return {"op": op, "start_date": date, "end_date": get("end_date") or date}
        return {"op": op}
    return None


def plan(client: OllamaClient, model: str, store: cal.CalendarStore,
         message: str, recent: list[dict]) -> list[dict]:
    recent_text = "\n".join(
        f"{'사용자' if m['role'] == 'user' else '비서'}: {strip_action_lines(m['content'])[:300]}"
        for m in recent[-4:]
    ) or "(없음)"
    prompt = PLAN_PROMPT.format(
        time_context=clock.time_context(), snapshot=store.snapshot(),
        recent=recent_text, message=message[:2000],
    )
    raw = client.chat(model, [{"role": "user", "content": prompt}],
                      options={"temperature": 0, "num_predict": 400}, format=PLAN_SCHEMA)
    try:
        actions = json.loads(raw).get("actions", [])
    except (json.JSONDecodeError, AttributeError):
        return []
    out = []
    for a in (actions if isinstance(actions, list) else []):
        if isinstance(a, dict) and a.get("op") in OPS:
            n = _normalize(a, message)
            if n:
                n = {k: v for k, v in n.items() if v not in ("", None)}
                if n not in out:  # 같은 조회를 두 번 하지 않게
                    out.append(n)
    if not out:  # 판단이 놓친 흔한 경우를 코드로 보완
        guess = _guess_done_todo(store, message)
        rng = clock.phrase_range(message)
        if guess:
            out = [guess]
        elif rng and QUESTION_RE.search(message):
            out = [{"op": "show_events", "start_date": rng[0], "end_date": rng[1]}]
    return out[:8]


def _title_words(title: str) -> list[str]:
    return [w for w in re.findall(r"[가-힣A-Za-z0-9]{2,}", title or "") if w not in _TODO_STOP]


def _related(title: str, text: str) -> bool:
    """항목 이름의 낱말이 메시지에 들어 있는지 ('치과 예약' ↔ '치과 4시로 미뤄줘')."""
    return any(w in text or (len(w) >= 3 and w[:2] in text) for w in _title_words(title))


def _resolve_id(store: cal.CalendarStore, a: dict, message: str) -> int | None:
    """모델이 고른 #번호가 메시지와 맞는 항목인지 확인한다. 안 맞으면 이름으로 다시 찾고,
    정확히 하나로 정해지지 않으면 None (엉뚱한 항목을 바꾸지 않도록)."""
    is_event = a["op"].endswith("_event")
    get = store.get_event if is_event else store.get_todo
    text = message + " " + (a.get("title") or "")
    try:
        cur = get(a["id"])
        if _related(cur["title"], text):
            return cur["id"]
    except (cal.CalendarError, KeyError):
        pass
    if is_event:
        today = clock.datetime.now().date()
        items = store.events_between((today - clock.timedelta(days=30)).isoformat(),
                                     (today + clock.timedelta(days=366)).isoformat())
    else:
        items = store.todos()
    hits = {x["id"] for x in items if _related(x["title"], message)}
    return hits.pop() if len(hits) == 1 else None


def _skip_reason(store: cal.CalendarStore, a: dict) -> str | None:
    """실행하면 안 되는 작업(중복 추가, 바뀌는 게 없는 수정)을 걸러낸다."""
    op = a["op"]
    if op == "add_event":
        same = store.events_between(a.get("date", ""), a.get("date", ""))
        if any(e["title"] == a.get("title") for e in same):
            return "이미 있는 일정"
    elif op == "add_todo":
        day = a.get("due_date") or clock.datetime.now().date().isoformat()
        if any(t["title"] == a.get("title") and not t["done"] for t in store.todos_between(day, day)):
            return "이미 있는 할 일"
    elif op in ("update_event", "update_todo"):
        try:
            cur = store.get_event(a["id"]) if op == "update_event" else store.get_todo(a["id"])
        except cal.CalendarError:
            return None  # 실행해서 '찾을 수 없음' 오류를 보여준다
        keys = {"title": "title", "date": "date", "time": "time", "due_date": "due_date"}
        changed = any(k in a and a[k] != cur.get(col) for k, col in keys.items())
        if a.get("done") and not cur.get("done"):
            changed = True
        if not changed:
            return "바뀌는 내용 없음"
    return None


def _show_events(store: cal.CalendarStore, a: dict) -> str:
    try:
        start = cal._check_date(a.get("start_date"), "start_date")
        end = cal._check_date(a.get("end_date"), "end_date")
    except cal.CalendarError as e:
        return f"⚠ 일정을 찾지 못했어요: {e}"
    if end < start:
        start, end = end, start
    found = store.events_between(start, end, a.get("keyword"))
    kw = a.get("keyword")
    span = cal.fmt_date(start) if start == end else f"{cal.fmt_date(start)} ~ {cal.fmt_date(end)}"
    head = f"'{kw}' 일정이에요:" if kw else f"{span} 일정이에요:"
    if not found:
        return f"'{kw}' 일정은 찾지 못했어요." if kw else f"{span}에는 일정이 없어요."
    span = (date.fromisoformat(end) - date.fromisoformat(start)).days
    today = clock.datetime.now().date().isoformat()
    lines, shown = [], set()
    for e in found:
        t = (" " + e["time"] + (f"~{e['end_time']}" if e.get("end_time") else "")) if e.get("time") else ""
        note = f" ({e['note']})" if e.get("note") else ""
        # 몇 주·몇 달치를 다 늘어놓지 않고 반복 일정은 한 줄로 (매일 반복은 사흘 넘는 기간부터)
        if e.get("repeat") and (span > 31 or (e["repeat"] == "daily" and span > 2)):
            if e["id"] in shown:
                continue
            shown.add(e["id"])
            nxt = next((x["date"] for x in found if x["id"] == e["id"] and x["date"] >= today), None)
            lines.append(f"- 🔁 {cal.repeat_label(e)}{t} {e['title']}{note}"
                         + (f" — 다음: {cal.fmt_date(nxt)}" if nxt else ""))
        else:
            rep = " 🔁" if e.get("repeat") else ""
            lines.append(f"- {cal.fmt_date(e['date'])}{t} {e['title']}{rep}{note}")
        if len(lines) >= 30:
            break
    return head + "\n" + "\n".join(lines)


def _show_todos(store: cal.CalendarStore, a: dict) -> str:
    """기간을 주면 그 기간의 체크리스트(완료 포함), 아니면 안 끝낸 할 일 전부를 날짜별로."""
    if a.get("start_date"):
        try:
            start = cal._check_date(a["start_date"], "start_date")
            end = cal._check_date(a.get("end_date") or start, "end_date")
        except cal.CalendarError as e:
            return f"⚠ 할 일을 찾지 못했어요: {e}"
        todos = store.todos_between(min(start, end), max(start, end))
        span = cal.fmt_date(start) if start == end else f"{cal.fmt_date(start)} ~ {cal.fmt_date(end)}"
        if not todos:
            return f"{span}에는 할 일이 없어요."
        left = sum(1 for t in todos if not t["done"])
        head = f"{span} 할 일이에요 ({len(todos)}개 중 {left}개 남음):"
    else:
        todos = store.todos()
        if not todos:
            return "남은 할 일이 없어요. 🎉"
        head = f"남은 할 일 {len(todos)}개예요:"
    today = clock.datetime.now().date().isoformat()
    lines = []
    for t in todos[:40]:
        mark = "☑" if t["done"] else "☐"
        late = " (지남)" if not t["done"] and t["due_date"] < today else ""
        lines.append(f"{mark} {cal.fmt_date(t['due_date'])} {t['title']}{late}")
    return head + "\n" + "\n".join(lines)


def apply(store: cal.CalendarStore, actions: list[dict], message: str = "") -> tuple[list[str], list[str]]:
    """(실제로 바뀐 내용 요약, 보여줄 일정·할 일)을 돌려준다."""
    changes, views = [], []
    for a in actions:
        a = dict(a)
        if "id" in a and message:
            rid = _resolve_id(store, a, message)
            if rid is None:
                kind = "일정" if a["op"].endswith("_event") else "할 일"
                views.append(f"어떤 {kind}을 말하는지 확실하지 않아서 바꾸지 않았어요. {kind} 이름을 넣어서 다시 말해 주세요.")
                continue
            a["id"] = rid
        if a["op"] == "show_events":
            views.append(_show_events(store, a))
            continue
        if a["op"] == "show_todos":
            views.append(_show_todos(store, a))
            continue
        reason = _skip_reason(store, a)
        if reason:
            if reason.startswith("이미 있는"):
                views.append(f"'{a.get('title')}'은(는) 이미 {'일정' if a['op'] == 'add_event' else '할 일'}에 있어서 다시 넣지 않았어요.")
            continue
        if a["op"] == "delete_event" and message:
            try:
                ev = store.get_event(a["id"])
            except cal.CalendarError:
                ev = None
            day = _one_day(message)
            if ev and ev.get("repeat") and day and not ALL_RE.search(message):
                a = {"op": "skip_occurrence", "id": a["id"], "date": day}
        op = a.pop("op")
        result, summary = cal.run_tool(store, op, a)
        if summary:
            changes.append(summary)
        elif not result.get("ok"):
            changes.append(f"⚠ 캘린더 처리 실패: {result.get('error')}")
    return changes, views


def reply(changes: list[str], views: list[str]) -> str | None:
    """캘린더를 바꾸거나 보여준 메시지의 답 (모델 대신 코드가 만든다). 해당 없으면 None."""
    if not changes and not views:
        return None
    parts = []
    if changes:
        failed = all(c.startswith("⚠") for c in changes)
        parts.append("요청을 처리하지 못했어요. 아래 내용을 확인해 주세요." if failed else "네, 캘린더에 반영했어요.")
    parts += views
    return "\n\n".join(parts)


CHAT_CONTEXT = (
    "[캘린더 안내]\n"
    "위 [캘린더]는 사용자의 실제 일정과 할 일이다. 관련 질문에는 이것을 읽어서 있는 항목만 간결하게 답하라.\n"
    "캘린더를 바꾸는 일은 프로그램이 따로 처리하며, 이번 메시지로 바뀐 것은 없다. 바꿨다고 말하지 마라. "
    "사용자가 일정이나 할 일을 바꾸길 원한 것 같다면, 어떤 항목을 어떻게 바꿀지 확인하는 질문을 하라."
)


def with_actions(answer: str, changes: list[str]) -> str:
    """답변 아래에 실제로 바뀐 내용을 붙인다 (화면 표시와 저장용)."""
    if not changes:
        return answer
    return answer.rstrip() + "\n\n" + "\n".join(f"> {c}  " for c in changes)
