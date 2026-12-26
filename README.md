<div align="center">

# Chakra Backend

The Django API behind Chakra, the content management system of [iitr.ac.in](https://www.iitr.ac.in).

[![Licence: Apache-2.0](https://img.shields.io/badge/licence-Apache--2.0-blue)](LICENSE)
[![Backend Quality Gate](https://github.com/IMGIITRoorkee/chakra-backend/actions/workflows/backend-quality.yml/badge.svg?branch=staging)](https://github.com/IMGIITRoorkee/chakra-backend/actions/workflows/backend-quality.yml?query=branch%3Astaging)
[![MergeFest 2026: taking part](https://img.shields.io/badge/MergeFest%202026-taking%20part-orange)](CONTRIBUTING.md)

</div>

## What this is

Chakra is the content management system behind the IIT Roorkee website. Editors build pages out of fixed UI components in the frontend, and this repo stores each page as an XML tree, manages who may edit what, and runs previews and publishing.
To publish, the backend sends the page XML to the transpiler in chakra-core and writes the static HTML it returns into the site's folder tree. It also runs the file manager for static sites and the requests for short URLs and subdomains.

```mermaid
flowchart LR
    frontend["chakra-frontend<br/>Next.js editor"] -->|page tree| backend["chakra-backend<br/>Django API"]
    backend -->|page XML| core["chakra-core<br/>Scala transpiler"]
    core -->|static HTML| site["iitr.ac.in<br/>published pages"]
    library["chakra-library<br/>CSS, JS, header, footer"] -.->|loaded by| site
    docker["chakra-docker<br/>runs the stack"] -.-> frontend & backend & core

    classDef current fill:#f59e0b,stroke:#b45309,stroke-width:3px,color:#1f2937
    class backend current
```

## Features

**Pages** (`generator`)

- Create a page in a node, optionally from a template, and edit it as JSON; the backend converts between the editor's JSON and the page XML.
- Drafts: saving writes a draft next to the published XML, and a page can be restored to its published version.
- Preview a draft as HTML, and publish or republish a page through the chakra-core transpiler. Images the page uses are copied next to the published HTML.
- Publish every page in a folder in the background (Celery), from the editor or with `python manage.py masspublish`.
- Duplicate a page, edit its title, description and search keywords, and see its edit log and maintainers.
- Convert a page to Hindi in the background, using a translation service, into the matching folder of the `Hindi` tree.
- Menus, headers and footers per folder, inherited by every page below that folder.
- Page images share one media store. The editor converts eligible JPEG and PNG uploads to WebP and keeps the original file when conversion fails.
- Site search: published pages are indexed in Elasticsearch.
- Faculty profiles: the faculty profile app can publish a faculty member's page and update its keywords.

**Accounts and permissions** (`chakra_auth`)

- Log in with Channel i (OAuth).
- Roles per folder or page: chakra admin, node maintainer (a folder and everything in it), page maintainer (one page) and Josh user (a static site folder).
- User search, and granting and removing roles.

**File manager** (`filemanager`)

- Folders and files for Josh users' static sites: create, upload, upload and extract a zip, copy, move, rename, download a folder as a zip, and edit a file's content.
- Node creation for admins, which keeps the XML, HTML and Hindi trees in step.

**Short URLs and subdomains** (`confman`)

- Request a short URL or a subdomain for a page or folder; a configuration admin approves or rejects it, with email notifications.
- Approved requests are written out as reverse proxy configuration files.

**Operations**

- `GET /health/` (the process is up) and `GET /ready/` (the database answers, else `503`).
- `python manage.py seed_website` builds the folder tree a fresh install needs.

### Tables linked to Google Sheets

A `Table` component with a `src` is rebuilt from that published CSV every time the page draft is saved, so a save waits for each linked sheet in turn. Each fetch is limited to `CSV_FETCH_TIMEOUT_SECONDS` (`generator/constants.py`, 20 s). A sheet that times out or returns an HTTP error fails the save with `400` and a message naming the sheet's `gid`, and the draft is left as it was. A published page with no draft yet does not get an empty one, so it stays editable.

## Quick start

To run the whole stack (frontend, backend, transpiler, database and the rest), use **[chakra-docker](https://github.com/IMGIITRoorkee/chakra-docker#readme)**.

To work on this repo alone, you need Python 3.12 and PostgreSQL 15. These are the steps CI runs:

```bash
git clone https://github.com/IMGIITRoorkee/chakra-backend.git
cd chakra-backend
python3.12 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
```

Settings come from environment variables. [`chakra_backend/stencil.env`](chakra_backend/stencil.env) lists them all, and the `env:` block of [`.github/workflows/backend-quality.yml`](.github/workflows/backend-quality.yml) has values that work for local development. Point `PERSONAL_ROOT` at an empty folder of its own, because tests clear it. Then:

```bash
python manage.py migrate --noinput
python manage.py check
python manage.py seed_website     # optional: the folder tree a fresh site needs
python manage.py runserver
```

Previews and publishing also need the chakra-core transpiler service, and background jobs need RabbitMQ and a Celery worker; chakra-docker runs both.

## Migrate page images

Each upload gets a page-specific label and a stable URL under `MEDIA_URL/assets/`. Identical stored bytes share one file in `MEDIA_ROOT/assets/`. Drafts, published pages and Hindi translations use that URL directly. Deleting a page releases its links. The file is removed after the last link is gone and the database transaction commits.

On an existing site, pause editing, publishing and translation workers. Back up the database, `PERSONAL_ROOT` and the media volume together. Mount the same writable media volume on the backend and workers. Serve `/media/` from `/media_files/` on every site and preview host, or set `MEDIA_URL` to a public absolute URL ending in `/` before migrating. Keep that URL stable because it is written into the pages.

```sh
python manage.py migrate
python manage.py migrate_central_images --dry-run
python manage.py migrate_central_images
```

The dry run validates source images and counts affected documents without writing. The import includes unused uploads named for the current page and images referenced under earlier page IDs. It rewrites quoted `./assets/` URLs in drafts, published XML and rendered HTML in place. No bulk republish is required. If a document is not UTF-8, the command logs its path and page ID, skips that page and continues with the next one.

Missing or unsupported images keep their old URLs. Preview, publishing and Hindi conversion still copy files referenced under `./assets/`, so keep the legacy directories and `PREVIEW_IMAGE_PATH` available until those references are gone. Resolve any warnings and rerun the command. Matching files and links are reused.

Check the image picker, a preview and published English and Hindi pages. Verify that the central URLs serve the images, then restart the updated workers and resume editing. Keep legacy files for rollback until caches expire and all remaining references have been checked. Archive only verified obsolete copies. To roll back, restore the backup and previous code together. Reverting the code alone leaves the rewritten documents in place.

## Rebuild site search

Run from the backend with the same database, published files and Elasticsearch settings as the workers.

```sh
python manage.py reindex_search --dry-run
python manage.py reindex_search --folder XML/CSE
python manage.py reindex_search --new-index xmlpages-000002
```

The default command upserts published pages by ID into the current index. A folder limits that repair to its subtree. A dry run counts eligible records without reading files or contacting Elasticsearch.

On first use the backend attaches the `xmlpages` alias to the existing `xmlpages-000001` index or creates it on a fresh cluster. Before switching, restart old workers and point search readers at the alias. In `chakra-library`, change the index in `DEFAULT_SEARCH_ENDPOINT` in `library/javascript/components/search_function.js` from `xmlpages-000001` to `xmlpages`. Otherwise visitors will still search the old index after the switch.

Choose a new, unused index name and run one rebuild at a time. Search stays available during the rebuild. Pause publishing, deletion and folder moves and drain queued writes during a full replacement, since concurrent updates to the old index are not replayed.

The command refreshes the new index and switches the alias atomically only after all pages succeed. It leaves the previous index in place. On a page failure, inspect the reported page IDs, correct the data and retry with a fresh name. Partial folder repairs cannot switch the alias.

## Project structure

| Path | What it is |
| --- | --- |
| [`chakra_backend/`](chakra_backend) | Django project: settings, URLs, Celery app, Sentry setup, health probes, `stencil.env` |
| [`chakra_auth/`](chakra_auth) | Users, OAuth login, roles and permissions |
| [`generator/`](generator) | Pages: XML and JSON conversion, drafts, preview, publish, Hindi conversion, menus, headers, footers, images, search, templates |
| [`filemanager/`](filemanager) | Folder and file models for the site tree, and the file manager API |
| [`confman/`](confman) | Short URL and subdomain requests, approvals, emails and generated proxy configs |
| [`scripts/`](scripts) | One-off maintenance scripts |
| [`.github/`](.github) | CI workflows, PR template and the PR description and comment checks |
| `gunicorn_config.py`, `supervisord.conf` | Process settings for production |
| [`Makefile`](Makefile) | Shortcuts for lint, format, check and test |
| `website/`, `media_files/`, `static_files/`, `static_backend/`, `history_dir/`, `reverse_proxy_configurations/`, `supervisor.d/`, `web_server_logs/` | Runtime folders, kept empty in git |

## Development

CI ([`backend-quality.yml`](.github/workflows/backend-quality.yml)) runs these on every pull request. Run them before you push:

```bash
# Lint and format (ruff is pinned in requirements.txt)
ruff check .
ruff format --check .

# Comment style
git ls-files '*.py' '*.sh' | xargs python3 .github/scripts/comment_lint.py

# Django checks
python manage.py migrate --noinput
python manage.py check

# Tests with coverage
pip install 'coverage[toml]~=7.0' 'diff_cover~=9.2'
coverage run manage.py test --verbosity=2
coverage report
coverage xml
diff-cover coverage.xml --compare-branch=origin/staging --fail-under=90

# Copy-paste detection
npx --yes jscpd@4 . --pattern "**/*.py" \
  --ignore "**/migrations/**,**/venv/**,**/static_files/**,**/media_files/**" \
  --min-lines 10 --min-tokens 70 --threshold 8 --reporters console
```

CI also runs `python manage.py check --deploy --fail-level WARNING` with production settings. `ruff format .` fixes formatting, and `make full-check` runs lint, format, check and test in one go.

Lines that a pull request adds or changes need 90% test coverage, and the PR description needs `## Summary` and `## Test plan` sections.

## Contributing

Start with [CONTRIBUTING.md](CONTRIBUTING.md). To work on an issue, comment `/claim` on it to be assigned. Pull requests go to the `staging` branch.

## Related repos

| Repo | What it does |
| --- | --- |
| [chakra-backend](https://github.com/IMGIITRoorkee/chakra-backend) | This repo: the Django API that stores pages, permissions and files, and publishes |
| [chakra-core](https://github.com/IMGIITRoorkee/chakra-core) | Scala transpiler that turns page XML into static HTML |
| [chakra-frontend](https://github.com/IMGIITRoorkee/chakra-frontend) | Next.js editor where pages are built |
| [chakra-library](https://github.com/IMGIITRoorkee/chakra-library) | CSS, JavaScript, header and footer that published pages load |
| [chakra-docker](https://github.com/IMGIITRoorkee/chakra-docker) | Docker setup that runs the whole stack |

## Licence

Licensed under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE).

Copyright 2021 Information Management Group, IIT Roorkee
