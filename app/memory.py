"""사용자에 대한 기억: 대화에서 오래 남길 사실을 뽑아내고, 시스템 프롬프트에 넣는다."""
from __future__ import annotations

import json
import re
from datetime import datetime

from . import clock
from .ollama_client import OllamaClient

EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "new_facts": {"type": "array", "items": {"type": "string"}},
        "outdated_ids": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["new_facts", "outdated_ids"],
}

EXTRACT_PROMPT = """너는 사용자에 대한 장기 기억을 관리한다.
사용자의 메시지를 읽고, 나중의 대화에서도 쓸모 있는 '사용자 본인에 대한 사실'만 뽑아라.

기억할 것: 이름, 호칭, 직업, 사는 곳, 가족·반려동물, 취향, 싫어하는 것, 목표, 진행 중인 일, 건강·식단 같은 지속적인 정보, 비서에게 바라는 말투나 방식.
기억하지 말 것: 일회성 질문 내용, 일반 상식, 인사말, 비서가 한 말, 추측, 이미 기억에 있는 사실.

규칙:
- 각 사실은 "사용자는 ~" 으로 시작해서 "~다."로 끝나는 짧은 한국어 평서문 한 문장으로 써라. (예: "사용자의 이름은 민수이다.", "사용자의 이름은 지은이다.","사용자는 답변을 반말로 받기를 원한다.")
- 미래의 일은 시점을 살려라. (예: "사용자는 다음 달 대전으로 이사할 예정이다.")
- 뽑을 것이 없으면 new_facts를 빈 배열로 둬라. 대부분의 메시지는 뽑을 것이 없다.
- 새 사실이 기존 기억과 모순되면(예: 이사, 직업 변경) 그 기존 기억의 번호를 outdated_ids에 넣어라. 그 외에는 빈 배열.
- 사용자가 어떤 것을 잊어달라고 하면 해당 기억 번호를 outdated_ids에 넣어라.

- '내일', '다음 달' 같은 시점 표현은 사용자가 말한 그대로 써라. (날짜 계산은 프로그램이 한다)

오늘: {today}

기존 기억:
{existing}

사용자 메시지:
\"\"\"{message}\"\"\"

JSON으로만 답하라."""


def _norm(s: str) -> str:
    return re.sub(r"[\s.。!,]", "", s)


def extract(
    client: OllamaClient, model: str, user_message: str, existing: list[tuple[int, str]]
) -> tuple[list[str], list[int]]:
    """(새로 기억할 사실들, 지워야 할 기존 기억 번호들)을 돌려준다."""
    existing_text = "\n".join(f"{i}. {c}" for i, c in existing) or "(없음)"
    prompt = EXTRACT_PROMPT.format(
        existing=existing_text, message=user_message[:2000], today=clock.now_text()
    )
    raw = client.chat(
        model,
        [{"role": "user", "content": prompt}],
        options={"temperature": 0, "num_predict": 400},
        format=EXTRACT_SCHEMA,
    )
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return [], []

    known = {_norm(c) for _, c in existing}
    valid_ids = {i for i, _ in existing}
    facts: list[str] = []
    for f in data.get("new_facts", []):
        f = clock.resolve_relative_dates(str(f).strip())
        if 4 <= len(f) <= 200 and _norm(f) not in known:
            known.add(_norm(f))
            facts.append(f)
    outdated = [i for i in data.get("outdated_ids", []) if isinstance(i, int) and i in valid_ids]
    return facts, outdated


def build_system_prompt(base: str, memories: list[tuple[str, float]]) -> str:
    """memories: (내용, 저장한 시각 timestamp) 목록."""
    if not memories:
        return base
    lines = "\n".join(
        f"- {content} ({datetime.fromtimestamp(ts):%Y-%m-%d}에 기억함)" for content, ts in memories
    )
    return (
        f"{base}\n\n"
        f"[사용자에 대해 기억하고 있는 사실]\n{lines}\n\n"
        "이 사실들은 필요할 때 자연스럽게 활용하고, 매번 나열하지는 마세요. "
        "'다음 달', '내일' 같은 표현은 기억한 날짜를 기준으로 해석하세요."
    )
