import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import authority as a  # noqa: E402

KR = "Will South Korea's crypto capital gains tax be delayed again instead of taking effect in January 2027?"
KRQ = ["South Korea crypto capital gains tax delay", "가상자산 과세 유예 국회 통과"]


class Authority(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(a.authority_tier("https://news.kbs.co.kr/news/pc/view/view.do?ncd=8728761"), "major")
        self.assertEqual(a.authority_tier("https://www.moef.go.kr/x"), "official")
        self.assertIsNone(a.authority_tier("https://dazabi.com/a"))

    def test_non_article(self):
        for u in ["https://www.wsj.com/livecoverage/stock-market-today-dow-sp-500",
                  "https://www.bbc.com/sport/football/belgian-pro-league/table",
                  "https://www.reuters.com/graphics/BRAZIL-ELECTION/RESULTS/x/",
                  "https://markets.ft.com/data/etfs/tearsheet/summary?s=USYH:MIL:EUR",
                  "https://www.nytimes.com/interactive/2026/elections/voter-trends.html"]:
            self.assertFalse(a.is_article(u), u)
        self.assertTrue(a.is_article("https://www.reuters.com/world/swiss-elect-marco-chiesa-2026-12-08/"))

    def test_on_topic_korean(self):
        self.assertTrue(a.on_topic("‘가상자산 소득 과세 2년 더 유예’ 소득세법 개정안, 국회 본회의 통과", KR, KRQ))
        self.assertFalse(a.on_topic("암호화폐 시장 들썩…테라 사태 이전 수준 회복", KR, KRQ))

    def test_on_topic_english(self):
        q = "Will the men's winner of the Valencia Marathon on Dec 6, 2026 finish in under 2:03:00?"
        self.assertFalse(a.on_topic("Stock market today: Dow, S&P 500, Nasdaq", q, [q]))
        q2 = "Will Anthropic IPO at a valuation over $2 trillion?"
        self.assertFalse(a.on_topic("DeepSeek weighs $250 billion IPO valuation", q2, [q2]))   # entity-only miss
        self.assertTrue(a.on_topic("Korea seeks another delay to crypto tax until 2029", KR, KRQ))

    def test_entity_alone_not_on_topic(self):
        q = "Will Nvidia be a top 5 US market cap company at end of June 2027?"
        self.assertFalse(a.on_topic("Nvidia unveils new chip at CES", q, [q]))

    def test_search_offline(self):
        fake = [{"title": "‘가상자산 소득 과세 2년 더 유예’ 소득세법 개정안, 국회 본회의 통과",
                 "url": "https://news.kbs.co.kr/news/pc/view/view.do?ncd=8728761", "date": None},
                {"title": "Stock market today", "url": "https://www.wsj.com/livecoverage/x", "date": None},
                {"title": "가상자산 과세 유예", "url": "https://dazabi.com/a", "date": None}]
        out = a.search(KR, KRQ, bing=lambda q: fake)
        self.assertEqual([x["url"] for x in out], [fake[0]["url"]])


if __name__ == "__main__":
    unittest.main()
