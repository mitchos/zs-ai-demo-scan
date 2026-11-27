#!/bin/bash
# Light, polite GenAI browsing from this "device" so Public AI shows per-user/per-device usage.
# Plain page loads only: no logins, no prompts, no automation of the sites.
SITES=(${GENAI_SITES:-https://chatgpt.com https://gemini.google.com https://www.perplexity.ai https://claude.ai https://copilot.microsoft.com https://chat.deepseek.com https://chat.mistral.ai})
INTERVAL=${GENAI_INTERVAL:-300}
sleep "${GENAI_START_DELAY:-90}"   # give the tunnel time to come up
while true; do
  site=${SITES[$RANDOM % ${#SITES[@]}]}
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 -A "Mozilla/5.0 (X11; Linux x86_64) zs-ai-demo/${ZCC_USERNAME}" "$site" || echo ERR)
  echo "$(date -Is) ${ZCC_USERNAME} GET ${site} -> ${code}"
  sleep $(( INTERVAL / 2 + RANDOM % INTERVAL ))
done
