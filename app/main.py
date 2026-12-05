import asyncio, os, tempfile, zipfile, base64, re, time
from datetime import datetime, timezone
from urllib.parse import urlparse

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from starlette.background import BackgroundTask
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError

from app import (desktop_recording, guardrails, logs_local, run_pool,
                   run_queue, secrets_store)
from app.config import ARTIFACTS
from app.errors import redact
from app.db import (
    SCHEMA_STATUS, SessionLocal, engine, init_db, repair_schema,
    Batch, Project, Recording, RecordingStep, Run,
)
from app.library_store import LibraryError, NotFound, PublishError
from app import library_store
from app.step_runtime import ACTIONS, BASIC, normalize_step
from app.rate_limiter import rate_limit, set_config, get_config

# Browser-dependent features are optional at boot so the dashboard and its API
# remain usable if the browser runtime is unavailable.
RECORDER_ERROR = None
EXECUTOR_ERROR = None
try:
    from app.recorder import RecorderSession, get_session, open_session
except Exception as exc:
    RecorderSession = None
    get_session = lambda _rid: None
    open_session = None
    RECORDER_ERROR = redact(exc)
    print(f"RECORDER UNAVAILABLE: {RECORDER_ERROR}")

try:
    from app.executor import execute_run as execute_run_task, live_frame
except Exception as exc:
    execute_run_task = None
    live_frame = lambda _run_id: None
    EXECUTOR_ERROR = redact(exc)
    print(f"RUN EXECUTOR UNAVAILABLE: {EXECUTOR_ERROR}")

# Batch execution is optional for the same reason: it drives the same browser
# stack, and the dashboard must stay usable when that stack is missing.
BATCH_ERROR = None
try:
    from app import batch_runner
    from app.batch_runner import execute_batch as execute_batch_task
except Exception as exc:
    batch_runner = None
    execute_batch_task = None
    BATCH_ERROR = redact(exc)
    print(f"BATCH EXECUTOR UNAVAILABLE: {BATCH_ERROR}")

# Interactive API docs are development tooling: they enumerate every route and
# load Swagger UI's CSS/JS from a third-party CDN. Off unless TF_ENABLE_API_DOCS
# says otherwise, and behind the access gate when they are on.
from app.access_control import AccessGate, api_docs_enabled, router as access_router
_docs = api_docs_enabled()
app = FastAPI(title="TestForge Testing Tool",
              docs_url="/docs" if _docs else None,
              redoc_url="/redoc" if _docs else None,
              openapi_url="/openapi.json" if _docs else None)
app.add_middleware(AccessGate)
# Added last so it is the outermost layer: the 401/403 responses the gate writes
# themselves carry the security headers, as do static pages, artefacts and errors.
from app.security_headers import SecurityHeaders
app.add_middleware(SecurityHeaders)
app.include_router(access_router)
init_db()
try:
    # Both branches of the old fast path called materialize_all(), so the branch
    # was decoration and boot walked the whole library tree twice over. The
    # catalog alone is enough to serve the dashboard; the database is filled in
    # on the first request that actually needs it.
    if library_store.list_projects_fast() is None:
        library_store.materialize_all()
    # Network publication runs in the retry worker, never on the startup path.
except Exception as exc:
    print(f"LIBRARY LOAD FAILED: {redact(exc)}")
RUN_STREAMS = {}
# run_id -> current live-window setting. The Runs tab can change this while a
# single run is queued or executing. Bounded so a long-lived worker does not
# accumulate one entry per run forever.
RUN_WINDOWS = {}
RUN_WINDOWS_MAX = 200

# Interactive web and desktop recording sessions are mutually exclusive. The
# pending set closes the small gap between the browser's create and session APIs.
_INTERACTIVE_RECORDING_LOCK = asyncio.Lock()
_PENDING_BROWSER_RECORDINGS: dict[str, float] = {}


def _pending_browser_recording_ids() -> set[str]:
    # A client can disconnect after creating a browser recording but before it
    # opens its session. Expire that reservation so it cannot block recording
    # modes forever; live sessions are tracked separately by the recorder.
    now = time.monotonic()
    for recording_id, created in list(_PENDING_BROWSER_RECORDINGS.items()):
        if now - created > 10:
            _PENDING_BROWSER_RECORDINGS.pop(recording_id, None)
    return set(_PENDING_BROWSER_RECORDINGS)


def _active_browser_recording_ids() -> set[str]:
    try:
        from app.recorder import SESSIONS as browser_sessions
        return {str(rid) for rid, session in browser_sessions.items()
                if getattr(session, "status", "live") in {"starting", "live"}}
    except Exception:
        return set()


def _remember_run_window(run_id: str, display_window: bool) -> None:
    RUN_WINDOWS[run_id] = display_window
    if len(RUN_WINDOWS) > RUN_WINDOWS_MAX:
        for stale in list(RUN_WINDOWS)[:-RUN_WINDOWS_MAX]:
            RUN_WINDOWS.pop(stale, None)
