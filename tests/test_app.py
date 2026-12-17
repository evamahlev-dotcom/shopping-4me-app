"""Run: python -B -m unittest discover -s tests -v.

Requires the playwright Python package and its Chromium browser.
"""

import json
import re
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright


HTML = (Path(__file__).resolve().parents[1] / "index.html").read_text(encoding="utf-8")
FILTER_KEY = "vouchers_db_provider_filters_v1"


def gviz(records):
    headers = list(records[0])
    return {
        "status": "ok",
        "table": {
            "cols": [{"label": header} for header in headers],
            "rows": [{"c": [{"v": row.get(header)} for header in headers]} for row in records],
        },
    }


SHEETS = {
    "Vouchers_Config": gviz([
        {"voucher_id": "tav_hazahav", "voucher_name": "Gold", "provider": "Provider A", "discount_pct": 12},
        {"voucher_id": "rami_levy", "voucher_name": "Full", "provider": "Live-only provider", "discount_pct": 10},
    ]),
    "Brands_Master": gviz([
        {"brand_id": "regular", "canonical_name": "Regular", "tav_hazahav": True, "tav_hazahav_online": True},
        {"brand_id": "other", "canonical_name": "Other", "tav_hazahav": False, "tav_hazahav_online": False},
    ]),
    "Loyalty_Clubs": gviz([
        {"club_id": "club1", "club_name": "Club", "participating_brands": "Regular", "birthday_benefit": "Birthday gift"},
    ]),
    "BuyMe": gviz([
        {"Brand / business": "Regular", "Gift-card URL": "https://buyme.co.il/supplier/1", "Online redemption listed": True},
        {"Brand / business": "BuyMe only", "Gift-card URL": "https://buyme.co.il/supplier/2", "Online redemption listed": False},
    ]),
}


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.offline = False
        self.jsonp_only = False
        self.sheets = SHEETS
        self.page.route("**/*", self.route)
        self.page.add_init_script("""
            window.events = [];
            window.umami = { track: (name, props) => window.events.push({name, props}) };
        """)

    def tearDown(self):
        self.context.close()
        self.assertEqual(self.errors, [])

    def route(self, route):
        url = urlparse(route.request.url)
        if url.hostname == "app.test":
            # Test behavior offline, without depending on Tailwind's CDN.
            html = HTML.replace("</head>", "<style>.hidden{display:none!important}svg{width:24px;height:24px}</style></head>")
            route.fulfill(content_type="text/html; charset=utf-8", body=html)
        elif url.hostname == "docs.google.com" and not self.offline:
            query = parse_qs(url.query)
            sheet = query.get("sheet", ["BuyMe"])[0]
            callback = re.search(r"responseHandler:([^;]+)", query["tqx"][0])
            if self.jsonp_only and not callback:
                route.abort()
                return
            payload = json.dumps(self.sheets[sheet])
            body = f"{callback[1]}({payload});" if callback else f"google.visualization.Query.setResponse({payload});"
            route.fulfill(
                content_type="application/javascript",
                headers={"Access-Control-Allow-Origin": "*"},
                body=body,
            )
        else:
            route.abort()

    def load(self, storage=None):
        if storage:
            self.page.add_init_script(
                "if (!sessionStorage.seeded) {"
                f"for (const [k,v] of Object.entries({json.dumps(storage)})) localStorage.setItem(k,v);"
                "sessionStorage.seeded = '1';}"
            )
        self.page.goto("http://app.test")
        self.page.wait_for_function("!document.getElementById('refreshDataBtn').disabled")

    def filter_all(self, checked):
        self.page.locator("#providerFilterDropdown").evaluate("(el) => el.open = true")
        self.page.locator("[data-provider-all]").set_checked(checked)

    def test_provider_restore_prune_persist_reload_and_reset(self):
        self.load({FILTER_KEY: json.dumps(["Live-only provider", "Removed"])})
        self.assertEqual(self.page.evaluate("state.providerFilters"), ["Live-only provider"])
        self.assertEqual(self.page.evaluate(f"JSON.parse(localStorage.getItem('{FILTER_KEY}'))"), ["Live-only provider"])
        self.page.reload()
        self.page.wait_for_function("state.dataSource === 'live' && !document.getElementById('refreshDataBtn').disabled")
        self.assertEqual(self.page.evaluate("state.providerFilters"), ["Live-only provider"])
        self.page.locator("#resetAllBtn").click()
        self.assertIsNone(self.page.evaluate(f"localStorage.getItem('{FILTER_KEY}')"))
        self.filter_all(False)
        self.page.reload()
        self.page.wait_for_function("!document.getElementById('refreshDataBtn').disabled")
        self.assertEqual(self.page.evaluate("state.providerFilters"), [])
        self.filter_all(True)
        self.assertIsNone(self.page.evaluate(f"localStorage.getItem('{FILTER_KEY}')"))

    def test_empty_wallet_buyme_and_all_channel_results(self):
        self.load()
        expect(self.page.locator("#walletSubtitleText")).to_have_text("אפשר להוסיף שוברים ומועדונים להצגה")
        self.assertEqual(self.page.evaluate("state.walletCards"), [])
        expect(self.page.locator("#statVouchersCount")).to_have_text("2")
        self.assertTrue(self.page.locator("[data-provider-all]").is_checked())
        self.assertTrue(all(self.page.locator("[data-provider]").evaluate_all("(els) => els.map(el => el.checked)")))
        self.assertEqual(self.page.locator("input[data-provider][value='BuyMe']").count(), 0)
        self.filter_all(False)
        self.page.locator("#walletToggleBtn").click()
        self.page.locator("#walletAccordionAddBtn").click()
        self.page.locator("#walletBalanceInput").fill("250")
        self.page.locator("#walletCardForm button[type=submit]").click()
        expect(self.page.locator("#walletSubtitleText")).to_have_text("כל השוברים והמועדונים שלי")
        expect(self.page.locator("#statBrandsCount")).to_have_text("2")
        self.page.locator("#allBrandsToggleBtn").click()
        self.page.locator("#brandsDropdownList button").filter(has_text="BuyMe only").click()
        expect(self.page.locator("#selectedBrandMaxDiscount")).to_have_text("—")
        expect(self.page.locator("#walletMatchedSection")).to_be_visible()
        expect(self.page.locator("#voucherCountMeta")).to_have_text("0 אפשרויות")
        expect(self.page.locator("#tabChannelOnline, #tabChannelAll")).to_have_count(0)
        expect(self.page.locator("#vouchersList")).to_have_text("לא נמצאו שוברים לרכישה בהנחה עבור מותג זה.")
        expect(self.page.locator("#vouchersList button")).to_have_count(0)
        self.page.locator("[data-wallet-card-id]").click()
        self.page.locator("#walletBalanceInput").fill("0")
        expect(self.page.locator("#walletCardForm button[type=submit]")).to_be_disabled()
        self.assertEqual(self.page.evaluate("state.walletCards[0].balance"), 250)
        self.page.locator("#walletDeleteCardBtn").click()
        expect(self.page.locator("#statBrandsCount")).to_have_text("0")
        expect(self.page.locator("#walletMatchedSection")).to_be_hidden()
        expect(self.page.locator("#walletSubtitleText")).to_have_text("אפשר להוסיף שוברים ומועדונים להצגה")

    def test_club_subtitle_birthday_and_analytics_privacy(self):
        self.load()
        self.page.locator("#walletToggleBtn").click()
        self.page.locator("#walletTabClubsBtn").click()
        self.page.locator("[data-profile-club-id]").click()
        expect(self.page.locator("#walletSubtitleText")).to_have_text("כל השוברים והמועדונים שלי")
        self.page.locator("#profileBirthDay").select_option("12")
        month = self.page.evaluate("String(new Date().getMonth() + 1)")
        self.page.locator("#profileBirthMonth").select_option(month)
        expect(self.page.locator("#birthdayBannerCard")).to_be_visible()
        self.page.locator("#walletSaveCloseBtn").click()
        self.page.locator("#allBrandsToggleBtn").click()
        self.page.locator("[data-brand-id=regular]").click()
        expect(self.page.locator("#loyaltyClubContainer")).to_contain_text("יש לי מועדון לקוחות במותג")
        expect(self.page.locator("#vouchersList")).to_contain_text("12%")
        self.page.locator("#walletToggleBtn").click()
        self.page.locator("[data-profile-club-id]").click()
        expect(self.page.locator("#walletSubtitleText")).to_have_text("אפשר להוסיף שוברים ומועדונים להצגה")
        self.page.locator("#walletTabVouchersBtn").click()
        self.page.locator("#walletAccordionAddBtn").click()
        self.page.locator("#walletVoucherSelect").select_option("__custom__")
        self.page.locator("#walletCustomNameInput").fill("Private card name")
        self.page.locator("#walletBalanceInput").fill("98765")
        self.page.locator("#walletCardForm button[type=submit]").click()
        events = self.page.evaluate("window.events")
        names = {event["name"] for event in events}
        self.assertTrue({
            "wallet_toggled", "wallet_tab_switched", "club_toggled", "brand_selected",
            "wallet_card_saved",
        }.issubset(names))
        self.assertIn({"name": "wallet_toggled", "props": {"open": False}}, events)
        self.assertNotIn("98765", json.dumps(events))
        self.assertNotIn("Private card name", json.dumps(events))
        self.assertNotRegex(json.dumps(events), r"birthDay|birthMonth|balance")

    def test_contact_modal_actions_focus_and_clipboard(self):
        self.load()
        self.page.evaluate("""
            window.copiedText = '';
            Object.defineProperty(navigator, 'clipboard', {
                configurable: true, value: {writeText: async text => {window.copiedText = text;}}
            });
        """)
        self.page.locator("#footerCreditBtn").click()
        expect(self.page.locator("#appModalTitle")).to_have_text("אפשר ליצור איתי קשר 😊")
        expect(self.page.locator("#appModalBadge")).to_be_hidden()
        expect(self.page.locator("#appModalFooter")).to_be_hidden()
        expect(self.page.locator("#appModalCloseX")).to_be_focused()
        self.assertNotIn("border-b", self.page.locator("#appModalHeader").get_attribute("class"))
        self.assertNotIn("border", self.page.locator("#appModalCloseX").get_attribute("class"))
        self.assertNotIn("@", self.page.locator("#appModalBody").inner_text())
        self.page.locator("#contactCopyEmailIconBtn").click()
        expect(self.page.locator("#contactCopiedCheckIcon")).to_be_visible()
        expect(self.page.locator("#statusToast")).to_have_text("כתובת המייל הועתקה ללוח")
        email = self.page.locator("#contactSendEmailBtn").get_attribute("href").split("?")[0][7:]
        self.assertEqual(self.page.evaluate("window.copiedText"), email)
        self.page.locator("#contactSendEmailBtn").evaluate(
            "(el) => {el.addEventListener('click', e => e.preventDefault()); el.click();}"
        )
        self.page.locator("#contactLinkedinBtn").evaluate(
            "(el) => {el.addEventListener('click', e => e.preventDefault()); el.click();}"
        )
        self.page.keyboard.press("Escape")
        expect(self.page.locator("#footerCreditBtn")).to_be_focused()
        self.page.locator("#footerContactBtn").click()
        names = self.page.evaluate("window.events.map(e => e.name)")
        self.assertEqual(names.count("contact_opened"), 2)
        self.assertTrue({"contact_email_clicked", "contact_email_copied", "contact_linkedin_clicked"}.issubset(names))
        self.page.keyboard.press("Escape")
        self.page.locator("#walletToggleBtn").click()
        self.page.locator("#walletAccordionAddBtn").click()
        expect(self.page.locator("#appModalBadge")).to_be_visible()
        self.assertIn("border-b", self.page.locator("#appModalHeader").get_attribute("class"))

    def test_clipboard_fallback_respects_copy_result(self):
        self.load()
        self.page.evaluate("""
            Object.defineProperty(navigator, 'clipboard', {
                configurable: true, value: {writeText: async () => {throw Error('denied');}}
            });
            document.execCommand = () => false;
        """)
        self.page.locator("#footerContactBtn").click()
        self.page.locator("#contactCopyEmailIconBtn").click()
        expect(self.page.locator("#statusToast")).to_have_text("לא ניתן להעתיק כרגע")
        expect(self.page.locator("#contactCopiedCheckIcon")).to_be_hidden()
        self.page.evaluate("document.execCommand = () => true")
        self.page.locator("#contactCopyEmailIconBtn").click()
        expect(self.page.locator("#contactCopiedCheckIcon")).to_be_visible()
        expect(self.page.locator("#statusToast")).to_have_text("כתובת המייל הועתקה ללוח")

    def test_analytics_unavailable_throwing_and_rejecting(self):
        self.load()
        for implementation in [
            "undefined",
            "{track: () => {throw Error('blocked')}}",
            "{track: () => Promise.reject(Error('blocked'))}",
        ]:
            self.page.evaluate(f"window.umami = {implementation}")
            self.page.locator("#footerContactBtn").click()
            expect(self.page.locator("#appModalOverlay")).to_be_visible()
            self.page.keyboard.press("Escape")
        self.page.wait_for_timeout(50)

    def test_offline_preserves_saved_preferences_and_wallet(self):
        self.offline = True
        self.load({
            FILTER_KEY: json.dumps(["Live-only provider"]),
            "vouchers_db_my_wallet_v3": json.dumps([
                {"id": 5, "voucherId": "buyme", "name": "BuyMe", "balance": 500, "isLinked": True},
            ]),
        })
        self.assertEqual(self.page.evaluate("state.dataSource"), "offline")
        self.assertEqual(self.page.evaluate("state.providerFilters"), ["Live-only provider"])
        self.assertEqual(self.page.evaluate("state.walletCards[0].balance"), 500)
        expect(self.page.locator("#syncStatusTitle")).to_have_text("תאריך עדכון אחרון:")
        expect(self.page.locator("#syncTimestamp")).to_have_text(re.compile(r"\d{2}\.\d{2}\.\d{4}, \d{2}:\d{2}:\d{2}"))
        self.assertGreater(self.page.evaluate("state.cachedFilteredBrands.length"), 0)

    def test_jsonp_sync_and_invalid_saved_preferences(self):
        self.jsonp_only = True
        self.load({FILTER_KEY: "{broken"})
        self.assertEqual(self.page.evaluate("state.dataSource"), "live")
        self.assertIsNone(self.page.evaluate("state.providerFilters"))
        self.assertEqual(self.page.evaluate("state.buymeStatus"), "live")
        self.page.locator("#refreshDataBtn").click()
        self.page.wait_for_function("!document.getElementById('refreshDataBtn').disabled")
        self.assertEqual(self.page.evaluate("state.brands.filter(b => b.canonical_name === 'Regular').length"), 1)

    def test_voucher_lookup_categories_alias_filter_and_brand_jump(self):
        self.sheets = {
            **SHEETS,
            "Brands_Master": gviz([
                {"brand_id": "fashion", "canonical_name": "Fashion", "aliases": "Clothes", "category": "אופנה", "tav_hazahav": True},
                {"brand_id": "home", "canonical_name": "Home", "aliases": "", "category": "בית", "tav_hazahav": True},
                {"brand_id": "general", "canonical_name": "General", "aliases": "", "category": "  ", "tav_hazahav": True},
                {"brand_id": "excluded", "canonical_name": "Excluded", "aliases": "", "category": "אחר", "tav_hazahav": False},
            ]),
        }
        self.load()
        self.page.locator("#searchModeVoucherBtn").click()
        expect(self.page.locator("#brandsDropdownPanel")).to_be_visible()
        expect(self.page.locator("#searchModeVoucherBtn")).to_have_attribute("aria-selected", "true")
        expect(self.page.locator("#brandSearchInput")).to_have_attribute("placeholder", re.compile("חיפוש שובר"))
        gold = self.page.locator("[data-voucher-id=tav_hazahav]")
        expect(gold).to_contain_text("Provider A • 3 מותגים")
        expect(gold).to_contain_text("12%")
        gold.click()
        expect(self.page.locator("#selectedVoucherWorkspace")).to_be_visible()
        expect(self.page.locator("#selectedBrandWorkspace")).to_be_hidden()
        expect(self.page.locator("#selectedVoucherProviderBadge")).to_have_text("Provider A")
        expect(self.page.locator("#selectedVoucherDiscountPct")).to_have_text("12%")
        self.assertEqual(
            [text.strip() for text in self.page.locator("[data-voucher-category]").all_text_contents()],
            ["הכל", "אופנה", "בית", "כללי"],
        )
        expect(self.page.locator("#voucherAcceptedBrandsCount")).to_have_text("3 מותגים")
        self.page.locator("[data-voucher-category=בית]").click()
        expect(self.page.locator("#voucherAcceptedBrandsGrid")).to_have_text("Home")
        self.page.locator("#voucherBrandsSubSearchInput").fill("Clothes")
        expect(self.page.locator("#voucherAcceptedBrandsCount")).to_have_text("0 מותגים")
        self.page.locator("[data-voucher-category=הכל]").click()
        expect(self.page.locator("#voucherAcceptedBrandsGrid")).to_have_text("Fashion")
        self.page.locator("[data-jump-brand-id=fashion]").click()
        expect(self.page.locator("#searchModeBrandBtn")).to_have_attribute("aria-selected", "true")
        expect(self.page.locator("#selectedBrandName")).to_have_text("Fashion")
        expect(self.page.locator("#selectedVoucherWorkspace")).to_be_hidden()
        expect(self.page.locator("#vouchersList")).to_contain_text("12%")
        self.page.locator("#searchModeVoucherBtn").click()
        self.page.locator("[data-voucher-id=rami_levy]").click()
        expect(self.page.locator("#voucherAcceptedBrandsCount")).to_have_text("0 מותגים")
        expect(self.page.locator("#voucherAcceptedBrandsGrid")).to_have_text("לא נמצאו מותגים תואמים לשובר זה.")
        self.assertEqual(self.page.evaluate("state.voucherSelectedCategory"), "הכל")

    def test_voucher_lookup_provider_filter_buyme_and_reset(self):
        self.load()
        self.filter_all(False)
        self.page.locator("#providerFilterDropdown").evaluate("(el) => el.open = false")
        self.page.locator("#searchModeVoucherBtn").click()
        expect(self.page.locator("#brandsDropdownList [data-voucher-id]")).to_have_count(1)
        self.page.locator("[data-voucher-id=buyme]").click()
        expect(self.page.locator("#selectedVoucherTitle")).to_have_text("BuyMe")
        expect(self.page.locator("#selectedVoucherDiscountBox")).to_be_hidden()
        expect(self.page.locator("#selectedVoucherNotes")).to_be_visible()
        expect(self.page.locator("#voucherAcceptedBrandsCount")).to_have_text("2 מותגים")
        self.page.locator("#voucherBrandsSubSearchInput").fill("only")
        expect(self.page.locator("#voucherAcceptedBrandsGrid")).to_have_text("BuyMe only")
        self.page.locator("[data-jump-brand-id]").click()
        expect(self.page.locator("#selectedBrandName")).to_have_text("BuyMe only")
        expect(self.page.locator("#vouchersList button")).to_have_count(0)
        self.page.locator("#resetAllBtn").click()
        expect(self.page.locator("#selectedVoucherWorkspace")).to_be_hidden()
        expect(self.page.locator("#selectedBrandWorkspace")).to_be_hidden()
        self.assertIsNone(self.page.evaluate(f"localStorage.getItem('{FILTER_KEY}')"))
        self.assertEqual(self.page.evaluate("state.voucherSubSearchQuery"), "")
        self.page.locator("#searchModeVoucherBtn").click()
        self.page.locator("#brandSearchInput").fill("Provider A")
        expect(self.page.locator("#brandsDropdownList [data-voucher-id]")).to_have_count(1)
        self.page.locator("#clearSearchInputBtn").click()
        expect(self.page.locator("#brandsDropdownPanel")).to_be_visible()
        expect(self.page.locator("#brandsDropdownList [data-voucher-id]")).to_have_count(3)

    def test_wallet_balance_validation_add_edit_and_persistence(self):
        self.load()
        self.page.locator("#walletToggleBtn").click()
        self.page.locator("#walletAccordionAddBtn").click()
        save = self.page.locator("#walletSaveCardSubmitBtn")
        balance = self.page.locator("#walletBalanceInput")
        for value in ["", "0", "-1"]:
            balance.fill(value)
            expect(save).to_be_disabled()
        balance.fill("25")
        expect(save).to_be_enabled()
        self.page.locator("#walletVoucherSelect").select_option("__custom__")
        expect(save).to_be_disabled()
        self.page.locator("#walletCustomNameInput").fill("   ")
        expect(save).to_be_disabled()
        self.page.locator("#walletCustomNameInput").fill("Gift")
        expect(save).to_be_enabled()
        save.click()
        self.page.locator("[data-wallet-card-id]").click()
        expect(save).to_be_enabled()
        self.page.locator("#walletCustomNameInput").fill("")
        expect(save).to_be_disabled()
        self.page.locator("#walletVoucherSelect").select_option("buyme")
        expect(save).to_be_enabled()
        balance.evaluate("(el) => {el.value = '0'; el.dispatchEvent(new Event('change', {bubbles:true}));}")
        expect(save).to_be_disabled()
        self.page.locator("#walletCardForm").evaluate("(el) => el.dispatchEvent(new Event('submit', {bubbles:true, cancelable:true}))")
        self.assertEqual(self.page.evaluate("state.walletCards[0].balance"), 25)
        balance.fill("50")
        save.click()
        self.page.reload()
        self.page.wait_for_function("!document.getElementById('refreshDataBtn').disabled")
        self.assertEqual(self.page.evaluate("state.walletCards.map(c => [c.name, c.balance])"), [["BuyMe", 50]])

    def test_wallet_close_anchors_and_club_modal_cleanup(self):
        self.sheets = {
            **SHEETS,
            "Loyalty_Clubs": gviz([{
                "club_id": "club1", "club_name": "Club", "participating_brands": "Regular",
                "birthday_benefit": "Birthday gift", "annual_fee": "70",
            }]),
        }
        self.load()
        self.page.evaluate("""() => {
            window.scrollCalls = [];
            document.getElementById('walletSection').scrollIntoView = options => window.scrollCalls.push(options);
        }""")
        self.page.locator("#walletToggleBtn").click()
        self.page.locator("#walletToggleBtn").click()
        self.page.wait_for_function("window.scrollCalls.length === 1")
        self.page.locator("#walletToggleBtn").click()
        self.page.locator("#walletTabClubsBtn").click()
        self.page.locator("[data-profile-club-id]").click()
        self.page.locator("#walletSaveCloseBtn").click()
        self.page.wait_for_function("window.scrollCalls.length === 2")
        self.assertEqual(self.page.evaluate("window.scrollCalls"), [{"behavior": "smooth", "block": "nearest"}] * 2)
        self.assertEqual(self.page.locator("#walletAccordionBody [class*='border-t'], #walletAccordionBody [class*='border-b'], #walletAccordionBody [class*='divide-y']").count(), 0)
        self.page.locator("#brandSearchInput").fill("Regular")
        self.page.locator("[data-brand-id=regular]").click()
        self.page.locator("[data-club-id=club1]").click()
        expect(self.page.locator("#appModalBadge")).to_be_hidden()
        self.assertNotIn("border-b", self.page.locator("#appModalHeader").get_attribute("class"))
        self.assertNotIn("border-t", self.page.locator("#appModalFooter").get_attribute("class"))
        blocks = self.page.locator("#appModalBody > div")
        self.assertEqual(blocks.nth(0).get_attribute("class"), blocks.nth(1).get_attribute("class"))
        expect(blocks.nth(1)).to_contain_text("70")
        expect(self.page.locator("#appModalCloseX")).to_be_focused()
        self.page.locator("#appModalCloseBtn").click()
        expect(self.page.locator("[data-club-id=club1]")).to_be_focused()

    def test_site_sharing_native_cancel_and_clipboard_fallback(self):
        self.load()
        self.page.evaluate("""
            window.shareCalls = [];
            window.copiedText = '';
            Object.defineProperty(navigator, 'share', {configurable:true, writable:true, value: async data => window.shareCalls.push(data)});
            Object.defineProperty(navigator, 'clipboard', {configurable:true, value: {writeText: async text => {window.copiedText = text;}}});
        """)
        self.page.locator("#shareSiteBtn").click()
        self.assertEqual(self.page.evaluate("window.shareCalls"), [{
            "title": "בוחרים חכם. קונים חכם.",
            "text": "כל ההנחות, השוברים ומועדוני הלקוחות במקום אחד:",
            "url": "http://app.test/",
        }])
        self.assertEqual(self.page.evaluate("window.copiedText"), "")
        self.page.evaluate("() => {navigator.share = async () => {throw new DOMException('cancelled', 'AbortError');};}")
        self.page.locator("#shareSiteBtn").click()
        self.assertEqual(self.page.evaluate("window.copiedText"), "")
        for implementation in ["undefined", "async () => {throw Error('denied');}"]:
            self.page.evaluate(f"() => {{navigator.share = {implementation};}}")
            self.page.locator("#shareSiteBtn").click()
            expect(self.page.locator("#statusToast")).to_have_text("קישור לאתר הועתק ללוח")
            self.assertEqual(self.page.evaluate("window.copiedText"), "http://app.test/")

    def test_refresh_copy_and_offline_filter_preservation(self):
        self.load({FILTER_KEY: json.dumps(["Provider A"])})
        self.page.locator("#refreshDataBtn").click()
        expect(self.page.locator("#statusToast")).to_have_text("הנתונים עודכנו")
        self.offline = True
        self.page.locator("#refreshDataBtn").click()
        self.page.wait_for_function("!document.getElementById('refreshDataBtn').disabled")
        expect(self.page.locator("#statusToast")).to_have_text("לא ניתן להתחבר כרגע — מוצגים נתונים שמורים")
        self.assertEqual(self.page.evaluate("state.providerFilters"), ["Provider A"])
        self.assertEqual(self.page.evaluate(f"JSON.parse(localStorage.getItem('{FILTER_KEY}'))"), ["Provider A"])
        self.assertNotRegex(self.page.locator("body").inner_text(), r"Google Sheets|שיטס")


if __name__ == "__main__":
    unittest.main()
