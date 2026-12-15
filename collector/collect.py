"""반도체 장비 회사 공고 수집기.

docs/data/companies.json 에 등록된 회사의 사람인 공고를 확인해
docs/data/postings.json 과 docs/data/status.json 을 갱신한다.

사용:
    python collector/collect.py              전체 수집
    python collector/collect.py --limit 3    앞의 3개 회사만(시험용)
    python collector/collect.py --no-discovery   새 회사 찾기 생략
"""
import argparse
from html import unescape
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

import work24

ROOT = Path(__file__).resolve().parent.parent
# 화장품 품질 채용 사이트의 수집기를 가져와 반도체 장비용 설정(SITE = "semi")으로 돌린다
SITE = "semi"
DATA = ROOT / "docs" / "data"
KST = timezone(timedelta(hours=9))

# 수집기 이름을 밝히고 접속한다. 일반 브라우저로 위장하지 않는다.
USER_AGENT = "semi-equip-jobs-bot/0.1 (+https://github.com/hwangjinseok/semi-equip-jobs)"
SEARCH_URL = "https://www.saramin.co.kr/zf_user/search/recruit?searchword={kw}&recruitPageCount=40"
VIEW_URL = "https://www.saramin.co.kr/zf_user/jobs/relay/view?rec_idx={idx}"
COMPANY_URL = "https://www.saramin.co.kr/zf_user/company-info/view?csn={csn}"
DETAIL_URL = "https://www.saramin.co.kr/zf_user/jobs/view?rec_idx={idx}"   # 마감 시간이 적힌 공고 상세
CLOSING = re.compile(r"<dt[^>]*>\s*마감일\s*</dt>\s*<dd>\s*(\d{4})\.(\d{2})\.(\d{2})\s+(\d{2}):(\d{2})")
MAX_NEW_COMPANIES = 10   # 한 번에 새로 확인하는 회사 수 상한
AGENCY = re.compile(r"헤드헌팅|인재|파견|아웃소싱|인력|서치펌|채용대행")
# 회사 이름, 사람인 업종, 사업 내용으로 채용 대행사를 가린다
AGENCY_NAME = re.compile(r"맨파워|에이치알|(?<![A-Za-z])HR(?![A-Za-z])|(?<!리)[서써]치|헤드헌|커리어|휴먼|리소스|아데코|스태핑|스탭스|유니에스|제니엘")
AGENCY_INDUSTRY = re.compile(r"고용 알선|인사관리|경영 컨설팅업")
AGENCY_BUSINESS = re.compile(r"헤드헌팅|채용대행|인사컨설팅")
# 회사 탭에 넣을 화장품 회사인지 볼 때 쓰는 낱말(화장비누는 화장품이다)
COSMETIC_COMPANY = re.compile(r"화장품|코스메틱|뷰티|cosmetic|비누", re.I)
DELAY_SEC = 2.5
DISCOVERY_PAGES = 3   # 사람인 검색어마다 읽는 쪽수(한 쪽에 40건)
W24_KEYWORDS = ["반도체 장비", "반도체 설비"]   # 고용24 검색어
CLOSED_MARK = re.compile(r"채용정보는\s*마감\s*되었습니다|마감되었습니다")   # 사람인, 잡코리아 공고 상세에 뜨는 마감 안내
LIVE_AFTER_HOURS = 20   # 검색에서 이만큼 안 보인 공고는 상세 화면에서 접수 중인지 확인한다
W24_AGENCY = re.compile(r"파트너스|컨설팅|스카우트|핸즈인핸즈|채용대행")   # 고용24에 다른 회사 공고를 대신 올리는 곳
# 제목에 직무가 적힌 공고는 묶음 공고로 보지 않는다
NAMED = re.compile(r"영업|마케팅|디자인|연구|개발|생산|제조|물류|구매|자재|회계|재무|인사|총무|상담|판매|매장|기획|홍보|법무|포장|설비|공무|매니저|담당자|엔지니어|R&D|(?<![A-Za-z])(?:MD|CS|SCM|IT)(?![A-Za-z])")
W24_BY_NAME = False   # 제목에 업종이 없어도 회사 이름이 회사 목록에 있으면 받는지
BUDGET_SEC = 60 * 60   # 회사별 검색에 쓰는 시간 상한. 넘으면 남은 회사는 다음 실행으로 넘긴다

RETRY_WAIT = 6        # 접속이 끊기거나 늦으면 이만큼 쉬고 한 번만 더 받아 본다
RETRY_MAX = 5         # 지난번에 실패한 회사를 한 번에 몇 곳까지 먼저 다시 확인할지
RETRY_TRIES = 3       # 같은 회사를 연속 몇 번까지 먼저 다시 확인할지. 넘으면 제 차례를 기다린다

JK_SEARCH_URL = "https://www.jobkorea.co.kr/Search/?stext={kw}&tabType=recruit&Page_No={page}"
JK_VIEW_URL = "https://www.jobkorea.co.kr/Recruit/GI_Read/{idx}"
JK_PAGES = 2          # 검색어마다 읽는 쪽수(한 쪽에 20건)
# 검색 화면 본문에 함께 실려 오는 공고 자료에서 등록일과 접수 마감일을 읽는다
JK_ITEM = re.compile(r'\{\\"id\\":\\"(\d+)\\",\\"legacyJobNo\\"[^{}]*?\\"createdAt\\":\\"(\d{4}-\d{2}-\d{2})[^{}]*?'
                     r'\\"applicationPeriod\\":\{\\"start\\":\\"[^"\\]*\\",\\"end\\":\\"(\d{4}-\d{2}-\d{2})')
JK_VALID = re.compile(r'"validThrough":\s*"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})')
JK_EDU = re.compile(r'"educationRequirements":\s*"([^"]*)"')
JK_EMP = re.compile(r'"employmentType":\s*"([^"]*)"')
JK_EMP_KO = {"FULL_TIME": "정규직", "CONTRACTOR": "계약직", "TEMPORARY": "계약직", "INTERN": "인턴", "PART_TIME": "파트타임"}

