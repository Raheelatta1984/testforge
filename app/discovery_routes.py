"""HTTP surface for the Dev Lead Q&A discovery tab.

    GET    /api/discovery/questions        catalogue + stored answers (auto-seeds)
    POST   /api/discovery/questions        add a question by hand
    PATCH  /api/discovery/questions/{id}   save an answer / expected text / status
    DELETE /api/discovery/questions/{id}
    POST   /api/discovery/seed             insert any missing catalogue questions
    POST   /api/discovery/transcripts      paste a meeting transcript: match answers
                                           to questions, create new ones, persist all
    GET    /api/discovery/transcripts      import history (without raw text)
    GET    /api/discovery/transcripts/{id} one import with its raw transcript
    GET    /api/discovery/stats
    GET    /api/discovery/export?format=md|csv

Everything persists in the application database (the ``DATABASE_URL`` store —
SQLite locally, PostgreSQL such as Supabase in hosted deployments), so the
catalogue, the dev lead's answers and every transcript survive restarts and
can be explained to anyone later: what was asked, what was answered, and how
the refined answer compares with TestComplete today and with what this tool
already does.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy.exc import IntegrityError

from app import discovery
from app.db import DiscoveryQuestion, DiscoveryTranscript, SessionLocal

router = APIRouter()

MAX_TRANSCRIPT_CHARS = 200_000
MAX_QUESTION_CHARS = 2_000


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def question_dict(row: DiscoveryQuestion) -> dict:
    return {
        "id": row.id, "code": row.code, "category": row.category,
        "question": row.question, "why_ask": row.why_ask or "",
        "expected_answer": row.expected_answer or "",
        "current_behavior": row.current_behavior or "",
        "testforge_today": row.testforge_today or "",
        "devlead_answer": row.devlead_answer or "",
        "refined_answer": row.refined_answer or "",
        "status": row.status, "priority": row.priority,
        "tags": row.tags or "", "source": row.source,
        "history": row.history or [],
        "created_at": _iso(row.created_at), "updated_at": _iso(row.updated_at),
    }


def seed_catalogue(db) -> int:
    """Insert catalogue questions that are not stored yet. Idempotent."""
    existing = {row.code: row for row in db.query(DiscoveryQuestion).all()}
    added = 0
    for item in discovery.CATALOGUE:
        code = item["code"]
        if code in existing:
            # Refresh curated simple-question wording on existing installations,
            # while leaving all answers, status, and history untouched.
            if code.startswith("SIMPLE-"):
                row = existing[code]
                row.category = item["category"]
                row.question = item["question"]
                row.why_ask = item["why_ask"]
                row.expected_answer = item["expected_answer"]
                row.current_behavior = item["current_behavior"]
                row.testforge_today = item["testforge_today"]
                row.priority = item["priority"]
                row.tags = " ".join(item["keywords"])
            continue
        db.add(DiscoveryQuestion(
            code=code, category=item["category"], question=item["question"],
            why_ask=item["why_ask"], expected_answer=item["expected_answer"],
            current_behavior=item["current_behavior"],
            testforge_today=item["testforge_today"],
            status="not-asked", priority=item["priority"],
            tags=" ".join(item["keywords"]), source="catalogue", history=[],
        ))
        added += 1
    try:
        db.commit()
    except IntegrityError:
        # Two first-load requests (for example questions + stats in parallel)
        # can both observe a missing catalogue row and try to seed it. The
        # unique code index correctly rejects the loser; recover only when the
        # competing transaction has populated the complete catalogue.
        db.rollback()
        present = {code for (code,) in db.query(DiscoveryQuestion.code).all()}
        expected = {item["code"] for item in discovery.CATALOGUE}
        if not expected.issubset(present):
            raise
        return 0
    return added


def _ensure_seeded(db) -> None:
    # Also add newly introduced catalogue items to existing installations.
    seed_catalogue(db)


def _next_transcript_code(db) -> str:
    count = db.query(DiscoveryQuestion).filter(
        DiscoveryQuestion.code.like("TR-%")).count()
    while True:
        count += 1
        code = f"TR-{count:02d}"
        if not db.query(DiscoveryQuestion).filter(DiscoveryQuestion.code == code).first():
            return code


async def _body(request: Request) -> dict:
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(400, "Send the request as a JSON object.") from None
    if not isinstance(payload, dict):
        raise HTTPException(400, "Send the request as a JSON object.")
    return payload


def _text(body: dict, field: str, limit: int) -> str:
    value = str(body.get(field) or "").strip()
    if len(value) > limit:
        raise HTTPException(400, f"{field} is too long (max {limit} characters).")
    return value


@router.get("/api/discovery/stats")
def discovery_stats():
    with SessionLocal() as db:
        _ensure_seeded(db)
        rows = db.query(DiscoveryQuestion).all()
        by_status: dict = {}
        by_category: dict = {}
        for row in rows:
            by_status[row.status] = by_status.get(row.status, 0) + 1
            by_category[row.category] = by_category.get(row.category, 0) + 1
        return {
            "total": len(rows),
            "answered": by_status.get("answered", 0),
            "asked": by_status.get("asked", 0),
            "not_asked": by_status.get("not-asked", 0),
            "from_transcripts": sum(1 for r in rows if r.source == "transcript"),
            "transcripts": db.query(DiscoveryTranscript).count(),
            "by_status": by_status,
            "by_category": by_category,
            "categories": discovery.CATEGORIES,
            "statuses": discovery.STATUSES,
            "priorities": discovery.PRIORITIES,
        }


@router.get("/api/discovery/questions")
def list_questions(category: str | None = None, status: str | None = None,
                   priority: str | None = None, q: str | None = None):
    with SessionLocal() as db:
        _ensure_seeded(db)
        query = db.query(DiscoveryQuestion)
        if category:
            query = query.filter(DiscoveryQuestion.category == category)
        if status:
            query = query.filter(DiscoveryQuestion.status == status)
        if priority:
            query = query.filter(DiscoveryQuestion.priority == priority)
        rows = query.order_by(DiscoveryQuestion.category, DiscoveryQuestion.code).all()
        if q:
            needle = q.lower()
            rows = [r for r in rows if needle in r.question.lower()
                    or needle in (r.tags or "").lower() or needle in (r.code or "").lower()]
        return {"questions": [question_dict(r) for r in rows]}


@router.post("/api/discovery/seed")
def seed_questions():
    with SessionLocal() as db:
        added = seed_catalogue(db)
        total = db.query(DiscoveryQuestion).count()
        return {"seeded": added, "total": total}


@router.post("/api/discovery/questions", status_code=201)
async def create_question(request: Request):
    body = await _body(request)
    question = _text(body, "question", MAX_QUESTION_CHARS)
    if not question:
        raise HTTPException(400, "Provide the question text.")
    category = _text(body, "category", 60) or "From transcript"
    priority = _text(body, "priority", 10) or "should"
    if priority not in discovery.PRIORITIES:
        raise HTTPException(400, f"priority must be one of {discovery.PRIORITIES}.")
    with SessionLocal() as db:
        _ensure_seeded(db)
        row = DiscoveryQuestion(
            code=_next_transcript_code(db) if category == "From transcript" else _next_manual_code(db),
            category=category, question=question,
            why_ask=_text(body, "why_ask", MAX_QUESTION_CHARS),
            expected_answer=_text(body, "expected_answer", MAX_QUESTION_CHARS),
            current_behavior=_text(body, "current_behavior", MAX_QUESTION_CHARS),
            testforge_today=_text(body, "testforge_today", MAX_QUESTION_CHARS),
            devlead_answer=_text(body, "devlead_answer", MAX_QUESTION_CHARS),
            refined_answer=_text(body, "refined_answer", MAX_QUESTION_CHARS),
            status="answered" if _text(body, "refined_answer", MAX_QUESTION_CHARS) else "not-asked",
            priority=priority, tags=_text(body, "tags", 300),
            source="manual", history=[],
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return question_dict(row)


def _next_manual_code(db) -> str:
    count = db.query(DiscoveryQuestion).filter(
        DiscoveryQuestion.code.like("MAN-%")).count()
    while True:
        count += 1
        code = f"MAN-{count:02d}"
        if not db.query(DiscoveryQuestion).filter(DiscoveryQuestion.code == code).first():
            return code


_EDITABLE = ("question", "why_ask", "expected_answer", "current_behavior",
             "testforge_today", "devlead_answer", "refined_answer", "tags")


@router.patch("/api/discovery/questions/{question_id}")
async def update_question(question_id: str, request: Request):
    body = await _body(request)
    with SessionLocal() as db:
        _ensure_seeded(db)
        row = db.query(DiscoveryQuestion).filter(DiscoveryQuestion.id == question_id).first()
        if row is None:
            raise HTTPException(404, "Unknown discovery question.")
        changed_answer = False
        for field in _EDITABLE:
            if field in body:
                value = _text(body, field, MAX_QUESTION_CHARS if field != "tags" else 300)
                if field == "question" and not value:
                    raise HTTPException(400, "The question text cannot be empty.")
                if getattr(row, field) != value:
                    setattr(row, field, value)
                    if field in ("devlead_answer", "refined_answer"):
                        changed_answer = True
        if "status" in body:
            status = _text(body, "status", 20)
            if status not in discovery.STATUSES:
                raise HTTPException(400, f"status must be one of {discovery.STATUSES}.")
            row.status = status
        elif changed_answer and (row.refined_answer or row.devlead_answer):
            row.status = "answered"
        if "priority" in body:
            priority = _text(body, "priority", 10)
            if priority not in discovery.PRIORITIES:
                raise HTTPException(400, f"priority must be one of {discovery.PRIORITIES}.")
            row.priority = priority
        if "category" in body:
            row.category = _text(body, "category", 60) or row.category
        if changed_answer:
            history = list(row.history or [])
            history.append({
                "at": _now().isoformat(), "source": "manual",
                "raw": row.devlead_answer or "", "refined": row.refined_answer or "",
            })
            row.history = history
        row.updated_at = _now()
        db.commit()
        db.refresh(row)
        return question_dict(row)


@router.delete("/api/discovery/questions/{question_id}")
def delete_question(question_id: str):
    with SessionLocal() as db:
        row = db.query(DiscoveryQuestion).filter(DiscoveryQuestion.id == question_id).first()
        if row is None:
            raise HTTPException(404, "Unknown discovery question.")
        db.delete(row)
        db.commit()
        return {"deleted": question_id}


@router.post("/api/discovery/transcripts", status_code=201)
async def import_transcript(request: Request):
    body = await _body(request)
    transcript = str(body.get("transcript") or "")
    if not transcript.strip():
        raise HTTPException(400, "Paste the meeting transcript first — the field is empty.")
    if len(transcript) > MAX_TRANSCRIPT_CHARS:
        raise HTTPException(400, f"Transcript is too long (max {MAX_TRANSCRIPT_CHARS} characters).")
    title = _text(body, "title", 200) or "Meeting transcript"

    with SessionLocal() as db:
        _ensure_seeded(db)
        stored = [question_dict(r) for r in db.query(DiscoveryQuestion).all()]
        analysis = discovery.analyse_transcript(transcript, stored)

        matched_summary = []
        for match in analysis["matches"]:
            row = db.query(DiscoveryQuestion).filter(
                DiscoveryQuestion.id == match["question_id"]).first()
            if row is None:
                continue
            history = list(row.history or [])
            history.append({
                "at": _now().isoformat(), "source": "transcript",
                "raw": match["answer"], "refined": match["refined"],
                "asked": match["asked"], "score": match["score"],
            })
            row.history = history
            if match["answer"]:
                row.devlead_answer = match["answer"]
            if match["refined"]:
                row.refined_answer = match["refined"]
            if match["answer"] or match["refined"]:
                row.status = "answered"
            elif row.status == "not-asked":
                row.status = "asked"
            row.updated_at = _now()
            matched_summary.append({
                "question_id": row.id, "code": row.code, "score": match["score"],
                "asked": match["asked"], "refined": match["refined"],
                "flags": match["flags"],
            })

        created_summary = []
        for entry in analysis["created"]:
            row = DiscoveryQuestion(
                code=_next_transcript_code(db), category=entry["category"],
                question=entry["question"],
                devlead_answer=entry["answer"], refined_answer=entry["refined"],
                status="answered" if entry["answer"] else "asked",
                priority="should", source="transcript",
                tags=" ".join(discovery.answer_flags(entry["answer"])),
                history=[{
                    "at": _now().isoformat(), "source": "transcript",
                    "raw": entry["answer"], "refined": entry["refined"],
                    "asked": entry["question"], "score": entry["score"],
                }],
            )
            db.add(row)
            db.flush()
            created_summary.append({
                "question_id": row.id, "code": row.code, "question": entry["question"],
                "category": entry["category"], "refined": entry["refined"],
                "flags": entry["flags"],
            })

        record = DiscoveryTranscript(
            title=title, raw_text=transcript,
            matched_count=len(matched_summary), created_count=len(created_summary),
            unmatched_count=len(analysis["unmatched"]),
            summary={"matches": matched_summary, "created": created_summary,
                     "unmatched": analysis["unmatched"]},
        )
        db.add(record)
        db.commit()
        db.refresh(record)
        return {
            "id": record.id, "title": record.title,
            "matched": matched_summary, "created": created_summary,
            "unmatched": analysis["unmatched"],
            "matched_count": len(matched_summary),
            "created_count": len(created_summary),
            "unmatched_count": len(analysis["unmatched"]),
            "segments": analysis["segments"],
            "created_at": _iso(record.created_at),
        }


@router.get("/api/discovery/transcripts")
def list_transcripts():
    with SessionLocal() as db:
        rows = db.query(DiscoveryTranscript).order_by(
            DiscoveryTranscript.created_at.desc()).limit(50).all()
        return {"transcripts": [{
            "id": r.id, "title": r.title,
            "matched_count": r.matched_count, "created_count": r.created_count,
            "unmatched_count": r.unmatched_count,
            "created_at": _iso(r.created_at),
        } for r in rows]}


@router.get("/api/discovery/transcripts/{transcript_id}")
def get_transcript(transcript_id: str):
    with SessionLocal() as db:
        row = db.query(DiscoveryTranscript).filter(
            DiscoveryTranscript.id == transcript_id).first()
        if row is None:
            raise HTTPException(404, "Unknown transcript import.")
        return {
            "id": row.id, "title": row.title, "raw_text": row.raw_text,
            "matched_count": row.matched_count, "created_count": row.created_count,
            "unmatched_count": row.unmatched_count, "summary": row.summary or {},
            "created_at": _iso(row.created_at),
        }


def _export_rows(db) -> list:
    _ensure_seeded(db)
    rows = db.query(DiscoveryQuestion).order_by(
        DiscoveryQuestion.category, DiscoveryQuestion.code).all()
    return [question_dict(r) for r in rows]


def _markdown(rows: list, include_details: bool = True) -> str:
    lines = [
        "# Dev Lead Q&A — in-house QA solution discovery",
        "",
        "Questions a QE engineer asks the development lead, the expected answer,",
        "how TestComplete behaves today, what TestForge already does, and the",
        "answer actually received (refined from meeting transcripts).",
        "",
    ]
    current_category = None
    for row in rows:
        if row["category"] != current_category:
            current_category = row["category"]
            lines += [f"## {current_category}", ""]
        lines += [
            f"### {row['code']} — {row['question']}",
            f"- Priority: {row['priority']} · Status: {row['status']} · Source: {row['source']}",
        ]
        export_fields = [("Why ask", "why_ask"), ("Expected answer", "expected_answer"),
                         ("TestComplete today", "current_behavior"),
                         ("TestForge today", "testforge_today"),
                         ("Dev lead answer (raw)", "devlead_answer"),
                         ("Refined answer", "refined_answer")]
        if not include_details:
            export_fields = [(label, field) for label, field in export_fields
                             if field not in ("expected_answer", "testforge_today")]
        for label, field in export_fields:
            if row[field]:
                lines.append(f"- **{label}:** {row[field]}")
        history = row.get("history") or []
        if history:
            lines.append(f"- Answer history: {len(history)} entr{'y' if len(history) == 1 else 'ies'}"
                         f" (latest {history[-1].get('at', '?')})")
        lines.append("")
    return "\n".join(lines)


@router.get("/api/discovery/export")
def export_discovery(format: str = "md", level: str = "all", include_details: bool = True):
    with SessionLocal() as db:
        rows = _export_rows(db)
    if level not in ("all", "simple", "detailed"):
        raise HTTPException(400, "level must be all, simple, or detailed.")
    rows = [r for r in rows if (level == "all" or
             (str(r["code"]).startswith("SIMPLE-") == (level == "simple")))]
    if format == "pdf":
        from reportlab.lib.pagesizes import letter
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import inch
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=0.65*inch, leftMargin=0.65*inch)
        styles = getSampleStyleSheet()
        story = [Paragraph(f"{level.title()} questions — Dev Lead Q&amp;A", styles["Title"]), Spacer(1, 12)]
        for row in rows:
            story.append(Paragraph(f"{row['code']} — {row['question']}", styles["Heading2"]))
            story.append(Paragraph(f"Priority: {row['priority']} · Status: {row['status']}", styles["Normal"]))
            pdf_fields = [("Why ask", "why_ask"), ("Expected answer", "expected_answer"), ("Answer", "refined_answer"), ("Detailed context", "testforge_today")]
            if not include_details:
                pdf_fields = [(label, field) for label, field in pdf_fields
                              if field not in ("expected_answer", "testforge_today")]
            for label, field in pdf_fields:
                if row.get(field):
                    from xml.sax.saxutils import escape
                    story.append(Paragraph(f"<b>{label}:</b> {escape(str(row[field]))}", styles["BodyText"]))
            story.append(Spacer(1, 10))
        doc.build(story)
        return Response(buffer.getvalue(), media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="dev-lead-{level}-questions.pdf"'})
    if format == "docx":
        from docx import Document
        buffer = io.BytesIO()
        document = Document()
        document.add_heading(f"{level.title()} questions — Dev Lead Q&A", 0)
        word_fields = [("Why ask", "why_ask"), ("Expected answer", "expected_answer"),
                       ("Detailed context", "testforge_today"),
                       ("Lead's answer", "refined_answer"),
                       ("Notes from lead", "devlead_answer")]
        if not include_details:
            word_fields = [(label, field) for label, field in word_fields
                           if field not in ("expected_answer", "testforge_today")]
        for row in rows:
            document.add_heading(f"{row['code']} — {row['question']}", level=1)
            document.add_paragraph(f"Priority: {row['priority']} · Status: {row['status']}")
            for label, field in word_fields:
                if row.get(field):
                    p = document.add_paragraph()
                    p.add_run(label + ": ").bold = True
                    p.add_run(str(row[field]))
        document.save(buffer)
        return Response(buffer.getvalue(), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        headers={"Content-Disposition": f'attachment; filename="dev-lead-{level}-questions.docx"'})
    if format == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["code", "category", "priority", "status", "source", "question",
                         "why_ask", "expected_answer", "testcomplete_today",
                         "testforge_today", "devlead_answer", "refined_answer", "tags"])
        for row in rows:
            writer.writerow([row["code"], row["category"], row["priority"], row["status"],
                             row["source"], row["question"], row["why_ask"],
                             row["expected_answer"], row["current_behavior"],
                             row["testforge_today"], row["devlead_answer"],
                             row["refined_answer"], row["tags"]])
        return PlainTextResponse(
            buffer.getvalue(), media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="dev-lead-qa.csv"'})
    if format != "md":
        raise HTTPException(400, "format must be md, csv, pdf, or docx.")
    return PlainTextResponse(
        _markdown(rows, include_details=include_details), media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="dev-lead-qa.md"'})
