# ComputerUse competitive engineering review

Reviewed 2026-12-17 against [Freefall](https://github.com/walidboulanouar/freefall) and ComputerUse's main branch. This is a code-level comparison, not a claim that either application wins a head-to-head benchmark. Freefall's README describes macOS as its main platform and Windows/Linux as previews. Its own benchmarks include simulated clients and model stubs; they are not comparable to our existing live desktop timing history.

## What Freefall does differently

| Area | Concrete finding in Freefall | ComputerUse before this change | Decision |
|---|---|---|---|
| Fast commands | [instant.py](https://github.com/walidboulanouar/freefall/blob/main/src/freefall/instant.py) recognizes narrowly defined commands, with browser-context checks. | Every task went through Ollama. | **Implemented** a conservative exact-command route for scrolling, page keys, and browser shortcuts. Compound tasks still go to the planner. |
| Capture & settling | [capture/gate.py](https://github.com/walidboulanouar/freefall/blob/main/src/freefall/capture/gate.py), [capture/ring.py](https://github.com/walidboulanouar/freefall/blob/main/src/freefall/capture/ring.py), and [brain/loop.py](https://github.com/walidboulanouar/freefall/blob/main/src/freefall/brain/loop.py) use change gating and frame-aware settling. | Pre- and post-action PNGs; fixed 1.2 s delay on most actions. | **Implemented** in-memory settling with a bounded wait, reuse of a recently verified frame, atomic rolling capture writes, and content-aware image encoding. |
| Accessibility | [Windows client design](https://github.com/walidboulanouar/freefall/blob/main/clients/windows/README.md) describes native UIA cache requests, target re-location, and native patterns. | Per-role UIA enumeration repeated for 16 roles, text matching could select an arbitrary near tie. | **Implemented** single subtree traversal with per-role caps and ambiguous target rejection. Native cached UIA patterns are a next-phase project. |
| Control & safety | [Brain loop](https://github.com/walidboulanouar/freefall/blob/main/src/freefall/brain/loop.py) separates input, safety decisions, refusal and interruption. The Windows client checks focus and releases held inputs. | Pause could leave a stale action; stop waited for a full inference stream. | **Implemented** interruptible inference, re-observation after pause, foreground-window guard, bounded repeated-action detection, and an overlay Pause/Resume/Stop control. No claim of a full safety or consent gate. |
| Planner architecture | [Provider implementations](https://github.com/walidboulanouar/freefall/tree/main/src/freefall/providers), [decision engines](https://github.com/walidboulanouar/freefall/tree/main/src/freefall/decide), and [brain prompt](https://github.com/walidboulanouar/freefall/blob/main/src/freefall/brain/prompt.py) separate planning from quick decisions and support multiple providers. | Ollama vision JSON per action. | Keep local Ollama by default. Implement capability-based provider/strategy abstraction and safe action groups next; do not send screenshots to additional providers by default. |
| Usability | Voice/live flows, native companion, setup and shortcuts are important product features; Windows background execution remains platform-specific. | Desktop app has a minimized runner and status overlay, no voice or private/background mode. | **Implemented** direct overlay controls, Ctrl+Enter, and local commands without model selection. Voice, push-to-talk, onboarding, and native background control follow separately. |
| Verification | [BENCHMARKS.md](https://github.com/walidboulanouar/freefall/blob/main/BENCHMARKS.md) records success, safety, first feedback, actions, costs, and frame counts. | Timing logs and sample prompts, no automated suite. | **Implemented** deterministic Python tests, Windows CI, frontend build check, local route counts, and reproducible codec benchmark. |

The implementation is original and keeps the existing Python/Tauri/React stack and MCP action protocol. Freefall is MIT-licensed; no Freefall source files or assets were imported.

## Phase 1 engineering choices and limitations

- Exact local phrases: `scroll down`, `scroll up 4`, `page up`, `page down`. In verified browser processes only: `new tab`, `open a new tab`, `go back`, `go forward`, `reload page`, `refresh page`, `open find bar`. These acknowledge dispatch, not inferred completion. A compound request uses the vision planner.
- Each planned action is still separately validated. We don't batch uncertain coordinate clicks. The original grid coordinate system and monitor origin are preserved even when JPEG is selected.
- Visual settling observes RGB thumbnails of raw captures. Two stable samples following a visible change can finish early; no visible change waits the original budget. More cheap raw samples can be captured during settling; only the final frame is encoded for verification. Reuse is capped at 500 ms and invalidated when the foreground changes or the user pauses.
- Native-pixel tile sampling selects JPEG only when it appears at least 20% smaller; otherwise use lossless PNG. Selection is a heuristic, not a guarantee of best compression. JPEG keeps dimensions but is lossy. GPU resource collection is refreshed asynchronously rather than blocking each action.
- Pausing cancels active inference and discards the old observation. Stop cancels the inference stream and waits for any already-started blocking OS operation to return. It does not undo actions or guarantee interruption of a native OS driver. The foreground guard is best-effort on Windows; it does not detect every UI change inside a window.
- Identical actions with a nearly unchanged thumbnail or identical failures are stopped after three attempts. This is a fail-safe for stalled planners, not semantic verification. The model still needs to choose correctly.
- Dry run ends after one validated preview because fake actions cannot change the real screen. Rolling screenshots are **not** archival evidence for historical steps. The agent writes `screenshots/agent-current.png` and `agent-planner.png` or `agent-planner.jpg`; manual/MCP captures keep their original paths. Existing logs/screenshots may contain sensitive local data.
- Real Windows UIA, native input, and Tauri overlay interaction must still be exercised on Windows with a real model.

## Offline measurements

Run `python -m unittest discover -s tests -v` and `python -m scripts.benchmark_efficiency --runs 20` from the repository root.

An actual 20-run offline result (Linux, Python 3.12, Pillow 13.0.0; no live desktop/model):

| Fixture / codec | Render + encode median | Image bytes |
|---|---:|---:|
| Flat UI / PNG | 98.98 ms | 134,841 |
| Flat UI / JPEG | 66.33 ms | 479,916 |
| Flat UI / adaptive (PNG) | 99.45 ms | 134,841 |
| High-entropy RGB noise / PNG | 383.87 ms | 6,250,614 |
| High-entropy RGB noise / JPEG | 91.45 ms | 3,647,707 |
| High-entropy RGB noise / adaptive (JPEG) | 107.73 ms | 3,647,707 |

The flat UI shows why a universal JPEG rule is a mistake. The noisy synthetic fixture shows the other extreme; it is not a photo or a representative desktop. The router bypassed 4 of 5 explicit/mixed fixture requests (not an estimate of normal user workload). The two-step loop test requires two captured frames instead of three with a zero-settle fixture. These measurements don't establish live action accuracy, local model token savings or superiority to Freefall.

## Roadmap toward a leading Windows-first computer-use system

1. **Phase 2 — native perception and action safety (first implementation on main).** Bind UIA RuntimeIds and native actions (Invoke, Toggle, Value, Selection), use cached UIA properties and re-resolve target immediately before input; keep screen-grounding fallback. Implement target-window-scoped capture, explicit confirmation for high-impact operations, user-input interruption, and Unicode typing. Evaluate D3D11/Windows Graphics Capture versus MSS on actual desktop workloads.
2. **Phase 3 — planner efficiency.** Introduce provider-neutral planner interface, per-model capabilities, structured output, lightweight no-image decision route for unambiguous accessible controls, and bounded action batches whose individual effects are verified. Support local vision and optional explicitly configured remote APIs. Add provider timing and token telemetry.
3. **Phase 4 — companion UX.** Global push-to-talk, local speech-to-text, command palette, guided setup and permission diagnostics, task cancellation from the overlay and a global emergency shortcut, saved workflows, and a clear task confirmation UX.
4. **Phase 5 — reproducible head-to-head benchmark.** Build fixture apps and fixed tasks for Windows Settings, Explorer, Notepad, browser navigation, spreadsheets, multilingual input and ambiguous commands. Measure task completion, accidental actions, p50/p95 first feedback and action latency, model calls, image bytes, and GPU memory. Compare the same hardware/model/fixture to Freefall and alternative agents. Include interruption, unsafe request, prompt-injection, no-change and app-focus tests. Only market a lead after repeatable results demonstrate it.

Priorities: correct and safe input first; measurable speed second; feature breadth third.


## Phase 2: native Windows control

- UIA observations retain runtime ID, owning process and root HWND (internal metadata, not a model instruction). Before an element action, a fresh UIA hit test re-resolves the exact identity, name, role and enabled/visible state. Native Invoke, Toggle and SelectionItem patterns are preferred for appropriate controls. An unsupported pattern can fall back to a verified click; an uncertain or stale dispatch cannot.
- `set_element_value` uses ValuePattern for verified editable controls and rejects password/read-only controls. It replaces the entire value; regular typing remains separate.
- Windows Unicode input uses SendInput with UTF-16 units (including surrogate pairs), paced per character, with focus/revision/modifier checks. A partial dispatch is not retried. Drags check interruption between segments and release the held button.
- Ctrl+Alt+F12 stops an active task. This is a polling emergency chord, not an exclusive global OS hook.
- **Lock window** (CLI `--window-only`) limits screen capture to the initial foreground window's visible rectangle, filters UIA targets to its HWND, checks pointer targets and stops when focus is lost. This is a composited desktop crop, **not a private capture surface**: overlapping UI can still appear. It is not unrestricted background input.
- **Confirm actions** optionally requires explicit approval for each input through the desktop/overlay. Unique approval IDs prevent stale responses; stop, pause, rejection and timeout prevent execution. Dry run does not send input.
- Remaining native work: D3D11/WGC private window capture, background mode with dedicated process/window isolation, native UIA cached-property traversal, and real interactive Windows checks. The implementation intentionally does not send unscoped background messages or pretend that MSS is GPU capture.

## Phase 3: provider and decision routing

- Provider protocol, streaming Ollama and OpenAI-compatible chat completions; no new SDK dependency. Local is default, remote endpoints need explicit environment consent and HTTPS. Provider model lists are advisory; manual model IDs are supported. The legacy timing field `ollama_ms` now measures planner transport/inference time for either provider.
- Quoted exact UI-label clicks use zero model calls, require unique native identity, and fail closed on ambiguity. Optional text decision routing is intentionally limited to an explicitly named accessible tab on the first step; other actions, low confidence or errors fall back to vision. It does not skip the native action guard or subsequent verification.
- Tests use mock HTTP streams and native-element fixtures; actual inference, third-party compatibility and interactive latency remain unmeasured. Arbitrary generated action batches and provider-specific token accounting are deferred until verification is reliable.

## Phase 4: companion usability

- Quick command templates, user-named saved task prompts, explicit load/edit/run flow and platform, capture-directory and optional voice dependency diagnostics.
- Optional lazy-loaded, cached local faster-whisper model; bounded microphone recording, no audio file, no network download at runtime, review before execution, cancellation discards results. A running CPU transcription can finish in the background after cancellation; it cannot start a desktop task.
- Windows capture storage uses the user's local app-data directory and the Tauri asset scope is limited to that directory rather than a developer-specific drive.
- Voice input is optional and click-to-record, not a global push-to-talk hook. Native microphone permissions, actual transcription quality and installed Tauri asset access are not verified by the offline tests. Saved prompts are not verified multi-action macros.

## Phase 5: task benchmark and competitive validation

`python -m scripts.benchmark_tasks --runs 5` runs ten deterministic scenarios through
the actual agent loop. It measures status, expected input sequence, unexpected input,
planner calls, encoded screenshot bytes, capture count, p50/p95 first feedback/action
and total time. CI smoke-runs the suite. JSON reports support baseline comparisons.

One actual 5-run-per-scenario offline sample: **50/50 cases passed; zero unexpected
simulated inputs**. The local scroll and exact label scenarios each made zero model
calls and generated zero planner image bytes. The text-route scenario made two
scripted planner calls (one text-only, one vision verification); it sent one
encoded image instead of two in the vision-only route. These are mocked
transport/desktop measurements, not actual model accuracy or end-to-end latency.

See [benchmarks/README.md](../benchmarks/README.md) and the local browser fixture for
repeatable live testing against Freefall and other agents. The competitive
claim remains unproven until the same models and hardware are tested interactively.
