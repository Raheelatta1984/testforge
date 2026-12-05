"""Tests for the CAPTCHA solver: pluggable backends, config, and the API.

The solver is a first-class feature, so the tests cover the engine (heuristic,
pluggable OCR, sitekey adapters), the facade's input bounds and redaction, and
the HTTP surface. They assert the solver is honest: it never claims a challenge
it did not solve.
"""

import base64
import unittest
from unittest.mock import patch

from app import captcha
from app.captcha import (
    CaptchaSolver,
    HeuristicBackend,
    HcaptchaBackend,
    OcrBackend,
    RecaptchaBackend,
    SolveResult,
)


class HeuristicBackendTests(unittest.TestCase):
    """The deterministic offline backend."""

    def setUp(self):
        self.backend = HeuristicBackend()

    def test_solves_addition(self):
        result = self.backend.solve("3 + 4")
        self.assertTrue(result.success)
        self.assertEqual(result.text, "7")
        self.assertEqual(result.backend, "heuristic")
        self.assertEqual(result.confidence, 1.0)

    def test_solves_subtraction_multiplication_division(self):
        self.assertEqual(self.backend.solve("10 - 4").text, "6")
        self.assertEqual(self.backend.solve("12 * 3").text, "36")
        self.assertEqual(self.backend.solve("9 / 2").text, "4.5")

    def test_handles_equals_and_whitespace(self):
        self.assertEqual(self.backend.solve("  3 + 4 = ?  ").text, "7")

    def test_non_integer_result_is_not_truncated(self):
        self.assertEqual(self.backend.solve("1 / 3").text, "0.333333")

    def test_solves_word_challenge_by_normalization(self):
        result = self.backend.solve("apple")
        self.assertTrue(result.success)
        self.assertEqual(result.text, "apple")
        self.assertLess(result.confidence, 1.0)

    def test_alphanumeric_token(self):
        result = self.backend.solve("ab12-Cd")
        self.assertTrue(result.success)
        self.assertEqual(result.text, "ab12-Cd")

    def test_unsolved_for_unparseable_challenge(self):
        result = self.backend.solve("not a captcha !!!")
        self.assertFalse(result.success)
        self.assertIsNone(result.text)
        self.assertIn("not a supported heuristic form", result.note)

    def test_empty_challenge_is_unsolved(self):
        self.assertFalse(self.backend.solve("").success)
        self.assertFalse(self.backend.solve(None).success)

    def test_does_not_read_images(self):
        result = self.backend.solve(challenge=None, image="aGVsbG8=")
        self.assertFalse(result.success)
        self.assertIn("text challenges, not images", result.note)

    def test_division_by_zero_is_reported(self):
        result = self.backend.solve("5 / 0")
        self.assertFalse(result.success)
        self.assertIn("Division by zero", result.note)


class OcrBackendTests(unittest.TestCase):
    """The pluggable image path."""

    def setUp(self):
        OcrBackend._providers.clear()

    def test_unsolved_without_a_provider(self):
        with patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("TF_CAPTCHA_OCR_PROVIDER", None)
            result = OcrBackend().solve(image="aGVsbG8=")
        self.assertFalse(result.success)
        self.assertIn("No OCR provider configured", result.note)

    def test_unsolved_when_provider_not_registered(self):
        import os
        with patch.dict("os.environ", {"TF_CAPTCHA_OCR_PROVIDER": "tesseract"}):
            result = OcrBackend().solve(image="aGVsbG8=")
        self.assertFalse(result.success)
        self.assertIn("not registered", result.note)

    def test_solves_with_a_registered_provider(self):
        def fake_ocr(raw: bytes) -> str:
            return "solved-text"
        OcrBackend.register_provider("tesseract", fake_ocr)
        import os
        with patch.dict("os.environ", {"TF_CAPTCHA_OCR_PROVIDER": "tesseract"}):
            result = OcrBackend().solve(image=base64.b64encode(b"img").decode())
        self.assertTrue(result.success)
        self.assertEqual(result.text, "solved-text")
        self.assertEqual(result.backend, "ocr")

    def test_provider_returning_none_is_unsolved(self):
        OcrBackend.register_provider("tesseract", lambda raw: None)
        import os
        with patch.dict("os.environ", {"TF_CAPTCHA_OCR_PROVIDER": "tesseract"}):
            result = OcrBackend().solve(image=base64.b64encode(b"img").decode())
        self.assertFalse(result.success)
        self.assertIn("could not read", result.note)

    def test_provider_exception_is_reported_not_raised(self):
        def boom(raw: bytes) -> str:
            raise RuntimeError("provider down")
        OcrBackend.register_provider("tesseract", boom)
        import os
        with patch.dict("os.environ", {"TF_CAPTCHA_OCR_PROVIDER": "tesseract"}):
            result = OcrBackend().solve(image=base64.b64encode(b"img").decode())
        self.assertFalse(result.success)
        self.assertEqual(result.error, "RuntimeError")

    def test_register_provider_rejects_bad_input(self):
        with self.assertRaises(ValueError):
            OcrBackend.register_provider("", lambda raw: "x")
        with self.assertRaises(ValueError):
            OcrBackend.register_provider("x", "not-callable")


