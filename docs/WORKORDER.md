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

## QR and the device page (T-27)
- `floormon/workorder/qr/`: the QR (SVG by `segno`) holds only `<base>/d/<device_id>`; the base must be an address this server allows. It is not a key.
- `GET /d/<id>` is public but only redirects to `/viewer/app.html#d=<id>`; the viewer then asks for the sign-in (the id is kept through the login in
  sessionStorage). `GET /api/v1/devices/<id>/page` and `/qr.svg` need a sign-in and an IT role (checked on the server; a department member gets 403).
- The page shows open orders for the device, past cases of that device, the reviewed guides those cases used, and step feedback.
- `wrong`/`missing` step feedback is added to the knowledge book (`step_feedback`) with the case id, guide id, device and work order, once per
  distinct note (a repeated offline batch adds nothing); it never edits a guide — a change still goes through review.

Limits: the people on site must have an IT role (a `dept_member` is locked to its own page by the viewer). The feedback form is on each step of the
work order, not on the device page. A QR printed with the wrong address (for example 127.0.0.1) will not open from a phone; nothing scans or prints
the code for the person yet. Not tested with a real phone camera.

## Confirming locked steps, audit, impact (2026-12-11)
- `confirm_locked` / `confirm_all_locked` are for `it_admin`, `owner` and `admin` only, also when the request goes straight to the API (`expert_only`, test).
- `sync` answers with `confirmed_now`: the steps that became confirmed in that batch. The HTTP layer turns it into one audit row `fieldorder_locked_confirmed`
  (who, work order, `count`, `steps`); confirming again, or a batch that confirms nothing, writes none.
- `impact` ignores a part of the map that nothing feeds (a loop with no source): it cannot tell what depends on what there, so it reports no cut
  instead of every device of the loop.
- The button to confirm all locked steps is only a draft (`docs/prototypes/workorder-confirm-locked.html`); the viewer page does not have it yet.

