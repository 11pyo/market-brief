"""한국은행 ECOS 100대 통계지표(KeyStatisticList) — 한국 거시 스냅샷 (T1 공식 통계).

- 키가 없으면 공개 `sample` 키로 앞 10개 행만 받는다 (원/달러·원/엔·원/유로·원/위안 환율 등).
- `ECOS_API_KEY`가 있으면 101개 전체를 받아 기준금리·국고채 금리·물가 지표까지 고른다.
- 실패해도 브리핑 생성은 계속된다. 빈 문자열을 돌려주고 경고만 남긴다.

ECOS는 인증키를 URL 경로에 넣는 방식이다. 키가 로그에 남지 않도록 URL을 로그에 쓰지 않는다.
(httpx 자체 INFO 로그는 cli.py가 WARNING으로 낮춰 둔다.)
"""
from __future__ import annotations

import logging
import re

import httpx

from mbrief.config import settings
from mbrief.sources import httpguard

logger = logging.getLogger(__name__)

ECOS_BASE = "https://ecos.bok.or.kr/api"
SAMPLE_KEY = "sample"
SAMPLE_MAX_ROWS = 10       # sample 키는 한 번에 10행까지만 준다
FULL_MAX_ROWS = 120        # 100대 지표(현재 101개) + 여유

# [SECURE] 허용 호스트를 상수에서만 파생 - 리다이렉트 경유 SSRF 방지 (Category 1)
ALLOWED_HOSTS = httpguard.hosts_from_urls([ECOS_BASE])

# 프롬프트에 넣을 지표 (KEYSTAT_NAME 부분 일치). 위에서부터 이 순서로 보여 준다.
WANTED = (
    "기준금리",
    "국고채수익률(3년)",
    "국고채수익률(10년)",
    "원/달러 환율",
    "원/엔",
    "원/유로",
    "원/위안",
    "소비자물가지수",
    "경제성장률",
)

_TIMEOUT = httpx.Timeout(15.0)
_MAX_BYTES = 2 * 1024 * 1024  # [SECURE] 응답 크기 상한 - 비정상 응답에 의한 메모리 고갈 방지 (Category 1)
_KEY_RE = re.compile(r"^[A-Za-z0-9]{4,64}$")


def _api_key() -> str:
    key = (settings.ecos_api_key or "").strip()
    # [SECURE] 키 형식 검증 - 경로에 그대로 들어가므로 경로 조작 문자 차단 (Category 1)
    if key and _KEY_RE.match(key):
        return key
    if key:
        logger.warning("[ECOS] ECOS_API_KEY 형식이 올바르지 않아 sample 키를 사용합니다")
    return SAMPLE_KEY


def select_rows(rows: list[dict]) -> list[dict]:
    """WANTED 순서대로, 지표마다 처음 일치하는 행 하나씩 고른다."""
    picked: list[dict] = []
    used: set[int] = set()
    for wanted in WANTED:
        for idx, row in enumerate(rows):
            name = str((row or {}).get("KEYSTAT_NAME") or "")
            if idx not in used and wanted in name:
                picked.append(row)
                used.add(idx)
                break
    return picked


def _fmt_cycle(cycle: str) -> str:
    c = str(cycle or "").strip()
    if re.fullmatch(r"\d{8}", c):
        return f"{c[:4]}-{c[4:6]}-{c[6:]}"
    if re.fullmatch(r"\d{6}", c):
        return f"{c[:4]}-{c[4:]}"
    return c


def _fmt_value(raw: object) -> str:
    try:
        return f"{float(str(raw).replace(',', '')):,.2f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return str(raw or "").strip()[:20]


def format_for_llm(rows: list[dict]) -> str:
    """프롬프트용 텍스트. 공식 통계(T1)라는 출처를 머리말에 밝힌다."""
    if not rows:
        return ""
    lines = ["", "=== KOREA MACRO SNAPSHOT (Source: Bank of Korea ECOS, official statistics) ==="]
    for row in rows:
        name = str(row.get("KEYSTAT_NAME") or "").strip()[:60]
        unit = str(row.get("UNIT_NAME") or "").strip()[:20]
        value = _fmt_value(row.get("DATA_VALUE"))
        as_of = _fmt_cycle(row.get("CYCLE"))
        lines.append(f"{name}: {value} {unit} (as of {as_of})".rstrip())
    return "\n".join(lines) + "\n"


async def fetch_rows() -> list[dict]:
    """ECOS KeyStatisticList 조회. 실패하면 빈 목록."""
    key = _api_key()
    max_rows = SAMPLE_MAX_ROWS if key == SAMPLE_KEY else FULL_MAX_ROWS
    url = f"{ECOS_BASE}/KeyStatisticList/{key}/json/kr/1/{max_rows}"
    try:
        async with httpx.AsyncClient(
            timeout=_TIMEOUT,
            follow_redirects=True,
            event_hooks=httpguard.async_event_hooks(ALLOWED_HOSTS),
        ) as client:
            resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; MarketBriefBot/1.0)"})
            resp.raise_for_status()
            if len(resp.content) > _MAX_BYTES:
                logger.warning("[ECOS] 응답이 너무 큽니다 (%d bytes) - 건너뜀", len(resp.content))
                return []
            data = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        # [SECURE] URL(인증키 포함)은 로그에 남기지 않고 예외 종류만 기록 (Category 2, 4)
        logger.warning("[ECOS] 조회 실패: %s", type(e).__name__)
        return []

    body = data.get("KeyStatisticList") if isinstance(data, dict) else None
    if not isinstance(body, dict):
        # ECOS는 오류도 200으로 돌려준다: {"RESULT": {"CODE": "...", "MESSAGE": "..."}}
        code = (data.get("RESULT") or {}).get("CODE") if isinstance(data, dict) else None
        logger.warning("[ECOS] 데이터 없음 (결과 코드 %s)", code or "미상")
        return []
    rows = body.get("row")
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


async def korea_macro_text() -> str:
    """파이프라인이 부르는 진입점. 비활성·실패 시 빈 문자열."""
    if not settings.ecos_enabled:
        return ""
    rows = select_rows(await fetch_rows())
    logger.info("[ECOS] 한국 거시 지표 %d개", len(rows))
    return format_for_llm(rows)


# --------------------------------------------------
# Security Checklist
# Applied:
#   - SSRF: 고정 HTTPS 상수 + httpguard 요청·응답 훅으로 리다이렉트 종착지까지 호스트 검증
#   - Improper Input Validation: 인증키 형식을 영숫자로 제한해 URL 경로 조작 차단
#   - Unencrypted Sensitive Data / Error Message Exposure: 키가 든 URL을 로그에 남기지 않음
#   - Resource exhaustion: 타임아웃, 응답 크기 상한, 행 수 상한, 텍스트 길이 절단
#   - Improper Exception Handling: 네트워크·JSON 오류를 잡아 경고 후 빈 결과 반환 (빈 except 없음)
# Not Applied:
#   - [WARN] httpx 자체 INFO 로그는 요청 URL을 남긴다: cli.py가 httpx 로거를 WARNING으로 낮추는 설정에 의존.
#     다른 진입점에서 이 모듈을 쓰면 httpx 로그 레벨을 WARNING 이상으로 둘 것
# --------------------------------------------------
