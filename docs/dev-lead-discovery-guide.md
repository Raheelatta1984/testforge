# Dev Lead Q&A — planning the in-house QA solution

A QE-led discovery workflow for replacing (or complementing) TestComplete with
an in-house browser + desktop test solution for smoke, regression and
functional testing. It lives in the **❓ Dev Lead Q&A** tab and is designed so
the QE never has to explain the current TestComplete setup from memory: the
catalogue already states it, question by question.

## The idea

Each of the 38 catalogue questions carries five texts:

| Field | Meaning |
|---|---|
| Question | What to ask the development lead, in their language |
| Why ask | The trap a vague answer hides |
| Expected answer | What a complete answer contains — your grading rubric |
| TestComplete today | The baseline behaviour (e.g. globals persist with old+new values) |
| TestForge today | What this tool already does — evidence, not promises |

Categories: *Variables & parameters* (recording/project/global scopes,
precedence, previous-value history, capture-and-reuse such as the generated
quotation number later filtered for in D365, secrets, data-driven rows),
*Recording & locators* (element/DOM capture vs X/Y coordinates, healing,
waits, frames, reuse-inside-recording), *Execution suites* (smoke/regression/
functional definitions, chaining, retries/flaky, environments, assertions),
*Desktop solution*, *Data, ERP & D365*, *Reporting & CI*, and
*Programme & non-technical* (why build vs licence cost, migration of existing
recordings, ownership, skills/training, phased timeline, security approval,
success metrics).

## Workflow

1. **Before the meeting** — open the tab (the catalogue seeds itself on first
   use), filter by category, and read the *must* questions. Expand each card:
   *Why ask*, *Expected answer*, *TestComplete today* and *TestForge today*
   are your speaking notes.
2. **In the meeting** — ask naturally; you do not need the catalogue wording.
   The matcher works on how people actually phrase things.
3. **After the meeting** — paste the transcript into the green transcript
   panel (*Name: …* turns, `Q:`/`A:` markers, `[00:12]` timestamps and bare
   paragraphs all work) and press **Analyse transcript & save to database**.
4. **Review the result panel** — matched questions show their match % and the
   refined answer; unmatched spoken questions appear as new `TR-…` entries
   (category inferred) instead of being forced onto the nearest question;
   discussion with no question is reported as unmatched and kept only in the
   import record. Open the matched cards, check the refined answer against
   the expected answer, and set status (`gap`/`risk`) where the reply falls
   short. Use **Save answer** for edits — every save appends to the
   question's history; nothing is overwritten silently.
5. **Share** — **Export .MD / .CSV** downloads the whole catalogue with
   answers for the team, management or a future audit: what was asked, what
   was answered, and how it compares with both tools.

Manual questions can be added with the *Add a question by hand* form, and any
card can be deleted after confirmation.

## How matching works (and its limits)

Deterministic, offline, no paid AI: turns are split by speaker, question
turns are scored against every stored question by token overlap (with domain
synonyms such as coordinates→xy, variables→variable, D365→erp) plus the
question's tag keywords. At or above the threshold the following answer turn
becomes that question's raw + refined answer; below it a new question is
created. The refined answer only tidies whitespace/filler — it never invents
content, and the raw transcript is stored verbatim with each import so any
match can be re-checked. Ambiguous matches are visible with their score; add
tag keywords to a question to make future matches more reliable.

Flags are extracted from answers automatically: `decision` (agreed/we will),
`risk` (cannot/won't), `open` (TBD/follow-up) and `cost`.

## Storage

Questions, answers, histories and raw transcripts persist in the application
database — the same `DATABASE_URL` store as everything else (SQLite locally;
PostgreSQL in hosted deployments, so a Supabase Postgres configured as
`DATABASE_URL` works unchanged). Discovery data is instance knowledge about
how the company will build its QA solution, so it is kept in the database and
never published into the `library/` Git tree.

## API

| Route | Purpose |
|---|---|
| `GET /api/discovery/questions?category=&status=&priority=&q=` | Catalogue + answers (auto-seeds) |
| `POST /api/discovery/questions` | Add a question manually |
| `PATCH /api/discovery/questions/{id}` | Save answers / expected text / status / priority |
| `DELETE /api/discovery/questions/{id}` | Remove a question |
| `POST /api/discovery/seed` | Insert any missing catalogue questions |
| `POST /api/discovery/transcripts` | Import a transcript: match, create, persist |
| `GET /api/discovery/transcripts` · `GET /api/discovery/transcripts/{id}` | Import history (raw text on the single-record route) |
| `GET /api/discovery/stats` | Totals by status/category |
| `GET /api/discovery/export?format=md\|csv` | Downloadable team/audit export |

Tests: `UT-DISC-01…12` in `tests/test_discovery.py`.
