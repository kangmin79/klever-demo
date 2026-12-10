# -*- coding: utf-8 -*-
"""신착 종이책의 '실물(소장 권) 등록 여부' 판정 → semyung_tulip.no_holding / holding_checked_at 갱신.

배경(2026-12-09): 도서관은 신착의 서지(목록)를 먼저 올리고 실물 등록은 며칠~1주 뒤에 한다. 그 사이 책은
소장 0권이라 대출·예약이 안 되는데 큐레이션에 추천되면 학생이 서가에서 못 찾는다(사장님 캡처 '한반도 사피엔스'
예약 버튼 없음). 실측: 12/4 등록 92권 전부·12/1 등록 308권 중 236권이 0권, 11월 표본 100권은 0건.
사장님 결정 = "등록된 책만 큐레이션에서 보여지게". no_holding=true 면 큐레이션 함수 curate 가 후보에서 뺀다
(검색·책 상세는 그대로 — 학생이 제목으로 찾으면 보인다).

판정 = 도서관 openapi bookinfo?cid=CAT{ctrl}&verb=holding 의 <holding> 행 수(semyung-holding 함수와 같은 근거).
대상: 최근 60일 등록 종이책 중 미판정 + no_holding=true 이고 등록 180일 안 된 책(실물 등록되면 풀림).
학교 서버 부담: 0.3초 간격, 주 1회(weekly.sh, 신착 수집 직후). 학교 서버는 해외 IP 차단 → Vultr 에서만 돈다.
학생이 책을 열 때 semyung-holding 이 실물을 확인하면 그 자리에서 no_holding 을 푼다(주간 대기 없이 복귀).

사용:
  python3 scripts/paper_holding_check.py               # 대상 전부
  python3 scripts/paper_holding_check.py --limit 50    # 일부만
응답을 못 받은 책은 갱신하지 않는다(다음 주에 다시 봄). 연속 20건 실패면 학교 서버 장애로 보고 중단(exit 2).
"""
import sys, io, os, re, json, time, argparse, ssl, base64
import urllib.request

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True)

CTX = ssl.create_default_context(); CTX.check_hostname = False; CTX.verify_mode = ssl.CERT_NONE
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36 BookstarSync/1.0"
HOST = "https://lib.semyung.ac.kr"
PROJECT = "gkujptyfrzqrjrvovbnc"
RPC = f"https://{PROJECT}.supabase.co/rest/v1/rpc/bx_exec_sql"
ENV_PATH = os.path.join(os.path.expanduser("~"), "Desktop", "hwik-web", ".env")

def _jwt_ref(tok):
    try:
        p = tok.split(".")[1]; p += "=" * (-len(p) % 4)
        return json.loads(base64.urlsafe_b64decode(p)).get("ref")
    except Exception: return None

def find_service_key():
    cands = []
    for n in ("SUPABASE_SERVICE_ROLE", "BOOKSTAR_SERVICE_ROLE", "SUPABASE_SERVICE_ROLE_KEY"):
        if os.environ.get(n): cands.append(os.environ[n].strip().strip("\"'"))
    if os.path.exists(ENV_PATH):
        for line in open(ENV_PATH, encoding="utf-8", errors="replace"):
            m = re.match(r"\s*(SUPABASE_SERVICE_ROLE|BOOKSTAR_SERVICE_ROLE|SUPABASE_SERVICE_ROLE_KEY)\s*=\s*(\S+)", line)
            if m: cands.append(m.group(2).strip().strip("\"'"))
    for k in cands:
        if _jwt_ref(k) == PROJECT: return k
    sys.exit("키 없음: 북스타 service_role 키(SUPABASE_SERVICE_ROLE_KEY) — 환경변수 또는 ~/Desktop/hwik-web/.env")

KEY = find_service_key()

def sql(q, timeout=120):
    body = json.dumps({"q": q}).encode()
    req = urllib.request.Request(RPC, data=body, headers={
        "apikey": KEY, "Authorization": "Bearer " + KEY, "Content-Type": "application/json", "User-Agent": "BookstarSync/1.0"})
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

def holding_count(ctrl):
    """→ 소장 권 수(0 이상) / None(응답 못 받음)"""
    url = f"{HOST}/openapi/bookinfo?cid=CAT{ctrl}&verb=holding"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=30, context=CTX) as r:
            x = r.read().decode("utf-8", "replace")
    except Exception:
        return None
    if "<result" not in x: return None          # 오류 페이지·빈 응답 = 판정 못 함
    return len(re.findall(r"<holding>", x))

def targets(limit):
    q = ("select ctrl from semyung_tulip where kind='paper' and ctrl is not null and ("
         "(holding_checked_at is null and reg_date >= to_char(now() - interval '60 days','YYYYMMDD')) or "
         "(no_holding and reg_date >= to_char(now() - interval '180 days','YYYYMMDD'))) "
         f"order by reg_date desc, ctrl desc limit {int(limit)}")
    return [r["ctrl"] for r in sql(q)]

def flush(batch):
    if not batch: return
    vals = ",".join("('%s',%s)" % (re.sub(r"[^0-9A-Za-z]", "", c), "true" if n == 0 else "false") for c, n in batch)
    sql(f"update semyung_tulip t set no_holding = v.z, holding_checked_at = now() from (values {vals}) v(c,z) "
        f"where t.ctrl = v.c and t.kind='paper'")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=3000)
    ap.add_argument("--interval", type=float, default=0.3)
    a = ap.parse_args()
    cl = targets(a.limit)
    print(f"[hold-check] 대상 {len(cl)}권 (간격 {a.interval}s)")
    batch, n_ok, n_zero, n_unk, fail_run = [], 0, 0, 0, 0
    for i, c in enumerate(cl, 1):
        n = holding_count(c)
        if n is None:
            n_unk += 1; fail_run += 1
            if fail_run >= 20: print("[hold-check] 연속 20건 응답 없음 — 학교 서버 장애로 보고 중단"); flush(batch); sys.exit(2)
            time.sleep(3); continue
        fail_run = 0; n_ok += 1
        if n == 0: n_zero += 1
        batch.append((c, n))
        if len(batch) >= 200: flush(batch); batch = []
        if i % 300 == 0: print(f"[hold-check] {i}/{len(cl)} 판정 {n_ok} · 실물 미등록 {n_zero} · 미판정 {n_unk}")
        time.sleep(a.interval)
    flush(batch)
    tot = sql("select count(*) n from semyung_tulip where kind='paper' and no_holding")[0]["n"]
    print(f"[hold-check] 끝: 판정 {n_ok} · 이번 실물 미등록 {n_zero} · 미판정 {n_unk} · DB no_holding 합계 {tot}")

if __name__ == "__main__":
    main()