_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]+$")


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Report unexpected failures as JSON so the dashboard can explain them.

    Without this, Starlette answers with a plain-text "Internal Server Error"
    and the UI can only show the bare status code. Credentials are stripped
    before the message leaves the server.
    """
    if request.scope.get("type") == "websocket":
        raise exc
    return JSONResponse(
        status_code=500,
        content={"detail": f"{type(exc).__name__}: {redact(exc)}"},
    )


def _server_port(request: Request | None = None) -> str:
    if request is not None:
        host = request.headers.get("host", "")
        hostname = host.split(":")[0]
        if hostname in {"127.0.0.1", "localhost"} and ":" in host:
            return host.rsplit(":", 1)[-1]
    return str(os.environ.get("PORT", "8000"))


def browser_url(url: str, request: Request | None = None) -> str:
    """Turn a dashboard URL into one the server-side browser can open.

    The preview host (https://…e2b.app) is not reachable from the browser we
    launch, so links to this same app are rewritten to loopback. A different
    local port is a different application and must be left alone — rewriting
    every localhost URL onto PORT broke recordings of apps on :3000.
    """
    raw = (url or "").strip()
    if not raw:
        raw = "/demo.html"
    if raw.startswith("/") and not raw.startswith("//"):
        return f"http://127.0.0.1:{_server_port(request)}{raw}"
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw):
        raw = "https://" + raw
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise HTTPException(status_code=422, detail="Start URL must be http or https")

    host = (parsed.hostname or "").lower()
    request_host = ""
    if request is not None:
        request_host = request.headers.get("host", "").split(":")[0].lower()
    app_port = int(_server_port(request))
    same_app = False
    if request_host and host == request_host and host not in {"localhost", "127.0.0.1", "0.0.0.0"}:
        same_app = True
    elif host in {"localhost", "127.0.0.1", "0.0.0.0"}:
        if parsed.port is None:
            same_app = (parsed.scheme == "http" and app_port == 80) or (
                parsed.scheme == "https" and app_port == 443
            )
        else:
            same_app = parsed.port == app_port
    if same_app:
        path = parsed.path or "/"
        query = f"?{parsed.query}" if parsed.query else ""
        return f"http://127.0.0.1:{app_port}{path}{query}"
    return raw


def _project_dict(project: Project) -> dict:
    return {
        "id": project.id,
        "name": project.name,
        "base_url": project.base_url or "",
        "industry_type": project.industry_type,
        "created_at": project.created_at,
    }


def _iso_utc(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value
    stamp = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _step_dict(step: RecordingStep) -> dict:
    return {
        "id": step.id,
        "order": step.order,
        "action": step.action,
        "value": step.value,
        "label": step.label,
        "selector": step.selector,
        "repeat": getattr(step, "repeat_count", 1) or 1,
        "screenshot": os.path.basename(step.screenshot_path) if step.screenshot_path else None,
        "started_at": _iso_utc(step.started_at),
        "finished_at": _iso_utc(step.finished_at),
        "duration_ms": step.duration_ms,
    }


def _recording_dict(recording: Recording, with_steps: bool = False) -> dict:
    steps = list(recording.steps or [])
    payload = {
        "id": recording.id,
        "project_id": recording.project_id,
        "parent_id": recording.parent_id,
        "tags": recording.tags or "",
        "name": recording.name,
        "purpose": recording.purpose or "",
        "start_url": recording.start_url,
        "status": recording.status,
        "created_at": recording.created_at,
        "step_count": len(steps),
    }
    if with_steps:
        payload["steps"] = [_step_dict(step) for step in steps]
    return payload


def _audit_summary(run_id: str) -> dict:
    """Presence + re-verification of the run's audit trail, for full payloads."""
    try:
        from app.audit_trail import verify_run
        return verify_run(run_id)
    except Exception:
        return {"present": False, "verified": None, "rows": 0,
                "detail": "audit trail is unavailable", "head": None, "complete": False}


def _run_dict(run: Run, with_log: bool = True) -> dict:
    """Serialise run state and the small recording summary used by audit tabs."""
    all_log = list(run.execution_log or [])
    log = all_log if with_log else []
    recording = run.recording
    plan = recording.execution_plan if recording and isinstance(recording.execution_plan, dict) else {}
    profiles = plan.get("matrix") or []
    desktop_profile = next((item for item in profiles
                            if isinstance(item, dict) and item.get("runner") == "windows_desktop"), None)
    last_step = next((item for item in reversed(all_log)
                      if item.get("stage") == "steps" and item.get("finished_at")), None)
    if last_step is None:
        last_step = next((item for item in reversed(all_log) if item.get("finished_at")), None)
    started = run.started_at
    finished = run.finished_at
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    elapsed = None
    if started is not None:
        end = finished or now
        start_naive = started.replace(tzinfo=None) if started.tzinfo else started
        end_naive = end.replace(tzinfo=None) if end.tzinfo else end
        elapsed = max(0.0, round((end_naive - start_naive).total_seconds(), 3))
    payload = {
        "id": run.id,
        "recording_id": run.recording_id,
        "recording_name": recording.name if recording else "",
        "recording_purpose": (recording.purpose or "") if recording else "",
        "execution_target": "windows_desktop" if desktop_profile else "browser",
        "windows_version": desktop_profile.get("windows_version") if desktop_profile else None,
        "desktop_app": desktop_profile.get("desktop_app") if desktop_profile else None,
        "status": run.status,
        "progress_pct": run.progress_pct or 0,
        "step_count": len(all_log),
        "video_path": run.video_path,
        "trace_path": getattr(run, "trace_path", None),
        "audit": _audit_summary(run.id) if with_log else None,
        "rog_monitor_log": run.rog_monitor_log,
        "rog_devops_log": run.rog_devops_log,
        "rog_qa_log": run.rog_qa_log,
        "created_at": _iso_utc(run.created_at),
        "started_at": _iso_utc(started),
        "finished_at": _iso_utc(finished),
        "last_step_finished_at": _iso_utc(last_step.get("finished_at")) if last_step else None,
        "elapsed_seconds": elapsed,
        "execution_speed": run.execution_speed,
        "batch_id": run.batch_id,
        # Set when queue hygiene cancelled a run: without it the row reads
        # "cancelled" and gives the operator no way to know why.
        "cancel_reason": run.cancel_reason,
        "display_window": RUN_WINDOWS.get(run.id, True),
    }
    if with_log:
        payload["execution_log"] = log
        payload["log"] = log
    return payload


async def broadcast_run(run_id, payload):
    # Bounded: an unbounded buffer per run is a slow leak that only shows up as
    # an OOM restart days later. Under back-pressure, replace/drop a stale frame
    # before a step/status event so the live screen never crowds out its log.
    guardrails.run_buffers.append(run_id, payload)
    for queue in list(RUN_STREAMS.get(run_id, [])):
        if not queue.full():
            queue.put_nowait(payload)
            continue
        buffered = []
        removed_frame = False
        while not queue.empty():
            event = queue.get_nowait()
            if not removed_frame and event.get("type") == "frame":
                removed_frame = True
                continue
            buffered.append(event)
        for event in buffered:
            queue.put_nowait(event)
        if not removed_frame:
            # A full queue of important events wins over a new preview frame.
            if payload.get("type") == "frame":
                continue
            queue.get_nowait()
        queue.put_nowait(payload)


@app.on_event("startup")
async def boot_hygiene():
    """Two things must happen before the dashboard starts polling.

    * A restart leaves every `queued` and `running` row behind with no worker to
      finish it. Those runs are cancelled here so the queue shows what will really
      happen instead of a pending count that never moves.
    * The publish retry loop and the queue sweeper start once per process.
    """
    if library_store.publish_enabled():
        schedule_publish_retry()
    try:
        reaped = await asyncio.to_thread(run_queue.reap_orphans)
        if reaped.get("cancelled"):
            print(f"QUEUE HYGIENE: cancelled {reaped['cancelled']} orphaned run(s) at boot")
    except Exception as exc:
        print(f"QUEUE HYGIENE FAILED: {redact(exc)}")
    run_queue.start_sweeper()


@app.get("/api/health")
@rate_limit
def health():
    """Readiness check used to verify a deployment and its database connection."""
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Database is unavailable") from exc
    return {
        "status": "ok",
        "database": "ok",
        "recorder": RecorderSession is not None,
        "executor": execute_run_task is not None,
        "batch_executor": execute_batch_task is not None,
        "revision": os.environ.get("RENDER_GIT_COMMIT", "local"),
        "library": "repository",
        "optimized": True,
        "library_publish_enabled": library_store.publish_enabled(),
        "library_publish_mode": library_store.publish_mode(),
        # Whether an encrypted variable can be saved at all. Reported here so the
        # Variables tab can say so before the operator types a password into a
        # field that is going to reject it. Carries no key material.
        "encryption": secrets_store.status(),
        # Cheap, allocation-free, and it is what Render's health check hits.
        "guardrails": guardrails.report(),
    }


# One process-wide external-DNS probe result, refreshed at most this often.
# Recording a public learning site on a deployment whose network cannot resolve
# external names used to end in a raw Playwright error after a full browser
# launch; this lets the dashboard warn before a visitor records anything.
NET_PROBE_HOST = os.environ.get("TF_NET_PROBE_HOST", "example.com")
NET_PROBE_TTL_S = float(os.environ.get("TF_NET_PROBE_TTL_S", "300"))
NET_PROBE_TIMEOUT_S = float(os.environ.get("TF_NET_PROBE_TIMEOUT_S", "4"))
_NET_STATUS = {"ok": None, "checked_at": 0.0, "detail": ""}


@app.get("/api/net/status")
@rate_limit
async def net_status():
    """Whether this deployment resolves external names right now (cached).

    The probe host is a fixed, neutral name (TF_NET_PROBE_HOST) - this is a
    capability check, not a resolver for arbitrary hostnames. A timeout counts
    as inconclusive (``external_dns: null``), not as a failure.
    """
    if _NET_STATUS["ok"] is None or time.time() - _NET_STATUS["checked_at"] > NET_PROBE_TTL_S:
        try:
            await asyncio.wait_for(
                asyncio.get_running_loop().getaddrinfo(NET_PROBE_HOST, 443), timeout=NET_PROBE_TIMEOUT_S)
            _NET_STATUS.update(ok=True, checked_at=time.time(), detail="")
        except asyncio.TimeoutError:
            _NET_STATUS.update(ok=None, checked_at=time.time(), detail="DNS probe timed out")
        except OSError as exc:
            _NET_STATUS.update(ok=False, checked_at=time.time(),
                               detail=str(exc).splitlines()[0][:200])
    return {
        "external_dns": _NET_STATUS["ok"],
        "host": NET_PROBE_HOST,
        "checked_at": _NET_STATUS["checked_at"],
        "detail": _NET_STATUS["detail"],
    }


@app.get("/api/projects")
@rate_limit
def get_projects(fast: bool = True):
    """Super fast project listing using catalog cache."""
    start = time.time()
    try:
        if fast:
            # Try super fast path first
            fast_list = library_store.list_projects_fast()
            if fast_list is not None:
                elapsed = time.time() - start
                # Add timing header for debugging
                return JSONResponse(
                    content=fast_list,
                    headers={"X-Load-Time": f"{elapsed:.3f}s", "X-Source": "catalog-fast"}
                )
        # Fallback to cached list_projects (still fast due to internal cache)
        result = library_store.list_projects()
        elapsed = time.time() - start
        return JSONResponse(
            content=result,
            headers={"X-Load-Time": f"{elapsed:.3f}s", "X-Source": "cached-scan"}
        )
    except Exception as e:
        # Last resort: materialize and try again
        try:
            library_store.materialize_all()
            return library_store.list_projects()
        except Exception:
            raise HTTPException(status_code=500, detail=f"Failed to load projects: {redact(e)}")


@app.post("/api/projects", status_code=201)
def create_project(body: dict):
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(status_code=422, detail="Project name is required")
    name = name.strip()

    base_url = body.get("base_url", "")
    if not isinstance(base_url, str):
        raise HTTPException(status_code=422, detail="Application URL must be text")
    base_url = base_url.strip()
    if len(name) > 200 or len(base_url) > 500:
        raise HTTPException(status_code=422, detail="Project name or application URL is too long")

    # Entity/company the project belongs to. The dashboard sends entity_id from
    # the entity it just created; an API client may instead send entity_name to
    # create-and-assign in one call. Neither is an error: the project lands in
    # the Unassigned bucket and the dashboard offers to move it.
    entity_id = body.get("entity_id")
    entity_name = body.get("entity_name")
    if entity_id is not None and not isinstance(entity_id, str):
        raise HTTPException(status_code=422, detail="entity_id must be an entity id")
    if entity_name is not None and not isinstance(entity_name, str):
        raise HTTPException(status_code=422, detail="entity_name must be text")
    if isinstance(entity_name, str) and len(entity_name.strip()) > library_store.MAX_ENTITY_NAME:
        raise HTTPException(status_code=422, detail="Entity/company name is too long")

    def create() -> dict:
        return library_store.create_project(name, base_url, entity_id=entity_id, entity_name=entity_name)

    try:
        return create()
    except NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PublishError as exc:
        raise HTTPException(
            status_code=503,
            detail=f"Could not save the project to GitHub branch: {redact(exc)}",
        ) from exc
    except SQLAlchemyError as exc:
        try:
            if repair_schema():
                return create()
        except (SQLAlchemyError, PublishError) as retry_exc:
            if isinstance(retry_exc, PublishError):
                raise HTTPException(
                    status_code=503,
                    detail=f"Could not save the project to GitHub branch: {redact(retry_exc)}",
                ) from retry_exc
        raise HTTPException(
            status_code=503,
            detail=f"Database rejected the project: {redact(exc)}",
        ) from exc


def _memory_report() -> dict:
    """Resident memory of this process, so a slow leak is visible before the OOM."""
    report = {"rss_bytes": None, "rss_mb": None, "limit_bytes": None}
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    report["rss_bytes"] = int(line.split()[1]) * 1024
                    break
    except OSError:
        pass
    if report["rss_bytes"]:
        report["rss_mb"] = round(report["rss_bytes"] / (1024 * 1024), 1)
    try:
        with open("/sys/fs/cgroup/memory.max", "r", encoding="utf-8") as handle:
            raw = handle.read().strip()
            if raw.isdigit():
                report["limit_bytes"] = int(raw)
    except OSError:
        pass
    return report


def _probe_project_write():
    """Try writing a throwaway project inside a transaction that is rolled back."""
    db = SessionLocal()
    try:
        db.add(Project(name="__diagnostics_probe__", base_url=""))
        db.flush()
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": redact(exc)}
    finally:
        db.rollback()
        db.close()


@app.get("/api/diagnostics")
@rate_limit
def diagnostics():
    """Read-only deployment report: schema state, live columns, and a write probe."""
    report = {
        "status": "ok",
        "revision": os.environ.get("RENDER_GIT_COMMIT", "local"),
        "schema": dict(SCHEMA_STATUS),
        "tables": {},
        "recorder": "ok" if RecorderSession is not None else f"unavailable: {RECORDER_ERROR}",
        "executor": "ok" if execute_run_task is not None else f"unavailable: {EXECUTOR_ERROR}",
        "batch_executor": "ok" if execute_batch_task is not None else f"unavailable: {BATCH_ERROR}",
        "optimizations": {
            "fast_projects": True,
            "individual_steps": True,
            "library_publish_enabled": library_store.publish_enabled(),
            "library_publish_mode": library_store.publish_mode(),
            "adaptive_preview": True,
            "adaptive_batch_execution": execute_batch_task is not None,
            "queue_hygiene": True,
            "smooth_save": True,
        },
        "guardrails": guardrails.report(),
        "memory": _memory_report(),
    }
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            inspector = inspect(connection)
            report["database"] = "ok"
            report["dialect"] = connection.dialect.name
            for table_name in inspector.get_table_names():
                report["tables"][table_name] = [
                    {
                        "name": column["name"],
                        "type": str(column["type"]),
                        "nullable": bool(column.get("nullable", True)),
                    }
                    for column in inspector.get_columns(table_name)
                ]
    except Exception as exc:
        report["database"] = f"unavailable: {redact(exc)}"
        report["status"] = "degraded"
    report["write_probe"] = _probe_project_write()
    library_status = library_store.status()
    report["library"] = {
        "source": "repository",
        "publish_enabled": library_status.get("publish_enabled"),
        "publish_mode": library_status.get("publish_mode"),
        "publish_disabled_reason": library_status.get("publish_disabled_reason"),
        "api_publish": library_status.get("api_publish"),
        "last_api_push": library_status.get("last_api_push"),
        "path": "library",
        "push_branch": library_status.get("branch"),
        "git_state": library_status.get("git_state"),
    }
    report["queue"] = run_queue.snapshot(limit=5)
    report["logs"] = {
        "local_dir": str(logs_local.logs_dir()),
        "local_available": logs_local.available(),
        "repo_ref": library_store.repo_ref(),
    }
    if not report["write_probe"]["ok"]:
        report["status"] = "degraded"
    if RecorderSession is None or execute_run_task is None or execute_batch_task is None:
        report["status"] = "degraded"
    return report


@app.get("/api/scaling")
def scaling():
    """Read-only scaling report: pooler, replicas, cache, shards, IDs.

    Every section fails open to an explanatory string so one broken subsystem
    never hides the state of the others. Carries no credentials.
    """
    report: dict = {"status": "ok"}
    try:
        from app.db import pool_report
        report["pool"] = pool_report()
    except Exception as exc:
        report["pool"] = f"unavailable: {redact(exc)}"
    report["execution_pool"] = run_pool.execution_pool.report()
    report["browser_budget"] = guardrails.browser_budget.report()
    try:
        from app.db_replicas import status as replica_status
        report["replicas"] = replica_status()
    except Exception as exc:
        report["replicas"] = f"unavailable: {redact(exc)}"
    try:
        from app.cache import status as cache_status
        report["cache"] = cache_status()
    except Exception as exc:
        report["cache"] = f"unavailable: {redact(exc)}"
    try:
        from app.image_shards import status as shard_status
        report["images"] = shard_status()
    except Exception as exc:
        report["images"] = f"unavailable: {redact(exc)}"
    try:
        from app.ids import status as id_status
        report["ids"] = id_status()
    except Exception as exc:
        report["ids"] = f"unavailable: {redact(exc)}"
    return report


def _library_http(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFound):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, PublishError):
        if getattr(exc, "permanent", False):
            # A refusal is a 403, not a 503: nothing is temporarily unavailable,
            # the token simply may not write. Say that, and say how to fix it.
            hint = getattr(exc, "hint", None) or ""
            return HTTPException(
                status_code=403,
                detail=" ".join(part for part in (
                    "GitHub refused this push; retrying cannot clear it.",
                    redact(exc), hint) if part).strip(),
            )
        return HTTPException(status_code=503, detail=f"Could not save the library to GitHub branch: {redact(exc)}")
    if isinstance(exc, LibraryError):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


# --- Entities / companies -------------------------------------------------
# A project belongs to exactly one entity. The dashboard creates entities here
# first and then ties every project to one, so the library always answers
# "whose application is this?" -- including for projects written before
# entities existed, which report the Unassigned bucket until they are moved.

@app.get("/api/entities")
@rate_limit
def get_entities():
    try:
        return library_store.list_entities()
    except LibraryError as exc:
        raise _library_http(exc) from exc


@app.post("/api/entities", status_code=201)
def create_entity(body: dict):
    name = body.get("name")
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(status_code=422, detail="Entity/company name is required")
    values = {key: body.get(key) for key in ("legal_name", "code", "industry", "notes")}
    for key, value in values.items():
        if value is not None and not isinstance(value, str):
            raise HTTPException(status_code=422, detail=f"{key} must be text")
    try:
        return library_store.create_entity(name, **{k: (v or "") for k, v in values.items()})
    except LibraryError as exc:
        raise _library_http(exc) from exc


@app.get("/api/entities/{entity_id}")
def get_entity(entity_id: str):
    try:
        entity = library_store.get_entity(entity_id)
    except LibraryError as exc:
        raise _library_http(exc) from exc
    if entity is None:
        raise HTTPException(status_code=404, detail="Entity not found")
    entity["projects"] = [item for item in library_store.list_projects()
                          if item.get("entity_id") == entity["id"]]
    return entity


@app.patch("/api/entities/{entity_id}")
def update_entity(entity_id: str, body: dict):
    fields = {key: body.get(key) for key in ("name", "legal_name", "code", "industry", "notes")
              if key in body}
    for key, value in fields.items():
        if value is not None and not isinstance(value, str):
            raise HTTPException(status_code=422, detail=f"{key} must be text")
    if not fields:
        raise HTTPException(status_code=422, detail="Nothing to update")
    try:
        return library_store.update_entity(entity_id, **fields)
    except LibraryError as exc:
        raise _library_http(exc) from exc


@app.delete("/api/entities/{entity_id}")
def delete_entity(entity_id: str, body: dict | None = None):
    """Delete an entity; its projects must be reassigned first (never orphaned)."""
    reassign_to = (body or {}).get("reassign_to")
    if reassign_to is not None and not isinstance(reassign_to, str):
        raise HTTPException(status_code=422, detail="reassign_to must be an entity id")
    try:
        return library_store.delete_entity(entity_id, reassign_to=reassign_to)
    except LibraryError as exc:
        raise _library_http(exc) from exc


