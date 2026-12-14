"""핵심 규칙 테스트 — 네트워크·API 키 없이 돌아갑니다.   실행: pytest -q
가짜(Fake) 법제처·LLM 을 넣어 '그래프 흐름 / 재시도 / 검증 / 어댑터 / CSV' 를 확인합니다."""
import asyncio
import json
import os

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver

from legal_poc.categories import load_categories
from legal_poc.contracts import CaseDraft, Item, Precedent, PrecedentDoc, Query, Segment
from legal_poc.graph import Keywords, build_graph, stream_events
from legal_poc.law_mcp import LawMCPClient, LawMCPError, LawRepository, fmt_date, split_name
from legal_poc.verify import is_blocking, verify_case

SOURCE = "피고는 2015. 7. 29.경 원고에게 2015. 8. 10.부터 2015. 8. 28.까지 조사하겠다는 사전통지를 하였다. 서울세관장 합계 9,988,117,640원"
T, S = (lambda t: Segment(text=t)), (lambda slot, m, o: Segment(slot=slot, masked=m, original=o))


def good_draft() -> CaseDraft:
    return CaseDraft(match_reason="조사기간 이후 조사의 적법성이 쟁점입니다.", items=[
        Item(key="facts", segments=[S("날짜", "20XX년 7월 말", "2015. 7. 29."), T(" "), S("기관", "관할 세관장", "서울세관장"), T("으로부터 통지를 받았습니다.")]),
        Item(key="numbers", segments=[T("관세 "), S("금액", "약 OO억 원", "9,988,117,640원"), T("이 부과됐습니다.")]),
        Item(key="outcome", segments=[S("기관", "관할 세관장", "서울세관장"), T("의 처분을 취소받고 싶습니다.")]),
    ])


# ── 검증 ────────────────────────────────────────────────────────────────
def test_verify_passes_grounded_draft():
    assert not is_blocking(verify_case(good_draft(), SOURCE))


@pytest.mark.parametrize("mutate, code", [
    (lambda d: setattr(d.items[0].segments[0], "original", "2016. 1. 1."), "UNGROUNDED"),          # 지어낸 원래 값
    (lambda d: d.items[1].segments.append(T(" 조사기간은 45일입니다.")), "NUMBER_UNGROUNDED"),     # 판결문에 없는 숫자
    (lambda d: setattr(d.items[0].segments[2], "masked", "서울세관장"), "NOT_MASKED"),              # 안 가림
    (lambda d: d.items[2].segments.append(T(" 연락처 010-1234-5678")), "PII_LEFT"),                 # 개인정보
    (lambda d: d.items.pop(), "MISSING_ITEM"),                                                       # 항목 누락
])
def test_verify_blocks(mutate, code):
    d = good_draft(); mutate(d)
    issues = verify_case(d, SOURCE)
    assert is_blocking(issues) and any(i.startswith(code) for i in issues), issues


def test_null_original_is_allowed():
    d = good_draft(); d.items[1].segments[1].original = None          # 판결문에 없는 값 → null 은 정상
    assert not is_blocking(verify_case(d, SOURCE))


def test_mixed_segment_keeps_the_sentence_and_numbers_do_not_glue():
    item = Item.model_validate({
        "key": "facts",
        "segments": [{"text": "통지는 ", "slot": "날짜", "masked": "말일", "original": "21.", "extra": 1}],
    })
    assert item.segments[0].text == "통지는 " and item.segments[1].slot == "날짜"
    draft = good_draft()
    draft.items[0].segments = [
        Segment(slot="날짜", masked="말일", original="21."),
        Segment(text="2021. 에 통지했습니다."),
    ]
    issues = verify_case(draft, "2021. 11. 21. 통지 " + SOURCE)
    assert not any(i.startswith("NUMBER_UNGROUNDED") and "21.2021" in i for i in issues), issues


def test_date_is_not_a_case_number_and_sentence_splits_into_a_toggle():
    from legal_poc.contracts import CaseTemplate, Mask, Sentence
    from legal_poc.verify import CASE_NO

    assert CASE_NO.search("2024두46736")
    assert not CASE_NO.search("2021년 11월 21일 통지")
    draft = CaseTemplate(
        match_reason="쟁점",
        facts=[Sentence(sentence="피고는 2015. 7. 29.경 통지하였다.", masks=[
            Mask(slot="날짜", masked="20XX년 7월 말", original="2015. 7. 29."),
        ])],
        numbers=[Sentence(sentence="합계 9,988,117,640원이다.", masks=[
            Mask(slot="금액", masked="약 9,988,117,640원", original="9,988,117,640원"),
        ])],
        outcome=[Sentence(sentence="서울세관장의 처분을 취소받고 싶습니다.", masks=[
            Mask(slot="기관", masked="관할 세관장", original="서울세관장"),
        ])],
    ).as_draft()
    shown = "".join(
        (seg.masked if seg.slot else seg.text) or ""
        for item in draft.items for seg in item.segments
    )
    assert "2015. 7. 29." not in shown and "약 OO원" in shown and "관할 세관장" in shown
    assert not is_blocking(verify_case(draft, SOURCE))


