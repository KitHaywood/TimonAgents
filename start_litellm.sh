#!/usr/bin/env bash
  set -euo pipefail

  cd /home/kit/TimonAgents
  source /home/kit/TimonSignalLab/.venv/bin/activate
  set -a
  source .env.litellm
  set +a

  exec env -i \
    PATH="$PATH" \
    HOME="$HOME" \
    OPENAI_API_KEY="$OPENAI_API_KEY" \
    litellm --config litellm_config.yaml --port 4000