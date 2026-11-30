"""Desktop/CLI profile sharing and display operations against synthetic responses."""

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from test_fleet import Fleet, MonitorServer, Store, StoreError, cli, obj, registered_devices
from display_controls import operate
from narae_client import BridgeError
from secure_store import pasted_profile


ADDRESS = "https://example.invalid/mcp?one=1&not=2"
TOKEN = "FAKE_DESKTOP_TEST_TOKEN"
CONNECTION = f"서버 이름: 나래 MCP\nMCP 주소: {ADDRESS}\nBearer 토큰: {TOKEN}"


class PasteTests(unittest.TestCase):
    def test_apk_clipboard_and_markdown(self):
        expected = {"url": ADDRESS, "token": TOKEN}
        self.assertEqual(pasted_profile(CONNECTION), expected)
        markdown = f"&#x20;MCP 주소: [{ADDRESS}]({ADDRESS})\\\r\n  Bearer 토큰: {TOKEN}\\"
        self.assertEqual(pasted_profile(markdown), expected)
        for text in (CONNECTION + "\n" + CONNECTION, f"Bearer 토큰: {TOKEN}",
                     CONNECTION.replace("https://", "http://"), CONNECTION.replace(TOKEN, "a b"),
                     CONNECTION.replace(ADDRESS, f"[{ADDRESS}](https://other.invalid/)")):
            with self.assertRaises(StoreError) as error:
                pasted_profile(text)
            self.assertNotIn(TOKEN, str(error.exception))


@unittest.skipUnless(os.name == "nt", "Actual Windows DPAPI required")
class DesktopStoreTests(unittest.TestCase):
    def test_app_and_cli_share_new_encrypted_profiles_without_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            fleet = Fleet([], lambda name: Store(folder, name).load(), discover=lambda: registered_devices(folder))
            with MonitorServer(fleet, profiles_dir=folder) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    def request(path, data=None, authenticated=True):
                        headers = {"X-Narae-Session": server.nonce} if authenticated else {}
                        body = None
                        if data is not None:
                            headers["Content-Type"] = "application/json"
                            body = json.dumps(data).encode()
                        req = urllib.request.Request(server.origin + path, data=body, headers=headers)
                        try:
                            response = urllib.request.urlopen(req, timeout=3)
                        except urllib.error.HTTPError as error:
                            response = error
                        with response:
                            payload = response.read()
                            self.assertNotIn(TOKEN.encode(), payload)
                            self.assertNotIn(ADDRESS.encode(), payload)
                            return response.status, json.loads(payload)

                    self.assertEqual(request("/api/devices")[1]["devices"], [])
                    form = {"device": "from-app", "connection": CONNECTION}
                    self.assertEqual(request("/api/register", form, authenticated=False)[0], 403)
                    self.assertEqual(request("/api/register", form)[1]["result"], {"device": "from-app"})
                    self.assertEqual(request("/api/register", form)[0], 400)
                    self.assertNotIn(TOKEN.encode(), Store(folder, "from-app").path.read_bytes())
                    out, stdin = io.StringIO(), io.TextIOWrapper(io.BytesIO(CONNECTION.encode()))
                    args = ["cli", "--data-dir", folder, "--device", "from-cli", "register", "--paste"]
                    with patch.object(sys, "argv", args), patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(out):
                        self.assertEqual(cli.main(), 0)
                    self.assertNotIn(TOKEN, out.getvalue())
                    self.assertEqual(request("/api/devices")[1]["devices"], ["from-app", "from-cli"])
                    self.assertEqual(cli.resolve_profile(Store(folder, "from-app"))[0]["url"], ADDRESS)
                    self.assertEqual(fleet.devices, {})
                finally:
                    server.shutdown()
                    thread.join(2)


