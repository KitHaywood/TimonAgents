# Starter Patches

These patch files are safe starting points for manual candidate creation.

Use them from `/home/kit/TimonAgents`:

```bash
source /home/kit/TimonSignalEngine/.venv/bin/activate
python -m timon_agents.cli create-candidate gen32 patches/mom_threshold_tighter.yaml
```

Rules:

- Only mutate allowed manifest sections.
- Do not add `id`, `status: live`, `output`, or filesystem paths.
- Start with one or two parameter changes at a time so attribution stays clear.

Suggested order:

1. `mom_threshold_tighter.yaml`
2. `risk_tighter_stop.yaml`
3. `concentration_defensive.yaml`
4. `weekly_hold_bias.yaml`
