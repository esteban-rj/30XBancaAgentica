from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts.check_project import dashboard_issues


class DashboardGuardTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.static = self.root / "banking" / "static"
        self.static.mkdir(parents=True)
        self.server = self.root / "banking" / "server.py"
        self.server.write_text('ASSETS = {"/": ("index.html", "text/html")}')
        self.index = self.static / "index.html"
        self.index.write_text('<main data-view="overview"></main><script src="/dashboard.js"></script>')
        self.approval = self.static / "belo-approval.html"
        self.approval.write_text('<main><form id="owner-login"></form></main>')

    def issues(self, *extra):
        return list(dashboard_issues({self.server, self.index, self.approval, *extra}, root=self.root))

    def test_existing_dashboard_and_quote_page_can_coexist(self):
        self.assertEqual(self.issues(), [])

    def test_rejects_a_second_dashboard_template(self):
        copy = self.static / "dashboard-copy.html"
        copy.write_text('<script src="/dashboard.js?v=2"></script>')
        self.assertIn("dashboard-copy.html: extend the canonical dashboard", self.issues(copy)[0])

    def test_rejects_a_second_route_to_the_dashboard(self):
        self.server.write_text('ASSETS = {"/": ("index.html", "text/html"), "/other": ("index.html", "text/html")}')
        self.assertEqual(self.issues(), ["banking/server.py: serve the existing dashboard at one route (/)"])
