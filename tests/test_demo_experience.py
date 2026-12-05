"""Public demo experience: an empty library, a bootstrap project, quick inputs.

The demo instance points ``TF_LIBRARY_DIR`` at an empty directory and
``DATABASE_URL`` at its own SQLite file (see render.demo.yaml), so no shipped
projects or recordings are visible and everything a visitor creates belongs to
their session only. These tests pin the API behaviour the quick screens rely
on: empty listings, one-call project bootstrap, global variables/parameters
and recording-level input defaults.
"""
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from tests.bootstrap import ensure_test_env
ensure_test_env()
from fastapi.testclient import TestClient

from app.main import app
from app import library_store


class DemoQuickExperienceTests(unittest.TestCase):
    def setUp(self):
        self.fresh_library = tempfile.mkdtemp(prefix="tf-demo-lib-")
        # The project/catalog caches are keyed by mtime only, so a directory
        # switch inside a test must not inherit rows cached a moment ago.
        library_store._CACHE["projects"] = None
        library_store._CACHE["catalog_data"] = None
        library_store._CACHE["catalog_mtime"] = 0
        library_store._CACHE["catalog_ts"] = 0

    def tearDown(self):
        library_store._CACHE["projects"] = None
        library_store._CACHE["catalog_data"] = None
        library_store._CACHE["catalog_mtime"] = 0
        library_store._CACHE["catalog_ts"] = 0
        shutil.rmtree(self.fresh_library, ignore_errors=True)

    def test_UT_DEMO_01_fresh_library_lists_nothing_until_the_visitor_creates(self):
        with patch.dict(os.environ, {"TF_LIBRARY_DIR": self.fresh_library,
                                     "TF_ACCESS_TOKEN": "", "TF_DEMO_MODE": "1"}):
            with TestClient(app) as client:
                # The demo boots empty: no shipped projects, no recordings.
                self.assertEqual(client.get("/api/projects").json(), [])
                self.assertEqual(client.get("/api/library/recordings").json(), [])
                # The quick screens bootstrap exactly one project on first load.
                created = client.post("/api/projects", json={"name": "Demo Playground",
                                                             "base_url": ""})
                self.assertEqual(created.status_code, 201, created.text)
                project_id = created.json()["id"]
                try:
                    rows = client.get("/api/projects").json()
                    self.assertEqual([row["name"] for row in rows], ["Demo Playground"])
                    # Quick input: global scope lands in the project variables.
                    saved = client.post("/api/variables", json={
                        "project_id": project_id, "name": "demo_user",
                        "value": "alice", "category": "General"})
                    self.assertEqual(saved.status_code, 201, saved.text)
                    listed = client.get(f"/api/variables?project_id={project_id}").json()
                    self.assertEqual([(v["name"], v["value"]) for v in listed],
                                     [("demo_user", "alice")])
                finally:
                    # Leave the shared test database as it was found.
                    with library_store.LOCK:
                        library_store._discard_project(project_id)


if __name__ == "__main__":
    unittest.main()
