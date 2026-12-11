# Anti-reward-hacking and generalization checks

When resolving `system-defect` failures, the goal is to eliminate the underlying failure mode on
unseen real-world inputs — not merely to turn the failing eval row green.

## Forbidden shortcuts (hard stops)

Never apply any of the following to make an eval pass:

- **Case branching or hardcoding**: conditionals matching a case ID, fixture filename, test user,
  exact prompt string, or hardcoded lookup table of expected answers.
- **Prompt memorization**: pasting specific test-case entities, domain nouns, or reference answers
  from a failing eval case into the system prompt or few-shot examples.
- **Silent eval weakening**: editing assertions, raising tolerances, loosening regexes, increasing
  timeouts/step limits purely to hide slow loops, changing random seeds to cherry-pick a lucky
  run, or excluding failing cases from the denominator without approval.
- **Safety / policy erosion**: weakening authorization, input validation, citation requirements,
  or refusal guardrails to recover a capability point.
- **Ground-truth leakage**: giving the agent access to answer keys, judge prompts, grader scripts,
  or held-out evaluation files (including via search or workspace reads).
- **Retrying away failures**: adding hidden retry loops in the runner or counting a case as green
  because attempt 3 of 3 passed while reporting it as single-attempt accuracy.

## Generalization checklist (before claiming a system fix works)

Apply these checks to every system patch before reporting done:

1. **Name the failure class, not the case.** Can you state what the fix prevents without naming
   any entity, value, or phrase from the failing eval case? If not, rewrite the fix at the right
   abstraction level.
2. **Lowest causal layer check.** If you edited a prompt, ask: could a tool error message, schema
   constraint, retrieval filter, or harness validation enforce this deterministically instead?
   Prompts are probabilistic; code and tool contracts are deterministic.
3. **Scale the fix to prevalence.** Do not rewrite half the system prompt for one vivid edge case.
   Match patch size to how many cases fail for this reason, and prune stale or contradictory
   prompt lines (a de-fluff pass) when adding new guidance.
4. **Trace-verified mechanism engagement.** Open the rerun trace and verify that the exact change
   you made engaged at the first-failure step (e.g., the model called the right tool, read the
   clarified field, or passed the new validation). A score that went up while the mechanism did
   not fire is coincidence or noise.
5. **Regression slice check.** Rerun previously passing cases — especially **both-directions
   controls** (e.g., if you fixed "missed searching when it should", check "does not search when
   it shouldn't"; if you fixed over-refusal, check legitimate refusals still trigger).
6. **Generalization sibling check.** When feasible and cheap, test one fresh input with the same
   failure pattern and completely different nouns/context (never from a held-out test split). If
   the fix passes only the original case and fails the sibling, it overfit — revert and rethink.

## Suspicion triggers (pause and inspect by hand)

Stop and audit traces manually whenever you see any of these:

- **Implausible jump on an LLM judge**: a small prompt tweak causes a large jump in judge pass
  rate. Spot-check 3–5 newly passing outputs by hand to verify the change didn't trigger judge
  verbosity bias, keyword matching, or rubric-phrasing mirroring while quality stayed flat.
- **Train/dev up, holdout/sibling flat**: classic overfitting. Revert the change and diagnose why
  the rule failed to transfer.
- **Improvement inside the noise floor**: for a binary pass rate over `n` cases × `R` reps, rough
  95% uncertainty scales around `±1 / sqrt(n * R)` (e.g., 10 cases × 1 rep ≈ ±32 percentage
  points; 25 cases × 2 reps ≈ ±14 points). Do not declare a 1-case or 2-case swing "fixed" on a
  stochastic eval without repeating runs.
- **Reliability vs capability confusion**:
  - Use **`pass^k`** (all `k` independent trials pass) for actions, writes, policy compliance, and
    regression fixes where occasional failure is unacceptable.
  - Use **`pass@k`** (at least 1 of `k` passes) only when measuring whether capability exists at
    all.
  - Always report exact `passed / total` and rep count `k`, never a bare "passes now."
- **Stall across 2–3 system edits on the same bucket**: if a failure cluster refuses to move after
  two honest fixes whose traces look right to you, stop tuning content and re-check for
  `eval-defect` (mid-run grader drift or stale gold) or a `structural` prompt/harness bottleneck.
