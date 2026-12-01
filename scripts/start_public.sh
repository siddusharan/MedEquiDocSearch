#!/bin/zsh
# Start MedEquiDocSearch and a Cloudflare quick tunnel, then print the public link.
# Password is read from ~/.medequidocsearch_password (one line, never committed).
# Logs: /tmp/medequidocsearch-server.log and /tmp/medequidocsearch-tunnel.log
set -u
cd "${0:A:h}/.."
PWFILE="$HOME/.medequidocsearch_password"
CLOUDFLARED="$HOME/.local/bin/cloudflared"
PORT=8790

[[ -s "$PWFILE" ]] || { echo "Missing $PWFILE: put your site password in it (one line)."; exit 1; }
[[ -x "$CLOUDFLARED" ]] || { echo "Missing $CLOUDFLARED: reinstall cloudflared."; exit 1; }
[[ -x .venv/bin/python ]] || { echo "Missing .venv: run 'make setup' first."; exit 1; }

# Stop any previous copy so the port and tunnel are free.
pkill -f "docsearch/server.py" 2>/dev/null
pkill -f "cloudflared tunnel --no-autoupdate --url http://127.0.0.1:$PORT" 2>/dev/null
sleep 1

DOCSEARCH_PASSWORD="$(<"$PWFILE")" PORT=$PORT \
  nohup .venv/bin/python docsearch/server.py > /tmp/medequidocsearch-server.log 2>&1 &
nohup "$CLOUDFLARED" tunnel --no-autoupdate --url "http://127.0.0.1:$PORT" \
  > /tmp/medequidocsearch-tunnel.log 2>&1 &
TUNNEL_PID=$!

# Keep the Mac awake for as long as the tunnel runs.
nohup caffeinate -dims -w $TUNNEL_PID > /dev/null 2>&1 &

for i in {1..40}; do
  URL=$(grep -oE "https://[a-z0-9-]+\.trycloudflare\.com" /tmp/medequidocsearch-tunnel.log | head -1)
  [[ -n "$URL" ]] && break
  sleep 1
done

if [[ -z "${URL:-}" ]]; then
  echo "Tunnel did not start. See /tmp/medequidocsearch-tunnel.log"; exit 1
fi
echo ""
echo "  MedEquiDocSearch is live:  $URL"
echo "  Password: the one in $PWFILE (any username)"
echo ""
echo "  Keep this Mac on. To stop: scripts/stop_public.sh"
