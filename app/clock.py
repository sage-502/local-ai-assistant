"""현재 날짜·시간을 모델에게 알려주는 안내문. 메시지를 보낼 때마다 새로 만든다."""
from __future__ import annotations

from datetime import datetime, timedelta

WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]


def _date(d: datetime) -> str:
    return f"{d.year}년 {d.month}월 {d.day}일 ({WEEKDAYS[d.weekday()]})"


def _offset(d: datetime) -> str:
    off = d.utcoffset() or timedelta(0)
    minutes = int(off.total_seconds() // 60)
    sign = "+" if minutes >= 0 else "-"
    return f"UTC{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def now_text(now: datetime | None = None) -> str:
    """예: '2026년 12월 1일 (화) 오후 9:05'"""
    now = now or datetime.now().astimezone()
    ampm = "오전" if now.hour < 12 else "오후"
    hour12 = now.hour % 12 or 12
    return f"{_date(now)} {ampm} {hour12}:{now.minute:02d}"


def time_context(now: datetime | None = None) -> str:
    """시스템 프롬프트에 넣을 현재 시각과 앞뒤 날짜 표.

    작은 모델은 요일과 날짜 계산을 자주 틀려서, '내일', '다음 주 화요일' 같은
    표현을 바로 찾아볼 수 있게 앞뒤 2주 달력을 함께 준다.
    """
    now = now or datetime.now().astimezone()
    lines = [
        "[현재 날짜와 시간]",
        f"지금은 {now_text(now)}입니다. (24시간제 {now:%H:%M}, 시간대 {_offset(now)})",
        "날짜·요일·시간을 묻거나 '오늘, 내일, 이번 주, 다음 주' 같은 표현이 나오면 반드시 아래 정보를 기준으로 계산하세요.",
        "",
        "[날짜표]",
    ]
    labels = {-1: "어제", 0: "오늘", 1: "내일", 2: "모레"}
    monday = now - timedelta(days=now.weekday())
    for week, name in ((-1, "지난주"), (0, "이번 주"), (1, "다음 주"), (2, "다다음 주")):
        days = []
        for i in range(7):
            d = monday + timedelta(days=week * 7 + i)
            tag = labels.get((d.date() - now.date()).days)
            days.append(f"{d.month}/{d.day}({WEEKDAYS[i]}){'=' + tag if tag else ''}")
        lines.append(f"- {name}: " + ", ".join(days))
    return "\n".join(lines)


def resolve_relative_dates(text: str, now: datetime | None = None) -> str:
    """'다음 달', '내일' 같은 상대적인 표현을 실제 날짜로 바꾼다 (기억을 저장할 때 사용).

    예: 오늘이 2026-12-01이면 "다음 달 부산으로 이사한다" → "2027년 1월 부산으로 이사한다"
    """
    import re

    now = now or datetime.now().astimezone()

    def month_shift(n: int) -> str:
        m = now.month - 1 + n
        return f"{now.year + m // 12}년 {m % 12 + 1}월"

    def day(n: int) -> str:
        d = now + timedelta(days=n)
        return f"{d.year}년 {d.month}월 {d.day}일"

    def week_of(n: int) -> str:
        monday = now - timedelta(days=now.weekday()) + timedelta(weeks=n)
        return f"{monday.year}년 {monday.month}월 {monday.day}일부터 시작하는 주"

    rules = [
        (r"다다음\s?달", month_shift(2)),
        (r"다음\s?달", month_shift(1)),
        (r"지난\s?달|저번\s?달", month_shift(-1)),
        (r"이번\s?달", month_shift(0)),
        (r"내후년", f"{now.year + 2}년"),
        (r"내년", f"{now.year + 1}년"),
        (r"작년|지난해", f"{now.year - 1}년"),
        (r"올해|금년", f"{now.year}년"),
        (r"다다음\s?주", week_of(2)),
        (r"다음\s?주", week_of(1)),
        (r"지난\s?주|저번\s?주", week_of(-1)),
        (r"이번\s?주", week_of(0)),
        (r"모레", day(2)),
        (r"내일", day(1)),
        (r"어제", day(-1)),
        (r"오늘", day(0)),
    ]
    for pattern, repl in rules:
        text = re.sub(pattern, repl, text)
    return text


def phrase_range(text: str, now: datetime | None = None) -> tuple[str, str] | None:
    """'이번 주', '다음 주', '이번 달', '내일' 같은 기간 표현을 찾아 (시작일, 끝날) ISO 문자열로 돌려준다.

    여러 개면 전체를 덮는 범위를 돌려준다. 예: "이번 주랑 다음 주" → 이번 주 월요일 ~ 다음 주 일요일
    """
    import re

    now = now or datetime.now().astimezone()
    today = now.date()
    monday = today - timedelta(days=today.weekday())

    def month(n: int):
        m = today.month - 1 + n
        y, m = today.year + m // 12, m % 12 + 1
        first = today.replace(year=y, month=m, day=1)
        nxt = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
        return first, nxt - timedelta(days=1)

    def weekday(week: int | None, name: str):
        idx = "월화수목금토일".index(name)
        if week is None:  # 그냥 '금요일' → 오늘 이후 가장 가까운 그 요일 (오늘 포함)
            d = today + timedelta(days=(idx - today.weekday()) % 7)
        else:
            d = monday + timedelta(days=week * 7 + idx)
        return d, d

    rules = []
    for prefix, week in ((r"다다음\s?주\s?", 2), (r"(?<!다)다음\s?주\s?", 1), (r"이번\s?주\s?", 0), (r"지난\s?주\s?", -1), ("", None)):
        for name in "월화수목금토일":
            rules.append((prefix + name + r"요일", (lambda w, n: (lambda: weekday(w, n)))(week, name)))
    rules += [
        (r"다다음\s?주말", lambda: (monday + timedelta(days=19), monday + timedelta(days=20))),
        (r"다음\s?주말", lambda: (monday + timedelta(days=12), monday + timedelta(days=13))),
        (r"이번\s?주말|주말", lambda: (monday + timedelta(days=5), monday + timedelta(days=6))),
        (r"다다음\s?주(?!말)", lambda: (monday + timedelta(days=14), monday + timedelta(days=20))),
        (r"(?<!다)다음\s?주(?!말)", lambda: (monday + timedelta(days=7), monday + timedelta(days=13))),
        (r"이번\s?주(?!말)|금주", lambda: (monday, monday + timedelta(days=6))),
        (r"다음\s?달", lambda: month(1)),
        (r"이번\s?달", lambda: month(0)),
        (r"지난\s?달|저번\s?달", lambda: month(-1)),
        (r"지난\s?주|저번\s?주", lambda: (monday - timedelta(days=7), monday - timedelta(days=1))),
        (r"모레", lambda: (today + timedelta(days=2),) * 2),
        (r"내일", lambda: (today + timedelta(days=1),) * 2),
        (r"오늘", lambda: (today,) * 2),
        (r"어제", lambda: (today - timedelta(days=1),) * 2),
    ]
    found = []
    rest = text
    for pattern, rng in rules:
        if re.search(pattern, rest):
            found.append(rng())
            rest = re.sub(pattern, " ", rest)  # '다음 주말'을 '다음 주'로 또 세지 않도록
    if not found:
        return None
    return min(s for s, _ in found).isoformat(), max(e for _, e in found).isoformat()
