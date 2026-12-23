from abc import ABC, abstractmethod
import asyncio
import logging
import os
from typing import Optional

from playwright.async_api import Page, Browser, BrowserContext

from models.lead import Lead
from utils.rate_limiter import polite_delay
from utils.industry import classify_industry

logger = logging.getLogger(__name__)

INDUSTRIES = ["警備", "運輸", "外食", "販売", "介護", "建設"]
# 1サイトあたり1回の収集上限。SCRAPE_TARGET_COUNT で変えられる
TARGET_COUNT = int(os.environ.get("SCRAPE_TARGET_COUNT") or 1800)


class BaseScraper(ABC):
    site_name: str = ""
    # キーワードが無ければ「その他」にする業種（カテゴリに別業種が混ざるサイト向け）
    strict_industries: set[str] = set()

    def __init__(self, semaphore: asyncio.Semaphore):
        self.semaphore = semaphore
        self.per_industry = TARGET_COUNT // len(INDUSTRIES)
        # 0件のときに理由が分かるよう、サイトの応答を記録する（番号→回数）
        self.status_counts: dict[int, int] = {}
        self.last_title: str = ""

    @abstractmethod
    async def scrape_industry(self, context: BrowserContext, industry: str) -> list[Lead]:
        ...

    async def enrich(self, context: BrowserContext, leads: list[Lead]) -> None:
        """詳細ページから電話番号・住所を補完する(対応サイトのみ上書き実装)"""
        return

    async def scrape(self, context: BrowserContext) -> list[Lead]:
        all_leads: list[Lead] = []

        for industry in INDUSTRIES:
            try:
                logger.info(f"[{self.site_name}] {industry} スクレイピング開始")
                leads = await self.scrape_industry(context, industry)
                leads = leads[:self.per_industry]
                for lead in leads:
                    # 求人ページの番号は応募受付用のことが多いので「代表番号」とは分けて持つ
                    if lead.phone and not lead.listing_phone:
                        lead.listing_phone = lead.phone
                        lead.phone = ""
                    # 検索した業種ではなく、カードの文字から業種を付け直す
                    lead.industry = classify_industry(lead.job_text, industry, industry in self.strict_industries)
                all_leads.extend(leads)
                logger.info(f"[{self.site_name}] {industry}: {len(leads)}件取得")
            except Exception as e:
                logger.error(f"[{self.site_name}] {industry} でエラー: {e}")

        return all_leads[:TARGET_COUNT]

    async def safe_goto(self, page: Page, url: str, timeout: int = 30000):
        async with self.semaphore:
            response = await page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            status = response.status if response else 0
            self.status_counts[status] = self.status_counts.get(status, 0) + 1
            try:
                self.last_title = (await page.title())[:80]
            except Exception:
                self.last_title = ""
            if status >= 400:
                logger.warning(f"[{self.site_name}] サイトの応答が {status} でした: {url}")
            await polite_delay()

    def access_report(self) -> str:
        """サイトの応答のまとめ（例: 応答 200:3回, 403:2回 / 最後に開いたページ「403 Forbidden」）"""
        counts = ", ".join(f"{k or '応答なし'}:{v}回" for k, v in sorted(self.status_counts.items())) or "記録なし"
        return f"応答 {counts} / 最後に開いたページ「{self.last_title}」"

    def refused_count(self) -> int:
        """アクセス拒否(403)・回数制限(429)の回数"""
        return self.status_counts.get(403, 0) + self.status_counts.get(429, 0)
