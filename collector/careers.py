"""회사 자체 채용 사이트의 공고 수집기.

사람인·잡코리아에 공고를 올리지 않는 회사의 공고를 그 회사 채용 사이트에서 읽어
docs/data/careers.json 에 적는다. collect.py 가 이 파일을 공고 목록에 합친다.
읽을 사이트는 collector/career_sites.json 에 적는다.

읽기 전에 robots.txt 를 확인하고, 허용된 화면만 읽는다. 로그인이 필요한 화면은 읽지 않는다.

사용:
    python collector/careers.py            지난 수집 뒤 3시간이 지났으면 수집
    python collector/careers.py --force    바로 수집
    python collector/careers.py --only kolmar,ak
"""
import argparse
import json
import re
import time
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import datetime, timedelta
from html import unescape
from pathlib import Path

from playwright.sync_api import sync_playwright

from collect import (DELAY_SEC, KST, QUALITY_TITLE, USER_AGENT, classify, fetch, launch, load, norm, open_page, save)

EVERY_HOURS = 3
SOURCE = "자사 채용 사이트"
CONFIG = json.loads((Path(__file__).resolve().parent / "career_sites.json").read_text(encoding="utf-8"))
SITES = CONFIG["sites"]
# 받지 않는 제목(화장품 사이트: 소프트웨어·광고 QA)
SKIP = re.compile(CONFIG["skip"], re.I) if CONFIG.get("skip") else None
# 여러 직무를 한 공고로 묶어 올린 제목. 제목 기준에 안 맞아도 본문의 모집 직무가 맞으면 받는다
BUNDLE = bool(CONFIG.get("bundle"))
UMBRELLA = re.compile(r"수시|공개\s*채용|공채|신입\s*사원|경력\s*사원|신입.{0,8}경력|각\s*부문|전\s*부문|부문별|직무별|인재\s*(?:모집|채용)|사원\s*(?:모집|채용)")
# 제목에 직무가 적힌 공고는 묶음 공고로 보지 않는다
NAMED = re.compile(r"영업|마케팅|디자인|연구|개발|생산|제조|물류|구매|자재|회계|재무|인사|총무|상담|판매|매장|기획|홍보|법무|포장|설비|공무|매니저|담당자|엔지니어|R&D|(?<![A-Za-z])(?:MD|CS|SCM|IT)(?![A-Za-z])")
# 모집 직무로 적힌 품질만 본다. "서비스 품질 관리", "일정·원가·품질 관리"처럼 다른 직무의 업무로 적힌 것은 뺀다
ROLE = re.compile(r"(?<!서비스\s)품질\s*(?:보증|경영|검사|팀|본부|부문|파트|담당)"
                  r"|(?<!서비스\s)품질\s*관리\s*(?:팀|부(?!서)|파트|담당|직|사원|원(?!가)|자(?!료)|책임|\(|Q[AC]|[:：]|신입|경력|모집|채용|[0-9○Oo]\s*명)"
                  r"|(?<![A-Za-z])Q[AC](?![A-Za-z])")
BUNDLE_MAX = 10      # 한 번에 본문을 열어 보는 묶음 공고 수 상한
EXTRA_MAX = 15       # 목록 첫 쪽에 없는 공고를 한 사이트에서 한 번에 열어 보는 수 상한
SOFT_SEC = 8 * 60    # 이 시간이 지나면 목록만 읽고, 공고를 하나씩 여는 일은 다음 번으로 미룬다
HARD_SEC = 14 * 60   # 이 시간이 지나면 남은 사이트는 지난 결과를 그대로 둔다
START = time.time()


def late(limit=SOFT_SEC):
    return time.time() - START > limit

SIDO = {"서울특별시": "서울", "부산광역시": "부산", "대구광역시": "대구", "인천광역시": "인천", "광주광역시": "광주",
        "대전광역시": "대전", "울산광역시": "울산", "세종특별자치시": "세종", "경기도": "경기", "강원특별자치도": "강원",
        "강원도": "강원", "충청북도": "충북", "충청남도": "충남", "전북특별자치도": "전북", "전라북도": "전북",
        "전라남도": "전남", "경상북도": "경북", "경상남도": "경남", "제주특별자치도": "제주"}
