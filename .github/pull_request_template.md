## What and why

<!-- One or two sentences. Link the issue it closes. -->

## Checklist

- [ ] `make ci` passes on my machine (CI runs the same checks; see CONTRIBUTING.md).
- [ ] Tests cover the change, offline: fake provider, synthetic frames, no network, no real input.
- [ ] No new dependency, or it is pinned to an exact version and the reason is in the PR.
- [ ] No new network endpoint, telemetry or hosted service; anything local listens on loopback only.
- [ ] Safety rules hold: dry run by default, Esc twice stops everything, secure text fields are never read,
      sends, deletes, purchases, payments and credentials still ask first.
- [ ] Docs updated for anything a user or contributor will notice.