@app.patch("/api/projects/{project_id}")
def update_project(project_id: str, body: dict):
    """Assign (or move) the entity a project belongs to."""
    if "entity_id" not in body:
        raise HTTPException(status_code=422, detail="Send entity_id to assign the project")
    entity_id = body.get("entity_id")
    if entity_id is not None and not isinstance(entity_id, str):
        raise HTTPException(status_code=422, detail="entity_id must be an entity id or null")
    try:
        return library_store.assign_project_entity(project_id, entity_id)
    except LibraryError as exc:
        raise _library_http(exc) from exc


@app.get("/api/variables")
@rate_limit
def get_vars(project_id: str):
    try:
        # Fast path: don't materialize all, just list variables (has internal cache)
        return library_store.list_variables(project_id)
    except LibraryError as exc:
        raise _library_http(exc) from exc


@app.get("/api/projects/{project_id}/variables")
@rate_limit
def get_project_vars(project_id: str):
    """Variables for a project - used in projects and recording tabs."""
    try:
        vars_list = library_store.list_variables(project_id)
        project = library_store.get_project(project_id)
        return {
            "project": project,
            "variables": vars_list,
            "count": len(vars_list),
        }
    except LibraryError as exc:
        raise _library_http(exc) from exc


@app.get("/api/encryption")
def encryption_status():
    """Where the keyring comes from and whether it works. Never key material."""
    return secrets_store.status()


@app.post("/api/encryption/rotate")
def encryption_rotate():
    """Mint a new application key and re-seal every stored value with it."""
    try:
        return secrets_store.rotate()
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except LibraryError as exc:
        raise _library_http(exc) from exc


@app.post("/api/variables", status_code=201)
def create_var(body: dict):
    if "is_secret" in body and not isinstance(body["is_secret"], bool):
        raise HTTPException(422, "is_secret must be a boolean")
    if not isinstance(body.get("name", ""), str):
        raise HTTPException(422, "Variable name must be text")
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=422, detail="Variable name is required")
    project_id = body.get("project_id")
    if not project_id:
        raise HTTPException(status_code=422, detail="Project is required")
    try:
        return library_store.create_variable(project_id, name, "" if body.get("value") is None else str(body.get("value")), is_secret=body.get("is_secret") is True, category=body.get("category", "General"))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except LibraryError as exc:
        raise _library_http(exc) from exc


@app.patch("/api/variables/{vid}")
def patch_var(vid: str, body: dict):
    if "is_secret" in body and not isinstance(body["is_secret"], bool):
        raise HTTPException(422, "is_secret must be a boolean")
    try:
        value = None
        if "value" in body:
            value = "" if body.get("value") is None else str(body.get("value"))
        name = body["name"].strip() if isinstance(body.get("name"), str) and body["name"].strip() else None
        return library_store.update_variable(vid, name=name, value=value, is_secret=body.get("is_secret"), category=body.get("category"))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except LibraryError as exc:
        raise _library_http(exc) from exc


@app.delete("/api/variables/{vid}")
def delete_var(vid: str):
    try:
        library_store.delete_variable(vid)
    except LibraryError as exc:
        raise _library_http(exc) from exc
    return {"ok": True}


# Background library publishes started by the fast create path. Held here so the
# tasks are not garbage-collected while they run.
_background_publishes: set = set()


def spawn_background_publish():
    """Push the library without the caller waiting for GitHub.

    Used by the recorder's START path: writing the recording files is quick, but
    the push to GitHub can take seconds, and nobody should wait for it to press
    START. A failed push is retried exactly like any other unsynced save.
    """
    async def publish():
        try:
            published = await asyncio.to_thread(library_store.publish_pending)
            if not published and library_store.publish_enabled():
                schedule_publish_retry()
        except Exception as exc:  # never let a background push crash the server
            from app.config import logger
            logger.warning("BACKGROUND PUBLISH FAILED: %s", redact(exc))

    task = asyncio.create_task(publish())
    _background_publishes.add(task)
    task.add_done_callback(_background_publishes.discard)
    return task


@app.post("/api/recordings", status_code=201)
async def create_rec(body: dict, request: Request):
    project_id = body.get("project_id")
    name = body.get("name")
    purpose = body.get("purpose", "")
    if not isinstance(purpose, str) or len(purpose.strip()) > 1000:
        raise HTTPException(status_code=422, detail="Recording purpose must be text up to 1000 characters")
    if not project_id or not isinstance(name, str) or not name.strip():
        raise HTTPException(status_code=422, detail="Project and recording name are required")
    try:
        start_url = browser_url(body.get("start_url") or "", request)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if len(name.strip()) > 255 or len(start_url) > 1000:
        # `recordings.name` and `recordings.start_url` are bounded; a value the
        # column cannot hold is a clear 422 here instead of a failed insert.
        raise HTTPException(status_code=422, detail="Recording name or start URL is too long")
    if "interactive_session" in body and not isinstance(body["interactive_session"], bool):
        raise HTTPException(status_code=422, detail="interactive_session must be true or false")
    interactive = body.get("interactive_session") is True
    async with _INTERACTIVE_RECORDING_LOCK:
        if interactive and desktop_recording.get_session() is not None:
            raise HTTPException(status_code=409, detail="Windows desktop recording is active. Stop it before starting a browser recording.")
        if interactive and (_active_browser_recording_ids() or _pending_browser_recording_ids()):
            raise HTTPException(status_code=409, detail="Another browser recording is already active or starting.")
        try:
            # Files only, on a worker thread: START returns as soon as the recording
            # exists. The GitHub push follows in the background (see below).
            created = await asyncio.to_thread(
                library_store.create_recording,
                project_id,
                name.strip(),
                start_url,
                parent_id=body.get("parent_id") or None,
                purpose=purpose.strip(),
                publish=False,
            )
        except LibraryError as exc:
            raise _library_http(exc) from exc
        if interactive:
            _PENDING_BROWSER_RECORDINGS[created["id"]] = time.monotonic()
    spawn_background_publish()
    return created


@app.get("/api/projects/{project_id}/recordings")
@rate_limit
def list_recordings(project_id: str, fast: bool = True):
    try:
        # Super fast path using catalog cache
        if fast:
            # Check if we can serve from fast cache
            catalog = library_store._read_catalog_fast()
            if catalog:
                for proj in catalog.get("projects") or []:
                    if proj.get("id") == project_id:
                        # Return fast version. The row shape is shared with
                        # library_store so this endpoint and the slow path can
                        # never disagree about tags, parent or start_url.
                        rows = [library_store.catalog_recording_row(project_id, rec)
                                for rec in proj.get("recordings") or []]
                        rows.sort(key=lambda x: x.get("created_at") or "", reverse=True)
                        return JSONResponse(
                            content=rows,
                            headers={"X-Source": "catalog-fast", "X-Count": str(len(rows))}
                        )
        return library_store.list_recordings(project_id)
    except LibraryError as exc:
        raise _library_http(exc) from exc


@app.get("/api/library/recordings")
def list_all_recordings_fast():
    """Super fast all recordings from catalog for library tab - requirement 7"""
    try:
        start = time.time()
        result = library_store.list_all_recordings_fast()
        elapsed = time.time() - start
        return JSONResponse(
            content=result,
            headers={"X-Load-Time": f"{elapsed:.3f}s", "X-Source": "catalog-fast-all", "X-Count": str(len(result))}
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to load recordings: {redact(e)}")


@app.get("/api/recordings/{rid}")
def get_recording(rid: str):
    # Live inputs are committed to the DB immediately; their debounced file
    # snapshot may intentionally lag. Never show a truncated recording during
    # capture just to force an expensive export on every input.
    if get_session(rid) is not None or desktop_recording.get_session(rid) is not None:
        with SessionLocal() as db:
            row = db.get(Recording, rid)
            if row is not None:
                return {**_recording_dict(row, with_steps=True), "source": "live", "exports_pending": True}
    try:
        # Fast check without full materialize
        recording = library_store.get_recording(rid)
        if recording is None:
            # Try materialize then retry
            library_store.materialize_recording(rid)
            recording = library_store.get_recording(rid)
    except LibraryError as exc:
        raise _library_http(exc) from exc
    if recording is None:
        raise HTTPException(status_code=404, detail="Recording not found")
    return recording


@app.post("/api/recordings/{rid}/session")
async def start_recording_session(rid: str, request: Request):
    with SessionLocal() as db:
        row = db.get(Recording, rid)
        if row and row.execution_plan:
            raise HTTPException(422, 'Execution plans are immutable snapshots; record a separate flow and re-import the plan')
        present = row is not None
    if open_session is None:
        raise HTTPException(status_code=503, detail=f"Recorder is unavailable: {RECORDER_ERROR}")
    # Fast path for recording existence: skip disk scan when already in DB
    if not present:
        rec = library_store.get_recording(rid)
        if rec is None:
            if not library_store.materialize_recording(rid):
                raise HTTPException(status_code=404, detail="Recording not found")
        else:
            library_store.materialize_recording(rid)
    with SessionLocal() as db:
        recording = db.get(Recording, rid)
        if recording is None:
            raise HTTPException(status_code=404, detail="Recording not found")
        start_url = browser_url(recording.start_url or "", request)
        if start_url != recording.start_url:
            recording.start_url = start_url
            db.commit()
        seq = max((step.order for step in recording.steps), default=0)
    async with _INTERACTIVE_RECORDING_LOCK:
        if desktop_recording.get_session() is not None:
            _PENDING_BROWSER_RECORDINGS.pop(rid, None)
            raise HTTPException(status_code=409, detail="Windows desktop recording is active. Stop it before starting a browser recording.")
        other = _active_browser_recording_ids() - {rid}
        if other:
            _PENDING_BROWSER_RECORDINGS.pop(rid, None)
            raise HTTPException(status_code=409, detail="Another browser recording is already active.")
        try:
            session = await open_session(rid, start_url, seq)
        except Exception:
            _PENDING_BROWSER_RECORDINGS.pop(rid, None)
            raise
        _PENDING_BROWSER_RECORDINGS.pop(rid, None)
    return {"status": session.status, "error": session.error, "warning": getattr(session, "warning", None),
            "url": session.current_url, "optimized": True}


@app.get("/api/recordings/{rid}/session")
def recording_session_status(rid: str):
    session = get_session(rid)
    if session is None:
        return {"status": "absent", "error": None, "warning": None}
    return {"status": session.status, "error": session.error, "warning": getattr(session, "warning", None),
            "url": session.current_url, "seq": session.seq, "save_logs": session._save_logs[-3:] if hasattr(session, '_save_logs') else []}


@app.get("/api/recordings/{rid}/frame")
def recording_frame(rid: str):
    session = get_session(rid)
    if session is None:
        return Response(status_code=204)
    session._last_viewed_at = time.monotonic()
    if session.latest_jpeg:
        return Response(
            content=session.latest_jpeg,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store", "X-Optimized": "true"},
        )
    if session.error:
        raise HTTPException(status_code=409, detail=session.error)
    return Response(status_code=204)


@app.post("/api/recordings/{rid}/input")
async def recording_input(rid: str, body: dict):
    session = get_session(rid)
    if session is None:
        raise HTTPException(status_code=409, detail="Start the recording session before sending input")
    try:
        step = await session.handle_input(body)
    except KeyError as exc:
        raise HTTPException(status_code=422, detail=f"Missing {exc}") from exc
    except (ValueError, RuntimeError, AssertionError) as exc:
        raise HTTPException(status_code=409, detail=str(exc).splitlines()[0][:500]) from exc
    return {"ok": True, "step": step, "optimized": True, "dedup": False}


@app.post("/api/recordings/{rid}/replay")
async def replay_existing_recording(rid: str, body: dict):
    """Run another saved recording's steps inside this live recording session.

    The replay happens in the browser the session already owns, so it is visible
    in the live window, and by default every executed action is recorded as a
    step of the recording being made. This is what makes a rescued or older
    recording reusable while recording something new.
    """
    session = get_session(rid)
    if session is None:
        raise HTTPException(
            status_code=409,
            detail="Start this recording's session first: an existing recording runs inside a live session",
        )
    source_id = body.get("recording_id") or body.get("source_recording_id")
    if not isinstance(source_id, str) or not source_id.strip():
        raise HTTPException(status_code=422, detail="Choose the existing recording to run")
    source_id = source_id.strip()
    if source_id == rid:
        raise HTTPException(status_code=422, detail="This is the recording you are already making; choose another one")
    if get_session(source_id) is not None:
        raise HTTPException(
            status_code=409,
            detail="That recording has a live session of its own; save it before running it here",
        )
    recording = None
    try:
        recording = library_store.get_recording(source_id)
    except LibraryError as exc:
        raise _library_http(exc) from exc
    if recording is None and library_store.materialize_recording(source_id):
        recording = library_store.get_recording(source_id)
    if recording is None:
        raise HTTPException(status_code=404, detail="Recording not found")
    steps = recording.get("steps") or []
    if not steps:
        raise HTTPException(status_code=422, detail="That recording has no steps to run")

    # Variables resolve exactly like a run of the source recording: the source
    # project's stored values, its saved input defaults, then this request's
    # overrides. Encrypted values are unsealed only for the length of the replay.
    from app.secrets_store import reveal_map
    with SessionLocal() as db:
        variables = resolve_variables(db, recording["project_id"])
        row = db.get(Recording, source_id)
        defaults = dict(row.input_defaults or {}) if row is not None else {}
    for key, value in reveal_map(defaults).items():
        variables[key] = value if isinstance(value, (str, int, float, bool)) else str(value)
    overrides = body.get("variables") or {}
    if not isinstance(overrides, dict):
        raise HTTPException(status_code=422, detail="variables must be an object")
    if len(overrides) > 50:
        raise HTTPException(status_code=422, detail="Too many variable overrides")
    for key, value in overrides.items():
        if not isinstance(key, str) or len(key) > 100:
            raise HTTPException(status_code=422, detail="Variable name is invalid")
        if not isinstance(value, (str, int, float, bool)) or (isinstance(value, str) and len(value) > 4096):
            raise HTTPException(status_code=422, detail=f"Variable {key} must be a short scalar value")
        variables[key] = str(value)
    record = True if body.get("record") is None else bool(body.get("record"))
    try:
        result = await session.replay(
            steps, variables, record=record,
            source={"id": source_id, "name": recording.get("name") or source_id},
        )
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=409, detail=str(exc).splitlines()[0][:500]) from exc
    if not result["ok"]:
        # 409: the recording itself is untouched, and the message names the step
        # that failed so it can be fixed and replayed again.
        raise HTTPException(
            status_code=409,
            detail=(
                f"Ran {result['executed']} of {result['total']} step(s) from "
                f"{recording.get('name') or source_id}, then step {result['failed_at']} failed: {result['error']}"
            ),
        )
    return {
        "ok": True,
        "source_recording_id": source_id,
        "source_name": recording.get("name"),
        "executed": result["executed"],
        "recorded": result["recorded"],
        "total": result["total"],
        "record": record,
        "url": result.get("url"),
        "message": (
            f"Ran {result['executed']} step(s) from “{recording.get('name') or source_id}”; "
            + (f"{result['recorded']} recorded into this session." if record else "nothing was recorded into this session.")
        ),
    }


