"""Dev Lead Q&A discovery tab: catalogue, transcript matching and storage.

The catalogue must cover the QE's TestComplete way of working (recording /
project / global scopes, old+new globals, quotation capture reused in
D365, element-based browser recording vs X/Y) plus the non-technical
programme questions. Transcript imports must match spoken questions to the
stored catalogue, refine the following answer, create genuinely new
questions, and never overwrite an earlier answer silently.
"""
import unittest

from tests.bootstrap import ensure_test_env
ensure_test_env()

from fastapi.testclient import TestClient

from app import discovery
from app.db import DiscoveryQuestion, DiscoveryTranscript, SessionLocal
from app.main import app


def _wipe():
    with SessionLocal() as db:
        db.query(DiscoveryTranscript).delete()
        db.query(DiscoveryQuestion).delete()
        db.commit()


class DiscoveryCatalogue(unittest.TestCase):
    def test_DISC_01_catalogue_shape_and_coverage(self):
        codes = [item["code"] for item in discovery.CATALOGUE]
        self.assertEqual(len(codes), len(set(codes)), "catalogue codes must be unique")
        self.assertGreaterEqual(len(codes), 30)
        categories = {item["category"] for item in discovery.CATALOGUE}
        for expected in ("Variables & parameters", "Recording & locators",
                         "Execution suites", "Desktop solution",
                         "Data, ERP & D365", "Reporting & CI",
                         "Programme & non-technical"):
            self.assertIn(expected, categories)
        for item in discovery.CATALOGUE:
            with self.subTest(code=item["code"]):
                for field in ("question", "why_ask", "expected_answer",
                              "current_behavior", "testforge_today", "keywords"):
                    self.assertTrue(item[field], f"{item['code']} missing {field}")
                self.assertIn(item["priority"], discovery.PRIORITIES)

    def test_DISC_02_the_qes_own_examples_are_in_the_catalogue(self):
        """Global old/new values, quotation->D365 reuse and DOM-vs-XY must all
        be askable questions, because they are the reason for the meeting."""
        by_code = {item["code"]: item for item in discovery.CATALOGUE}
        self.assertIn("previous value", by_code["VAR-02"]["question"].lower())
        self.assertIn("quotation", by_code["VAR-03"]["current_behavior"].lower())
        self.assertIn("365", by_code["DATA-01"]["current_behavior"])
        self.assertIn("x/y", by_code["REC-01"]["question"].lower())
        self.assertIn("not x/y", by_code["REC-01"]["current_behavior"].lower()
                      .replace("not X/Y", "not x/y"))


