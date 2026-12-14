"""질문 CSV 색인과, 같은 예시 질문을 다시 눌렀을 때 API 를 건너뛰는지.

실행: PYTHONPATH=. pytest -q tests/test_catalog.py
"""
import asyncio
from pathlib import Path

from legal_poc.catalog_store import HashEmbedder, open_store
from legal_poc.contracts import Query
from legal_poc.graph import build_graph, stream_events
from langgraph.checkpoint.memory import MemorySaver
from tests.test_core import FakeLLM, FakeRepo


def _write(path: Path, rows: list[tuple]) -> None:
    lines = ["category,question,note"]
    for category, question, note in rows:
        lines.append(f"{category},{question},{note}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class CountingEmbedder(HashEmbedder):
    def __init__(self):
        self.batches = 0

    def embed_documents(self, texts):
        self.batches += 1
        return super().embed_documents(texts)


def test_csv_growth_embeds_only_new_or_changed_rows(tmp_path):
    csv_path = tmp_path / "questions.csv"
    embedder = CountingEmbedder()
    store = open_store(str(tmp_path / "chroma"), embedder)
    _write(csv_path, [("기업 - 조세·관세", "세무조사 통지를 받았어요", "세금")])

    first = store.sync(str(csv_path))
    assert first == {"added": 1, "removed": 0, "total": 1}
    assert embedder.batches == 1
    saved = store.questions().get(include=["metadatas"])["metadatas"][0]
    assert saved["category"] == "기업 - 조세·관세"
    assert saved["note"] == "세금"

    again = store.sync(str(csv_path))
    assert again["added"] == 0 and embedder.batches == 1

    _write(csv_path, [
        ("기업 - 조세·관세", "세무조사 통지를 받았어요", "세금"),
        ("형사", "경찰 조사를 받게 됐는데 어떻게 진술해야 하나요", "수사"),
    ])
    grown = store.sync(str(csv_path))
    assert grown["added"] == 1 and grown["total"] == 2 and embedder.batches == 2

    _write(csv_path, [("형사", "경찰 조사를 받게 됐는데 어떻게 진술해야 하나요", "수사")])
    shrunk = store.sync(str(csv_path))
    assert shrunk == {"added": 0, "removed": 1, "total": 1}
    assert embedder.batches == 2
    assert store.similar("진술", k=1)[0]["metadata"]["category"] == "형사"


def test_same_example_reuses_chroma_and_next_card_is_one_call(tmp_path):
    store = open_store(str(tmp_path / "chroma"), HashEmbedder())
    repo, llm = FakeRepo(), FakeLLM()
    graph = build_graph(repo, llm, checkpointer=MemorySaver(), cache=store)
    query = Query(
        type="preset",
        main={"id": "기업", "label": "기업"},
        sub={"id": "기업/조세·관세", "label": "조세·관세"},
        question={"id": "q1", "text": "세무조사 통지를 받았어요"},
    )

    async def collect(**kwargs):
        return [e async for e in stream_events(graph, query, cache=store, llm=llm, **kwargs)]

    first = asyncio.run(collect())
    assert [e for e in first if e["type"] == "case"][0]["index"] == 0
    assert repo.calls == 1 and llm.calls["CaseDraft"] == 1
    saved = store.get_result("q1")
    assert saved["precedents"][0]["no"] == "2022두0"
    assert saved["guides"][0]["precedent_id"] == "0"
    assert saved["sources"][0]["summary"]

    second = asyncio.run(collect())
    assert repo.calls == 1 and llm.calls["CaseDraft"] == 1
    assert second[-1] == {"type": "done", "status": "ready", "count": 1}

    third = asyncio.run(collect(case_index=1))
    assert repo.calls == 1 and llm.calls["CaseDraft"] == 2
    assert [e for e in third if e["type"] == "case"][0]["index"] == 1
    assert store.get_result("q1")["guides"][1]["precedent_id"] == "1"
    saved_guide = store.get_result("q1")["guides"][0]
    slot = next(seg for seg in saved_guide["items"][0]["segments"] if seg.get("slot"))
    assert slot["masked"] != slot["original"]
    assert "2015" in slot["original"] and "2015" not in slot["masked"]


def _rejected_key():
    import httpx
    from openai import AuthenticationError

    request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    response = httpx.Response(401, request=request)
    return AuthenticationError("rejected", response=response, body=None)


class _FailDraft(FakeLLM):
    def with_structured_output(self, schema):
        parent = super().with_structured_output(schema)

        class Runner:
            async def ainvoke(self, messages):
                if schema.__name__ != "Keywords":
                    raise _rejected_key()
                return await parent.ainvoke(messages)
        return Runner()


def test_stored_null_slot_card_is_rewritten(tmp_path):
    from tests.test_core import SOURCE

    store = open_store(str(tmp_path / "chroma"), HashEmbedder())
    repo, llm = FakeRepo(), FakeLLM()
    graph = build_graph(repo, llm, checkpointer=MemorySaver(), cache=store)
    query = Query(
        type="preset",
        main={"id": "기업", "label": "기업"},
        sub={"id": "기업/조세·관세", "label": "조세·관세"},
        question={"id": "q1", "text": "세무조사 통지를 받았어요"},
    )
    bad = {
        "precedent_id": "0", "blocked": False, "issues": [], "match_reason": "쟁점",
        "items": [
            {"key": key, "segments": [{"text": "통지를 받았습니다.", "slot": "null"}]}
            for key in ("facts", "numbers", "outcome")
        ],
    }
    store.remember("q1", sources=[{
        "id": "0", "court": "대법원", "date": "2025. 4. 24.", "no": "2022두0",
        "name": "n", "title": "t", "summary": SOURCE,
    }], precedents=[{"id": "0", "no": "2022두0"}], guides=[bad])

    events = asyncio.run(_collect_query(graph, store, llm, query))
    assert repo.calls == 0 and llm.calls["CaseDraft"] == 1
    case = next(e["case"] for e in events if e["type"] == "case")
    assert case["blocked"] is False
    assert any(seg.get("slot") and seg.get("masked") for item in case["items"] for seg in item["segments"])
    assert not any(seg.get("slot") == "null" for item in case["items"] for seg in item["segments"])


async def _collect_query(graph, store, llm, query):
    return [e async for e in stream_events(graph, query, cache=store, llm=llm)]


def test_failed_card_still_returns_the_found_precedents(tmp_path):
    store = open_store(str(tmp_path / "chroma"), HashEmbedder())
    repo, llm = FakeRepo(), _FailDraft()
    graph = build_graph(repo, llm, checkpointer=MemorySaver(), cache=store)
    query = Query(
        type="preset",
        main={"id": "기업", "label": "기업"},
        sub={"id": "기업/조세·관세", "label": "조세·관세"},
        question={"id": "q1", "text": "세무조사 통지를 받았어요"},
    )

    async def collect(run_id=None):
        return [e async for e in stream_events(graph, query, run_id, cache=store, llm=llm)]

    first = asyncio.run(collect())
    assert any(e["type"] == "precedents" and e["items"] for e in first)
    assert first[-1]["code"] == "LLM_FAILED" and first[-1]["step"] == "template"
    second = asyncio.run(collect())
    assert repo.calls == 1
    assert any(e["type"] == "precedents" and e["items"][0]["no"] == "2022두0" for e in second)
    assert not any(e["type"] == "case" for e in second)
    assert second[-1]["code"] == "LLM_FAILED" and second[-1]["step"] == "template"
    retried = asyncio.run(collect(second[0]["id"]))
    assert repo.calls == 1
    assert retried[-1] == {"type": "error", "code": "LLM_FAILED", "step": "template", "retryable": True}
    assert not any(e.get("code") == "INTERNAL" for e in retried)