@app.post("/api/recordings/{rid}/stop")
async def stop_recording(rid: str):
    save_logs = []
    async with _INTERACTIVE_RECORDING_LOCK:
        session = get_session(rid)
        if session is not None:
            save_logs = getattr(session, '_save_logs', [])[-10:]
            await session.stop()
        _PENDING_BROWSER_RECORDINGS.pop(rid, None)
    try:
        # Smooth save with detailed logs
        saved = await asyncio.to_thread(library_store.export_recording, rid, publish=True)
    except LibraryError as exc:
        # Even if publish fails, the recording is saved locally: report that with
        # the real outcome instead of failing the save.
        try:
            saved_local = await asyncio.to_thread(library_store.export_recording, rid, publish=False)
        except Exception:
            raise _library_http(exc) from exc
        outcome = await asyncio.to_thread(library_store.publish_outcome, False, str(exc))
        if outcome["retry_scheduled"]:
            schedule_publish_retry()
        name = (saved_local or {}).get("name") or rid
        return {
            "ok": True,
            "repository_path": (saved_local or {}).get("repository_path"),
            "save_logs": save_logs,
            "branch": outcome.get("publish_branch"),
            "retry_branch": outcome.get("publish_branch"),
            "description": f"AI recording {name} finished and was saved locally",
            "message": outcome["publish_message"],
            **outcome,
        }
    if saved is None:
        raise HTTPException(status_code=404, detail="Recording not found")
    # A retry is only promised when something will perform one. With publishing
    # disabled the old wording ("will retry in 1 minute") described a loop that
    # was never started, so the dashboard waited for a push that could not happen.
    if saved.get("retry_scheduled") or (not saved.get("published") and library_store.publish_enabled()):
        schedule_publish_retry()
    name = saved.get("name") or rid
    published = bool(saved.get("published"))
    return {
        "ok": True,
        "published": published,
        "repository_path": saved.get("repository_path"),
        "save_logs": save_logs,
        "branch": saved.get("publish_branch") or library_store.status().get("branch"),
        "publish_error": saved.get("publish_error"),
        "publish_state": saved.get("publish_state"),
        "publish_mode": saved.get("publish_mode"),
        "publish_enabled": saved.get("publish_enabled"),
        "retry_scheduled": bool(saved.get("retry_scheduled")),
        "retry_in_seconds": saved.get("retry_in_seconds"),
        "publish_message": saved.get("publish_message"),
        "message": saved.get("publish_message"),
        "description": (
            f"AI recording {name} finished and was published to "
            f"{saved.get('publish_branch') or 'the repository'}"
            if published else f"AI recording {name} finished and was saved locally"
        ),
    }


@app.get("/api/desktop/apps")
def desktop_recording_apps():
    """Profiles available to the Windows AI recorder; no executable path is exposed."""
    return {"apps": desktop_recording.registered_apps(),
            "mode": "agent" if desktop_recording.agent_configured() else "simulator"}


@app.get("/api/desktop/recording/session")
def desktop_recording_session_status():
    session = desktop_recording.get_session()
    return session.public_state() if session else {"active": False, "status": "absent"}


@app.post("/api/desktop/recordings", status_code=201)
async def start_desktop_recording(body: dict):
    project_id = body.get("project_id")
    name = body.get("name")
    purpose = body.get("purpose", "")
    app_id = body.get("app_id") or body.get("application_id")
    windows_version = body.get("windows_version")
    if not project_id or not isinstance(name, str) or not name.strip():
        raise HTTPException(422, "Project and recording name are required")
    if len(name.strip()) > 255:
        raise HTTPException(422, "Recording name cannot exceed 255 characters")
    if not isinstance(purpose, str) or len(purpose.strip()) > 1000:
        raise HTTPException(422, "Recording purpose must be text up to 1000 characters")
    if not isinstance(windows_version, str) or windows_version not in {"windows_10", "windows_11"}:
        raise HTTPException(422, "Choose Windows 10 or Windows 11")
    try:
        # Validate the target before writing the recording row.
        if not isinstance(app_id, str) or app_id not in {app.get("id") for app in desktop_recording.registered_apps()}:
            raise ValueError("Choose a registered desktop application")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    async with _INTERACTIVE_RECORDING_LOCK:
        if desktop_recording.get_session() is not None:
            raise HTTPException(409, "A Windows desktop recording is already active")
        if _active_browser_recording_ids() or _pending_browser_recording_ids():
            raise HTTPException(409, "Stop the browser recording before starting a Windows desktop recording")
        try:
            created = await asyncio.to_thread(
                library_store.create_recording,
                project_id,
                name.strip(),
                "",
                tags="windows_desktop",
                purpose=purpose.strip(),
                publish=False,
            )
        except LibraryError as exc:
            raise _library_http(exc) from exc
        recording_id = created["id"]
        try:
            state = await desktop_recording.start_session(
                recording_id, app_id, windows_version, purpose.strip())
        except Exception as exc:
            # Keep the unsaved row: it is evidence that START was attempted and
            # avoids silently deleting any operator data. The UI will name it.
            spawn_background_publish()
            return {"active": False, "status": "error", "recording_id": recording_id,
                    "recording_name": name.strip(), "purpose": purpose.strip(),
                    "windows_version": windows_version,
                    "error": f"Could not open the Windows target: {redact(exc)}"}
    return {**state, "recording_id": recording_id, "recording_name": name.strip(),
            "frame_mime": "image/png"}


@app.get("/api/desktop/recordings/{rid}/frame")
def desktop_recording_frame(rid: str):
    frame = desktop_recording.frame_for(rid)
    if frame is None:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    return Response(content=frame, media_type="image/png",
                    headers={"Cache-Control": "no-store", "X-Optimized": "true"})


@app.post("/api/desktop/recordings/{rid}/input")
async def desktop_recording_input(rid: str, body: dict):
    session = desktop_recording.get_session(rid)
    if session is None:
        raise HTTPException(409, "Start the desktop recording before sending input")
    try:
        return await session.input(body)
    except (ValueError, RuntimeError, AssertionError) as exc:
        raise HTTPException(409, str(exc).splitlines()[0][:500]) from exc


@app.post("/api/desktop/recordings/{rid}/stop")
async def stop_desktop_recording(rid: str):
    async with _INTERACTIVE_RECORDING_LOCK:
        stopped = await desktop_recording.stop_session(rid)
    try:
        saved = await asyncio.to_thread(library_store.export_recording, rid, publish=True)
    except LibraryError as exc:
        raise _library_http(exc) from exc
    if saved is None:
        raise HTTPException(404, "Desktop recording not found")
    if saved.get("retry_scheduled"):
        schedule_publish_retry()
    return {
        "ok": True,
        "recording_id": rid,
        "recording_name": saved.get("name") or rid,
        "purpose": saved.get("purpose") or "",
        "step_count": saved.get("step_count") or 0,
        "status": "stopped",
        "window_closed": not bool((stopped or {}).get("error")),
        "window_close_note": (stopped or {}).get("error"),
        "published": bool(saved.get("published")),
        "publish_message": saved.get("publish_message") or "Recording saved locally.",
    }


# Only one retry loop per worker. Failed pushes stay visible as unsynced;
# no request blocks for the one-minute backoff.
_publish_retry_task = None


def schedule_publish_retry():
    global _publish_retry_task
    if not library_store.publish_enabled():
        return
    if _publish_retry_task and not _publish_retry_task.done():
        return
    if library_store.publish_blocked():
        # The last push was refused (401/403): GitHub will keep refusing it until
        # the token changes, so starting a one-a-minute loop here only burns the
        # API rate limit and hides the real cause behind "retrying".
        return

    async def retry():
        from app.config import logger
        while True:
            await asyncio.sleep(max(5, library_store.PUBLISH_RETRY_SECONDS))
            try:
                await asyncio.to_thread(library_store.publish_pending)
                if library_store.publish_blocked():
                    logger.warning("LIBRARY RETRY STOPPED: the last push was refused: %s",
                                   redact(library_store.last_publish_error()))
                    return
                verified = await asyncio.to_thread(library_store.remote_library_status)
                if verified.get("permanent"):
                    logger.warning("LIBRARY RETRY STOPPED: %s", redact(verified.get("error")))
                    return
                if verified.get("synced"):
                    return
            except Exception as exc:
                logger.warning("LIBRARY RETRY FAILED: %s", redact(exc))

    _publish_retry_task = asyncio.create_task(retry())


@app.get("/api/recordings/{rid}/steps/{step_id}/screenshot")
def recording_step_screenshot(rid: str, step_id: str):
    with SessionLocal() as db:
        step = db.get(RecordingStep, step_id)
        if not step or step.recording_id != rid or not step.screenshot_path:
            raise HTTPException(status_code=404, detail="Screenshot not found")
        recording = db.get(Recording, rid)
        path = library_store.library_dir() / "projects" / recording.project_id / "recordings" / rid / "resources" / os.path.basename(step.screenshot_path)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Screenshot not found")
    return FileResponse(path, media_type="image/png" if path.suffix.lower() == ".png" else "image/jpeg")


@app.post("/api/recordings/{rid}/heals/{run_id}/{order}/review")
async def review_locator_heal(rid: str, run_id: str, order: int, body: dict):
    """Accept a healed locator into the saved recording or pin the original."""
    decision = str((body or {}).get("decision") or "").lower()
    if decision not in {"accept", "reject"}:
        raise HTTPException(status_code=422, detail="decision must be accept or reject")
    with SessionLocal() as db:
        run = db.get(Run, run_id)
        if run is None or run.recording_id != rid:
            raise HTTPException(status_code=404, detail="Healed run not found")
        entries = run.execution_log if isinstance(run.execution_log, list) else []
        healed = next((item for item in entries if item.get("healed") and int(item.get("order") or -1) == order), None)
        if not healed:
            raise HTTPException(status_code=404, detail="Healed step not found in this run")
        recording = db.get(Recording, rid)
        if recording is None:
            raise HTTPException(status_code=404, detail="Recording not found")
        if recording.execution_plan:
            raise HTTPException(status_code=422, detail="Execution-plan snapshots cannot be rewritten; edit the source recording")
        step = next((item for item in recording.steps if item.order == order), None)
        if step is None:
            raise HTTPException(status_code=404, detail="Recording step not found")
        original = healed.get("original_locator") or step.selector or {}
        winning = healed.get("winning_locator")
        if decision == "accept":
            if not isinstance(winning, dict) or not winning.get("primary"):
                raise HTTPException(status_code=422, detail="The run has no valid winning locator")
            step.selector = winning
            db.commit()
            from app.locator_healing import unpin_original
            unpin_original({"app_id": recording.project_id, "recording_id": rid}, order)
        else:
            # Rejection is not a recording edit: retain the source selector and
            # disable all future automatic healing for this recording step.
            from app.locator_healing import pin_original
            pin_original({"app_id": recording.project_id, "recording_id": rid}, order)
        accepted = dict(winning) if decision == "accept" else None
    try:
        from app.audit_trail import AuditTrail
        trail = AuditTrail(os.path.join(ARTIFACTS, "runs", run_id), run_id)
        trail.append("locator_heal_review", {"recording_id": rid, "order": order,
                     "decision": decision, "original_locator": original,
                     "winning_locator": accepted})
    except Exception as exc:
        raise HTTPException(status_code=500, detail="Could not append the review to the run audit trail") from exc
    if decision == "accept":
        saved = await asyncio.to_thread(library_store.export_recording, rid, publish=True) or {}
        if saved.get("retry_scheduled"):
            schedule_publish_retry()
    return {"ok": True, "decision": decision, "recording_id": rid, "order": order,
            "selector": accepted if accepted else original,
            "message": ("Stored locator updated; this healing is a review signal, not a clean release pass."
                        if decision == "accept" else "Original locator pinned; automatic healing is disabled for this step.")}


