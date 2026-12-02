"""인터넷 기능: 날씨(Open-Meteo, 가입 불필요)와 간단한 웹 검색(ddgs).

이 파일의 함수만 인터넷에 접속한다. 보내는 것은 지역 좌표나 검색어뿐이고, 대화 내용은 보내지 않는다.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from datetime import date, timedelta

import requests

# 날씨 서버가 멀어서(왕복 0.3초) 새로 연결하면 1.7~2.7초, 연결을 다시 쓰면 0.3초 걸린다 → 연결 재사용
_session = requests.Session()
_session.headers["User-Agent"] = "LocalAssistant/1.0"
WEATHER_TTL = 600  # 가져온 날씨를 10분 동안 다시 쓴다
_cache: dict[tuple[float, float], tuple[float, dict]] = {}
_cache_lock = threading.Lock()

# ---------------------------------------------------------------- 무엇을 할지 알아보기
WEATHER_RE = re.compile(r"날씨|기온|온도|몇\s?도|비\s?(?:와|올|오|내리)|눈\s?(?:와|올|오|내리)|우산|강수|일기\s?예보|맑[아을]|흐[려릴]")
# 사용자가 분명히 검색을 원할 때만 (검색어가 밖으로 나가므로 넓게 잡지 않는다)
SEARCH_RE = re.compile(r"검색|찾아\s?(?:봐줘|봐|줘|볼래)|알아\s?(?:봐줘|봐|줘)|인터넷|웹에서|구글|최신|뉴스")

# Open-Meteo는 한국어 지역명 검색이 부정확해서, 국내 주요 지역은 좌표를 직접 둔다
PLACES = {
    "서울": (37.5665, 126.9780), "부산": (35.1796, 129.0756), "대구": (35.8714, 128.6014),
    "인천": (37.4563, 126.7052), "광주": (35.1595, 126.8526), "대전": (36.3504, 127.3845),
    "울산": (35.5384, 129.3114), "세종": (36.4800, 127.2890), "수원": (37.2636, 127.0286),
    "성남": (37.4200, 127.1267), "고양": (37.6584, 126.8320), "용인": (37.2411, 127.1776),
    "부천": (37.5034, 126.7660), "안양": (37.3943, 126.9568), "화성": (37.1995, 126.8312),
    "남양주": (37.6360, 127.2165), "의정부": (37.7381, 127.0337), "파주": (37.7600, 126.7800),
    "김포": (37.6153, 126.7156), "춘천": (37.8813, 127.7298), "원주": (37.3422, 127.9202),
    "강릉": (37.7519, 128.8761), "속초": (38.2070, 128.5918), "청주": (36.6424, 127.4890),
    "천안": (36.8151, 127.1139), "전주": (35.8242, 127.1480), "군산": (35.9676, 126.7366),
    "목포": (34.8118, 126.3922), "여수": (34.7604, 127.6622), "순천": (34.9506, 127.4872),
    "포항": (36.0190, 129.3435), "경주": (35.8562, 129.2247), "안동": (36.5684, 128.7294),
    "구미": (36.1195, 128.3446), "창원": (35.2280, 128.6811), "김해": (35.2285, 128.8894),
    "진주": (35.1800, 128.1076), "거제": (34.8806, 128.6211), "제주": (33.4996, 126.5312),
    "서귀포": (33.2541, 126.5601), "평택": (36.9921, 127.1129), "시흥": (37.3800, 126.8030),
    "도쿄": (35.6762, 139.6503), "오사카": (34.6937, 135.5023), "뉴욕": (40.7128, -74.0060),
    "런던": (51.5074, -0.1278), "파리": (48.8566, 2.3522), "베이징": (39.9042, 116.4074),
    "상하이": (31.2304, 121.4737), "방콕": (13.7563, 100.5018), "하노이": (21.0285, 105.8542),
}

WMO = {  # 날씨 코드 → 한국어
    0: "맑음", 1: "대체로 맑음", 2: "구름 조금", 3: "흐림", 45: "안개", 48: "안개",
    51: "약한 이슬비", 53: "이슬비", 55: "강한 이슬비", 56: "어는 이슬비", 57: "어는 이슬비",
    61: "약한 비", 63: "비", 65: "강한 비", 66: "어는 비", 67: "어는 비",
    71: "약한 눈", 73: "눈", 75: "강한 눈", 77: "싸락눈", 80: "소나기", 81: "소나기", 82: "강한 소나기",
    85: "눈보라", 86: "강한 눈보라", 95: "뇌우", 96: "우박을 동반한 뇌우", 99: "우박을 동반한 뇌우",
}


class WebError(Exception):
    pass


def wants_weather(message: str) -> bool:
    return bool(WEATHER_RE.search(message))


def wants_search(message: str) -> bool:
    return bool(SEARCH_RE.search(message))


def find_place(message: str, default: str) -> str:
    """메시지에 나온 지역 이름. 없으면 기본 지역."""
    for name in sorted(PLACES, key=len, reverse=True):
        if name in message:
            return name
    m = re.search(r"([가-힣A-Za-z]{2,10})\s*(?:날씨|기온|에\s*비|에\s*눈)", message)
    if m and m.group(1) not in ("오늘", "내일", "모레", "이번", "주말", "지금", "요즘", "현재", "다음"):
        return m.group(1)
    return default


def _coords(place: str) -> tuple[str, float, float]:
    if place in PLACES:
        return (place, *PLACES[place])
    r = _session.get("https://geocoding-api.open-meteo.com/v1/search",
                     params={"name": place, "count": 1, "language": "ko"}, timeout=8)
    r.raise_for_status()
    res = r.json().get("results") or []
    english = place.isascii()  # 영어로 찾으면 결과 이름은 한국어로 와서 앞글자 비교를 하지 않는다
    if not res or not (english or res[0].get("name", "").startswith(place[:2])):
        raise WebError(f"'{place}' 지역을 찾지 못했어요. 시·도 이름(예: 부산)이나 영어 이름으로 말해 주세요.")
    return res[0]["name"], res[0]["latitude"], res[0]["longitude"]


# ---------------------------------------------------------------- 날씨
@dataclass
class Weather:
    place: str
    text: str  # 화면에 보여줄 답


def _forecast(lat: float, lon: float, max_age: float = WEATHER_TTL) -> dict:
    """좌표의 예보. max_age초 안에 가져온 게 있으면 그것을 쓴다."""
    key = (round(lat, 3), round(lon, 3))
    with _cache_lock:
        hit = _cache.get(key)
    if hit and time.time() - hit[0] < max_age:
        return hit[1]
    r = _session.get("https://api.open-meteo.com/v1/forecast", timeout=8, params={
        "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 7,
        "current": "temperature_2m,apparent_temperature,weather_code,precipitation,wind_speed_10m,relative_humidity_2m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
    })
    r.raise_for_status()
    data = r.json()
    with _cache_lock:
        _cache[key] = (time.time(), data)
    return data


def prefetch(place: str) -> None:
    """기본 지역 날씨를 미리 받아둔다 (앱이 켜져 있는 동안 백그라운드에서 주기적으로).
    덕분에 '오늘 날씨 어때?'는 기다리지 않고 바로 답하고, 서버 연결도 살아 있게 된다."""
    try:
        _, lat, lon = _coords(place)
        _forecast(lat, lon, max_age=WEATHER_TTL - 60)  # 만료 1분 전이면 새로 받아 둔다
    except (requests.RequestException, WebError):
        pass


def weather(message: str, default_place: str, today: date | None = None) -> Weather:
    today = today or date.today()
    place = find_place(message, default_place)
    try:
        name, lat, lon = _coords(place)
        data = _forecast(lat, lon)
    except requests.RequestException as e:
        raise WebError(f"날씨 정보를 가져오지 못했어요 (인터넷 연결을 확인해 주세요): {type(e).__name__}") from e

    days = data["daily"]
    idx = {d: i for i, d in enumerate(days["time"])}

    def day_line(d: date, label: str) -> str | None:
        i = idx.get(d.isoformat())
        if i is None:
            return None
        rain = days["precipitation_probability_max"][i]
        return (f"{label}: {WMO.get(days['weather_code'][i], '알 수 없음')}, "
                f"최저 {days['temperature_2m_min'][i]:.0f}° / 최고 {days['temperature_2m_max'][i]:.0f}°, "
                f"비 올 확률 {rain}%")

    lines = []
    want_tomorrow = "내일" in message
    want_after = "모레" in message
    want_week = bool(re.search(r"이번\s?주|주간|일주일|주말", message))
    if not (want_tomorrow or want_after or want_week):
        c = data["current"]
        lines.append(f"지금 {name}: {WMO.get(c['weather_code'], '알 수 없음')}, {c['temperature_2m']:.0f}°C "
                     f"(체감 {c['apparent_temperature']:.0f}°C), 습도 {c['relative_humidity_2m']}%, 바람 {c['wind_speed_10m']:.0f}km/h")
        lines.append(day_line(today, "오늘"))
    if want_tomorrow:
        lines.append(day_line(today + timedelta(days=1), f"내일 {name}"))
    if want_after:
        lines.append(day_line(today + timedelta(days=2), f"모레 {name}"))
    if want_week:
        lines.append(f"{name} 일주일 날씨:")
        for d in days["time"]:
            dd = date.fromisoformat(d)
            lines.append("- " + day_line(dd, f"{dd.month}/{dd.day}({'월화수목금토일'[dd.weekday()]})"))

    # 우산 질문엔 한 줄 더
    if re.search(r"우산|비\s?(?:와|올|오)", message):
        target = today + timedelta(days=2 if want_after else 1 if want_tomorrow else 0)
        i = idx.get(target.isoformat())
        if i is not None:
            p = days["precipitation_probability_max"][i]
            lines.append("☂ 우산 챙기세요!" if p >= 50 else ("☂ 혹시 모르니 작은 우산이 있으면 좋아요." if p >= 30 else "☀ 우산은 필요 없을 것 같아요."))
    return Weather(name, "\n".join(x for x in lines if x))


# ---------------------------------------------------------------- 검색
@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str


STRIP_RE = re.compile(r"(?:좀\s*)?(?:인터넷|웹)(?:에서|으로)?|검색(?:해\s?(?:줘|봐|볼래|줄래)|해서|해)?|찾아\s?(?:봐줘|봐|줘|볼래)|알아\s?(?:봐줘|봐|줘)|구글(?:에서|링)?|알려\s?줘|해\s?줘")


def search_query(message: str) -> str:
    """'노벨 문학상 수상자 검색해줘' → '노벨 문학상 수상자'"""
    q = STRIP_RE.sub(" ", message)
    q = re.sub(r"[?!.。~]+", " ", q)
    return re.sub(r"\s+", " ", q).strip() or message.strip()


def search(query: str, max_results: int = 5) -> list[SearchResult]:
    try:
        from ddgs import DDGS
    except ImportError as e:
        raise WebError("검색 기능 패키지(ddgs)가 설치되어 있지 않아요.") from e
    last = None
    for _ in range(2):  # 가끔 실패해서 한 번 더
        try:
            rows = DDGS(timeout=8).text(query, region="kr-kr", backend="auto", max_results=max_results)
            out = [SearchResult(r.get("title", ""), r.get("href", ""), (r.get("body") or "").strip()) for r in rows]
            if out:
                return out
        except Exception as e:  # 라이브러리가 다양한 예외를 던진다
            last = e
    raise WebError(f"검색 결과를 가져오지 못했어요{f' ({type(last).__name__})' if last else ''}. 잠시 뒤 다시 해 주세요.")


def search_context(query: str, results: list[SearchResult]) -> str:
    """대화 모델의 시스템 프롬프트에 붙일 검색 결과."""
    body = "\n".join(f"[{i}] {r.title}\n{r.snippet[:400]}" for i, r in enumerate(results, 1))
    return (
        f"[웹 검색 결과 — 검색어: {query}]\n{body}\n\n"
        "위 검색 결과만 근거로 사용자의 질문에 짧고 정확하게 답하라. 결과에 없는 내용은 지어내지 말고 "
        "'검색 결과에서 확인하지 못했다'고 말하라. 출처 목록은 프로그램이 따로 붙이므로 쓰지 마라."
    )


def sources(results: list[SearchResult], n: int = 3) -> list[str]:
    """답 아래에 붙일 출처 줄."""
    out = []
    for r in results[:n]:
        domain = re.sub(r"^https?://(www\.)?", "", r.url).split("/")[0]
        out.append(f"🌐 [{r.title[:40]}]({r.url}) — {domain}")
    return out
