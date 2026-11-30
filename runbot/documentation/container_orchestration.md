# Container orchestration: resources, lifecycle and dev containers

Design summary and roadmap. Status: draft, a first prototype is described at the end.

## Goals

- Schedule builds by **resources** (CPU, memory) instead of a fixed number of slots per host.
- Let a host accept only some **categories** of load (e.g. CI builds only, dev containers only).
- Support **long-lived containers** (running builds, dev containers) with an idle lifecycle: stop them
  when idle, archive them so they can be restored later, possibly on another host.
- Later: **dev containers**, i.e. on-demand environments where a developer (or an agent) works remotely
  over HTTPS/SSH, with a given image and resources.
- Progressively split the container orchestration from the CI logic (repos, commit discovery, bundles,
  batches, triggers, results) so it can serve other uses than builds.

## Non-goals

- Migrating to Kubernetes or another off-the-shelf orchestrator. The scheduling rules are runbot business
  logic, the build state lives in the Odoo database, and builds rely on host-local state (build dirs, git
  caches). An external orchestrator would add a second source of truth and a large operational cost on a
  fixed bare-metal fleet. To be reconsidered only if the fleet becomes elastic or builds stop depending on
  host-local state (Nomad would then be a lighter candidate than Kubernetes).
- Checkpointing process memory (CRIU). Containers are rebuilt from their image plus persisted data.

## Current state (relevant parts)

- Placement by slots: `runbot.runbot._assign_pending_builds` (`nb_worker`, `slots_modifier` per priority
  tier) and the local check in `_get_builds_to_init`.
- CPU limit per step (`runbot.build.config.step.container_cpus`), applied at `docker run` time, ignored by
  the assigner, and scaled by the logical/physical CPU ratio of the host running the step.
- Memory limit: global `runbot.runbot_containers_memory` × `memory_limit_factor` from `config_data`.
- Note: `build.cpu_limit` / `step.cpu_limit` are a CPU *time* ulimit (a timeout), not a core count.
- Running builds: count-based GC (`_gc_running`, `nb_run_slot` / `runbot_running_max`), with exceptions
  (`gc_running_date`, sticky bundles), wake-up on the same host if the build dir still exists.
- DB dumps exported as zip (`exported_db`) and a restore step (`_run_restore`).
- Host roles are flags: `is_builder`, `assigned_only`, `is_registry`, ...
- Container driver: `runbot/container.py` (docker-py, state from signal files in the build dir), almost
  independent from the Odoo models. `runbot.build.job` records each step execution.

## Design

### Resources per build

- One fixed reservation per build, for its whole lifetime:
  `cpu_request`, `cpu_max`, `mem_request`, `mem_max`.
- If a later step needs more, it runs as a **child build with a restore step**, which can be placed on
  another host (no resizing of a running build).
- Values resolved at build creation (first defined wins): `config_data` → trigger → build config →
  global default. Stored on the build so that config changes don't affect queued builds.
- `_docker_run` uses `cpus=cpu_max`, `memory=mem_max`. Per-step `container_cpus` becomes deprecated or
  capped by the build value. A "CPU" means the same thing on every host (no per-host ratio).
- `keep_host` children cannot move: creating one that can never fit on the parent host must fail loudly.

### Memory is the hard constraint, CPU is not

- **CPU**: placement uses `cpu_allocatable × overcommit_ratio` (e.g. 1.5–2). `cpu_max` caps each build.
  Overcommitting only makes things slower.
- **Memory**: strict fit. Overcommitting causes OOM kills, i.e. flaky test failures.
  - Batch workloads (tests) reserve `mem_max`: they cannot be OOM-killed by construction.
  - Services (running builds, dev containers) reserve `mem_request` (lower than max), and are the first
    to be freed under pressure.
- `mem_allocatable` leaves room for what runs outside containers (builder, git, nginx, page cache).
- Memory charged to containers includes `/dev/shm` (Chrome in browser tests) and Postgres buffers.
- Safety nets:
  - The builder checks actual host memory (`MemAvailable`) on each loop and stops the least recently
    active service below a threshold.
  - `oom_score_adj` high for services, low for tests: if the kernel OOM killer runs, it kills an idle
    running build rather than a test.
- Calibration: record peak memory per job (cgroup v2 `memory.peak`) next to `docker_time`, then set
  `mem_max` per config from data (e.g. p99 peak × 1.2). `oom_killed` signals limits that are too low.
- Migration default: `cpu_request = cpu_allocatable / nb_worker` (same for memory) to keep the current
  behaviour while configs are tuned.

### Host categories

- `runbot.host.workload_category_ids` (many2many): which kinds of load a host accepts (`build`,
  `dev_container`, later maybe `nightly`, `upgrade`, ...). Each workload has one category.
- Replaces `is_builder` for that purpose. `assigned_only` stays (it controls *how* work reaches a host,
  categories control *what* it accepts).
- A host with several categories shares its capacity between them.

### Assigner

