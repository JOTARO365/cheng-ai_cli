# CLI lanes spike: Codex CLI + Gemini CLI (research, 2026-11-29)

Status: **research done, measurements NOT done** (no installs). Mirrors `docs/CLAUDE_CLI_SPIKE.md`.
Source: official OpenAI / Google pages read 2026-11-29 (URLs inline). Short quotes only. Items marked UNSETTLED must be measured or confirmed in writing.
Setup assumed: WSL Ubuntu, one low-privilege Linux user per lane (e.g. `fm-codex`, `fm-gemini`), owner logs in once with a personal subscription.

## Headline finding (changes lane B)

**Gemini CLI no longer serves Google AI Pro / Ultra / free personal logins.** Google: "On June 18, 2026, Gemini CLI and Gemini Code Assist IDE extensions will stop serving requests" for AI Pro, AI Ultra and free Code Assist for individuals (https://developers.googleblog.com/en/an-important-update-transitioning-gemini-cli-to-antigravity-cli/). Gemini CLI "will remain accessible via paid Gemini and Gemini Enterprise Agent Platform API keys" and Code Assist Standard/Enterprise. The replacement for personal accounts is **Antigravity CLI (`agy`)**. So lane B as asked ("gemini" + AI Pro login) is not possible; section B covers Gemini CLI (API-key only now) and B' covers `agy` (the personal-login successor).

---

## A. OpenAI Codex CLI (`codex`, Sign in with ChatGPT)

### Verdict
- Owner-only trial on owner's machine: **OK, with care.** OpenAI documents headless ChatGPT auth for automation and runs a "use your ChatGPT plan in other apps" programme; nothing found forbids scripted use for yourself.
- Company use (outputs help other employees): **not settled; lean API key.** Terms of Use cover "services for individuals" and forbid making "your account available to anyone else"; business use falls under Business Terms. Docs: "API keys are still the recommended default for automation."
- Recommendation: trial with owner's Plus/Pro via device-code login; production lane = `CODEX_API_KEY` (API org, Business Terms, no consumer limits).

### 1. Install (https://learn.chatgpt.com/docs/cli.md)
- npm: `npm install -g @openai/codex`; also standalone `curl -fsSL https://chatgpt.com/codex/install.sh | sh`.
- Pin: `npm install -g @openai/codex@0.172.0` (latest on registry 2026-11-29). Node: registry `engines` = `"node": ">=16"` (https://registry.npmjs.org/@openai/codex/latest). Install docs do not state a Node version; WSL not mentioned (UNSETTLED but Linux installer exists).

### 2. Headless (https://learn.chatgpt.com/docs/non-interactive-mode, https://learn.chatgpt.com/docs/cli/reference.md)
- Pure completion call (proposed, verify):
  `codex exec --ephemeral --skip-git-repo-check --sandbox read-only --ask-for-approval never --ignore-user-config -m <model> --json -o <file> --output-schema <schema.json> "<prompt>"`
- Default sandbox: "`codex exec` runs in a read-only sandbox." Values: `read-only`, `workspace-write`, `danger-full-access`.
- `--ask-for-approval`: `on-request` or `never`. "`--full-auto` is no longer supported."
- `--json`: "Print newline-delimited JSON events"; `-o/--output-last-message <path>` writes final answer; `--output-schema` "Path to a JSON Schema for the model's final response."
- `--ephemeral`: "Run without persisting session rollout files to disk."
- `--skip-git-repo-check`: needed outside a git repo.
- `-m/--model`: "Override the configured model for this run" (example `gpt-6.2-sol`).
- **Disable shell/tools entirely:** no documented flag. Only `--disable <feature>` (names via `codex features list`) and read-only sandbox. Model can still run read-only shell commands. UNSETTLED: run in an empty working dir as that user; measure.
- JSONL event field names and exit codes: **not documented** (only `codex login status` exits 0 when logged in). UNSETTLED.

### 3. Auth for a separate Linux user (https://learn.chatgpt.com/docs/auth)
- Login as `fm-codex`: `codex login --device-auth` ("Use OAuth device code flow instead of launching a browser window") — open link on any browser, enter code. Fallback: copy `auth.json` (documented, treated as sensitive).
- Storage: "plaintext file at `~/.codex/auth.json` or in your OS-specific credential store"; `cli_auth_credentials_store` = `file | keyring | auto | ephemeral`. On WSL without Secret Service use `file` + mode 0600 (`CODEX_HOME` relocates).
- Lifetime: "Codex refreshes tokens automatically during use before they expire." No lifetime stated (UNSETTLED).
- Check: `codex login status` (exit 0 when logged in). API key: `printenv OPENAI_API_KEY | codex login --with-api-key` or per-call `CODEX_API_KEY`.
- "Not logged in" / "usage limit reached" text in `exec --json` output: UNSETTLED (not documented) — measure.

### 4. Limits (https://learn.chatgpt.com/docs/pricing)
- Plus: "local messages per five-hour period" (e.g. 17-180 for GPT-6.2 Sol, 350-3,000 for GPT-6 Luna). "Pro plans currently have no five-hour limit." "Weekly limits may also apply."
- Shared pool: "ChatGPT Work and Codex share pricing, credits, and usage limits." `codex exec` listed as a Plus surface; counts against the same allowance.
- At limit: buy credits or "run extra local chats using an API key." `/status` shows remaining.

### 5. Terms
- Terms of Use (https://openai.com/policies/row-terms-of-use/): apply to "services for individuals"; "Business Terms govern ... our APIs, and our other services for businesses." Forbidden: "Automatically or programmatically extract data or Output"; "make your account available to anyone else"; "circumvent any rate limits."
- Automation with ChatGPT login is documented: ChatGPT-managed auth for teams that "run CI/CD jobs with a Codex user account instead of an API key", but "API keys are still the recommended default for automation" and Enterprise access tokens are "intended for trusted scripts, schedulers, and private CI runners."
- Third-party apps reusing the login: **allowed via official programme** (https://help.openai.com/en/articles/20001542-using-your-chatgpt-plan-in-other-apps-and-sites): Go/Plus/Pro/Business "can choose to use their plan" in participating apps; "You don't need to create or share an OpenAI API key." Programme lists OpenCode/OpenClaw as open-source integrations.
- Personal vs serving others: no text explicitly allows or forbids an internal service whose outputs help coworkers — **UNSETTLED**. Reading: owner using it for own IT work = personal; an always-on service for other employees = a business use -> Business Terms / API key.

### 6. Data
- ChatGPT login (Plus/Pro): "Conversations may be used to improve models unless you turn off training in ChatGPT data controls"; "Your ChatGPT training data controls apply to content processed through Codex" (https://help.openai.com/en/articles/11369540-using-codex-with-chatgpt). Opt-out: ChatGPT Settings > Data controls, or privacy portal. Separate Codex "full environment" training setting reported (verify in Codex settings).
- API key: "usage follows your API organization's retention and data-sharing settings" (API: not trained by default).

---

## B. Google Gemini CLI (`gemini`)

### Verdict
- Owner-only trial with AI Pro login: **NOT POSSIBLE since 2026-06-18** (see headline).
- Company use: **OK only via paid Gemini API key or Vertex/Code Assist Standard-Enterprise** (Cloud / paid API terms).
- Recommendation: do not build a personal-login `gemini` lane. Either (a) Gemini CLI + paid `GEMINI_API_KEY` for production, or (b) trial `agy` (B') owner-only, knowing its terms are stricter on third-party use.

### 1. Install
- `npm install -g @google/gemini-cli` (https://geminicli.com/docs/); pin `@google/gemini-cli@0.71.1` (latest 2026-11-29). Node: registry `engines` = `"node": ">=20"` (https://registry.npmjs.org/@google/gemini-cli/latest). Package not marked deprecated.

### 2. Headless (https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/headless.md)
- Triggered by non-TTY or `-p/--prompt`. `--output-format json` -> fields `response`, `stats`, `error` (optional); streaming JSON events `init, message, tool_use, tool_result, error, result`.
- Exit codes: `0` success, `1` general/API error, `42` input error, `53` turn limit exceeded.
- `--approval-mode`, `-m`, tool disabling: not on that page (refers to CLI reference) — UNSETTLED; moot for personal login.

### 3. Auth (https://geminicli.com/docs/get-started/authentication/)
- Options: "Sign in with Google", "Use Gemini API Key", "Vertex AI" (ADC, service account JSON, Cloud API key).
- Google sign-in "requires a web browser on a machine that can communicate with the terminal"; credentials "cached locally" (path not stated on page).
- Headless: without cached sign-in "you must configure authentication using environment variables."
- Status of unpaid (free) API key after June 18: docs say "unpaid tier and Google One users" moved to Antigravity CLI — UNSETTLED for free API keys; blog names only paid keys as still working.

### 4. Quotas (https://geminicli.com/docs/resources/quota-and-pricing/)
- Historical (pre-cutoff) figures: Google login free "1000 maximum model requests / user / day"; AI Pro 1,500/day; Ultra 2,000/day; unpaid API key 250/day Flash-only. Page: API key is "the only way to ensure your workflow isn't interrupted."

### 5. Terms (https://geminicli.com/docs/resources/tos-privacy/)
- Terms per auth: Google account individual -> Google ToS; AI Pro/Ultra -> Google ToS + Google One Additional Terms; Code Assist Std/Ent -> Google Cloud ToS; API key -> Gemini API ToS (Unpaid / Paid).
- Third-party reuse of the login: accessing via "third-party software, tools, or services" is "a violation of applicable terms and policies" (OpenClaw named); "may be grounds for suspension or termination."
- Automated use / serving others: not addressed — UNSETTLED.

### 6. Data
- Page does not state training per auth type; opt-out only for "Gemini CLI Usage Statistics." Paid API / Cloud terms are the no-training route (per their own terms; not re-read here — UNSETTLED in this doc).

---

## B'. Antigravity CLI (`agy`) — successor for personal Google logins

### Verdict
- Owner-only trial: **possible, risky.** Supports personal "Free, Pro, or Ultra plan"; but terms forbid third-party tools accessing the service and data is used for research by default.
- Company use: **No on personal login.** Use Gemini Enterprise / Cloud project or `GEMINI_API_KEY` mode.
- Recommendation: if a Google lane is wanted, run `agy` (or `gemini`) with a paid API key / Cloud project, not the owner's AI Pro login.

### Key facts (https://antigravity.google/docs/install?tab=cli, https://antigravity.google/docs/cli/headless.md, https://antigravity.google/terms)
- Install: official installer script to `~/.local/bin/agy` (not npm); version pinning not documented (UNSETTLED).
- Headless: `agy -p "<prompt>" --output-format json --model <slug> --print-timeout 60s [--json-schema <schema>] [--sandbox]`. Unapproved tools are "soft-denied": run continues, exits 0. No flag to disable tools (only allow rules in `~/.gemini/antigravity-cli/settings.json`). Exit: 0 ok; non-zero + stderr reason if no response; `status` field `SUCCESS|ERROR|...`.
- Community reports of empty stdout / hang when stdout is not a TTY (GitHub issues #76, #318 on google-antigravity/antigravity-cli) — must measure before trusting a subprocess lane.
- Auth: over SSH "the CLI initiates a manual URL loop" (open URL elsewhere, paste code). Stored in OS keyring (Linux Secret Service/dbus) — **WSL user without dbus/keyring: UNSETTLED.** Unauthenticated headless run exits with "authentication required". API-key mode: `modelProvider: gemini` + `GEMINI_API_KEY` (env var alone "has no effect").
- Quota: not documented on CLI pages (links to "CLI AI credits") — UNSETTLED.
- Terms: "Using third party software, tools, or services to access the Service" ... "is a breach of this Agreement" (OpenClaw named). Business users "with an API Key in Gemini for business" / Gemini Enterprise get other terms.
- Data: "We use Interactions to evaluate, develop, and improve Google and Alphabet research"; "Google employees and contractors may access, view, review and use Interactions." Opt-out via Telemetry setting, but "Even when your Telemetry is toggled off, Google still uses your data" (for service operation). Do not send factory data through a personal `agy` login.

---

## Still to measure (once lane users exist)
Codex: JSONL event keys, exit codes for not-logged-in / limit / schema failure, whether read-only sandbox still runs shell reads, latency, parallel ceiling under one login, token survival over weeks.
agy (if chosen): non-TTY stdout behaviour, keyring on WSL, quota error shape.

## Sources
- OpenAI: https://learn.chatgpt.com/docs/cli.md, /docs/cli/reference.md, /docs/non-interactive-mode, /docs/auth, /docs/pricing (all under https://learn.chatgpt.com); https://openai.com/policies/row-terms-of-use/; https://help.openai.com/en/articles/20001542-using-your-chatgpt-plan-in-other-apps-and-sites; https://help.openai.com/en/articles/11369540-using-codex-with-chatgpt; https://registry.npmjs.org/@openai/codex/latest
- Google: https://developers.googleblog.com/en/an-important-update-transitioning-gemini-cli-to-antigravity-cli/; https://geminicli.com/docs/ (get-started/authentication, resources/quota-and-pricing, resources/tos-privacy); https://github.com/google-gemini/gemini-cli/blob/main/docs/cli/headless.md; https://registry.npmjs.org/@google/gemini-cli/latest; https://antigravity.google/docs/install?tab=cli; https://antigravity.google/docs/cli/headless.md; https://antigravity.google/terms

---

## Measured 2026-11-30 (Windows, codex-cli 0.166.0, ChatGPT login) — floor picture lane
- Flags in `floormon/userfloors/codex_vision.py`. Two-room synthetic picture: ~11-14 s, about 9k input tokens per call; medium effort + "grid covers the whole picture" gave exact cells (low effort was off in height).
- With `shell_tool`, `unified_exec`, `view_image` etc. disabled, one canary request got no tool event and no file content (single trial, no positive control).
- `--disable code_mode_host` prints a non-fatal "Code Mode is unavailable" error item.
- Not measured: limit / signed-out message text, schema failure, real hand sketches.
