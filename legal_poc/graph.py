"""LangGraph 파이프라인:  keywords → search → fetch → template → verify
- 각 단계는 화면 이벤트를 run_id 별 큐로 보냅니다. 이벤트 모양 = index.html '1. 데이터 계약'.
  LangGraph 의 get_stream_writer()/주입 writer 는 호출 시점에 get_config() 를 씁니다.
  Python 3.11 미만에서는 노드가 다른 태스크로 떨어져 그 컨텍스트가 없고, 첫 단계에서 INTERNAL 이 납니다.
- 화면 문구는 보내지 않고 코드·숫자만 보냅니다(문구는 index.html 의 COPY 가 담당).
- 체크포인트(thread_id=run_id) 덕분에 실패하면 '실패한 단계부터' 다시 실행할 수 있습니다."""
import asyncio
import logging
import uuid
from typing import Any, AsyncIterator, Callable, Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from . import prompts
from .contracts import CaseGuide, CaseTemplate, PrecedentDoc, Query
from .law_mcp import LawMCPError, LawRepository
from .settings import Settings, settings as default_settings
from .verify import has_real_slots, is_blocking, scrub_grounded_numbers, verify_case

log = logging.getLogger(__name__)
STEPS = ("keywords", "search", "fetch", "template", "verify")   # = index.html COPY.steps 키


class PipelineError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Keywords(BaseModel):
    terms: list[str] = Field(description="판결문 본문 검색어 2~4개, 핵심어 먼저", min_length=1, max_length=4)


class State(TypedDict, total=False):
    run_id: str
    query: dict
    case_index: int
    terms: list[str]
    matched: str
    total: int
    candidates: list[dict]
    docs: list[dict]
    drafts: list[Optional[dict]]


# run_id → 이번 요청의 이벤트 수신 함수. 노드가 컨텍스트 없이 찾아 씁니다.
_sinks: dict[str, Callable[[dict], None]] = {}
_DONE = object()


def _send(state: State, event: dict) -> None:
    sink = _sinks.get(state["run_id"])
    if sink:
        sink(event)


def _emit(state: State, step: str, status: str, **data: Any) -> None:
    _send(state, {"type": "step", "id": step, "status": status, "data": data})


def result_id(query: Query, sep: str) -> str:
    """화면이 보낸 질문 id. 없으면 CSV 와 같은 해시. 비슷한 다른 질문과 섞지 않는다."""
    given = str((query.question or {}).get("id") or "").strip()
    if given:
        return given
    from .categories import question_id

    labels = [str((node or {}).get("label") or "").strip() for node in (query.main, query.sub)]
    category = sep.join(label for label in labels if label)
    return question_id(category, query.situation())


def _category_label(query: Query, sep: str) -> str:
    labels = [str((node or {}).get("label") or "").strip() for node in (query.main, query.sub)]
    return sep.join(label for label in labels if label)


def _as_draft(raw):
    if raw is None:
        return None
    return raw.as_draft() if hasattr(raw, "as_draft") else raw


def draft_failure_code(exc: BaseException) -> Optional[str]:
    """모델 서비스가 거절·단절하면 LLM_FAILED. 응답 모양이 템플릿이 아니면 TEMPLATE_FAILED."""
    try:
        from openai import APIError
    except ImportError:
        APIError = None
    if APIError is not None and isinstance(exc, APIError):
        return "LLM_FAILED"
    if type(exc).__name__ in {"OutputParserException", "ValidationError"}:
        return "TEMPLATE_FAILED"
    return None


