# Release notes

## 0.0.0 — 2026-12-06

This release packages the current desktop app without changing detection scoring, statistical thresholds, or batch sizes.

- Includes the rebuilt desktop application and standalone detection engine.
- Preserves local connection discovery, API and conversation tests, reference management, history, and failed-response diagnostics.
- Preserves English and Chinese interfaces, with day and night themes.
- Provides macOS DMG and ZIP distributions, manifests, verification records, and SHA-256 checksums.
- Uses an explicit runtime file allowlist to exclude development records, test configurations, history databases, and local credentials.
- Keeps the release directory flat, with build working files stored separately.
- Provides all distribution documentation and document filenames in English.

### Local connection fixes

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
