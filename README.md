# ModelMonitor Desktop

[Download macOS installers — desktop-v0.0.0](https://github.com/Ooo0ption/KBF/releases/tag/desktop-v0.0.0)

Installers, checksums, and release reports are attached to the GitHub Release.

ModelMonitor is a local desktop app for comparing model responses against reference probes. It provides local connection discovery, direct API tests, copy-and-paste tests, a reference library, history, and diagnostic exports. The interface supports English and Chinese, with day and night themes.

**Current version:** 0.0.0  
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

All costs are estimates based on the corresponding OpenRouter model price. They are not provider invoices or subscription deductions. Preflight requests may also consume credits. Missing prices or usage are shown as unknown.

Bundled references ship with the app. User references, history, and logs are stored in the application data directory and survive app upgrades. The client takeover page is currently hidden; the underlying takeover and restore functionality remains available in the code. A local connection test is not continuous monitoring of all client traffic.

## Local connection troubleshooting

### Local connection discovery may be incomplete

Automatic discovery currently covers supported Codex, Claude Code, and Kimi CLI configuration locations. It may miss connections configured in custom directories, project-specific settings, terminal environment variables, or other launch-time overrides. The discovered list is not a complete inventory and does not confirm which connection a running client is actually using. A missing connection does not mean that you are signed out or that the connection is invalid.

If your connection is missing, refresh **Local connections**. For a supported API connection, use the **+** button in **Discovered connections** to add it manually. If your configuration or login method cannot be used for automatic testing, use **Conversation test**: copy the probes into your client and paste the complete response back into ModelMonitor. You do not need to supply an API key for a conversation test.

- **Codex is signed in, but not found:** refresh Local connections. ModelMonitor searches common Homebrew, nvm, fnm, Volta, mise, asdf, pnpm, and custom npm-prefix locations, even when launched from Finder with a limited PATH. For npm installations it also supplies the Node runtime next to the selected launcher. A missing or unlaunchable executable is reported separately from an installed version older than 0.172.0. Signing in again does not fix a missing executable.
- **Claude Code subscription login:** automatic tests through Claude subscription or managed-account login are not supported in this build. A missing API key does not establish that you are signed out. Select **Go to conversation test**, copy the probes into Claude Code, and paste the response back for comparison. Existing third-party API-key configurations, such as a configured Kimi endpoint, remain supported. ModelMonitor does not extract subscription tokens or open the system keychain to inspect this login.

## Adding new reference probes from GitHub

Get reference files from the [ModelMonitor GitHub repository](https://github.com/Ooo0ption/KBF/tree/desktop). In the repository, open `resources/references/` and choose the `.json` file for the model and reference version you want to test.

### Download and load a reference

1. Download the actual JSON file from GitHub using its raw-file download option. Do not save the GitHub HTML preview as a `.json` file. If you download the repository ZIP instead, extract it first and locate `resources/references/`.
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

To make a new reference available to other users, propose its JSON file under `resources/references/` in the [project repository](https://github.com/Ooo0ption/KBF/tree/desktop). Include the model/version, acquisition method, and relevant self-test information with your contribution. Do not include API keys, account tokens, private conversation content, or local connection files.

Adding a file to your local reference folder does not upload it to GitHub, and the app does not automatically download new GitHub references. Future updates can be installed using the same download-and-refresh steps.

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

The packaging command requires an empty `release/` directory to avoid silently overwriting published artifacts. Move or explicitly remove previous release files before generating replacements.

## Publishing on GitHub

Upload the installers and supporting files in `release/` as GitHub Release assets. Binary installers do not need to be committed to the source repository.

GitHub Releases still require a Git tag, such as `v0.0.0`. The local directory and installer filenames do not need a version suffix; the app and manifest retain the version. Commit the intended source changes before creating the tag so GitHub's generated source archive corresponds to the installer. Uncommitted local changes are not automatically included in that archive.

Windows build entry points remain in the source, but this release validates only macOS arm64. No Windows or Intel Mac installer is provided by this build.

## Project layout

| Path | Purpose |
| --- | --- |
| `apps/desktop/` | Electron shell and bilingual interface |
| `engines/kbf/` | Local engine, requests, estimates, validation, recovery, and logs |
| `resources/references/` | Bundled reference files |
| `scripts/` and `tests/` | Packaging and isolated validation |
| `build/package/` | Uncompressed app and build working files; not release assets |
| `release/` | Installers, documentation, manifest, verification, and SHA-256 checksums |

The release directory contains no version subdirectory, old app backups, or build working files.

## Third-party notices

See `engines/kbf/UPSTREAM.md` for KBF source attribution and modifications. The original license is preserved in `engines/kbf/upstream/LICENSE`. Third-party runtime licenses ship with the app.

The project has not specified an overall open-source license. Creating a binary distribution does not itself grant a source-code license.
