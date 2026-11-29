import importlib.util
import unittest
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "news_guard.py"
SPEC = importlib.util.spec_from_file_location("btc_news_guard", PATH)
NEWS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(NEWS)


class NewsRiskKeywordTests(unittest.TestCase):
    def is_risk(self, headline):
        return any(term in headline.lower() for term in NEWS.RISK_TERMS)

    def test_trump_archive_alone_does_not_mark_broad_news_monitor_healthy(self):
        self.assertFalse(NEWS.broad_news_coverage_available(None))
        self.assertFalse(NEWS.broad_news_coverage_available(""))

    def test_broad_news_feed_alone_does_not_complete_required_monitoring(self):
        self.assertTrue(NEWS.broad_news_coverage_available("Google News RSS public fallback"))
        self.assertFalse(NEWS.required_news_coverage_available("Google News RSS public fallback", False))

    def test_broad_news_and_trump_posts_are_both_required(self):
        self.assertTrue(NEWS.required_news_coverage_available("GDELT DOC public API", True))
        self.assertFalse(NEWS.required_news_coverage_available(None, True))
        self.assertFalse(NEWS.required_news_coverage_available("GDELT DOC public API", False))

    def test_generic_bitcoin_headline_does_not_trigger_event_lock(self):
        self.assertFalse(self.is_risk("bitcoin market update today"))

    def test_person_or_country_mention_alone_does_not_trigger_lock(self):
        for headline in ("Donald Trump speaks today", "Iran economic update",
                         "Israel market reaction", "China announces a meeting"):
            self.assertFalse(self.is_risk(headline), headline)

    def test_material_macro_and_geopolitical_terms_are_retained(self):
        for headline in ("Federal Reserve emergency rate decision", "Iran missile attack",
                         "Trump announces new tariff", "major crypto exchange hack"):
            self.assertTrue(self.is_risk(headline), headline)


if __name__ == "__main__":
    unittest.main()