# 공고 상세에서 읽는 급여와 본문. 본문은 저장하지 않고, 아래 낱말이 나오는지만 남긴다
JK_BODY_URL = "https://www.jobkorea.co.kr/Recruit/GI_Read_Comt_Ifrm?Gno={idx}"
SR_SALARY = re.compile(r"<dt>\s*급여\s*</dt>\s*<dd>(.*?)</dd>", re.S)
JK_SALARY = re.compile(r'<meta name="description" content="[^"]*?급여\s*:\s*([^"]*?)\s*,\s*마감일')
SR_BODY = re.compile(r'<div class="user_content.*?(?=<div class="jv_cont jv_(?!detail))', re.S)
DETAIL_VER = 3   # 아래 낱말 목록을 바꾸면 올린다. 올리면 공고 상세를 한 번씩 다시 읽는다
TAGS = [
    ("CGMP·GMP", r"GMP|우수화장품"),
    ("ISO 22716", r"ISO\s*-?\s*22716"),
    ("ISO 9001", r"ISO\s*-?\s*9001"),
    ("맞춤형화장품조제관리사", r"조제\s*관리사"),
    ("화학분석기사·기능사", r"화학\s*분석\s*(기사|기능사|산업기사)|화학분석"),
    ("품질경영기사", r"품질\s*경영\s*(산업)?\s*기사"),
    ("책임판매관리자", r"책임\s*판매\s*관리자"),
    ("관련 전공", r"전공|학과"),
    ("실사·심사 대응", r"실사|심사\s*대응|감사\s*대응|Audit|오딧"),
    ("문서 관리(SOP·기준서)", r"SOP|기준서|표준서|문서\s*관리|문서\s*작성|제조기록"),
    ("일탈·CAPA", r"일탈|CAPA|시정\s*(및|·|/)?\s*예방"),
    ("변경관리", r"변경\s*관리"),
    ("밸리데이션", r"밸리데이션|validation|적격성"),
    ("클레임·고객 불만", r"클레임|불만|VOC|컴플레인"),
    ("협력사·외주 관리", r"협력\s*(사|업체)|외주|수탁"),
    ("원료·자재 입고검사", r"입고\s*검사|수입\s*검사|원료\s*검사|자재\s*검사|부자재"),
    ("공정·출하 검사", r"공정\s*검사|출하\s*(검사|승인)|완제품\s*검사"),
    ("안정성시험", r"안정성"),
    ("미생물 시험", r"미생물"),
    ("이화학·기기분석", r"이화학|기기\s*분석|HPLC|(?<![A-Za-z])GC(?![A-Za-z])|ICP|UV"),
    ("기능성화장품", r"기능성"),
    ("해외 인허가", r"CPNP|MoCRA|FDA|NMPA|위생허가|인허가|해외\s*인증"),
    ("표시·광고 검토", r"표시\s*[·/ㆍ]?\s*광고|표시\s*사항|라벨"),
    ("영어", r"영어|TOEIC|토익|OPIc|오픽|외국어|어학"),
    ("중국어", r"중국어|HSK"),
    ("엑셀·MS Office", r"엑셀|Excel|MS\s*-?\s*Office|오피스|파워포인트|(?<![A-Za-z])OA(?![A-Za-z])"),
    ("ERP·SAP", r"ERP|SAP|MES"),
    ("운전면허", r"운전"),
    ("인근 거주", r"인근\s*거주|거주자"),
]
TAGS = [(label, re.compile(rx, re.I)) for label, rx in TAGS]
# 본문을 담당업무, 자격요건, 우대사항 단락으로 나눌 때 찾는 소제목
SECTIONS = re.compile(
    r"(?P<work>담당\s*업무|주요\s*업무|업무\s*내용|수행\s*업무|직무\s*내용|모집\s*분야|모집\s*부문)"
    r"|(?P<must>자격\s*요건|지원\s*자격|자격\s*조건|자격\s*사항|필수\s*(?:요건|사항|조건)|응시\s*자격)"
    r"|(?P<plus>우대\s*(?:사항|조건|요건))"
    r"|(?P<etc>근무\s*조건|근무\s*환경|근무\s*형태|복리\s*후생|전형\s*절차|전형\s*방법|접수\s*기간|접수\s*방법|지원\s*방법|제출\s*서류|유의\s*사항|기타\s*사항)")

# 근무 조건. 본문과 함께, 공고 상세의 근무형태·근무일시·복리후생 칸에서도 찾는다
COND = [
    ("기숙사", r"기숙사|사택|숙소\s*(제공|지원|운영)|숙식\s*제공"),
    ("통근버스", r"통근\s*버스|셔틀\s*버스|통근\s*차량|출퇴근\s*(버스|차량)"),
    ("교대근무", r"[2-4]\s*교대|교대\s*(근무|제)|주\s*[/·ㆍ]?\s*야\s*간?\s*(2?\s*교대|근무)"),
    ("식사·식대", r"구내\s*식당|사내\s*식당|[조중석]식\s*(제공|지원)|식사\s*(제공|지원)|식대|식비"),
    ("정규직 전환", r"정규직\s*전환|전환\s*(가능|검토)|전환형"),
]
COND = [(label, re.compile(rx)) for label, rx in COND]
PROBATION = re.compile(r"수습\s*(?:기간)?\s*:?\s*\(?\s*(\d{1,2})\s*개월|수습")
SR_SUMMARY = re.compile(r'<div class="jv_cont jv_summary.*?(?=최저임금|<div class="jv_cont )', re.S)
SR_BENEFIT = re.compile(r'<div class="jv_cont jv_benefit.*?(?=근무지위치|<div class="jv_cont )', re.S)
JK_GUIDE = re.compile(r"모집요강.*?(?=접수기간|기업\s*정보|$)", re.S)

COMPANY_KEYWORDS = ["{name} 품질", "{name} QA"]
DISCOVERY_KEYWORDS = ["화장품 품질보증", "화장품 QA"]

QUALITY_TITLE = re.compile(r"품질|QA|QC|Q\.A|Q\.C|검사원|완제품검사|GMP", re.I)
COSMETIC = re.compile(r"화장품|코스메틱|뷰티|cosmetic", re.I)

EXTRACT_JS = """els => els.map(e => ({
  title: (e.querySelector('.job_tit a')?.innerText || '').trim(),
  corp: (e.querySelector('.corp_name a')?.innerText || '').trim(),
  corp_href: e.querySelector('.corp_name a')?.getAttribute('href') || '',
  date: (e.querySelector('.job_date .date')?.innerText || '').trim(),
  cond: [...e.querySelectorAll('.job_condition > span')].map(s => s.innerText.trim()),
  sector: (e.querySelector('.job_sector')?.innerText || '').trim(),
  idx: e.getAttribute('value') || ''
}))"""


JK_EXTRACT_JS = r"""els => els.map(e => {
  const t = e.querySelector('a[data-sentry-component="Title"]');
  const title = (t?.innerText || '').trim();
  const href = t?.getAttribute('href') || '';
  const chips = [...e.querySelectorAll('[data-sentry-component="GrayChip"]')].map(c => c.innerText.trim());
  const corp = [...e.querySelectorAll('a[href*="GI_Read"]')].map(a => a.innerText.trim()).filter(x => x && x !== title)[0] || '';
  return {idx: (href.match(/GI_Read\/(\d+)/) || [])[1] || '', title, corp, region: chips[0] || '', sector: chips[1] || '', text: e.innerText || ''};
})"""


COMPANY_JS = r"""() => {
  const items = [...document.querySelectorAll('.company_summary_item')].map(e => (e.textContent || '').replace(/\s+/g, ' ').trim());
  const dl = {};
  document.querySelectorAll('dl dt').forEach(dt => {
    const dd = dt.nextElementSibling;
    if (dd) dl[dt.textContent.trim()] = (dd.textContent || '').replace(/\s+/g, ' ').trim();
  });
  return {form: items.find(t => t.includes('기업형태')) || '', industry: dl['업종'] || '', address: dl['주소'] || ''};
}"""


def csn_of(item):
    m = re.search(r"csn=([^&]+)", item.get("corp_href", ""))
    return urllib.parse.unquote(m.group(1)) if m else ""


def auto_id(csn):
    return "s-" + hashlib.md5(csn.encode()).hexdigest()[:10]


def group_of(form):
    if "대기업" in form:
        return "대기업"
    if "중견기업" in form:
        return "중견기업"
    if re.search(r"중소기업|스타트업|벤처", form):
        return "중소기업"
    return "기타"


def fetch_company(page, csn, name):
    resp = page.goto(COMPANY_URL.format(csn=urllib.parse.quote(csn)), wait_until="domcontentloaded", timeout=30000)
    if resp is None or resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status if resp else '응답 없음'}")
    info = page.evaluate(COMPANY_JS)
    address = re.sub(r"\s*지도보기.*$", "", info["address"]).strip()
    return {
        "id": auto_id(csn),
        "name": name,
        "group": group_of(info["form"]),
        "type": "",
        "business": info["industry"],
        "site": " ".join(address.split(" ")[:2]),
        "hiring": "",
        "process": "",
        "career_url": "",
        "saramin_url": COMPANY_URL.format(csn=urllib.parse.quote(csn)),
        "agency": bool(AGENCY.search(info["industry"])),
        "auto": True,
    }


def norm(name):
    return re.sub(r"\(주\)|㈜|주식회사|유한회사|\(유\)|\s", "", name).lower()


