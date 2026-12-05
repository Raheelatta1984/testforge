# Public demo on Render

How to deploy the **separate, public demo instance** of TestForge — the one with
a shared demo account that anyone (recruiters, reviewers, LinkedIn visitors)
can sign in to. It is defined by [`render.demo.yaml`](../render.demo.yaml) and is
independent of the production blueprint in [`render.yaml`](../render.yaml): the
two blueprints manage different services and never touch each other.

| | Production | Public demo |
| --- | --- | --- |
| Blueprint file | `render.yaml` | `render.demo.yaml` |
| Service name | `UI-Test-Forge` | `testforge-demo` |
| Access | your private `TF_ACCESS_TOKEN` | shared public demo token |
| Data | production database + full library | **its own SQLite + an empty library** |
| Dashboard | all 19 tabs | **quick flow only**: Quick Record · Quick Run · Quick Input |
| AI (`ANTHROPIC_API_KEY`) | optional | never set → built-in `DEMO_MODE` |
| Publishing to GitHub | enabled via `TF_GITHUB_TOKEN` | **disabled** (no repo/token) |

## 1. Prerequisites

- A Render account (the repo already has a Render blueprint, so this is done).
- The repository public: <https://github.com/Raheelatta1984/testforge> (it is).
- This branch's changes pushed (the blueprint file must exist on the branch
  you link).

## 2. Create the demo blueprint

1. Render Dashboard → **New → Blueprint**.
2. Connect the GitHub repo `Raheelatta1984/testforge`.
3. **Blueprint name:** `testforge-demo` (or any name you like).
4. **Branch:** `main` (once merged), or your working branch
   `arena/19c434eb-testforge` to deploy before merging.
5. **Blueprint Path:** `render.demo.yaml` — this is the field that makes the
   demo separate from the production `render.yaml`. (Render supports custom
   blueprint paths; leave it as `render.yaml` and you would deploy production.)
6. Click **Deploy Blueprint**. Render builds the Docker image (a few minutes:
   pip install + Chromium) and starts one free instance in Singapore.
7. Copy the service URL from the dashboard — it looks like
   `https://testforge-demo-xxxx.onrender.com`.

If you linked a working branch instead of `main`, also set `branch:` inside
`render.demo.yaml` to that same branch before deploying (Render warns when the
file and the linked branch disagree).

## 3. The demo account

The demo token is defined in `render.demo.yaml`:

```
TestForge-Demo-2026-Public-Review-01
```

- It is **public by design** — put it in the LinkedIn post, the README, the
  comments. It is 36 characters (the gate requires 32+).
- With `TF_DEMO_MODE=1`, the sign-in screen prints the token and offers a
  **USE DEMO TOKEN** button, so a visitor who lands on the URL without the post
  can still get in.
- Login attempts are rate limited (5 per 15 minutes per address) and the
  session is an HttpOnly, SameSite=Strict cookie with CSRF origin checks — the
  demo shows the same security story as production.

### The 10-minute time box

Every visitor gets **10 minutes of access, counted per IP address** (browsers
cannot see device MAC addresses — the IP is the practical per-visitor
identifier a server has). The clock starts when the sign-in page loads:

- Inside the window everything works normally.
- After 10 minutes every API call answers `403 {"demo_expired": true}` and the
  login page shows **“⏱ Demo time limit reached”** with a countdown of when to
  come back.
- A **10-minute cool-down** follows, then the next request opens a fresh
  10-minute window. Tune both with `TF_DEMO_SESSION_MINUTES` and
  `TF_DEMO_COOLDOWN_MINUTES` in `render.demo.yaml` (set the cool-down to `720`
  for a 12-hour lockout after each slot).
