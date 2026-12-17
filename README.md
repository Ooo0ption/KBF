# ModelMonitor Desktop

[Download for macOS on Apple Silicon](https://github.com/Ooo0ption/KBF/releases/latest/download/ModelMonitor-mac-arm64.dmg) · [ZIP, checksums and release notes](https://github.com/Ooo0ption/KBF/releases/latest)

ModelMonitor is a local desktop app for comparing model responses against reference probes. It provides local connection discovery, direct API tests, copy-and-paste tests, a reference library, history, and diagnostic exports. The interface supports English and Chinese, with day and night themes.

**Current version:** 0.0.5

**Supported release:** macOS 13 or later, Apple Silicon (arm64)

This build is ad-hoc signed and has not been signed with an Apple Developer ID or notarized. Test results describe reference disagreement; they do not establish model identity or prove that a provider has substituted a model.

## First launch: macOS cannot verify the app

If macOS says it cannot verify whether ModelMonitor contains malware, the app has been blocked because this build is not Apple-notarized. This warning alone does not mean that the DMG is damaged or that malware has been detected.

Only proceed if you trust the download source and have verified that the files have not been modified. For this specific warning:

1. Click **Done** to dismiss the warning instead of **Move to Trash**.
2. If you have not already done so, move `ModelMonitor.app` into **Applications** and try opening it there.
3. Open **System Settings → Privacy & Security** and scroll down to the security section.
4. Find the message about ModelMonitor being blocked and click **Open Anyway**.
5. Confirm **Open** when prompted. macOS records an exception for this app so you can open it normally afterward.

These steps follow [Apple's instructions for opening an unnotarized app](https://support.apple.com/en-us/102445). Do not disable system-wide security protections.

Using the ZIP instead of the DMG does not resolve this warning: macOS checks the app inside either format. This release is suitable for testing with explicit user approval. Developer ID signing and Apple notarization remain necessary to resolve this verification issue for general distribution.

## Getting started

1. Open the DMG and drag `ModelMonitor.app` into Applications, or extract the ZIP and move the app there. The detection engine is included; end users do not need Python or Node.js.
2. **Local connections:** select a discovered Codex, Claude Code, or Kimi CLI configuration and a reference model. Run a preflight, review the estimate, then start the test. Missing or unsupported authentication is shown as unconfirmed. The Codex account route requires a locally installed and signed-in Codex CLI.
3. **API test:** enter the endpoint, credentials, and requested model. Run a preflight to check connectivity and estimate cost, then start the audit. Explicitly saving a key can use operating-system credential protection. Reading an existing local configuration does not require saving its key again.
4. **Conversation test:** copy the probes into the target conversation, then paste the complete response back into ModelMonitor for local comparison.
5. **Settings:** locate your reference and log folders, export history and diagnostics, or change language and appearance. Add reference JSON files to **My reference files**, then refresh the library.

For **API test** and manually added **Local connections**, paste the provider’s base URL or full endpoint. Keep any version path such as `/v1` or `/api/plan/v3`. ModelMonitor adds only the missing protocol suffix (`/responses`, `/chat/completions`, or `/messages`). For example, `/api/plan/v3` with OpenAI Responses becomes `/api/plan/v3/responses`. If you see HTTP 404, check the path, protocol and model name.

All costs are estimates based on the corresponding OpenRouter model price. They are not provider invoices or subscription deductions. Preflight requests may also consume credits. Missing prices or usage are shown as unknown.

Bundled references ship with the app. User references, history, and logs are stored in the application data directory and survive app upgrades. The client takeover page is currently hidden; the underlying takeover and restore functionality remains available in the code. A local connection test is not continuous monitoring of all client traffic.

Default full-test limits are **100 requests and 500,000 tokens**. Codex official-account tests retain a **1,000,000-token** default. Preflight and audit usage count toward the total; preflight retains its separate smaller cap. You can adjust these limits in the test budget settings. Changing these limits does not increase a confirmed audit estimate. A resumed task keeps the original spending cap, completed batches and previous usage.

API batches share up to **90 output tokens per question**. One question allows 90 output tokens and ten allow 900. Preflight attempts share one sample's output allowance. A truncated answer stops the test without an automatic retry. If reasoning consumes the allowance, the app pauses. You can still use conversation testing.

The preflight charge is separate from the estimated audit cap. Each audit request, including a retry, reserves room in the original estimate before it is sent. Reservations cover the largest input observed so far and the requested output limit. Longer API prompts also reserve one token for each additional UTF-8 byte over the sample length when this raises the input estimate. Near the cap the app waits for pending usage, reduces the API output limit or stops. Native Codex controls its own output, so the app reserves a sample per request. Unknown prices use the displayed token limit. If the sample usage cannot be verified, the app blocks the audit.

The app uses OpenRouter text rates for estimates. A provider may apply different rates, add hidden input or exceed its requested output limit. A request already in flight can consume more than reserved. Use a provider-enforced spending limit for a binding billing cap.

## Understanding test duration

For API connections, a successful first sample checks the endpoint, inspects Thinking metadata, and estimates usage in one model request. An incompatible parameter, reasoning after a request to disable it, a malformed answer, or a temporary network failure may require more attempts. Preflight usage counts toward the task budget. A full audit uses fresh answers and can run two batches at a time. Native Codex account tests remain sequential.

For local API connections and API tests, ModelMonitor requests reasoning off where available, then tries Minimal or Low as supported. Models known to require reasoning, including Claude Opus 5.5, start at Low. A complete, metered sample may contain reasoning at Minimal or Low. The audit and any resumed batches keep the accepted setting and the original cap. The app stops if the endpoint rejects all supported controls. Task details distinguish the requested effort from evidence returned by the provider. A gateway may ignore a request or omit reasoning usage.

With a compatible Codex CLI, ModelMonitor starts a private worker and gives each batch a new temporary conversation. A successful preflight can keep that worker available for up to two minutes. The worker exits after an audit, a cancellation, a failure, or an account change. If the CLI cannot start the private worker, the app can use a separate CLI invocation for each batch.

Direct APIs and supported Claude Code and Kimi CLI connections share the local engine. Each concurrent request gets its own HTTP session. The engine keeps at most two idle sessions for up to two minutes and clears cookies after each request. A server may close its connection sooner. In the task log, `worker_reused` identifies a warm Codex process and `session_reused` identifies a reused HTTP session. Each batch still needs a fresh model response.

Task details show elapsed time, network time, retry waits, and other work. For new API tests, overlapping requests count once and retry waits exclude time when another request was active. Network time includes service processing and generation. A terminal command that prints the first streamed token measures a different interval from the app, which needs the complete answer to validate a batch. For a fair comparison, use the same route, model, prompt, settings, and full response.

## Local connection troubleshooting

### Local connection discovery may be incomplete

Automatic discovery currently covers supported Codex, Claude Code, and Kimi CLI configuration locations. It may miss connections configured in custom directories, project-specific settings, terminal environment variables, or other launch-time overrides. The discovered list is not a complete inventory and does not confirm which connection a running client is actually using. A missing connection does not mean that you are signed out or that the connection is invalid.

The path shown on a connection card identifies its source. **Default config** reflects the file on disk. **Ready to test** means the app found the required settings. Preflight checks the actual endpoint. If you change the default model, account, or configuration file, refresh the list and run a fresh preflight.

If your connection is missing, refresh **Local connections**. For a supported API connection, use the **+** button in **Discovered connections** to add it manually. If your configuration or login method cannot be used for automatic testing, use **Conversation test**: copy the probes into your client and paste the complete response back into ModelMonitor. You do not need to supply an API key for a conversation test.

- **Codex is signed in, but not found:** refresh Local connections. ModelMonitor searches common Homebrew, nvm, fnm, Volta, mise, asdf, pnpm, and custom npm-prefix locations, even when launched from Finder with a limited PATH. For npm installations it also supplies the Node runtime next to the selected launcher. A missing or unlaunchable executable is reported separately from an installed version older than 0.172.0. Signing in again does not fix a missing executable.
- **Claude Code subscription login:** automatic tests through Claude subscription or managed-account login are not supported in this build. A missing API key does not establish that you are signed out. Select **Go to conversation test**, copy the probes into Claude Code, and paste the response back for comparison. Existing third-party API-key configurations, such as a configured Kimi endpoint, remain supported. ModelMonitor does not extract subscription tokens or open the system keychain to inspect this login.

## Updating reference probes from GitHub

1. Open **References** and select **Update from GitHub**. You can continue using the app during the check.
2. When the update finishes, expand a model family and choose **Use for test**. You can still select older versions in the test form.
3. To switch folders, expand **Update source**, paste a trusted public folder link such as `https://github.com/OWNER/REPO/tree/main/probes`, and choose **Update from GitHub**. The app saves the link after a successful check. **Restore default** fills in the project's original URL.

The default source is the [KBF probe library on the main branch](https://github.com/Ooo0ption/KBF/tree/main/probes). It includes standalone JSON files in `probes/reference/` and `probes/reference_YYYYMM/`. New monthly collections are discovered on the next check. Experimental and generated folders are excluded. For a custom public GitHub folder, the updater reads JSON files directly inside the selected folder.

Updates are manual. ModelMonitor reads the directory from GitHub and downloads changed files from `raw.githubusercontent.com` without GitHub credentials or model requests. It checks each Git file ID and validates the reference format before committing the entire update to the local database. A failed check leaves your library intact. Existing test selections, user files and history stay in place. The ↻ button reloads local files only.

### Manual download and import

1. Download the actual JSON file from GitHub using its raw-file download option. Do not save the GitHub HTML preview as a `.json` file. If you download the repository ZIP instead, extract it first and locate `probes/reference/` or the desired monthly collection.
2. In ModelMonitor, open **Settings → My reference files → Open folder**.
3. Copy or drag the downloaded `.json` file directly into that folder. Do not leave it inside a ZIP archive or a nested folder.
4. Return to **References** and click **Refresh references**.
5. Select the model and reference version in the detection page. You can now use it for a conversation, API, or supported local connection test.

You can also use the import button on the **References** page to select a downloaded reference JSON file. For references exported by another ModelMonitor installation, import the complete exported JSON asset so its reference and calibration metadata stay together.

The default macOS user-reference directory is:

```text
~/Library/Application Support/modelmonitor-desktop/references/
```

Prefer the folder opened from Settings, which shows the directory used by your installation. User references survive app upgrades. Do not modify files inside `ModelMonitor.app`; bundled references can be replaced during an update.

### If a reference does not appear

- Confirm that the download is valid JSON with a `.json` extension, not an HTML page, archive, or file in a nested directory.
- Check **Reference files not loaded** on the References page for rejected files, then refresh again after the copy finishes.
- Use a complete supported reference containing `reference_model`, a nonempty `probes` array, and valid numeric reference answers in supported domains. A list of questions alone is not a reference file. Files larger than 32,000,000 bytes or containing more than 20,000 probes are rejected.
- Identical reference contents are deduplicated, so adding another copy does not create another model entry. Check the model and version selectors rather than relying on the filename alone.
- A reference can load but still lack a usable baseline. Keep the supplied self-test/calibration data; do not invent or alter baseline counts to force a result. Use reference maintenance to obtain a valid baseline when needed.

### Contributing reference files

To make a new reference available to other users, propose its JSON file in a [KBF reference collection on the main branch](https://github.com/Ooo0ption/KBF/tree/main/probes). Include the model/version, acquisition method, and relevant self-test information with your contribution. Do not include API keys, account tokens, private conversation content, or local connection files.

Publish standalone reference JSON files directly in the selected directory. Keep other JSON files and exported bundles elsewhere. Include the reference timestamp and a valid self-test for automatic testing. Use a branch name without slashes. Each update accepts up to 64 MB of changed files. Custom folders must have fewer than 1,000 directory entries. Uploading new probes to that folder does not require rebuilding the app. The app never uploads local references.

## Interpreting results

- The app displays an error rate and a CP99 threshold. Here, error rate means disagreement with the reference answers, not factual accuracy.
- Thinking behavior, output limits, probe layout, context, and reference acquisition conditions can affect results. A shared model name does not guarantee identical upstream execution conditions.
- API tests currently use up to 10 probes per domain batch and at most two concurrent batches. Codex account tests run batches sequentially. Completed batches are checkpointed for supported resume operations.
- A preflight that accepts a Thinking-disable parameter does not guarantee that every subsequent response has Thinking disabled. Compare the recorded strategy, reasoning evidence, and response completeness before comparing results across tasks.
- Failed validation saves the visible response, batch, probe indices, and failure reason. Each response is limited to 16,384 characters, with truncation marked and credentials redacted. Successful responses are not additionally written to diagnostic logs, and hidden Thinking content is excluded. Earlier failures cannot be reconstructed. Review logs before sharing them.

## Feedback

If you encounter any bugs, please share your feedback and suggestions. Include the app version, steps to reproduce, and relevant redacted logs when available.

## Development and validation

```sh
npm ci
npm run setup
npm run build
npm test
npm start
```

Build the Python engine on the target platform before distribution; do not reuse binaries from another architecture. Node dependencies are locked in `package-lock.json`. Release manifests record build-tool versions, bundled reference hashes, and verification results.

```sh
npm run package:mac
npm run test:release
npm run package:release
```

`test:release` uses isolated data directories, synthetic account fixtures, and loopback model services. It does not use real accounts or paid model requests. The older `test:mac` and `test:ui` scripts retain assertions for previous layouts; use `test:release` for current packaged acceptance. Build and test working files are excluded from distribution.

After building on macOS arm64, run `node scripts/benchmark-desktop-latency.cjs` to compare three UI preflights against curl using identical sample bodies on a local test server. It also checks an eight-batch audit with alternating delays. Set `MODELMONITOR_EXECUTABLE` to compare another build. The benchmark uses temporary data and synthetic credentials.

The packaging command requires an empty `release/` directory to avoid silently overwriting published artifacts. Move or explicitly remove previous release files before generating replacements.

## Publishing on GitHub

Upload the installers and supporting files in `release/` as GitHub Release assets. Binary installers do not need to be committed to the source repository.

Tag the matching commit on the [KBF desktop branch](https://github.com/Ooo0ption/KBF/tree/desktop) using the `desktop-vX.Y.Z` convention and publish the installer files to [KBF Releases](https://github.com/Ooo0ption/KBF/releases). The local directory and installer filenames do not need a version suffix; the app and manifest retain the version. Commit the intended source changes before creating the tag so GitHub's generated source archive corresponds to the installer. Uncommitted local changes are not automatically included in that archive.

Windows build entry points remain in the source, but this release validates only macOS arm64. No Windows or Intel Mac installer is provided by this build.

## Project layout

| Path | Purpose |
| --- | --- |
| `apps/desktop/` | Electron shell and bilingual interface |
| `engines/kbf/` | Local engine, requests, estimates, validation, recovery, and logs |
| `resources/references/` | Bundled reference files |
| `scripts/` and `tests/` | Packaging and isolated validation |
| `docs/release/` | Installation guide, changelog and third-party notices |
| `build/package/` | Uncompressed app and build working files; not release assets |
| `release/` | Installers, documentation, manifest, verification, and SHA-256 checksums |

The release directory contains no version subdirectory, old app backups, or build working files.

## Third-party notices

See `engines/kbf/UPSTREAM.md` for KBF source attribution and modifications. The original license is preserved in `engines/kbf/upstream/LICENSE`. Third-party runtime licenses ship with the app.

The project has not specified an overall open-source license. Creating a binary distribution does not itself grant a source-code license.