class SitekeyBackendTests(unittest.TestCase):
    """The reCAPTCHA / hCaptcha adapters."""

    def test_recaptcha_not_configured_without_credentials(self):
        import os
        with patch.dict("os.environ", {}, clear=False):
            for key in ("TF_CAPTCHA_RECAPTCHA_SITEKEY", "TF_CAPTCHA_RECAPTCHA_SECRET"):
                os.environ.pop(key, None)
            result = RecaptchaBackend().solve("challenge")
        self.assertFalse(result.success)
        self.assertIn("not configured", result.note)

    def test_hcaptcha_not_configured_without_credentials(self):
        import os
        with patch.dict("os.environ", {}, clear=False):
            for key in ("TF_CAPTCHA_HCAPTCHA_SITEKEY", "TF_CAPTCHA_HCAPTCHA_SECRET"):
                os.environ.pop(key, None)
            result = HcaptchaBackend().solve("challenge")
        self.assertFalse(result.success)
        self.assertIn("not configured", result.note)

    def test_recaptcha_solves_with_credentials_and_solver(self):
        backend = RecaptchaBackend()
        backend.set_solver(lambda opts: "token-123")
        import os
        with patch.dict("os.environ", {
            "TF_CAPTCHA_RECAPTCHA_SITEKEY": "site",
            "TF_CAPTCHA_RECAPTCHA_SECRET": "secret",
        }):
            result = backend.solve("challenge")
        self.assertTrue(result.success)
        self.assertEqual(result.text, "token-123")

    def test_recaptcha_credentials_but_no_solver(self):
        backend = RecaptchaBackend()
        backend.set_solver(None)
        import os
        with patch.dict("os.environ", {
            "TF_CAPTCHA_RECAPTCHA_SITEKEY": "site",
            "TF_CAPTCHA_RECAPTCHA_SECRET": "secret",
        }):
            result = backend.solve("challenge")
        self.assertFalse(result.success)
        self.assertIn("no solver registered", result.note)