- Per build, in priority order (`priority_level`), per tier (priority / normal / scheduled):
  - keep hosts accepting the build's category,
  - with enough memory (strict) and CPU (with overcommit) left,
  - pick the one with the most free capacity (spreading, as today).
- Tier factors replace `slots_modifier`.
- `_get_builds_to_init` uses the same rule, so a host never refuses what the assigner gave it.
- Starvation of large builds (small ones always filling the gaps): if the head of a tier fits nowhere,
  reserve the host that frees up first. To add when observed.

### Workload kinds

- **Batch** (test steps): runs until finished, timeout only, no network by default. Gone once done.
- **Service** (running builds, dev containers): no natural end, governed by an idle lifecycle and memory
  pressure.

### Service lifecycle

```
running ──idle / pressure──▶ stopped ──idle / disk pressure──▶ archived ──▶ deleted
   ▲                            │                                 │
   └──── resume, same host ─────┘                                 │
   └──────────── restore on any host of the right category ───────┘
```

- **stopped**: container removed, workspace kept on the host. Frees CPU and memory, keeps disk. Resume
  in seconds on the same host (= today's done running build + wake-up). If the host has no capacity:
  wait, or archive and restore elsewhere.
- **archived**: persisted data uploaded to remote storage, local copy deleted. Restore on any matching
  host with the normal scheduler.
- No "paused" state: freezing processes keeps their memory, which is the scarce resource. If an
  intermediate step is needed later, per-container swap for services only (cgroup v2, never for tests,
  fast local disk) is the option to measure.
- Policy per category: `stop_after`, `archive_after`, `delete_after`; a `pinned` flag replaces the current
  `_gc_running` exceptions (`gc_running_date`, sticky bundles).
- Triggers: idle time, and pressure (pending workload that doesn't fit, low host memory, full disk):
  least recently active services go down one level first. Replaces the count-based `_gc_running`.

### Idle detection

- `last_activity` on the workload.
- Running builds: last HTTP request on their subdomain (nginx `access.log`), ignoring internal traffic.
- Dev containers: open SSH/terminal session, HTTP through the proxy, **or** CPU usage above a threshold
  (an agent working with nobody connected is not idle).

### Persistence contract

- A container must be rebuildable from **image + declared persisted data**.
- Running build: DB dump + filestore (current zip format). Sources come back from the commits.
- Dev container: DB dump, filestore, workspace (including uncommitted changes), home (shell history,
  agent session). Simplest contract: everything under `/data/build/` (the container folder on the host) is
  saved, as for builds.
- Never persisted: injected secrets (API keys, git credentials), re-injected on resume.
- Archive only deletes the local copy once the upload is verified; a failed archive leaves the service
  stopped.
- Record the image identifier in the archive (as `docker_build_result_id` per job) and restore with it, or
  warn on mismatch.
- Storage: object storage (S3-compatible) or the backup host, retention tied to `delete_after`.

### Resume on access

- HTTP: nginx routes running services to their port; for a non-running one, fall back to a runbot
  controller showing "waking up", triggering resume/restore and redirecting when ready.
- SSH: the gateway does the same and holds the connection.

### Dev containers

- Owned by a user, not tied to a commit. Close to a running build with ownership, access and persistence.
- **Private content**: accessing, resuming or restoring a dev container (and downloading its archive)
  requires authentication and an ownership check. Details to define later (SSO at the proxy, who can
  share access, admin access).
- Access over HTTPS only, authenticated at the proxy: web terminal/IDE in the image, SSH tunnelled over
  HTTPS (websocket `ProxyCommand`) or an SSH gateway routing by user. No raw ports on hosts.
- Network: outbound access needed (git, pip, Claude API), with egress controls.
- Isolation: runs arbitrary code with network → dedicated host category/pool, rootless containers / user
  namespaces or a sandboxed runtime (gVisor, Sysbox), disk quotas.
- Secrets injected per user at start (env/tmpfs), never in images or shared dirs.
- Archives encrypted at rest (workspaces tend to contain credentials).
- Postgres inside the container (`use_host_postgres` is gone), so a dev container is self-contained.

### Separation from CI

Target layering, done incrementally:

1. **Driver** (plain Python): `container.py`, identifying containers by labels instead of parsing names.
2. **Orchestration module**: hosts (capacity, categories, health), images and registry, workloads (kind,
   category, image, resources, mounts, exposed ports, state, timings, owner), placement, lifecycle, host
   agent loop, reconciliation of containers with records, nginx routing. CI-specific policies through
   hooks on the owner (`_on_workload_done`, GC priority, ...).
3. **runbot (CI)**: repos, commit discovery, bundles, batches, triggers, configs and steps, results,
   errors. A step creates a workload and reacts to its end.

Main coupling to undo: `runbot.build` is both the CI result and the execution unit (`host`, `local_state`,
`port`, `docker_start`, `oom_killed`, `requested_action`, ...), and `build._schedule` mixes container
polling with result computation.

## Phases and milestones

### Phase 0: Measurements

- Record peak memory (and CPU usage) per job.
- Host fields `cpu_allocatable`, `mem_allocatable` (from collected `cpu_count`/`memory` minus reserve).

**Milestone**: peak memory known per config/step on production data.

### Phase 1: Resource-based scheduling for builds

- Build resource fields, resolution from `config_data` / trigger / config / default.
- Host categories, `build` category on current builders.
- Assigner and `_get_builds_to_init` on memory (strict) + CPU (overcommit), defaults equivalent to
  `nb_worker`.
- `_docker_run` applies the build limits; deprecate per-step `container_cpus`.
- Child build + restore documented as the way to get more resources.

**Milestone**: `nb_worker` no longer used for placement; at least one config running with larger
resources through a child build on a bigger host.

### Phase 2: Memory protection

- `oom_score_adj` per workload kind.
- Host memory watchdog stopping least recently active running builds.
- Running builds counted with `mem_request` in placement.
- Pressure-based GC replacing the count-based `_gc_running`, `pinned` replacing its exceptions.

**Milestone**: no OOM kill of test builds caused by running builds; `runbot_running_max` removed.

### Phase 3: Extract the orchestration layer

- Driver class with labels, container/record reconciliation.
- Grow `runbot.build.job` into the workload record (resources, state, timings, OOM, port).
- Workload poller split out of `build._schedule`.
- Host agent loop split from CI tasks in `runbot_builder`.

**Milestone**: CI builds run through the workload API with no behaviour change.

### Phase 4: Service lifecycle on running builds

- Idle detection from nginx logs, `stop_after` / `archive_after` / `delete_after` per category.
- Archive to remote storage, restore on another host through the restore step.
- Wake-on-request controller in nginx fallback.

**Milestone**: an archived running build is restored on another host by simply opening its URL.

### Phase 5: Dev containers

- `dev_container` category and dedicated host pool.
- Ownership, authentication and authorization (access, resume, restore, archive download).
- HTTPS access (web terminal, SSH tunnel or gateway), secret injection, egress rules, isolation, disk
  quotas.
- Persistence contract `/data/persist/`, encrypted archives.

**Milestone**: a developer without a local setup starts a dev container from a dockerfile, works in it
with an agent, leaves, and resumes it later (possibly on another host) with the same context.

### Later / optional

- Swap for idle services, if measurements show it helps.
- Large-build reservation against starvation.
- Separate addon or repository once a second consumer exists.

## Open questions

- Authentication model for dev containers (SSO provider, sharing, admin access).
- Archive storage backend and retention.
- CPU overcommit ratio and memory reserve per host.
- Should running builds get a fixed `mem_request` or one measured per config?
- Dev containers and CI on the same hosts, or always separate pools?

## Prototype

First experiment, no access control on dev containers (admin only) and no change to the container
driver robustness (same signal files, same `docker run` path).

- Resources: `runbot.workload.resources` mixin (`cpu_request`, `cpu_max`, `mem_request`, `mem_max`) on
  builds, build configs and dev containers. Build values are resolved at creation from `config_data`
  (trigger config data included), the config, then `runbot.default_cpu_request`,
  `runbot.default_mem_request` and the current global memory limit.
- Hosts: `workload_category_ids` (empty = builds only), `cpu_allocatable`, `cpu_overcommit`,
  `mem_allocatable`, `mem_min_available`. Zero values disable the matching check, so unconfigured hosts
  behave as before (`nb_worker` slots are still enforced).
- Placement: per build in priority order, on the host with the most free slots then memory. Testing
  builds reserve `cpu_request` + `mem_max`, running builds `mem_request`, dev containers their requests.
  A build bigger than any host only fits on a host without testing builds.
- Limits: `mem_max` and `cpu_max` applied to the containers (step `container_cpus` still wins),
  `oom_score_adj=500` for running builds and dev containers.
- Measurements: containers write their cgroup `memory.peak` on exit, stored on the job (`memory_peak`).
- Lifecycle: nginx writes one activity log per service (`nginx/activity/<name>.log`, mtime = last
  request). Workload categories hold `stop_after` / `archive_after`. Idle running builds are stopped,
  stopped ones archived (`runbot.archive_path`, must be shared between hosts) one per scheduler turn.
  Waking up a build whose dir was cleaned restores it from its archive, on another host if the original
  one is gone. The memory watchdog stops the least recently active service.
- Wake on request: requests to a non running build or dev container are redirected by the host nginx to
  `/runbot/wake_up/<service>`, which wakes it up and redirects once it runs.
- Dev containers (`runbot.dev.container`): image from a dockerfile, a command, resources, a category;
  states pending → running → stopped → archived, served on `dev-<id>.<host>` (service on port 8069 in the
  container), restored from the archive on any host accepting the category.

Not done: `delete_after`, CPU based idle detection, large build reservation, extraction of the
orchestration layer, authentication and privacy of dev containers.
