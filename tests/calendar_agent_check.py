"""캘린더 판단→실행→답변 흐름을 실제 모델로 확인한다. 노트북 발열을 줄이려고 나눠서 돌릴 수 있다.

사용법: python tests/calendar_agent_check.py <상태폴더> <시작번호> <끝번호>
  예) ... state 0 5   → 0~4번 요청
      ... state 5 9   → 이어서 5~8번 요청 (같은 상태폴더면 캘린더·대화가 이어짐)
"""
import json, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import agent, clock
from app import calendar_store as cal
from app.ollama_client import OllamaClient
from app.storage import DEFAULT_SETTINGS

state = Path(sys.argv[1]); state.mkdir(parents=True, exist_ok=True)
start, end = int(sys.argv[2]), int(sys.argv[3])
fresh = not (state / "c.db").exists()
store = cal.CalendarStore(state / "c.db")
if fresh:
    store.add_event("팀 회의", "2027-01-08", "10:00", note="본사 3층")
    store.add_event("치과 정기검진", "2026-11-10", "11:00")  # 지난 일정
hist_file = state / "history.json"
history = json.loads(hist_file.read_text(encoding="utf-8")) if hist_file.exists() else []

c = OllamaClient()
M = "qwen3:4b-instruct"
requests_ = [
    "다음 주 수요일 오후 2시에 치과 예약 추가해줘",
    "12월 18일에 운영체제 기말시험 있어. 기록해줘",
    "할 일에 '보고서 초안 쓰기' 추가해줘. 이번 주 금요일까지야",
    "할 일에 우유 사기, 세탁소 들르기 추가해줘",
    "치과 예약 3시로 바꿔줘",
    "보고서 초안 다 썼어",
    "이번 주랑 다음 주 일정 알려줘",
    "남은 할 일 뭐 있어?",
    "세탁소 들르기는 지워줘",
    "내일 날씨 어때?",
    "1월에 잡힌 일정 있어?",
    "지난달에 치과 언제 갔었지?",
    "고마워!",
]
for q in requests_[start:end]:
    t = time.time()
    actions = agent.plan(c, M, store, q, history)
    t_plan = time.time() - t
    changes, notes = agent.apply(store, [dict(a) for a in actions])
    system = "\n\n".join([DEFAULT_SETTINGS["system_prompt"], clock.time_context(), store.snapshot(),
                          agent.chat_context(changes, notes)])
    msgs = [{"role": "system", "content": system}] + [
        {"role": m["role"], "content": agent.strip_action_lines(m["content"])} for m in history[-8:]
    ] + [{"role": "user", "content": q}]
    answer = c.chat(M, msgs, {"temperature": 0.3, "num_ctx": 4096})
    history += [{"role": "user", "content": q}, {"role": "assistant", "content": agent.with_actions(answer, changes)}]
    print(f"Q: {q}  (판단 {t_plan:.1f}s, 전체 {time.time()-t:.1f}s)")
    print("   판단:", actions)
    for ch in changes:
        print("   ", ch)
    print("   A:", answer.strip().replace("\n", " / ")[:200])
hist_file.write_text(json.dumps(history, ensure_ascii=False), encoding="utf-8")
print("\n현재 상태:\n" + store.snapshot())