class SolverFacadeTests(unittest.TestCase):
    """The facade: dispatch, bounds, redaction, overview."""

    def setUp(self):
        captcha.reset_solver()

    def test_default_backend_is_heuristic(self):
        solver = CaptchaSolver()
        self.assertEqual(solver.default_backend, "heuristic")

    def test_solve_dispatches_to_chosen_backend(self):
        solver = CaptchaSolver()
        result = solver.solve(challenge="2 + 2", backend="heuristic")
        self.assertTrue(result.success)
        self.assertEqual(result.text, "4")

    def test_unknown_backend_is_reported(self):
        solver = CaptchaSolver()
        result = solver.solve(challenge="2+2", backend="nope")
        self.assertFalse(result.success)
        self.assertEqual(result.error, "unknown_backend")
        self.assertIn("Unknown CAPTCHA backend", result.note)

    def test_challenge_too_long_is_refused(self):
        solver = CaptchaSolver(max_text_chars=5)
        result = solver.solve(challenge="abcdefg")
        self.assertFalse(result.success)
        self.assertEqual(result.error, "challenge_too_long")

    def test_non_string_challenge_is_refused(self):
        solver = CaptchaSolver()
        result = solver.solve(challenge=12345)  # type: ignore[arg-type]
        self.assertFalse(result.success)
        self.assertEqual(result.error, "bad_challenge")

    def test_invalid_image_is_refused(self):
        solver = CaptchaSolver()
        result = solver.solve(image="!!!not-base64!!!", backend="ocr")
        self.assertFalse(result.success)
        self.assertEqual(result.error, "bad_image")

    def test_image_too_large_is_refused(self):
        solver = CaptchaSolver(max_image_bytes=16)
        big = base64.b64encode(b"x" * 64).decode()
        result = solver.solve(image=big, backend="ocr")
        self.assertFalse(result.success)
        self.assertEqual(result.error, "image_too_large")

    def test_text_backend_rejects_image_input(self):
        solver = CaptchaSolver()
        result = solver.solve(image="aGVsbG8=", backend="heuristic")
        self.assertFalse(result.success)
        self.assertIn("use the 'ocr' backend", result.note)

    def test_backend_exception_is_captured(self):
        solver = CaptchaSolver()
        # A registered backend that raises mid-solve must be caught by the
        # facade and reported, not allowed to crash the request.
        solver._backends["heuristic"].solve = lambda *a, **k: (_ for _ in ()).throw(
            RuntimeError("boom"))
        result = solver.solve(challenge="anything", backend="heuristic")
        self.assertFalse(result.success)
        self.assertEqual(result.error, "RuntimeError")

    def test_overview_lists_all_backends_and_limits(self):
        solver = CaptchaSolver()
        overview = solver.overview()
        self.assertEqual(overview["feature"], "CAPTCHA solver")
        self.assertEqual(set(overview["backends"]), set(captcha.BACKEND_NAMES))
        self.assertEqual(overview["default_backend"], "heuristic")
        self.assertEqual(overview["limits"]["max_text_chars"],
                         captcha.DEFAULT_MAX_TEXT_CHARS)

    def test_health_reports_availability(self):
        solver = CaptchaSolver()
        health = solver.health()
        self.assertTrue(health["ok"])
        self.assertIn("heuristic", health["backends"])
        self.assertTrue(health["backends"]["heuristic"]["available"])

    def test_register_rejects_unknown_name(self):
        solver = CaptchaSolver()

        class _OddBackend(captcha.Backend):
            name = "not-a-real-backend"

            def solve(self, challenge=None, *, image=None, options=None):
                return SolveResult(success=False, backend=self.name)

        with self.assertRaises(ValueError):
            solver.register(_OddBackend())

    def test_result_as_dict_is_redacted(self):
        # The raw challenge never appears in the structured result.
        result = SolveResult(success=False, backend="heuristic",
                             note="unsolved", error="bad_challenge")
        payload = result.as_dict()
        self.assertNotIn("challenge", payload)
        self.assertEqual(payload["backend"], "heuristic")

class CaptchaApiTests(unittest.TestCase):
    """The HTTP surface."""

    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        import app.main as app_main
        cls.client = TestClient(app_main.app)

    def setUp(self):
        captcha.reset_solver()

    def test_analyze_solves_arithmetic(self):
        response = self.client.post("/api/captcha/analyze", json={"challenge": "6 * 7"})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["result"]["text"], "42")
        self.assertEqual(body["result"]["backend"], "heuristic")

    def test_analyze_with_explicit_backend(self):
        response = self.client.post("/api/captcha/analyze",
                                    json={"challenge": "word", "backend": "heuristic"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["result"]["success"])

    def test_analyze_rejects_empty_body(self):
        response = self.client.post("/api/captcha/analyze", json={})
        self.assertEqual(response.status_code, 400)

    def test_analyze_rejects_oversized_challenge(self):
        response = self.client.post("/api/captcha/analyze",
                                    json={"challenge": "x" * 1000})
        self.assertEqual(response.status_code, 413)

    def test_analyze_rejects_bad_options(self):
        response = self.client.post("/api/captcha/analyze",
                                    json={"challenge": "1+1", "options": "nope"})
        self.assertEqual(response.status_code, 400)

    def test_analyze_reports_unknown_backend_without_failing(self):
        response = self.client.post("/api/captcha/analyze",
                                    json={"challenge": "1+1", "backend": "nope"})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["result"]["error"], "unknown_backend")

    def test_overview_endpoint(self):
        response = self.client.get("/api/captcha/overview")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["feature"], "CAPTCHA solver")
        self.assertIn("backends", body)

    def test_backends_endpoint(self):
        response = self.client.get("/api/captcha/backends")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["default"], "heuristic")
        self.assertIn("heuristic", body["backends"])

    def test_health_endpoint(self):
        response = self.client.get("/api/captcha/health")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])


if __name__ == "__main__":
    unittest.main()
