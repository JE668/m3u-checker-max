"""输出契约回归：分辨率过滤口径、未知分辨率排序、stats.json 结构。"""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class TestResolutionPolicy(unittest.TestCase):
    def _run(self, resolution_map, strict=False, valid_results=None, min_px=1920 * 1080):
        import utils.output as O
        tmp = tempfile.mkdtemp()
        valid_results = valid_results or {
            "CCTV-1": [
                ("http://h/unknown", 0.5),   # 未知分辨率
                ("http://h/720p", 0.2),      # 低于门槛
                ("http://h/1080p", 0.9),
                ("http://h/4k", 1.2),
            ]
        }
        patches = (
            mock.patch.object(O, "OUTPUT_M3U", os.path.join(tmp, "live.m3u")),
            mock.patch.object(O, "OUTPUT_TXT", os.path.join(tmp, "live.txt")),
            mock.patch.object(O, "LOG_FILE", os.path.join(tmp, "log.txt")),
            mock.patch.object(O, "ADULT_M3U", os.path.join(tmp, "a.m3u")),
            mock.patch.object(O, "ADULT_TXT", os.path.join(tmp, "a.txt")),
            mock.patch.object(O, "M3U_HEADER", "#EXTM3U\n"),
            mock.patch.object(O, "MIN_RESOLUTION", "1920x1080"),
            mock.patch.object(O, "MIN_RESOLUTION_PIXELS", min_px),
            mock.patch.object(O, "RESOLUTION_STRICT", strict),
            mock.patch.object(O, "get_local_logo_url", lambda n: ""),
        )
        for p in patches:
            p.start()
        try:
            out = O.write_outputs(valid_results, ["央视,#genre#"], {"央视,#genre#": list(valid_results)},
                                  [], [], [], [], [], resolution_map=resolution_map)
        finally:
            for p in patches:
                p.stop()
        with open(os.path.join(tmp, "live.m3u"), encoding="utf-8") as f:
            lines = [l.strip() for l in f if l.strip()]
        urls = [l for l in lines if l.startswith("http")]
        return out, urls, lines

    RES = {
        "http://h/unknown": (0, 0),
        "http://h/720p": (1280, 720),
        "http://h/1080p": (1920, 1080),
        "http://h/4k": (3840, 2160),
    }

    def test_known_low_filtered_unknown_kept_and_sorted_last(self):
        out, urls, lines = self._run(self.RES)
        # 720p 被过滤；4K → 1080p → 未知
        self.assertEqual(urls, ["http://h/4k", "http://h/1080p", "http://h/unknown"])
        self.assertEqual(out["resolution_filtered_low"], 1)
        self.assertEqual(out["resolution_unknown_kept"], 1)
        self.assertEqual(out["channels_written"], 1)
        # 已知分辨率的 EXTINF 带 RESOLUTION 属性，未知的不带
        ext = [l for l in lines if l.startswith("#EXTINF")]
        self.assertIn("RESOLUTION=3840x2160", ext[0])
        self.assertNotIn("RESOLUTION=", ext[2])

    def test_strict_mode_drops_unknown(self):
        out, urls, _ = self._run(self.RES, strict=True)
        self.assertEqual(urls, ["http://h/4k", "http://h/1080p"])
        self.assertEqual(out["resolution_unknown_filtered_strict"], 1)
        self.assertEqual(out["resolution_unknown_kept"], 0)

    def test_whitelist_first_even_if_unknown(self):
        valid = {"CCTV-1": [("http://h/1080p", 0.9), ("http://h/wl", -1.0)]}
        res = {"http://h/1080p": (1920, 1080), "http://h/wl": (0, 0)}
        _, urls, _ = self._run(res, valid_results=valid)
        self.assertEqual(urls[0], "http://h/wl")


class TestBuildStats(unittest.TestCase):
    def test_stats_contract(self):
        import main as M
        st = M.build_stats(
            valid_results={"A": [("http://x", 1.0)], "B": [("http://y", 1.0)]},
            cat_order=["c1"], cat_live_counts={"c1": 2, "c2": 0},
            resolution_map={"http://x": (1920, 1080), "http://y": (0, 0)},
            source_stats={"ok": {"http://s1": 1}, "total": {"http://s1": 2}},
            fail_counts={"连接超时": 1},
            logs_whitelist=[], logs_blacklist=["bad"],
            to_test=[("A", "http://x"), ("B", "http://y")],
            adult_count=0,
            out_metrics={"channels_written": 1, "output_urls": 1, "categories_written": 1,
                         "resolution_filtered_low": 0, "resolution_unknown_kept": 1,
                         "resolution_unknown_filtered_strict": 0},
            probe_failures={"timeout": 1},
            epg_report=["🎉 EPG 整合完成！规范频道数: 12，节目数: 34"],
            elapsed=90.0,
        )
        self.assertEqual(st["schema"], 1)
        self.assertEqual(st["channels"]["output"], 1)
        self.assertEqual(st["channels"]["adult"], 0)
        self.assertEqual(st["resolution"]["identified"], 1)
        self.assertEqual(st["resolution"]["distribution"], {"1080p": 1})
        self.assertEqual(st["epg"], {"channels": 12, "programmes": 34})
        self.assertEqual(st["sources"][0]["rate"], 50.0)
        self.assertEqual(st["categories"], [{"name": "c1", "count": 2}])
        self.assertEqual(st["failures"], [{"label": "连接超时", "count": 1}])


if __name__ == "__main__":
    unittest.main()