class DisplayDevice:
    def __init__(self, delegated=True):
        self.calls = []
        self.delegated = delegated
        self.polled = 0

    def request(self, method, payload):
        name, args = payload["name"], payload["arguments"]
        self.calls.append((name, args))
        if name == "narae_status":
            return obj({"connected": True, "operator_control_approved": self.delegated,
                        "unlock": {"configured": True, "enabled": True, "allow_remote": True,
                                   "locked": True, "interactive": False}})
        if name == "phone_connection_status":
            return {"isError": True, "content": []}
        if name == "narae_unlock":
            if args["action"] == "start":
                return obj({"state": "queued", "run_id": "synthetic-run"})
            self.polled += 1
            if self.polled == 1:
                return obj({"state": "waiting_for_pattern_grid", "locked": True, "interactive": True})
            return obj({"state": "unlocked", "locked": False, "interactive": True})
        action = args["action"]
        outcome = {"status": "observed", "lock": "locked_verified",
                   "keep_awake": "keeping_awake", "release_awake": "released"}[action]
        return obj({"result": outcome, "interactive": action != "lock", "device_locked": action == "lock",
                    "lock_verified": action == "lock", "support": {"lock": True, "keep_awake": True},
                    "keep_awake": {"active": action == "keep_awake", "remaining_seconds": args.get("seconds", 0)}})


def schema(*actions):
    return {"inputSchema": {"properties": {"action": {"enum": actions}}}}


class DisplayTests(unittest.TestCase):
    def setUp(self):
        self.catalog = {"narae_status": {}, "phone_connection_status": {},
                        "narae_unlock": schema("start", "status", "cancel")}

    def test_wake_starts_once_and_verifies_actual_state(self):
        device = DisplayDevice()
        with patch("display_controls.time.sleep"):
            report = operate(device, self.catalog, "wake", reason="사용자가 요청한 기기 켜기")
        requests = [args for name, args in device.calls if name == "narae_unlock"]
        self.assertEqual([req["action"] for req in requests], ["start", "status", "status"])
        self.assertEqual(requests[1], {"action": "status", "run_id": "synthetic-run"})
        self.assertTrue(report["verified"])
        self.assertFalse(report["locked"])

    def test_unsupported_display_and_missing_delegation_send_no_change(self):
        device = DisplayDevice()
        self.assertFalse(operate(device, self.catalog, "status")["supported"]["lock"])
        with self.assertRaises(BridgeError):
            operate(device, self.catalog, "lock", reason="사용자가 요청한 잠금")
        self.assertFalse(any(name == "narae_display" for name, _ in device.calls))
        denied = DisplayDevice(delegated=False)
        with self.assertRaises(BridgeError):
            operate(denied, self.catalog, "wake", reason="사용자가 요청한 기기 켜기")
        self.assertFalse(any(name == "narae_unlock" for name, _ in denied.calls))

    def test_display_lease_requires_capability_and_bounded_duration(self):
        self.catalog["narae_display"] = schema("status", "lock", "keep_awake", "release_awake")
        device = DisplayDevice()
        with self.assertRaises(BridgeError):
            operate(device, self.catalog, "keep-awake", seconds=3601, reason="테스트 요청")
        report = operate(device, self.catalog, "keep-awake", seconds=300, reason="테스트 요청")
        self.assertEqual(report["awake_remaining_seconds"], 300)
        name, args = device.calls[-1]
        self.assertEqual(name, "narae_display")
        self.assertEqual(args["action"], "keep_awake")
        self.assertEqual(args["seconds"], 300)
        self.assertTrue(args["request_id"])

    def test_display_lock_requires_confirmation_and_status_uses_nested_fields(self):
        self.catalog["narae_display"] = schema("status", "lock", "keep_awake", "release_awake")
        device = DisplayDevice()
        status = operate(device, self.catalog, "status")
        self.assertTrue(status["interactive"])
        self.assertFalse(status["locked"])
        self.assertTrue(status["supported"]["keep-awake"])
        self.assertEqual(status["awake_remaining_seconds"], 0)
        locked = operate(device, self.catalog, "lock", reason="테스트 요청")
        self.assertTrue(locked["verified"])
        self.assertTrue(locked["locked"])
        released = operate(device, self.catalog, "release-awake", reason="테스트 요청")
        self.assertFalse(released["awake_active"])
        original_request = device.request

        def report_unverified(method, payload):
            if payload["name"] == "narae_display":
                return obj({"result": "lock_unverified", "lock_verified": False, "device_locked": False})
            return original_request(method, payload)

        device.request = report_unverified
        self.assertFalse(operate(device, self.catalog, "lock", reason="테스트 요청")["verified"])
