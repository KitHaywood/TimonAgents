# LiteLLM Local Setup

Use LiteLLM as an in-process SDK inside `TimonAgents`. Do not use the proxy server for the MVP.

## Setup

```bash
cd /home/kit/TimonAgents
source /home/kit/TimonSignalEngine/.venv/bin/activate
pip install litellm
cp .env.litellm.example .env.litellm
```

Edit `.env.litellm` and set:

```bash
OPENAI_API_KEY=...
TIMON_AGENT_MODEL=openai/gpt-4o-mini
```

## First AI sandbox run

```bash
cd /home/kit/TimonAgents
source /home/kit/TimonSignalEngine/.venv/bin/activate
set -a
source .env.litellm
set +a
python -m timon_agents.cli ai-trial-run gen32 patches/risk_tighter_stop.yaml --provider litellm --model "${TIMON_AGENT_MODEL:-openai/gpt-4o-mini}"
```

This keeps AI fully inside the `TimonAgents` sandbox. Promotion into `TimonSignalEngine` remains human-gated.

## Next commands

Open a promotion bundle for a winning candidate:

```bash
python -m timon_agents.cli critic-review gen32_cand_59726aa8
python -m timon_agents.cli open-promotion gen32_cand_59726aa8
```

Notes:

- `critic-review` is the qualitative/robustness verdict.
- `open-promotion` is the final policy decision.
- If they disagree, that means the final policy still contains a stricter hard gate than the critic uses.
- The current setup now aligns promotion with the explicit gates: ann, Sharpe, Calmar, drawdown, walk-forward, sensitivity, redundancy, and critic decision.

Run a short AI batch around a strong seed region:

```bash
python -m timon_agents.cli ai-batch-run gen32 patches/risk_tighter_stop.yaml --provider litellm --iterations 3 --model "${TIMON_AGENT_MODEL:-openai/gpt-4o-mini}"
```