@app.patch("/api/recordings/{rid}/steps/{step_id}")
async def edit_recording_step(rid: str, step_id: str, body: dict):
    allowed = ACTIONS
    with SessionLocal() as db:
        step = db.get(RecordingStep, step_id)
        if not step or step.recording_id != rid:
            raise HTTPException(status_code=404, detail="Step not found")
        if db.get(Recording, rid).execution_plan:
            raise HTTPException(422, 'Plan steps are a tested snapshot; re-import and test the edited execution plan')
        candidate = {**_step_dict(step), **body}
        if candidate.get("selector") is not None and not isinstance(candidate["selector"], dict):
            raise HTTPException(status_code=422, detail="Selector must be an object")
        if candidate.get("action") not in BASIC or (candidate.get("selector") or {}).get("strict"):
            try:
                checked = normalize_step(candidate, step.order)
                body = {**body, "selector": checked["selector"]}
            except (ValueError, TypeError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        if "action" in body:
            if body["action"] not in allowed:
                raise HTTPException(status_code=422, detail="Unsupported action")
            step.action = body["action"]
        if "value" in body:
            step.value = None if body["value"] is None else str(body["value"])
        if "label" in body:
            step.label = str(body["label"] or "")[:500]
        if "selector" in body:
            if body["selector"] is not None and not isinstance(body["selector"], dict):
                raise HTTPException(status_code=422, detail="Selector must be an object")
            step.selector = body["selector"]
        db.commit()
        result = _step_dict(step)
    saved = await asyncio.to_thread(library_store.export_recording, rid, publish=True) or {}
    for key in ("published", "publish_message", "publish_state", "publish_error",
                "retry_scheduled", "retry_in_seconds", "publish_enabled"):
        result[key] = saved.get(key)
    result["published"] = bool(result.get("published"))
    if saved.get("retry_scheduled"):
        schedule_publish_retry()
    return result


@app.post("/api/recordings/{rid}/steps/compress")
async def compress_recording_steps(rid: str):
    with SessionLocal() as db:
        row = db.get(Recording, rid)
        if row and row.execution_plan:
            raise HTTPException(422, 'Execution plans are already expanded snapshots; re-import to change them')
    """Collapse repeated steps of an existing recording into one step per action.

    New recordings already merge as they are recorded; this covers recordings
    saved before that, and lets a user re-collapse after manual edits.
    """
    try:
        result = await asyncio.to_thread(library_store.compress_recording, rid)
    except LibraryError as exc:
        raise _library_http(exc) from exc
    if result.get("retry_scheduled"):
        schedule_publish_retry()
    return result


@app.get("/api/recordings/{rid}/resources/{filename}")
def download_recording_resource(rid: str, filename: str):
    if not _SAFE_NAME.fullmatch(filename) or ".." in filename:
        raise HTTPException(status_code=404, detail="Resource not found")
    recording = library_store.get_recording(rid)
    if recording is None:
        raise HTTPException(status_code=404, detail="Recording not found")
    folder = library_store.library_dir() / "projects" / recording["project_id"] / "recordings" / rid / "resources"
    path = folder / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Resource not found")
    return FileResponse(path, filename=filename)


@app.get("/api/recordings/{rid}/jenkins")
def get_jenkins(rid: str):
    recording = library_store.get_recording(rid)
    if recording is None:
        raise HTTPException(status_code=404, detail="Recording not found")
    folder = library_store.library_dir() / "projects" / recording["project_id"] / "recordings" / rid / "resources" / "Jenkinsfile"
    if folder.is_file():
        return PlainTextResponse(folder.read_text(encoding="utf-8"))
    return PlainTextResponse(library_store.jenkins_script(recording.get("steps") or []))


@app.post("/api/runs", status_code=201)
@rate_limit
async def queue_run(body: dict):
    if execute_run_task is None:
        raise HTTPException(status_code=503, detail=f"Run executor is unavailable: {EXECUTOR_ERROR}")
    if body.get("screenshots", "all") not in {"none", "failure", "changes", "all"}:
        raise HTTPException(422, "Invalid screenshots policy")
    screenshots = "all"
    if screenshots not in {"none", "failure", "all"}:
        raise HTTPException(status_code=422, detail="screenshots must be none, failure or all")
    target_id = body.get("target_id") or body.get("recording_id")
    if not target_id:
        raise HTTPException(status_code=422, detail="Recording id is required")
    # The Runs tab toggle controls live frames only; the replay and saved step
    # evidence are identical. An active single run can change this setting later.
    display_window = True if body.get("display_window") is None else bool(body.get("display_window"))
    from app.execution_speed import normalize_speed
    try:
        execution_speed = normalize_speed(body.get("execution_speed", 1.0))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    # Fast check: get_recording reads the file, but the executor reads the DB,
    # and boot no longer materializes. A file hit must still ensure the DB row.
    rec = library_store.get_recording(target_id)
    if rec is None:
        if not library_store.materialize_recording(target_id):
            raise HTTPException(status_code=404, detail="Recording not found")
    else:
        library_store.materialize_recording(target_id)
    # Queue hygiene: with one browser a second queued run of the same recording
    # only waits behind the first. Reuse it unless the caller insists.
    if not body.get("force") and not body.get("variables"):
        existing = await asyncio.to_thread(run_queue.duplicate_of, target_id)
        if existing:
            _remember_run_window(existing["run_id"], display_window)
            return {
                "run_id": existing["run_id"],
                "status": "queued",
                "deduplicated": True,
                "queued_for_seconds": existing["age_seconds"],
                "message": (
                    "This recording is already queued and has not started yet, so the "
                    "existing run was reused instead of queueing a second one."
                ),
                "display_window": display_window,
            }
    with SessionLocal() as db:
        recording = db.get(Recording, target_id)
        if recording is None:
            raise HTTPException(status_code=404, detail="Recording not found")
        if recording.execution_plan and any(
                isinstance(profile, dict) and profile.get("runner") == "windows_desktop"
                for profile in (recording.execution_plan.get("matrix") or [])):
            # Windows executions always stream their per-step screen frames; a
            # hidden/headless desktop would violate the execution-monitor contract.
            display_window = True
        from app.secrets_store import protect_overrides, protected, freeze_inputs, plan_secret_names
        try:
            overrides = protect_overrides([recording.project_id], body.get('variables', {}), set(k for k,v in (recording.input_defaults or {}).items() if protected(v)) | plan_secret_names(recording.execution_plan))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        base, overrides = freeze_inputs([recording.project_id], recording.input_defaults, overrides)
        run = Run(recording_id=recording.id, status="queued", variable_snapshot=base, input_overrides=overrides,
                  execution_speed=execution_speed)
        db.add(run)
        db.commit()
        db.refresh(run)
        rid = run.id
    _remember_run_window(rid, display_window)

    # Immediate broadcast of queued status for instant UI feedback (requirement 8)
    await broadcast_run(rid, {"type": "status", "status": "queued", "percent": 0, "message": "Queued - starting immediately"})

    def viewer_count():
        return len(RUN_STREAMS.get(rid, ()))

    async def task_wrapper():
        async def on_frame(data, order=None, step_index=None, label=None):
            event = {"type": "frame", "data": data}
            if order is not None:
                event["order"] = order
            if step_index is not None:
                event["step_index"] = step_index
            if label is not None:
                event["label"] = label
            await broadcast_run(rid, event)

        async def on_event(event):
            await broadcast_run(rid, event)

        try:
            await execute_run_task(
                rid, on_event, on_frame=on_frame,
                display_window=display_window,
                window_enabled=lambda: RUN_WINDOWS.get(rid, display_window),
                viewer_count=viewer_count, screenshots=screenshots,
                execution_speed=execution_speed,
            )
        except Exception as exc:
            from datetime import datetime
            with SessionLocal() as db:
                row = db.get(Run, rid)
                if row:
                    row.status = "error"
                    row.rog_monitor_log = type(exc).__name__
                    row.finished_at = datetime.utcnow()
                    db.commit()
            await broadcast_run(rid, {"type": "done", "status": "error", "error": type(exc).__name__})
        finally:
            from app.pdf_reports import finalize
            await asyncio.to_thread(finalize, 'run', rid)

    # Bounded execution: the pool hands out slots in submission order and is
    # clamped by the shared browser budget, so a burst of runs cannot open more
    # Chromium processes than this deployment was configured to run.
    task = run_pool.execution_pool.submit(task_wrapper, name=f"run:{rid}")
    # The queue reaper only cancels runs that nobody owns, so ownership has to be
    # recorded the moment the worker exists and dropped the moment it finishes.
    run_queue.register(rid, task)
    task.add_done_callback(lambda _done: run_queue.unregister(rid))
    return {
        "run_id": rid,
        "status": "queued",
        "deduplicated": False,
        "message": "Execution queue started immediately",
        "display_window": display_window,
        "execution_speed": execution_speed,
    }


@app.post("/api/runs/{run_id}/window")
async def set_run_window(run_id: str, body: dict):
    """Change the live preview for an active single-recording run.

    The setting is deliberately runtime-only: it controls screenshot work for
    the worker already holding this run, without changing its recorded steps or
    execution result. The same preference is remembered by the dashboard for
    subsequent runs.
    """
    display_window = body.get("display_window")
    if type(display_window) is not bool:
        raise HTTPException(status_code=422, detail="display_window must be true or false")
    with SessionLocal() as db:
        run = db.get(Run, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        if run.batch_id:
            raise HTTPException(status_code=409, detail="A running batch's live-window setting cannot be changed here")
        if run.status not in {"queued", "running"}:
            raise HTTPException(status_code=409, detail="This run has finished; the setting applies to the next run")
        recording = db.get(Recording, run.recording_id)
        if recording and recording.execution_plan:
            raise HTTPException(status_code=409, detail="Live browser preview is available for recording runs, not execution plans")
    _remember_run_window(run_id, display_window)
    await broadcast_run(run_id, {"type": "window", "display_window": display_window})
    return {"run_id": run_id, "display_window": display_window,
            "message": "Live browser preview updated for this run"}


# --- Adaptive batch execution ---------------------------------------------
# A batch replays many recordings through ONE browser, with step budgets learned
# from previous runs and screenshots only where they are worth the CPU. See
# app/batch_runner.py for why each of those is the cheap choice.


class _BatchHandle:
    """Ownership token for every run of a batch.

    The queue reaper asks this whether a run still has a worker, and asks it to
    stop a run that is being cleared. For a batch, "stop" means "do not start the
    next recording", not "kill the task": killing it mid-replay would leave a
    browser open.
    """

    def __init__(self, task, batch_id):
        self.task = task
        self.batch_id = batch_id

    def done(self):
        return self.task is None or self.task.done()

    def cancel(self):
        if batch_runner is not None:
            batch_runner.request_cancel(self.batch_id)


def _select_batch_recordings(body: dict) -> tuple[list[dict], list[str]]:
    """Resolve what a batch should replay: explicit ids, one project, or everything."""
    wanted = body.get("recording_ids")
    project_id = body.get("project_id")
    selected: list[dict] = []
    unknown: list[str] = []

    if isinstance(wanted, (list, tuple)) and wanted:
        for item in wanted:
            if not isinstance(item, str) or not item.strip():
                continue
            recording_id = item.strip()
            recording = library_store.get_recording(recording_id)
            if recording is None:
                library_store.materialize_recording(recording_id)
                recording = library_store.get_recording(recording_id)
            if recording is None:
                unknown.append(recording_id)
                continue
            library_store.materialize_recording(recording_id)
            selected.append({
                "id": recording["id"],
                "name": recording.get("name") or recording["id"],
                "start_url": recording.get("start_url") or "",
                "project_id": recording.get("project_id"),
                "step_count": recording.get("step_count") or len(recording.get("steps") or []),
            })
    elif project_id:
        for recording in library_store.list_recordings(str(project_id)):
            selected.append({
                "id": recording["id"],
                "name": recording.get("name") or recording["id"],
                "start_url": recording.get("start_url") or "",
                "project_id": project_id,
                "step_count": recording.get("step_count") or 0,
            })
    elif body.get("all"):
        for recording in library_store.list_all_recordings_fast():
            selected.append({
                "id": recording["id"],
                "name": recording.get("name") or recording["id"],
                "start_url": recording.get("start_url") or "",
                "project_id": recording.get("project_id"),
                "step_count": recording.get("step_count") or 0,
            })

    def requested_tags(key):
        value = body.get(key, [])
        if not isinstance(value, list) or len(value) > 20 or any(not isinstance(v, str) or not re.fullmatch(r"[\w.-]{1,50}", v) for v in value):
            raise HTTPException(status_code=422, detail=key + " must be a list of at most 20 simple tags")
        return {v.lower() for v in value}
    include, exclude = requested_tags("include_tags"), requested_tags("exclude_tags")
    if include or exclude:
        filtered = []
        for item in selected:
            recording = library_store.get_recording(item["id"]) or {}
            tags = set(re.split(r"[\s,]+", (recording.get("tags") or "").lower()))
            if include.issubset(tags) and not exclude.intersection(tags):
                filtered.append(item)
        selected = filtered

    # Same recording twice in one batch is a mistake, not a feature.
    seen: set[str] = set()
    unique = []
    for item in selected:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        unique.append(item)
    return unique, unknown


def _batch_dict(batch: Batch, runs=None, with_report: bool = True, full: bool = False) -> dict:
    payload = {
        "id": batch.id,
        "name": batch.name,
        "status": batch.status,
        "total": batch.total or 0,
        "done": batch.done or 0,
        "passed": batch.passed or 0,
        "failed": batch.failed or 0,
        "skipped": batch.skipped or 0,
        "progress_pct": batch.progress_pct or 0,
        "options": batch.options or {},
        "error": batch.error,
        "created_at": batch.created_at,
        "started_at": batch.started_at,
        "finished_at": batch.finished_at,
    }
    if with_report:
        payload["report"] = batch.report or {}
    if runs is not None:
        payload["runs"] = [_run_dict(run, with_log=full) for run in runs]
    return payload


@app.post("/api/runs/batch", status_code=201)
async def start_batch(body: dict | None = None):
    """Queue one adaptive batch execution.

    Body: ``recording_ids`` (list) or ``project_id`` or ``all`` to select what to
    replay, plus ``name``, ``display_window``, ``screenshots``
    (``none``/``failure``/``changes``/``all``), ``share_session``,
    ``retry_transient``. One browser serves the whole batch, so a second batch is
    refused while one is executing rather than queued behind it.
    """
    if execute_batch_task is None:
        raise HTTPException(status_code=503, detail=f"Batch executor is unavailable: {BATCH_ERROR}")
    body = body or {}
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="Body must be an object")
    if not (body.get("recording_ids") or body.get("project_id") or body.get("all") or body.get("scenario_id")):
        raise HTTPException(
            status_code=422,
            detail="Select recordings for the batch: recording_ids, project_id or all=true",
        )
    scenario_meta = None
    if body.get('scenario_id'):
        from app.scenario_routes import prepare
        try:
            selected, scenario_meta = await asyncio.to_thread(prepare, body.get('scenario_project_id'), body['scenario_id'], body.get('plan_id'), body.get('entry_overrides', {}))
            unknown = []
        except (ValueError, TypeError, LibraryError) as exc:
            raise HTTPException(422, str(exc)) from exc
        body = {**body, 'share_session': True, 'retry_transient': False, 'screenshots': 'all'}
    else:
        selected, unknown = await asyncio.to_thread(_select_batch_recordings, body)
    if not selected:
        detail = "No recordings matched."
        if unknown:
            detail = f"No recordings matched. Unknown recording id(s): {', '.join(unknown[:10])}"
        raise HTTPException(status_code=404, detail=detail)
    # Bound the aggregate report and freeze ordinary steps before queueing.
    if not scenario_meta:
        from app.executor import _expand_steps_with_repeat
        from app.plan_runtime import normalize_plan
        total_steps = 0
        try:
            for item in selected:
                source = library_store.get_recording(item['id']) or {}
                if source.get('execution_plan'):
                    spec = normalize_plan(source['execution_plan'])
                    count = sum(s['repeat_count'] for stage in ('setup', 'steps', 'teardown') for s in spec[stage])
                    total_steps += count * len(spec['dataset']) * len(spec['matrix']) * (spec['retries'] + 1)
                else:
                    item['snapshot_steps'] = source.get('steps', [])
                    total_steps += len(await _expand_steps_with_repeat(item['snapshot_steps']))
                if total_steps > 2000:
                    raise ValueError('Batch exceeds 2,000 expanded evidence steps; split the selection')
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc
    # Do not silently flatten datasets/fixtures/matrices into a legacy shared-session batch.
    with SessionLocal() as db:
        plans = db.query(Recording).filter(Recording.id.in_([item['id'] for item in selected]), Recording.execution_plan.isnot(None)).all()
        if any(p.get('browser', 'chromium') != 'chromium' for row in plans for p in (row.execution_plan or {}).get('matrix', [])):
            raise HTTPException(422, 'Shared batches use one Chromium. Run other-engine matrix plans individually; they still execute sequentially.')
    cap = guardrails.MAX_BATCH_RECORDINGS
    if len(selected) > cap:
        raise HTTPException(
            status_code=422,
            detail=(
                f"{len(selected)} recordings were selected but a batch is limited to {cap}. "
                "Split the batch or raise TF_BATCH_MAX_RECORDINGS."
            ),
        )
    if body.get("screenshots", "all") not in {"none", "failure", "changes", "all"}:
        raise HTTPException(422, "Invalid screenshots policy")
    if not guardrails.batch_budget.acquire():
        raise HTTPException(
            status_code=409,
            detail=(
                f"Another batch is already executing (limit {guardrails.batch_budget.limit}). "
                "Wait for it to finish or cancel it first."
            ),
        )

    screenshots = "all"
    if screenshots not in batch_runner.SCREENSHOT_MODES:
        guardrails.batch_budget.release()
        raise HTTPException(
            status_code=422,
            detail=f"screenshots must be one of {', '.join(batch_runner.SCREENSHOT_MODES)}",
        )
    display_window = bool(body.get("display_window"))
    from app.execution_speed import normalize_speed
    try:
        execution_speed = normalize_speed(body.get("execution_speed", 1.0))
    except ValueError as exc:
        guardrails.batch_budget.release()
        raise HTTPException(422, str(exc)) from exc
    share_session = (guardrails.BATCH_SHARE_SESSION
                     if body.get("share_session") is None else bool(body.get("share_session")))
    retry_transient = (guardrails.BATCH_RETRY_TRANSIENT
                       if body.get("retry_transient") is None else bool(body.get("retry_transient")))
    name = body.get("name")
    name = str(name).strip()[:200] if isinstance(name, str) and name.strip() else None

    plan = selected if scenario_meta else batch_runner.plan_order(selected)
    started_batch = False
    try:
        with SessionLocal() as db:
            batch = Batch(name=name, status="queued", total=len(plan),
                          options={"screenshots": screenshots, "share_session": share_session,
                                   "retry_transient": retry_transient, "display_window": display_window,
                                   "execution_speed": execution_speed,
                                   "selected": len(selected), "unknown": unknown[:20], "scenario": scenario_meta, "ordered": bool(scenario_meta)})
            db.add(batch)
            db.commit()
            db.refresh(batch)
            batch_id = batch.id
            run_ids = []
            from app.secrets_store import freeze_inputs
            for sequence, item in enumerate(plan):
                if not scenario_meta:
                    source = db.get(Recording, item['id'])
                    item['variable_snapshot'], item['input_overrides'] = freeze_inputs([item['project_id']], source.input_defaults if source else {})
                run = Run(recording_id=item["id"], status="queued", batch_id=batch_id, sequence=sequence, variable_snapshot=item.get("variable_snapshot"), input_overrides=item.get("input_overrides"), snapshot_steps=item.get("snapshot_steps"), execution_speed=execution_speed)
                db.add(run)
                db.commit()
                db.refresh(run)
                run_ids.append(run.id)
                _remember_run_window(run.id, display_window)
            started_batch = True

        stream_key = f"batch:{batch_id}"

        async def on_event(payload):
            await broadcast_run(stream_key, payload)
            run_id = payload.get("run_id")
            if run_id:
                await broadcast_run(run_id, payload)

        def viewer_count():
            return len(RUN_STREAMS.get(stream_key, ()))

        async def batch_wrapper():
            try:
                await execute_batch_task(
                    batch_id, on_event,
                    display_window=display_window, viewer_count=viewer_count,
                    screenshots=screenshots, share_session=share_session,
                    retry_transient=retry_transient, execution_speed=execution_speed,
                )
            except Exception as exc:
                from datetime import datetime
                with SessionLocal() as db:
                    row = db.get(Batch, batch_id)
                    if row is not None and row.status not in ("passed", "partial", "failed", "cancelled"):
                        row.status = "error"
                        row.error = type(exc).__name__
                        row.finished_at = datetime.utcnow()
                        db.commit()
                await broadcast_run(stream_key, {"type": "batch", "batch_id": batch_id,
                                                 "status": "error", "error": type(exc).__name__})
            finally:
                for run_id in run_ids:
                    run_queue.unregister(run_id)
                guardrails.batch_budget.release()
                from app.pdf_reports import finalize
                await asyncio.to_thread(finalize, 'batch', batch_id)

        task = run_pool.execution_pool.submit(batch_wrapper, name=f"batch:{batch_id}")
        handle = _BatchHandle(task, batch_id)
        for run_id in run_ids:
            run_queue.register(run_id, handle)
        await broadcast_run(stream_key, {
            "type": "batch", "batch_id": batch_id, "status": "queued", "total": len(plan),
            "message": f"Batch queued: {len(plan)} recording(s) through one browser",
        })
        return {
            "batch_id": batch_id,
            "status": "queued",
            "total": len(plan),
            "run_ids": run_ids,
            "unknown_recording_ids": unknown,
            "plan": [{"recording_id": item["id"], "name": item.get("name"),
                      "start_url": item.get("start_url"), "step_count": item.get("step_count")}
                     for item in plan],
            "options": {"screenshots": screenshots, "share_session": share_session,
                        "retry_transient": retry_transient, "display_window": display_window},
            "message": (
                f"Batch of {len(plan)} recording(s) queued. One browser for the whole batch, "
                f"screenshots on {screenshots}."
            ),
        }
    except Exception:
        if not started_batch:
            guardrails.batch_budget.release()
        raise


@app.get("/api/runs/batches")
def list_batches(limit: int | None = None):
    """Recent batches, newest first, without the full report by default."""
    cap = guardrails.BATCH_LIST_LIMIT if limit is None else limit
    cap = max(1, min(int(cap), guardrails.MAX_RUN_LIST_LIMIT))
    with SessionLocal() as db:
        rows = db.query(Batch).order_by(Batch.created_at.desc()).limit(cap).all()
        return [_batch_dict(row, with_report=False) for row in rows]


@app.get("/api/runs/batch/{batch_id}")
def get_batch(batch_id: str, full: bool = False):
    with SessionLocal() as db:
        batch = db.get(Batch, batch_id)
        if batch is None:
            raise HTTPException(status_code=404, detail="Batch not found")
        runs = db.query(Run).filter(Run.batch_id == batch_id).order_by(Run.created_at.asc()).all()
        return _batch_dict(batch, runs=runs, full=full)


@app.post("/api/runs/batch/{batch_id}/cancel")
async def cancel_batch(batch_id: str):
    """Stop a batch: the recording in flight finishes, the rest are not started."""
    with SessionLocal() as db:
        batch = db.get(Batch, batch_id)
        if batch is None:
            raise HTTPException(status_code=404, detail="Batch not found")
        if batch.status in ("passed", "partial", "failed", "cancelled", "error"):
            return {"ok": False, "batch_id": batch_id, "status": batch.status,
                    "message": f"This batch already finished ({batch.status})."}
    if batch_runner is not None:
        batch_runner.request_cancel(batch_id)
    with SessionLocal() as db:
        rows = db.query(Run).filter(Run.batch_id == batch_id, Run.status == "queued").all()
        cancelled = 0
        for row in rows:
            row.status = "cancelled"
            row.cancel_reason = "Batch cancelled before this recording started."
            row.finished_at = datetime.utcnow()
            cancelled += 1
        batch = db.get(Batch, batch_id)
        if batch is not None and batch.status == "queued":
            batch.status = "cancelled"
            batch.finished_at = datetime.utcnow()
            batch.skipped = cancelled
        db.commit()
        status = batch.status if batch else "cancelled"
    await broadcast_run(f"batch:{batch_id}", {
        "type": "batch", "batch_id": batch_id, "status": "cancelled",
        "message": f"Batch cancelled; {cancelled} recording(s) were not started.",
    })
    return {"ok": True, "batch_id": batch_id, "status": status, "cancelled_runs": cancelled,
            "message": "Batch cancellation requested. The recording in flight finishes first."}


@app.get("/api/runs")
def get_runs(limit: int | None = None, full: bool = False):
    """Recent runs, newest first.

    Bounded on purpose: returning every run ever recorded with its full log is
    what made the dashboard's 3-second poll grow without limit.
    """
    cap = guardrails.DEFAULT_RUN_LIST_LIMIT if limit is None else limit
    cap = max(1, min(int(cap), guardrails.MAX_RUN_LIST_LIMIT))
    with SessionLocal() as db:
        rows = db.query(Run).order_by(Run.created_at.desc()).limit(cap).all()
        return [_run_dict(run, with_log=full) for run in rows]


@app.get("/api/runs/{run_id}")
def get_run(run_id: str, full: bool = True):
    with SessionLocal() as db:
        run = db.get(Run, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Run not found")
        return _run_dict(run, with_log=full)


@app.get("/api/runs/queue/status")
def get_queue_status():
    """Immediate queue status, including what in it is never going to run."""
    with SessionLocal() as db:
        queued = db.query(Run).filter(Run.status == "queued").count()
        running = db.query(Run).filter(Run.status == "running").count()
        total = db.query(Run).count()
        recent = db.query(Run).order_by(Run.created_at.desc()).limit(5).all()
        payload = {
            "queued": queued,
            "running": running,
            "passed": db.query(Run).filter(Run.status == "passed").count(),
            "failed": db.query(Run).filter(Run.status.in_(["failed", "error", "healed"])).count(),
            "cancelled": db.query(Run).filter(Run.status == "cancelled").count(),
            "pending": queued + running,
            "passed_pct": round(100 * db.query(Run).filter(Run.status == "passed").count() / total, 1) if total else 0,
            "total": total,
            "immediate": True,
            "recent": [_run_dict(r) for r in recent],
            "message": "Queue proceeds immediately, window displays"
        }
    # Orphans and stale entries: runs the dashboard would otherwise count as
    # pending forever.
    payload["hygiene"] = run_queue.snapshot(limit=20)
    payload["clearable"] = payload["hygiene"]["clearable"]
    payload["pool"] = run_pool.execution_pool.report()
    return payload


@app.post("/api/runs/queue/clear")
async def clear_run_queue(body: dict | None = None):
    """Clear irrelevant and old entries out of the execution queue.

    Body (all optional):

    * ``older_than_minutes`` - only touch runs queued at least this long.
    * ``include_orphans`` (default true) - runs no worker owns, e.g. left behind by a restart.
    * ``include_stale`` (default true) - queued longer than ``TF_QUEUE_STALE_MINUTES``.
    * ``include_duplicates`` (default false) - extra queued runs of a recording already waiting.
    * ``cancel_running`` (default false) - also stop a run that is executing now.
    * ``purge_finished_days`` - delete finished history older than this many days.
    * ``dry_run`` (default false) - report what would be cleared and change nothing.
    """
    body = body or {}
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="Body must be an object")
    older_than = body.get("older_than_minutes")
    if older_than is not None:
        try:
            older_than = float(older_than)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="older_than_minutes must be a number") from None
        if older_than < 0:
            raise HTTPException(status_code=422, detail="older_than_minutes cannot be negative")
    purge_days = body.get("purge_finished_days")
    if purge_days is not None:
        try:
            purge_days = float(purge_days)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="purge_finished_days must be a number") from None
        if purge_days < 0:
            raise HTTPException(status_code=422, detail="purge_finished_days cannot be negative")
    reason = body.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise HTTPException(status_code=422, detail="reason must be text")
    if body.get("cancel_running"):
        # Cancel the workers too, not only their rows: a cancelled run whose task
        # still holds the browser keeps the queue blocked.
        run_pool.execution_pool.cancel_all()
    report = await asyncio.to_thread(
        run_queue.clear,
        older_than_minutes=older_than,
        include_orphans=True if body.get("include_orphans") is None else bool(body.get("include_orphans")),
        include_stale=True if body.get("include_stale") is None else bool(body.get("include_stale")),
        include_duplicates=bool(body.get("include_duplicates")),
        cancel_running=bool(body.get("cancel_running")),
        purge_finished_days=purge_days,
        reason=(reason.strip()[:200] if reason else None),
        dry_run=bool(body.get("dry_run")),
    )
    report["ok"] = True
    report["message"] = (
        f"{report['matched']} run(s) would be cleared."
        if report["dry_run"] else
        f"{report['cancelled']} run(s) cleared from the queue."
    )
    return report


