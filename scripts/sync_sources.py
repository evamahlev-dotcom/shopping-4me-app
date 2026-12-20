#!/usr/bin/env python3
"""Compare the voucher store lists on public websites with Brands_Master.

The app reads only from Google Sheets. This script never writes to the
sheet: it writes a list of proposed changes (CSV) that the sheet can show
in a separate tab for manual review.

Each source is checked before its results are used. If a page fails to
load, parses to too few businesses, or no longer contains most of the
brands the sheet already marks for it, that source is skipped and the run
is marked as failed. The other sources still produce proposals.

Usage:
  python scripts/sync_sources.py --out sync-output
  python scripts/sync_sources.py --out sync-output --html-dir saved_pages
"""

import argparse
import csv
import difflib
import html
import io
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SHEET_ID = "17goHkbhZU8XSf2N9LPw8XuTjak89eLvyB-XswJRedEM"
BRANDS_CSV_URL = (
    f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/gviz/tq"
    "?tqx=out:csv&sheet=Brands_Master"
)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# column: the Brands_Master column this source fills.
# online_column: column for "honored online", when the site shows it.
# min_count: fewer businesses than this means the page did not load right.
# min_known_ratio: share of brands already marked TRUE that must still be
#   found on the page; below it the page probably changed its layout.
SOURCES = [
    {
        "id": "htz_gift",
        "label": "הייטקזון Gift Zone",
        "url": "https://www.htzone.co.il/voucher-zone/4",
        "parser": "htzone",
        "column": "htz_gift",
        "online_column": None,
        "min_count": 300,
    },
    {
        "id": "htz_chef",
        "label": "הייטקזון Chef Zone",
        "url": "https://www.htzone.co.il/voucher-zone/1",
        "parser": "htzone",
        "column": "htz_chef",
        "online_column": None,
        "min_count": 30,
    },
    {
        "id": "htz_eat",
        "label": "הייטקזון Eat Zone",
        "url": "https://www.htzone.co.il/item/88939",
        "parser": "htzone",
        "column": "htz_eat",
        "online_column": None,
        "min_count": 60,
    },
    {
        "id": "htz_allin",
        "label": "הייטקזון All-In Zone",
        "url": "https://www.htzone.co.il/item/107082",
        "parser": "htzone",
        "column": "htz_allin",
        "online_column": "htz_online",
        "min_count": 300,
    },
    {
        "id": "hever_30",
        "label": "חבר 30% (כרטיס צהוב, אתר עתודאים)",
        "url": (
            "https://atudaim.org.il/%D7%97%D7%A0%D7%95%D7%99%D7%95%D7%AA-"
            "%D7%94%D7%A0%D7%97%D7%AA-%D7%97%D7%91%D7%A8-%D7%94%D7%9B%D7%A8"
            "%D7%98%D7%99%D7%A1-%D7%94%D7%A6%D7%94%D7%95%D7%91/"
        ),
        "parser": "atudaim",
        "column": "hever_30",
        "online_column": None,
        "min_count": 40,
    },
    {
        # Hever honors the same stores at 20% and 30%, so the 20% column
        # is checked against the same list.
        "id": "hever_20",
        "label": "חבר 20% (אותה רשימה כמו 30%)",
        "url": None,  # filled from hever_30 below
        "parser": "atudaim",
        "column": "hever_20",
        "online_column": None,
        "min_count": 40,
    },
]
SOURCES[-1]["url"] = SOURCES[-2]["url"]
MIN_KNOWN_RATIO = 0.5


# ---------- fetching ----------

_PAGE_CACHE = {}


def fetch(url, attempts=3):
    if url in _PAGE_CACHE:
        return _PAGE_CACHE[url]
    _PAGE_CACHE[url] = _fetch(url, attempts)
    return _PAGE_CACHE[url]


def _fetch(url, attempts):
    last = None
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as res:
                return res.read().decode("utf-8", errors="replace")
        except Exception as exc:  # network errors, HTTP errors
            last = exc
            time.sleep(5 * (i + 1))
    raise RuntimeError(f"could not load {url}: {last}")


# ---------- parsers: return [{"name": str, "online": bool}] ----------

def strip_tags(fragment):
    return html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split()


def text_of(fragment):
    return " ".join(strip_tags(fragment))


def parse_htzone(page):
    chunks = page.split('data-testid="vz-business"')[1:]
    out = []
    for chunk in chunks:
        m = re.search(r'class="business_item_name">(.*?)</div>', chunk, re.S)
        if not m:
            continue
        head = chunk.split('class="business_item_name"')[0]
        out.append({
            "name": text_of(m.group(1)),
            "online": 'class="honor_online"' in head,
        })
    return out


