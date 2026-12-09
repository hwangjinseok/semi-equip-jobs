"""고용24(워크넷) 검색 결과에서 공고를 읽는다. collect.py 가 불러 쓴다.

사람인·잡코리아에 올리지 않고 고용24에만 올리는 회사의 공고를 받기 위한 것이다.
robots.txt 가 막지 않은 검색 결과 화면만 읽는다. 로그인이 필요한 화면은 읽지 않는다.
"""
import re
import urllib.parse
from datetime import date, timedelta
from html import unescape

SOURCE = "고용24"
BASE = "https://www.work24.go.kr"
SEARCH_URL = BASE + "/wk/a/b/1200/retriveDtlEmpSrchList.do?srcKeyword={kw}&resultCnt=50&pageIndex={page}"
PAGES = 2   # 검색어마다 읽는 쪽수(한 쪽에 50건, 새로 올라온 순)

SIDO = {"서울특별시": "서울", "부산광역시": "부산", "대구광역시": "대구", "인천광역시": "인천", "광주광역시": "광주",
        "대전광역시": "대전", "울산광역시": "울산", "세종특별자치시": "세종", "경기도": "경기", "강원특별자치도": "강원",
        "강원도": "강원", "충청북도": "충북", "충청남도": "충남", "전북특별자치도": "전북", "전라북도": "전북",
        "전라남도": "전남", "경상북도": "경북", "경상남도": "경남", "제주특별자치도": "제주"}


def text_of(fragment):
    return re.sub(r"\s+", " ", unescape(re.sub(r"<!--.*?-->|<[^>]+>", " ", fragment or "", flags=re.S))).strip()


def cell(row, name):
    m = re.search(r'<li class="%s">(.*?)</li>' % name, row, re.S)
    return m.group(1) if m else ""


def pay_of(text):
    """'연봉 2,600 만원 ~ 3,000 만원' -> '연봉 2,600~3,000만원'"""
    m = re.match(r"(연봉|월급|일급|시급)\s*([\d,]+)\s*(만원|원)(?:\s*~\s*([\d,]+)\s*(만원|원))?", text)
    if not m:
        return ""
    kind, low, unit, high = m.group(1), m.group(2), m.group(3), m.group(4)
    return f"{kind} {low}{'~' + high if high and high != low else ''}{unit}"


def parse(html):
    items = []
    for row in re.split(r'<tr id="list\d+">', html)[1:]:
        row = row.split("</tr>")[0]
        chk = re.search(r'id="chkboxWantedAuthNo\d+" value="([^"]+)"', row)
        href = re.search(r'href="(/wk/a/b/1500/[^"]+)"', row)
        if not chk or not href:
            continue
        parts = unescape(chk.group(1)).split("|", 3)
        if len(parts) < 4 or not parts[0] or not parts[3].strip():
            continue
        member = [text_of(x) for x in re.findall(r"<span[^>]*>(.*?)</span>", cell(row, "member"), re.S)]
        end = re.search(r"마감일\s*:\s*(\d{4}-\d{2}-\d{2})", row)
        posted = re.search(r"등록일\s*:\s*(\d{4}-\d{2}-\d{2})", row)
        words = text_of(cell(row, "site")).split()
        # 다른 기관이 올린 공고는 근무지가 '충남 등', '경기' 처럼 짧게 적혀 있다
        sido = (SIDO.get(words[0]) or (words[0] if words[0] in SIDO.values() else "")) if words else ""
        words = [w for w in words if w != "등"]
        items.append({
            "idx": parts[0], "corp": parts[2].strip(), "title": parts[3].strip(),
            "career": next((x for x in member if re.match(r"신입|경력|관계없음", x)), ""),
            "education": next((x for x in member if re.search(r"학력|졸|고교|대학|석사|박사", x)), ""),
            "salary": pay_of(text_of(cell(row, "dollar"))),
            "region": " ".join([sido] + words[1:2]) if sido else "", "sido": sido,
            "end": end.group(1) if end else None, "posted": posted.group(1) if posted else None,
            "url": BASE + unescape(href.group(1)),
        })
    return items


def search(page, fetch, keyword, pageno=1):
    resp = fetch(page, SEARCH_URL.format(kw=urllib.parse.quote(keyword), page=pageno))
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}")
    html = page.content()
    if 'id="list1"' not in html and "검색결과가 없습니다" not in html and "srcKeyword" not in html:
        raise RuntimeError("검색 결과 화면이 아님")
    return parse(html)


def record(item, owner, classify):
    """owner: (회사 id, 표시 이름, 직접 넣은 회사인지) 또는 None"""
    career = item["career"].replace("관계없음", "경력무관")
    end = item["end"]
    if end and end > (date.today() + timedelta(days=365)).isoformat():   # 마감일을 몇 해 뒤로 적어 둔 공고는 상시 채용이다
        end = None
    rec = {
        "id": "work24-" + item["idx"],
        "source": SOURCE,
        "company_id": owner[0] if owner else None,
        "company": owner[1] if owner else re.sub(r"\(주\)|㈜|주식회사", "", item["corp"]).strip(),
        "registered": bool(owner and owner[2]),
        "title": item["title"],
        "job": classify(item["title"]),
        "entry": ("신입" in career) or ("경력무관" in career),
        "career": career,
        "education": item["education"],
        "employment": "",
        "region": item["region"],
        "sido": item["sido"],
        "deadline": end,
        "deadline_text": "" if end else "채용 시 마감",
        "posted": item["posted"],
        "url": item["url"],
    }
    if item["salary"]:
        rec["salary"] = item["salary"]
    return rec