class DiscoveryMatcher(unittest.TestCase):
    def test_DISC_03_spoken_questions_match_their_catalogue_entries(self):
        questions = [{"id": item["code"], "code": item["code"],
                      "question": item["question"], "tags": " ".join(item["keywords"])}
                     for item in discovery.CATALOGUE]
        cases = {
            "VAR-02": "When execution replaces a global value do we keep the previous old value for reference?",
            "VAR-03": "Can one recording save the generated quotation number and a later recording reuse it to filter in D365?",
            "REC-01": "Does browser recording capture the page element or just the X and Y coordinates of the click?",
            "PROG-01": "Why build this in house instead of paying TestComplete licences per seat?",
            "DESK-01": "Which desktop apps do we need, WinForms or WPF C++?",
        }
        for code, spoken in cases.items():
            with self.subTest(code=code):
                item, score = discovery.best_match(spoken, questions)
                self.assertIsNotNone(item, f"no match for {code!r} case")
                self.assertEqual(item["code"], code)
                self.assertGreaterEqual(score, discovery.MATCH_THRESHOLD)

    def test_DISC_04_unrelated_question_does_not_match(self):
        questions = [{"id": item["code"], "code": item["code"],
                      "question": item["question"], "tags": " ".join(item["keywords"])}
                     for item in discovery.CATALOGUE]
        item, _score = discovery.best_match(
            "Should the office coffee machine on floor three be replaced before March?", questions)
        self.assertIsNone(item)

    def test_DISC_05_segmentation_handles_qa_markers_speakers_and_timestamps(self):
        qa = discovery.segment_transcript(
            "Q: Do we keep the previous global value?\n"
            "A: Yes, current and previous are both stored.\n")
        self.assertEqual(len(qa), 1)
        self.assertIn("previous global", qa[0]["question"])
        self.assertIn("both stored", qa[0]["answer"])

        speakers = discovery.segment_transcript(
            "QE: Does recording use the element or coordinates?\n"
            "Dev Lead: The page element, coordinates are only a fallback.\n")
        self.assertEqual(len(speakers), 1)
        self.assertEqual(speakers[0]["speaker_q"], "QE")
        self.assertEqual(speakers[0]["speaker_a"], "Dev Lead")

        stamped = discovery.segment_transcript(
            "[00:12] Asha: Can a later recording reuse the quotation number?\n"
            "[00:20] Ben: Yes, it is saved as a global variable.\n")
        self.assertEqual(len(stamped), 1)
        self.assertIn("quotation", stamped[0]["question"])

    def test_DISC_06_refine_answer_tidies_without_inventing(self):
        refined = discovery.refine_answer("  yeah,   the previous value is  kept. ")
        self.assertEqual(refined, "The previous value is kept.")
        self.assertEqual(discovery.refine_answer(""), "")
        self.assertEqual(discovery.answer_flags("We decided this is too expensive, risk remains."),
                         ["decision", "risk", "cost"])


