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
CACHE_KEY = "vouchers_db_sheet_cache_v1"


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
        {"brand_id": "regular", "canonical_name": "Regular", "category": "Fashion", "tav_hazahav": True, "tav_hazahav_online": True},
        {"brand_id": "other", "canonical_name": "Other", "category": "", "tav_hazahav": True, "tav_hazahav_online": False},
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
        self.held = []  # sheets ("BuyMe" or a tab name) whose requests stay unanswered
        self.held_routes = []
        self.page.route("**/*", self.route)
        self.page.add_init_script("""
            window.events = [];
            window.umami = { track: (name, props) => window.events.push({name, props}) };
        """)

    def tearDown(self):
        for route in self.held_routes:
            route.abort()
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
            if sheet in self.held:
                self.held_routes.append(route)
                return
            callback = re.search(r"responseHandler:([^;]+)", query["tqx"][0])
            if self.jsonp_only and not callback:
                route.abort()
                return
            payload = json.dumps(SHEETS[sheet])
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
        self.page.locator("#searchModeVoucherBtn").click()
        self.page.locator("#voucherLookupSelect").select_option("buyme")
        self.page.locator("#searchModeBrandBtn").click()
        self.page.locator("#brandSearchInput").fill("Reg")
        self.page.locator("#resetAllBtn").click()
        # "ניקוי" clears the search but keeps the saved provider selection
        expect(self.page.locator("#statusToast")).to_have_text("החיפוש נוקה")
        expect(self.page.locator("#brandSearchInput")).to_have_value("")
        self.assertEqual(self.page.evaluate("state.lookupVoucherId"), "")
        self.assertEqual(self.page.evaluate("state.providerFilters"), ["Live-only provider"])
        self.assertEqual(self.page.evaluate(f"JSON.parse(localStorage.getItem('{FILTER_KEY}'))"), ["Live-only provider"])
        self.filter_all(True)
        self.assertIsNone(self.page.evaluate(f"localStorage.getItem('{FILTER_KEY}')"))
        self.filter_all(False)
        self.page.reload()
        self.page.wait_for_function("!document.getElementById('refreshDataBtn').disabled")
        self.assertEqual(self.page.evaluate("state.providerFilters"), [])
        self.filter_all(True)
        self.assertIsNone(self.page.evaluate(f"localStorage.getItem('{FILTER_KEY}')"))

    def test_empty_wallet_buyme_and_brand_results(self):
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
        expect(self.page.locator("#walletCardSubmitBtn")).to_be_disabled()
        self.page.locator("#walletBalanceInput").fill("250")
        expect(self.page.locator("#walletCardSubmitBtn")).to_be_enabled()
        self.page.locator("#walletCardForm button[type=submit]").click()
        expect(self.page.locator("#walletSubtitleText")).to_have_text("כל השוברים והמועדונים שלי")
        expect(self.page.locator("#statBrandsCount")).to_have_text("2")
        self.page.locator("#allBrandsToggleBtn").click()
        self.page.locator("#brandsDropdownList button").filter(has_text="BuyMe only").click()
        expect(self.page.locator("#selectedBrandMaxDiscount")).to_have_text("—")
        expect(self.page.locator("#walletMatchedSection")).to_be_visible()
        expect(self.page.locator("#voucherCountMeta")).to_have_text("0 אפשרויות")
        self.assertEqual(self.page.locator("#tabChannelAll, #tabChannelOnline").count(), 0)
        expect(self.page.locator("#vouchersList")).to_have_text("לא נמצאו שוברים לרכישה בהנחה עבור מותג זה.")
        self.assertEqual(self.page.locator("#vouchersList button").count(), 0)
        self.page.locator("[data-wallet-card-id]").click()
        self.page.locator("#walletBalanceInput").fill("0")
        expect(self.page.locator("#walletCardSubmitBtn")).to_be_disabled()
        self.page.locator("#walletDeleteCardBtn").click()
        expect(self.page.locator("#statBrandsCount")).to_have_text("0")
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
        self.page.locator("#loyaltyClubContainer [data-club-id]").click()
        expect(self.page.locator("#appModalBadge")).to_be_hidden()
        self.assertNotIn("border-b", self.page.locator("#appModalHeader").get_attribute("class"))
        self.assertNotIn("border-t", self.page.locator("#appModalFooter").get_attribute("class"))
        self.page.locator("#appModalCloseBtn").click()
        self.page.locator("#searchModeVoucherBtn").click()
        self.page.locator("#searchModeBrandBtn").click()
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
            "search_mode_switched", "wallet_card_saved",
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
        # The embedded snapshot is not an update, so no update date is claimed
        expect(self.page.locator("#syncTimestamp")).to_have_text("—")
        expect(self.page.locator("#syncNotice")).to_contain_text("מוצגת רשימה חלקית בלבד")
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

    def test_hero_copy_version_and_no_sheets_wording(self):
        self.load()
        header = self.page.locator("header").inner_text()
        self.assertIn("כל ההנחות שלי במקום אחד", header)
        self.assertNotIn("בוחרים חכם", self.page.content())
        expect(self.page.locator("#appVersionLabel")).to_have_text("v1.4.3")
        self.page.locator("#refreshDataBtn").click()
        expect(self.page.locator("#statusToast")).to_have_text("הנתונים עודכנו")
        body = self.page.locator("body").inner_text()
        self.assertNotIn("Sheets", body)
        self.assertNotIn("שיטס", body)

    def test_share_uses_native_share_then_clipboard_fallback(self):
        self.load()
        self.page.evaluate("""
            window.shared = null;
            navigator.share = async (data) => { window.shared = data; };
        """)
        self.page.locator("#shareSiteBtn").click()
        self.page.wait_for_function("window.shared !== null")
        self.assertEqual(self.page.evaluate("window.shared.url"), "http://app.test/")
        self.page.evaluate("""
            delete navigator.share;
            Object.defineProperty(navigator, 'share', {configurable: true, value: undefined});
            window.copiedText = '';
            Object.defineProperty(navigator, 'clipboard', {
                configurable: true, value: {writeText: async text => {window.copiedText = text;}}
            });
        """)
        self.page.locator("#shareSiteBtn").click()
        expect(self.page.locator("#statusToast")).to_have_text("קישור לאתר הועתק ללוח")
        self.assertEqual(self.page.evaluate("window.copiedText"), "http://app.test/")

    def test_search_by_voucher_with_category_filter(self):
        self.load()
        self.page.locator("#allBrandsToggleBtn").click()
        self.page.locator("[data-brand-id=regular]").click()
        expect(self.page.locator("#selectedBrandWorkspace")).to_be_visible()
        self.page.locator("#searchModeVoucherBtn").click()
        expect(self.page.locator("#searchModeVoucherBtn")).to_have_attribute("aria-selected", "true")
        expect(self.page.locator("#selectedBrandWorkspace")).to_be_hidden()
        expect(self.page.locator("#brandSearchInput")).to_be_hidden()
        self.page.locator("#voucherLookupSelect").select_option("tav_hazahav")
        chips = self.page.locator("#voucherCategoryChips button").all_inner_texts()
        self.assertEqual([c.strip() for c in chips], ["הכל", "Fashion", "כללי"])
        self.assertEqual([t.strip() for t in self.page.locator("#voucherBrandsList li").all_inner_texts()], ["Other", "Regular"])
        self.page.locator("#voucherCategoryChips [data-category='כללי']").click()
        self.assertEqual([t.strip() for t in self.page.locator("#voucherBrandsList li").all_inner_texts()], ["Other"])
        expect(self.page.locator("#voucherLookupCount")).to_have_text("1 מותגים")
        self.page.locator("#searchModeBrandBtn").click()
        expect(self.page.locator("#selectedBrandWorkspace")).to_be_visible()

    def test_wallet_collapse_keeps_wallet_in_view(self):
        self.page.set_viewport_size({"width": 390, "height": 500})
        self.load()
        self.page.locator("#walletToggleBtn").click()
        self.page.locator("#walletTabClubsBtn").click()
        self.page.locator("#walletSaveCloseBtn").scroll_into_view_if_needed()
        self.page.locator("#walletSaveCloseBtn").click()
        self.page.wait_for_function("document.getElementById('walletSection').getBoundingClientRect().top >= -1")
        top = self.page.evaluate("document.getElementById('walletSection').getBoundingClientRect().top")
        self.assertLess(top, 500)

    def test_modal_makes_page_inert_and_restores_it(self):
        self.load()
        self.page.locator("#footerContactBtn").click()
        self.assertTrue(self.page.evaluate("document.querySelector('main').inert && document.querySelector('header').inert"))
        for _ in range(6):
            self.page.keyboard.press("Tab")
            self.assertTrue(self.page.evaluate(
                "document.getElementById('appModalOverlay').contains(document.activeElement) || document.activeElement === document.body"
            ))
        self.page.keyboard.press("Escape")
        self.assertFalse(self.page.evaluate("document.querySelector('main').inert"))
        expect(self.page.locator("#footerContactBtn")).to_be_focused()

    def test_birthday_banner_is_a_real_button(self):
        self.load({"vouchers_db_user_profile_v1": json.dumps({"birthDay": 1, "birthMonth": 0, "clubIds": ["club1"]})})
        self.page.evaluate("state.userProfile.birthMonth = new Date().getMonth() + 1; renderBirthdayBanner()")
        banner = self.page.locator("#birthdayBannerCard")
        self.assertEqual(banner.evaluate("el => el.tagName"), "BUTTON")
        self.assertIn("לפרטים", banner.inner_text())
        banner.focus()
        self.page.keyboard.press("Enter")
        expect(self.page.locator("#appModalTitle")).to_have_text("הטבות יום הולדת פעילות החודש")

    def test_brand_list_keyboard_navigation(self):
        self.load()
        search = self.page.locator("#brandSearchInput")
        search.focus()
        self.page.keyboard.press("ArrowDown")
        expect(search).to_have_attribute("aria-expanded", "true")
        first = self.page.locator("#brandsDropdownList [role=option]").first
        expect(first).to_be_focused()
        self.page.keyboard.press("Enter")
        expect(search).to_be_focused()
        expect(search).to_have_attribute("aria-expanded", "false")
        expect(self.page.locator("#selectedBrandWorkspace")).to_be_visible()

    def test_accessibility_statement_and_h1(self):
        self.load()
        self.assertEqual(self.page.locator("h1").count(), 1)
        self.assertIn("Shopping 4 me", self.page.locator("h1").inner_text())
        self.page.locator("#footerA11yBtn").click()
        expect(self.page.locator("#appModalTitle")).to_have_text("הצהרת נגישות")
        self.page.locator("#a11yContactBtn").click()
        expect(self.page.locator("#appModalTitle")).to_have_text("אפשר ליצור איתי קשר 😊")

    def test_form_fields_do_not_trigger_ios_zoom(self):
        self.load()
        # Tests run without Tailwind, so check the size class each field carries (iOS zooms below 16px)
        self.page.locator("#walletToggleBtn").click()
        self.page.locator("#walletAccordionAddBtn").click()
        classes = self.page.evaluate("[...document.querySelectorAll('input:not([type=checkbox]), select')].map(e => e.id + ':' + e.className)")
        self.assertGreaterEqual(len(classes), 7)
        for entry in classes:
            self.assertIn("text-[16px]", entry)

    def test_failed_refresh_keeps_live_data_and_provider_selection(self):
        self.load()
        self.page.wait_for_function("state.dataSource === 'live'")
        self.page.locator("#providerFilterDropdown").evaluate("(el) => el.open = true")
        self.page.locator("input[data-provider][value='Provider A']").uncheck()
        stamp = self.page.locator("#syncTimestamp").inner_text()
        self.offline = True
        self.page.locator("#refreshDataBtn").click()
        expect(self.page.locator("#statusToast")).to_have_text("לא ניתן להתחבר כרגע — מוצגים הנתונים האחרונים")
        self.page.wait_for_function("!document.getElementById('refreshDataBtn').disabled")
        self.assertEqual(self.page.evaluate("state.dataSource"), "live")
        self.assertEqual(self.page.evaluate("state.providerFilters"), ["Live-only provider"])
        self.assertEqual(
            self.page.locator("input[data-provider]").evaluate_all("els => els.map(e => e.value)"),
            ["Provider A", "Live-only provider"],
        )
        expect(self.page.locator("#syncTimestamp")).to_have_text(stamp)
        expect(self.page.locator("#syncNotice")).to_have_text("לא ניתן להתחבר כרגע, הנתונים המוצגים הינם מהעדכון האחרון")
        self.offline = False
        self.page.locator("#refreshDataBtn").click()
        expect(self.page.locator("#syncNotice")).to_be_hidden()

    def test_offline_return_visit_shows_last_full_data(self):
        self.load({
            FILTER_KEY: json.dumps(["Live-only provider"]),
            "vouchers_db_my_wallet_v3": json.dumps([
                {"id": 5, "voucherId": "buyme", "name": "BuyMe", "balance": 500, "isLinked": True},
            ]),
        })
        expect(self.page.locator("#syncNotice")).to_be_hidden()
        stamp = self.page.locator("#syncTimestamp").inner_text()
        snapshot = """JSON.stringify({
            vouchers: state.vouchers, clubs: state.clubs, wallet: state.walletCards, filters: state.providerFilters,
            shown: state.cachedFilteredBrands.map(r => [r.brand.brand_id, r.maxDiscount, r.brand.buyme, r.brand.buyme_options.map(o => o.urls)]),
        })"""
        before = self.page.evaluate(snapshot)
        self.offline = True
        self.page.reload()
        self.page.wait_for_function("!document.getElementById('refreshDataBtn').disabled")
        self.assertEqual(self.page.evaluate("state.dataSource"), "cached")
        self.assertEqual(self.page.evaluate(snapshot), before)
        expect(self.page.locator("#syncTimestamp")).to_have_text(stamp)
        expect(self.page.locator("#syncNotice")).to_have_text("לא ניתן להתחבר כרגע, הנתונים המוצגים הינם מהעדכון האחרון")
        self.offline = False
        self.page.locator("#refreshDataBtn").click()
        self.page.wait_for_function("state.dataSource === 'live'")
        expect(self.page.locator("#syncNotice")).to_be_hidden()

    def test_live_data_replaces_cached_data(self):
        self.load()
        self.page.evaluate(f"""
            const cache = JSON.parse(localStorage.getItem('{CACHE_KEY}'));
            cache.brands.push({{...cache.brands[0], brand_id: 'gone', canonical_name: 'Gone'}});
            cache.savedAt = '2020-01-01T00:00:00.000Z';
            localStorage.setItem('{CACHE_KEY}', JSON.stringify(cache));
        """)
        self.held = list(SHEETS)
        self.page.reload()
        self.assertTrue(self.page.evaluate("state.brands.some(b => b.brand_id === 'gone')"))
        expect(self.page.locator("#syncTimestamp")).to_contain_text("2020")
        self.held = []
        self.page.reload()
        self.page.wait_for_function("!document.getElementById('refreshDataBtn').disabled")
        self.assertFalse(self.page.evaluate("state.brands.some(b => b.brand_id === 'gone')"))
        self.assertNotIn("Gone", self.page.evaluate(f"localStorage.getItem('{CACHE_KEY}')"))

    def test_first_visit_loading_notice_and_slow_buyme(self):
        self.held = list(SHEETS)
        self.page.goto("http://app.test")
        expect(self.page.locator("#syncNotice")).to_have_text("הנתונים בטעינה — מוצגת בינתיים רשימה חלקית")
        self.held = ["BuyMe"]
        self.page.reload()
        # Brands and providers appear although BuyMe has not answered
        expect(self.page.locator("input[data-provider][value='Live-only provider']")).to_have_count(1)
        expect(self.page.locator("#syncNotice")).to_be_hidden()
        self.assertTrue(self.page.locator("#refreshDataBtn").is_disabled())

    def test_broken_or_full_storage_does_not_block_live_data(self):
        for broken in ["{broken", "null", "[]", '{"savedAt":"x"}',
                       '{"savedAt":"2026-01-01","vouchers":[null],"brands":[{}],"clubs":[],"buymeBrands":[]}']:
            self.load()  # wait for the load to finish, so it can't overwrite the broken value
            self.page.evaluate("([k, v]) => localStorage.setItem(k, v)", [CACHE_KEY, broken])
            self.offline = True
            self.page.reload()
            self.page.wait_for_function("!document.getElementById('refreshDataBtn').disabled")
            self.assertEqual(self.page.evaluate("state.dataSource"), "offline")
            self.offline = False
        self.page.add_init_script(f"""
            const setItem = Storage.prototype.setItem;
            Storage.prototype.setItem = function (key, value) {{
                if (key === '{CACHE_KEY}') throw new DOMException('full', 'QuotaExceededError');
                return setItem.call(this, key, value);
            }};
        """)
        self.load()
        self.assertEqual(self.page.evaluate("state.dataSource"), "live")
        expect(self.page.locator("#statVouchersCount")).to_have_text("2")

    def test_birthday_banner_without_clubs_opens_wallet_clubs(self):
        self.load()
        self.page.evaluate("state.userProfile.birthMonth = new Date().getMonth() + 1; renderBirthdayBanner()")
        banner = self.page.locator("#birthdayBannerCard")
        expect(banner).to_be_visible()
        expect(self.page.locator("#birthdayBannerTitle")).to_have_text("🎉 החודש חוגגים יום הולדת!")
        expect(self.page.locator("#birthdayBannerSubtitle")).to_have_text(
            "אפשר להוסיף מועדונים כדי לראות איזה הטבות מגיעות לי החודש"
        )
        banner.click()
        expect(self.page.locator("#appModalOverlay")).to_be_hidden()
        expect(self.page.locator("#walletTabClubsPanel")).to_be_visible()
        self.page.locator("[data-profile-club-id]").click()
        expect(self.page.locator("#birthdayBannerSubtitle")).to_have_text("הטבות: Club")
        # No birthday entered: no banner
        self.page.evaluate("state.userProfile.birthMonth = null; renderBirthdayBanner()")
        expect(banner).to_be_hidden()


if __name__ == "__main__":
    unittest.main()