SHORT = set(SIDO.values())
NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def region_of(address):
    """'대한민국 서울특별시 마포구 양화로 188' -> ('서울 마포구', '서울')"""
    words = re.sub(r"^대한민국\s*", "", address or "").replace(",", " ").split()
    if not words:
        return "", ""
    sido = SIDO.get(words[0]) or (words[0] if words[0] in SHORT else "")
    if not sido:
        return "", ""
    rest = [w for w in words[1:3] if re.search(r"[시군구]$", w)]
    return " ".join([sido] + rest), sido


def kst(iso):
    """'2026-12-09T14:59:59.000Z' -> (날짜, 시:분). 한국 시간으로 바꾼다."""
    if not iso:
        return None, None
    t = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(KST)
    return t.date().isoformat(), t.strftime("%H:%M")


def career_text(kind, low=None, high=None):
    if kind == "new":
        return "신입"
    if kind == "any":
        return "경력무관"
    if kind == "exp":
        if low and high:
            return f"경력 {low}~{high}년"
        if low:
            return f"경력{low}년↑"
        return "경력"
    return ""


def text_of(fragment):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", fragment or ""))).strip()


def record(site, picked, jid, title, url, career="", employment="", region="", sido="", deadline=None, clock=None, posted=None):
    company, bundle = picked
    # 마감일을 몇 해 뒤로 적어 둔 공고는 상시 채용이다
    if deadline and deadline > (datetime.now(KST).date() + timedelta(days=365)).isoformat():
        deadline, clock = None, None
    rec = {
        "id": f"career-{site['key']}-{jid}",
        "source": SOURCE,
        "site": site["key"],
        "company_id": company["id"],
        "company": company["name"],
        "registered": True,
        "title": title.strip(),
        "job": classify(title),
        "entry": ("신입" in career) or ("경력무관" in career),
        "career": career,
        "education": "",
        "employment": employment,
        "region": region,
        "sido": sido,
        "deadline": deadline,
        "deadline_text": "" if deadline else "채용 시 마감",
        "deadline_time": clock if deadline else None,
        "deadline_time_for": deadline,
        "posted": posted,
        "url": url,
    }
    if bundle:
        rec["bundle"] = True
    return rec


class Robots:
    """사이트마다 robots.txt 를 한 번 받아 두고, 읽어도 되는 주소인지 답한다."""

    def __init__(self):
        self.cache = {}

    def allowed(self, url):
        p = urllib.parse.urlsplit(url)
        root = f"{p.scheme}://{p.netloc}"
        if root not in self.cache:
            rp = None
            try:
                req = urllib.request.Request(root + "/robots.txt", headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=20) as f:
                    text = f.read().decode("utf-8", "replace")
                if "<html" not in text[:500].lower():   # robots.txt 자리에 화면이 오는 곳은 정해 둔 규칙이 없는 곳
                    rp = urllib.robotparser.RobotFileParser()
                    rp.parse(text.splitlines())
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    rp = False
            except Exception:
                rp = None
            time.sleep(1)
            self.cache[root] = rp
        rp = self.cache[root]
        if rp is False:
            return False
        return True if rp is None else rp.can_fetch(USER_AGENT, url)


def next_data(page, url):
    resp = fetch(page, url)
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}")
    m = NEXT_DATA.search(page.content())
    if not m:
        raise RuntimeError("목록이 들어 있지 않은 화면")
    return json.loads(m.group(1))


