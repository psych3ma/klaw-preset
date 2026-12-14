"""FastAPI 서버 — 실행: uvicorn app:app --reload  →  http://localhost:8000
  GET  /api/categories  : CSV → 분야 트리
  POST /api/pipeline    : NDJSON 스트림 (한 줄 = 이벤트 1개)
  /                     : static/index.html"""
import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import MemorySaver

from legal_poc.catalog_store import open_store
from legal_poc.categories import load_categories
from legal_poc.contracts import PipelineRequest
from legal_poc.graph import build_graph, stream_events
from legal_poc.law_mcp import LawMCPClient, LawRepository
from legal_poc.settings import settings

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    client = LawMCPClient()
    llm = ChatOpenAI(model=settings.llm_model, temperature=0)
    store = open_store(settings.chroma_dir)
    try:
        store.sync(settings.category_csv)
    except FileNotFoundError:
        log.warning("질문 CSV 없음: %s", settings.category_csv)
    except Exception:
        log.exception("질문 색인 동기화 실패")
    app.state.store = store
    app.state.llm = llm
    # PoC: 메모리 체크포인트(서버 재시작 시 사라짐). 판례 결과 재사용은 Chroma 가 담당.
    app.state.graph = build_graph(LawRepository(client), llm, checkpointer=MemorySaver(), cache=store)
    yield
    await client.aclose()


app = FastAPI(lifespan=lifespan)


@app.get("/api/categories")
def categories():
    try:
        app.state.store.sync(settings.category_csv)   # 새로 넣은 행만 색인에 추가
        return load_categories()
    except FileNotFoundError:
        raise HTTPException(503, detail={"code": "CATEGORY_CSV_MISSING"})


@app.post("/api/pipeline")
async def pipeline(req: PipelineRequest):
    async def lines():
        async for ev in stream_events(
            app.state.graph, req.query, req.run_id,
            cache=app.state.store, llm=app.state.llm, case_index=req.case_index,
        ):
            yield json.dumps(ev, ensure_ascii=False) + "\n"
    return StreamingResponse(lines(), media_type="application/x-ndjson")


app.mount("/", StaticFiles(directory="static", html=True), name="static")   # API 라우트보다 아래에
