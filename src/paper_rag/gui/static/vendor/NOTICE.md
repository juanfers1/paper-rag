htmx 2.0.9 — vendored locally (ADR-036 §Q6, no runtime CDN).

Source: https://github.com/bigskysoftware/htmx/releases/download/v2.0.9/htmx.min.js
SHA-256 (this file): 57d9191515339922bd1356d7b2d80b1ee3b29f1b3a2c65a078bb8b2e8fd9ae5f

Update procedure: download the new release's htmx.min.js into this directory, recompute
`shasum -a 256 htmx.min.js`, and update both the version line above and the SHA-256 line.
htmx is BSD-2-Clause licensed.