# ---------- 그리팅 ----------
def greeting(page, site, pick):
    data = next_data(page, site["base"] + "/")
    openings = None
    for q in data["props"]["pageProps"].get("dehydratedState", {}).get("queries", []):
        if q.get("queryKey") == ["openings"]:
            openings = q["state"].get("data") or []
    if openings is None:
        raise RuntimeError("공고 목록을 찾지 못함")
    out = []
    for o in openings:
        picked = pick(o.get("title", ""))
        if not picked:
            continue
        pos = ((o.get("openingJobPosition") or {}).get("openingJobPositions") or [{}])[0]
        c = pos.get("jobPositionCareer") or {}
        career = {"NEW_COMER": career_text("new"), "NOT_MATTER": career_text("any"),
                  "EXPERIENCED": career_text("exp", c.get("careerFrom"), c.get("careerTo"))}.get(c.get("careerType"), "")
        emp = {"FULL_TIME_WORKER": "정규직", "CONTRACT_WORKER": "계약직", "INTERN_WORKER": "인턴"}.get(
            (pos.get("jobPositionEmployment") or {}).get("employmentType"), "")
        region, sido = region_of((pos.get("workspacePlace") or {}).get("place"))
        day, clock = kst(o.get("dueDate"))
        out.append(record(site, picked, o["openingId"], o["title"], f"{site['base']}/ko/o/{o['openingId']}",
                          career, emp, region, sido, day, clock, kst(o.get("openDate"))[0]))
    return out, len(openings), len(openings)


def greeting_body(page, url):
    data = next_data(page, url)
    for q in data["props"]["pageProps"].get("dehydratedState", {}).get("queries", []):
        if "getOpeningById" in json.dumps(q.get("queryKey")):
            return text_of(json.dumps(q["state"].get("data"), ensure_ascii=False).replace("\\u003c", "<").replace("\\u003e", ">"))
    return ""


# ---------- 나인하이어 ----------
def nh_record(site, r, pick):
    title = r.get("externalTitle") or r.get("title") or ""
    picked = pick(title)
    if not picked:
        return None
    c = r.get("career") or {}
    rng = c.get("range") or {}
    kind = {"experienced": "exp", "irrelevant": "any"}.get(c.get("type"), "new" if "new" in str(c.get("type")) else "")
    career = career_text(kind, rng.get("over") or None, rng.get("below") or None)
    emp = "·".join(x for x in ({"full_time": "정규직", "contractor": "계약직", "intern": "인턴"}.get(e, "") for e in r.get("employmentType") or []) if x)
    region, sido = region_of(((r.get("jobLocations") or [{}])[0]).get("addressName"))
    day, clock = kst(r.get("endAt"))
    return record(site, picked, r["addressKey"], title, f"{site['base']}/job_posting/{r['addressKey']}",
                  career, emp, region, sido, day, clock, kst((r.get("reception") or {}).get("startAt") or r.get("createdAt"))[0])


def ninehire(page, site, pick, robots, memo, stamp):
    data = next_data(page, site["base"] + site.get("list", "/"))
    fallback = data["props"]["pageProps"].get("jobPostingsFallback") or {}
    if not fallback:
        # 공고 목록이 다른 쪽에 있는 사이트: 채용 공고로 보이는 쪽을 세 곳까지 열어 본다
        pages = (data["props"]["pageProps"].get("homepageProps") or {}).get("homepage", {}).get("pages") or []
        names = [p.get("pageUrl") for p in pages if p.get("pageUrl") and re.search(r"채용|공고|recruit|career|job|apply|position", (p.get("title") or "") + " " + p["pageUrl"], re.I)]
        for name in names[:3]:
            time.sleep(DELAY_SEC)
            url = site["base"] + "/" + name.lstrip("/")
            if not robots.allowed(url):
                continue
            fallback = next_data(page, url)["props"]["pageProps"].get("jobPostingsFallback") or {}
            if fallback:
                break
    if not fallback:
        raise RuntimeError("공고 목록을 찾지 못함")
    out, total, first = {}, 0, set()
    for block in fallback.values():
        total = max(total, block.get("count") or 0)
        for r in block.get("results") or []:
            first.add(r["addressKey"])
            if r.get("status") == "in_progress":
                rec = nh_record(site, r, pick)
                if rec:
                    out[r["addressKey"]] = rec
    read = len(first)
    # 첫 쪽에 다 안 나온 사이트는 사이트맵에 적힌 공고를 하나씩 열어 본다. 닫힌 공고와 받지 않는 제목은 적어 두고 다시 열지 않는다
    smap = site["base"] + "/sitemap.xml"
    if total > len(first) and robots.allowed(smap):
        time.sleep(DELAY_SEC)
        resp = fetch(page, smap)
        keys = re.findall(r"/job_posting/([\w-]+)", page.content()) if resp.status == 200 else []
        opened = 0
        for key in dict.fromkeys(keys):
            if key in first:
                continue
            seen = memo.get(key)
            if seen and (seen["closed"] or not pick(seen["title"])):
                continue
            if opened >= EXTRA_MAX or late():
                break
            opened += 1
            time.sleep(DELAY_SEC)
            try:
                r = next_data(page, f"{site['base']}/job_posting/{key}")["props"]["pageProps"].get("recruitment") or {}
            except Exception:
                continue
            title = r.get("externalTitle") or r.get("title") or ""
            closed = r.get("status") != "in_progress" or not r.get("jobPostingIsActive", True) or bool(r.get("closedAt"))
            memo[key] = {"title": title, "closed": closed, "at": stamp}
            read += 1
            if not closed and r.get("addressKey"):
                rec = nh_record(site, r, pick)
                if rec:
                    out[key] = rec
    return list(out.values()), total, read