async def write_guide(llm, query: Query, doc: PrecedentDoc) -> Optional[CaseGuide]:
    """카드 한 장. 검증에 걸리면 그 한 장만 한 번 더 쓴다."""
    case_llm = llm.with_structured_output(CaseTemplate)

    async def once(note: str = ""):
        try:
            return await case_llm.ainvoke([
                ("system", prompts.TEMPLATE_SYSTEM + note),
                ("user", prompts.template_user(query, doc)),
            ])
        except PipelineError:
            raise
        except Exception as exc:
            log.exception("LLM 호출 실패")
            code = draft_failure_code(exc)
            if code == "TEMPLATE_FAILED":
                return None
            if code:
                raise PipelineError(code) from exc
            raise

    draft = _as_draft(await once())
    if draft is None:
        return None
    source = doc.source_text()
    draft = scrub_grounded_numbers(draft, source)
    issues = verify_case(draft, source)
    if is_blocking(issues):
        again = _as_draft(await once(prompts.retry_note(issues)))
        if again:
            draft = scrub_grounded_numbers(again, source)
            issues = verify_case(draft, source)
    return CaseGuide(**draft.model_dump(), precedent_id=doc.id, blocked=is_blocking(issues), issues=issues)


def _remember(cache, qid: str, **fields) -> None:
    if cache is None:
        return
    try:
        cache.remember(qid, **fields)
    except Exception:
        log.exception("chroma 저장 실패")


def build_graph(repo: LawRepository, llm, cfg: Settings = default_settings, checkpointer=None, cache=None):
    """repo·llm 을 바깥에서 넣어 줍니다 → 테스트에서는 가짜(Fake)를 넣어 네트워크 없이 검증."""

    async def keywords(s: State):
        _emit(s, "keywords", "run")
        q = Query(**s["query"])
        terms = q.selection_queries(cfg.category_sep)
        if not terms:
            raise PipelineError("EMPTY_QUERY")
        _emit(s, "keywords", "done", terms=terms)
        return {"terms": terms}

    async def search(s: State):
        _emit(s, "search", "run")
        terms, total, rows, matched = s["terms"], 0, [], ""
        for query in terms:                          # 선택 문장 → 0건이면 구어를 뺀 단어
            total, rows = await repo.search_precedents(query, cfg.search_court, cfg.search_display)
            matched = query
            if rows:
                break
        # 결과는 최신순 → 질문 단어가 사건명에 많이 든 순 (추후 임베딩 재정렬로 교체할 자리)
        question = Query(**s["query"]).situation()
        needles = [t for t in question.replace(",", " ").split() if len(t) >= 2]
        rank = lambda p: -sum(t in f"{p.name} {p.title}" for t in needles)
        cands = sorted(rows, key=rank)[: cfg.max_cases * 2]   # 본문 없는 판례 대비 2배수 후보
        _emit(s, "search", "done", total=total, candidates=len(cands), matched=matched)
        if not cands:
            _send(s, {"type": "done", "status": "no_result"})
        return {"candidates": [c.model_dump() for c in cands], "total": total, "matched": matched}

    async def fetch(s: State):
        _emit(s, "fetch", "run")
        got = await asyncio.gather(*(repo.get_precedent(c["id"]) for c in s["candidates"]))
        docs = [d for d in got if d][: cfg.max_cases]
        if not docs:
            raise PipelineError("NO_READABLE_PRECEDENT")
        headers = [d.model_dump(include={"id", "court", "date", "no", "name", "title", "url"}) for d in docs]
        _send(s, {"type": "precedents", "items": headers})
        q = Query(**s["query"])
        _remember(
            cache, result_id(q, cfg.category_sep),
            category=_category_label(q, cfg.category_sep), question=q.situation(),
            queries=list(s.get("terms") or []), matched=s.get("matched") or "",
            total=int(s.get("total") or 0), candidates=len(s.get("candidates") or []),
            precedents=headers, sources=[d.model_dump() for d in docs],
        )
        _emit(s, "fetch", "done", read=len(docs))
        return {"docs": [d.model_dump() for d in docs]}

    async def template(s: State):
        _emit(s, "template", "run")
        q = Query(**s["query"])
        docs = [PrecedentDoc(**d) for d in s["docs"]]
        idx = int(s.get("case_index") or 0)
        if idx < 0 or idx >= len(docs):
            raise PipelineError("NO_READABLE_PRECEDENT")
        guide = await write_guide(llm, q, docs[idx])
        if guide is None:
            raise PipelineError("TEMPLATE_FAILED")
        drafts: list[Optional[dict]] = [None] * len(docs)
        drafts[idx] = guide.model_dump()
        _emit(s, "template", "done", done=1)
        return {"drafts": drafts}

    async def verify(s: State):
        _emit(s, "verify", "run")
        q = Query(**s["query"])
        passed = blocked = 0
        guides = list((cache.get_result(result_id(q, cfg.category_sep)) or {}).get("guides") or []) if cache else []
        for i, raw in enumerate(s.get("drafts") or []):
            if not raw:
                continue
            guide = CaseGuide(**raw)
            passed, blocked = passed + (not guide.blocked), blocked + bool(guide.blocked)
            while len(guides) <= i:
                guides.append(None)
            guides[i] = guide.model_dump(exclude_none=True)
            _send(s, {"type": "case", "index": i, "case": guides[i]})
        if any(guides):
            _remember(cache, result_id(q, cfg.category_sep), guides=guides)
        _emit(s, "verify", "done", passed=passed, blocked=blocked)
        n = sum(1 for g in guides if g) if cache else passed + blocked
        _send(s, {"type": "done", "status": "ready", "count": n})
        return {}

    nodes = {"keywords": keywords, "search": search, "fetch": fetch, "template": template, "verify": verify}
    g = StateGraph(State)
    for name in STEPS:
        g.add_node(name, nodes[name])
    g.add_edge(START, "keywords")
    g.add_edge("keywords", "search")
    g.add_conditional_edges("search", lambda s: "fetch" if s.get("candidates") else END)
    g.add_edge("fetch", "template")
    g.add_edge("template", "verify")
    g.add_edge("verify", END)
    return g.compile(checkpointer=checkpointer)


