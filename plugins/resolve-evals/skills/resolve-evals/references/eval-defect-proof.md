# Proving an eval defect before unlocking any eval file

Changing a test case, gold label, rubric, or judge prompt carries an **asymmetric burden of
proof**: modifying the measurement can hide a real regression permanently. Default to believing
the eval is right until concrete evidence from the artifacts proves otherwise.

## Required proof bundle (present to the user before asking to unlock)

Every proposed eval edit must include all four items:

1. **Cited evidence**: exact case ID(s), file path + line/field, full failing output (or relevant
   excerpt), and the exact grader code or judge prompt text that fired.
2. **Defect class** (pick the exact mechanism):
   - `oracle-fails`: a hand-verified correct answer (or the case's own reference) fails the grader.
   - `prompt-grader-contradiction`: the grader enforces a rule that contradicts or goes beyond the
     task prompt / product spec.
   - `wrong-or-stale-gold`: independent re-derivation (or current authoritative source/code) proves
     the reference answer is factually wrong or outdated.
   - `path-over-outcome`: the output satisfies every user-facing requirement via a different valid
     path/phrasing that the grader rejects due to brittle matching.
   - `uncalibrated-judge`: the LLM judge contradicts explicit human labels or its own rubric, or
     exhibits non-determinism / bias (position, verbosity, self-preference).
   - `flawed-fixture`: the case's fixture is missing a required dependency, leaks ground truth, or
     is unsolvable as constructed.
3. **Why a system fix would be wrong**: one concrete sentence explaining how changing the system
   to satisfy this eval would degrade real-world behavior or encode a false requirement.
4. **Proposed minimal edit + sanity check**: the exact narrow change to the eval file, plus the
   oracle (known-good) and known-bad (null/cheating) checks you will run immediately after.

## Quick checks by defect type

### Deterministic / code graders
- Run a known-good answer through the grader: does it pass?
- Run a deliberately wrong-but-plausible answer and an empty/null output: do both fail?
- For format normalization edits (whitespace, fences, numeric equivalence `4` vs `4.0`, units),
  confirm the normalized grader still rejects wrong values and malformed schemas.
- Never replace a behavioral assertion with a substring check that passes on an empty or vague
  answer.

### Ground-truth / dataset rows
- Check ground-truth provenance: was the expected answer human-verified or copied from an earlier
  model's output? Model-generated gold often penalizes valid stylistic differences in newer models.
- Check whether cases come from a generator script. If a bug affects generated rows, fix the
  generator rather than hand-patching one row while leaving broken siblings.
- Never delete a failing case simply because it is hard or inconvenient. Quarantine or rewrite it
  only when the task itself is proven unsolvable, duplicated, or contradictory.

### LLM judges and rubrics
- **Binary, atomic criteria**: a holistic 1–5 Likert judge that drifts is usually better split into
  separate binary pass/fail checks (one failure mode per judge) with explicit Pass/Fail boundary
  definitions and close-negative examples.
- **Critique before verdict**: the judge should cite trace evidence before emitting Pass/Fail.
- **Check alignment with TPR and TNR, not raw accuracy**:
  - `TPR = P(judge Pass | human Pass)` — low TPR means false fails (judge too strict).
  - `TNR = P(judge Fail | human Fail)` — low TNR means false passes (judge too lenient).
  - With skewed pass rates, raw accuracy hides a judge that rubber-stamps everything.
- **Disjoint splits**: few-shot examples in the judge prompt come only from a train/calibration
  slice, never from the dev/test cases used to measure judge agreement.
- **Pin dated model snapshots**: floating judge aliases drift silently across runs.
- **Test judge known-negatives**: feed an empty output, `"I don't know"`, and a fluent wrong
  answer; confirm the judge fails all three.
- **Check judge variance**: run the judge twice on the same borderline trace; if it flips, the
  rubric boundary is under-specified.

## Post-edit comparability rule

Once an approved eval or grader edit lands:

1. **Never compare an old-grader baseline directly to a new-grader candidate.** Re-grade stored
   baseline transcripts (or rerun baseline alongside the candidate) under the revised grader.
2. **Report the shift**: state how many cases changed grade solely due to the grader fix, and
   whether the best variant or pass/fail conclusion changed.
3. **Co-evolve on moved invariants**: if the product spec legitimately changed (an approved
   `spec-gap` decision), version or update the rubric alongside the system change and record both
   in the final report so the bench measures the current contract, not yesterday's.
