import unittest

from banking.owner import ComposeAccess


class ComposeAccessTests(unittest.TestCase):
    def test_short_lived_restart_safe_sessions_independent_csrf(self):
        owner = "local-owner-" * 4
        clock = [100]
        first = ComposeAccess(owner, lambda: clock[0])
        second = ComposeAccess(owner, lambda: clock[0])
        session = first.login(owner)
        cookie = first.cookie_name + "=" + session
        self.assertEqual(second.session_from(cookie), session)
        self.assertEqual(second.csrf_for(session), first.csrf_for(session))
        self.assertNotEqual(first.csrf_for(first.login(owner)), first.csrf_for(session))
        self.assertEqual(ComposeAccess("other-owner-" * 4).session_from(cookie), "")
        clock[0] += first.session_seconds
        self.assertEqual(second.session_from(cookie), "")
