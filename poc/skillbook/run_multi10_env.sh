#!/bin/zsh
# Loads only the OpenRouter key from ../../environment/.env. SB_BUDGET_USD caps the total spend recorded in runs/.
export OPENROUTER_KEY="$(grep '^OPENROUTER_KEY=' ../../environment/.env | cut -d= -f2-)"
export SB_BUDGET_USD=${SB_BUDGET_USD:-70}
exec .venv/bin/python -m sb.multi10 "$@"
