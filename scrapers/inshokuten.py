"""
求人飲食店ドットコム（job.inshokuten.com）の関東エリア新着一覧から店舗を集める。

- 飲食店専門サイトのため、業種は「外食」のみ。
- 一覧は新着順。1ページ20店舗前後（広告枠の重複あり）。
- 求人ページに電話番号は載っていないので、電話番号は Googleマップ補完に任せる。
- 詳細ページから「運営」会社名を取り、legal_name の初期値にする。
- サイト負担を抑えるため、1回の実行で「未収集の店舗」最大 INSHOKUTEN_MAX_NEW 件（既定 300）、
  一覧は最大 INSHOKUTEN_MAX_PAGES ページ（既定 40）までとし、robots.txt で止められた詳細ページは読まない。
"""
import asyncio
import logging
import os
import re
from datetime import datetime

from playwright.async_api import BrowserContext

from models.lead import Lead
from scrapers.base import BaseScraper
from storage.database import is_seen

logger = logging.getLogger(__name__)

BASE_URL = "https://job.inshokuten.com"
LIST_PATH = "/kanto/work/"
DETAIL_ID_RE = re.compile(r"/work/detail/(\d+)")
# 店名の後ろの説明書き「（12タップの樽生…）」を外す（Googleマップの名前照合のため）
TRAILING_NOTE_RE = re.compile(r"\s*[（(][^（）()]*[）)]\s*$")
KANTO_PREFS = ("東京都", "神奈川県", "千葉県", "埼玉県", "茨城県", "栃木県", "群馬県")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        return default


class InshokutenScraper(BaseScraper):
    site_name = "飲食店ドットコム"

    def __init__(self, semaphore: asyncio.Semaphore):
        super().__init__(semaphore)
        self.max_new = _env_int("INSHOKUTEN_MAX_NEW", 300)
        self.max_pages = _env_int("INSHOKUTEN_MAX_PAGES", 40)
        self.disallowed: list[str] = []

    async def _load_robots(self, context: BrowserContext) -> None:
        try:
            res = await context.request.get(f"{BASE_URL}/robots.txt", timeout=15000)
            text = await res.text()
            self.disallowed = [
                line.split(":", 1)[1].strip()
                for line in text.splitlines()
                if line.lower().startswith("disallow:") and line.split(":", 1)[1].strip()
            ]
            logger.info(f"[{self.site_name}] robots.txt の除外 {len(self.disallowed)}件を読み込み")
        except Exception as e:
            logger.warning(f"[{self.site_name}] robots.txt 取得失敗（詳細ページは読まずに続行）: {e}")
            self.disallowed = ["/"]

    def _allowed(self, path: str) -> bool:
        for rule in self.disallowed:
            if rule == "/" or path == rule or path.startswith(rule + "?") or (
                rule.endswith("/") and path.startswith(rule)
            ):
                return False
        return True

    # 6業種ループは使わず、外食だけを集める
    async def scrape(self, context: BrowserContext) -> list[Lead]:
        await self._load_robots(context)
        try:
            return await self.scrape_industry(context, "外食")
        except Exception as e:
            logger.error(f"[{self.site_name}] 収集エラー: {e}")
            return []

    async def scrape_industry(self, context: BrowserContext, industry: str) -> list[Lead]:
        leads: list[Lead] = []
        seen_ids: set[str] = set()
        skipped_seen = 0

        for page_no in range(1, self.max_pages + 1):
            if len(leads) >= self.max_new:
                break
            url = f"{BASE_URL}{LIST_PATH}" if page_no == 1 else f"{BASE_URL}{LIST_PATH}?indexLink={page_no}"

            page = await context.new_page()
            try:
                await self.safe_goto(page, url)
                cards = await page.evaluate(
                    """() => [...document.querySelectorAll('.shopCassette__content')].map(c => {
                        const a = c.querySelector('a.shopCassette__storeName');
                        const prof = {};
                        c.querySelectorAll('th.shopCassette__profileHeading').forEach(th => {
                            const td = th.nextElementSibling;
                            prof[th.innerText.replace(/\\s/g, '')] = td ? td.innerText.trim() : '';
                        });
                        return {
                            name: a ? a.innerText.trim() : '',
                            href: a ? a.getAttribute('href') : '',
                            address: prof['勤務地'] || '',
                            gyotai: prof['業態'] || '',
                            text: c.innerText.slice(0, 400),
                        };
                    })"""
                )
            except Exception as e:
                logger.error(f"[{self.site_name}] 一覧ページのエラー {url}: {e}")
                break
            finally:
                await page.close()

            if not cards:
                logger.info(f"[{self.site_name}] {page_no}ページ目に求人なし。終了")
                break

            for c in cards:
                if len(leads) >= self.max_new:
                    break
                m = DETAIL_ID_RE.search(c.get("href") or "")
                name = TRAILING_NOTE_RE.sub("", (c.get("name") or "").strip()) or (c.get("name") or "").strip()
                address = (c.get("address") or "").split("\n")[0].strip()
                if not m or not name or m.group(1) in seen_ids:
                    continue
                seen_ids.add(m.group(1))
                if not address.startswith(KANTO_PREFS):
                    continue
                if is_seen(name, address):
                    skipped_seen += 1
                    continue
                leads.append(
                    Lead(
                        company_name=name,
                        address=address,
                        phone="",
                        industry=industry,
                        source_site=self.site_name,
                        source_url=url,
                        detail_url=f"{BASE_URL}/kanto/work/detail/{m.group(1)}",
                        job_text=f"{c.get('gyotai', '')} {c.get('text', '')}"[:400],
                        collected_at=datetime.now().isoformat(),
                    )
                )

        logger.info(
            f"[{self.site_name}] 一覧から新規 {len(leads)}件（既に収集済みで除外 {skipped_seen}件）"
        )
        return leads

    async def enrich(self, context: BrowserContext, leads: list[Lead]) -> None:
        """詳細ページから運営会社名を取り、legal_name の初期値にする（電話番号は載っていない）"""
        targets = [l for l in leads if l.detail_url]
        found = 0
        for i, lead in enumerate(targets, 1):
            path = lead.detail_url.removeprefix(BASE_URL)
            if not self._allowed(path):
                continue
            page = await context.new_page()
            try:
                await self.safe_goto(page, lead.detail_url, timeout=20000)
                operator = await page.evaluate(
                    """() => {
                        for (const th of document.querySelectorAll('th')) {
                            if (th.innerText.trim() !== '運営') continue;
                            const td = th.nextElementSibling;
                            return td ? td.innerText.trim() : '';
                        }
                        return '';
                    }"""
                )
                if operator:
                    lead.legal_name = operator[:100]
                    found += 1
            except Exception as e:
                logger.debug(f"[{self.site_name}] 詳細補完エラー {lead.detail_url}: {e}")
            finally:
                await page.close()
            if i % 50 == 0:
                logger.info(f"[{self.site_name}] 詳細ページ {i}/{len(targets)}件（運営会社 {found}件）")
        logger.info(f"[{self.site_name}] 詳細ページ補完完了: {len(targets)}件中 運営会社 {found}件")
