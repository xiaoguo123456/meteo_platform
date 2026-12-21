import unittest

from app.admin_api import _classify_channel


class AnalyticsAttributionTest(unittest.TestCase):
    UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"

    def test_explicit_utm_source_does_not_misclassify_so_substrings(self) -> None:
        # "mcpso" and "solarbe" contain "so" and must remain referral, not search.
        self.assertEqual(_classify_channel(self.UA, "", "mcpso"), ("referral", "utm:mcpso"))
        self.assertEqual(_classify_channel(self.UA, "", "solarbe"), ("referral", "utm:solarbe"))
        self.assertEqual(_classify_channel(self.UA, "", "modelscope"), ("referral", "utm:modelscope"))
        self.assertEqual(_classify_channel(self.UA, "", "06climate"), ("referral", "utm:06climate"))

    def test_explicit_utm_takes_precedence_over_external_referrer(self) -> None:
        self.assertEqual(
            _classify_channel(self.UA, "https://link.zhihu.com/?target=https://meteo.weishenai.cn", "zhihu"),
            ("referral", "utm:zhihu"),
        )
        self.assertEqual(
            _classify_channel(self.UA, "https://meteo.weishenai.cn/weather-api/", "modelscope"),
            ("referral", "utm:modelscope"),
        )

    def test_search_utm_and_natural_search_referrer(self) -> None:
        self.assertEqual(_classify_channel(self.UA, "", "bing"), ("search", "utm:bing"))
        self.assertEqual(_classify_channel(self.UA, "", "baidu_seo"), ("search", "utm:baidu_seo"))
        self.assertEqual(_classify_channel(self.UA, "", "so"), ("search", "utm:so"))
        self.assertEqual(_classify_channel(self.UA, "", "360"), ("search", "utm:360"))
        self.assertEqual(
            _classify_channel(self.UA, "https://cn.bing.com/search?q=meteo", ""),
            ("search", "cn.bing.com"),
        )

    def test_wechat_and_direct_classification(self) -> None:
        self.assertEqual(
            _classify_channel(self.UA + " MicroMessenger/8.0", "", "wechat-power"),
            ("wechat", "utm:wechat-power"),
        )
        self.assertEqual(
            _classify_channel(self.UA, "https://meteo.weishenai.cn/power-forecast/", ""),
            ("direct", ""),
        )
        self.assertEqual(
            _classify_channel(self.UA, "https://github.com/marcelscruz/public-apis", ""),
            ("referral", "github.com"),
        )


if __name__ == "__main__":
    unittest.main()