def mark_companies(auto, info, postings, listed=()):
    """공고에서 자동으로 들어온 회사에 채용 대행사(agency), 화장품 회사가 아닌 회사(not_cosmetic) 표시를 한다.

    화장품 회사로 보는 근거: 식약처, 협회 목록에 있거나, 회사 이름, 사람인 업종과 사업 내용 중 한 곳에 화장품이 나온다.
    표시된 회사는 회사 탭에 나오지 않는다. 기업정보가 뒤에 채워져 근거가 생기면 다시 나온다.
    돌려주는 값: 공고 제목에도 화장품이 없는 not_cosmetic 회사의 id. 이 회사들의 공고는 공고 목록에도 넣지 않는다.
    """
    def loose(name):   # 남방에프.씨 와 남방에프씨 처럼 점만 다른 이름을 같은 회사로 본다
        return re.sub(r"[.·\-]", "", norm(name))
    listed = {loose(n) for n in listed}
    titles = {}
    for p in postings:
        titles.setdefault(p.get("company_id"), []).append(p.get("title", ""))
    off_topic = set()
    for c in auto:
        i = info.get(c["id"], {})
        industry = c.get("business", "") + " " + i.get("industry", "")
        business = i.get("business", "")
        c["agency"] = bool(AGENCY_NAME.search(c["name"]) or AGENCY.search(industry) or AGENCY_INDUSTRY.search(industry)
                           or AGENCY_BUSINESS.search(business))
        c["not_cosmetic"] = (not c["agency"] and loose(c["name"]) not in listed
                             and not COSMETIC_COMPANY.search(" ".join([c["name"], industry, business])))
        if c["not_cosmetic"] and not COSMETIC_COMPANY.search(" ".join(titles.get(c["id"], []))):
            off_topic.add(c["id"])
    return off_topic


def classify(title):
    """제목에 적힌 말 그대로 나눈다. 품질보증, QA 는 QA. 품질관리, QC, 검사는 QC. 둘 다 적혀 있으면 QA/QC."""
    t = re.sub(r"\s", "", title).upper()
    both = bool(re.search(r"QAC|QA/C", t))
    qa = both or bool(re.search(r"품질보증|QA|Q\.A", t))
    qc = both or bool(re.search(r"품질관리|QC|Q\.C|품질검사|검사원|입고검사|완제품검사|미생물", t))
    if qa and qc:
        return "QA/QC"
    if qa:
        return "QA"
    if qc:
        return "QC"
    return "품질"


SEMI_JOBS = [
    ("CS·필드", r"(?<![A-Z])CSE?(?![A-Z])|C/S|FSE|필드|FIELD|SET-?UP|셋업|유지보수|유지관리|서비스|SERVICE|고객지원|기술지원|TECHNICALSUPPORT|TECHNICIAN|테크니션|"
                r"설비엔지니어|장비엔지니어|기술엔지니어|설치|INSTALL|개조|리펍|REFURB|APPS|APPLICATIONENG"),
    ("공정", r"공정|PROCESS"),
    ("기구설계", r"기구|기계설계|MECHANICAL|메카|캐드|CAD"),
    ("전장·제어", r"전장|전기|제어|PLC|회로|하드웨어|H/W|ELECTRICAL|전자"),
    ("SW", r"S/W|(?<![A-Z])SW(?!QA)(?![A-Z])|소프트웨어|SOFTWARE|개발자|프로그래|펌웨어|F/W|알고리즘|비전|(?<![A-Z])AI(?![A-Z])"),
    ("품질", r"품질|QA(?![A-Z])|(?<![A-Z])QC(?![A-Z])|QUALITY|검사"),
    ("생산·제조", r"생산(?!관리)|제조|조립|ASSY|ASSEMBLY|가공|용접|기술직|현장직|오퍼레이터|제작|배선|CNC|밀링|사상|REPAIR|수리"),
    ("시공·PM", r"시공|공사|공무|BIM|PROJECTMANAGE|(?<![A-Z])PM(?![A-Z])|배관"),
    ("영업", r"영업|SALES|마케팅|MARKETING|해외사업|견적"),
    ("구매·자재", r"구매|자재|물류|SCM|생산관리|출하|운송|배송|수출입|PLANNER"),
    ("경영지원", r"인사|총무|회계|재무|경영|기획|법무|(?<![A-Z])IR(?![A-Z])|전산|(?<![A-Z])IT(?![A-Z])|안전|환경|EHS|보건|비서|보안|특허|사무|행정|서무|내부통제|미화"),
]
SEMI_JOBS = [(label, re.compile(rx)) for label, rx in SEMI_JOBS]


def classify_semi(title):
    """제목에 적힌 직무를 모두 찾아 / 로 잇는다(많아도 셋까지). 연구개발은 연구·선행이 적혀 있거나, 개발인데 다른 기술 직무가 안 잡힐 때만."""
    t = re.sub(r"\s", "", title).upper()
    jobs = [label for label, rx in SEMI_JOBS if rx.search(t)]
    tech = {"CS·필드", "공정", "기구설계", "전장·제어", "SW"}
    if "설계" in t and not {"기구설계", "전장·제어", "SW", "시공·PM"} & set(jobs):
        jobs.insert(0, "기구설계")   # 분야를 안 적은 장비 설계는 기구설계로 본다
    if re.search(r"연구|R&D|선행", t) or ("개발" in t and not tech & set(jobs)):
        jobs.insert(0, "연구개발")
    return "/".join(jobs[:3]) or "기타"


if SITE == "semi":
    TAGS = [
        ("관련 전공", r"전공|학과"),
        ("석사·박사", r"석사|박사"),
        ("기구·기계 설계", r"기구\s*설계|기계\s*설계"),
        ("3D CAD", r"SolidWorks|솔리드\s*웍스|Inventor|인벤터|CATIA|카티아|Creo|(?<![A-Za-z])NX(?![A-Za-z])|3D\s*CAD|3D\s*모델링"),
        ("AutoCAD", r"Auto\s*CAD|오토\s*캐드|2D\s*CAD"),
        ("전장·회로", r"전장|회로|하네스|배선|E-?CAD|EPLAN|도면\s*해독"),
        ("PLC", r"PLC|멜섹|MELSEC|래더|Ladder"),
        ("C·C++·C#", r"C\+\+|C#|C\s*언어|C/C"),
        ("Python", r"파이썬|Python"),
        ("LabVIEW", r"LabVIEW|랩뷰"),
        ("모션·로봇 제어", r"모션\s*제어|로봇|서보|servo"),
        ("진공", r"진공|vacuum"),
        ("플라즈마·RF", r"플라즈마|plasma|(?<![A-Za-z])RF(?![A-Za-z])"),
        ("증착(CVD·ALD·PVD)", r"증착|CVD|ALD|PVD|스퍼터"),
        ("식각", r"식각|에칭|etch"),
        ("포토·노광", r"포토|노광|litho"),
        ("세정·CMP", r"세정|CMP|wet\s*station|클리닝"),
        ("계측·검사", r"계측|metrology|inspection|비전|vision"),
        ("셋업·유지보수", r"셋업|set\s*-?\s*up|유지\s*보수|maintenance|트러블\s*슈팅|trouble|(?<![A-Za-z])[PB]M(?![A-Za-z])"),
        ("고객사 대응·상주", r"고객사|상주|필드|field"),
        ("해외 출장·근무", r"해외\s*(출장|근무|파견|법인)|출장"),
        ("영어", r"영어|TOEIC|토익|OPIc|오픽|외국어|어학"),
        ("중국어", r"중국어|HSK"),
        ("일본어", r"일본어|JLPT|JPT"),
        ("기사·산업기사 자격", r"기사|기능사"),
        ("통계·분석(SPC·DOE)", r"미니탭|Minitab|6\s*시그마|six\s*sigma|SPC|DOE|통계"),
        ("ISO·품질 시스템", r"ISO\s*-?\s*\d{4,5}|QMS|품질\s*시스템"),
        ("SEMI 규격·안전", r"SEMI\s*S\d|인터락|interlock|안전\s*(규격|인증)"),
        ("SECS/GEM", r"SECS|HSMS|(?<![A-Za-z])GEM(?![A-Za-z])"),
        ("엑셀·MS Office", r"엑셀|Excel|MS\s*-?\s*Office|오피스|파워포인트|(?<![A-Za-z])OA(?![A-Za-z])"),
        ("ERP·SAP", r"ERP|SAP|MES"),
        ("운전면허", r"운전"),
        ("병역특례", r"전문연구요원|산업기능요원|병역\s*특례|보충역"),
        ("인근 거주", r"인근\s*거주|거주자"),
    ]
    TAGS = [(label, re.compile(rx, re.I)) for label, rx in TAGS]
    COMPANY_KEYWORDS = ["{name}"]                      # 회사의 공고를 직무 가리지 않고 모두 받는다
    DISCOVERY_KEYWORDS = ["반도체 장비", "반도체장비 엔지니어", "반도체 설비", "반도체 장비 CS", "반도체 장비 설계", "반도체 장비 제어"]
    QUALITY_TITLE = re.compile(r".")
    COSMETIC = re.compile(r"반도체.*(장비|설비)|(장비|설비).*반도체")
    COSMETIC_COMPANY = re.compile(r"반도체.{0,12}(장비|설비|기계)|semiconductor\s*equip", re.I)
    classify = classify_semi


