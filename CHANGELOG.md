# Release notes

## 0.0.6 — 2026-12-17

- Display preflight cost and token estimates for planning. Full tests can exceed them. Forecasts no longer reduce a batch's output or block the next request.
- Leave request and token limits blank for an unrestricted full test. Explicit limits, preflight safeguards, retry limits and per-question output limits remain available.
- Resume audits paused by earlier forecast checks. The app retains completed answers, records cumulative usage and requests only unfinished batches.
- Show unknown costs when prices or usage are unavailable. A price change alone no longer blocks a resumed test.

## 0.0.5 — 2026-12-17

- Choose **References → Update from GitHub** to retrieve new versions from the public KBF probe library. The app checks each download before adding it and keeps existing references and history. You can also choose a different public GitHub folder.
- API preflight tries to disable reasoning when the provider supports it. Where needed, it tries Minimal or Low. Claude Opus 5.5 starts at Low. The audit and resumed batches reuse the accepted setting within the original budget.
- Keep full endpoint paths when a user pastes an API URL. If the route fails, the app suggests checking the address and protocol.
- Compare the requested reasoning level with the evidence returned by the provider in task details. A provider may ignore or omit reasoning settings.

## 0.0.4 — 2026-12-15

- Limit API output to 90 tokens per question and stop on truncation. Warn when Thinking may have consumed the allowance.
- Enforce the preflight estimate across audit batches, concurrent requests, retries and resumptions. An unmetered sample blocks the audit.
- Show the preflight expense separately and the remaining audit allowance in task details. Prices are estimates. Actual provider billing may differ.

## 0.0.3 — 2026-12-15

- Increase the initial API output limit from 80 to 100 tokens per question. Allow 120 per question on the existing retry only when the response stopped at the output limit.
- Keep request and token budgets unchanged. Skip the expanded discovery request that desktop audits could never accept.
- Record the active limit on retries and preserve the truncation details when a parallel batch finishes later. Existing checkpoints can still resume.

## 0.0.2 — 2026-12-14

- Reuse a private Codex process across batches and for up to two minutes between a successful preflight and its audit. Each batch starts an independent, ephemeral thread with its own one-request limit. A compatible installed CLI is required for reuse.
- Share the local worker threads and reuse eligible HTTP sessions for direct APIs, Claude Code and Kimi CLI configurations. Discard cookies between requests and isolate distinct routes and credentials.
- Track worker reuse, catalog cache hits, request setup time and HTTP session reuse in task logs. Transport reuse depends on server support for persistent connections.
- Preserve ten-probe batches, request budgets, per-batch checkpoints, retry limits and scoring rules.

## 0.0.1 — 2026-12-14

This release packages the current desktop app without changing detection scoring, statistical thresholds, or batch sizes.

- Includes the rebuilt desktop application and standalone detection engine.
- Preserves local connection discovery, API and conversation tests, reference management, history, and failed-response diagnostics.
- Preserves English and Chinese interfaces, with day and night themes.
- Provides macOS DMG and ZIP distributions, manifests, verification records, and SHA-256 checksums.
- Uses an explicit runtime file allowlist to exclude development records, test configurations, history databases, and local credentials.
- Keeps the release directory flat, with build working files stored separately.
- Provides all distribution documentation and document filenames in English.

### Performance and diagnostics

- Use one sample request for API connectivity, Thinking checks, and cost estimation when the first strategy works. Preserve retry limits and count every attempt against the budget.
- Start the next batch when a slot opens. Keep the two-request limit, ten-probe groups, checkpointing, and sequential native Codex execution.
- Fetch progress for running tasks without repeatedly scanning local clients. Update open task details when results become available.
- Count concurrent network intervals once in task details. Keep the per-request totals in exported diagnostics.
- Respect edits to the requested model. Changing endpoints or protocols detaches the saved API connection so its key cannot be reused silently.

### Local connection fixes

- Recheck the default configuration before testing. Follow changed file links, keep Codex authentication relative to its configuration directory, and reject a stale Kimi source.
- Show the configuration source, distinguish an unknown model from a missing credential, and leave unsupported routes unconfirmed. Malformed configuration files no longer block the remaining clients.

- Raise the default full-test token limit from 100,000 to 500,000, retain 1,000,000 for native Codex accounts, and apply current defaults when resuming a local task from history. Request limits, explicit budget controls, and preflight caps remain in place.

- Guide all unavailable local configurations to conversation testing with a direct button; keep the specific cause in expandable details.

- Discover Codex in common version-manager and custom npm-prefix installations when launched from Finder, and supply the corresponding Node runtime.
- Distinguish a missing/unlaunchable Codex executable from an outdated version instead of suggesting an unnecessary upgrade or sign-in.
- Identify unsupported Claude subscription/managed authentication separately from missing API credentials, with a bilingual shortcut to conversation testing. Automatic subscription testing is still unsupported; existing API-key routes are unchanged.
- Validate these paths with isolated configuration fixtures, local mock services, and packaged UI checks; no paid account requests are used.

### Known limitations

- This build supports macOS arm64 and is not Apple-notarized. Windows and Intel Mac builds were not produced or validated for this release.
- Providers may ignore Thinking-disable parameters. Different strategies or insufficient output budgets can significantly affect comparisons.
- Original reference acquisition conditions are incomplete. Results support a limited reference comparison, not model identity certification.
- Live service availability, account access, and charges depend on the provider. Release acceptance uses simulated model services rather than paid requests.

### Feedback

Bug reports and suggestions are welcome. Please include the app version, reproduction steps, and relevant redacted logs when available.
