"""예시 질문 색인과 판례 결과 저장.

노트북 `_docs/CHROMA-DB_SIM.ipynb` 와 같은 축이다.
- 질문 컬렉션: 본문은 question, 메타데이터는 category 와 CSV 의 나머지 열
- 임베딩: text-embedding-3-small (키가 있을 때). 없으면 해시 벡터로 색인만 유지
- 결과 컬렉션: 사건번호·원문 발췌·비식별 카드. 조회는 질문 id 라 임베딩 호출이 없다

같은 예시 질문을 다시 누르면 법제처와 모델 대신 여기 기록을 돌려준다.
비슷한 문장끼리 카드를 섞지 않는다. 문장이 바뀌면 id 가 바뀌고, 그 질문은 처음 한 번만 다시 만든다.
"""
import hashlib
import json
import logging
import os
from typing import Optional

os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

import chromadb
from chromadb.config import Settings

from .categories import iter_question_rows
from .settings import PLACEHOLDER_KEY_PREFIX, settings as default_settings

log = logging.getLogger(__name__)

QUESTIONS = "csv_knowledge"       # 노트북 컬렉션 이름
RESULTS = "precedent_results"
_HASH = "hash-v1"
_DIM = 32


def hash_vec(text: str, dim: int = _DIM) -> list[float]:
    vals: list[float] = []
    block = hashlib.sha256(text.encode()).digest()
    while len(vals) < dim:
        block = hashlib.sha256(block).digest()
        vals.extend(b / 255.0 for b in block)
    return vals[:dim]


class HashEmbedder:
    """키 없이 색인 구조를 유지한다. 유사도 순위는 키가 생긴 뒤에만 의미가 있다."""

    name = _HASH

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [hash_vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return hash_vec(text)


class OpenAIEmbedder:
    def __init__(self, model: str):
        from langchain_openai import OpenAIEmbeddings

        self.name = model
        self._inner = OpenAIEmbeddings(model=model)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._inner.embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._inner.embed_query(text)


def default_embedder():
    key = os.getenv("OPENAI_API_KEY", "")
    if key and not key.startswith(PLACEHOLDER_KEY_PREFIX):
        return OpenAIEmbedder(default_settings.embedding_model)
    return HashEmbedder()


class CatalogStore:
    def __init__(self, path: str, embedder):
        self.embedder = embedder
        self.client = chromadb.PersistentClient(
            path=path, settings=Settings(anonymized_telemetry=False))

    def _open(self, name: str, embedder_name: str):
        try:
            col = self.client.get_collection(name)
        except Exception:
            col = None
        if col is not None and (col.metadata or {}).get("embedder") != embedder_name:
            self.client.delete_collection(name)
            col = None
        if col is None:
            col = self.client.create_collection(
                name, metadata={"hnsw:space": "cosine", "embedder": embedder_name})
        return col

    def questions(self):
        return self._open(QUESTIONS, self.embedder.name)

    def results(self):
        return self._open(RESULTS, _HASH)

    def sync(self, path: str) -> dict:
        """CSV 에 생긴 행만 임베딩한다. 빠진 행은 지운다. 그대로인 행은 다시 넣지 않는다."""
        rows = {r["id"]: r for r in iter_question_rows(path)}
        col = self.questions()
        got = col.get(include=["documents", "metadatas"])
        have = {
            i: (doc, meta or {})
            for i, doc, meta in zip(got.get("ids") or [], got.get("documents") or [], got.get("metadatas") or [])
        }
        stale = [i for i in have if i not in rows]
        fresh_ids, fresh_docs, fresh_meta = [], [], []
        for qid, row in rows.items():
            meta = _meta(row)
            prev = have.get(qid)
            if prev is None or prev[0] != row["question"] or prev[1] != meta:
                fresh_ids.append(qid)
                fresh_docs.append(row["question"])
                fresh_meta.append(meta)
        if stale:
            col.delete(ids=stale)
        if fresh_ids:
            col.upsert(
                ids=fresh_ids,
                documents=fresh_docs,
                metadatas=fresh_meta,
                embeddings=self.embedder.embed_documents(fresh_docs),
            )
        return {"added": len(fresh_ids), "removed": len(stale), "total": len(rows)}

    def similar(self, text: str, k: int = 3) -> list[dict]:
        """노트북과 같은 유사 질문 검색. 예시 칩의 재사용에는 쓰지 않는다."""
        if not text.strip():
            return []
        found = self.questions().query(
            query_embeddings=[self.embedder.embed_query(text)],
            n_results=k,
            include=["documents", "metadatas", "distances"],
        )
        out = []
        ids = (found.get("ids") or [[]])[0]
        docs = (found.get("documents") or [[]])[0]
        metas = (found.get("metadatas") or [[]])[0]
        dists = (found.get("distances") or [[]])[0]
        for qid, doc, meta, dist in zip(ids, docs, metas, dists):
            out.append({"id": qid, "question": doc, "metadata": meta or {}, "distance": dist})
        return out

    def get_result(self, qid: str) -> Optional[dict]:
        got = self.results().get(ids=[qid], include=["documents"])
        docs = got.get("documents") or []
        if not got.get("ids") or not docs or docs[0] is None:
            return None
        return json.loads(docs[0])

    def remember(self, qid: str, **fields) -> dict:
        current = self.get_result(qid) or {"guides": []}
        current.update(fields)
        doc = json.dumps(current, ensure_ascii=False)
        self.results().upsert(
            ids=[qid],
            documents=[doc],
            metadatas=[{
                "category": str(current.get("category") or ""),
                "question": str(current.get("question") or ""),
            }],
            embeddings=[hash_vec(qid)],
        )
        return current


def _meta(row: dict) -> dict:
    meta = {"category": row["category"], "question": row["question"]}
    for key, value in (row.get("extra") or {}).items():
        if isinstance(value, (str, int, float, bool)):
            meta[key] = value
        else:
            meta[key] = str(value)
    return meta


def open_store(path: str, embedder=None) -> CatalogStore:
    return CatalogStore(path, embedder or default_embedder())
