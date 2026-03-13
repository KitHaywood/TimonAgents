# Promotion Memo

Candidate: `gen32_cand_3d81bb0e`
Baseline: `gen32`
Date: 2026-03-13
Decision: Approved for human review and manual promotion into `TimonSignalLab`

## Approved patch

```yaml
risk:
  stop: -0.028
  trail: -0.022
```

## Why this candidate won

- Annual return improved versus `gen32`: `+0.65`
- Sharpe improved versus `gen32`: `+0.2995`
- Calmar improved versus `gen32`: `+1.203`
- Max drawdown improved versus `gen32`: `+4.02`
- Walk-forward pass rate: `1.0`
- Sensitivity pass: `true`
- Redundancy pass: `true`
- Critic decision: `promote_candidate`

## Important caveat

The candidate does not pass the raw cost/slippage diagnostic flags:

- `cost_perturbation_pass: false`
- `slippage_perturbation_pass: false`

These are retained as diagnostic warnings, not hard blockers. Promotion was approved because the candidate passed the explicit comparative promotion gates and the critic review.

## Human promotion step

Do not let the agent edit `TimonSignalLab` production directly.

Apply the approved patch manually to the target production manifest derived from `gen32`:

```yaml
risk:
  stop: -0.028
  trail: -0.022
```

Review the promotion bundle JSON before merging:

- `promotion_bundle.json`
- `critic_review.json`
- `stress_suite.json`
- `baseline_comparison.json`
