# Gemini Interactions integration

The app uses `google-genai==3.11.0`. It calls `client.interactions.create()` for
story narration, New Game phases and repairs, and generated images.
Install the pinned dependencies with `.venv\Scripts\python.exe -m pip install -r requirements.txt`.
The standard and lightweight packaging recipes collect the SDK's API modules.

## Decisions before generation

`client.decisions.create()` uses `gemini-decision-2` on `v1beta`. It batches the
context tags and D20 questions with the same compact scene input. The application
selects saved skills and rolls checks locally. Queued actions can each receive an
ability check, an attack roll, and a saving throw where distinct rolls are warranted.
Python resolves any branch against the actual outcome of the earlier action.

Private travel assessments batch directional safety, weather, and arrival music.
Local travel requires at least 0.90 probability of a safe route. Weather choices
include saved weather and a list of common conditions. Arrival tracks come from
the current catalog. A failed turn decision uses the existing story retry flow.
A failed route assessment leaves travel available through the normal story flow.
Decisions has its own model and service safety filtering. The text model, thinking,
response length, and safety preferences apply to the Interactions requests.

## Conversation and request behavior

Requests set `store=False`. SQLite saves and the existing context builder remain
authoritative: each request sends its current context, system rules, and settings.
No interaction IDs are used to chain conversations, so loading, branching, or
repairing a save does not depend on Google's retained conversation state.
Interaction IDs and status are recorded in content-free benchmark attempts.

Structured JSON uses `response_format` with a text MIME type and JSON schema.
Thinking level, token limits, and disabled tool choice use `generation_config`.
Safety settings translate the existing UI choices to Interactions category types
and lowercase thresholds. The app exposes harassment, hate speech, sexually
explicit, and dangerous content controls. The obsolete Civic Integrity option
is removed; old save/template values are ignored, and saved opening request
configs drop `civic_integrity` before transport. The Developer API rejects that
Enterprise-only category even though the SDK accepts it.
Story requests expose no tools and allow only text.
Only completed interactions can be accepted; unfinished responses cannot commit
state even if their partial output happens to contain valid JSON.

The existing compact story schema, full local validation, schema fallback,
and bounded repair behavior remain in place. Safety-blocked requests do not
trigger a schema fallback. New Game repairs remove the hard token cap while
preserving other settings. Images use an image response format with aspect ratio
and size controls; the SDK's `output_image` supplies base64 data and MIME type.
Speech continues to use the local narration engines.

Schema fallback requires an error identifying the response schema, rather than
any HTTP 400. Permanent client errors stop both transport retries and New Game
response repairs; an invalid setting cannot be repaired by generating different
prose. The HTTP status takes precedence over numbers in the error message when
classifying transient failures. Opening failures retain the request and display
the provider reason in the retry panel.

## Models and accounting

The New Game catalog covers current stable text and image models, including Gemini 4
Carbon, Neon, Hydrogen, and Nano Banana 3. Defaults are Gemini 3.5 Flash-Lite for text
and Nano Banana 2 Lite for images. Older Flash and Argon choices migrate to their
documented replacements. The picker and benchmark estimates share the standard API
rate catalog, including the January 1, 2027 change for Gemini 3.6 and 3.8 Flash.
AI Adventure requests 1K output for every generated image.

The benchmark log retains its existing field names and categories. Values now
come from `interaction.usage`; missing values remain unknown. Output and thought
tokens remain separate, including in cost estimates. New models without a
reviewed price remain marked as having incomplete cost information.

The SDK clients use `retry_options.attempts=1`. The application measures and manages
Interactions retries. Decisions requests use an eight-second timeout and fall back
after a failure. The benchmark log records the API, model, latency, and token usage
for each request. Decisions charges for input only.

## Verification

`tests/AI_Tests/test_gemini_interactions.py` runs the installed SDK through an
in-memory HTTP transport. It checks Decisions batching and answer mapping along
with serialized Interactions requests, response helpers,
errors and retry limits, schema fallback, completion status, images, and usage.
Existing service, repair, save, metrics, and UI tests cover the application flow.
These tests make no paid requests. Live provider behavior and a packaged
executable require separate validation.

References: [Interactions overview](https://ai.google.dev/gemini-api/docs/interactions-overview),
[migration guide](https://ai.google.dev/gemini-api/docs/migrate-to-interactions),
[model catalog](https://ai.google.dev/gemini-api/docs/models),
[Decisions API](https://aistudio.google.com/docs/decisions-api).