def parse_deadline(text, today):
    if "오늘" in text:
        return today
    if "내일" in text:
        return today + timedelta(days=1)
    m = re.search(r"(\d{1,2})/(\d{1,2})", text)
    if not m:
        return None  # 채용시, 상시
    month, day = int(m.group(1)), int(m.group(2))
    try:
        d = date(today.year, month, day)
    except ValueError:
        return None
    if d < today - timedelta(days=60):
        d = date(today.year + 1, month, day)
    return d


def parse_posted(sector):
    m = re.search(r"(?:등록일|수정일)\s*(\d{2})/(\d{2})/(\d{2})", sector)
    if not m:
        return None
    return f"20{m.group(1)}-{m.group(2)}-{m.group(3)}"


def to_record(item, company, today):
    cond = item["cond"] + ["", "", "", ""]
    region, career, education, employment = cond[0], cond[1], cond[2], cond[3]
    deadline = parse_deadline(item["date"], today)
    return {
        "id": "saramin-" + item["idx"],
        "source": "사람인",
        "company_id": company["id"] if company else (auto_id(csn_of(item)) if csn_of(item) else None),
        "company": company["name"] if company else re.sub(r"\(주\)|㈜|주식회사", "", item["corp"]).strip(),
        "registered": bool(company),
        "title": item["title"],
        "job": classify(item["title"]),
        "entry": ("신입" in career) or ("경력무관" in career),
        "career": career,
        "education": education,
        "employment": employment,
        "region": region,
        "sido": re.sub(r"전체|,", "", region.split(" ")[0]) if region else "",
        "deadline": deadline.isoformat() if deadline else None,
        "deadline_text": item["date"],
        "posted": parse_posted(item["sector"]),
        "url": VIEW_URL.format(idx=item["idx"]),
    }


def fetch(page, url):
    """화면 하나를 받는다. 접속이 끊기거나 늦으면 잠깐 쉬고 한 번만 더 받아 본다.
    접근을 거절하는 응답(403, 429)은 다시 두드리지 않는다."""
    for attempt in (1, 2):
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=30000)
            if resp is not None and resp.status in (403, 429):
                return resp
            if resp is None or resp.status != 200:
                raise RuntimeError(f"HTTP {resp.status if resp else '응답 없음'}")
            return resp
        except Exception:
            if attempt == 2:
                raise
            time.sleep(RETRY_WAIT)


def jk_search(page, keyword, pageno):
    resp = fetch(page, JK_SEARCH_URL.format(kw=urllib.parse.quote(keyword), page=pageno))
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}")
    dates = {m.group(1): (m.group(2), m.group(3)) for m in JK_ITEM.finditer(page.content())}
    out = []
    for i in page.eval_on_selector_all('[data-sentry-component="CardJob"]', JK_EXTRACT_JS):
        if not i["idx"] or not i["title"]:
            continue
        i["posted"], i["end"] = dates.get(i["idx"], (None, None))
        out.append(i)
    return out


def jk_record(item, owner):
    """owner: (회사 id, 표시 이름, 직접 넣은 회사인지) 또는 None"""
    career = ""
    for line in item["text"].split("\n"):
        line = line.strip().split("•")[0].strip()
        if re.match(r"신입|경력", line) and "지원 가능" not in line and len(line) <= 14:
            career = line
    end = item["end"] if item["end"] and item["end"] < "2060" else None   # 상시채용은 먼 날짜로 적혀 있다
    region = item["region"]
    return {
        "id": "jobkorea-" + item["idx"],
        "source": "잡코리아",
        "company_id": owner[0] if owner else None,
        "company": owner[1] if owner else re.sub(r"\(주\)|㈜|주식회사", "", item["corp"]).strip(),
        "registered": bool(owner and owner[2]),
        "title": item["title"],
        "job": classify(item["title"]),
        "entry": ("신입" in career) or ("경력무관" in career),
        "career": career,
        "education": "",
        "employment": "",
        "region": region,
        "sido": region.split(" ")[0] if region else "",
        "deadline": end,
        "deadline_text": "" if end else "상시채용",
        "posted": item["posted"],
        "url": JK_VIEW_URL.format(idx=item["idx"]),
    }


def company_key(rec):
    """회사 이름 표기가 출처마다 조금씩 다른 것을 맞춘다: 괄호 안 영문 이름, 가운뎃점·마침표."""
    return re.sub(r"[\W_]", "", norm(re.sub(r"\(.*?\)|（.*?）", "", rec["company"]))).lower()


def same_company(a, b):
    if a.get("company_id") and a.get("company_id") == b.get("company_id"):
        return True
    x, y = company_key(a), company_key(b)
    if not x or not y:
        return False
    # 잡코리아는 긴 회사 이름을 잘라서 보여 준다
    return x == y or (min(len(x), len(y)) >= 4 and (x.startswith(y) or y.startswith(x)))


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


def same_job_key(rec):
    return norm(rec["company"]) + "|" + re.sub(r"[\W_]", "", rec["title"]).lower()


def search(page, keyword, pageno=1):
    url = SEARCH_URL.format(kw=urllib.parse.quote(keyword)) + (f"&recruitPage={pageno}" if pageno > 1 else "")
    resp = fetch(page, url)
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}")
    title = page.title()
    if "사람인" not in title:
        raise RuntimeError(f"예상과 다른 페이지: {title[:40]}")
    items = page.eval_on_selector_all(".item_recruit", EXTRACT_JS)
    return [i for i in items if i["idx"] and i["title"]]


def plain(html):
    """HTML 에서 글자만 남긴다."""
    t = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S | re.I)
    t = unescape(re.sub(r"<[^>]+>", " ", t))
    return re.sub(r"\s+", " ", t.replace("\xa0", " ")).strip()


def clean_pay(text):
    """급여 칸에 딸려 오는 최저임금 안내 같은 글자를 떼어 낸다."""
    text = re.split(r"\s*(근무형태\s*)?상세\s*보기|\s*최저임금", text)[0]
    return re.sub(r"\s+(?=만?원)", "", text).strip()


