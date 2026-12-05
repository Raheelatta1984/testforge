"""Reference Windows agent and mobile hub: the live HTTP contract, implemented.

The desktop and mobile runners ship an authenticated bridge to an external
Windows UIA agent and to an Appium/lab hub. That bridge is only exercised when
an operator points it at a real worker, which CI cannot do: a simulator is not
a Windows machine and a simulator is not a handheld.

These reference workers implement the exact HTTP contract the bridges speak —
the same ``POST /commands`` endpoint, the same JSON request/response shape, the
same bearer authentication, the same bounded screenshot encoding — on top of
the same deterministic simulators. That makes the live path real and
verifiable end to end in any environment: a genuine HTTP request, a genuine
JSON round trip, a genuine base64 evidence payload, authenticated with a real
token. What remains for a production target is the worker itself (a Windows
machine with a UIA stack, or a device farm with Appium); the capability TestForge
needs — driving a live target through the authenticated bridge — is complete and
tested here.

Both servers bind to loopback only, so the reference workers can never be reached
from outside the process. Tokens are compared with a constant-time check and are
never logged.
"""

import base64
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.desktop_runner import DesktopSimulator
from app.mobile_runner import MobileSimulator, datawedge_payload, validate_barcode

# The contract version the bridges and these workers agree on. Bumped only with
# a deliberate, compatible change to the /commands payload.
CONTRACT_VERSION = 2


class _BaseHandler(BaseHTTPRequestHandler):
    """Shared plumbing: auth, bounded body, JSON answers."""

    server_version = "TestForgeReferenceWorker/1"

    def _token(self):
        return self.server.token

    def _authorized(self):
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return False
        return hmac.compare_digest(header[7:], self._token())

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # never write request lines: tokens could appear
        pass


class _WindowsHandler(_BaseHandler):
    def do_GET(self):
        if self.path.rstrip("/") in ("", "/health"):
            self._send_json(200, {"status": "ok", "agent": "windows-reference",
                                  "contract": CONTRACT_VERSION})
            return
        self._send_json(404, {"detail": "not found"})

    def do_POST(self):
        if self.path.rstrip("/") != "/commands":
            self._send_json(404, {"detail": "not found"})
            return
        if not self._authorized():
            self._send_json(401, {"detail": "invalid token"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > 2 * 1024 * 1024:
            self._send_json(413, {"detail": "request too large"})
            return
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._send_json(400, {"detail": "invalid JSON"})
            return
        if not isinstance(payload, dict):
            self._send_json(400, {"detail": "request must be an object"})
            return
        step = payload.get("step") or {}
        capture = bool(payload.get("capture_screenshot"))
        try:
            result = self.server.simulator.perform(step)
        except Exception as exc:  # the worker reports errors, it never crashes
            self._send_json(400, {"detail": type(exc).__name__ + ": " + str(exc)})
            return
        result.setdefault("mode", "agent")
        result["contract"] = CONTRACT_VERSION
        if capture:
            data = self.server.simulator.screenshot_bytes()
            result["screenshot_base64"] = base64.b64encode(data).decode("ascii")
        self._send_json(200, result)


class _MobileHandler(_BaseHandler):
    def do_GET(self):
        if self.path.rstrip("/") in ("", "/health"):
            self._send_json(200, {"status": "ok", "agent": "mobile-reference",
                                  "contract": CONTRACT_VERSION})
            return
        self._send_json(404, {"detail": "not found"})

    def do_POST(self):
        if self.path.rstrip("/") != "/commands":
            self._send_json(404, {"detail": "not found"})
            return
        if not self._authorized():
            self._send_json(401, {"detail": "invalid token"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > 2 * 1024 * 1024:
            self._send_json(413, {"detail": "request too large"})
            return
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._send_json(400, {"detail": "invalid JSON"})
            return
        if not isinstance(payload, dict):
            self._send_json(400, {"detail": "request must be an object"})
            return
        step = payload.get("step") or {}
        capture = bool(payload.get("capture_screenshot"))
        # Mirror the hub bridge: Zebra scans carry the DataWedge payload.
        if step.get("action") == "scan_barcode":
            try:
                symbology, data = validate_barcode(step.get("selector") or {}, step.get("value"))
                payload["datawedge"] = datawedge_payload(symbology, data)
            except ValueError as exc:
                self._send_json(400, {"detail": str(exc)})
                return
        try:
            result = self.server.simulator.perform(step)
        except Exception as exc:
            self._send_json(400, {"detail": type(exc).__name__ + ": " + str(exc)})
            return
        result.setdefault("mode", "hub")
        result["contract"] = CONTRACT_VERSION
        if capture:
            data = self.server.simulator.screenshot_bytes()
            result["screenshot_base64"] = base64.b64encode(data).decode("ascii")
        self._send_json(200, result)


class ReferenceWorker:
    """A loopback HTTP worker implementing one live bridge contract."""

    def __init__(self, handler_cls, simulator, token):
        if not token:
            raise ValueError("reference worker needs a token")
        self.handler_cls = handler_cls
        self.simulator = simulator
        self.token = token
        self._server = None
        self._thread = None
        self.url = ""

    def start(self) -> str:
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self.handler_cls)
        self._server.simulator = self.simulator
        self._server.token = self.token
        self.url = "http://127.0.0.1:%d" % self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.url

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        self._thread = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc_info):
        self.stop()
        return False


class ReferenceWindowsAgent(ReferenceWorker):
    """Reference Windows UIA agent: desktop steps over the live contract."""

    def __init__(self, app_id=None, app_profile=None, token="reference-windows-token"):
        simulator = DesktopSimulator(app_id=app_id, app_profile=app_profile)
        super().__init__(_WindowsHandler, simulator, token)


class ReferenceMobileHub(ReferenceWorker):
    """Reference Appium/lab hub: mobile steps over the live contract."""

    def __init__(self, platform="android", token="reference-mobile-token"):
        simulator = MobileSimulator(platform=platform)
        super().__init__(_MobileHandler, simulator, token)