def ninehire_body(page, url):
    post = next_data(page, url)["props"]["pageProps"].get("jobPosting") or {}
    return text_of(post.get("content"))


# ---------- 석세스팩터스(아모레퍼시픽) ----------
def successfactors(page, site, pick, robots):
    out, seen, rows, starts, done = [], set(), 0, [0], set()
    while starts and len(done) < 6:
        start = starts.pop(0)
        done.add(start)
        url = f"{site['base']}/search/?q=&startrow={start}"
        if not robots.allowed(url):
            raise RuntimeError("robots.txt 가 막은 주소")
        resp = fetch(page, url)
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
        html = page.content()
        for block in re.split(r'(?=<div class="row job job-row)', html)[1:]:
            a = re.search(r'<a class="jobTitle-link[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
            if not a:
                continue
            href, title = unescape(a.group(1)), text_of(a.group(2))
            jid = re.search(r"/(\d+)/?$", href)
            if not jid or jid.group(1) in seen:
                continue
            seen.add(jid.group(1))
            rows += 1
            desk = text_of(re.split(r"sub-section-(?:tablet|mobile)", block)[0])
            m = re.search(r"회사\s*(.*?)\s*지역\s*(.*?)\s*근무 유형\s*(.*?)\s*공고 마감일\s*(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})", desk)
            picked = pick(title, m.group(1) if m else "")
            if not picked:
                continue
            place = re.sub(r",\s*KR$", "", m.group(2)).strip() if m else ""
            day = f"{m.group(4)}-{int(m.group(5)):02d}-{int(m.group(6)):02d}" if m else None
            lead = re.match(r"\[(신입|경력|인턴)[^\]]*\]", title)
            career = {"신입": "신입", "경력": "경력", "인턴": "신입"}.get(lead.group(1), "") if lead else ""
            out.append(record(site, picked, jid.group(1), title, site["base"] + urllib.parse.quote(href, safe="/%&;="),
                              career, m.group(3).strip() if m else "", place, place if place in SHORT else "", day))
        for s in re.findall(r"startrow=(\d+)", html):
            if int(s) not in done and int(s) not in starts:
                starts.append(int(s))
        time.sleep(DELAY_SEC)
    return out, rows, rows


def plain_body(page, url):
    resp = fetch(page, url)
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}")
    return text_of(re.sub(r"<script.*?</script>|<style.*?</style>", " ", page.content(), flags=re.S))


# ---------- 마이다스 리크루터 ----------
RC_ITEM = 'main li > a[href*="/career/jobs/"]'
RC_READ = "els => els.map(a => ({href: a.getAttribute('href'), text: a.innerText}))"


def recruiter_page(browser):
    """목록을 화면이 그린 뒤에야 볼 수 있어, 이 채용 시스템만 스크립트를 켜고 읽는다."""
    ctx = browser.new_context(locale="ko-KR", user_agent=USER_AGENT)

    def route(r):
        host = urllib.parse.urlsplit(r.request.url).netloc
        if not host.endswith("recruiter.co.kr") or r.request.resource_type in ("image", "font", "media"):
            return r.abort()
        return r.continue_()

    ctx.route("**/*", route)
    return ctx, ctx.new_page()


