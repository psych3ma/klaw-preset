"""법제처 MCP — 두 층으로 나눕니다.
  1) LawMCPClient : 통신만 (POST JSON-RPC, 노트북에서 동작 확인한 방식 그대로 + 재시도·오류 구분)
  2) LawRepository: 응답의 한국어 키를 계약(contracts.py) 모양으로 변환. 그래프는 이것만 씁니다.
MCP 응답 형식이 바뀌면 FIELD 와 _to_* 함수만 고치면 됩니다."""
import asyncio
import itertools
import json
import re
from typing import Optional

import httpx

from .contracts import Precedent, PrecedentDoc
from .settings import settings


class LawMCPError(Exception):
    """code 는 화면 문구 키(COPY.errors)와 같습니다."""
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


# ── 1) 통신 ─────────────────────────────────────────────────────────────
class LawMCPClient:
    def __init__(self, url: str = settings.law_mcp_url, timeout: float = settings.mcp_timeout,
                 retries: int = settings.mcp_retries, http: Optional[httpx.AsyncClient] = None):
        self.url, self.retries = url, retries
        self._ids = itertools.count(1)
        self._http = http or httpx.AsyncClient(          # 연결 재사용 (매 호출마다 새로 만들지 않음)
            timeout=timeout, headers={"Accept": "application/json, text/event-stream"})

    async def call(self, tool: str, arguments: dict) -> dict:
        payload = {"jsonrpc": "2.0", "id": next(self._ids), "method": "tools/call",
                   "params": {"name": tool, "arguments": arguments}}
        for attempt in range(self.retries + 1):
            try:
                r = await self._http.post(self.url, json=payload)
                if r.status_code >= 500:
                    raise httpx.HTTPStatusError("server", request=r.request, response=r)
                r.raise_for_status()
                return _parse(r)
            except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as e:
                retryable = not isinstance(e, httpx.HTTPStatusError) or e.response.status_code >= 500
                if not retryable or attempt == self.retries:
                    code = "LAW_MCP_TIMEOUT" if isinstance(e, httpx.TimeoutException) else "LAW_MCP_HTTP"
                    raise LawMCPError(code, str(e)) from e
                await asyncio.sleep(0.5 * 2 ** attempt)   # 0.5s → 1s → 2s

    async def aclose(self) -> None:
        await self._http.aclose()


def _parse(r: httpx.Response) -> dict:
    data = _json_or_sse(r)
    if "error" in data:
        raise LawMCPError("LAW_MCP_RPC", str(data["error"].get("message", "")))
    result = data.get("result", {})
    text = "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
    if result.get("isError"):                       # 도구가 실패를 알린 경우
        raise LawMCPError("LAW_MCP_TOOL", text[:200])
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"text": text}


def _json_or_sse(r: httpx.Response) -> dict:
    if r.headers.get("content-type", "").startswith("text/event-stream"):   # 서버가 SSE 로 답해도 처리
        lines = [ln[5:].strip() for ln in r.text.splitlines() if ln.startswith("data:")]
        return json.loads(lines[-1]) if lines else {}
    return r.json()


# ── 2) 응답 → 계약 변환 ──────────────────────────────────────────────────
FIELD = {  # 법제처 MCP 응답 키 (실제 응답 기준). 바뀌면 여기만 수정
    "list": "결과", "id": "prec_id", "no": "사건번호", "name": "사건명", "date": "선고일자",
    "court": "법원명", "holding": "판시사항", "summary": "판결요지", "body": "판례내용", "url": "출처",
}
FACT_MARKERS = ("사안의 개요", "기록에 따르면", "인정 사실", "인정사실", "원심판결 이유")


def fmt_date(raw: str) -> str:
    """'20250424' → '2025. 4. 24.' (이미 다른 형식이면 그대로)."""
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", (raw or "").strip())
    return f"{m[1]}. {int(m[2])}. {int(m[3])}." if m else (raw or "")


def split_name(name: str) -> tuple[str, str]:
    """'관세등부과처분취소[관세조사기간 ... 사건]' → ('관세등부과처분취소', '관세조사기간 ... 사건')."""
    m = re.match(r"^(.*?)\[(.+)\]\s*$", name or "")
    return (m[1].strip(), m[2].strip()) if m else (name or "", name or "")


def excerpt_facts(body: str, limit: int) -> str:
    """판례내용에서 사실관계 부분부터 limit 글자. 표지(당사자·대리인) 부분은 건너뜀."""
    starts = [i for i in (body.find(k) for k in FACT_MARKERS) if i >= 0]
    start = min(starts) if starts else 0
    return body[start:start + limit]


def _to_precedent(row: dict) -> Precedent:
    name, title = split_name(row.get(FIELD["name"], ""))
    return Precedent(id=str(row.get(FIELD["id"], "")), court=row.get(FIELD["court"]) or "",
                     date=fmt_date(row.get(FIELD["date"], "")), no=row.get(FIELD["no"], ""),
                     name=name, title=title, url=row.get(FIELD["url"]))


def _to_doc(d: dict, limit: int) -> Optional[PrecedentDoc]:
    holding, summary, body = (d.get(FIELD[k]) or "" for k in ("holding", "summary", "body"))
    if not (summary or body):          # 본문 조회 불가(예: 국세법령정보시스템 판례) → 근거가 없으므로 제외
        return None
    return PrecedentDoc(**_to_precedent(d).model_dump(), holding=holding, summary=summary,
                        facts=excerpt_facts(body, limit))


class LawRepository:
    def __init__(self, client: LawMCPClient, char_limit: int = settings.source_char_limit):
        self.c, self.limit = client, char_limit

    async def search_precedents(self, query: str, court: str, display: int) -> tuple[int, list[Precedent]]:
        res = await self.c.call("search_precedent", {"query": query, "full_text": True, "court": court, "display": display})
        rows = res.get(FIELD["list"]) or []
        total = int(str(res.get("총건수", len(rows))).replace(",", "") or 0)
        return total, [_to_precedent(r) for r in rows]

    async def get_precedent(self, prec_id: str) -> Optional[PrecedentDoc]:
        return _to_doc(await self.c.call("get_precedent", {"prec_id": prec_id}), self.limit)
