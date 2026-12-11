# Failure taxonomy for eval triage

Assign every inspected failing case to **one primary bucket** based on its **first failure** in
the full trace. If a case hits multiple failures, classify by the earliest causal break and note
secondary symptoms separately.

## 1. `infra-harness` — plumbing failed before a scorable model outcome

The system under test did not receive a fair turn, or the evaluation runner corrupted the trial.

**Tells in the trace:**
- HTTP 429/5xx, network disconnect, or auth error after retries; empty output scored as `0`.
- Per-case wall-clock timeout or `stop_reason: "max_tokens"` truncation silently averaged in as a
  wrong answer.
- Missing fixture file, broken mock/sandbox state, leaked files/rows from an earlier case, or an
  unwired tool/hook/config lever (the feature under test was never active in the runner).
- Served model mismatch (the API response `model` field differs from the requested model/snapshot)
  or eval config drifted from production config (different system prompt, tool schema, or
  sampling settings).
- Grader crashed, timed out, or failed to parse an output format the prompt never prohibited.

**Action:** Fix the runner/environment and separate infra errors from capability scores (an errors
sidecar or explicit `error`/`truncated` status, never `score = 0`). Do not edit system prompts to
compensate for harness bugs.

## 2. `eval-defect` — the measurement itself is wrong

The model produced a defensible answer (or the task is unsolvable as written), and the case,
gold answer, rubric, or grader is objectively at fault.

**Tells in the trace:**
- **Prompt–grader mismatch**: the grader demands a format, field, or constraint the prompt never
  requested, or contradicts the prompt ("at least 3 items" graded as `== 3`).
- **Path grading instead of outcome grading**: the grader fails a valid solution because it took
  a different tool sequence or wording than the author's single expected path.
- **Overly rigid deterministic check**: exact string match rejecting valid whitespace, markdown
  fences, `4` vs `4.0`, equivalent units, or key ordering.
- **Wrong or stale gold label**: independently re-deriving the reference answer shows the gold
  key is factually wrong, outdated (e.g., library default or live fact changed), or inherited from
  a single model's stylistic output.
- **Broken or unsolvable task**: the reference/oracle solution itself fails the grader, or
  required context/tools were omitted from the fixture.
- **Uncalibrated or biased LLM judge**: the judge misreads the trace, hallucinates a violation,
  penalizes conciseness (verbosity bias), flips verdict on identical input (judge variance), or
  shows low TPR/TNR against human labels.

**Action:** Never edit the eval silently. Build the proof bundle in
`references/eval-defect-proof.md` and get explicit user approval before unlocking the file.

## 3. `spec-gap` — the requirement was never defined or is genuinely ambiguous

Two careful domain experts reading the prompt, spec, and trace could reasonably disagree on
whether the output should pass.

**Tells in the trace:**
- The eval reveals a desirable behavior (e.g., asking a clarifying question vs making a safe
  default, or a policy edge case) that neither the system prompt nor the product spec settles.
- Human annotators or earlier reviews flipped labels on similar traces (*criteria drift*): the
  team discovered what "good" means only after seeing the failure.

**Action:** Surface the ambiguity explicitly with the competing interpretations and a
recommendation. Settle the spec/requirement with the user first; only then update the system
prompt/code and the rubric together so they enforce the same contract.

## 4. `system-defect` — the system failed a clear, reachable requirement

The harness ran cleanly, the requirement is clear and valid, and the system under test failed.
Always tag the **lowest causal layer** shown by the trace (write `unknown` if the trace does not
show it — never guess):

| Layer tag | What broke | Preferred fix |
|---|---|---|
| `harness-code` | Application code, orchestration loop, step limit, state handling, parser, or post-processor around the model dropped/corrupted data or failed to enforce an invariant. | Fix the code deterministically. Do not ask the prompt to work around broken code. |
| `tool` | A tool returned unhelpful/truncated/ambiguous output, hid an error status, had a misleading schema or description, or lacked a needed parameter. | Fix the tool's return payload, validation, or schema/description. |
| `retrieval-context` | Wrong, stale, or missing documents entered context; chunking split a key fact; context window dropped relevant earlier turns. | Fix indexing, query formulation, ranking, chunking, or context assembly. |
| `prompt` | The model had the right context and working tools, and misused them because instructions were missing, buried, contradictory, or unreached (structural dilution). | Clarify, consolidate, or restructure the prompt for the *general failure class*. Consider deleting conflicting fluff before adding lines. |
| `model-limit` | Clear instructions, clean context, working tools, and multiple focused fixes still fail on the same reasoning/capability wall. | Report honestly; propose decomposing the task in the harness/tools or comparing a stronger model rather than endlessly padding the prompt. |

**Structural vs content check (for `prompt` defects):** Before adding a new rule, check whether
the rule *already exists* in the prompt or skill. If it does and the model still missed it, the
cause is structural (buried in a wall of text, duplicated inconsistently, or contradicted by
another instruction) — reorganize or prune rather than repeating the rule louder.

## 5. `variance` — stochastic noise, not a systematic defect

**Tells in the trace:**
- Re-running the exact same code and prompt flips the case between pass and fail with no
  deterministic trigger in the trace.
- Across the suite, the observed delta sits inside the noise floor (`~1 / sqrt(n * R)` for a
  pass rate over `n` cases × `R` reps).

**Action:** Quantify the baseline pass rate over multiple reps (`pass^k` when every run must
succeed, such as state-changing actions; `pass@k` when any success counts). Only attempt a fix
when you can name a concrete mechanism in the failing traces that explains *why* the failing runs
diverged from the passing runs (diff the first divergent turn between a passing trace and a
failing trace on the same case).

## Boundary rules (avoid the common misclassifications)

- **Never call a hard case an `eval-defect`** just because the current model gets 0% on it. Check
  whether a human or oracle solution cleanly passes the grader first.
- **Never call a missing prompt rule a `prompt` bug when the team never decided the behavior.**
  If the behavior is a product choice (policy, refusal boundary, tone tradeoff), classify as
  `spec-gap` and ask.
- **Never call an unconfirmed write or hallucinated tool result a `prompt` fix alone** if the tool
  or harness can return an explicit structured status or enforce the check in code.
- **Refusals are not infra errors.** A safety refusal is a graded behavioral outcome; track it
  separately from capability failures and plumbing errors.
