"""HTTP surface for the CAPTCHA solver.

    GET  /api/captcha/overview    solver manifest: backends, default, limits
    GET  /api/captcha/backends    the registered backends and their status
    GET  /api/captcha/health      per-backend availability
    POST /api/captcha/analyze     solve one challenge

``analyze`` accepts either a text ``challenge`` (for the heuristic backend) or a
base64 ``image`` (for the OCR backend), plus an optional ``backend`` and
``options``. It returns the structured, redacted :class:`SolveResult`; it never
echoes the raw challenge back in an error and never logs it. Read-only apart
from solving, which is a pure function of the input.
"""

import json

from fastapi import APIRouter, HTTPException, Request

from app import captcha
from app.guardrails import CAPTCHA_MAX_IMAGE_BYTES, CAPTCHA_MAX_TEXT_CHARS

router = APIRouter()
MAX_BODY_BYTES = 64 * 1024


async def _body(request: Request) -> dict:
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise HTTPException(413, f"Request is larger than {MAX_BODY_BYTES // 1024} KB")
    if not raw.strip():
        return {}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "Request body must be JSON") from None
    if not isinstance(payload, dict):
        raise HTTPException(400, "Request body must be a JSON object")
    return payload


@router.get("/api/captcha/overview")
async def captcha_overview():
    """The solver manifest the dashboard renders."""
    solver = captcha.get_solver()
    return solver.overview()


@router.get("/api/captcha/backends")
async def captcha_backends():
    """The registered backends and whether each is configured."""
    solver = captcha.get_solver()
    return {"backends": solver.backends, "default": solver.default_backend}


@router.get("/api/captcha/health")
async def captcha_health():
    """Per-backend availability for the status surface."""
    return captcha.get_solver().health()


@router.post("/api/captcha/analyze")
async def captcha_analyze(request: Request):
    """Solve one CAPTCHA challenge and return the structured result."""
    payload = await _body(request)
    challenge = payload.get("challenge")
    image = payload.get("image")
    backend = payload.get("backend")
    options = payload.get("options")
    if options is not None and not isinstance(options, dict):
        raise HTTPException(400, "options must be a JSON object")
    if backend is not None and not isinstance(backend, str):
        raise HTTPException(400, "backend must be a string")
    if challenge is None and image is None:
        raise HTTPException(400, "Provide a 'challenge' (text) or an 'image' (base64).")
    solver = captcha.get_solver()
    # Enforce the configured input bounds at the edge, so a backend never sees
    # an unbounded payload even if the solver is called directly.
    if isinstance(challenge, str) and len(challenge) > CAPTCHA_MAX_TEXT_CHARS:
        raise HTTPException(413, f"Challenge exceeds {CAPTCHA_MAX_TEXT_CHARS} characters.")
    if isinstance(image, str) and len(image) * 3 // 4 > CAPTCHA_MAX_IMAGE_BYTES:
        raise HTTPException(413, f"Image exceeds {CAPTCHA_MAX_IMAGE_BYTES // 1024} KB.")
    result = solver.solve(challenge=challenge, image=image, backend=backend,
                          options=options)
    return {"ok": result.success, "result": result.as_dict()}
