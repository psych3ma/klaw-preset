/* ─────────────────────────────────────────────────────────────────────
   MOCK — 시연 · 스모크 테스트 전용. 운영 배포 시 static/mock/ 폴더째 삭제.
   index.html 은 URL 에 ?mock=<시나리오> 가 있을 때만 이 파일을 읽습니다.
   실제 백엔드(app.py)와 '같은 계약'만 흉내 냅니다: GET 분야 트리 / NDJSON 이벤트(코드·숫자만, 문구 없음).

   시나리오: ok | slow | partial | no_result | blocked | error_search | error_template | catfail
     error_* 는 첫 실행만 실패하고, [다시 시도](run_id 재개) 하면 실패한 단계부터 이어서 성공합니다.
   ※ 판례 번호·법원·선고일·원문 링크는 실제 대법원 판례(법제처)입니다.
     3항목 문장은 시연용 재구성이며, original 값은 판결문에 적힌 값만 썼습니다(없으면 null).
   ───────────────────────────────────────────────────────────────────── */
(function () {
  "use strict";

  // CSV 와 같은 모양의 행 (category, question). 백엔드 categories.py 와 같은 규칙으로 트리를 만듭니다.
  const CSV_ROWS = [
    ["형사", "경찰 조사를 받게 됐는데 어떻게 진술해야 하나요"], ["형사", "피해자와 합의하면 처벌을 피할 수 있나요"],
    ["형사", "사기죄로 고소당했는데 어떻게 대응해야 하나요"], ["형사", "음주운전으로 적발됐는데 처벌이 어떻게 되나요"],
    ["이혼", "양육비를 얼마나 받을 수 있는지 궁금해요"], ["상속", "상속포기와 한정승인은 뭐가 다른가요"],
    ["기업 - 기업일반", "거래처가 물품대금을 주지 않고 있어요"], ["기업 - 기업형사", "횡령 혐의로 조사를 받게 됐어요"],
    ["기업 - 기업회생·M&A", "법인 회생을 신청하려면 어떻게 하나요"], ["기업 - 금융", "보험 설명을 제대로 못 듣고 가입했어요"],
    ["기업 - 조세·관세", "세무조사 통지를 받았어요"], ["기업 - 조세·관세", "관세가 잘못 부과된 것 같아요"],
    ["기업 - 조세·관세", "해외에서 번 소득도 한국에 세금을 내야 하나요"], ["기업 - 조세·관세", "가산세를 줄일 수 있나요"],
    ["재심·국가배상", "확정된 판결을 다시 다툴 수 있나요"], ["재심·국가배상", "과거사 사건 피해를 배상받을 수 있나요"],
    ["부동산", "전세보증금을 돌려받지 못하고 있어요"], ["성범죄", "억울하게 신고를 당했어요"], ["마약", "지인이 마약 혐의로 조사받고 있어요"],
  ];
  function buildTree(rows, sep = " - ") {
    const mains = new Map();
    for (const [cat, q] of rows) {
      const [mainLabel, subLabel] = cat.includes(sep) ? cat.split(sep).map((x) => x.trim()) : [cat.trim(), ""];
      if (!mains.has(mainLabel)) mains.set(mainLabel, { id: mainLabel, label: mainLabel, questions: [], subs: [] });
      const main = mains.get(mainLabel);
      let target = main;
      if (subLabel) {
        target = main.subs.find((s) => s.label === subLabel);
        if (!target) { target = { id: `${mainLabel}/${subLabel}`, label: subLabel, questions: [] }; main.subs.push(target); }
      }
      target.questions.push({ id: `${cat}|${q}`, text: q });
    }
    return [...mains.values()];
  }

  // 작성 편의 문법: "{슬롯|비식별값|원본값}" → { slot, masked, original }  /  원본값이 '-' 면 null(판결문에 없음)
  const seg = (src) => src.split(/(\{[^}]+\})/).filter(Boolean).map((p) => {
    if (!p.startsWith("{")) return { text: p };
    const [slot, masked, original] = p.slice(1, -1).split("|");
    return { slot, masked, original: original === "-" ? null : original };
  });

  const PRECEDENTS = [
    { id: "605933", court: "대법원", date: "2025. 4. 24.", no: "2022두45647", name: "관세등부과처분취소",
      title: "관세조사기간 연장절차를 거치지 않은 채 사전통지된 조사종료일 이후에도 조사행위가 이루어진 사건", url: "https://www.law.go.kr/LSW/precInfoP.do?precSeq=605933" },
    { id: "613209", court: "대법원", date: "2025. 12. 4.", no: "2025두34254", name: "법인세부과처분무효확인",
      title: "법인세부과처분무효확인", url: "https://www.law.go.kr/LSW/precInfoP.do?precSeq=613209" },
    { id: "606825", court: "대법원", date: "2025. 6. 12.", no: "2025두31960", name: "취득세등부과처분취소",
      title: "부과제척기간 만료 3개월 이하 시점에 과세예고통지 후 과세전적부심사 기회 없이 과세처분을 한 사건", url: "https://www.law.go.kr/LSW/precInfoP.do?precSeq=606825" },
  ];

  const CASES = [
    { precedent_id: "605933", match_reason: "조사기간이 지난 뒤 이어진 관세조사의 적법성을 다룬 대법원 판례가 가장 비슷합니다.", blocked: false, issues: [],
      items: [
        { key: "facts", segments: seg("{날짜|20XX년 7월 말|2015. 7. 29.} {기관|관할 세관장|서울세관장}으로부터 {거래 상대방|해외 본사|스웨덴 소재 특수관계 본사}에서 들여온 의류의 과세가격이 적정한지 {조사기간|약 3주간|2015. 8. 10.~8. 28.} 조사하겠다는 사전통지를 받았습니다. 조사기간이 끝난 뒤에도 추가 자료 요청이 이어졌고, {통지 시점|약 1년 9개월 뒤|2017. 5. 19.} 조사결과를 통지받았습니다.") },
        { key: "numbers", segments: seg("관세·부가가치세 {금액|약 OO억 원|9,988,117,640원}(가산세 포함)이 더 부과됐습니다. 관련 서류는 본사와의 유통계약서, 본사가 발행한 대금청구서(Invoice), {서류 명의자|제조업체|방글라데시 등 위탁생산업체} 명의 상업송장입니다.") },
        { key: "outcome", segments: seg("{조사종료일|조사종료일|2015. 8. 28.} 이후의 조사가 {법 조항|관련 법 조항|구 관세법 제111조 제2항}의 재조사 금지에 어긋난다면 {기관|관할 세관장|서울세관장}의 부과처분을 취소받고 싶습니다. 어렵다면 {가산세|가산세 OO원|-}만이라도 면제받고 싶습니다.") },
      ] },
    { precedent_id: "613209", match_reason: "과세예고통지와 같은 날 세금을 고지해 과세전적부심사 기회를 잃은 사건입니다.", blocked: false, issues: [],
      items: [
        { key: "facts", segments: seg("지방 이전으로 법인세를 감면받은 뒤 {날짜|20XX년|2017. 7. 5.} 본점을 다시 수도권으로 옮겼습니다. {통지 시점|약 5년 뒤|2022. 6. 21.} {기관|관할 세무서장|용인세무서장}으로부터 감면세액을 추징하겠다는 과세예고통지를 받았는데, 같은 날 법인세 고지까지 받았습니다.") },
        { key: "numbers", segments: seg("추징 법인세 {금액|OO원|-}. 부과제척기간 만료일은 {날짜|통지일로부터 3개월 넘게 남은 날|2023. 3. 31.}이었습니다. 관련 서류는 본점 이전 등기, 감면 신고서, 과세예고통지서, 납세고지서입니다.") },
        { key: "outcome", segments: seg("{기관|관할 세무서장|용인세무서장}이 과세전적부심사 기회를 주지 않은 절차 위반을 이유로 {처분일|20XX년|2022. 6. 21.} 법인세 부과처분이 무효라는 확인을 받고 싶습니다.") },
      ] },
    { precedent_id: "606825", match_reason: "과세관청이 늦게 예고통지를 해 과세전적부심사를 건너뛴 것이 위법하다고 본 사건입니다.", blocked: false, issues: [],
      items: [
        { key: "facts", segments: seg("감면 대상이 아니라는 해석이 분명해진 뒤에도 {기관|관할 구청장|서울특별시 강서구청장}이 한동안 절차를 미루다가, 부과제척기간 만료가 3개월도 남지 않은 {시점|20XX년|-}에 과세예고통지를 했습니다. 이후 과세전적부심사 기회 없이 취득세 등을 부과했습니다.") },
        { key: "numbers", segments: seg("추가 부과된 취득세 등 {금액|OO원|-}. 관련 서류는 감면 신청서, 과세예고통지서, 부과 고지서, {상대방|관할 구청장|서울특별시 강서구청장}과 주고받은 질의·회신 기록입니다.") },
        { key: "outcome", segments: seg("늦어진 책임이 {기관|관할 구청장|서울특별시 강서구청장}에게 있으므로 {법 조항|관련 법 조항|지방세기본법 제88조 제3항 제3호}의 예외에 해당하지 않는다는 이유로 부과처분을 취소받고 싶습니다.") },
      ] },
  ];

  const sleep = (ms, signal) => new Promise((ok, fail) => {
    const t = setTimeout(ok, ms);
    signal?.addEventListener("abort", () => { clearTimeout(t); fail(new DOMException("aborted", "AbortError")); });
  });
  const clone = (x) => JSON.parse(JSON.stringify(x));
  const STEPS = ["keywords", "search", "fetch", "template", "verify"];

  function create(scenario) {
    const sc = scenario || "ok", tick = sc === "slow" ? 1400 : 380;
    const runs = new Map();   // run_id → 마지막으로 끝난 단계 (재개 흉내)
    return {
      async getCategories() {
        await sleep(250);
        if (sc === "catfail") throw Object.assign(new Error("HTTP_503"), { code: "HTTP_503" });
        return buildTree(CSV_ROWS);
      },
      async runPipeline({ query, run_id }, emit, signal) {
        const resume = !!run_id && runs.has(run_id), id = resume ? run_id : "mock-" + Date.now();
        const from = resume ? STEPS.indexOf(runs.get(id)) + 1 : 0;
        emit({ type: "run", id, resume });
        if (query.type !== "preset") return emit({ type: "error", code: "NOT_SUPPORTED", retryable: false });
        const n = sc === "partial" ? 2 : 3;
        const data = { keywords: { terms: ["세무조사", "사전통지", "조사기간"] }, search: { total: 38, candidates: n * 2 },
                       fetch: { read: n }, template: { done: n }, verify: { passed: sc === "blocked" ? n - 1 : n, blocked: sc === "blocked" ? 1 : 0 } };
        for (let i = from; i < STEPS.length; i++) {
          const step = STEPS[i], eta = Math.max(1, Math.round(((STEPS.length - i) * tick * 2) / 1000));
          emit({ type: "step", id: step, status: "run", eta_sec: eta });
          await sleep(tick * 2, signal);
          const failHere = !resume && ((sc === "error_search" && step === "search") || (sc === "error_template" && step === "template"));
          if (failHere) {
            emit({ type: "step", id: step, status: "error" });
            return emit({ type: "error", code: step === "search" ? "LAW_MCP_TIMEOUT" : "LLM_FAILED", step, retryable: true });
          }
          if (sc === "no_result" && step === "search") {
            emit({ type: "step", id: step, status: "done", data: { total: 0, candidates: 0 } });
            return emit({ type: "done", status: "no_result" });
          }
          if (step === "fetch") emit({ type: "precedents", items: clone(PRECEDENTS.slice(0, n)) });
          if (step === "verify") {
            for (let k = 0; k < n; k++) {
              await sleep(tick / 2, signal);
              const c = clone(CASES[k]);
              if (sc === "blocked" && k === 0) Object.assign(c, { blocked: true, issues: ["UNGROUNDED:facts:날짜"] });
              emit({ type: "case", index: k, case: c });
            }
          }
          emit({ type: "step", id: step, status: "done", data: data[step] });
          runs.set(id, step);
        }
        emit({ type: "done", status: n >= 3 ? "ready" : "partial", count: n });
      },
    };
  }
  window.MockAPI = { create };
})();