@app.post("/api/runs/queue/sweep")
async def sweep_run_queue():
    """Run the orphan reaper now instead of waiting for the periodic sweep."""
    report = await asyncio.to_thread(run_queue.reap_orphans)
    report["ok"] = True
    report["message"] = (
        f"{report['cancelled']} orphaned run(s) cancelled."
        if report["cancelled"] else "No orphaned runs to clear."
    )
    return report


def _safe_artifact(run_id: str, filename: str) -> str:
    if not _SAFE_NAME.match(run_id) or not _SAFE_NAME.match(filename) or ".." in filename:
        raise HTTPException(status_code=404, detail="Artifact not found")
    path = os.path.join(ARTIFACTS, "runs", run_id, filename)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Artifact not found")
    return path


@app.get("/api/runs/screenshot/{run_id}/{filename}")
def get_screenshot(run_id: str, filename: str):
    return FileResponse(_safe_artifact(run_id, filename))


@app.get("/api/runs/{run_id}/live.jpg")
def get_live_frame(run_id: str):
    data = live_frame(run_id) if live_frame else None
    if not data:
        path = os.path.join(ARTIFACTS, "runs", run_id, "live.jpg")
        if os.path.isfile(path):
            return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "no-store", "X-Optimized": "true"})
        return Response(status_code=204, headers={
            "Cache-Control": "no-store",
            # The Runs tab reads this so a switched-off window is not reported as
            # a stalled browser.
            "X-Status": "window-disabled" if RUN_WINDOWS.get(run_id) is False else "waiting-for-frame",
        })
    return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "no-store", "X-Optimized": "true"})


