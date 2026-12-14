"""선택 → 검색어 → 사건정리 → 비식별. 네트워크·API 키 없이 도는 P0/P1.

실행: PYTHONPATH=. pytest -q tests/test_flow.py tests/test_core.py tests/test_catalog.py
"""
import asyncio
from pathlib import Path

from langgraph.checkpoint.memory import MemorySaver

from legal_poc.categories import load_categories
from legal_poc.contracts import Query, content_query
from legal_poc.graph import build_graph, stream_events
from legal_poc.law_mcp import Precedent, PrecedentDoc
from legal_poc.settings import Settings
from legal_poc.verify import PII_PATTERNS
from tests.test_core import SOURCE, FakeLLM, good_draft

KEYWORD = "기업 - 조세·관세, 세무조사 통지를 받았어요"
QUESTION = "세무조사 통지를 받았어요"


def preset(text=QUESTION, sub="조세·관세"):
    return Query(
        type="preset",
        main={"id": "기업", "label": "기업"},
        sub={"id": f"기업/{sub}", "label": sub} if sub else None,
        question={"id": "q", "text": text},
    )


class RecordingRepo:
    def __init__(self, empty_first=0, readable=True):
        self.queries = []
        self.empty_first = empty_first
        self.readable = readable

    async def search_precedents(self, query, court, display):
        self.queries.append((query, court, display))
        if len(self.queries) <= self.empty_first:
            return 0, []
        return 4, [Precedent(id="1", court="대법원", date="2025. 4. 24.", no="2022두45647",
                             name="관세등부과처분취소", title="세무조사 통지")]

    async def get_precedent(self, pid):
        if not self.readable:
            return None
        return PrecedentDoc(id=pid, court="대법원", date="2025. 4. 24.", no="2022두45647",
                            name="관세등부과처분취소", title="세무조사 통지", summary=SOURCE)


def _run(repo, query, llm=None):
    graph = build_graph(repo, llm or FakeLLM())
    return asyncio.run(_collect(graph, query)), repo


async def _collect(graph, query, run_id=None):
    return [e async for e in stream_events(graph, query, run_id)]


def _done_terms(events):
    for e in events:
        if e.get("type") == "step" and e.get("id") == "keywords" and e.get("status") == "done":
            return e["data"]["terms"]
    return None


def _matched(events):
    for e in events:
        if e.get("type") == "step" and e.get("id") == "search" and e.get("status") == "done":
            return e["data"].get("matched")
    return None


def screen_text(segments, masked: bool) -> str:
    """index.html 의 textOf 와 같다. ON 은 masked, OFF 는 original. 없는 원문은 화면 문구로 채운다."""
    parts = []
    for seg in segments:
        slot = (seg.get("slot") or "").strip().lower()
        if slot in {"", "null", "none", "nil", "없음", "n/a", "na"} or not seg.get("masked"):
            parts.append(seg.get("text") or "")
        elif masked:
            parts.append(seg.get("masked") or "")
        else:
            parts.append(seg.get("original") or "판결문에 없음")
    return "".join(parts)


# ── P0 ────────────────────────────────────────────────────────────────
def test_p0_selection_keyword_matches_category_and_question():
    queries = preset().selection_queries()
    assert queries[0] == KEYWORD
    assert "세무조사" in queries[1] and "통지" in queries[1]
    assert "받았어요" not in queries[1]
    other = preset(text="관세가 잘못 부과된 것 같아요")
    assert other.selection_queries()[0] != KEYWORD
    assert "관세가 잘못 부과된 것 같아요" in other.selection_queries()[0]
    assert other.selection_queries()[1] != queries[1]


def test_p0_search_receives_selection_not_a_fixed_phrase():
    events, repo = _run(RecordingRepo(), preset())
    assert repo.queries == [(KEYWORD, "대법원", 20)]
    assert _done_terms(events) == [KEYWORD, content_query(QUESTION)]
    assert _matched(events) == KEYWORD
    assert events[-1] == {"type": "done", "status": "ready", "count": 1}
    cases = [e["case"] for e in events if e["type"] == "case"]
    assert cases and cases[0]["precedent_id"] == "1"
    assert {item["key"] for item in cases[0]["items"]} == {"facts", "numbers", "outcome"}


def test_p0_keyword_step_does_not_call_the_model():
    llm = FakeLLM()
    _run(RecordingRepo(), preset(), llm)
    assert llm.calls["Keywords"] == 0
    assert llm.calls["CaseDraft"] == 1


def test_p0_retry_without_checkpoint_starts_over():
    graph = build_graph(RecordingRepo(), FakeLLM(), checkpointer=MemorySaver())
    events = asyncio.run(_collect(graph, preset(), "missing-run"))
    assert events[-1] == {"type": "done", "status": "ready", "count": 1}
    assert not any(e.get("code") == "INTERNAL" for e in events)
    assert _matched(events) == KEYWORD