def _found_events(hit: dict) -> list[dict]:
    precedents = hit.get("precedents") or []
    return [
        {"type": "step", "id": "keywords", "status": "done", "data": {"terms": hit.get("queries") or []}},
        {"type": "step", "id": "search", "status": "done", "data": {
            "total": hit.get("total") or 0,
            "candidates": hit.get("candidates") if hit.get("candidates") is not None else len(precedents),
            "matched": hit.get("matched") or ""}},
        {"type": "precedents", "items": precedents},
        {"type": "step", "id": "fetch", "status": "done", "data": {"read": len(hit.get("sources") or [])}},
    ]


def _replay(hit: dict, index: int) -> list[dict]:
    guides = hit.get("guides") or []
    guide = guides[index]
    filled = sum(1 for g in guides if g)
    return _found_events(hit) + [
        {"type": "step", "id": "template", "status": "done", "data": {"done": 1}},
        {"type": "case", "index": index, "case": guide},
        {"type": "step", "id": "verify", "status": "done",
         "data": {"passed": 0 if guide.get("blocked") else 1, "blocked": 1 if guide.get("blocked") else 0}},
        {"type": "done", "status": "ready", "count": filled},
    ]


async def _from_cache(cache, llm, query: Query, case_index: int, sep: str) -> Optional[list]:
    """저장된 원문이 있으면 그 카드만 돌려준다. 없으면 None → 검색부터."""
    if cache is None:
        return None
    try:
        hit = cache.get_result(result_id(query, sep))
    except Exception:
        log.exception("chroma 조회 실패")
        return None
    sources = (hit or {}).get("sources") or []
    if not sources:
        return None
    if case_index < 0 or case_index >= len(sources):
        return [{"type": "error", "code": "NO_READABLE_PRECEDENT", "step": "fetch", "retryable": False}]
    guides = list(hit.get("guides") or [])
    while len(guides) <= case_index:
        guides.append(None)
    stored = guides[case_index]
    # 규칙이 바뀌어 숨김이 풀리면 모델을 다시 부르지 않고 그 카드를 다듬어 연다.
    if stored and stored.get("blocked"):
        source = PrecedentDoc(**sources[case_index]).source_text()
        try:
            polished = scrub_grounded_numbers(CaseGuide(**stored), source)
            issues = verify_case(polished, source)
        except Exception:
            log.exception("저장 카드 재검증 실패")
            polished, issues = None, ["UNMASKED_ITEM"]
        if polished is not None and not is_blocking(issues):
            opened = CaseGuide(
                **polished.model_dump(),
                precedent_id=stored.get("precedent_id") or "",
                blocked=False,
                issues=issues,
            )
            guides[case_index] = opened.model_dump(exclude_none=True)
            hit = cache.remember(result_id(query, sep), guides=guides)
    stored = guides[case_index]
    # 자리는 없고 숨기지도 않은 카드는 다시 쓴다.
    if stored and not stored.get("blocked") and not has_real_slots(stored):
        guides[case_index] = None
    if not guides[case_index]:
        if llm is None:
            return None
        try:
            guide = await write_guide(llm, query, PrecedentDoc(**sources[case_index]))
        except PipelineError as exc:
            return _found_events(hit) + [
                {"type": "step", "id": "template", "status": "error"},
                {"type": "error", "code": exc.code, "step": "template", "retryable": True},
            ]
        if guide is None:
            return _found_events(hit) + [
                {"type": "step", "id": "template", "status": "error"},
                {"type": "error", "code": "TEMPLATE_FAILED", "step": "template", "retryable": True},
            ]
        guides[case_index] = guide.model_dump(exclude_none=True)
        hit = cache.remember(result_id(query, sep), guides=guides)
    return _replay(hit, case_index)


