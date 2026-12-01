#!/bin/zsh
# Stop the MedEquiDocSearch server, its Cloudflare tunnel and the keep-awake helper.
pkill -f "docsearch/server.py" 2>/dev/null
pkill -f "cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8790" 2>/dev/null
echo "MedEquiDocSearch stopped."
