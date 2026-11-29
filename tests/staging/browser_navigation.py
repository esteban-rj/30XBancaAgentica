import unittest

from playwright.sync_api import expect, sync_playwright

from test_dashboard import OWNER_KEY, StagingDashboardFixture


class DashboardNavigationTests(StagingDashboardFixture):
    def test_private_views(self):
        self.seed()
        with sync_playwright() as engine:
            browser = engine.chromium.launch(channel="chrome")
            try:
                self.check_routes(browser.new_page())
            finally:
                browser.close()

    def check_routes(self, page):
        navigation = page.get_by_role("navigation", name="Account sections")

        def check_view(route, title):
            expect(page.get_by_role("heading", level=1)).to_have_text(title)
            expect(navigation.locator('[aria-current="page"]')).to_have_attribute("href", "#" + route)
            expect(page.locator("main [data-view]:visible")).to_have_attribute("id", "view-" + route)
            filtered = route in ("overview", "anomalies", "transactions")
            for selector in ("#month-control", "#currency-control"):
                expect(page.locator(selector)).to_be_visible(visible=filtered)

        page.goto(f"http://127.0.0.1:{self.server.server_port}/#anomalies")
        page.get_by_label("Owner access key").fill(OWNER_KEY)
        page.get_by_role("button", name="Sign in").click()
        check_view("anomalies", "Spending anomalies")
        page.reload()
        check_view("anomalies", "Spending anomalies")
        for route, title in (("transactions", "Transactions"), ("obligations", "Obligations"), ("skills", "Saved skills")):
            navigation.locator(f'[href="#{route}"]').click()
            check_view(route, title)
        expect(page.locator("#skill-list")).to_contain_text("Monthly spending alert")
        page.go_back()
        check_view("obligations", "Obligations")
        expect(page.locator("#obligation-list")).to_contain_text("Synthetic rent")
        page.go_forward()
        check_view("skills", "Saved skills")
        page.set_viewport_size({"width": 375, "height": 812})
        navigation.locator('[href="#overview"]').focus()
        page.keyboard.press("Enter")
        check_view("overview", "Account overview")
        expect(page.locator("#spending-title")).to_be_visible()
        page.goto(f"http://127.0.0.1:{self.server.server_port}/#unknown-view")
        page.reload()
        check_view("overview", "Account overview")


if __name__ == "__main__":
    unittest.main()
