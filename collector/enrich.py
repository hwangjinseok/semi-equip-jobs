"""회사 정보를 채운다.

회사 목록(companies.json, companies_auto.json, companies_gmp.json)에 있는 회사마다
1) 사람인 기업정보(설립일, 기업형태, 사원수, 매출액, 업종, 대표자, 홈페이지, 주소)를 읽고
2) 회사 홈페이지 첫 화면에서 소개 문구와 인증 표기를 읽어
docs/data/company_info.json 에 회사 id 별로 저장한다. 한 번 채운 회사는 다시 읽지 않는다.

  python collector/enrich.py              # 아직 안 채운 회사 전부
  python collector/enrich.py --limit 40   # 40곳만
  python collector/enrich.py --retry      # 사람인에서 못 찾았던 회사도 다시 시도
"""
import argparse
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SITE = "semi"
DATA = ROOT / "docs" / "data"
KST = timezone(timedelta(hours=9))

USER_AGENT = "semi-equip-jobs-bot/0.1 (+https://github.com/hwangjinseok/semi-equip-jobs)"
SEARCH_URL = "https://www.saramin.co.kr/zf_user/search/company?searchword={kw}"
COMPANY_URL = "https://www.saramin.co.kr/zf_user/company-info/view?csn={csn}"
DELAY_SEC = 2.0
AGENCY = re.compile(r"헤드헌팅|인재|파견|아웃소싱|인력|서치펌|채용대행")
COSMETIC = re.compile(r"화장품|코스메틱|뷰티|미용|향수|cosmetic", re.I)
RELATED = re.compile(r"용기|포장|플라스틱|화학|원료|의약|제약|바이오|도매|유통|전자상거래|지주|생활용품|건강기능", re.I)
if SITE == "semi":   # 반도체 장비 사이트에서는 같은 이름의 다른 회사를 이 업종 낱말로 가린다
    COSMETIC = re.compile(r"반도체|디스플레이|진공|기계|장비|정밀기기|측정|계측|검사|전자|로봇|광학|레이저|엔지니어링|semicon", re.I)
    RELATED = re.compile(r"부품|자동화|소프트웨어|전기|제조|도매", re.I)

CANDIDATES_JS = """() => [...document.querySelectorAll('.item_corp')].map(it => {
  const a = it.querySelector('.corp_name a[href*="company-info/view"]');
  return a ? { name: (a.textContent || '').replace(/\\s+/g, ' ').trim(), href: a.getAttribute('href') || '',
               text: (it.textContent || '').replace(/\\s+/g, ' ').trim() } : null;
}).filter(Boolean)"""
INFO_JS = """() => {
  const items = [...document.querySelectorAll('.company_summary_item')].map(e => (e.textContent || '').replace(/\\s+/g, ' ').trim());
  const dl = {};
  document.querySelectorAll('dl dt').forEach(dt => {
    const dd = dt.nextElementSibling;
    if (dd) dl[(dt.textContent || '').trim()] = (dd.textContent || '').replace(/\\s+/g, ' ').trim();
  });
  const a = [...document.querySelectorAll('dl dt')].filter(dt => (dt.textContent || '').trim() === '홈페이지')
    .map(dt => dt.nextElementSibling && dt.nextElementSibling.querySelector('a')).filter(Boolean)[0];
  return { items, dl, home: a ? a.getAttribute('href') : '' };
}"""

CERTS = [
    ("CGMP", re.compile(r"CGMP|우수\s*화장품\s*제조\s*및\s*품질\s*관리\s*기준", re.I)),
    ("ISO 22716", re.compile(r"ISO\s*-?\s*22716", re.I)),
    ("ISO 9001", re.compile(r"ISO\s*-?\s*9001", re.I)),
    ("ISO 14001", re.compile(r"ISO\s*-?\s*14001", re.I)),
    ("ISO 45001", re.compile(r"ISO\s*-?\s*45001", re.I)),
    ("ISO 13485", re.compile(r"ISO\s*-?\s*13485", re.I)),
    ("할랄", re.compile(r"할랄|HALAL", re.I)),
    ("비건", re.compile(r"비건\s*인증|EVE\s*VEGAN|VEGAN\s*SOCIETY", re.I)),
    ("COSMOS", re.compile(r"COSMOS|ECOCERT", re.I)),
    ("FDA OTC", re.compile(r"FDA\s*OTC|OTC\s*(등록|인증|실사)", re.I)),
]


