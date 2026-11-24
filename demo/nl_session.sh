#!/usr/bin/env bash
# Drives FreeCAD with real natural-language requests through Claude Code headless + the freecad MCP server.
CFG="${MCP_CONFIG:?set MCP_CONFIG to a JSON file with the freecad server, see mcp_server/claude_desktop_config.example.json}"
OUT="$1"; : > "$OUT"
SID=""
turn() {
  local prompt="$1"
  local args=(-p "$prompt" --mcp-config "$CFG" --strict-mcp-config --allowedTools "mcp__freecad" --output-format json --max-turns 25)
  [ -n "$SID" ] && args+=(--resume "$SID")
  local res; res=$(claude "${args[@]}" 2>&1)
  SID=$(printf '%s' "$res" | python -c "import sys,json;print(json.load(sys.stdin).get('session_id',''))" 2>/dev/null)
  local text; text=$(printf '%s' "$res" | python -c "import sys,json;d=json.load(sys.stdin);print(d.get('result',''));print('\n_(turns: %s, cost: \$%.3f)_'%(d.get('num_turns'),d.get('total_cost_usd',0)))" 2>/dev/null || printf '%s' "$res" | tail -5)
  printf '### User\n\n> %s\n\n### Claude\n\n%s\n\n---\n\n' "$prompt" "$text" >> "$OUT"
  echo "done: ${prompt:0:60}"
}
turn "Create a rectangular plate measuring 100 × 60 × 5 mm with four mounting holes."
turn "Round the corners of the plate."
turn "Increase its thickness to 8 mm."
turn "Move the mounting holes closer to the center."
turn "Create a cylindrical object with a hollow center next to the plate."
turn "Tell me the dimensions of the cylinder."
turn "Make the plate corners rounded with a 45 mm radius."
turn "Export the completed design as STEP."