def test_leftover_source_numbers_are_scrubbed_and_a_plain_outcome_can_show():
    from legal_poc.verify import scrub_grounded_numbers

    draft = good_draft()
    draft.items[0].segments.append(T(" 2019 사업연도 20,000주."))
    draft.items[2].segments = [T("처분을 취소받고 싶습니다.")]
    cleaned = scrub_grounded_numbers(draft, SOURCE + " 2019 20,000")
    shown = "".join((s.masked if s.slot else s.text) or "" for it in cleaned.items for s in it.segments)
    assert "2019" not in shown and "20,000" not in shown
    assert not is_blocking(verify_case(cleaned, SOURCE + " 2019 20,000"))


def test_retry_note_says_what_to_fix():
    from legal_poc.prompts import retry_note
    note = retry_note(["NOT_MASKED:numbers:금액", "CASE_NO_LEFT"])
    assert "약 OO억 원" in note and "사건번호" in note


def test_null_word_is_not_a_slot_and_blocks_the_card():
    seg = Segment(text="원고는 1999년 6월 3일 설립되었습니다.", slot="null", masked="null")
    assert seg.slot is None and seg.masked is None and "1999" in (seg.text or "")
    draft = CaseDraft(match_reason="쟁점", items=[
        Item(key=key, segments=[Segment(text="통지를 받았습니다.", slot="null")])
        for key in ("facts", "numbers", "outcome")
    ])
    issues = verify_case(draft, SOURCE)
    assert is_blocking(issues) and any(i.startswith("NO_SLOT") for i in issues), issues


def test_null_slot_draft_is_rewritten_once():
    class Once:
        def __init__(self):
            self.n = 0

        def with_structured_output(self, schema):
            outer = self

            class Runner:
                async def ainvoke(self, messages):
                    outer.n += 1
                    if outer.n == 1:
                        return CaseDraft(match_reason="쟁점", items=[
                            Item(key=key, segments=[Segment(text="통지를 받았습니다.", slot="null")])
                            for key in ("facts", "numbers", "outcome")
                        ])
                    return good_draft()
            return Runner()

    from legal_poc.graph import write_guide

    llm = Once()
    doc = PrecedentDoc(id="1", court="대법원", date="2025. 4. 24.", no="2022두1", name="n", title="t", summary=SOURCE)
    q = Query(type="preset", question={"id": "q1", "text": "세무조사 통지를 받았어요"})
    guide = asyncio.run(write_guide(llm, q, doc))
    assert llm.n == 2 and guide is not None and not guide.blocked
    assert any(seg.slot and seg.masked for item in guide.items for seg in item.segments)


# ── 어댑터 · 통신 ───────────────────────────────────────────────────────
def test_adapter_formats():
    assert fmt_date("20250424") == "2025. 4. 24."
    assert split_name("관세등부과처분취소[조사기간 사건]") == ("관세등부과처분취소", "조사기간 사건")


