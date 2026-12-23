# Zero-Touch GitOps Deployment Plan

Status (2026-12-23): planned. .NET 10 migration and CI consolidation done; next is phase A.

## Requirements

- Security fixes reach production **automatically, nightly**, with no human action.
- Vulnerabilities are detected from the published databases directly (OSV.dev, GitHub
  Advisory Database via NuGet audit, distro advisories via Trivy), not only via Dependabot.
- Every change goes through PR → tests → automatic merge; production only receives what passed.
- Nobody checks it daily: the system must **heal itself** (rollback) and **only alert on failure**.
- Scope: the server stack. Client auto-update is out of scope for now (clients still get
  automatic *releases*, just not automatic installation).

## Architecture

```
APP REPO  timekeeper-net (public)                GITOPS REPO (private)
───────────────────────────────                  ─────────────────────
Change sources:                                  02:00 nightly "bump" job:
 • human work on any branch                       • latest app commit on main (all green)
 • Dependabot PRs                                 • digests: dotnet sdk/aspnet:10.0, postgres:16, pgadmin
 • 01:00 nightly vuln-scan job:                   • Ubuntu apt snapshot timestamp (OS package fixes)
   OSV-Scanner + `dotnet list package             → opens PR only if something changed
   --vulnerable --include-transitive`                         │
   + lock-file refresh → fix PR                               ▼
        │                                        CI on PR:
        ▼                                         • build image exactly as the server will
 CI on PR: build, all tests, docker build         • upgrade test: previous prod version + seeded DB
        │ green                                     → new version on the same DB → /health
        ▼                                         • Trivy scan: no fixable HIGH/CRITICAL
 bot merges PR → main                                         │ green
        │                                                     ▼
 01:30 nightly: if client code changed →          bot merges PR → main
 auto-version tag → client release                            │
                                                  04:00 nightly: fast-forward main → production
                                                              │
                                     SERVER                   ▼
                                     Portainer polls `production` (5 min) → build + redeploy
                                     watchdog: pre-deploy DB backup, post-deploy /health,
                                     automatic rollback (image + DB) on failure
```

Worst case: a vulnerability published today is in production by 04:00 the next night.
No change → no commit → no deploy.

## Safety mechanisms

| Risk | Mitigation |
|---|---|
| Bad dependency update breaks the app | Full test suite + upgrade smoke test against real Postgres before merge; red PRs never merge |
| Tested image ≠ deployed image (built on server) | Fully pinned inputs: base images by digest, app by commit SHA, NuGet via `packages.lock.json` (locked mode), apt via Ubuntu snapshot timestamp. CI and server build from identical inputs |
| Schema migration (EF `MigrateAsync` runs at startup) breaks existing data | CI upgrade test runs the new version against a DB created by the current production version |
| Deploy fails on the server anyway | Watchdog: backup before deploy, health check after, auto-revert `production` + restore DB if the schema changed |
| Automation silently stops (expired creds, broken workflow) | Dead-man's switch: every nightly job and the watchdog ping a heartbeat; a missing ping alerts |
| Bot credentials leak | GitHub App (short-lived tokens, scoped to 2 repos, contents + PRs only); no long-lived PAT |
| Upstream supply-chain compromise | Digest pinning, commit-SHA pinning, Actions pinned to SHAs (Dependabot keeps them fresh), 24 h minimum release age for non-security package versions |
| Runaway auto-merges | Bot only merges PRs whose required checks all passed; promotion only fast-forwards (never force-pushes) |
| Something needs a decision no machine can make | Alert (not a daily check): Postgres major upgrade, .NET major/EOL, rollback happened, update stuck red > 3 days |

### Deliberate exceptions to "everything automatic"

- **Postgres major versions (16→17)**: a new major cannot read the old data directory, so an
  automatic bump is guaranteed downtime. The bot alerts ~6 months before EOL (16 is EOL Nov 2028).
- **.NET major (10→11)**: needs a TFM change. Same: EOL alert ahead of time (.NET 10 EOL Nov 2028).
- EOL dates are checked weekly from endoflife.date.

Everything else (NuGet updates of any size that pass tests, base image digests, OS packages,
Postgres/pgAdmin minor, GitHub Actions) is automatic.

## Components

### App repo (timekeeper-net)
- **Branch ruleset on `main`** (free for public repos): no direct pushes, required check = CI.
  Human work: push to any branch → `auto-pr.yml` opens a PR → CI → bot merges.
- **`ci.yml`** (exists): build, tests, Docker build. Switch restore to locked mode.
- **`packages.lock.json`** for all projects (`RestorePackagesWithLockFile`), so updates are
  visible commits and builds are reproducible.