def parse_atudaim(page):
    # The page has one table per category and one full alphabetical table.
    # Use the table with the most rows: that is the full list.
    best = []
    for table in re.findall(r"<table.*?</table>", page, re.S):
        rows = []
        for row in re.findall(r"<tr.*?</tr>", table, re.S):
            cells = [text_of(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
            if cells and cells[0]:
                rows.append({"name": cells[0], "online": False,
                             "note": cells[1] if len(cells) > 1 else ""})
        if len(rows) > len(best):
            best = rows
    return best


PARSERS = {"htzone": parse_htzone, "atudaim": parse_atudaim}


# ---------- name matching ----------

PREFIXES = ("מסעדת ", "מסעדה ", "רשת ", "קפה ")


def norm(name):
    s = html.unescape(name).lower()
    s = re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]", "", s)
    s = re.sub(r"[׳'`\"״’.,!&()\[\]/|+_]", "", s)
    s = re.sub(r"[-–—]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    for p in PREFIXES:
        if s.startswith(p) and len(s) > len(p) + 2:
            s = s[len(p):]
    return s


def site_keys(name):
    """A site name like 'אדידס - adidas', 'אדידס (Adidas)' or
    'יאשקה - סניף טאגור' gives several keys: the whole name, each side of
    the dash, and the text inside and outside the brackets."""
    keys = {norm(name)}
    parts = re.split(r"\s[-–—]\s", name)
    for m in re.finditer(r"^(.*?)\((.*?)\)", name):
        parts += [m.group(1), m.group(2)]
    for part in parts:
        k = norm(part)
        if len(k) >= 2 and not k.startswith("סניף"):
            keys.add(k)
    return {k for k in keys if k}


FILLER_WORDS = {"אנד", "and", "ו", "סניף"}


def loose(key):
    """Key without spaces and filler words, so '4שף' == '4 שף' and
    'גולף אנד קו' == 'גולף קו'."""
    return "".join(w for w in key.split() if w not in FILLER_WORDS)


class SiteIndex:
    """Finds which site businesses match a sheet brand.

    Exact key match first. Otherwise a looser match: the same name without
    spaces, one name being the other plus extra words ('ניין ווסט' and
    'ניין ווסט NINE WEST', 'עמינח' and 'עמינח סנטר'), or a near-identical
    spelling ('צ'ארלס' and 'צ'רלס').

    The looser match is only used to keep a brand that is already marked,
    never to propose adding one, because it can also pair different
    businesses ('קסטרו' and 'קסטרו ילדים')."""

    def __init__(self, businesses):
        self.exact = {}
        self.loose = {}
        for biz in businesses:
            for k in site_keys(biz["name"]):
                self.exact.setdefault(k, []).append(biz)
                self.loose.setdefault(loose(k), []).append(biz)

    def find(self, bkeys, loose_match=True):
        hits = [b for k in bkeys for b in self.exact.get(k, [])]
        if hits or not loose_match:
            return hits
        for k in bkeys:
            lk = loose(k)
            if len(lk) < 3:
                continue
            hits += self.loose.get(lk, [])
            for sk, bizs in self.exact.items():
                if (sk.startswith(k + " ") or k.startswith(sk + " ")) and min(len(sk), len(k)) >= 4:
                    hits += bizs
            if hits:
                return hits
            if len(lk) >= 5:
                n = len(k.split())
                for sk, bizs in self.exact.items():
                    # compare with the same number of leading words, so a
                    # misspelled name followed by a city still matches
                    slk = loose(" ".join(sk.split()[:n]))
                    if abs(len(slk) - len(lk)) <= 2 and difflib.SequenceMatcher(None, lk, slk).ratio() >= 0.85:
                        hits += bizs
        return hits


def brand_keys(row):
    names = [row.get("canonical_name", "")] + row.get("aliases", "").split(",")
    keys = set()
    for n in names:
        keys |= site_keys(n) if n.strip() else set()
    return keys


# ---------- main ----------

def load_brands(path=None):
    text = Path(path).read_text(encoding="utf-8") if path else fetch(BRANDS_CSV_URL)
    rows = list(csv.DictReader(io.StringIO(text)))
    if len(rows) < 100 or "brand_id" not in rows[0]:
        raise RuntimeError("Brands_Master did not load correctly; stopping.")
    return rows


def check_source(src, businesses, brands):
    """Return (ok, reason, stats)."""
    marked = [b for b in brands if b.get(src["column"]) == "TRUE"]
    index = SiteIndex(businesses)
    found = sum(1 for b in marked if index.find(brand_keys(b)))
    ratio = found / len(marked) if marked else 1.0
    stats = {"on_site": len(businesses), "marked_in_sheet": len(marked),
             "marked_found_on_site": found, "found_ratio": round(ratio, 2)}
    if len(businesses) < src["min_count"]:
        return False, f"only {len(businesses)} businesses found (expected at least {src['min_count']})", stats
    if marked and ratio < MIN_KNOWN_RATIO:
        return False, (f"only {found} of {len(marked)} brands marked in the sheet were found "
                       "on the page; the page may have changed"), stats
    return True, "ok", stats


def proposals_for(src, businesses, brands):
    col, online_col = src["column"], src["online_column"]
    index = SiteIndex(businesses)
    matched_site = set()
    rows = []
    for b in brands:
        in_sheet = b.get(col) == "TRUE"
        hits = index.find(brand_keys(b), loose_match=in_sheet)
        on_site = bool(hits)
        for h in hits:
            matched_site.add(h["name"])
        base = {"source": src["label"], "column": col, "brand_id": b["brand_id"],
                "brand_name": b["canonical_name"]}
        if in_sheet and not on_site:
            rows.append({**base, "change": "להסיר", "site_name": "",
                         "detail": f"מסומן TRUE ב-{col} אבל לא מופיע באתר"})
        elif on_site and not in_sheet:
            rows.append({**base, "change": "להוסיף", "site_name": hits[0]["name"],
                         "detail": f"מופיע באתר, מסומן FALSE ב-{col}"})
        if on_site and online_col:
            site_online = any(h["online"] for h in hits)
            sheet_online = b.get(online_col) == "TRUE"
            if site_online != sheet_online:
                rows.append({**base, "column": online_col,
                             "change": "להוסיף" if site_online else "להסיר",
                             "site_name": hits[0]["name"],
                             "detail": "מכובד באונליין לפי האתר" if site_online
                             else "האתר לא מציין מימוש באונליין"})
    for biz in businesses:
        if biz["name"] not in matched_site:
            rows.append({"source": src["label"], "column": col, "brand_id": "",
                         "brand_name": "", "change": "עסק חדש שלא בגיליון",
                         "site_name": biz["name"], "detail": ""})
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="sync-output")
    ap.add_argument("--html-dir", help="read saved pages (<source id>.html) instead of fetching")
    ap.add_argument("--brands-csv", help="read Brands_Master from a CSV file instead of the sheet")
    args = ap.parse_args(argv)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    brands = load_brands(args.brands_csv)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    status_rows, proposal_rows, failed = [], [], []
    for src in SOURCES:
        try:
            if args.html_dir:
                page = (Path(args.html_dir) / f"{src['id']}.html").read_text(encoding="utf-8")
            else:
                page = fetch(src["url"])
            businesses = PARSERS[src["parser"]](page)
            ok, reason, stats = check_source(src, businesses, brands)
        except Exception as exc:
            ok, reason, stats, businesses = False, str(exc), {}, []
        status_rows.append({"source": src["label"], "column": src["column"],
                            "status": "OK" if ok else "נעצר", "reason": reason,
                            "checked_at": now, "url": src["url"], **stats})
        if ok:
            proposal_rows += proposals_for(src, businesses, brands)
        else:
            failed.append(f"{src['label']}: {reason}")

    write_csv(out / "sync_status.csv", status_rows,
              ["source", "column", "status", "reason", "on_site", "marked_in_sheet",
               "marked_found_on_site", "found_ratio", "checked_at", "url"])
    write_csv(out / "sync_proposals.csv", proposal_rows,
              ["source", "column", "change", "brand_id", "brand_name", "site_name", "detail"])
    (out / "summary.json").write_text(json.dumps(
        {"checked_at": now, "failed": failed, "proposals": len(proposal_rows)},
        ensure_ascii=False, indent=2), encoding="utf-8")

    for s in status_rows:
        print(f"{s['status']:5} {s['source']}: {s['reason']} {s.get('on_site', '')}")
    print(f"{len(proposal_rows)} proposals written to {out}")
    if failed:
        print("FAILED SOURCES:\n  " + "\n  ".join(failed), file=sys.stderr)
        return 1
    return 0


def write_csv(path, rows, fields):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    sys.exit(main())
