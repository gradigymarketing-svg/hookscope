import io, json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import hookscope as h


class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = os.path.join(tempfile.mkdtemp(), "d.csv")
        h.make_demo(cls.path)
        cls.posts = h.load_posts(cls.path)
        cls.metric = h.prepare(cls.posts, "auto")
        cls.cfg = h.Config()
        cls.res = {r["pattern"]: r for r in h.study(cls.posts, cls.cfg)[0]}

    def test_templates_trigger_only_intended_hook(self):
        for kind, hooks in h._DEMO_HOOKS.items():
            for t in hooks:
                got = h.classify_hook(h.extract_hook(t))
                self.assertEqual(got, [] if kind == "none" else [kind], t)

    def test_recovers_planted_truth(self):
        self.assertEqual(self.res["hook:numbered_promise"]["verdict"], "STABLE")
        self.assertEqual(self.res["hook:story_open"]["verdict"], "AVOID")
        for k in ("hook:contrarian", "hook:pain_point"):
            self.assertNotEqual(self.res[k]["verdict"], "STABLE")

    def test_validate_stable_holds(self):
        v = h.validate(self.posts, self.cfg)
        held, known = v["stable_held"]
        self.assertEqual(held, known)
        self.assertGreater(known, 0)

    def test_audit_runs(self):
        a = h.audit(self.posts, "demo_account_01", self.cfg)
        self.assertEqual(a["posts"], 60)

    def test_hook_extract(self):
        self.assertEqual(h.extract_hook("", "  Hello world. More"), "Hello world.")
        self.assertEqual(h.extract_hook("\n\nLine one here\nsecond"), "Line one here")

    def test_fetch_mock(self):
        pages = [
            {"business_discovery": {"media": {"data": [{"id": "1", "caption": "a", "timestamp": "2026-01-01T00:00:00+0000", "media_product_type": "REELS", "view_count": 10}],
                                              "paging": {"cursors": {"after": "XYZ"}, "next": "u"}}}},
            {"business_discovery": {"media": {"data": [{"id": "2", "caption": "b", "timestamp": "2026-01-02T00:00:00+0000", "media_type": "IMAGE"}]}}},
        ]
        urls = []

        def op(url, timeout=0):
            urls.append(url)
            class R(io.BytesIO):
                def __enter__(s): return s
                def __exit__(s, *a): pass
            return R(json.dumps(pages[len(urls) - 1]).encode())

        rows = h.fetch_account("1", "acct", "TOK", 100, opener=op, pause=0)
        self.assertEqual([r["format"] for r in rows], ["reel", "image"])
        self.assertIn("XYZ", urls[1])
        self.assertEqual(h.parse_ts(rows[0]["timestamp"]).year, 2026)


if __name__ == "__main__":
    unittest.main()
