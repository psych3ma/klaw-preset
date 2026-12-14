"""데이터 계약 — static/index.html 의 '1. 데이터 계약' 주석과 1:1 로 맞춥니다.
화면 문구(예: '이름·날짜·금액은 바꿔 적었어요')는 여기 넣지 않습니다. 데이터만 담습니다."""
import re
from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator

ItemKey = Literal["facts", "numbers", "outcome"]
ITEM_KEYS: tuple[str, ...] = ("facts", "numbers", "outcome")


class Precedent(BaseModel):
    """화면 '찾은 판례' 카드 1장. MCP 응답은 law_mcp.py 어댑터가 이 모양으로 바꿉니다."""
    id: str
    court: str
    date: str                     # '2025. 4. 24.' 형식으로 통일
    no: str                       # 사건번호
    name: str                     # 사건명
    title: str                    # 짧은 제목 (사건명 [ ] 안 설명이 있으면 그것)
    url: Optional[str] = None


class PrecedentDoc(Precedent):
    """LLM 에게 넘길 판결문 묶음. LLM 은 이 안의 글자만 근거로 씁니다."""
    holding: str = ""             # 판시사항
    summary: str = ""             # 판결요지
    facts: str = ""               # 판례내용 중 사실관계 발췌

    def source_text(self) -> str:
        return "\n".join(x for x in (self.holding, self.summary, self.facts) if x)


# 모델이 JSON null 대신 넣는 글자. 자리 이름도 아니고 문장도 아니다.
_ABSENT = {"null", "none", "nil", "없음", "n/a", "na"}


def _present(value: Optional[str]) -> Optional[str]:
    """비어 있거나 null 이라는 글자면 없는 값. 문장 앞뒤 공백은 조각 경계라서 남긴다."""
    if value is None:
        return None
    text = str(value)
    token = text.strip().lower()
    if not token or token in _ABSENT:
        return None
    return text


class Segment(BaseModel):
    """문장 조각. 일반 문장이면 text, 바꾼 자리면 slot/masked/original. 둘을 한 조각에 같이 두지 않는다."""
    text: Optional[str] = None
    slot: Optional[str] = Field(None, description="바꾼 자리의 종류. 예: 날짜, 기관, 금액, 거래 상대방. 글자 null 은 쓰지 않는다")
    masked: Optional[str] = Field(None, description="비식별·템플릿 값. 예: 20XX년 7월 말, 관할 세관장, 약 OO억 원")
    original: Optional[str] = Field(None, description="판결문에 글자 그대로 있는 원래 값. 판결문에 없으면 비운다")

    @model_validator(mode="before")
    @classmethod
    def one_kind(cls, data):
        if not isinstance(data, dict):
            return data
        text = _present(data.get("text"))
        slot = _present(data.get("slot"))
        masked = _present(data.get("masked"))
        original = _present(data.get("original"))
        if slot and masked:
            return {"slot": slot, "masked": masked, "original": original}
        return {"text": text}


def expand_segments(raw_list) -> list:
    """한 칸에 문장과 자리를 같이 넣으면 둘로 나눈다. 문장을 버리지 않는다."""
    segs = []
    for raw in raw_list or []:
        if not isinstance(raw, dict):
            segs.append(raw)
            continue
        text = _present(raw.get("text"))
        slot = _present(raw.get("slot"))
        masked = _present(raw.get("masked"))
        original = _present(raw.get("original"))
        if slot and masked:
            if text and text not in {masked, original}:
                segs.append({"text": text})
            segs.append({"slot": slot, "masked": masked, "original": original})
        elif text:
            segs.append({"text": text})
    return segs


class Item(BaseModel):
    key: ItemKey
    segments: list[Segment]

    @model_validator(mode="before")
    @classmethod
    def split_mixed(cls, data):
        if isinstance(data, dict) and isinstance(data.get("segments"), list):
            return {**data, "segments": expand_segments(data["segments"])}
        return data


class CaseDraft(BaseModel):
    """검증과 화면이 쓰는 모양. 모델이 바로 채우는 모양은 CaseTemplate."""
    match_reason: str = Field(description="사용자 질문과 이 판례 쟁점이 비슷한 이유 1문장 (판시사항 근거)")
    items: list[Item] = Field(description="facts, numbers, outcome 3개")


class Mask(BaseModel):
    """sentence 안에서 바꿀 한 자리. original 은 sentence 에 그대로 있는 문자열."""
    slot: str = Field(description="날짜, 기관, 금액, 거래 상대방. 글자 null 은 쓰지 않는다")
    masked: str = Field(description="가린 값. 예: 20XX년 7월 말, 관할 세관장, 약 OO억 원")
    original: Optional[str] = Field(None, description="sentence 안에 있는 원래 문자열. 판결문에 없으면 비운다")


class Sentence(BaseModel):
    sentence: str = Field("", description="판결문 표현을 그대로 베낀 문장. 미리 가리지 않는다")
    masks: list[Mask] = Field(default_factory=list, description="이 문장 안에서 바꿀 자리. original 은 sentence 의 부분 문자열")


def soften_masked(masked: str, original: Optional[str]) -> str:
    """가린 값에 원래 숫자가 남아 있으면 OO 로 바꾼다."""
    if not masked or not original:
        return masked
    out = masked
    runs = sorted(set(re.findall(r"\d[\d,]*", original)), key=len, reverse=True)
    for run in runs:
        if run and run in out:
            out = out.replace(run, "OO")
    return out