def clean(name):
    name = re.sub(r"\(구[ ,].*$", "", name)
    return re.sub(r"\(주\)|㈜|주식회사|\(유\)|유한회사", "", name).strip()


def norm(name):
    return re.sub(r"\s", "", clean(name)).lower()


def load(name, default):
    p = DATA / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def save(name, obj):
    (DATA / name).write_text(json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def targets():
    """직접 넣은 회사, 공고에서 찾은 회사, GMP 적합업소, 대한화장품협회 회원사 순으로 합치고 같은 이름은 앞의 것만 남긴다."""
    seen, out = {}, []
    for c in load("companies.json", []):
        names = [c["name"]] + c.get("aliases", [])
        for n in names:
            seen[norm(n)] = c["id"]
        out.append({"id": c["id"], "names": names, "hint": c.get("hint") or c.get("site", ""), "csn": "", "kind": "hand"})
    for c in load("companies_auto.json", []):
        if c.get("agency") or norm(c["name"]) in seen:
            continue
        seen[norm(c["name"])] = c["id"]
        csn = urllib.parse.unquote(c.get("saramin_url", "").split("csn=")[-1]) if "csn=" in c.get("saramin_url", "") else ""
        out.append({"id": c["id"], "names": [c["name"]], "hint": c.get("site", ""), "csn": csn, "kind": "auto"})
    for c in load("companies_gmp.json", []):
        if norm(c["name"]) in seen:
            continue
        seen[norm(c["name"])] = c["id"]
        out.append({"id": c["id"], "names": [c["name"]], "hint": c.get("site", ""), "csn": "", "kind": "gmp"})
    for c in load("companies_kcia.json", []):
        if norm(c["name"]) in seen:
            continue
        seen[norm(c["name"])] = c["id"]
        out.append({"id": c["id"], "names": [c["name"]], "hint": c.get("site", ""), "csn": "", "kind": "kcia"})
    return out


def group_of(form):
    if "대기업" in form:
        return "대기업"
    if "중견기업" in form:
        return "중견기업"
    if re.search(r"중소기업|스타트업|벤처", form):
        return "중소기업"
    return ""


class Saramin:
    def __init__(self, page):
        self.page = page
        self.last = 0.0

    def open(self, url):
        wait = DELAY_SEC - (time.time() - self.last)
        if wait > 0:
            time.sleep(wait)
        try:
            resp = self.page.goto(url, wait_until="domcontentloaded", timeout=30000)
        finally:
            self.last = time.time()
        return resp.status if resp else 0

    def candidates(self, name):
        status = self.open(SEARCH_URL.format(kw=urllib.parse.quote(clean(name))))
        if status != 200:
            raise RuntimeError(f"검색 HTTP {status}")
        out = []
        for c in self.page.evaluate(CANDIDATES_JS):
            m = re.search(r"csn=([^&]+)", c["href"])
            if m and norm(c["name"]) == norm(name):
                ind = re.search(r"업종 (.+?)(?= 재무정보| 평균연봉| 전체 | 기업주소|$)", c["text"])
                adr = re.search(r"기업주소 (.+)$", c["text"])
                out.append({"csn": urllib.parse.unquote(m.group(1)), "industry": ind.group(1) if ind else "",
                            "address": adr.group(1) if adr else ""})
        return out

    def info(self, csn):
        status = self.open(COMPANY_URL.format(csn=urllib.parse.quote(csn)))
        if status == 404:
            return None
        if status != 200:
            raise RuntimeError(f"기업정보 HTTP {status}")
        raw = self.page.evaluate(INFO_JS)
        out = {"csn": csn, "saramin_url": COMPANY_URL.format(csn=urllib.parse.quote(csn))}
        for t in raw["items"]:
            m = re.search(r"(\d{4}년 \d+월 \d+일) 설립", t)
            if m:
                out["founded"] = m.group(1)
            m = re.search(r"기업형태:\s*(.+?)\s*기업형태$", t)
            if m:
                out["form"] = m.group(1)
            m = re.match(r"([\d,]+)\s*명.*사원수$", t)
            if m:
                out["employees"] = m.group(1) + "명"
            if t.endswith("매출액"):
                out["revenue"] = t[:-3].strip()
        dl = raw["dl"]
        out["industry"] = dl.get("업종", "")
        out["business"] = dl.get("사업내용", "")
        out["ceo"] = dl.get("대표자명", "")
        out["address"] = re.sub(r"\s*지도보기.*$", "", dl.get("주소", "")).strip()
        home = (raw.get("home") or dl.get("홈페이지", "")).strip()
        if home and not re.match(r"https?://", home):
            home = "http://" + home
        out["homepage"] = home if re.match(r"https?://[^/\s]+\.[^/\s]+", home) else ""
        out["group"] = group_of(out.get("form", ""))
        return {k: v for k, v in out.items() if v}


SIDO_WORDS = {"서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종", "경기", "강원", "충북", "충남", "전북", "전남", "경북", "경남", "제주"}


def score(info, hint):
    text = info.get("industry", "") + " " + info.get("business", "")
    s = 0
    if COSMETIC.search(text):
        s += 3
    elif RELATED.search(text):
        s += 1
    # 시·군·구가 맞으면 2점. 시·도만 같은 것은 같은 회사라는 근거가 못 된다
    for token in [x for x in re.split(r"[,\s]+", hint) if x and x not in SIDO_WORDS]:
        if token in info.get("address", ""):
            s += 2
            break
    if AGENCY.search(info.get("industry", "")):
        s -= 5
    return s


def find(sar, t):
    """사람인에서 이 회사의 기업정보를 찾는다. 이름이 똑같고 화장품 관련 업종이거나 소재지가 맞을 때만 받아들인다."""
    if t["csn"]:
        return sar.info(t["csn"])
    names = []
    for n in t["names"]:
        if norm(n) not in [norm(x) for x in names]:
            names.append(n)
    need = 2   # 화장품 업종이거나, 소재지 시·군·구가 맞아야 받아들인다(이름만 같은 다른 회사를 막는다)
    for n in names[:2]:
        cands = sar.candidates(n)
        if not cands:
            continue
        best = max(cands, key=lambda c: score(c, t["hint"]))
        if score(best, t["hint"]) < need:
            continue
        # 소재지를 아는 회사는 소재지가 맞아야 받아들인다(같은 이름, 같은 업종의 다른 회사를 막는다)
        if t["hint"] and score(best, t["hint"]) == score(best, ""):
            continue
        return sar.info(best["csn"])
    return None


def decode(body, header):
    m = re.search(r"charset=([\w-]+)", header or "", re.I) or re.search(rb"charset=[\"']?([\w-]+)", body[:4000], re.I)
    enc = m.group(1) if m else "utf-8"
    if isinstance(enc, bytes):
        enc = enc.decode("ascii", "ignore")
    for e in (enc, "utf-8", "cp949"):
        try:
            return body.decode(e)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", "ignore")


def homepage(url):
    """홈페이지 첫 화면에서 소개 문구와 인증 표기를 읽는다. robots.txt 가 막으면 읽지 않는다."""
    out = {"home_checked": datetime.now(KST).date().isoformat()}
    try:
        root = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(url))
        rp = urllib.robotparser.RobotFileParser()
        try:
            req = urllib.request.Request(root + "/robots.txt", headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=8) as r:
                rp.parse(decode(r.read(200000), r.headers.get("Content-Type")).splitlines())
            if not rp.can_fetch(USER_AGENT, url):
                out["home_error"] = "robots"
                return out
        except Exception:
            pass   # robots.txt 가 없으면 막지 않은 것으로 본다
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "ko"})
        with urllib.request.urlopen(req, timeout=10) as r:
            text = decode(r.read(600000), r.headers.get("Content-Type"))
    except Exception as e:
        out["home_error"] = type(e).__name__
        return out
    desc = ""
    for pat in (r'<meta[^>]+name=["\']description["\'][^>]*>', r'<meta[^>]+property=["\']og:description["\'][^>]*>'):
        m = re.search(pat, text, re.I)
        if m:
            c = re.search(r'content=(["\'])(.*?)\1', m.group(0), re.I | re.S)
            if c:
                desc = re.sub(r"\s+", " ", html.unescape(c.group(2))).strip()
                # 한글 문장으로 된 소개만 받는다(검색용 낱말 나열, 영문 기본 문구는 버린다)
                if len(re.findall(r"[가-힣]", desc)) >= 12 and desc.count(",") < 8 and not desc.upper().startswith("TEST"):
                    break
                desc = ""
    if desc:
        out["desc"] = desc if len(desc) <= 180 else desc[:178].rstrip() + "…"
    body = re.sub(r"<script.*?</script>|<style.*?</style>", " ", text, flags=re.I | re.S)
    body = html.unescape(re.sub(r"<[^>]+>", " ", body))
    certs = [name for name, pat in CERTS if pat.search(body)]
    if certs:
        out["certs"] = certs
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--retry", action="store_true")
    ap.add_argument("--no-homepage", action="store_true")
    args = ap.parse_args()

    info = load("company_info.json", {})
    todo = [t for t in targets() if t["id"] not in info or (args.retry and not info[t["id"]].get("csn"))]
    if args.limit:
        todo = todo[: args.limit]
    today = datetime.now(KST).date().isoformat()
    print(f"사람인 기업정보: {len(todo)}곳", flush=True)

    fails = 0
    if todo:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
            except Exception:
                browser = p.chromium.launch(channel="chrome", headless=True)
            # 필요한 내용은 본문 문서에 다 있으므로 문서만 받는다
            ctx = browser.new_context(locale="ko-KR", user_agent=USER_AGENT, java_script_enabled=False)
            ctx.route("**/*", lambda r: r.continue_() if r.request.resource_type == "document" else r.abort())
            sar = Saramin(ctx.new_page())
            for i, t in enumerate(todo, 1):
                try:
                    found = find(sar, t)
                    info[t["id"]] = dict(found or {}, checked=today)
                    print(f"[{i}/{len(todo)}] {t['names'][0]}: {'찾음' if found else '없음'}", flush=True)
                    fails = 0
                except Exception as e:
                    fails += 1
                    print(f"[{i}/{len(todo)}] {t['names'][0]}: 실패 {e}", flush=True)
                    if fails >= 5:
                        print("연속 실패로 중단", flush=True)
                        break
                if i % 10 == 0:
                    save("company_info.json", info)
            browser.close()
        save("company_info.json", info)

    if not args.no_homepage:
        pages = [(k, v["homepage"]) for k, v in info.items() if v.get("homepage") and not v.get("home_checked")]
        print(f"홈페이지: {len(pages)}곳", flush=True)
        with ThreadPoolExecutor(max_workers=8) as ex:
            for (k, _), res in zip(pages, ex.map(lambda kv: homepage(kv[1]), pages)):
                info[k].update(res)
        save("company_info.json", info)
    got = sum(1 for v in info.values() if v.get("csn"))
    print(f"끝: 기업정보 {got}곳, 소개 문구 {sum(1 for v in info.values() if v.get('desc'))}곳, 인증 표기 {sum(1 for v in info.values() if v.get('certs'))}곳")
    return 0


if __name__ == "__main__":
    sys.exit(main())