- Windows are held in the worker's memory: a redeploy/restart starts everyone
  fresh. Behind Render the client address is taken from the rightmost
  `X-Forwarded-For` entry (set by Render's proxy), so a visitor cannot forge
  someone else's window. The limit is per worker — the demo runs one instance,
  which the blueprint already enforces.

Visitors on the same office NAT share one window — that is the trade-off of
address-based counting and is intentional for a small public demo.

### What the demo shows: the quick flow only

The demo instance runs with its **own empty data** and a **reduced dashboard**:

- **Separate database** — `DATABASE_URL` points at `demo.db` inside the
  container; the production database is never touched.
- **Empty library** — `TF_LIBRARY_DIR` points at an empty directory, so none of
  the repository's projects/recordings appear. A visitor only ever sees what
  they record themselves, and every redeploy starts fresh.
- **Three tabs, nothing else** — **Quick Record** (record in a remote browser),
  **Quick Run** (queue, watch and report on executions) and **Quick Input**.
  The other sixteen tabs are hidden for the public build.
- **Bootstrap project** — with an empty library there is no Projects tab, so
  the dashboard quietly creates a `Demo Playground` project on first load and
  keeps it active; recording and variables work immediately.
- **Quick Input** saves a typed value in either scope:
  - *Global variable / Global parameter* → the project's reusable
    `{{name}}` inputs (`POST /api/variables`), or
  - *Recording input* → that recording's own input defaults
    (`PUT /api/recordings/{id}/inputs`), which ride along with every run of
    it.

**Rotating the token:** edit the `TF_ACCESS_TOKEN` value in
`render.demo.yaml`, push (auto-deploy) or redeploy in the dashboard, then
update `readme.md` and any LinkedIn post that quotes it.

## 4. Verification checklist

After the first deploy:

- [ ] `GET /api/health` returns 200 with `"revision"` (Render sets
      `RENDER_GIT_COMMIT`).
- [ ] `GET /api/auth/status` shows `"mode": "single-operator"`,
      `"demo": true` and the demo token.
- [ ] Opening the URL shows **TestForge access** with the PUBLIC DEMO box;
      **USE DEMO TOKEN → SIGN IN** lands on the dashboard.
- [ ] **The dashboard shows only three tabs — Quick Record, Quick Run,
      Quick Input** — and starts on Quick Record.
- [ ] **No existing data:** `GET /api/projects` returns `[]` and
      `GET /api/library/recordings` returns `[]` on a fresh deploy. The
      bootstrap creates one `Demo Playground` project in the background so
      recording works; nothing from the repository's library is visible.
- [ ] **Quick Input:** saving with *Global variable* appears in the saved
      list as `{{name}} = value`; switching to *Recording input* (after one
      recording exists) saves per-recording defaults via
      `PUT /api/recordings/{id}/inputs`.
- [ ] GitHub tab reports publishing **disabled** (no `TF_GITHUB_REPO`) —
      expected and desired for the public instance.
- [ ] From an unauthenticated browser, `GET /api/projects` returns 401.
- [ ] Time box: after 10 minutes on the site, an API call returns
      `403` with `"demo_expired": true` and the login page shows **Demo time
      limit reached**; after the 10-minute cool-down a refresh works again.

## 5. Free-tier behaviour to expect

- **Cold start:** after ~15 minutes idle the instance sleeps; the first visit
  takes 30–60 s while it wakes. Subsequent visits are fast.
- **One browser:** `TF_MAX_BROWSERS=1` and the batch/RSS caps are set because
  the 512 MB plan is the ceiling. Do not raise them on this service.
- **Ephemeral data:** no persistent disk → SQLite demo data resets on each
  redeploy. That is intentional for a review instance; recordings a visitor
  saves live only until the next deploy.
- **No paid AI:** without `ANTHROPIC_API_KEY` the app is in `DEMO_MODE`;
  everything on the dashboard works, AI conversion loops stay offline.
- **Cost:** the demo fits in Render's free plan. Free instances are billed as
  $0 while they stay within plan limits — check your dashboard to confirm.

## 6. What the demo deliberately does not do

- It never pushes to GitHub (publishing disabled) and never runs paid AI calls.
- It does not share the production database, tokens or blueprint — changing
  `render.demo.yaml` cannot affect `UI-Test-Forge`.
- It is a single shared account, not multi-user RBAC: reviewers see the same
  demo library. Treat anything typed into it as public.