def read_body(rec, text, around=""):
    """본문에 나오는 낱말을 표시해 둔다. 본문이 그림뿐이라 글자가 거의 없으면 tags 를 비워 둔다(None).
    around 는 본문 밖의 근무형태·근무일시·복리후생 칸 글자로, 근무 조건을 찾을 때만 함께 본다."""
    text = re.sub(r"상세내용을 입력하세요", " ", text)
    both = around + " " + text
    rec["cond"] = [label for label, rx in COND if rx.search(both)]
    m = PROBATION.search(around) or PROBATION.search(text)
    if m:
        rec["cond"].append("수습 " + str(int(m.group(1))) + "개월" if m.group(1) and 0 < int(m.group(1)) <= 12 else "수습기간")
    rec["tags"] = [label for label, rx in TAGS if rx.search(text)] if len(text) >= 80 else None
    # 소제목이 있는 공고는 단락별로도 남긴다. 소제목이 없으면 그 단락 값은 None
    parts = {"work": "", "must": "", "plus": ""}
    marks = [(m.start(), m.end(), m.lastgroup) for m in SECTIONS.finditer(text)] if rec["tags"] is not None else []
    for i, (a, b, name) in enumerate(marks):
        seg = text[b: marks[i + 1][0] if i + 1 < len(marks) else len(text)]
        if name == "must" and i + 1 < len(marks) and marks[i + 1][2] == "plus" and len(seg.strip(" 및/·,ㆍ&")) < 4:
            name = "both"   # "자격요건 및 우대사항" 처럼 한 제목으로 묶인 경우
            seg = text[marks[i + 1][1]: marks[i + 2][0] if i + 2 < len(marks) else len(text)]
        for key in (("must", "plus") if name == "both" else (name,)):
            if key in parts:
                parts[key] += " " + seg
    for key, seg in parts.items():
        rec["tags_" + key] = [label for label, rx in TAGS if rx.search(seg)] if len(seg.strip()) >= 10 else None
    rec["detail_v"] = DETAIL_VER


def closing_time(page, rec):
    """공고 상세에 적힌 마감 일시를 (날짜, 시각) 으로 돌려준다. 적혀 있지 않으면 (None, None).
    같은 화면에 있는 급여와 본문 낱말도 rec 에 채운다."""
    idx = rec["id"].split("-")[1]
    if rec["source"] == "잡코리아":
        resp = fetch(page, JK_VIEW_URL.format(idx=idx))
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
        html = page.content()
        edu, emp = JK_EDU.search(html), JK_EMP.search(html)
        if edu and not rec.get("education"):
            rec["education"] = edu.group(1)
        if emp and not rec.get("employment"):
            rec["employment"] = JK_EMP_KO.get(emp.group(1), "")
        pay = JK_SALARY.search(html)
        rec["salary"] = clean_pay(unescape(pay.group(1))) if pay else ""
        m = JK_VALID.search(html)
        when = (m.group(1), m.group(2)) if m else (None, None)
        guide = JK_GUIDE.search(plain(html))
        time.sleep(DELAY_SEC)
        resp = fetch(page, JK_BODY_URL.format(idx=idx))   # 본문은 따로 받는 화면에 있다
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status}")
        read_body(rec, plain(page.content()), guide.group(0) if guide else "")
        return when
    resp = fetch(page, DETAIL_URL.format(idx=idx))
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}")
    html = page.content()
    pay = SR_SALARY.search(html)
    rec["salary"] = clean_pay(plain(pay.group(1))) if pay else ""
    body = SR_BODY.search(html)
    read_body(rec, plain(body.group(0)) if body else "",
              " ".join(plain(x.group(0)) for x in (SR_SUMMARY.search(html), SR_BENEFIT.search(html)) if x))
    m = CLOSING.search(html)
    if not m:
        return None, None
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}", f"{m.group(4)}:{m.group(5)}"


def open_page(browser):
    """공고와 기업정보는 본문 문서에 다 들어 있으므로 문서만 받는다.
    그림, 글꼴, 광고와 통계 스크립트는 받지 않아 사람인 쪽 부담도 줄인다."""
    ctx = browser.new_context(locale="ko-KR", user_agent=USER_AGENT, java_script_enabled=False)
    ctx.route("**/*", lambda r: r.continue_() if r.request.resource_type == "document" else r.abort())
    return ctx.new_page()


def launch(p):
    try:
        return p.chromium.launch(headless=True)
    except Exception:
        return p.chromium.launch(channel="chrome", headless=True)


def load(name, default):
    path = DATA / name
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def save(name, obj):
    (DATA / name).write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


