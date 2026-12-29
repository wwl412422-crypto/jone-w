# PostalData

This folder contains a source-only snapshot of the PostalData application currently deployed on the server. It was copied on 2026-12-29 after the merchant organization filters were added.

## Project contents

- `app.py`: Flask application routes and page rendering
- `h5_dashboard.py`, `h5_analysis.py`, `business_analysis.py`: H5 and business analysis pages
- `rbac.py`: account permissions and organization scopes
- `storage.py`, `engine.py`, `ns30_inventory.py`: database, import, and inventory logic
- `jl_*.py`, `jialian_*.py`, and `*_worker.py`: collectors and scheduled workers
- `requirements-linux.txt`: production Python dependencies

## Run locally

Use Python 3.12, create an isolated virtual environment, install `requirements-linux.txt`, then run `python app.py`. On first startup the app creates its local database and prompts for an access password. Keep local data and credentials out of this source folder.

## Production workflow

Treat this folder as the portable source project. Production database files, service credentials, private keys, browser sessions, and server-specific deployment settings must be provided separately through an authorized environment. Back up production code before deployment and preserve the existing RBAC scopes on every query and export.

## Data protection

Do not add SQLite databases, uploaded business files, logs, browser profiles, passwords, tokens, private keys, or production backups to this project or its Git history. `.gitignore` excludes these by default.