def recruiter(browser, site, pick, robots):
    if not robots.allowed("https://api-recruiter.recruiter.co.kr/position/v1/jobflex"):
        raise RuntimeError("robots.txt 가 막은 주소")
    ctx, page = recruiter_page(browser)
    try:
        resp = page.goto(site["base"] + "/career/home", wait_until="domcontentloaded", timeout=30000)
        if resp is None or resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status if resp else '응답 없음'}")
        page.wait_for_selector('a[href^="/career/"]', timeout=25000, state="attached")
        links = page.eval_on_selector_all('a[href^="/career/"]', "els => els.map(a => ({href: a.getAttribute('href'), text: a.textContent.trim()}))")
        path = next((l["href"] for l in links if re.fullmatch(r"채용\s*공고", l["text"]) and re.fullmatch(r"/career/[\w-]+", l["href"])), None)
        if not path:
            raise RuntimeError("채용공고 목록 주소를 찾지 못함")
        if not robots.allowed(site["base"] + path):
            raise RuntimeError("robots.txt 가 막은 주소")
        time.sleep(DELAY_SEC)
        resp = page.goto(site["base"] + path, wait_until="domcontentloaded", timeout=30000)
        if resp is None or resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status if resp else '응답 없음'}")
        try:
            page.wait_for_selector(RC_ITEM, timeout=20000)
        except Exception:
            pass   # 접수 중인 공고가 하나도 없는 날
        # 접수상태를 고르는 칸이 있는 사이트는 접수중만 고른다. 없는 사이트는 진행 중인 공고만 보여 준다.
        # 고르지 못하면 보이는 공고를 그대로 읽고, 아래에서 접수마감·접수전인 것을 뺀다
        time.sleep(3)
        try:
            page.get_by_text("접수상태", exact=True).first.click(timeout=6000)
            page.locator("button", has_text=re.compile(r"^\s*접수중\s*$")).first.click(timeout=6000)
            time.sleep(3)
            page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            page.keyboard.press("Escape")
        out, rows, pageno = [], 0, 1
        while True:
            for it in page.eval_on_selector_all(RC_ITEM, RC_READ):
                lines = [x.strip() for x in it["text"].splitlines() if x.strip()]
                jid = re.search(r"/career/jobs/(\d+)", it["href"] or "")
                if not jid or not lines or "접수마감" in lines or "접수전" in lines:
                    continue
                rows += 1
                names = [x for x in lines if not re.match(r"접수중|접수마감|접수전|\(새 창\)|\d{4}\.\d{2}\.\d{2}", x)]
                if not names:
                    continue
                named = [x for x in names if x.startswith("[")]
                title = named[0] if named else (names[0] if lines[0] != names[0] else max(names, key=len))
                lead = re.match(r"\s*\[([^\]]+)\]", title)
                picked = pick(title, lead.group(1) if lead else None)
                if not picked or any(x["id"].endswith("-" + jid.group(1)) for x in out):
                    continue
                joined = " ".join(lines)
                end = re.search(r"~\s*(\d{4})\.(\d{2})\.(\d{2})(?:\s+(\d{2}:\d{2}))?", joined)
                begin = re.search(r"(\d{4})\.(\d{2})\.(\d{2})\s*~", joined)
                career = next((x for x in lines if re.fullmatch(r"신입|경력|신입/경력|경력\s*무관", x)), "")
                out.append(record(site, picked, jid.group(1), title, site["base"] + "/career/jobs/" + jid.group(1),
                                  career.replace("/", "·").replace(" ", ""), "", "", "",
                                  "-".join(end.groups()[:3]) if end else None, end.group(4) if end else None,
                                  "-".join(begin.groups()) if begin else None))
            pageno += 1
            nxt = page.locator(f'li[aria-label="{pageno}페이지"]')
            if pageno > 10 or nxt.count() == 0:
                break
            time.sleep(DELAY_SEC)
            nxt.first.click()
            page.wait_for_selector(f'li[aria-label="{pageno}페이지"][aria-current="page"]', timeout=15000)
            time.sleep(2)
        return out, rows, rows
    finally:
        ctx.close()


