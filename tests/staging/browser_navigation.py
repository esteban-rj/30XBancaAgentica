import unittest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from threading import Event
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from banking.owner import RequestError
from gateway.analytics import month_start
from test_dashboard import OWNER_KEY, StagingDashboardFixture


class DashboardNavigationTests(StagingDashboardFixture):
    def open_page(self, locale):
        engine = sync_playwright().start()
        self.addCleanup(engine.stop)
        browser = engine.chromium.launch(channel="chrome")
        self.addCleanup(browser.close)
        return browser.new_page(locale=locale)

    def test_private_views(self):
        self.seed()
        page = self.open_page("en-US")
        navigation = page.get_by_role("navigation", name="Account sections")

        def check_view(route, title):
            expect(page.get_by_role("heading", level=1)).to_have_text(title)
            expect(navigation.locator('[aria-current="page"]')).to_have_attribute("href", "#" + route)
            expect(page.locator("main [data-view]:visible")).to_have_attribute("id", "view-" + route)
            filtered = route in ("overview", "anomalies", "transactions")
            for selector in ("#month-control", "#currency-control"):
                expect(page.locator(selector)).to_be_visible(visible=filtered)

        page.goto(f"http://127.0.0.1:{self.server.server_port}/#anomalies")
        expect(page.locator("#welcome .brand-mark")).to_have_js_property("naturalWidth", 640)
        expect(page.locator("#welcome .brand")).to_have_text("Ana de Belo")
        expect(page).to_have_title("Ana de Belo · Sign in")
        icon = page.locator('link[rel="icon"]')
        expect(icon).to_have_attribute("href", "/belocito-3d.webp")
        icon_response = page.request.get(icon.evaluate("link => link.href"))
        self.assertEqual(icon_response.headers["content-type"], "image/webp")
        self.assertEqual(icon_response.body()[8:12], b"WEBP")
        page.get_by_label("Owner access key").fill(OWNER_KEY)
        page.get_by_role("button", name="Sign in").click()
        check_view("anomalies", "Spending anomalies")
        expect(page.locator(".sidebar .brand-mark")).to_have_js_property("naturalWidth", 640)
        expect(page.locator(".sidebar .brand")).to_have_accessible_name("Ana de Belo overview")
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

    def test_monthly_currency_panel_uses_existing_session_and_both_languages(self):
        self.seed()
        market = self.server.portfolio_market
        currencies = {"assets": ["COP", "BTC", "TST"]}
        rates = [{"base": "USD", "quote": unit, "date": day, "rate": Decimal(value)}
                 for unit, day, value in (
                     ("COP", "2026-02-27", "4000"), ("COP", "2026-03-31", "3800"),
                     ("BTC", "2026-02-28", "0.00002"), ("BTC", "2026-03-31", "0.000025"),
                 )]
        with patch.object(market, "request", return_value=currencies), patch.object(
                market, "read_rates", return_value=rates), patch.object(market, "today", return_value=date(2026, 3, 31)):
            page = self.open_page("es-CO")
            page.set_viewport_size({"width": 390, "height": 850})
            page.goto(f"http://127.0.0.1:{self.server.server_port}/#overview")
            expect(page.locator("#market-assets")).to_be_hidden()
            page.get_by_label("Clave de acceso del titular").fill(OWNER_KEY)
            page.get_by_role("button", name="Iniciar sesión").click()
            page.get_by_role("button", name="Consultar mis monedas").click()
            expect(page.locator(".market-mascot")).to_have_js_property("naturalWidth", 640)
            expect(page.locator("#market-assets")).to_contain_text("Se valorizó")
            expect(page.locator("#market-assets")).to_contain_text("Se devaluó")
            expect(page.locator("#market-assets")).to_contain_text("Datos insuficientes")
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            page.locator(".toolbar [data-language-picker]").select_option("en")
            expect(page.get_by_role("heading", name="Your currencies against USD")).to_be_visible()
            expect(page.locator("#market-assets")).to_contain_text("Appreciated")
            page.get_by_role("button", name="Sign out").click()
            expect(page.locator("#market-assets > li")).to_have_count(0)

    def test_transaction_history_shows_staging_merchants_for_the_selected_month(self):
        today = datetime.now(timezone.utc).date()
        older = month_start(today, -12)
        self.seed(extra_movements=[
            {"id": "c" * 64, "date": today.isoformat(), "amount": "30900", "currency": "COP",
             "category": "leisure", "direction": "expense", "merchant": "Netflix"},
            {"id": "f" * 64, "date": older.isoformat(), "amount": "18900", "currency": "COP",
             "category": "food", "direction": "expense", "merchant": "Rappi Pro"},
        ])
        page = self.open_page("es-CO")
        page.goto(f"http://127.0.0.1:{self.server.server_port}/#transactions")
        page.get_by_label("Clave de acceso del titular").fill(OWNER_KEY)
        page.get_by_role("button", name="Iniciar sesión").click()
        expect(page.locator("#currency")).to_have_value("all")
        expect(page.locator("#transaction-rows")).to_contain_text("Netflix")
        expect(page.locator("#transaction-rows")).to_contain_text("Compras")
        page.locator("#report-month").select_option(older.isoformat()[:7])
        expect(page.locator("#transaction-rows")).to_contain_text("Rappi Pro")
        expect(page.locator("#transaction-rows")).to_contain_text("18.900 COP")
        expect(page.locator("#transaction-rows")).not_to_contain_text("Netflix")

    def test_language_choice_across_account_views(self):
        prior = month_start(datetime.now(timezone.utc).date(), -1)
        month = prior.isoformat()[:7]
        self.seed(extra_movements=[{"id": "f" * 64, "date": prior.isoformat(), "amount": "1234.012345678901234567",
                                    "currency": "BTC", "category": "food", "direction": "expense"}])
        page = self.open_page("es-CO")
        document = page.locator("html")
        page.goto(f"http://127.0.0.1:{self.server.server_port}/#anomalies")
        expect(document).to_have_attribute("lang", "es")
        expect(page.get_by_role("heading", level=1)).to_have_text("Tu panel de cuenta")
        page.get_by_label("Clave de acceso del titular").fill("invalid-test-key")
        page.get_by_role("button", name="Iniciar sesión").click()
        expect(page.locator("#welcome-message")).to_have_text("La clave de acceso del titular es incorrecta.")
        page.get_by_role("combobox", name="Idioma", exact=True).select_option("en")
        expect(page.locator("#welcome-message")).to_have_text("Invalid owner key.")
        page.reload()
        expect(document).to_have_attribute("lang", "en")
        page.get_by_label("Owner access key").fill(OWNER_KEY)
        page.get_by_role("button", name="Sign in").click()
        workspace = page.locator("#workspace")
        expect(workspace).to_be_visible()
        expect(page.locator("#view-title")).to_have_text("Spending anomalies")
        workspace.get_by_role("combobox", name="Language", exact=True).select_option("es")
        expect(page.locator("#view-title")).to_have_text("Gastos inusuales")
        expect(page.locator("#anomaly-list")).to_contain_text("Compras")
        expect(page).to_have_title("Ana de Belo · Gastos inusuales")
        page.reload()
        expect(document).to_have_attribute("lang", "es")
        expect(page.locator("#view-anomalies")).to_be_visible()

        for route, title in (("overview", "Resumen de la cuenta"), ("obligations", "Obligaciones"),
                             ("skills", "Reglas guardadas"), ("transactions", "Transacciones")):
            page.locator(f'nav a[href="#{route}"]').click()
            expect(page.locator("#view-title")).to_have_text(title)
            expect(page.locator("main [data-view]:visible")).to_have_id("view-" + route)
            if route == "obligations":
                expect(page.locator("#obligation-list")).to_contain_text("Synthetic rent")

        page.locator("#report-month").select_option(month)
        page.locator("#currency").select_option("BTC")
        expense_filter = page.locator('[data-direction="expense"]')
        expense_filter.click()
        rows = page.locator("#transaction-rows")
        expect(rows).to_contain_text("Alimentación")
        expect(rows).to_contain_text("1.234,012345678901234567 BTC")
        spanish_month = page.evaluate("""day => new Intl.DateTimeFormat("es-CO",
            {month: "long", year: "numeric", timeZone: "UTC"}).format(new Date(day + "T00:00:00Z"))""", prior.isoformat())
        expect(page.locator("#report-month option:checked")).to_have_text(spanish_month)
        expect(expense_filter).to_have_attribute("aria-pressed", "true")

        page.get_by_role("combobox", name="Idioma", exact=True).select_option("en")
        expect(document).to_have_attribute("lang", "en")
        expect(page.locator("#view-transactions")).to_be_visible()
        expect(page.locator("#view-title")).to_have_text("Transactions")
        expect(page.locator("#report-month")).to_have_value(month)
        expect(page.locator("#currency")).to_have_value("BTC")
        expect(expense_filter).to_have_attribute("aria-pressed", "true")
        expect(rows).to_contain_text("Food & groceries")
        expect(rows).to_contain_text("1,234.012345678901234567 BTC")

    def test_approval_uses_the_dashboard_language_and_preserves_the_reviewed_quote(self):
        page = self.open_page("es-CO")
        origin = f"http://127.0.0.1:{self.server.server_port}"
        page.goto(origin)
        page.get_by_role("combobox", name="Idioma", exact=True).select_option("en")
        identifier = "11111111-2222-4333-8444-555555555555"
        fingerprint = "a" * 64
        terms = [["Destinatario", "Viajes de Luna"], ["Importe", "1.012345678901234567 BTC"]]
        quote = {"operation": "belo_preview_transfer", "details": terms,
                 "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()}
        review_changed = Event()

        def changed_quote(*args):
            if not review_changed.wait(timeout=10):
                raise TimeoutError("The review did not complete in time.")
            raise RequestError(409, "The quote changed. Review its latest details.")

        with patch.object(self.approvals, "get", return_value={"status": "review", "quote": quote,
                                                             "fingerprint": fingerprint}) as get_quote, \
                patch.object(self.approvals, "decide", side_effect=changed_quote) as decide:
            page.goto(f"{origin}/belo/approve/{identifier}")
            expect(page.locator("html")).to_have_attribute("lang", "en")
            expect(page).to_have_title("Ana de Belo · Review belo transaction")
            expect(page.locator(".brand")).to_contain_text("Ana de Belo")
            get_quote.assert_not_called()
            page.locator('[name="owner_key"]').fill(OWNER_KEY)
            page.get_by_role("button", name="Sign in").click()
            expect(page.get_by_role("button", name="Approve this quote")).to_be_visible()
            for language, heading, choice in (("es", "Revisa tu operación", "Aprobar esta cotización"),
                                               ("en", "Review your transaction", "Approve this quote")):
                page.locator("#language").select_option(language)
                expect(page.get_by_role("heading", level=1)).to_have_text(heading)
                expect(page.get_by_role("button", name=choice)).to_be_enabled()
                expect(page.locator("#review-body dd")).to_have_text([value for _, value in terms])
            get_quote.assert_called_once()
            decide.assert_not_called()
            page.get_by_role("button", name="Reject", exact=True).click()
            try:
                page.locator("#language").select_option("es")
                expect(page.get_by_role("button", name="Aprobar esta cotización")).to_be_disabled()
                expect(page.get_by_role("button", name="Rechazar")).to_be_disabled()
            finally:
                review_changed.set()
            expect(page.locator("#message")).to_have_text("La cotización cambió. Revisa los detalles actualizados.")
            expect(page.locator("#decision-controls button")).to_have_text(["Consultar estado"])
            page.locator("#language").select_option("en")
            expect(page.locator("#message")).to_have_text("The quote changed. Review its latest details.")
            expect(page.locator("#decision-controls button")).to_have_text(["Check status"])
            get_quote.assert_called_once()
            decide.assert_called_once()
            quote_id, csrf, body = decide.call_args.args
            self.assertEqual(quote_id, identifier)
            self.assertTrue(csrf)
            self.assertEqual(body, {"decision": "reject", "fingerprint": fingerprint})


if __name__ == "__main__":
    unittest.main()