def _can_resume(graph, thread_id: str) -> bool:
    """체크포인트에 이어서 실행할 단계가 있을 때만 None 입력을 쓴다."""
    try:
        snap = graph.get_state({"configurable": {"thread_id": thread_id}})
    except Exception:
        log.exception("체크포인트 조회 실패")
        return False
    return bool(getattr(snap, "next", None))


async def stream_events(
    graph, query: Query, run_id: Optional[str] = None, *,
    cache=None, llm=None, case_index: int = 0, cfg: Settings = default_settings,
) -> AsyncIterator[dict]:
    """그래프 실행 → 화면 이벤트. run_id 가 오면 그 실행의 '실패한 단계부터' 이어서 실행."""
    resume = run_id is not None
    run_id = run_id or uuid.uuid4().hex
    yield {"type": "run", "id": run_id, "resume": resume}
    if query.type != "preset":                       # 채팅 입력은 다음 단계에서 지원
        yield {"type": "error", "code": "NOT_SUPPORTED", "retryable": False}
        return
    cached = await _from_cache(cache, llm, query, case_index, cfg.category_sep)
    if cached is not None:
        for ev in cached:
            yield ev
        return
    if resume and not _can_resume(graph, run_id):
        resume = False                               # 저장본도 체크포인트도 없으면 처음부터. 빈 입력은 INTERNAL
    queue: asyncio.Queue = asyncio.Queue()
    _sinks[run_id] = queue.put_nowait
    thread = {"configurable": {"thread_id": run_id}}
    payload = None if resume else {"query": query.model_dump(), "run_id": run_id, "case_index": case_index}

    async def drive() -> None:
        try:
            await graph.ainvoke(payload, thread)
        except (LawMCPError, PipelineError) as e:
            queue.put_nowait({"type": "_fail", "code": e.code})
        except Exception:
            log.exception("파이프라인 오류")
            queue.put_nowait({"type": "_fail", "code": "INTERNAL"})
        finally:
            queue.put_nowait(_DONE)

    task = asyncio.create_task(drive())
    current = None
    try:
        while True:
            ev = await queue.get()
            if ev is _DONE:
                break
            if ev.get("type") == "_fail":
                step = current or STEPS[0]
                yield {"type": "step", "id": step, "status": "error"}
                yield {"type": "error", "code": ev["code"], "step": step, "retryable": True}
                continue
            if ev.get("type") == "step" and ev.get("status") == "run":
                current = ev["id"]
            yield ev
    finally:
        _sinks.pop(run_id, None)
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