def recruiter_body(browser, url):
    ctx, page = recruiter_page(browser)
    try:
        resp = page.goto(url, wait_until="domcontentloaded", timeout=30000)
        if resp is None or resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status if resp else '응답 없음'}")
        time.sleep(6)
        return re.sub(r"\s+", " ", page.inner_text("main"))
    finally:
        ctx.close()


# ---------- LG 그룹 채용 ----------
LG_ITEM = ".job-card-title"
LG_READ = """els => els.map(t => { const card = t.parentElement.parentElement; const sp = card.querySelectorAll(':scope > div:first-child span');
  return {company: sp[0] ? sp[0].textContent.trim() : '', dday: sp[1] ? sp[1].textContent.trim() : '', title: t.textContent.trim(),
          tags: Array.from(card.querySelectorAll('button:not([aria-label])')).map(b => b.textContent.trim())}; })"""
LG_OPEN_MAX = 6   # 한 번에 열어 보는 공고 수 상한(공고 주소는 열어 봐야 알 수 있다)


def lg_open(page, site):
    """그룹 공고 목록에서 이 회사 것만 고른 화면을 연다."""
    resp = page.goto(site["base"] + site["list"], wait_until="domcontentloaded", timeout=40000)
    if resp is None or resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status if resp else '응답 없음'}")
    lg_filter(page, site)


def lg_filter(page, site):
    page.wait_for_selector(LG_ITEM, timeout=30000, state="attached")
    time.sleep(3)
    if page.locator(f'button[aria-label="{site["pick_name"]} 필터 제거"]').count():
        return
    page.get_by_text("회사별", exact=True).first.click(timeout=8000)
    time.sleep(1)
    page.get_by_text(site["pick_name"], exact=True).first.click(timeout=8000)
    time.sleep(1)
    page.get_by_role("button", name="검색").last.click(timeout=8000)
    page.wait_for_selector(f'button[aria-label="{site["pick_name"]} 필터 제거"]', timeout=10000)
    time.sleep(4)


def lg(browser, site, pick, memo, checked, stamp, today):
    """목록을 화면이 그린 뒤에야 볼 수 있어 스크립트를 켜고 읽는다. 공고 주소와 본문은 공고를 한 번 열어서 적어 둔다."""
    ctx = browser.new_context(locale="ko-KR", user_agent=USER_AGENT)

    def route(r):
        host = urllib.parse.urlsplit(r.request.url).netloc
        if not host.endswith("careers.lg.com") or r.request.resource_type in ("image", "font", "media"):
            return r.abort()
        return r.continue_()

    ctx.route("**/*", route)
    page = ctx.new_page()
    try:
        lg_open(page, site)
        items = []
        for pageno in range(1, 6):
            if pageno > 1:
                nxt = page.get_by_role("button", name=str(pageno), exact=True)
                if nxt.count() == 0:
                    break
                time.sleep(DELAY_SEC)
                nxt.first.click(timeout=8000)
                time.sleep(4)
            items += [i for i in page.eval_on_selector_all(LG_ITEM, LG_READ) if i["company"] == site["pick_name"]]
        out, opened, keys = [], 0, set()
        for it in items:
            picked = pick(it["title"])
            if not picked:
                continue
            m = re.fullmatch(r"D-(\d+)", it["dday"])
            day = (today + timedelta(days=int(m.group(1)))).isoformat() if m else (today.isoformat() if it["dday"].upper() == "D-DAY" else None)
            key = it["title"] + "|" + (day or "")
            keys.add(key)
            if key not in memo:
                if opened >= LG_OPEN_MAX or late():
                    continue
                try:
                    time.sleep(DELAY_SEC)
                    if opened:
                        page.go_back(wait_until="domcontentloaded", timeout=30000)
                        lg_filter(page, site)
                    opened += 1
                    page.locator(LG_ITEM, has_text=it["title"]).first.click(timeout=8000)
                    page.wait_for_url("**/apply/detail?id=*", timeout=15000)
                    page.wait_for_function("document.body.innerText.includes('지원 마감')", timeout=20000)
                    time.sleep(2)
                    body = re.sub(r"\s+", " ", page.inner_text("body"))
                    end = re.search(r"지원 마감\s*~?\s*(\d{4})\.(\d{2})\.(\d{2})(?:\s+(\d{2}:\d{2}))?", body)
                    begin = re.search(r"지원 시작\s*(\d{4})\.(\d{2})\.(\d{2})", body)
                    memo[key] = {"id": re.search(r"id=(\d+)", page.url).group(1), "role": bool(ROLE.search(body)),
                                 "deadline": "-".join(end.groups()[:3]) if end else day, "clock": end.group(4) if end else None,
                                 "posted": "-".join(begin.groups()) if begin else None, "at": stamp}
                except Exception as e:
                    print("FAIL 공고 열기", it["title"][:30], str(e).splitlines()[0][:100], flush=True)
                    continue
            seen = memo[key]
            tags = it["tags"] + ["", "", ""]
            region, sido = region_of(tags[2])
            rec = record(site, picked, seen["id"], it["title"], f"{site['base']}/apply/detail?id={seen['id']}",
                         tags[0].replace("/", "·"), "", region, sido, seen["deadline"], seen["clock"], seen["posted"])
            if picked[1]:
                checked[rec["id"]] = seen["role"]
            out.append(rec)
        for key in [k for k in memo if k not in keys]:
            del memo[key]
        return out, len(items), len(items)
    finally:
        ctx.close()


