# FOX Findings Report

ok: True
config_path: Taxus/configs/regimes/sweeps/experimental/turbulence_sensitive_baseline_v1_variant.yaml
scratch_path: /home/kit/TimonAgents/runs/fox/agent_FOX_20260526T161923Z_3c99bcf8/exp_486915c3
run_record_path: /home/kit/TimonAgents/runs/fox/agent_FOX_20260526T161923Z_3c99bcf8/exp_486915c3/config_run.json
command_count: 1
ran_count: 1
passing_count: 1

## Commands

### `taxus run sweep /home/kit/TimonResearchLab/Taxus/configs/regimes/sweeps/experimental/turbulence_sensitive_baseline_v1_variant.yaml`
returncode: 0

stdout:
```
sweep      turbulence_sensitive_baseline_v1_variant
batch_dir  /home/kit/TimonResearchLab/Taxus/output/batches/production_turbulence_sensitive_v0__batch__20260526_161934
n_runs     72

variant_index  variant_hash  label     calmar  sharpe   ann_return  mdd        alpha_ann_return  avg_gross_exposure  non_good_day_share  regime_never_left_good
-------------  ------------  --------  ------  -------  ----------  ---------  ----------------  ------------------  ------------------  ------------------
```

stderr:
```
Taxus sweep: production_turbulence_sensitive_v0  72 variants  workers=1
[  1/72] run_0000 | lookback=63 degraded_percentile=0.7 bad_percentile=0.9 min_history=40 degraded=0.75 bad=0.4 concentration=2.5 | calmar=1.447 sharpe=1.585 | 0.4s
[  2/72] run_0001 | lookback=63 degraded_percentile=0.7 bad_percentile=0.9 min_history=40 degraded=0.75 bad=0.4 concentration=3.0 | calmar=1.447 sharpe=1.585 | 0.4s
[  3/72] run_0002 | lookback=63 degraded_percentile=0.7 bad_percentile=0.9 min_history=40 degraded
```

## Issues
- none
