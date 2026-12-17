# KBF source

Source: https://github.com/Ooo0ption/KBF
Commit: `6b4c403def2498cb92b7bd51ad958ddee5b3d06f`
License: Apache-2.0; original license retained in upstream/LICENSE.

The upstream Python files include product patches. The desktop adapter shares the
90-token per-question API limit with KBF cloze requests and strategy discovery.
The desktop skips the legacy expanded discovery request. An output limit stop
ends the batch without a second attempt or a higher allowance.
These limits do not affect scoring or the contents of the reference files.

`generate_probes.py` accepts `MODELMONITOR_GENERATED_DIR` for its scratch directory,
so packaged applications never write into their installation directory. No method
or scoring rules were changed. The initial 44 JSON
references and the additional file described below are bundled with the app. Product
code imports the original domain definitions, match rules and statistical scorer.
The desktop adds strict numbered-input validation, environment-bound calibration,
immutable reference identifiers, cost admission and a separate public-report layer.
Public source does not contain the author's private manual implementation.


Desktop 0.2.0 uses method profile `kbf-6b4c403-desktop-v2`. The adapter
reconstructs the original fixed system prompt, temperature 0 and domain batches
of 10, and applies the upstream thinking strategy to the upstream payload messages.
Strategy discovery is budgeted; the documented native DeepSeek thinking controls
avoid discovery requests. Known reported usage settles reservations; missing usage
retains conservative reservations.

For the API profile, bundled `target_results` self-test counts provide the default
baseline; all 44 references were compared with the original statistical scorer.
Their acquisition metadata is incomplete. This permits a bounded reference
comparison, not a claim of model identity or equivalent collection conditions.
The 0.2.0–0.2.4 adapter categorically blocked published baselines in chat.
That product restriction is superseded by the 0.2.5 paste-v2 comparison below. The separate
`chat-numbered-v2` input template is product-owned; equivalence to the unavailable
private manual implementation remains unverified. Old records remain readable,
but incompatible environment/method calibrations are not reused automatically.

## 0.2.5 method and product correction

Paper source: https://arxiv.org/html/2605.29524v3, Section 4.2 and Appendix D R7.
R7 parses inline agent replies and applies the standard test against an API
reference baseline. It does not require each user to enroll a separate
client/reasoning-label baseline. This evidence is configuration-specific, not
validation of every client, model, context or layout.

The current paste-v2 adapter compares numbered replies with the ordered reference
answers through the unchanged domain matcher and original compute_verdict.
It uses the reference's stored self-test total/hamming; a product-generated
reference may instead use its separately saved standard-profile reference self-test.
The target replies are never used to enroll or update that self-test. A recorded
manual environment describes the input path, not the acquisition environment of
reference statistics. Its source and applicability limitation are explicit.

The statistical METHOD remains kbf-6b4c403-desktop-v2: no threshold, confidence
bound, denominator, domain tolerance or score formula changes. The input_profile
is paste-v2, so old paste-v1 or environment-bound records retain their behavior.
Paste comparison bindings are not exported as newly acquired calibrations;
reference assets retain the actual enrollment self-tests and original reference.

Missing/invalid reference self-test, under-50% effective coverage and ambiguous
numbering still prevent a conclusion. Common Markdown wrappers and number-free
explanations are accepted, while unaligned numeric lines identify source line
numbers and block evaluation. The desktop shows the error rate and the reference bound.
The comparison cannot establish model identity. A result is a comparison against
that reference baseline, not certification of chat configuration equivalence.

## 0.2.18 user-supplied reference

The initial 44 references are now supplemented by the user-provided
`claude-opus-5.5_20261202.json` (anthropic/claude-opus-5.5, 498 probes).
Its stored self-test has total=497 and hamming=9. Acquisition
was not rerun by this app. SHA-256:
`8ab7633855809097a8166ee10c5f6da9e2b90f52a1bac897c25bf9a8871af6dd`.