# 묶음 공고 후보: 제목에서 회사 이름과 "2026년 하반기 신입 및 경력사원 채용" 같은 말을 빼면 남는 것이 없는 공고.
# 직무나 부서가 적힌 공고("RA 인허가 경력사원 모집")는 그 직무만 뽑는 공고다
FILLER = re.compile(r"\d+|년도?|월|차|분기|상반기|하반기|신입|경력|인턴|사원|직원|인재|수시|상시|공개|공채|대졸|채용|모집|영입|각|전|부문별?|직무별?|분야별?"
                    r"|및|무관|정규직|계약직|전환형|체험형|연계형|그룹|대규모|[\W_]")


def bare_title(title, names=()):
    t = title
    for n in sorted((n for n in names if n), key=len, reverse=True):
        t = re.sub(re.escape(n), "", t, flags=re.I)
        t = re.sub(re.escape(re.sub(r"\(주\)|㈜|주식회사", "", n).strip()) or "$^", "", t, flags=re.I)
    return len(FILLER.sub("", t)) <= 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--only", default="")
    args = ap.parse_args()

    now = datetime.now(KST)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%S+09:00")
    prev = load("careers.json", {})
    if not args.force and not args.only and prev.get("at"):
        if now - datetime.fromisoformat(prev["at"]) < timedelta(hours=EVERY_HOURS):
            print("지난 수집 뒤 3시간이 지나지 않아 건너뜀")
            return

    companies = {c["id"]: c for c in load("companies.json", [])}
    by_alias = {}
    for c in companies.values():
        for a in c["aliases"]:
            by_alias[norm(a)] = c
    only = {k for k in args.only.split(",") if k}
    prev_posts = {}
    for p in prev.get("postings", []):
        prev_posts.setdefault(p["site"], []).append(p)
    prev_sites = {s["key"]: s for s in prev.get("sites", [])}
    checked = {k: v for k, v in prev.get("checked", {}).items() if v is False or prev.get("role_v") == 2}   # 본문을 열어 본 묶음 공고: 공고 id -> 모집 직무가 맞는지
    memo = dict(prev.get("memo", {}))         # 목록 첫 쪽 밖의 공고: 사이트 -> 공고 -> 제목과 닫힘 여부

    robots = Robots()
    postings, sites, budget = [], [], BUNDLE_MAX
    with sync_playwright() as p:
        browser = launch(p)
        page = open_page(browser)
        for site in SITES:
            if site["company"] not in companies:
                continue
            if only and site["key"] not in only:
                postings += prev_posts.get(site["key"], [])
                if site["key"] in prev_sites:
                    sites.append(prev_sites[site["key"]])
                continue
            home = companies[site["company"]]

            def pick(title, name=None, home=home, site=site):
                """받을 공고이면 (회사, 묶음 공고인지) 를 돌려준다."""
                if SKIP and SKIP.search(title):
                    return None
                company = by_alias.get(norm(name)) if (name and site.get("by_name")) else home
                if not company:
                    return None
                if QUALITY_TITLE.search(title):
                    return company, False
                if BUNDLE and UMBRELLA.search(title) and bare_title(title, [company["name"]] + list(company.get("aliases") or [])):
                    return company, True
                return None

            ok, err, found, total, got, empty = True, "", [], 0, 0, False
            try:
                if late(HARD_SEC):
                    raise RuntimeError("시간이 모자라 다음 번에 읽음")
                if not robots.allowed(site["base"] + site.get("list", "/")):
                    raise RuntimeError("robots.txt 가 막은 주소")
                if site["kind"] == "greeting":
                    found, total, got = greeting(page, site, pick)
                elif site["kind"] == "ninehire":
                    found, total, got = ninehire(page, site, pick, robots, memo.setdefault(site["key"], {}), stamp)
                elif site["kind"] == "sf":
                    found, total, got = successfactors(page, site, pick, robots)
                elif site["kind"] == "lg":
                    found, total, got = lg(browser, site, pick, memo.setdefault(site["key"], {}), checked, stamp, now.date())
                else:
                    found, total, got = recruiter(browser, site, pick, robots)
                # 묶음 공고는 본문을 한 번만 열어 모집 직무가 맞는지 본다. 아직 못 본 것은 다음 번에 본다
                kept = []
                for rec in found:
                    if not rec.get("bundle"):
                        kept.append(rec)
                        continue
                    if rec["id"] not in checked and budget > 0 and not late() and robots.allowed(rec["url"]):
                        budget -= 1
                        time.sleep(DELAY_SEC)
                        try:
                            if site["kind"] == "greeting":
                                body = greeting_body(page, rec["url"])
                            elif site["kind"] == "ninehire":
                                body = ninehire_body(page, rec["url"])
                            elif site["kind"] == "sf":
                                body = plain_body(page, rec["url"])
                            else:
                                body = recruiter_body(browser, rec["url"])
                            checked[rec["id"]] = bool(ROLE.search(body))
                        except Exception as e:
                            print("FAIL 묶음 공고", rec["id"], str(e).splitlines()[0][:100], flush=True)
                    if checked.get(rec["id"]):
                        kept.append(rec)
                found = kept
                # 지난번에 공고가 있던 곳이 갑자기 한 건도 안 읽히면 화면이 덜 그려진 것일 수 있다. 한 번은 지난 결과를 두고 다음 번에 다시 본다
                before = prev_sites.get(site["key"], {})
                if got == 0 and before.get("read") and not before.get("empty"):
                    empty = True
                    raise RuntimeError("공고가 한 건도 읽히지 않음")
            except Exception as e:
                ok, err = False, str(e).splitlines()[0][:120]
                found = prev_posts.get(site["key"], [])   # 이번에 못 읽은 곳은 지난 결과를 그대로 둔다
            postings += found
            sites.append({"key": site["key"], "company_id": home["id"], "name": home["name"], "url": site["base"],
                          "ok": ok, "found": len(found), "total": total, "read": got if not empty else prev_sites[site["key"]]["read"],
                          "empty": empty, "error": err, "at": stamp})
            print(("OK  " if ok else "FAIL"), home["name"], f"받은 공고 {len(found)}건 / 읽은 공고 {got}건 / 전체 {total}건", err, flush=True)
            time.sleep(DELAY_SEC)
        browser.close()

    open_ids = {p["id"] for p in postings}
    checked = {k: v for k, v in checked.items() if v is False or k in open_ids}   # 닫힌 공고의 기록은 지운다(아닌 것으로 본 기록은 남긴다)
    save("careers.json", {"at": stamp, "sites": sites, "postings": postings, "checked": checked, "role_v": 2, "memo": memo})
    print(f"자사 채용 사이트 {sum(1 for s in sites if s['ok'])}/{len(sites)}곳, 공고 {len(postings)}건")


if __name__ == "__main__":
    main()