def test_p0_error_title_follows_the_failed_step():
    html = Path("static/index.html").read_text(encoding="utf-8")
    assert "const title = late ? K.errorTitle" in html
    assert "late || p0" not in html


def test_p0_empty_question_stops_before_search():
    events, repo = _run(RecordingRepo(), preset(text="  "))
    assert repo.queries == []
    assert events[-1]["code"] == "EMPTY_QUERY"
    assert events[-1]["step"] == "keywords"


# ── P1 ────────────────────────────────────────────────────────────────
def test_p1_csv_row_is_the_search_query():
    tree = load_categories("data/questions.csv")
    main = next(c for c in tree if c["label"] == "기업")
    sub = next(s for s in main["subs"] if s["label"] == "조세·관세")
    question = next(q for q in sub["questions"] if q["text"] == QUESTION)
    query = Query(type="preset", main={"id": main["id"], "label": main["label"]},
                  sub={"id": sub["id"], "label": sub["label"]}, question=question)
    events, repo = _run(RecordingRepo(), query)
    assert repo.queries[0][0] == KEYWORD
    assert _done_terms(events)[0] == KEYWORD


def test_p1_category_without_sub_uses_main_only():
    text = "경찰 조사를 받게 됐는데 어떻게 진술해야 하나요"
    query = Query(type="preset", main={"id": "형사", "label": "형사"}, question={"id": "c", "text": text})
    assert query.selection_queries()[0] == f"형사, {text}"
    assert "경찰" in query.selection_queries()[1] and "조사" in query.selection_queries()[1]
    assert "어떻게" not in query.selection_queries()[1]


def test_p1_zero_hits_on_full_keyword_retries_question_only():
    events, repo = _run(RecordingRepo(empty_first=1), preset())
    short = content_query(QUESTION)
    assert [q for q, _, _ in repo.queries] == [KEYWORD, short]
    assert _matched(events) == short
    assert events[-1]["type"] == "done"


def test_p1_court_count_and_separator_come_from_settings():
    cfg = Settings(category_sep=" / ", search_court="특허법원", search_display=4)
    repo = RecordingRepo()
    graph = build_graph(repo, FakeLLM(), cfg=cfg)
    asyncio.run(_collect(graph, preset()))
    assert repo.queries == [(f"기업 / 조세·관세, {QUESTION}", "특허법원", 4)]


def test_p0_rejected_model_is_not_a_template_shape_error():
    class Rejected(FakeLLM):
        def with_structured_output(self, schema):
            parent = super().with_structured_output(schema)

            class Runner:
                async def ainvoke(self, messages):
                    if schema.__name__ != "Keywords":
                        from tests.test_catalog import _rejected_key
                        raise _rejected_key()
                    return await parent.ainvoke(messages)
            return Runner()

    events, repo = _run(RecordingRepo(), preset(), Rejected())
    assert repo.queries and any(e["type"] == "precedents" for e in events)
    assert events[-1] == {"type": "error", "code": "LLM_FAILED", "step": "template", "retryable": True}


def test_p1_unusable_template_shape_stays_template_failed():
    class BadShape(FakeLLM):
        def with_structured_output(self, schema):
            class ValidationError(Exception):
                pass

            class Runner:
                async def ainvoke(self, messages):
                    raise ValidationError("not a template")
            return Runner()

    events, _ = _run(RecordingRepo(), preset(), BadShape())
    assert events[-1]["code"] == "TEMPLATE_FAILED" and events[-1]["step"] == "template"


def test_p0_case_has_both_wordings_for_the_toggle():
    events, _ = _run(RecordingRepo(), preset())
    case = next(e["case"] for e in events if e["type"] == "case")
    segments = case["items"][0]["segments"]
    on, off = screen_text(segments, True), screen_text(segments, False)
    assert "20XX년 7월 말" in on and "2015" not in on
    assert "2015. 7. 29." in off and "20XX" not in off
    assert on != off
    assert case["blocked"] is False


def test_p0_toggle_and_import_do_not_call_the_pipeline():
    html = Path("static/index.html").read_text(encoding="utf-8")
    assert 'store.set({ deid: true })' in html
    assert 'store.set({ deid: false })' in html
    assert "textOf(item.segments, true)" in html          # 가져가기는 항상 비식별본
    assert "deid: prev.deid" in html                       # 다음 카드를 만들어도 켜 둔 상태가 유지
    assert "const isSlot" in html                         # 글자 null 은 바꾼 자리로 세지 않음
    for pattern in PII_PATTERNS:
        assert pattern.pattern in html                     # 화면의 두 번째 검사와 서버 규칙이 같은 식


def test_p1_unreadable_precedent_is_an_error_not_a_made_up_case():
    events, repo = _run(RecordingRepo(readable=False), preset())
    assert repo.queries and events[-1]["code"] == "NO_READABLE_PRECEDENT"
    assert not [e for e in events if e["type"] == "case"]