def weave(sentence: str, masks: list[Mask]) -> list[Segment]:
    """문장 안의 original 을 자리 조각으로 바꿔 넣는다. 화면은 그 조각만 토글한다."""
    remaining = sentence or ""
    pending = list(masks)
    segments: list[Segment] = []
    while remaining and pending:
        best_at, best_i = None, None
        for i, mask in enumerate(pending):
            original = mask.original or ""
            if not original:
                continue
            at = remaining.find(original)
            if at < 0:
                continue
            if best_at is None or at < best_at or (at == best_at and len(original) > len(pending[best_i].original or "")):
                best_at, best_i = at, i
        if best_i is None:
            break
        mask = pending.pop(best_i)
        if best_at:
            segments.append(Segment(text=remaining[:best_at]))
        segments.append(Segment(
            slot=_present(mask.slot) or mask.slot,
            masked=soften_masked(mask.masked, mask.original),
            original=_present(mask.original),
        ))
        remaining = remaining[best_at + len(mask.original or ""):]
    if remaining:
        segments.append(Segment(text=remaining))
    for mask in pending:
        slot = _present(mask.slot)
        masked = _present(soften_masked(mask.masked, mask.original))
        if slot and masked:
            segments.append(Segment(slot=slot, masked=masked, original=_present(mask.original)))
    return [seg for seg in segments if seg.text or seg.slot]


class CaseTemplate(BaseModel):
    """모델 출력. 문장을 베끼고, 바꿀 자리만 따로 적는다. 화면 조각은 서버가 자른다."""
    match_reason: str = Field(description="사용자 질문과 이 판례 쟁점이 비슷한 이유 1문장. 판시사항에 적힌 쟁점만 근거")
    facts: list[Sentence] = Field(description="언제, 누구와, 무슨 일. 문장마다 masks 1개 이상")
    numbers: list[Sentence] = Field(description="금액, 기간, 서류. 판결문에 있는 문장만")
    outcome: list[Sentence] = Field(description="의뢰인이 원하는 결과. masks 1개 이상")

    def as_draft(self) -> CaseDraft:
        return CaseDraft(match_reason=self.match_reason, items=[
            Item(key="facts", segments=[seg for row in self.facts for seg in weave(row.sentence, row.masks)]),
            Item(key="numbers", segments=[seg for row in self.numbers for seg in weave(row.sentence, row.masks)]),
            Item(key="outcome", segments=[seg for row in self.outcome for seg in weave(row.sentence, row.masks)]),
        ])


class CaseGuide(CaseDraft):
    """검증까지 마친 최종본 → 화면으로 보냄."""
    precedent_id: str
    blocked: bool = False         # 검증 실패 시 화면이 예시를 숨김 (fail-closed)
    issues: list[str] = []        # 검증 메모 코드 (PoC 영역에만 표시)


# 판례 본문 검색은 '받았어요' 같은 구어가 들어가면 0건이 된다.
_PREDICATES = ("어요", "아요", "예요", "나요", "인데", "는데")
_PARTICLES = ("에서", "에게", "으로", "로서", "을", "를", "이", "가", "은", "는", "과", "와", "도", "에")
_STOP = {"어떻게", "받게", "수", "것", "좀", "또", "및", "않고", "주지"}


def content_query(text: str) -> str:
    """질문에서 판례 본문에 쓸 단어만 남긴다. 특정 사건 문장은 넣지 않는다."""
    words = []
    for raw in (text or "").replace(",", " ").split():
        token = raw.strip()
        if not token or any(token.endswith(end) for end in _PREDICATES):
            continue
        if token.endswith("해야") and len(token) - 2 >= 2:
            token = token[:-2]
        for particle in _PARTICLES:
            if token.endswith(particle) and len(token) - len(particle) >= 2:
                token = token[: -len(particle)]
                break
        if len(token) >= 2 and token not in _STOP:
            words.append(token)
    return " ".join(words)


class Query(BaseModel):
    """화면 → 서버 요청. 지금은 preset(예시 질문 클릭)만 지원, free(채팅)는 다음 단계."""
    type: Literal["preset", "free"]
    main: Optional[dict] = None   # {id, label}
    sub: Optional[dict] = None    # {id, label} | None (소분류 없는 분야)
    question: Optional[dict] = None  # {id, text}
    text: Optional[str] = None

    def domain(self) -> str:
        return " › ".join(x["label"] for x in (self.main, self.sub) if x)

    def situation(self) -> str:
        return (self.question or {}).get("text") or self.text or ""

    def selection_queries(self, sep: str = " - ") -> list[str]:
        """고른 분야·질문으로 판례 검색어를 만든다. 화면 문구를 새로 짓지 않는다.

        첫 값은 CSV와 같은 모양이다. 예: '기업 - 조세·관세, 세무조사 통지를 받았어요'.
        그 검색이 0건이면 질문 문장만 다시 쓴다.
        """
        labels = []
        for node in (self.main, self.sub):
            label = str((node or {}).get("label") or "").strip()
            if label:
                labels.append(label)
        category = sep.join(labels)
        question = self.situation().strip()
        if not question:
            return []
        full = f"{category}, {question}" if category else question
        content = content_query(question)
        queries: list[str] = []
        for item in (full, content):
            if item and item not in queries:
                queries.append(item)
        return queries


class PipelineRequest(BaseModel):
    query: Query
    run_id: Optional[str] = None  # 있으면 '실패한 단계부터 다시' (LangGraph 체크포인트 재개)
    case_index: int = 0           # 0 은 첫 카드. 1 이상은 「다른 사례 보기」가 그 한 장만 요청
