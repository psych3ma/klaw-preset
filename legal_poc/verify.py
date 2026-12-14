"""검증 규칙 — LLM 결과를 판결문과 '기계적으로' 대조합니다. (순수 함수라 테스트가 쉽습니다)
이슈 코드 형식: 'CODE:항목:자리'.  BLOCKING 에 든 코드가 하나라도 있으면 화면에서 숨깁니다(fail-closed)."""
import re

from .contracts import ITEM_KEYS, CaseDraft, Item, Segment

PII_PATTERNS = [                                   # 화면(index.html CONFIG.PII_PATTERNS)과 같은 규칙
    re.compile(r"\d{6}\s?-\s?[1-4]\d{6}"),          # 주민등록번호
    re.compile(r"01[016789][-\s.]?\d{3,4}[-\s.]?\d{4}"),  # 휴대전화
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),        # 이메일
    re.compile(r"\d{2,6}-\d{2,6}-\d{2,8}"),        # 계좌번호 형태
]
# '21일 2021' 같은 날짜는 사건번호가 아니다. 년·월·일 은 사건부호로 세지 않는다.
CASE_NO = re.compile(r"\d{2,4}\s?(?:(?![년월일])[가-힣]){1,3}\s?\d{3,7}")
NUMBER = re.compile(r"\d[\d,.]*")

BLOCKING = {"UNGROUNDED", "NUMBER_UNGROUNDED", "NOT_MASKED", "PII_LEFT", "CASE_NO_LEFT", "MISSING_ITEM", "UNMASKED_ITEM", "NO_SLOT"}
WARNING = {"NO_SLOT_ITEM"}                          # 다른 항목에 자리가 있고, 이 문장에는 긴 숫자가 없을 때


def has_real_slots(data: dict) -> bool:
    """비식별 토글을 열 수 있는 카드인지. 글자 null 만 있는 자리는 자리가 아니다."""
    try:
        draft = CaseDraft.model_validate({
            "match_reason": data.get("match_reason") or "",
            "items": data.get("items") or [],
        })
    except Exception:
        return False
    if len(draft.items) < len(ITEM_KEYS):
        return False
    return any(seg.slot and seg.masked for item in draft.items for seg in item.segments)


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def _scrub_numbers(text: str, source_digits: str) -> str:
    """판결문에 있는 3자리 이상 숫자가 문장에 남아 있으면 OO 로 바꾼다. 20XX 의 20 은 남긴다."""
    def repl(match: re.Match) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        if len(digits) >= 3 and digits in source_digits:
            return "OO"
        return match.group(0)
    return re.sub(r"\d[\d,]*", repl, text or "")


def scrub_grounded_numbers(draft: CaseDraft, source: str) -> CaseDraft:
    source_digits = re.sub(r"\D", "", source or "")
    items = []
    for item in draft.items:
        segments = []
        for seg in item.segments:
            if seg.slot:
                segments.append(Segment(
                    slot=seg.slot,
                    masked=_scrub_numbers(seg.masked or "", source_digits),
                    original=seg.original,
                ))
            else:
                segments.append(Segment(text=_scrub_numbers(seg.text or "", source_digits)))
        items.append(Item(key=item.key, segments=segments))
    return CaseDraft(match_reason=draft.match_reason, items=items)


def _piece(segment, masked: bool) -> str:
    if segment.slot:
        return (segment.masked if masked else segment.original) or ""
    return segment.text or ""


def _render(draft: CaseDraft, masked: bool) -> str:
    # 조각 경계에서 숫자가 붙지 않게 줄을 나눈다. 화면은 이 줄을 쓰지 않고 조각을 그대로 잇는다.
    return "\n".join("\n".join(_piece(s, masked) for s in it.segments) for it in draft.items)


def verify_case(draft: CaseDraft, source: str) -> list[str]:
    src, issues = _norm(source), []
    keys = {it.key for it in draft.items}
    issues += [f"MISSING_ITEM:{k}" for k in ITEM_KEYS if k not in keys]
    for it in draft.items:
        slots = [s for s in it.segments if s.slot and s.masked]
        if not slots:
            shown_item = _render(CaseDraft(match_reason="", items=[it]), masked=True)
            long = [n for n in NUMBER.findall(shown_item) if len(re.sub(r"\D", "", n)) >= 3]
            issues.append(f"UNMASKED_ITEM:{it.key}" if long else f"NO_SLOT_ITEM:{it.key}")
        shown_item = _norm(_render(CaseDraft(match_reason="", items=[it]), masked=True))
        for s in slots:
            if s.original and _norm(s.original) not in src:
                issues.append(f"UNGROUNDED:{it.key}:{s.slot}")          # 원래 값이 판결문에 없음 = 지어냄
            if s.original and _norm(s.original) in _norm(s.masked or ""):
                issues.append(f"NOT_MASKED:{it.key}:{s.slot}")          # 가린 값에 원래 값이 그대로
            elif s.original and _norm(s.original) in shown_item:
                issues.append(f"NOT_MASKED:{it.key}:{s.slot}")          # 옆 문장에 원래 값이 남음
    for n in set(NUMBER.findall(_render(draft, masked=False))):         # 원본 문장 속 모든 숫자는 판결문에 있어야 함
        if _norm(n.rstrip(".,")) not in src:
            issues.append(f"NUMBER_UNGROUNDED:{n}")
    shown = _render(draft, masked=True)                                  # 사용자에게 보이는 비식별본
    if any(p.search(shown) for p in PII_PATTERNS):
        issues.append("PII_LEFT")
    if CASE_NO.search(shown):
        issues.append("CASE_NO_LEFT")
    if not any(seg.slot and seg.masked for it in draft.items for seg in it.segments):
        issues.append("NO_SLOT")
    return issues


def is_blocking(issues: list[str]) -> bool:
    return any(i.split(":")[0] in BLOCKING for i in issues)
