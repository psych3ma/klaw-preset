# 사건 정리 PoC

FastAPI 하나가 화면(`static/index.html`)과 분석 API를 같이 제공합니다. 분야·예시 질문은 `data/questions.csv`에서 읽고, 판례 원문은 법제처 MCP에서 가져옵니다. LangGraph가 그 원문으로 사건 카드 문장을 만든 뒤, 판결문에 없는 값이면 화면에서 숨깁니다.

## 로컬에서 실행

프로젝트 폴더에서 실행합니다. 설정은 환경변수로 읽습니다. `.env.example`을 `.env`로 복사해 키를 넣으면 서버가 그 파일을 읽습니다. 셸에 이미 있는 값이 우선입니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
mkdir -p data
cp .env.example .env
```

`data/questions.csv` 예 (헤더는 `category`, `question`. `기업 - 조세·관세`처럼 ` - `가 있으면 대분류/소분류로 나뉩니다):

```csv
category,question
형사,경찰 조사를 받게 됐는데 어떻게 진술해야 하나요
기업 - 조세·관세,세무조사 통지를 받았어요
```

```bash
uvicorn app:app --reload --host 127.0.0.1 --port 8000
```

브라우저에서 http://127.0.0.1:8000 을 엽니다. 서버는 하나만 띄웁니다. 두 개 이상이면 「다시 시도」가 직전 진행을 잇지 못합니다.

규칙 테스트:

```bash
pytest -q tests/test_core.py
```

## 화면이 받는 주소

| 주소 | 역할 |
| --- | --- |
| `GET /` | `static/index.html` |
| `GET /api/categories` | CSV → 분야·예시 질문 목록 |
| `POST /api/pipeline` | 질문 → 진행 상황을 한 줄씩 전송 |

`POST /api/pipeline` 본문 예:

```json
{
  "query": {
    "type": "preset",
    "main": {"id": "기업", "label": "기업"},
    "sub": {"id": "기업/조세·관세", "label": "조세·관세"},
    "question": {"id": "질문id", "text": "세무조사 통지를 받았어요"}
  }
}
```

`type`이 `free`(직접 입력)이면 지금은 `NOT_SUPPORTED`를 반환합니다. 화면의 채팅 입력도 꺼져 있습니다.

코드 수정 없이 바꿀 수 있는 값 (`legal_poc/settings.py`):

| 환경변수 | 기본값 | 의미 |
| --- | --- | --- |
| `OPENAI_API_KEY` | 없음 | 문장 생성에 필요 |
| `LLM_MODEL` | `gpt-4o-mini` | 카드 한 장에 쓰는 모델 |
| `EMBEDDING_MODEL` | `text-embedding-3-small` | 질문 색인. 결과 저장은 부르지 않음 |
| `CHROMA_DIR` | `data/chroma` | 질문 색인과 판례 결과 폴더 |
| `LAW_MCP_URL` | `https://www.law.go.kr/lawmcp` | 법제처 주소 |
| `CATEGORY_CSV` | `data/questions.csv` | 예시 질문 파일. 행이 늘면 새 행만 색인에 추가 |
| `MAX_CASES` | `3` | 본문을 읽어 둘 판례 수. 카드는 첫 장만 만들고 나머지는 화면에서 요청 |
| `SEARCH_COURT` | `대법원` | 검색 법원 |
| `SEARCH_DISPLAY` | `20` | 검색으로 가져올 건수 |
| `SOURCE_CHAR_LIMIT` | `6000` | 모델에 넘길 판결문 글자 수 |

## 폴더

```text
app.py                      서버. 분야 목록 API, 분석 API, 화면
legal_poc/settings.py       환경변수
legal_poc/contracts.py      화면과 서버가 주고받는 데이터 모양
legal_poc/categories.py     CSV → 분야 트리와 질문 id
legal_poc/catalog_store.py   질문 색인, 판례·비식별 카드 저장
legal_poc/law_mcp.py        법제처 통신과 응답 변환
legal_poc/prompts.py        모델에게 주는 문장
legal_poc/verify.py         판결문과 결과를 대조하는 규칙
legal_poc/graph.py          검색어 → 검색 → 원문 → 카드 한 장 → 검증
static/index.html           화면. 문구는 이 파일 안 JSON
static/mock/mock.js         주소에 ?mock= 이 있을 때만 쓰는 시연용
data/questions.csv          예시 질문 (실행 전에 만듦)
tests/test_core.py          서버 규칙 테스트
```
