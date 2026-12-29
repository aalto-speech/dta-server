# Updating the DTA Server and Configuration Files

This quick guide describes the recommended process for updating the DigiTala in Action (DTA) server application and its configuration files on the deployment server.

## Prerequisites

- Access to the deployment server (SSH or console)
- Sufficient privileges to stop and start services, and update files

> [!NOTE]
> For the full picture of how changes travel from `dev` to staging to production,
> see the [Workflow guide](/docs/WORKFLOW.md).

## Quick update (recommended)

One command updates everything: images, database schema and (optionally) config files.

```bash
ssh -i ~/.ssh/keyname.pem <user>@<floating-ip>
~/dta/update.sh
```

> [!NOTE]
> `update.sh` is supported for updating to releases **after v1.5.1**, from v1.5.1 or later.
> Older versions may work but are not guaranteed; for those, use the
> [manual steps](#updating-the-dta-server-manually) and [migrations](#schema-changes).

It works the same on staging and production (the tag comes from `DTA_TAG` in
`~/.config/dta/env`) and does, in order:

1. pulls both images **while the stack keeps running**, and stops right there with
   "Nothing to update" if the stack is up and its containers already use them. It checks
   the containers, not what was pulled before, so if a run fails partway, running it
   again finishes the update;
2. compares `Caddyfile`, `compose.yaml`, `dta-compose.service` and itself with the
   versions in the release it just pulled, and tells you which differ. It also warns if
   `MAINTAINER_DELETE_KEY` is missing from the env file or `compose.yaml`;
3. fetches the release's migration scripts, stops the stack, and runs every
   `scripts/dta_production/migrate_v*.py` in version order. They are idempotent, so the
   ones already applied print "nothing to do", and each one backs up the database before
   changing it;
4. starts the stack and checks the app answers directly and through Caddy, and shows
   whether the scorer has loaded (on a CPU staging host it is normal for it to still
   be loading);
5. removes the images it replaced to free disk.

| Option         | What it does                                                                                                                             |
| -------------- | ---------------------------------------------------------------------------------------------------------------------------------------- |
| `--config`     | Also update the config files: shows each file's diff and asks before replacing it, keeping the old one as `<file>.bak`.                  |
| `--force`      | Restart and run the migrations even when the images did not change.                                                                      |
| `--yes`        | Do not ask for confirmation (diffs are still printed).                                                                                   |

> [!WARNING]
> Production's `compose.yaml` is edited by hand to give the scorer the GPU
> (`devices: [nvidia.com/gpu=all]`). It therefore always shows as "differs", and
> `--config` warns you before replacing it. If you do replace it, re-add the GPU lines
> (see [SETUP.md](./SETUP.md#gpu-runtime-production-only)).

If a migration fails, the script leaves the stack **stopped** so the app does not run on a
half-migrated schema; the backup is next to the database. If the app does not come up,
the script prints the commands to go back to the previous images.

The script does not update the model weights (see below). On a GPU host, it also does not
run the scorer `selftest.py` that a release with GPU-relevant changes needs before going
live (see [WORKFLOW.md](./WORKFLOW.md#the-production-gpu-is-pascal)).

Servers set up before the script existed can fetch it once:

```bash
cd ~/dta
curl -fsSLO https://raw.githubusercontent.com/aalto-speech/dta-server/refs/heads/main/scripts/update.sh
chmod +x update.sh
```

After that, `~/dta/update.sh --config` keeps it up to date along with the other files.

## Updating the DTA Server manually

The steps below are what `update.sh` automates. Use them when you need finer control.

The deployment consists of **two images that move together**: the app
(`ghcr.io/aalto-speech/dta-server`) and the speech scorer
(`ghcr.io/aalto-speech/dta-server/inference`). Staging servers run the
`:staging` tag (built from the `dev` branch); production servers run `:latest`
(built by a GitHub Release). Which tag a server uses is set by `DTA_TAG` in
`~/.config/dta/env`.

1. Connect to the server:

   ```bash
   ssh -i ~/.ssh/keyname.pem <user>@<floating-ip>
   ```

2. Pull the new images (use `:staging` on the staging server):

   ```bash
   podman pull ghcr.io/aalto-speech/dta-server:latest
   podman pull ghcr.io/aalto-speech/dta-server/inference:latest
   ```

3. Restart the service:

   ```bash
   systemctl --user stop dta-compose.service
   systemctl --user start dta-compose.service
   ```

4. Verify the update:
   - Check the application logs for errors:
     ```bash
     podman logs -f dta caddy
     ```
   - Wait for the scorer to come up (`~20 s` on GPU, `~10 min` on CPU staging),
     then run its self-test:

     ```bash
     podman logs -f dta-inference        # until "ready: finnish-v3_..."
     podman exec dta-inference python selftest.py    # must end with PASS
     ```

     On a CPU staging host, do **not** run selftest next to the serving container —
     it loads a second ~10 GB model copy and can OOM the box. See the memory
     warning in [../inference/docs/DEPLOY_STAGING.md](../inference/docs/DEPLOY_STAGING.md).

   - Test the main endpoints (e.g., `/ping`, `/status`) and score one recording.

## Updating the model weights

Weights live in the `asa-weights` podman volume and only change on a retrain —
see [../inference/docs/WEIGHTS.md](../inference/docs/WEIGHTS.md). To update:

```bash
./fetch_weights.sh          # or: ASA_WEIGHTS_REVISION=<commit-sha> ./fetch_weights.sh
systemctl --user restart dta-compose.service
```

The inference container refuses to start if image and weights do not match.

## Schema changes

The app applies `app/schema.sql` **only when the database file does not exist**, so a
schema change reaches an existing database one of two ways.

### Migration script (preferred)

A release that changes the schema ships a script under `scripts/dta_production/`. Run it
with the stack stopped; it is idempotent, backs up first, and verifies afterwards.

```bash
systemctl --user stop dta-compose.service
DB=$(podman volume inspect -f '{{.Mountpoint}}' dta_database)/dta.db
python3 scripts/dta_production/migrate_v1_7_0.py --db "$DB"           # dry run first
python3 scripts/dta_production/migrate_v1_7_0.py --db "$DB" --apply
systemctl --user start dta-compose.service
```

Each script migrates from the release before it, so a database several releases behind
runs them in version order (`migrate_v1_3_0.py`, then `migrate_v1_4_0.py`, then
`migrate_v1_5_0.py`, then `migrate_v1_7_0.py`). A script that has nothing to do says so and exits.

- **v1.3.0** adds `users.current_cefr_level` and `feedback.updated_at`, collapses duplicate
  feedback answers, and backfills `user_cefr_history`.
- **v1.4.0** rebuilds `user_requests` without its foreign key to `users`, so a deletion
  record outlives the user it records.
- **v1.5.0** adds the `user_events` table, the `user_event_durations` view and their
  indexes, for `POST /events`.
- **v1.7.0** adds the `user_tokens` table. Also:
  - add `MAINTAINER_DELETE_KEY` (`openssl rand -hex 32`) to `~/.config/dta/env`;
  - pass it to the app in `~/dta/compose.yaml`, next to `SERVER_DELETE_KEY`. On production, add
    the line by hand, because replacing the file loses the GPU and host network edits:
    `MAINTAINER_DELETE_KEY: ${MAINTAINER_DELETE_KEY:-}`;
  - update the `Caddyfile`, which now strips user tokens from the access log.

**Collected assessments and audio survive** — that is the point of migrating rather than
recreating.

Each `tests/test_migration_v*.py` asserts a migrated database ends up the same shape as
one built fresh from `schema.sql`, so the two paths cannot drift apart silently.

### Recreating the database (last resort)

Some changes cannot be migrated in place — SQLite cannot alter a CHECK constraint, which
is why v1.2.0 required this. **It destroys every assessment and every recording**, so only
do it when the changelog says the release requires it and the data is disposable or
exported first:

```bash
systemctl --user stop dta-compose.service
podman run --rm -v dta_database:/data docker.io/library/alpine \
    rm -f /data/dta.db /data/dta.db-wal /data/dta.db-shm
systemctl --user start dta-compose.service   # app recreates the schema on boot
```

(Confirm the volume name first with `podman volume ls` — it is prefixed with the
compose project name.)

## Updating the Configuration Files

`~/dta/update.sh --config` updates the configuration files (`Caddyfile`, `compose.yaml`, `dta-compose.service` and the script itself), as described in [Quick update](#quick-update-recommended). To update them by hand instead, re-fetch them with `curl`:

1. Connect to the server.
2. Go to the `dta` directory:

   ```bash
   cd ~/dta
   ```

3. Fetch the desired files with `curl`:

   ```bash
   curl -fsSLO https://raw.githubusercontent.com/aalto-speech/dta-server/refs/heads/main/Caddyfile
   curl -fsSLO https://raw.githubusercontent.com/aalto-speech/dta-server/refs/heads/main/compose.yaml
   ```

4. Restart the service if needed.

## References

- [Development guide](/docs/DEVELOPMENT.md)
- [Setup instructions](/docs/SETUP.md)
- [API reference](/docs/API.md)
- [Pouta deployment](/docs/POUTA.md)