- **Central Package Management** (`Directory.Packages.props`, transitive pinning on) so the
  scanner can pin a vulnerable transitive package in one place.
- **`security-scan.yml`** nightly 01:00: OSV-Scanner + NuGet audit → pin the first fixed
  version of each vulnerable package; refresh lock files (`--force-evaluate`); open PR.
- **`auto-merge.yml`**: on CI success for a PR from the bot, Dependabot or the owner → merge.
- **`release.yml`**: version derived from tags (auto patch bump); nightly tag if client code
  changed since the last tag; drop the hard-coded `<Version>` check.
- Dependabot stays as a second source (also covers GitHub Actions).

### GitOps repo (private)
```
stacks/timekeeper/compose.yml     # pinned digests; secrets only via Portainer env
stacks/timekeeper/Dockerfile      # ADD app@<sha>, apt snapshot, locked restore
stacks/timekeeper/watchdog/       # backup + health + rollback sidecar
pins.json                         # single source of truth the bump job edits
.github/workflows/bump.yml        # 02:00
.github/workflows/ci.yml          # build, upgrade test, Trivy
.github/workflows/auto-merge.yml
.github/workflows/promote.yml     # 04:00 main → production (fast-forward only)
.github/workflows/eol-check.yml   # weekly
```
Private repos on GitHub Free have no branch protection; the bot is the only writer and the
auto-merge workflow enforces "checks passed" itself.

### Server
- Portainer Git stack on `production`, polling every 5 min, standalone Docker (not Swarm).
- Watchdog container: on a new deployment, `pg_dump` (kept 14 days, plus nightly), wait for
  `/health` up to 5 min; on failure, revert `production` to the previous commit via the
  GitHub App and restore the dump if the schema version changed; then alert.

### Alerting (only on failure)
- Heartbeat / dead-man's switch: healthchecks.io (free) or self-hosted ntfy / Uptime Kuma.
- GitHub workflow failure emails (default).

## One-time human setup (then zero touch)

Done 2026-12-23 (via browser):
- timekeeper-net: private vulnerability reporting, dependency graph, Dependabot alerts +
  malware alerts + security updates, CodeQL default setup, secret scanning push protection
  (was already on); default `GITHUB_TOKEN` = read-only; fork PR workflows need approval.
- Private repo `crowndip/timekeeper-gitops` created (empty), default `GITHUB_TOKEN` read-only.
- GitHub App `crowndip-update-bot` (owner-only, no webhook). Permissions: contents RW,
  pull requests RW, checks/actions/commit statuses/Dependabot alerts R. Its Client ID is
  stored as Actions variable `BOT_CLIENT_ID` in both repos. Private key generated
  (downloaded as .pem); App installed on timekeeper-net + timekeeper-gitops only.
- Secret `BOT_PRIVATE_KEY` added to both repos, as Actions and Dependabot secrets.

Remaining (owner only -- involves secrets):
1. Revoke the PAT embedded in the local git remote URL; switch to `gh auth login`.
2. Heartbeat checks (healthchecks.io or self-hosted); ping URLs as secrets.
3. Portainer: Git stack on `timekeeper-gitops` / `production` with env vars (DB_PASSWORD,
   ADMIN_PASSWORD, LIMIT_ADMIN_PASSWORD, TZ). Needs a read-only fine-grained token for
   the private repo, scoped to timekeeper-gitops only.

After phase A is pushed: ruleset on timekeeper-net `main` (no direct push, require CI),
and "Require actions to be pinned to a full-length commit SHA".

## Implementation phases

- **A. App repo hardening**: lock files + CPM, ruleset, auto-PR / auto-merge, security-scan,
  tag-derived versions, nightly client release.
- **B. GitOps repo scaffold**: Dockerfile (pinned), compose, bump / ci / auto-merge / promote / eol.
- **C. Verify on a throwaway Portainer stack**: build from Git, redeploy on new commit,
  `pull_policy: build` behaviour, rollback drill with a deliberately broken commit.
- **D. Watchdog + alerting**, rollback drill again with DB restore.
- **E. Cutover**: production stack → `production` branch; remove legacy image tarball steps
  and `deploy-server.sh`; drop the `init.sql` bind mount; remove the `admin` password default.

Done:
- ~~.NET 10 migration~~ (1.69.0)
- ~~CI consolidation~~ (`ci.yml`, `release.yml`, `release-validation.yml`, Dependabot)

## Client packages

- Released automatically to **GitHub Releases on the app repo** (public).
- Not in the GitOps repo. Client auto-*install* (apt repo + unattended-upgrades on Linux,
  self-updater on Windows) is a later project.
