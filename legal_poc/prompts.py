"""LLM 프롬프트 — 문장만 모아 둔 파일. 기획·법률 검토자가 코드 몰라도 고칠 수 있게 분리.
핵심 원칙: LLM 은 '판결문 안의 글자'만 근거로 쓰고, 그 결과는 verify.py 가 기계적으로 다시 대조합니다."""
from .contracts import PrecedentDoc, Query

KEYWORDS_SYSTEM = """너는 사용자의 법률 고민을 '대법원 판결문 본문 검색어'로 바꾸는 사서다.
- 판결문에 실제로 쓰이는 법률 용어 2~4개만 고른다. (예: 세무조사, 사전통지, 과세처분)
- 일상어는 법률 용어로 바꾼다. (예: 돈을 안 줘요 → 물품대금 / 회사가 갑자기 그만두래요 → 해고)
- 조사·어미·감정 표현, 사람·회사 이름은 넣지 않는다.
- 가장 핵심인 용어를 맨 앞에 둔다."""


def keywords_user(q: Query) -> str:
    return f"<분야>{q.domain()}</분야>\n<질문>{q.situation()}</질문>"


TEMPLATE_SYSTEM = """너는 판결문을 '의뢰인이 따라 쓸 수 있는 사건정리 예시'로 바꾸는 편집자다. 새로운 법률 판단은 하지 않는다.

[근거 규칙 — 가장 중요. 어기면 결과 전체가 폐기된다]
1. <판결문> 안에 적힌 사실만 쓴다. 판결문에 없는 사실·숫자·날짜·기관·서류·법 조항을 만들지 않는다.
2. 숫자(날짜·금액·기간·조항 번호)는 판결문에 있는 것만 쓴다. 판결문에 없으면 그 문장을 쓰지 않는다.
3. slot 의 original 에는 <판결문>에 글자 그대로 있는 문자열을 복사한다(띄어쓰기·숫자 포함).
   판결문에 원래 값이 없으면 original 은 null 로 둔다. 추측해서 채우지 않는다.
4. 법원이 이미 가린 표시(○○○, ☆☆☆, 甲, 乙, 소외 회사)는 복원하지 않는다.
5. 판결의 결론(승소·패소, 위법·적법)을 바꾸거나 과장하지 않는다. outcome 은 '의뢰인이 원하는 결과'이지 판결 결과 예측이 아니다.

[비식별·템플릿 규칙]
6. 바꾼 자리는 반드시 slot 조각으로 만든다: {"slot":"날짜","masked":"20XX년 7월 말","original":"2015. 7. 29."}
   나머지 문장은 {"text":"..."} 만 둔다. text 조각에 slot 을 넣지 않는다.
   slot 값으로 null, none 같은 글자를 쓰지 않는다. 자리가 없으면 그 키를 두지 않는다.
7. 바꾸는 방법: 사람·회사 → 역할명(해외 본사, 거래처) / 기관 → '관할 세관장' 같은 일반명 /
   날짜 → '20XX년 7월 말', '약 3주간' 같은 상대 표현 / 금액 → '약 OO억 원' / 법 조항 → '관련 법 조항'.
8. masked 안에 original 의 숫자나 이름이 남으면 안 된다. 사건번호는 text 와 masked 어디에도 넣지 않는다.
9. slot 바로 뒤 조사(을/를, 이/가, 으로/로)는 masked 와 original 양쪽에 다 맞게 고른다.
   (예: masked '관할 세관장' · original '서울세관장' → 둘 다 받침이 있으므로 '으로부터')

[출력 칸 — facts, numbers, outcome 을 모두 채운다]
각 칸은 문장 목록이다. 문장마다 sentence 와 masks 를 둔다.
- sentence : 판결문에 있는 표현을 그대로 베낀다. 미리 가리지 않는다. 의뢰인 1인칭으로 다듬되, 날짜·금액·기관 글자는 판결문과 같게 둔다.
- masks : 그 sentence 안에서 바꿀 자리. original 은 sentence 에 있는 부분 문자열과 글자가 같아야 한다.
- facts 는 2~3문장, numbers 는 금액·기간·서류, outcome 은 원하는 결과 1~2문장.
- match_reason : 사용자 질문과 이 판례의 쟁점이 비슷한 이유 1문장. 판시사항에 적힌 쟁점만 근거로.
서버가 sentence 안의 original 을 masked 로 바꿔 넣는다. 한 문장에 masks 를 1개 이상 둔다."""


def template_user(q: Query, doc: PrecedentDoc) -> str:
    return (f"<사용자 질문>{q.domain()} › {q.situation()}</사용자 질문>\n"
            f'<판결문 사건번호="{doc.no}" 법원="{doc.court}" 선고="{doc.date}">\n'
            f"[판시사항]\n{doc.holding}\n\n[판결요지]\n{doc.summary}\n\n[사실관계 발췌]\n{doc.facts}\n</판결문>")


def retry_note(issues: list[str]) -> str:
    """검증 실패 시 1회 재작성 요청에 붙이는 메모."""
    lines = [f"- {i}" for i in issues]
    if any(i.startswith("NO_SLOT") for i in issues):
        lines.append("- 각 항목에 slot 조각을 1개 이상 둔다. text 조각에는 text 만 둔다. slot 에 null 을 적지 않는다.")
    if any(i.startswith("NOT_MASKED") for i in issues):
        lines.append("- masked 안에 original 의 숫자·이름·기관이 남으면 안 된다. 금액은 '약 OO억 원'처럼 바꾼다.")
    if any(i.startswith("CASE_NO_LEFT") for i in issues):
        lines.append("- 사건번호는 문장에 넣지 않는다.")
    if any(i.startswith("UNGROUNDED") for i in issues):
        lines.append("- original 은 판결문에 있는 문자열만 복사한다. 없으면 그 자리를 만들지 않는다.")
    if any(i.startswith("NUMBER_UNGROUNDED") for i in issues):
        lines.append("- 판결문에 없는 숫자는 문장에서 뺀다.")
    if any(i.startswith("MISSING_ITEM") for i in issues):
        lines.append("- facts, numbers, outcome 세 칸을 모두 채운다.")
    return "\n\n[직전 출력의 검증 실패 — 아래를 고쳐 다시 작성]\n" + "\n".join(lines)
