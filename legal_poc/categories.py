"""CSV(category, question) → 화면 칩용 분야 트리.
  category 예: '형사'(대분류만) / '기업 - 조세·관세'(대분류 - 소분류)
  결과: [{id, label, questions:[...], subs:[{id, label, questions:[...]}]}]  (CSV 등장 순서 유지)"""
import csv
import hashlib

from .settings import settings


def question_id(category: str, question: str) -> str:
    return hashlib.sha1(f"{category}|{question}".encode()).hexdigest()[:10]   # 같은 문장이면 항상 같은 id


def iter_question_rows(path: str = settings.category_csv) -> list[dict]:
    """CSV 한 줄. category·question 외 열은 extra 로 남겨 두어, 열이 늘어도 읽기가 그대로다."""
    with open(path, encoding="utf-8-sig", newline="") as f:      # utf-8-sig: 엑셀이 붙이는 BOM 제거
        rows = list(csv.DictReader(f))
    items = []
    for raw in rows:
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        category, question = row.get("category", ""), row.get("question", "")
        if not category or not question:
            continue
        extra = {k: v for k, v in row.items() if k not in ("category", "question") and v}
        items.append({"id": question_id(category, question), "category": category, "question": question, "extra": extra})
    return items


def load_categories(path: str = settings.category_csv, sep: str = settings.category_sep) -> list[dict]:
    mains: dict[str, dict] = {}
    for item in iter_question_rows(path):
        category, question = item["category"], item["question"]
        main_label, _, sub_label = (p.strip() for p in category.partition(sep))
        main = mains.setdefault(main_label, {"id": main_label, "label": main_label, "questions": [], "subs": []})
        target = main
        if sub_label:
            target = next((s for s in main["subs"] if s["label"] == sub_label), None)
            if target is None:
                target = {"id": f"{main_label}/{sub_label}", "label": sub_label, "questions": []}
                main["subs"].append(target)
        target["questions"].append({"id": item["id"], "text": question})
    return list(mains.values())
