"""캘린더 판단 단계만 빠르게 확인한다 (답변 생성 없음, 노트북 부담이 적다).

각 요청을 미리 채워 둔 캘린더에 대해 따로 판단시키고, 기대한 작업과 비교한다.
사용법: python tests/calendar_plan_check.py
"""
import sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import agent, clock
from app import calendar_store as cal
from app.ollama_client import OllamaClient

store = cal.CalendarStore(Path(tempfile.mkdtemp()) / "c.db")
today = clock.datetime.now().date()
d = lambda n: (today + clock.timedelta(days=n)).isoformat()
dentist = store.add_event("치과 예약", d(8), "14:00")["id"]
store.add_event("팀 회의", d(38), "10:00", note="본사 3층")
store.add_event("치과 정기검진", d(-21), "11:00")
report = store.add_todo("보고서 초안 쓰기", d(3))["id"]
laundry = store.add_todo("세탁소 들르기")["id"]

# (요청, 기대하는 op 목록, 추가 확인)
cases = [
    ("다음 주 수요일 오후 2시에 미용실 예약 추가해줘", ["add_event"], lambda a: a[0].get("time") == "14:00"),
    ("12월 18일에 운영체제 기말시험 있어. 기록해줘", ["add_event"], lambda a: a[0].get("date", "").endswith("-12-18") and not a[0].get("time")),
    ("할 일에 우유 사기, 택배 보내기 추가해줘", ["add_todo", "add_todo"], lambda a: not any(x.get("due_date") for x in a)),
    ("치과 예약 3시로 바꿔줘", ["update_event"], lambda a: a[0].get("id") == dentist and a[0].get("time") == "15:00"),
    ("보고서 초안 다 썼어", ["update_todo"], lambda a: a[0].get("id") == report and a[0].get("done") is True),
    ("세탁소 들르기는 지워줘", ["delete_todo"], lambda a: a[0].get("id") == laundry),
    ("치과 예약 취소됐어. 지워줘", ["delete_event"], lambda a: a[0].get("id") == dentist),
    ("이번 주랑 다음 주 일정 알려줘", ["show_events"],
     lambda a: a[0]["start_date"] == (today - clock.timedelta(days=today.weekday())).isoformat()
     and a[0]["end_date"] == (today - clock.timedelta(days=today.weekday()) + clock.timedelta(days=13)).isoformat()),
    ("남은 할 일 뭐 있어?", ["show_todos"], None),
    ("내일 날씨 어때?", [], None),
    # 판단이 놓쳐도(작업 없음) 대화 모델이 캘린더 요약(지난 30일 포함)을 보고 답하므로 둘 다 통과
    ("지난달에 치과 언제 갔었지?", None, lambda a: a == [] or (a[0]["op"] == "show_events" and a[0]["start_date"] <= d(-21) <= a[0]["end_date"])),
    ("고마워!", [], None),
    ("파이썬으로 리스트 정렬하는 법 알려줘", [], None),
]
c = OllamaClient()
ok = 0
for q, want, check in cases:
    if not agent.might_be_calendar(q):  # 앱에서는 판단 단계를 건너뜀
        good = want == []
        ok += good
        print(f"{'✅' if good else '❌'} {q}  (판단 건너뜀)")
        continue
    t = time.time()
    planned = agent.plan(c, "qwen3:4b-instruct", store, q, [])
    acts = [a for a in planned if not agent._skip_reason(store, a)]  # 실제로 실행될 작업만
    ops = [a["op"] for a in acts]
    good = (want is None or ops == want) and (check is None or check(acts))
    ok += good
    print(f"{'✅' if good else '❌'} {q}  ({time.time()-t:.1f}s)\n    → {acts}" + (f"  (걸러냄: {[a for a in planned if a not in acts]})" if len(acts) != len(planned) else ""))
print(f"\n{ok}/{len(cases)} 통과")
