"""화면 스모크 테스트 — mock 시나리오별 핵심 동작 확인 (시연 전 / CI).
준비:  pip install playwright && playwright install chromium
실행:  (터미널1) cd static && python -m http.server 8765   (터미널2) python tests/smoke_ui.py"""
import asyncio, os
from playwright.async_api import async_playwright, expect

BASE = os.getenv("SMOKE_BASE", "http://127.0.0.1:8765/index.html")
Q, WAIT = "세무조사 통지를 받았어요", 20000
CHROME = os.getenv("CHROME_PATH")          # 설치된 크롬을 쓰려면 경로 지정 (선택)


async def pick(page):                       # 분야 칩 → 세부분야 칩 → 예시 질문 (실제 사용자 순서)
    await page.get_by_role("button", name="기업", exact=True).click()
    await page.get_by_role("button", name="조세·관세").click()
    await page.get_by_role("button", name=Q).click()


async def start(page, sc, click=True):
    await page.goto(f"{BASE}?mock={sc}")
    if click:
        await pick(page)


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(**({"executable_path": CHROME, "args": ["--no-sandbox"]} if CHROME else {}))
        page = await browser.new_page(viewport={"width": 1600, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        # EMPTY: 첫 화면
        await start(page, "ok", click=False)
        await expect(page.get_by_text("아직 질문이 없어요")).to_be_visible(timeout=WAIT)
        await expect(page.get_by_text("아직 시작 전이에요")).to_be_visible()
        assert await page.locator("#askInput").is_disabled()                       # 채팅은 준비 중

        # 정상: 하이라이트 · ON/OFF · 접으면 ON · 1/3 순환
        await pick(page)
        await expect(page.get_by_text("판례 정리 중…")).to_be_visible(timeout=WAIT)  # LOADING
        await expect(page.locator(".more .cnt")).to_have_text("1 / 3", timeout=WAIT)
        assert await page.locator("mark.slot.on").count() == 11
        await page.locator(".poc-sum").click(); await page.get_by_role("button", name="OFF").click()
        assert await page.locator("mark.slot.off").count() == 11
        await page.locator(".poc-sum").click()
        assert await page.locator("mark.slot.on").count() == 11
        for want in ["2 / 3", "3 / 3", "1 / 3"]:
            await page.locator(".more").click(); await expect(page.locator(".more .cnt")).to_have_text(want)

        # ERROR(검색 단계) → 다시 시도 → 실패한 단계부터 이어서 성공
        await start(page, "error_search")
        await expect(page.get_by_text("오류 코드 LAW_MCP_TIMEOUT")).to_be_visible(timeout=WAIT)
        await expect(page.get_by_text("판례를 찾는 중에 문제가 생겼어요.", exact=False)).to_be_visible()
        await page.locator("#rag").get_by_role("button", name="다시 시도").click()
        await expect(page.locator(".more .cnt")).to_have_text("1 / 3", timeout=WAIT)

        # ERROR(정리 단계): 오른쪽 '전체 생성 실패' + 원문 링크
        await start(page, "error_template")
        await expect(page.get_by_text("판례 원문 먼저 보기 ›")).to_be_visible(timeout=WAIT)
        await expect(page.get_by_text("2022두45647 · 생성 실패")).to_be_visible()

        await start(page, "no_result")
        await expect(page.get_by_text("비슷한 대법원 판례를 찾지 못했어요")).to_be_visible(timeout=WAIT)
        await start(page, "partial")
        await expect(page.locator(".more .cnt")).to_have_text("1 / 2", timeout=WAIT)
        await start(page, "blocked")
        await expect(page.get_by_text("안전을 위해 예시를 숨겼어요")).to_be_visible(timeout=WAIT)
        await start(page, "catfail", click=False)
        await expect(page.get_by_text("분야 목록을 불러오지 못했어요.")).to_be_visible(timeout=WAIT)

        assert not errors, errors
        print("SMOKE OK")
        await browser.close()

asyncio.run(main())