@app.get("/api/runs/video/{run_id}")
def get_video(run_id: str):
    with SessionLocal() as db:
        run = db.get(Run, run_id)
        if run is None or not run.video_path:
            raise HTTPException(status_code=404, detail="No video for this run")
        path = run.video_path
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Video file is missing")
    artifacts_root = os.path.realpath(ARTIFACTS)
    if not os.path.realpath(path).startswith(artifacts_root + os.sep):
        raise HTTPException(status_code=404, detail="Video file is missing")
    return FileResponse(path)


@app.get("/api/runs/trace/{run_id}")
def get_trace(run_id: str):
    """Download the run's trace.zip (open it in the Playwright trace viewer)."""
    with SessionLocal() as db:
        run = db.get(Run, run_id)
        if run is None or not run.trace_path:
            raise HTTPException(status_code=404, detail="No trace for this run")
        path = run.trace_path
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Trace file is missing")
    artifacts_root = os.path.realpath(ARTIFACTS)
    if not os.path.realpath(path).startswith(artifacts_root + os.sep):
        raise HTTPException(status_code=404, detail="Trace file is missing")
    return FileResponse(path, media_type="application/zip", filename="trace.zip")


@app.get("/api/runs/audit/{run_id}")
def get_audit(run_id: str):
    """The run's hash-chained audit trail, re-verified on every read."""
    from app.audit_trail import AuditTrail
    from app.config import ARTIFACTS as ARTIFACTS_ROOT
    run_dir = os.path.join(ARTIFACTS_ROOT, "runs", run_id)
    trail = AuditTrail(run_dir, run_id)
    if not os.path.isfile(os.path.join(run_dir, "audit.jsonl")):
        raise HTTPException(status_code=404, detail="No audit trail for this run")
    result = trail.verify()
    return {"run_id": run_id, "file": "audit.jsonl", "verified": result["ok"],
            "rows": result["rows"], "detail": result["detail"], "head": result["head"],
            "complete": result["complete"], "entries": trail.read() if result["ok"] else []}


@app.get("/api/library/health")
async def library_health():
    """What is on disk versus what the catalog, database and recorder know about.

    Read-only scan: the Record tab's tree shows the same numbers and only calls
    the rescue below when the operator asks for it.
    """
    try:
        return await asyncio.to_thread(library_store.library_health)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Library scan failed: {redact(exc)}") from exc


@app.post("/api/library/rescue")
async def library_rescue(body: dict | None = None):
    """Bring recordings that fell out of the library view back into it.

    ``{"apply": false}`` returns the scan only, which is what the dashboard does
    first so nothing is written before the operator sees what would change.
    """
    payload = body or {}
    apply_changes = bool(payload.get("apply", True))
    publish = bool(payload.get("publish", False))
    try:
        return await asyncio.to_thread(library_store.rescue_library, apply=apply_changes, publish=publish)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Library rescue failed: {redact(exc)}") from exc


@app.get("/api/library")
async def library_status():
    info = await asyncio.to_thread(library_store.status)
    info["remote_verification"] = await asyncio.to_thread(library_store.remote_library_status)
    if info["publish_enabled"] and not info["remote_verification"].get("synced"):
        schedule_publish_retry()
    return info


@app.post("/api/library/publish")
def library_publish(message: str | None = None):
    """Push the library now, by git or by the GitHub API, and verify it landed."""
    try:
        result = library_store.push_current_branch(
            (message or "Manual push library").strip()[:200] or "Manual push library"
        )
        status = library_store.status()
        status["pushed"] = result
        status["remote_verification"] = library_store.remote_library_status()
        status.update(library_store.publish_outcome(bool(result)))
        if status["retry_scheduled"]:
            schedule_publish_retry()
        return status
    except LibraryError as exc:
        raise _library_http(exc) from exc


@app.get("/api/library/publish/plan")
async def library_publish_plan():
    """What the next push would change, without pushing anything.

    In API mode this compares the local library with the remote tree, so the
    dashboard can show "3 files to publish" before the operator commits to it.
    """
    mode = library_store.publish_mode()
    if mode == "disabled":
        return {"available": False, "mode": mode,
                "reason": library_store.publish_disabled_reason()}
    if mode == "api":
        from app import github_api
        collected = await asyncio.to_thread(github_api.collect_local_files, library_store.library_dir())
        try:
            client = github_api.GitHubClient()
            head = await asyncio.to_thread(client.head_sha)
            remote = await asyncio.to_thread(client.tree, head) if head else {}
        except github_api.GitHubAPIError as exc:
            return {"available": False, "mode": mode, "error": str(exc),
                    "files": len(collected["files"]), "bytes": collected["bytes"],
                    "skipped": collected["skipped"],
                    "reason": f"Could not read the remote branch: {exc}"}
        diff = github_api.plan(collected["files"], remote)
        return {
            "available": True, "mode": mode, "slug": client.slug, "branch": client.branch,
            "remote_sha": head, "files": len(collected["files"]), "bytes": collected["bytes"],
            "skipped": collected["skipped"], **diff,
        }
    verification = await asyncio.to_thread(library_store.remote_library_status)
    return {"available": True, "mode": mode, "branch": verification.get("branch"),
            "remote_sha": verification.get("remote_sha"),
            "synced": verification.get("synced"), "state": verification.get("state"),
            "reason": verification.get("reason"), "dirty": verification.get("dirty")}


@app.get("/api/github/access")
async def github_access(force: bool = False):
    """What the configured token may actually do to the repository.

    One read of ``GET /repos/{owner}/{name}``, on demand, so an operator looking
    at a 403 can confirm in a second whether the token is read-only, cannot see
    the repository, or is rejected — instead of reading a retry countdown and
    waiting for the next save. Cached briefly; `?force=1` re-checks after the
    token has been rotated.
    """
    from app import github_api
    try:
        report = await asyncio.to_thread(github_api.access_report, None, bool(force))
    except Exception as exc:  # never turn a diagnostic into a 500 the UI cannot read
        raise HTTPException(status_code=502, detail=redact(exc)) from exc
    report["checked_at"] = time.time()
    return report


@app.get("/api/library/fast")
def library_fast():
    """Super fast library status from catalog for requirement 7."""
    try:
        start = time.time()
        catalog = library_store._read_catalog_fast()
        if catalog:
            elapsed = time.time() - start
            # repo_ref() and publish_mode() are two local git calls and an env
            # read. status() walks every project, which is exactly what a "fast"
            # endpoint must not do, and the dashboard polls this one.
            ref = library_store.repo_ref()
            mode = library_store.publish_mode()
            return JSONResponse(
                content={
                    "source": "repository",
                    "fast": True,
                    "projects": catalog.get("projects") or [],
                    "load_time": f"{elapsed:.3f}s",
                    "branch": ref.get("branch"),
                    "slug": ref.get("slug"),
                    "repository_url": ref.get("repository_url"),
                    "publish_mode": mode,
                    "publish_enabled": mode != "disabled",
                    "publish_disabled_reason": library_store.publish_disabled_reason(),
                },
                headers={"X-Load-Time": f"{elapsed:.3f}s", "X-Source": "catalog-fast"}
            )
        # Fallback
        return library_store.status()
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/sync/github")
def sync_github():
    """Push and verify the library against GitHub, by checkout or by API."""
    mode = library_store.publish_mode()
    if mode == "disabled":
        # Not an error the caller can retry away: say exactly what is missing.
        raise HTTPException(status_code=503, detail=library_store.publish_disabled_reason())
    try:
        pushed = library_store.push_current_branch("Sync library")
        verification = library_store.remote_library_status()
        outcome = library_store.publish_outcome(bool(pushed))
        synced = bool(verification.get("synced"))
        return {
            "ok": synced,
            "pushed": pushed,
            "mode": mode,
            "branch": outcome.get("publish_branch") or verification.get("branch"),
            "repository_url": f"https://github.com/{verification.get('slug')}" if verification.get("slug")
                              else library_store.status().get("repository_url"),
            "commit": (library_store.last_api_push() or {}).get("commit"),
            "verification": verification,
            "publish_message": outcome["publish_message"],
            "message": (
                f"Repository push verified on {outcome.get('publish_branch') or 'the branch'} "
                f"({'git push' if mode == 'checkout' else 'GitHub API'})."
                if synced else outcome["publish_message"]
            ),
            "retry_scheduled": outcome["retry_scheduled"],
            "immediate": True,
        }
    except LibraryError as exc:
        raise _library_http(exc) from exc


