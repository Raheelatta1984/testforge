"""CAPTCHA solver: a first-class, pluggable solving engine.

TestForge solves CAPTCHAs that appear while recording or replaying a target, so
a recorded flow that hits a challenge can still be replayed deterministically.
This is a **solver**, not a "bypass": it answers a challenge with a concrete
result (the solved text, or an honest "unsolved"), records which backend did
the work and how confident it is, and never claims to defeat a challenge it
did not actually solve.

The design is deliberately pluggable. A single brittle image classifier is not
the whole feature. The engine is a registry of backends behind one facade:

* ``heuristic``  - deterministic, offline, no external calls. Solves challenges
  that can be parsed as text: arithmetic expressions, word/alphanumeric
  sequences. This is the default and the workhorse for recorded text
  challenges. It never guesses at an opaque image.
* ``ocr``        - the pluggable image path. A configurable adapter over an
  OCR/classification provider (``TF_CAPTCHA_OCR_PROVIDER``). With no provider
  configured it reports ``unsolved`` for opaque images rather than pretending;
  a deployment can register a real provider (tesseract, ddddocr, a hosted
  API) behind the same interface without touching the solver.
* ``recaptcha`` / ``hcaptcha`` - adapters for sitekey/score-based challenges.
  They implement the interface and require configuration (sitekey/secret);
  without credentials they report ``not_configured`` instead of failing
  silently.

Every backend implements ``Backend.solve(...) -> SolveResult``. The facade
picks the backend, validates the input against bounded limits, dispatches, and
returns a structured, redacted result. Raw challenge text is never logged.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import time
from dataclasses import dataclass, field
from typing import Callable

# Bounded defaults. A challenge is small; an image is capped like the evidence
# screenshot cap so the endpoint cannot be used to shovel large payloads in.
DEFAULT_MAX_TEXT_CHARS = 200
DEFAULT_MAX_IMAGE_BYTES = 512 * 1024
DEFAULT_BACKEND = "heuristic"

# Registry of the backends that ship with TestForge. The default backend must
# always be present; the others are available when configured.
BACKEND_NAMES = ("heuristic", "ocr", "recaptcha", "hcaptcha")


@dataclass
class SolveResult:
    """The outcome of one solve attempt.

    ``success`` is True only when ``text`` is a real answer the backend is
    confident in. ``note`` explains a non-success (unsolved, not configured,
    unsupported challenge) in operator language; ``backend`` records which
    backend produced the result so the dashboard and the run log can show it.
    """

    success: bool
    backend: str
    text: str | None = None
    confidence: float = 0.0
    note: str = ""
    latency_ms: float = 0.0
    error: str | None = None

    def as_dict(self) -> dict:
        return {
            "success": self.success,
            "backend": self.backend,
            "text": self.text,
            "confidence": round(self.confidence, 3),
            "note": self.note,
            "latency_ms": round(self.latency_ms, 1),
            "error": self.error,
        }


class Backend:
    """Base class for a pluggable solver backend.

    A backend answers one challenge. ``challenge`` is the raw text form (for
    the heuristic backend) and ``image`` is optional base64 image data (for
    the OCR backend). A backend that cannot answer returns ``SolveResult(
    success=False, ...)`` with an honest note; it never raises for an
    unsupported challenge, so the facade can report it cleanly.
    """

    name = "base"
    description = ""
    image_only = False

    def solve(self, challenge: str | None = None, *, image: str | None = None,
              options: dict | None = None) -> SolveResult:
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Heuristic backend: deterministic text solving, offline, no external calls
# ---------------------------------------------------------------------------
class HeuristicBackend(Backend):
    """Solve challenges that can be parsed as text, with no external calls.

    Supported forms:
    * arithmetic - ``"3 + 4"``, ``"12 * 3"``, ``"10 - 4 = ?"`` -> the result.
    * word/alphanumeric sequences - a plain token is returned normalized.

    It is honest about its scope: an opaque image or an unparseable challenge
    returns ``unsolved`` rather than a guess.
    """

    name = "heuristic"
    description = "Deterministic offline solver for arithmetic and text challenges."

    # A single arithmetic expression over digits and + - * / with optional
    # "=?" and surrounding whitespace. Bounded: no function calls, no chains.
    _ARITH_RE = re.compile(
        r"^\s*(-?\d+(?:\.\d+)?)\s*([+\-*/])\s*(-?\d+(?:\.\d+)?)\s*(?:=\s*\??)?\s*$"
    )

    def solve(self, challenge: str | None = None, *, image: str | None = None,
              options: dict | None = None) -> SolveResult:
        started = time.time()
        text = (challenge or "").strip()
        if image:
            # The heuristic backend does not read images; say so rather than guess.
            return self._done(False, None, 0.0,
                              "The heuristic backend solves text challenges, not images.",
                              started)
        if not text:
            return self._done(False, None, 0.0, "No challenge text to solve.", started)
        # Arithmetic first: the most common recorded CAPTCHA is a simple math
        # expression. Evaluate it safely (no eval) over the two captured terms.
        match = self._ARITH_RE.match(text)
        if match:
            left, op, right = match.group(1), match.group(2), match.group(3)
            try:
                a, b = float(left), float(right)
            except ValueError:
                return self._done(False, None, 0.0, "Arithmetic terms are not valid numbers.",
                                  started)
            try:
                if op == "+":
                    value = a + b
                elif op == "-":
                    value = a - b
                elif op == "*":
                    value = a * b
                elif op == "/":
                    if b == 0:
                        return self._done(False, None, 0.0, "Division by zero.", started)
                    value = a / b
                else:  # pragma: no cover - regex constrains the operator
                    return self._done(False, None, 0.0, "Unsupported operator.", started)
            except (ZeroDivisionError, OverflowError):
                return self._done(False, None, 0.0, "The expression could not be evaluated.",
                                  started)
            if float(value).is_integer():
                answer = str(int(value))
            else:
                answer = f"{value:g}"
            return self._done(True, answer, 1.0, "Solved an arithmetic challenge.", started)
        # A plain alphanumeric/word token: return it normalized. This covers
        # recorded text challenges that are just a word or character sequence.
        if re.fullmatch(r"[A-Za-z0-9_\- ]{1,64}", text):
            return self._done(True, text.strip(), 0.6,
                              "Solved a text challenge by normalization.", started)
        return self._done(False, None, 0.0,
                          "The challenge is not a supported heuristic form.", started)

    @staticmethod
    def _done(success, text, confidence, note, started) -> SolveResult:
        return SolveResult(
            success=success, backend="heuristic", text=text, confidence=confidence,
            note=note, latency_ms=(time.time() - started) * 1000,
        )


# ---------------------------------------------------------------------------
# OCR backend: the pluggable image path
# ---------------------------------------------------------------------------
class OcrBackend(Backend):
    """Pluggable image-solving adapter.

    The image path is a configurable slot, not a fixed classifier. A deployment
    sets ``TF_CAPTCHA_OCR_PROVIDER`` to name a provider and registers a callable
    for it via :func:`register_ocr_provider`. With no provider configured the
    backend is honest: it returns ``unsolved`` for opaque images rather than a
    fabricated answer, so the solver never claims an image it did not read.
    """

    name = "ocr"
    description = "Pluggable image path; solves images via a configured OCR provider."
    image_only = True

    _providers: dict[str, Callable[[bytes], str | None]] = {}

    @classmethod
    def register_provider(cls, name: str, fn: Callable[[bytes], str | None]) -> None:
        """Register an OCR provider callable for ``name``.

        The callable takes raw image bytes and returns the solved text, or
        ``None`` when it could not read the image. This is the plug-in point: a
        real deployment registers tesseract, ddddocr or a hosted API here.
        """
        if not name or not callable(fn):
            raise ValueError("OCR provider needs a name and a callable")
        cls._providers[name] = fn

    @classmethod
    def configured_provider(cls) -> str | None:
        return os.environ.get("TF_CAPTCHA_OCR_PROVIDER") or None

    def solve(self, challenge: str | None = None, *, image: str | None = None,
              options: dict | None = None) -> SolveResult:
        started = time.time()
        provider = self.configured_provider()
        if not provider:
            return SolveResult(
                success=False, backend="ocr", confidence=0.0,
                note="No OCR provider configured (set TF_CAPTCHA_OCR_PROVIDER).",
                latency_ms=(time.time() - started) * 1000,
            )
        if provider not in self._providers:
            return SolveResult(
                success=False, backend="ocr", confidence=0.0,
                note=f"OCR provider '{provider}' is not registered.",
                latency_ms=(time.time() - started) * 1000,
            )
        raw = _decode_image(image)
        if raw is None:
            return SolveResult(
                success=False, backend="ocr", confidence=0.0,
                note="The image could not be decoded from base64.",
                latency_ms=(time.time() - started) * 1000,
            )
        try:
            text = self._providers[provider](raw)
        except Exception as exc:  # a provider failure is reported, not raised
            return SolveResult(
                success=False, backend="ocr", confidence=0.0,
                note="The OCR provider failed.", error=type(exc).__name__,
                latency_ms=(time.time() - started) * 1000,
            )
        if not text:
            return SolveResult(
                success=False, backend="ocr", confidence=0.0,
                note="The OCR provider could not read the image.",
                latency_ms=(time.time() - started) * 1000,
            )
        return SolveResult(
            success=True, backend="ocr", text=text.strip(), confidence=0.7,
            note=f"Solved an image challenge with the '{provider}' OCR provider.",
            latency_ms=(time.time() - started) * 1000,
        )


# ---------------------------------------------------------------------------
# Sitekey adapters: recaptcha / hcaptcha
# ---------------------------------------------------------------------------
class SitekeyBackend(Backend):
    """Base adapter for sitekey/score-based CAPTCHA services.

    These challenges are solved by talking to the provider's site/secret API,
    which requires credentials. Without them the adapter reports
    ``not_configured`` rather than failing or guessing. A deployment with real
    credentials registers a solver callable via :meth:`set_solver`.
    """

    image_only = False

    name = "sitekey"
    description = "Adapter for a sitekey/score-based CAPTCHA service."

    _solver: Callable[[dict], str | None] | None = None

    def set_solver(self, fn: Callable[[dict], str | None] | None) -> None:
        self._solver = fn

    def _configured(self) -> bool:
        return bool(os.environ.get(self._sitekey_env) and os.environ.get(self._secret_env))

    def solve(self, challenge: str | None = None, *, image: str | None = None,
              options: dict | None = None) -> SolveResult:
        started = time.time()
        options = options or {}
        sitekey = options.get("sitekey") or os.environ.get(self._sitekey_env)
        secret = options.get("secret") or os.environ.get(self._secret_env)
        if not (sitekey and secret):
            return SolveResult(
                success=False, backend=self.name, confidence=0.0,
                note=f"{self.name} is not configured (set its sitekey/secret).",
                latency_ms=(time.time() - started) * 1000,
            )
        if self._solver is None:
            return SolveResult(
                success=False, backend=self.name, confidence=0.0,
                note=f"{self.name} has credentials but no solver registered.",
                latency_ms=(time.time() - started) * 1000,
            )
        try:
            text = self._solver({"sitekey": sitekey, "secret": secret,
                                 "challenge": challenge, "image": image})
        except Exception as exc:
            return SolveResult(
                success=False, backend=self.name, confidence=0.0,
                note=f"The {self.name} solver failed.", error=type(exc).__name__,
                latency_ms=(time.time() - started) * 1000,
            )
        if not text:
            return SolveResult(
                success=False, backend=self.name, confidence=0.0,
                note=f"The {self.name} solver returned no answer.",
                latency_ms=(time.time() - started) * 1000,
            )
        return SolveResult(
            success=True, backend=self.name, text=str(text).strip(), confidence=0.8,
            note=f"Solved a {self.name} challenge.",
            latency_ms=(time.time() - started) * 1000,
        )


class RecaptchaBackend(SitekeyBackend):
    name = "recaptcha"
    description = "Adapter for Google reCAPTCHA (v2/v3); needs a sitekey and secret."
    _sitekey_env = "TF_CAPTCHA_RECAPTCHA_SITEKEY"
    _secret_env = "TF_CAPTCHA_RECAPTCHA_SECRET"


class HcaptchaBackend(SitekeyBackend):
    name = "hcaptcha"
    description = "Adapter for hCaptcha; needs a sitekey and secret."
    _sitekey_env = "TF_CAPTCHA_HCAPTCHA_SITEKEY"
    _secret_env = "TF_CAPTCHA_HCAPTCHA_SECRET"


# ---------------------------------------------------------------------------
# Facade
# ---------------------------------------------------------------------------
class CaptchaSolver:
    """The solver facade: pick a backend, validate input, dispatch, report.

    The facade is the single entry point the routes and the run engine call. It
    owns the backend registry, the configured default, and the input bounds, so
    a backend never has to defend itself against an unbounded payload.
    """

    def __init__(self, *, default_backend: str = DEFAULT_BACKEND,
                 max_text_chars: int = DEFAULT_MAX_TEXT_CHARS,
                 max_image_bytes: int = DEFAULT_MAX_IMAGE_BYTES):
        self.default_backend = default_backend
        self.max_text_chars = max(1, int(max_text_chars))
        self.max_image_bytes = max(1, int(max_image_bytes))
        self._backends: dict[str, Backend] = {}
        self.register(HeuristicBackend())
        self.register(OcrBackend())
        self.register(RecaptchaBackend())
        self.register(HcaptchaBackend())

    def register(self, backend: Backend) -> None:
        """Register or replace a backend by name."""
        if not backend.name or backend.name not in BACKEND_NAMES:
            raise ValueError(f"Unknown backend name: {backend.name!r}")
        self._backends[backend.name] = backend

    def backend(self, name: str | None = None) -> Backend:
        chosen = (name or self.default_backend or DEFAULT_BACKEND)
        if chosen not in self._backends:
            raise KeyError(f"Unknown CAPTCHA backend: {chosen!r}")
        return self._backends[chosen]

    @property
    def backends(self) -> dict[str, dict]:
        return {
            name: {"name": name, "description": backend.description,
                   "image_only": backend.image_only,
                   "configured": self._is_configured(backend)}
            for name, backend in self._backends.items()
        }

    @staticmethod
    def _is_configured(backend: Backend) -> bool:
        if isinstance(backend, OcrBackend):
            return backend.configured_provider() is not None
        if isinstance(backend, SitekeyBackend):
            return backend._configured()
        return True

    def solve(self, *, challenge: str | None = None, image: str | None = None,
              backend: str | None = None, options: dict | None = None) -> SolveResult:
        """Solve one challenge. Never raises for a bad challenge; returns a result."""
        started = time.time()
        try:
            chosen = self.backend(backend)
        except KeyError as exc:
            return SolveResult(success=False, backend=backend or "?", confidence=0.0,
                               note=str(exc), error="unknown_backend",
                               latency_ms=(time.time() - started) * 1000)
        # Validate the input shape against the chosen backend.
        if challenge is not None:
            if not isinstance(challenge, str):
                return SolveResult(success=False, backend=chosen.name, confidence=0.0,
                                   note="The challenge must be a string.",
                                   error="bad_challenge",
                                   latency_ms=(time.time() - started) * 1000)
            if len(challenge) > self.max_text_chars:
                return SolveResult(success=False, backend=chosen.name, confidence=0.0,
                                   note=f"The challenge exceeds {self.max_text_chars} characters.",
                                   error="challenge_too_long",
                                   latency_ms=(time.time() - started) * 1000)
        if image is not None:
            if not isinstance(image, str):
                return SolveResult(success=False, backend=chosen.name, confidence=0.0,
                                   note="The image must be base64-encoded string data.",
                                   error="bad_image",
                                   latency_ms=(time.time() - started) * 1000)
            raw = _decode_image(image)
            if raw is None:
                return SolveResult(success=False, backend=chosen.name, confidence=0.0,
                                   note="The image could not be decoded from base64.",
                                   error="bad_image",
                                   latency_ms=(time.time() - started) * 1000)
            if len(raw) > self.max_image_bytes:
                return SolveResult(success=False, backend=chosen.name, confidence=0.0,
                                   note=f"The image exceeds {self.max_image_bytes // 1024} KB.",
                                   error="image_too_large",
                                   latency_ms=(time.time() - started) * 1000)
        # A text-only backend cannot use an image; say so instead of guessing.
        if image and chosen.image_only is False and not challenge and chosen.name != "ocr":
            return SolveResult(success=False, backend=chosen.name, confidence=0.0,
                               note=f"The {chosen.name} backend solves text challenges; "
                                     "use the 'ocr' backend for images.",
                               latency_ms=(time.time() - started) * 1000)
        try:
            result = chosen.solve(challenge, image=image, options=options)
        except Exception as exc:  # a backend must not crash the request
            return SolveResult(success=False, backend=chosen.name, confidence=0.0,
                               note="The backend raised while solving.",
                               error=type(exc).__name__,
                               latency_ms=(time.time() - started) * 1000)
        if result.latency_ms == 0.0:
            result.latency_ms = (time.time() - started) * 1000
        return result

    def overview(self) -> dict:
        """The manifest the dashboard and overview endpoint render."""
        return {
            "feature": "CAPTCHA solver",
            "default_backend": self.default_backend,
            "backends": self.backends,
            "limits": {
                "max_text_chars": self.max_text_chars,
                "max_image_bytes": self.max_image_bytes,
                "max_image_kb": self.max_image_bytes // 1024,
            },
            "backend_names": list(BACKEND_NAMES),
        }

    def health(self) -> dict:
        """Per-backend availability, for the status surface."""
        return {
            "ok": True,
            "default_backend": self.default_backend,
            "backends": {
                name: {"available": True, **meta}
                for name, meta in self.backends.items()
            },
        }


def _decode_image(image: str | None) -> bytes | None:
    """Decode base64 image data, tolerating a data-URL prefix."""
    if not image:
        return None
    data = image.strip()
    if data.startswith("data:") and "," in data:
        data = data.split(",", 1)[1]
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None


# A module-level default solver for routes that do not want to construct one.
_default_solver: CaptchaSolver | None = None


def get_solver() -> CaptchaSolver:
    """Return the process-wide solver, constructed from the environment."""
    global _default_solver
    if _default_solver is None:
        _default_solver = CaptchaSolver(
            default_backend=os.environ.get("TF_CAPTCHA_BACKEND", DEFAULT_BACKEND),
            max_text_chars=int(os.environ.get("TF_CAPTCHA_MAX_TEXT_CHARS",
                                             str(DEFAULT_MAX_TEXT_CHARS))),
            max_image_bytes=int(os.environ.get("TF_CAPTCHA_MAX_IMAGE_BYTES",
                                              str(DEFAULT_MAX_IMAGE_BYTES))),
        )
    return _default_solver


def reset_solver() -> None:
    """Drop the cached solver (used by tests that change the environment)."""
    global _default_solver
    _default_solver = None
