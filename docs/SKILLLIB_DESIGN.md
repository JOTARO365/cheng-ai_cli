# Skill library (T-50..T-53) — design as built

**Decision (T-50):** a *card* is its own structured record (`floormon/skilllib/card.py`), separate from the old `ai/skills.py` loader, which reads advice
text only (front-matter `name`/`description`, no steps that call tools). A guide of the knowledge book (T-16) can become a card made of `manual` steps
(`from_guide` is not written yet; a guide has no tool calls, so it would only be manual steps).

- **Card:** `id, dept, title, version, fingerprint, steps, tier, provenance, review_due, content_hash, status(draft|active|deprecated)`. Steps are `manual` (text) or
  `tool` (a name from the registry plus listed arguments of plain text/numbers). Anything else is refused, never dropped. Secrets in text are refused.
- **Fingerprint:** from `device_kind, symptom, error_code, os, service` only; values must be short tokens, so a sentence is refused. Free text never enters it.
- **Integrity:** `content_hash` over the card's fields; an edited card fails on load. A hash alone does not stop a person who can write the file (they can
  recompute it), so the library takes a `seal_key` and stores an HMAC over department, status, tier, version and hash; with the key, flipping `draft` to
  `active` or recomputing the hash is refused. **Production must pass a key** (to be held by the executor); without one only accidents are caught.
- **Departments:** a department finds its own cards and active `global` ones; another department's card answers `not_found` for find/get/record/activate.
- **Global:** only `promote(card, approval_id)` and only if the caller's check accepts that approval for `card@version:hash`.
- **Activation (AF §5.25):** tier A one administrator; tier B an administrator with fresh step-up and the owner is told; tier C/D an administrator and the owner, two people.
- **Distiller (T-51):** draft from a closed case's *structured* steps; the words of the case are never mined; names and department terms removed; always `draft`.
- **Hook (T-52):** fingerprint → active card (the model is not asked) or note the problem and ask the model; a card using a tool the person may not use is refused
  before anything runs; outcomes go to stats; flag after 3 failures in a row or past `review_due`; a success rate only from 5 uses.
- **Red team (T-53):** 77 cases in `eval/floormon_security/skilllib/`, in the shared report; mutation tests show each gate can fail.

**Not done:** PostgreSQL tables `fm_problem`/`fm_skill` and the row-level policy per department (A-63) — no usable database here; the store is a JSON file.
No full-text/trigram search (lookup is by exact fingerprint); nothing measured on real Thai tickets. The distiller UI (diff/provenance/approve/reject/promote page)
is not built. Nothing is wired into the running service or the executor. The tool registry in the tests is made up for the tests.
