"""Run: python -B -m unittest tests.test_sync_sources -v (no network needed)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import sync_sources as s  # noqa: E402

FIX = ROOT / "tests" / "fixtures"


def brand(bid, name, aliases="", **cols):
    row = {"brand_id": bid, "canonical_name": name, "aliases": aliases}
    row.update({c: "FALSE" for c in ("htz_gift", "htz_online", "hever_30", "hever_20")})
    row.update(cols)
    return row


SRC = {"id": "t", "label": "test", "column": "htz_gift", "online_column": "htz_online", "min_count": 2}


class ParserTests(unittest.TestCase):
    def test_htzone(self):
        items = s.parse_htzone((FIX / "htzone_sample.html").read_text(encoding="utf-8"))
        self.assertEqual([i["name"] for i in items], ["ג'נספורט - JanSport", "מסעדת בשרים fuego\u200e", "נעמן"])
        self.assertEqual([i["online"] for i in items], [True, False, False])

    def test_atudaim_uses_largest_table(self):
        items = s.parse_atudaim((FIX / "atudaim_sample.html").read_text(encoding="utf-8"))
        self.assertEqual([i["name"] for i in items], ["H&O", "אדידס (Adidas)", "גולף קו (Golf & Co)"])


class MatchingTests(unittest.TestCase):
    def test_keys_split_dash_and_brackets_and_strip_marks(self):
        self.assertIn("jansport", s.site_keys("ג'נספורט - JanSport"))
        self.assertIn("adidas", s.site_keys("אדידס (Adidas)"))
        self.assertIn("אדידס", s.site_keys("אדידס (Adidas)"))
        self.assertIn("בשרים fuego", s.site_keys("מסעדת בשרים fuego\u200e"))

    def test_branch_names_match_the_chain(self):
        self.assertIn("יאשקה", s.site_keys('יאשקה - סניף טאגור ת"א'))


class SafetyTests(unittest.TestCase):
    def setUp(self):
        self.brands = [brand(f"b{i}", f"מותג {i}", htz_gift="TRUE") for i in range(10)]

    def test_too_few_businesses_stops_the_source(self):
        ok, reason, _ = s.check_source(SRC, [{"name": "מותג 1", "online": False}], self.brands)
        self.assertFalse(ok)
        self.assertIn("only 1", reason)

    def test_changed_page_stops_the_source(self):
        site = [{"name": f"אחר {i}", "online": False} for i in range(10)]
        ok, reason, stats = s.check_source(SRC, site, self.brands)
        self.assertFalse(ok)
        self.assertEqual(stats["marked_found_on_site"], 0)

    def test_healthy_page_passes(self):
        site = [{"name": f"מותג {i}", "online": False} for i in range(9)]
        ok, _, stats = s.check_source(SRC, site, self.brands)
        self.assertTrue(ok)
        self.assertEqual(stats["found_ratio"], 0.9)

    def test_failed_source_writes_status_and_no_proposals(self):
        import csv, io, tempfile
        with tempfile.TemporaryDirectory() as d:
            pages = Path(d) / "pages"
            pages.mkdir()
            brands_csv = Path(d) / "brands.csv"
            rows = [brand(f"b{i}", f"מותג {i}", htz_gift="TRUE") for i in range(120)]
            with open(brands_csv, "w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
            for src in s.SOURCES:
                (pages / f"{src['id']}.html").write_text("<html>maintenance</html>", encoding="utf-8")
            code = s.main(["--out", str(Path(d) / "out"), "--html-dir", str(pages), "--brands-csv", str(brands_csv)])
            self.assertEqual(code, 1)
            status = list(csv.DictReader(io.StringIO((Path(d) / "out" / "sync_status.csv").read_text(encoding="utf-8-sig"))))
            self.assertTrue(all(r["status"] == "נעצר" for r in status))
            proposals = list(csv.DictReader(io.StringIO((Path(d) / "out" / "sync_proposals.csv").read_text(encoding="utf-8-sig"))))
            self.assertEqual(proposals, [])


class ProposalTests(unittest.TestCase):
    def test_add_remove_online_and_new(self):
        brands = [
            brand("b1", "נעמן", htz_gift="TRUE"),
            brand("b2", "ג'נספורט", "JanSport"),
            brand("b3", "קסטרו", htz_gift="TRUE"),
        ]
        site = [{"name": "נעמן", "online": False},
                {"name": "ג'נספורט - JanSport", "online": True},
                {"name": "עסק חדש", "online": False}]
        rows = s.proposals_for(SRC, site, brands)
        got = {(r["brand_id"] or r["site_name"], r["column"], r["change"]) for r in rows}
        self.assertEqual(got, {
            ("b2", "htz_gift", "להוסיף"),
            ("b2", "htz_online", "להוסיף"),
            ("b3", "htz_gift", "להסיר"),
            ("עסק חדש", "htz_gift", "עסק חדש שלא בגיליון"),
        })


class LooseMatchTests(unittest.TestCase):
    def found(self, brand_name, site_name):
        index = s.SiteIndex([{"name": site_name, "online": False}])
        return bool(index.find(s.brand_keys({"canonical_name": brand_name, "aliases": ""})))

    def test_spelling_variants_match(self):
        self.assertTrue(self.found("ניין ווסט", "ניין ווסט NINE WEST"))
        self.assertTrue(self.found("4שף", "4 שף"))
        self.assertTrue(self.found("גולף אנד קו", "גולף קו (Golf & Co)"))
        self.assertTrue(self.found("עמינח", "עמינח סנטר (Aminach Center)"))
        self.assertTrue(self.found("צ'ארלס אנד קית'", "צ'רלס אנד קית' (Charles and Keith)"))
        self.assertTrue(self.found("מליסנדה", "מלינסדה עכו"))
        self.assertTrue(self.found("גלידה פינגוין", "גלידה פינגוין רעננה"))

    def test_loose_match_never_proposes_an_add(self):
        brands = [brand("b1", "קסטרו ילדים"), brand("b2", "נעמן", htz_gift="TRUE")]
        site = [{"name": "קסטרו", "online": False}, {"name": "נעמן סניף חיפה", "online": False}]
        rows = s.proposals_for(SRC, site, brands)
        self.assertFalse([r for r in rows if r["change"] == "להוסיף"])
        self.assertFalse([r for r in rows if r["change"] == "להסיר"])

    def test_different_businesses_do_not_match(self):
        self.assertFalse(self.found("טאיזו", "קפה נאפו"))
        self.assertFalse(self.found("מקס ברנר", "מילקה בר"))
        self.assertFalse(self.found("KFC", "BBB"))
        self.assertFalse(self.found("בלאגו", "אל מאגו"))


if __name__ == "__main__":
    unittest.main()
