# GitOps Deployment Plan

Status: planned (2026-12-23). Step 1 (.NET 10 migration) in progress.

## Goal

Deploy the server through a **private GitOps repo** linked to Portainer (Git-backed
stack), and receive security updates as reviewed PRs. No custom registry image:
the webservice image is built on the server at deploy time, from standard base
images only.

## Architecture

```
timekeeper-net (this repo, public)         gitops repo (private)                Portainer
──────────────────────────────────         ─────────────────────                ─────────
source code                                stacks/timekeeper/compose.yml        Git stack, polls repo,
Dependabot: NuGet                          stacks/timekeeper/Dockerfile   ──►   builds webservice on deploy
tag → GitHub Release (client packages)     renovate.json                        (pull_policy: build)
```

### GitOps repo layout

```
stacks/timekeeper/
  compose.yml    # pinned images (tag@sha256), no secrets, no insecure defaults
  Dockerfile     # ADDs timekeeper-net source at a pinned commit SHA and builds it
renovate.json    # digest pins + regex manager for the app commit
.github/workflows/validate.yml   # `docker compose config` on PRs
```

Dockerfile sketch:

```dockerfile
# syntax=docker/dockerfile:1
FROM mcr.microsoft.com/dotnet/sdk:10.0@sha256:<digest> AS build
ADD https://github.com/crowndip/timekeeper-net.git#<commit-sha> /repo
WORKDIR /repo/src/ParentalControl.WebService
RUN dotnet publish -c Release -o /app

FROM mcr.microsoft.com/dotnet/aspnet:10.0@sha256:<digest>
RUN apt-get update && apt-get install -y curl tzdata && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=build /app .
EXPOSE 80
ENTRYPOINT ["dotnet", "ParentalControl.WebService.dll"]
```

compose excerpt:

```yaml
services:
  webservice:
    build: .
    image: timekeeper-web:local
    pull_policy: build
  postgres:
    image: postgres:16.x-alpine@sha256:<digest>
  pgadmin:
    image: dpage/pgadmin4:<version>@sha256:<digest>
```

### Update flows

- Patched .NET base image → Renovate bumps `sdk`/`aspnet` digests → PR → merge → Portainer rebuilds.
- New app version → Renovate regex manager bumps the `ADD ...#<commit-sha>` → PR → merge.
- Postgres / pgAdmin → Renovate digest bumps.
- Secrets live in Portainer stack env vars, never in Git. Portainer uses a fine-grained,
  read-only PAT scoped to the gitops repo.

## Client packages

- Source of truth: **GitHub Releases on this repo** (public; installers already use it;
  client and server share one version tag / API contract).
- NOT in the gitops repo (binaries bloat it; private repo would need tokens on kids' machines).
- Later options: server-side `/downloads` + minimum-client-version check; apt repo for `.deb`.
- Clients are self-contained (bundle the .NET runtime) → runtime CVEs require client
  reinstall. No auto-update exists yet.

## Steps

1. ~~Revoke the PAT embedded in the git remote URL; use `gh auth` / credential helper.~~ (user action)
2. Migrate all projects to .NET 10 (.NET 8 EOL 2026-11-10). ← in progress
3. Clean up CI: one tag workflow (tests + client packages); drop Docker tarball release,
   `deploy-server.sh`, stale release notes; add Dependabot for NuGet; remove committed `build/` artifacts.
4. Create private gitops repo (Dockerfile, compose, Renovate, validate workflow).
5. Test Portainer Git stack with build on a throwaway stack — verify it rebuilds on
   redeploy with `pull_policy: build`.
6. Switch the production stack; drop the `/opt/parental-control/db/init.sql` bind mount
   (DB init handled by app `/setup`); remove `AdminPassword` default of `admin`.

## Open caveats

- Build-on-server requires timekeeper-net to stay public (else pass a token as build secret).
- Git-stack builds don't work on Swarm; standalone Docker only.
- Server pulls ~800 MB SDK image once; builds take a few minutes.
