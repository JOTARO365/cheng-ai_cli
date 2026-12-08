# Google directory admin (T-43)

`floormon/google/`: `DirectoryAdmin` (interface) · `GoogleAdminSim` (all tests) · `RealGoogleAdmin` (read only, off by default, token and HTTP injected).

**Scopes used by the real one (minimum, read only):** `admin.directory.user.readonly`, `admin.directory.group.readonly`. The write scopes are not requested
anywhere; changing calls raise `not_enabled`.

**Spike — how to give it permission (a recommendation, NOT tested: there is no Workspace / Cloud Identity test domain here):**
- A. service account with domain-wide delegation, impersonating a dedicated admin that has a custom role limited to users/groups. No person in the loop, but a
  long-lived key that can act as that admin: it has to live only in the action-executor and be rotated.
- B. OAuth of an administrator (consent once, refresh token kept by the executor). A person is involved at set-up; the token dies with the person's account.
- Suggested order: B for read only while evaluating; decide A vs B for changes only after the owner has a test domain. The decision is the owner's.

**Not done:** nothing ran against real Google; no write calls; no JWT/OAuth code (the token provider is supplied by the caller); the Real class is only
tested against a fake transport. The transport for real use should be wrapped by `connectors/rest/guard.py`.

## Account lifecycle (T-44) — `floormon/accounts/lifecycle.py`
Handlers of the `accounts` executor for create / suspend / unlock / reset_password / set_groups / offboarding.run (the registry gained `accounts.set_groups`, R3).
They run only after the executor has checked the approval (R3 cannot be approved by who asked; R2 unlock/reset by oneself needs step-up — that is the approvals
module, tested end to end here with the Sim). Extra fences: own domain only; roles and groups from the policy (never owner/it_admin); owner, administrators and
super administrators are refused at the moment of doing; suspend, never delete (no handler for `accounts.delete`); N changes per hour; dry-run; the one-time
password goes only to `deliver`; offboarding suspends, removes groups and hands a checklist to `checklist` (to become a work order).

Not done: nothing runs against real Google (the Real class is read only); `deliver` and `checklist` are callbacks — no chosen channel, no wiring into the
service, no UI page for requests, no separate Windows account `fm-exec-accounts` made (owner action); the approval page does not yet show these actions
specially; the rate limit is per process (restart resets it).
