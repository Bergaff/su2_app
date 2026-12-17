"""Offline and server decisions with isolated in-memory test state."""
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from license_client.license_checker import LicenseChecker, LicenseStatus


class Decisions(unittest.TestCase):
    def setUp(self):
        c = self.client = LicenseChecker.__new__(LicenseChecker)
        c.license_key = "test"
        c._token = "test"
        c._last_check_ts = time.time()
        c._status = LicenseStatus.ACTIVE
        c._offline_until = time.time()+3600
        c._expires_at = None
        c._grace_until = None
        c._save_state = Mock()
        c._reset_state = Mock()
        c._online_call = Mock(return_value={"ok": False, "network": True})

    def test_renewal_before_regular_heartbeat(self):
        c = self.client
        c._expires_at = time.time() - 1
        c._online_call.return_value = {"ok": True, "data": {"product": "personal_monthly"}}
        c._apply_signed_state = Mock()
        c.bootstrap()
        c._online_call.assert_called_once_with("/v1/heartbeat")
        c._apply_signed_state.assert_called_once_with({"product": "personal_monthly"})

    def test_notices(self):
        for days in (1, 2, 3, 5, 7, 0):
            self.client._expires_at = time.time() + days*86400 - 10
            self.assertEqual(self.client.reminder_days(), days if days in (1,3,7) else None)

    def test_deadlines(self):
        c = self.client
        self.assertTrue(c.acquire_run_token()[0])
        c._expires_at = time.time()-120
        c._grace_until = time.time()+60
        self.assertEqual(c.bootstrap(), LicenseStatus.GRACE)
        c._grace_until = time.time()-60
        self.assertFalse(c.acquire_run_token()[0])
        self.assertEqual(c._status, LicenseStatus.EXPIRED)

    def test_expired_cache(self):
        self.client._offline_until = time.time()-1
        self.assertFalse(self.client.acquire_run_token()[0])

    def test_server_decision(self):
        c = self.client
        c._online_call.return_value = {"ok": False, "code": "revoked"}
        self.assertFalse(c.acquire_run_token()[0])
        c._save_state.assert_called_once()
        self.assertEqual(c._status, LicenseStatus.REVOKED)
        self.assertNotEqual(c._status, LicenseStatus.HWID_LIMIT)
        self.assertNotEqual(c._status, LicenseStatus.INVALID)

    def test_refresh_once(self):
        c = self.client
        c._online_call.side_effect = [
            {"ok":False,"code":"bad_token"},
            {"ok":True,"data":{"token":"new","license_key":"test","status":"active","server_ts":time.time()}},
            {"ok":True}]
        self.assertTrue(c.acquire_run_token()[0])
        self.assertEqual(c._online_call.call_count,3)
        c._online_call.assert_called_with("/v1/run_token",{"token":"new"})

    def test_no_offline_fallback_after_rejection(self):
        for failure in ({"network":True},{"code":"bad_signature"},{"code":"deactivated"}):
            self.setUp()
            c = self.client
            c._online_call.side_effect = [{"ok":False,"code":"bad_token"},{"ok":False,**failure}]
            self.assertFalse(c.acquire_run_token()[0])
            self.assertEqual(c._online_call.call_count,2)

    def test_release_offline(self):
        self.assertFalse(self.client.deactivate()[0])
        self.client._reset_state.assert_called_once()


if __name__ == "__main__":
    unittest.main()
