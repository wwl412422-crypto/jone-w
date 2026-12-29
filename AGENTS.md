# PostalData project guidance

- Use the deployed source snapshot in this folder as the starting point for PostalData changes.
- Preserve per-module permissions and authorized organization scopes in both page queries and exports.
- Keep production databases, uploaded data, logs, browser profiles, session material, and credentials out of source control.
- Make a dated production backup before publishing code changes. Do not put production addresses or credentials in source files.
- Keep H5 pages usable on mobile, and preserve the shared date and organization filter behavior unless the user asks to change it.