class DiscoveryApi(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.client.__enter__()
        _wipe()

    def tearDown(self):
        _wipe()
        self.client.__exit__(None, None, None)

    def _by_code(self, code):
        rows = self.client.get("/api/discovery/questions").json()["questions"]
        return next((r for r in rows if r["code"] == code), None)

    def test_DISC_07_questions_seed_once_and_stats_are_served(self):
        first = self.client.post("/api/discovery/seed").json()
        second = self.client.post("/api/discovery/seed").json()
        self.assertEqual(first["seeded"], len(discovery.CATALOGUE))
        self.assertEqual(second["seeded"], 0)
        stats = self.client.get("/api/discovery/stats").json()
        self.assertEqual(stats["total"], len(discovery.CATALOGUE))
        self.assertEqual(stats["by_status"].get("not-asked"), len(discovery.CATALOGUE))
        listed = self.client.get("/api/discovery/questions?status=answered").json()
        self.assertEqual(listed["questions"], [])
        self.assertIn("VAR-02", {q["code"] for q in
                                 self.client.get("/api/discovery/questions").json()["questions"]})

    def test_DISC_08_transcript_import_matches_refines_and_keeps_history(self):
        transcript = (
            "QE: When execution replaces a global value do we keep the previous old value for reference?\n"
            "Dev Lead: Yes, we will keep current and previous values with the run that changed it, agreed.\n"
            "QE: Does browser recording capture the page element or just X and Y coordinates?\n"
            "Dev Lead: The element from the page, coordinates only as a last resort fallback.\n"
        )
        result = self.client.post("/api/discovery/transcripts", json={
            "title": "Discovery meeting 1", "transcript": transcript}).json()
        self.assertEqual(result["matched_count"], 2)
        self.assertEqual(result["created_count"], 0)
        codes = {m["code"] for m in result["matched"]}
        self.assertEqual(codes, {"VAR-02", "REC-01"})

        var02 = self._by_code("VAR-02")
        self.assertEqual(var02["status"], "answered")
        self.assertIn("previous", var02["refined_answer"].lower())
        self.assertEqual(len(var02["history"]), 1)

        again = self.client.post("/api/discovery/transcripts", json={
            "title": "Discovery meeting 2",
            "transcript": ("Q: When execution replaces a global value do we keep the previous old value?\n"
                           "A: Confirmed, and restore previous is a single click.\n")}).json()
        self.assertEqual(again["matched_count"], 1)
        var02 = self._by_code("VAR-02")
        self.assertEqual(len(var02["history"]), 2, "second answer appends, never overwrites")
        self.assertIn("restore previous", var02["refined_answer"].lower())

        imports = self.client.get("/api/discovery/transcripts").json()["transcripts"]
        self.assertEqual(len(imports), 2)
        raw = self.client.get(f"/api/discovery/transcripts/{imports[0]['id']}").json()
        self.assertIn("Dev Lead: Yes", raw["raw_text"])

    def test_DISC_09_novel_question_becomes_a_new_catalogue_entry(self):
        result = self.client.post("/api/discovery/transcripts", json={
            "title": "Side topics",
            "transcript": (
                "QE: Should the quotation PDF template include our Sydney office ABN footer?\n"
                "Dev Lead: Good catch, we will check the template requirement with finance.\n"
            )}).json()
        self.assertEqual(result["created_count"], 1)
        created = result["created"][0]
        self.assertTrue(created["code"].startswith("TR-"))
        stored = self._by_code(created["code"])
        self.assertEqual(stored["source"], "transcript")
        self.assertEqual(stored["status"], "answered")
        self.assertIn("finance", stored["refined_answer"].lower())

    def test_DISC_10_manual_crud_and_validation(self):
        self.client.post("/api/discovery/seed")
        bad = self.client.post("/api/discovery/questions", json={"question": "  "})
        self.assertEqual(bad.status_code, 400)

        created = self.client.post("/api/discovery/questions", json={
            "question": "Who approves a new global variable name?",
            "category": "Variables & parameters", "priority": "nice"}).json()
        self.assertEqual(created["code"], "MAN-01")

        patched = self.client.patch(f"/api/discovery/questions/{created['id']}", json={
            "refined_answer": "The QE lead approves names each Friday."}).json()
        self.assertEqual(patched["status"], "answered")
        self.assertEqual(len(patched["history"]), 1)

        missing = self.client.patch("/api/discovery/questions/nope", json={"status": "answered"})
        self.assertEqual(missing.status_code, 404)
        bad_status = self.client.patch(f"/api/discovery/questions/{created['id']}",
                                       json={"status": "done-ish"})
        self.assertEqual(bad_status.status_code, 400)

        deleted = self.client.delete(f"/api/discovery/questions/{created['id']}")
        self.assertEqual(deleted.status_code, 200)
        self.assertIsNone(self._by_code("MAN-01"))

        empty = self.client.post("/api/discovery/transcripts",
                                 json={"title": "x", "transcript": "   "})
        self.assertEqual(empty.status_code, 400)

    def test_DISC_11_exports_carry_the_catalogue_and_answers(self):
        self.client.post("/api/discovery/transcripts", json={
            "title": "Export check",
            "transcript": ("Q: When execution replaces a global value do we keep the previous old value?\n"
                           "A: Yes, both values are stored.\n")}).json()
        md = self.client.get("/api/discovery/export?format=md")
        self.assertEqual(md.status_code, 200)
        self.assertIn("VAR-02", md.text)
        self.assertIn("both values are stored", md.text)
        self.assertIn("TestComplete today", md.text)

        csv_response = self.client.get("/api/discovery/export?format=csv")
        self.assertEqual(csv_response.status_code, 200)
        self.assertTrue(csv_response.text.startswith("code,category,"))
        self.assertIn("REC-01", csv_response.text)

        bad_format = self.client.get("/api/discovery/export?format=pdf")
        self.assertEqual(bad_format.status_code, 400)

    def test_DISC_12_dashboard_tab_is_wired(self):
        page = open_builtin_static()
        self.assertIn("/discovery-components.js", page)
        self.assertIn('"discovery"', page)
        self.assertIn("DiscoveryTab", page)


def open_builtin_static() -> str:
    from pathlib import Path
    return (Path(__file__).resolve().parent.parent / "app" / "static" / "index.html").read_text(encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
