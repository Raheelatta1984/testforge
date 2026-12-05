"""Isolate unit tests from the developer's database before the app imports."""

import os
import tempfile


def ensure_test_env() -> str:
    """Point DATABASE_URL and TF_ARTIFACTS at a throwaway directory.

    Must run before `app.config` is imported. A second call is a no-op so the
    harness and the unit module can both invoke it.
    """
    if os.environ.get("TF_TEST_ENV") == "1" and os.environ.get("TF_TEST_ROOT"):
        return os.environ["TF_TEST_ROOT"]
    root = tempfile.mkdtemp(prefix="tf-unit-")
    os.environ["TF_TEST_ENV"] = "1"
    os.environ["TF_TEST_ROOT"] = root
    os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(root, "unit.db")
    os.environ["TF_ARTIFACTS"] = os.path.join(root, "artifacts")
    os.environ["TF_LIBRARY_DIR"] = os.path.join(root, "library")
    os.environ["TF_LIBRARY_PUBLISH"] = "0"
    os.environ["TF_REPORTS_GITHUB"] = "0"
    os.environ["TF_ACCESS_TOKEN"] = ""
    # Public-demo switches stay OFF unless a test sets them explicitly, so a
    # developer's shell exporting them cannot change suite behaviour.
    os.environ["TF_DEMO_MODE"] = ""
    os.environ["TF_DEMO_SESSION_MINUTES"] = ""
    os.environ["TF_DEMO_COOLDOWN_MINUTES"] = ""
    os.environ.setdefault("PORT", "8765")
    os.makedirs(os.environ["TF_ARTIFACTS"], exist_ok=True)
    return root