WATCHED = ["title", "deadline", "career", "education", "employment", "region"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--batch", type=int, default=0, help="이번에 확인할 회사 수. 지난번에 멈춘 곳부터 이어서 돈다")
    ap.add_argument("--no-discovery", action="store_true")
    ap.add_argument("--discovery-only", action="store_true")
    ap.add_argument("--times", type=int, default=15, help="이번에 마감 시간을 확인할 공고 수 상한")
    ap.add_argument("--live", type=int, default=15, help="이번에 접수 중인지 확인할 공고 수 상한")
    ap.add_argument("--retry-only", action="store_true", help="지난번에 실패한 회사만 다시 확인")
    ap.add_argument("--no-jobkorea", action="store_true")
    args = ap.parse_args()

    now = datetime.now(KST)
    today = now.date()
    stamp = now.strftime("%Y-%m-%dT%H:%M:%S+09:00")

    companies = load("companies.json", [])
    everyone = list(companies)
    prev_status = load("status.json", {})
    cursor = int(prev_status.get("cursor", 0)) % max(len(everyone), 1)
    prev_src = {s["company_id"]: s for s in prev_status.get("sources", []) if s.get("company_id")}

    def fails_of(cid):
        s = prev_src.get(cid, {})
        return s.get("fails", 0 if s.get("ok", True) else 1)

    # 지난번에 실패한 회사는 다음 실행에서 먼저 다시 확인한다. 연속 RETRY_TRIES 번까지만
    retry = [c for c in everyone if 0 < fails_of(c["id"]) < RETRY_TRIES]
    batch_ids = set()
    if args.batch:
        # 회사 목록을 한 묶음씩 돌아가며 확인한다. 한 바퀴 돌면 처음으로 돌아온다
        batch = [everyone[(cursor + i) % len(everyone)] for i in range(min(args.batch, len(everyone)))]
        batch_ids = {c["id"] for c in batch}
        companies = [c for c in retry if c["id"] not in batch_ids][:RETRY_MAX] + batch
    if args.retry_only:
        companies = retry
    if args.limit:
        companies = companies[: args.limit]
    if args.discovery_only:
        companies = []
    auto = load("companies_auto.json", [])
    auto_ids = {c["id"] for c in auto}
    pending = {}          # 새로 본 회사: id -> (csn, 이름)
    wrong_owner = {}      # 이름만 같은 다른 회사의 공고: 공고 id -> 잘못 붙어 있던 회사 id
    by_alias = {}
    for c in load("companies.json", []):
        for a in c["aliases"]:
            by_alias[norm(a)] = c

    # 잡코리아 공고의 회사 이름으로 회사를 찾는 표: 이름 -> (id, 표시 이름, 직접 넣은 회사인지)
    owners = {}
    for c in load("companies_kcia.json", []) + load("companies_gmp.json", []) + auto:
        if not c.get("agency"):
            owners[norm(c["name"])] = (c["id"], re.sub(r"\(주\)|㈜|주식회사", "", c["name"]).strip(), False)
    for a, c in by_alias.items():
        owners[a] = (c["id"], c["name"], True)

    info = load("company_info.json", {})   # enrich.py 가 채운 회사별 기업정보(사람인 회사 번호 포함)
    old = {p["id"]: p for p in load("postings.json", [])}
    jk_ok = False
    w_ok = False
    found = {}            # id -> record
    checked_ok = set()    # 이번에 확인에 성공한 company_id
    discovery_ok = False
    sources = []

    with sync_playwright() as p:
        browser = launch(p)
        page = open_page(browser)

        streak, blocked, started = 0, False, time.time()
        for c in companies:
            if time.time() - started > BUDGET_SEC:
                print("시간 상한에 걸려 남은 회사는 다음 실행으로 넘김", flush=True)
                break
            ok, count, err = True, 0, ""
            for tmpl in COMPANY_KEYWORDS:
                kw = tmpl.format(name=c["name"])
                try:
                    for item in search(page, kw):
                        if (by_alias.get(norm(item["corp"])) or {}).get("id") != c["id"]:
                            continue
                        # 이름만 같은 다른 회사의 공고는 받지 않는다
                        want = info.get(c["id"], {}).get("csn")
                        if want and csn_of(item) and csn_of(item) != want:
                            wrong_owner[to_record(item, c, today)["id"]] = c["id"]
                            continue
                        if not QUALITY_TITLE.search(item["title"]):
                            continue
                        rec = to_record(item, c, today)
                        if rec["id"] not in found:
                            count += 1
                        found[rec["id"]] = rec
                except Exception as e:  # 한 회사가 실패해도 나머지는 계속한다
                    ok, err = False, str(e).splitlines()[0][:120]
                time.sleep(DELAY_SEC)
            if ok:
                checked_ok.add(c["id"])
            streak = 0 if ok else streak + 1
            sources.append({"company_id": c["id"], "name": c["name"], "ok": ok, "found": count, "error": err, "at": stamp,
                            "fails": 0 if ok else fails_of(c["id"]) + 1})
            print(("OK  " if ok else "FAIL"), c["name"], count, err, flush=True)
            if streak >= 3:   # 사람인에 접속이 안 되는 상태면 더 두드리지 않는다
                blocked = True
                print("연속 실패로 수집 중단", flush=True)
                break

        if not args.no_discovery and not blocked:
            discovery_ok = True
            dcount = 0
            short = set()
            for kw, pageno in [(k, n) for k in DISCOVERY_KEYWORDS for n in range(1, DISCOVERY_PAGES + 1)]:
                if (kw, pageno - 1) in short:
                    continue   # 앞 쪽이 다 차지 않았으면 다음 쪽은 없다
                try:
                    items = search(page, kw, pageno)
                    if len(items) < 40:
                        short.update((kw, n) for n in range(pageno, DISCOVERY_PAGES + 1))
                    for item in items:
                        if not QUALITY_TITLE.search(item["title"]):
                            continue
                        if not COSMETIC.search(item["title"] + " " + item["sector"] + " " + item["corp"]):
                            continue
                        if SITE == "semi" and (AGENCY.search(item["corp"]) or AGENCY_NAME.search(item["corp"])):
                            continue   # 파견·아웃소싱 회사의 공고는 받지 않는다
                        c = by_alias.get(norm(item["corp"]))
                        want = info.get(c["id"], {}).get("csn") if c else ""
                        if want and csn_of(item) and csn_of(item) != want:
                            c = None
                        rec = to_record(item, c, today)
                        if not c and rec["company_id"] and rec["company_id"] not in auto_ids:
                            pending[rec["company_id"]] = (csn_of(item), rec["company"])
                        if rec["id"] not in found:
                            dcount += 1
                            found[rec["id"]] = rec
                except Exception as e:
                    discovery_ok = False
                    print("FAIL 새 회사 찾기", kw, str(e).splitlines()[0][:120])
                time.sleep(DELAY_SEC)
            sources.append({"company_id": None, "name": "사람인 검색(" + ", ".join(DISCOVERY_KEYWORDS) + ")", "ok": discovery_ok, "found": dcount, "error": "", "at": stamp})
            print(("OK  " if discovery_ok else "FAIL"), "새 회사 찾기", dcount, flush=True)

        # 잡코리아: 같은 검색어로 찾는다. 사람인에 이미 있는 같은 회사, 같은 제목의 공고는 넣지 않는다
        if not args.no_discovery and not args.no_jobkorea and not args.retry_only:
            jk_ok, jcount, jerr = True, 0, ""
            have = {same_job_key(r) for r in found.values()}
            have |= {same_job_key(r) for r in old.values() if r.get("source") == "사람인" and r["status"] == "open"}
            for kw in DISCOVERY_KEYWORDS:
                seen_ids = set()
                for pageno in range(1, JK_PAGES + 1):
                    try:
                        items = jk_search(page, kw, pageno)
                    except Exception as e:
                        jk_ok, jerr = False, str(e).splitlines()[0][:120]
                        print("FAIL 잡코리아", kw, jerr, flush=True)
                        break
                    finally:
                        time.sleep(DELAY_SEC)
                    fresh = [i for i in items if i["idx"] not in seen_ids]
                    if not fresh:
                        break
                    seen_ids |= {i["idx"] for i in fresh}
                    for item in fresh:
                        if not QUALITY_TITLE.search(item["title"]):
                            continue
                        if not COSMETIC.search(item["title"] + " " + item["sector"] + " " + item["corp"]):
                            continue
                        if AGENCY.search(item["corp"]) or (SITE == "semi" and AGENCY_NAME.search(item["corp"])):
                            continue
                        if norm(item["corp"]) not in owners:
                            # 회사 탭에 없는 회사는 이름만 넣어 둔다. 기업정보는 enrich.py 가 뒤에 채운다
                            name = re.sub(r"\(주\)|㈜|주식회사|\(유\)", "", item["corp"]).strip()
                            cid = "j-" + hashlib.md5(norm(item["corp"]).encode("utf-8")).hexdigest()[:10]
                            if cid not in auto_ids:
                                auto.append({"id": cid, "name": name, "group": "", "type": "", "business": "", "site": " ".join(item["region"].split(" ")[:2]),
                                             "hiring": "", "process": "", "career_url": "", "saramin_url": "", "agency": False, "auto": True})
                                auto_ids.add(cid)
                            owners[norm(item["corp"])] = (cid, name, False)
                        rec = jk_record(item, owners.get(norm(item["corp"])))
                        if same_job_key(rec) in have or rec["id"] in found:
                            continue
                        found[rec["id"]] = rec
                        jcount += 1
                if not jk_ok:
                    break
            sources.append({"company_id": None, "name": "잡코리아 검색(" + ", ".join(DISCOVERY_KEYWORDS) + ")", "ok": jk_ok, "found": jcount, "error": jerr, "at": stamp})
            print(("OK  " if jk_ok else "FAIL"), "잡코리아", jcount, flush=True)

        # 고용24: 같은 검색어로 찾는다. 사람인·잡코리아에 이미 있는 같은 회사, 같은 제목의 공고는 넣지 않는다
        if not args.no_discovery and not args.retry_only:
            w_ok, wcount, werr = True, 0, ""
            have = {same_job_key(r) for r in found.values()}
            have |= {same_job_key(r) for r in old.values() if r.get("source") in ("사람인", "잡코리아") and r["status"] == "open"}
            for kw in W24_KEYWORDS:
                for pageno in range(1, work24.PAGES + 1):
                    try:
                        items = work24.search(page, fetch, kw, pageno)
                    except Exception as e:
                        w_ok, werr = False, str(e).splitlines()[0][:120]
                        print("FAIL 고용24", kw, werr, flush=True)
                        break
                    finally:
                        time.sleep(DELAY_SEC)
                    for item in items:
                        if not QUALITY_TITLE.search(item["title"]):
                            continue
                        # 이 검색은 본문까지 넓게 걸리므로 제목이나 회사 이름으로 한 번 더 거른다
                        if not (COSMETIC.search(item["title"] + " " + item["corp"]) or (W24_BY_NAME and norm(item["corp"]) in owners)):
                            continue
                        if AGENCY.search(item["corp"]) or AGENCY_NAME.search(item["corp"]) or W24_AGENCY.search(item["corp"]):
                            continue
                        if norm(item["corp"]) not in owners:
                            name = re.sub(r"\(주\)|㈜|주식회사|\(유\)", "", item["corp"]).strip()
                            cid = "w-" + hashlib.md5(norm(item["corp"]).encode("utf-8")).hexdigest()[:10]
                            if cid not in auto_ids:
                                auto.append({"id": cid, "name": name, "group": "", "type": "", "business": "", "site": item["region"],
                                             "hiring": "", "process": "", "career_url": "", "saramin_url": "", "agency": False, "auto": True})
                                auto_ids.add(cid)
                            owners[norm(item["corp"])] = (cid, name, False)
                        rec = work24.record(item, owners.get(norm(item["corp"])), classify)
                        if same_job_key(rec) in have or rec["id"] in found:
                            continue
                        have.add(same_job_key(rec))
                        found[rec["id"]] = rec
                        wcount += 1
                    if len(items) < 40:
                        break
                if not w_ok:
                    break
            sources.append({"company_id": None, "name": "고용24 검색(" + ", ".join(W24_KEYWORDS) + ")", "ok": w_ok, "found": wcount, "error": werr, "at": stamp})
            print(("OK  " if w_ok else "FAIL"), "고용24", wcount, flush=True)

        # 새로 본 회사의 기업 규모와 업종을 한 번만 확인해 둔다
        added = 0
        for cid, (csn, name) in list(pending.items())[:MAX_NEW_COMPANIES]:
            try:
                auto.append(fetch_company(page, csn, name))
                auto_ids.add(cid)
                added += 1
            except Exception as e:
                msg = str(e).splitlines()[0][:100]
                if "404" in msg:
                    # 기업정보 페이지가 없는 회사: 이름만 넣어 두고 다시 확인하지 않는다
                    auto.append({"id": cid, "name": name, "group": "기타", "type": "", "business": "", "site": "",
                                 "hiring": "", "process": "", "career_url": "", "saramin_url": "", "agency": False, "auto": True})
                    auto_ids.add(cid)
                    added += 1
                else:
                    print("FAIL 회사 정보", name, msg)
            time.sleep(DELAY_SEC)
        if pending:
            sources.append({"company_id": None, "name": "새 회사 정보 확인", "ok": added == min(len(pending), MAX_NEW_COMPANIES), "found": added, "error": ""})
            print("새 회사", added, "/", len(pending))
        browser.close()

    # 자사 채용 사이트 공고(careers.py 가 읽어 둔 것). 사람인에 같은 회사, 같은 제목으로 이미 있는 것은 넣지 않는다
    careers = load("careers.json", {})
    have = {same_job_key(r) for r in found.values()}
    have |= {same_job_key(r) for r in old.values() if r.get("source") == "사람인" and r["status"] == "open"}
    for rec in careers.get("postings", []):
        if same_job_key(rec) not in have:
            found[rec["id"]] = dict(rec)
    for site in careers.get("sites", []):
        sources.append({"company_id": None, "name": "자사 채용 사이트 · " + site["name"], "ok": site["ok"], "found": site["found"],
                        "error": site["error"], "at": site["at"]})

    listed = {norm(c["name"]) for c in load("companies_kcia.json", []) + load("companies_gmp.json", [])} | set(by_alias)
    off_topic = mark_companies(auto, info, list(old.values()) + list(found.values()), listed)
    if SITE == "semi":   # 파견·아웃소싱 회사로 드러난 곳의 공고도 뺀다
        off_topic |= {c["id"] for c in auto if c.get("agency")}
    auto.sort(key=lambda c: c["name"])
    save("companies_auto.json", auto)

    any_ok = bool(checked_ok) or discovery_ok or jk_ok or w_ok
    result = {}

    # 1. 이번에 보인 공고: 새로 넣거나 고친다
    for pid, rec in found.items():
        prev = old.get(pid)
        if prev is None:
            # 첫 수집 때는 이미 올라와 있던 공고이므로 등록일을 발견일로 쓴다
            first = stamp if old or not rec["posted"] else rec["posted"] + "T00:00:00+09:00"
            # 올라온 지 여러 날 된 공고를 뒤늦게 찾은 경우에는 새 공고로 표시하지 않는다
            if rec["posted"] and rec["posted"] < (today - timedelta(days=2)).isoformat():
                first = rec["posted"] + "T00:00:00+09:00"
            rec.update({"status": "open", "first_seen": first, "last_seen": stamp, "closed_at": None,
                        "changed_at": None, "changes": [], "miss": 0})
        else:
            changes = list(prev.get("changes", []))
            changed_at = prev.get("changed_at")
            for f in ("education", "employment"):   # 목록에 없어 상세에서 채운 값은 이어받는다
                if not rec.get(f) and prev.get(f):
                    rec[f] = prev[f]
            for f in WATCHED:
                if prev.get(f) != rec.get(f):
                    changes.append({"at": stamp, "field": f, "from": prev.get(f), "to": rec.get(f)})
                    changed_at = stamp
            if not rec["registered"] and prev.get("registered"):
                rec["company_id"], rec["company"], rec["registered"] = prev["company_id"], prev["company"], True
            if rec["deadline"] and prev.get("deadline_time_for") == rec["deadline"]:
                rec["deadline_time"], rec["deadline_time_for"] = prev.get("deadline_time"), prev["deadline_time_for"]
            for f in ("salary", "tags", "tags_work", "tags_must", "tags_plus", "cond", "detail_v", "live_at", "gone"):   # 상세에서 읽어 둔 값
                if f in prev:
                    rec[f] = prev[f]
            rec.update({"status": "open", "first_seen": prev["first_seen"], "last_seen": stamp, "closed_at": None,
                        "changed_at": changed_at, "changes": changes[-10:], "miss": 0})
        result[pid] = rec

    # 2. 이번에 안 보인 공고: 확인에 성공한 출처의 것만 마감 여부를 판단한다
    for pid, prev in old.items():
        if pid in result or pid.startswith("manual-"):
            continue
        rec = dict(prev)
        if rec["status"] == "open":
            if pid.startswith("career-"):
                # 채용 사이트의 접수 중 목록에서 빠진 공고는 마감. 못 읽은 사이트의 공고는 careers.py 가 목록에 남겨 둔다
                if careers.get("at"):
                    rec["status"], rec["closed_at"] = "closed", stamp
            elif rec.get("source") in ("잡코리아", "고용24"):
                # 마감일이 없는 공고는 그 검색에 일주일 넘게 안 보이면 마감으로 본다
                last = datetime.fromisoformat(rec["last_seen"])
                if (jk_ok if rec["source"] == "잡코리아" else w_ok) and not rec.get("deadline") and now - last > timedelta(days=7):
                    rec["status"], rec["closed_at"] = "closed", stamp
            elif rec["registered"]:
                verified = rec["company_id"] in checked_ok
                if verified:
                    rec["miss"] = rec.get("miss", 0) + 1
                    if rec["miss"] >= 2:
                        rec["status"], rec["closed_at"] = "closed", stamp
            else:
                last = datetime.fromisoformat(rec["last_seen"])
                if discovery_ok and not rec.get("deadline") and now - last > timedelta(days=7):
                    rec["status"], rec["closed_at"] = "closed", stamp
        result[pid] = rec

    # 3. 직접 넣은 공고
    for m in load("manual.json", []):
        rec = dict(m)
        prev = old.get(rec["id"], {})
        rec.setdefault("source", "자사 채용 사이트")
        rec.setdefault("registered", True)
        rec.setdefault("job", classify(rec["title"]))
        rec.update({"status": "open", "first_seen": prev.get("first_seen", stamp), "last_seen": stamp,
                    "closed_at": None, "changed_at": None, "changes": [], "miss": 0})
        result[rec["id"]] = rec

    # 분류는 매번 제목으로 다시 매긴다
    for rec in result.values():
        if rec.get("source") in ("사람인", "잡코리아", "고용24", "자사 채용 사이트") and not rec["id"].startswith("manual-"):
            rec["job"] = classify(rec["title"])

    # 손으로 고친 값(overrides.json)을 덮어쓴다
    for pid, fields in load("overrides.json", {}).items():
        if pid in result:
            result[pid].update(fields)

    # 화장품과 무관한 회사의 공고는 넣지 않는다
    result = {pid: rec for pid, rec in result.items() if pid.startswith("manual-") or rec.get("company_id") not in off_topic}
    # 회사 정보를 알기 전에 이름만 같은 다른 회사 앞으로 들어온 공고는 뺀다
    result = {pid: rec for pid, rec in result.items() if wrong_owner.get(pid) != rec.get("company_id")}

    # 4. 마감일이 지난 공고는 마감
    for rec in result.values():
        if rec["status"] == "open" and rec.get("deadline") and rec["deadline"] < today.isoformat():
            rec["status"], rec["closed_at"] = "closed", rec["deadline"]

    # 같은 공고가 여러 곳에 올라온 것은 한 건만 남긴다. 사람인, 잡코리아, 고용24, 자사 채용 사이트 순으로, 같은 곳이면 나중에 올라온 것을 남긴다
    rank = {"사람인": 0, "잡코리아": 1, "고용24": 2}
    titles = {}
    for rec in result.values():
        if rec["status"] != "open" or rec["id"].startswith("manual-"):
            continue
        if rec.get("source") == "고용24" and W24_AGENCY.search(rec["company"]):
            rec["status"], rec["closed_at"] = "closed", stamp
            continue
        rec.pop("dup", None)
        titles.setdefault(re.sub(r"[\W_]", "", rec["title"]).lower(), []).append(rec)
    merged = 0
    for same in titles.values():
        if len(same) < 2:
            continue
        same.sort(key=lambda r: r.get("posted") or r["first_seen"][:10], reverse=True)
        same.sort(key=lambda r: rank.get(r.get("source"), 3))
        kept = []
        for rec in same:
            twin = next((k for k in kept if same_company(k, rec)), None)
            # 같은 곳에 근무지만 달리해 나눠 올린 공고는 따로 둔다
            if twin is None or (twin.get("source") == rec.get("source") and twin.get("region") != rec.get("region")):
                kept.append(rec)
                continue
            was = old.get(rec["id"], {})
            rec["status"], rec["closed_at"], rec["dup"] = "closed", was.get("closed_at") if was.get("dup") else stamp, twin["id"]
            merged += 1
    if merged:
        print("겹친 공고", merged, flush=True)

    # 검색에서 사라진 공고가 아직 접수 중인지 상세 화면에서 확인한다. 회사가 일찍 마감한 공고는 마감일 전이라도 닫는다.
    # 직접 넣은 회사의 사람인 공고는 회사별 검색으로 이미 확인하므로 뺀다. 확인한 지 오래된 것부터
    quiet = [r for r in result.values() if r["status"] == "open" and r.get("source") in ("사람인", "잡코리아", "고용24")
             and not (r["source"] == "사람인" and r["registered"])
             and now - datetime.fromisoformat(r["last_seen"]) > timedelta(hours=LIVE_AFTER_HOURS)]
    if blocked:
        quiet = [r for r in quiet if r["source"] != "사람인"]
    quiet.sort(key=lambda r: r.get("live_at") or "")
    if quiet and args.live:
        shut, done, fails, first_err = 0, 0, 0, ""
        refused = set()   # 접근을 거절했거나 연달아 응답이 없는 곳은 이번에는 더 두드리지 않는다
        streak = {}
        with sync_playwright() as p:
            browser = launch(p)
            page = open_page(browser)
            for rec in quiet[: args.live]:
                if rec["source"] in refused:
                    continue
                rec["live_at"] = stamp   # 실패한 공고도 다음에는 뒤로 보내 다른 공고부터 확인한다
                try:
                    idx = rec["id"].split("-", 1)[1]
                    url = rec["url"] if rec["source"] == "고용24" else (JK_VIEW_URL if rec["source"] == "잡코리아" else DETAIL_URL).format(idx=idx)
                    resp = page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    status = resp.status if resp is not None else 0
                    if status in (403, 429):
                        refused.add(rec["source"])
                    if status not in (200, 404, 410):
                        raise RuntimeError(f"HTTP {status or '응답 없음'}")
                    text = plain(page.content())
                    marked = status == 200 and rec["source"] != "고용24" and bool(CLOSED_MARK.search(text))
                    # 마감 안내가 뜨면 바로 닫는다. 화면이 없어졌거나(404) 고용24가 빈 화면을 주면 잠깐의 오류일 수 있으니 두 번 이어질 때 닫는다
                    gone = marked or status != 200 or (rec["source"] == "고용24" and len(text) < 200)
                    rec["gone"] = rec.get("gone", 0) + 1 if gone else 0
                    done += 1
                    streak[rec["source"]] = 0
                    if marked or rec["gone"] >= 2:
                        rec["status"], rec["closed_at"] = "closed", stamp
                        shut += 1
                except Exception as e:
                    fails += 1
                    streak[rec["source"]] = streak.get(rec["source"], 0) + 1
                    if streak[rec["source"]] >= 2:
                        refused.add(rec["source"])
                    first_err = first_err or (rec["id"] + " " + str(e).splitlines()[0][:100])
                    print("FAIL 접수 확인", rec["id"], str(e).splitlines()[0][:100], flush=True)
                time.sleep(DELAY_SEC)
            browser.close()
        sources.append({"company_id": None, "name": "검색에서 사라진 공고 확인", "ok": done > 0 or fails == 0, "found": done, "error": first_err, "at": stamp})
        print("접수 확인", done, "/", len(quiet), "| 마감", shut, "| 실패", fails, flush=True)

    # 5. 공고 상세 화면에서 마감 시각, 급여, 본문 낱말을 한 번 확인해 둔다. 마감이 가까운 것부터
    need = [r for r in result.values() if r["status"] == "open" and r.get("source") in ("사람인", "잡코리아")
            and ((r.get("deadline") and r.get("deadline_time_for") != r["deadline"]) or r.get("detail_v") != DETAIL_VER)]
    need.sort(key=lambda r: r.get("deadline") or "9999")
    if need and args.times and (not blocked or any(r["source"] == "잡코리아" for r in need)):
        if blocked:
            need = [r for r in need if r["source"] == "잡코리아"]
        got = 0
        with sync_playwright() as p:
            browser = launch(p)
            page = open_page(browser)
            for rec in need[: args.times]:
                try:
                    day, clock = closing_time(page, rec)
                    if rec.get("deadline"):
                        rec["deadline_time"] = clock if day == rec["deadline"] else None
                        rec["deadline_time_for"] = rec["deadline"]
                    got += 1
                except Exception as e:
                    print("FAIL 마감 시간", rec["id"], str(e).splitlines()[0][:100], flush=True)
                    if rec["source"] == "사람인":
                        break
                time.sleep(DELAY_SEC)
            browser.close()
        print("마감 시간", got, "/", len(need), flush=True)

    postings = sorted(result.values(), key=lambda r: r["id"])
    if any_ok or not old:
        save("postings.json", postings)

    # 이번에 확인하지 않은 회사는 지난 결과를 그대로 둔다
    seen_now = {s["company_id"]: s for s in sources if s.get("company_id")}
    seen_before = {s["company_id"]: s for s in prev_status.get("sources", []) if s.get("company_id")}
    merged = [seen_now.get(c["id"]) or seen_before.get(c["id"]) for c in everyone]
    sources = [s for s in merged if s] + [s for s in sources if not s.get("company_id")]
    if args.batch and not blocked and not args.discovery_only and not args.retry_only:
        cursor = (cursor + sum(1 for i in seen_now if i in batch_ids)) % max(len(everyone), 1)
    failures = [s for s in sources if not s["ok"]]
    save("status.json", {
        "last_run": stamp,
        # GitHub 에서 돈 수집 시각. 워크플로가 다음 수집을 할지 정할 때 이것만 본다(다른 곳에서 돌린 수집은 세지 않는다)
        "ci_run": stamp if os.environ.get("GITHUB_ACTIONS") else prev_status.get("ci_run"),
        "cursor": cursor,
        "checked_now": [s["name"] for s in seen_now.values()],
        "ok": any_ok,
        "open": sum(1 for r in postings if r["status"] == "open"),
        "closed": sum(1 for r in postings if r["status"] == "closed"),
        "new": sum(1 for r in postings if r["id"] not in old),
        "sources": sources,
        "failures": len(failures),
    })
    print(f"접수 중 {sum(1 for r in postings if r['status'] == 'open')}건, 실패 {len(failures)}곳")
    if not any_ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
