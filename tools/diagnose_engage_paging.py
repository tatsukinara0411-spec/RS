"""enゲージの2ページ目以降が取れない原因を調べる。

1ページ目は60件取れるのに2ページ目が0件になるため、ページ送りのURLの形を
いくつか試して、どれならカードが出るかを確かめる。
"""
import asyncio

from playwright.async_api import async_playwright

BASE = "https://en-gage.net/user/search/"
KEYWORD = "警備"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

CANDIDATES = [
    ("現行 page=2", f"{BASE}?searchKey={KEYWORD}&pref=13&page=2"),
    ("pageNo=2", f"{BASE}?searchKey={KEYWORD}&pref=13&pageNo=2"),
    ("p=2", f"{BASE}?searchKey={KEYWORD}&pref=13&p=2"),
    ("offset=60", f"{BASE}?searchKey={KEYWORD}&pref=13&offset=60"),
    ("start=60", f"{BASE}?searchKey={KEYWORD}&pref=13&start=60"),
    ("pathページ /2/", f"{BASE}2/?searchKey={KEYWORD}&pref=13"),
]


async def count_cards(page):
    for sel in ("li.row.row--company", "[class*='row--company']", ".md_card .cardContent", ".md_card"):
        n = len(await page.query_selector_all(sel))
        if n:
            return n, sel
    return 0, "-"


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--no-sandbox", "--disable-blink-features=AutomationControlled"])
        ctx = await browser.new_context(
            locale="ja-JP", timezone_id="Asia/Tokyo", user_agent=UA,
            viewport={"width": 1280, "height": 900},
        )

        page = await ctx.new_page()
        url1 = f"{BASE}?searchKey={KEYWORD}&pref=13"
        res = await page.goto(url1, wait_until="domcontentloaded", timeout=45000)
        await asyncio.sleep(10)
        n1, sel1 = await count_cards(page)
        print(f"[1ページ目] 応答{res.status if res else '?'} カード{n1}件 セレクタ{sel1}")

        # ページ送りのリンクが実際にどんなURLなのかを見る
        hrefs = await page.evaluate(
            """() => [...document.querySelectorAll('a')]
                 .map(a => a.getAttribute('href') || '')
                 .filter(h => h.includes('search') && /\\d/.test(h))
                 .slice(0, 30)"""
        )
        print("[ページ内の検索リンク]")
        for h in dict.fromkeys(hrefs):
            print("   ", h)
        await page.close()

        print("\n[ページ送り候補の試行]")
        for label, url in CANDIDATES:
            page = await ctx.new_page()
            try:
                res = await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                await asyncio.sleep(10)
                n, sel = await count_cards(page)
                first = await page.evaluate(
                    """() => { const e = document.querySelector("li.row.row--company, .md_card");
                               return e ? e.innerText.replace(/\\s+/g,' ').slice(0,60) : ''; }"""
                )
                print(f"  {label:16} 応答{res.status if res else '?'} カード{n:3}件 先頭「{first}」")
            except Exception as e:
                print(f"  {label:16} エラー {str(e).splitlines()[0][:70]}")
            finally:
                await page.close()

        await ctx.close()
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
