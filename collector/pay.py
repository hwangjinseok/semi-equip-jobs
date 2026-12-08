"""사람인 기업정보의 연봉 탭에서 평균연봉(사람인 추정치)을 읽어 company_info.json 에 넣는다.

- 로그인 없이 보이는 평균, 최저, 최고만 읽는다. 대졸초임은 로그인해야 보여서 읽지 않는다.
- 한 번 읽은 회사는 90일 뒤에 다시 읽는다. 접근을 거절하면(403, 429) 그 자리에서 멈춘다.
"""
import argparse
import json
import re
import sys
import time
import urllib.parse
from datetime import date, timedelta
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collect  # noqa: E402

PAY_URL = "https://www.saramin.co.kr/zf_user/company-info/view-inner-salary?csn={csn}"
YEAR = re.compile(r'<p class="info_title">\s*(\d{4})년 평균연봉')
AVG = re.compile(r'<p class="average_currency">\s*<em>([\d,]+)</em>')
LOW = re.compile(r'<span class="min_txt">\s*<em>([\d,]+)</em>')
HIGH = re.compile(r'<span class="max_txt">\s*<em>([\d,]+)</em>')
AGAIN_DAYS = 90


def read_pay(page, csn):
    resp = collect.fetch(page, PAY_URL.format(csn=urllib.parse.quote(csn)))
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}")
    html = page.content()
    avg, year = AVG.search(html), YEAR.search(html)
    if not avg or not year or avg.group(1) == "0":
        return None
    low, high = LOW.search(html), HIGH.search(html)
    return {"year": int(year.group(1)), "avg": avg.group(1), "min": low.group(1) if low else "", "max": high.group(1) if high else ""}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--out", default="", help="company_info.json 대신 이 파일에 {id: 결과} 로 모은다")
    args = ap.parse_args()
    info = collect.load("company_info.json", {})
    side = json.loads(Path(args.out).read_text(encoding="utf-8")) if args.out and Path(args.out).exists() else {}
    today = date.today()
    old = (today - timedelta(days=AGAIN_DAYS)).isoformat()
    need = [(cid, v) for cid, v in info.items() if v.get("csn") and v.get("pay_checked", "") < old and cid not in side]
    need.sort(key=lambda x: x[1].get("pay_checked", ""))
    done = 0
    with sync_playwright() as p:
        browser = collect.launch(p)
        page = collect.open_page(browser)
        for cid, v in need[: args.limit]:
            try:
                pay = read_pay(page, v["csn"])
            except Exception as e:
                print("FAIL 평균연봉", cid, str(e).splitlines()[0][:100], flush=True)
                break
            rec = {"pay": pay, "pay_checked": today.isoformat()}
            if args.out:
                side[cid] = rec
                Path(args.out).write_text(json.dumps(side, ensure_ascii=False), encoding="utf-8")
            else:
                v.update(rec)
            done += 1
            time.sleep(collect.DELAY_SEC)
        browser.close()
    if not args.out and done:
        collect.save("company_info.json", info)
    print(f"평균연봉 {done}곳 확인, 남은 회사 {max(len(need) - done, 0)}곳")


if __name__ == "__main__":
    main()
