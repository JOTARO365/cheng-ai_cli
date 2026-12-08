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