def _client(handler) -> LawMCPClient:
    return LawMCPClient(url="http://mcp.test", retries=1, http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def test_client_parses_text_and_sse_and_errors():
    body = {"결과": [{"prec_id": "605933", "사건번호": "2022두45647", "사건명": "관세등부과처분취소[조사 사건]", "선고일자": "20250424", "법원명": "대법원"}], "총건수": "38"}
    rpc = {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": json.dumps(body, ensure_ascii=False)}]}}
    sse = lambda r: httpx.Response(200, headers={"content-type": "text/event-stream"}, text=f"event: message\ndata: {json.dumps(rpc)}\n\n")
    total, rows = asyncio.run(LawRepository(_client(sse)).search_precedents("세무조사", "대법원", 5))
    assert total == 38 and rows[0] == Precedent(id="605933", court="대법원", date="2025. 4. 24.", no="2022두45647", name="관세등부과처분취소", title="조사 사건")
    tool_err = lambda r: httpx.Response(200, json={"result": {"isError": True, "content": [{"type": "text", "text": "bad"}]}})
    with pytest.raises(LawMCPError) as e:
        asyncio.run(_client(tool_err).call("x", {}))
    assert e.value.code == "LAW_MCP_TOOL"


def test_unreadable_precedent_is_skipped():
    empty = lambda r: httpx.Response(200, json={"result": {"content": [{"type": "text", "text": json.dumps({"prec_id": "1", "사건명": "x"})}]}})
    assert asyncio.run(LawRepository(_client(empty)).get_precedent("1")) is None


# ── CSV ─────────────────────────────────────────────────────────────────
def test_categories_from_csv(tmp_path):
    p = tmp_path / "q.csv"
    p.write_text("﻿category,question \n형사,경찰 조사를 받게 됐어요\n기업 - 조세·관세,세무조사 통지를 받았어요\n기업 - 금융,보험 설명을 못 들었어요\n", encoding="utf-8")
    tree = load_categories(str(p))
    assert [c["label"] for c in tree] == ["형사", "기업"]
    assert tree[0]["questions"][0]["text"] == "경찰 조사를 받게 됐어요" and tree[0]["subs"] == []
    assert [s["label"] for s in tree[1]["subs"]] == ["조세·관세", "금융"]


def test_placeholder_key_does_not_hide_dotenv(tmp_path, monkeypatch):
    from legal_poc.settings import apply_env_file

    env = tmp_path / ".env"
    env.write_text('OPENAI_API_KEY="sk-file-key"\n', encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-local-screen-only")
    apply_env_file(str(env))
    assert os.environ["OPENAI_API_KEY"] == "sk-file-key"


def test_real_shell_key_still_wins_over_dotenv(tmp_path, monkeypatch):
    from legal_poc.settings import apply_env_file

    env = tmp_path / ".env"
    env.write_text("OPENAI_API_KEY=sk-from-file\n", encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-shell")
    apply_env_file(str(env))
    assert os.environ["OPENAI_API_KEY"] == "sk-from-shell"


def test_env_example_covers_settings():
    import re
    from pathlib import Path

    source = Path("legal_poc/settings.py").read_text(encoding="utf-8")
    names = set(re.findall(r'_env\("([A-Z0-9_]+)"', source))
    names.add("OPENAI_API_KEY")
    example = Path(".env.example").read_text(encoding="utf-8")
    missing = sorted(name for name in names if name not in example)
    assert not missing, missing
    assert "OPEN_API_KEY=" not in example


# ── 그래프: 정상 흐름 + '실패한 단계부터' 재시도 ─────────────────────────
class FakeRepo:
    def __init__(self, fail_first=False):
        self.fail_first, self.calls = fail_first, 0

    async def search_precedents(self, query, court, display):
        self.queries = getattr(self, "queries", [])
        self.queries.append(query)
        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise LawMCPError("LAW_MCP_TIMEOUT")
        return 38, [Precedent(id=str(i), court="대법원", date="2025. 4. 24.", no=f"2022두{i}", name="관세등부과처분취소", title="세무조사") for i in range(3)]

    async def get_precedent(self, pid):
        return PrecedentDoc(id=pid, court="대법원", date="2025. 4. 24.", no=f"2022두{pid}", name="n", title="t", summary=SOURCE)


class FakeLLM:
    def __init__(self):
        self.calls = {"Keywords": 0, "CaseDraft": 0}

    def with_structured_output(self, schema):
        llm = self

        class Runner:
            async def ainvoke(self, messages):
                name = "Keywords" if schema.__name__ == "Keywords" else "CaseDraft"
                llm.calls[name] += 1
                return Keywords(terms=["세무조사", "사전통지"]) if name == "Keywords" else good_draft()
        return Runner()


async def _collect(graph, query, run_id=None):
    return [e async for e in stream_events(graph, query, run_id)]


def test_graph_streams_and_resumes_from_failed_step():
    repo, llm = FakeRepo(fail_first=True), FakeLLM()
    graph = build_graph(repo, llm, checkpointer=MemorySaver())
    q = Query(type="preset", main={"id": "기업", "label": "기업"}, sub={"id": "기업/조세·관세", "label": "조세·관세"},
              question={"id": "q1", "text": "세무조사 통지를 받았어요"})

    first = asyncio.run(_collect(graph, q))
    err = first[-1]
    assert err == {"type": "error", "code": "LAW_MCP_TIMEOUT", "step": "search", "retryable": True}

    again = asyncio.run(_collect(graph, q, run_id=first[0]["id"]))
    types = [e["type"] for e in again]
    cases = [e for e in again if e["type"] == "case"]
    assert len(cases) == 1 and cases[0]["index"] == 0
    assert again[-1] == {"type": "done", "status": "ready", "count": 1}
    assert not [e for e in again if e.get("type") == "step" and e.get("id") == "keywords"]
    assert llm.calls["Keywords"] == 0                       # 예시 질문의 검색어는 모델이 만들지 않음
    assert all(not e["case"]["blocked"] for e in again if e["type"] == "case")


def test_chat_input_not_supported_yet():
    graph = build_graph(FakeRepo(), FakeLLM())
    ev = asyncio.run(_collect(graph, Query(type="free", text="회사가 그만두래요")))
    assert ev[-1]["code"] == "NOT_SUPPORTED"