@app.get("/api/sync/github")
def get_sync():
    """Download the artifact tree, streamed from disk.

    This used to build the whole archive in a BytesIO and return `buf.read()`,
    so a single request could hold every screenshot and video the service has
    ever produced in RAM. That is a one-request OOM. Build to a temp file and
    stream it, and refuse to grow past a cap.
    """
    handle = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    path = handle.name
    total = 0
    try:
        with zipfile.ZipFile(handle, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for root, _, files in os.walk(ARTIFACTS):
                for name in files:
                    full = os.path.join(root, name)
                    try:
                        size = os.path.getsize(full)
                    except OSError:
                        continue
                    if total + size > guardrails.MAX_ZIP_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail=(
                                f"Artifact export would exceed "
                                f"{guardrails.MAX_ZIP_BYTES // (1024 * 1024)}MB. "
                                "Download a single run instead."
                            ),
                        )
                    total += size
                    archive.write(full, os.path.relpath(full, ARTIFACTS))
    except HTTPException:
        handle.close()
        os.unlink(path)
        raise
    except Exception as exc:
        handle.close()
        os.unlink(path)
        raise HTTPException(status_code=500, detail=f"Could not build the export: {redact(exc)}") from exc
    handle.close()
    return FileResponse(path, media_type="application/zip", filename="testforge-artifacts.zip",
                        background=BackgroundTask(os.unlink, path))


@app.websocket("/ws/record/{rid}")
async def ws_rec(ws: WebSocket, rid: str):
    await ws.accept()
    if open_session is None:
        await ws.send_json({"type": "error", "message": f"Recorder is unavailable: {RECORDER_ERROR}"})
        await ws.close()
        return
    rec = library_store.get_recording(rid)
    if rec is None:
        if not library_store.materialize_recording(rid):
            await ws.send_json({"type": "error", "message": "Recording not found"})
            await ws.close()
            return
    else:
        library_store.materialize_recording(rid)
    with SessionLocal() as db:
        recording = db.get(Recording, rid)
        if recording is None:
            await ws.send_json({"type": "error", "message": "Recording not found"})
            await ws.close()
            return
        start_url = recording.start_url
        seq = max((step.order for step in recording.steps), default=0)
    session = await open_session(rid, start_url, seq)

    async def listener(payload):
        await ws.send_json(payload)

    session.add_listener(listener)
    try:
        if session.latest_jpeg:
            await ws.send_json({
                "type": "frame",
                "data": base64.b64encode(session.latest_jpeg).decode("ascii"),
            })
        if session.error:
            await ws.send_json({"type": "error", "message": session.error})
        while True:
            message = await ws.receive_json()
            if message.get("type") == "stop":
                break
            await session.handle_input(message)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        try:
            await ws.send_json({"type": "error", "message": redact(exc)})
        except Exception:
            pass
    finally:
        session.remove_listener(listener)
        if not session.listeners:
            await session.stop()
            try:
                saved = await asyncio.to_thread(library_store.export_recording, rid, publish=True)
                if saved and not saved.get("published"):
                    schedule_publish_retry()
            except Exception as e:
                print(f"WS SAVE FAILED {rid} {redact(e)}")


async def _forward_events(ws, queue):
    """Listen for disconnect even when no new run event arrives (no polling)."""
    async def sender():
        while True:
            await ws.send_json(await queue.get())

    async def receiver():
        while True:
            if (await ws.receive())["type"] == "websocket.disconnect":
                return

    tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _subscribe_events(key):
    if len(RUN_STREAMS.get(key, [])) >= 4 or sum(map(len, RUN_STREAMS.values())) >= 16:
        return None
    queue = asyncio.Queue(maxsize=min(8, guardrails.MAX_RUN_BUFFER_EVENTS))
    RUN_STREAMS.setdefault(key, []).append(queue)
    for event in guardrails.run_buffers.get(key)[-queue.maxsize:]:
        queue.put_nowait(event)
    return queue


@app.websocket("/ws/batches/{batch_id}")
async def ws_batch(ws: WebSocket, batch_id: str):
    """Live batch progress. Same bounded replay buffer as a single run."""
    await ws.accept()
    key = f"batch:{batch_id}"
    queue = _subscribe_events(key)
    if queue is None:
        await ws.close(code=1013)
        return
    try:
        await ws.send_json({"type": "batch", "batch_id": batch_id, "status": "connected",
                            "message": "Watching batch progress"})
        await _forward_events(ws, queue)
    except Exception:
        pass
    finally:
        queues = RUN_STREAMS.get(key)
        if queues is not None:
            try:
                queues.remove(queue)
            except ValueError:
                pass
            if not queues:
                RUN_STREAMS.pop(key, None)


@app.websocket("/ws/runs/{run_id}")
async def ws_run(ws: WebSocket, run_id: str):
    await ws.accept()
    queue = _subscribe_events(run_id)
    if queue is None:
        await ws.close(code=1013)
        return
    # Immediately send queued status so window displays (requirement 8)
    try:
        await ws.send_json({
            "type": "status", "status": "queued", "percent": 0,
            "message": "Connected - execution starting immediately",
            "display_window": RUN_WINDOWS.get(run_id, True),
        })
    except:
        pass
    try:
        await _forward_events(ws, queue)
    except Exception:
        pass
    finally:
        queues = RUN_STREAMS.get(run_id)
        if queues is not None:
            try:
                queues.remove(queue)
            except ValueError:
                pass
            if not queues:
                RUN_STREAMS.pop(run_id, None)


@app.get("/api/logs/source")
async def logs_source(branch: str | None = None):
    """Where to read harness logs, so the dashboard can fetch them from GitHub.

    Returns coordinates only. The logs themselves are fetched by the browser
    straight from raw.githubusercontent.com, which keeps them off this instance
    entirely - no disk read, no bandwidth, no memory.
    """
    ref = library_store.repo_ref()
    wanted = (branch or ref.get("branch") or "").strip()
    # Every slash-separated segment must start alphanumerically, so "../etc" and
    # friends cannot be smuggled into the raw.githubusercontent.com URL.
    safe_branch = re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*", wanted
    )
    if wanted and (not safe_branch or ".." in wanted):
        raise HTTPException(status_code=422, detail="Branch name is not valid")
    slug = ref.get("slug")
    if not slug:
        # No coordinates: say why, and offer what this instance does have. The tab
        # used to stop here, so a deployment without a checkout showed no logs at
        # all even when the harness had written reports to its own disk.
        local = await asyncio.to_thread(logs_local.source_report,
                                        "No git checkout here, so the committed log location is unknown.")
        return {
            "available": False,
            "reason": (
                "No git checkout here, so the committed log location is unknown. "
                "Set TF_GITHUB_REPO (with TF_GITHUB_BRANCH) to read the committed logs "
                "from GitHub, or mount a checkout."
            ),
            "slug": None,
            "branch": None,
            "base": None,
            "index": None,
            "via": None,
            "local": local,
            "fixes": [
                "TF_GITHUB_REPO=owner/name and TF_GITHUB_BRANCH=main - reads the committed logs from GitHub with no checkout",
                "mount or copy a git checkout above the library folder",
                "TF_LOGS_DIR=/path/to/logs - serve the harness reports stored on this instance",
            ],
        }
    base = f"https://raw.githubusercontent.com/{slug}/{wanted}"
    return {
        "available": True,
        "slug": slug,
        "branch": wanted,
        "base": base,
        "via": ref.get("via"),
        "repository_url": ref.get("repository_url"),
        "index": f"{base}/logs/index.md",
        "api": f"https://api.github.com/repos/{slug}/contents/logs?ref={wanted}",
        # The local reader stays available as a fallback: raw.githubusercontent.com
        # is blocked on some networks, and a branch that has not been pushed yet has
        # no committed logs to read.
        "local": {
            "available": await asyncio.to_thread(logs_local.available),
            "logs_dir": str(logs_local.logs_dir()),
            "endpoints": {"index": "/api/logs/local/index", "file": "/api/logs/local/{folder}/{name}"},
        },
        "note": "Fetched by your browser directly from GitHub. This service never reads or serves the logs.",
    }


@app.get("/api/logs/local/index")
def logs_local_index(limit: int | None = None):
    """Harness reports stored on this instance.

    Only used when the GitHub coordinates are unavailable or unreachable. Bounded
    by TF_MAX_LOG_INDEX_ROWS and cached, so the Logs tab cannot be turned into a
    directory walk on every poll.
    """
    if limit is not None and not str(limit).isdigit():
        raise HTTPException(status_code=422, detail="limit must be a positive number")
    return logs_local.index(limit=int(limit) if limit else None)


@app.get("/api/logs/local/{folder}/{name}")
def logs_local_file(folder: str, name: str, tail: int | None = None):
    """The tail of one local log file, capped at TF_MAX_LOG_FILE_BYTES."""
    result = logs_local.read(folder, name, max_bytes=tail)
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("error") or "Log file not found")
    return result


@app.get("/api/logs/local/{folder}")
def logs_local_folder(folder: str):
    """Which log files a local harness run has."""
    files = logs_local.files_in(folder)
    if not files:
        raise HTTPException(status_code=404, detail="No log files found for this run")
    return {"folder": folder, "files": files, "logs_dir": str(logs_local.logs_dir())}


@app.post("/api/ai/rephrase")
async def ai_rephrase(body: dict):
    text = (body.get("text") or "").strip()
    if not text:
        return {"rephrased": ""}
    cleaned = " ".join(text.split())
    if cleaned and cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]
    if cleaned and cleaned[-1] not in ".!?":
        cleaned += "."
    return {"rephrased": cleaned}


# --- In-app deployment guide ------------------------------------------------
#
# The dashboard's Azure tab renders docs/azure-devops-deployment-guide.md so an
# end user can follow the deployment from inside the app. This is one static
# file, so the endpoint is a size-capped, mtime-cached file read - the same
# guardrail shape as the local log reader, minus the directory walk.

DOCS_GUIDE_MAX_BYTES = 512 * 1024
_GUIDE_CACHE: dict = {}


def _guide_path() -> str:
    """docs/ sits next to the app package, in a checkout and in the image."""
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "docs", "azure-devops-deployment-guide.md",
    )


@app.get("/api/docs/azure-guide")
def azure_deployment_guide():
    """The Azure deployment guide as markdown, for the dashboard's Azure tab."""
    path = _guide_path()
    try:
        stat = os.stat(path)
    except OSError:
        raise HTTPException(
            status_code=404,
            detail="docs/azure-devops-deployment-guide.md is not part of this deployment. "
                   "Read the guide in the repository instead: "
                   "https://github.com/Raheelatta1984/testforge/blob/main/docs/azure-devops-deployment-guide.md",
        )
    cached = _GUIDE_CACHE.get("payload")
    if cached and _GUIDE_CACHE.get("mtime") == stat.st_mtime and _GUIDE_CACHE.get("size") == stat.st_size:
        return cached
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        markdown = handle.read(DOCS_GUIDE_MAX_BYTES)
    payload = {
        "source": "docs/azure-devops-deployment-guide.md",
        "bytes": stat.st_size,
        "truncated": stat.st_size > DOCS_GUIDE_MAX_BYTES,
        "markdown": markdown,
    }
    _GUIDE_CACHE["payload"] = payload
    _GUIDE_CACHE["mtime"] = stat.st_mtime
    _GUIDE_CACHE["size"] = stat.st_size
    return payload


from app.import_routes import router as import_router
app.include_router(import_router)
from app.scenario_routes import router as scenario_router
app.include_router(scenario_router)
from app.report_routes import router as report_router
app.include_router(report_router)
from app.roadmap_routes import router as roadmap_router
app.include_router(roadmap_router)
from app.settings_routes import router as settings_router
app.include_router(settings_router)
# Dev & Deploy kit: the development, SQL-on-Azure and CI/CD guides plus the AI
# prompt library, served as markdown and as downloads.
from app.dev_kit import router as dev_kit_router
app.include_router(dev_kit_router)
# Install a custom desktop application on the Windows target before recording it.
from app.desktop_install import router as desktop_install_router
app.include_router(desktop_install_router)
# QA agent hub: requirement review, test design, API contract, code review,
# failure triage, flaky analysis, defect drafting, regression selection and
# release summary. Stateless; reads run history, never starts a browser.
from app.qa_agents import router as qa_agents_router
app.include_router(qa_agents_router)
# Market position: the self-auditing capability comparison, plus the artefacts
# (HTML/Markdown) an audience can read without this server.
from app.market_routes import router as market_router
app.include_router(market_router)
# Engineering intelligence: reuse-first step resolution, impact/blast radius,
# zero-LLM black-box discovery and JUnit/JSON CI results.
from app.intel_routes import router as intel_router
app.include_router(intel_router)
# Visual baselines: deterministic, bounded pixel diff against a promoted
# baseline. Compares the step evidence a run already captured; starts nothing.
from app.visual_routes import router as visual_router
app.include_router(visual_router)
# Accessibility: the WCAG A/AA subset over a black-box URL, persisted per scan.
from app.accessibility_routes import router as accessibility_router
app.include_router(accessibility_router)
# Devices: the emulation catalogue and deterministic per-device runs.
from app.devices_routes import router as devices_router
app.include_router(devices_router)

static_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
app.mount("/", StaticFiles(directory=static_path, html=True), name="static")
