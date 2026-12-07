# Field work orders (T-25, T-26)

`floormon/workorder/` makes a checked work order for a person on site (AF §5.17) from a device and a guide of the knowledge book.

- **Steps** come only from a guide (`reviewed` = IT reviewed that exact text) or from a drafter (a model). Words of the case (title, detail) are
  shown to the drafter inside `<ticket>` and are never copied into steps. Unreviewed/drafted orders carry `reviewed:false`; steps that look risky
  (power off, unplug, reset, firmware, delete ...) are `locked` until an `it_admin`/`owner` confirms them (`confirm_locked`).
- **Impact** is computed from the floor `links` (what no longer has any path from a source if the device is off); it is a map calculation, not a
  measurement.
- **No secrets**: text is scrubbed with `triage._scrub`; `validate` refuses any string that still changes under scrubbing.
- **Sync** (`WorkOrders.sync`): ops sent from a phone (possibly offline) are applied one by one; the server's status wins (`status_moved_on`),
  adding things (ticks, notes, photo names, feedback) never conflicts and repeating a batch changes nothing.
- HTTP: `/api/v1/fieldorders` (list/make/sync). The viewer page `app-fieldorder.js` keeps the person's orders and queued ops in localStorage
  (cleared on sign-out / another user).

Not done / not claimed: photos are only file names (no upload); the route (§S1d) is empty; the verify probe is not run automatically; no
analyst loop on `step_feedback`; no mobile install test; the offline copy is in localStorage, not in the service worker cache.
`GET /api/v1/departments/policy` is the department admin overview (the plain `/api/v1/departments` list belongs to the accounts page).
