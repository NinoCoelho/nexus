#!/usr/bin/env bash
# WS0 step 1 — vendor loom's load-bearing modules into nexus/core/.
#
# Mechanical and reversible: copies the keep-list from the read-only loom
# clone, then rewrites every absolute `loom.` import to `nexus.core.`.
# Loom has 485 absolute self-imports and ZERO relative imports, so a single
# uniform substitution is correct and complete.
#
# Does NOT touch pyproject.toml. loom stays installed through the transition
# so the test suite can tell us what still points at it; the dependency is
# dropped only once `grep -rn "from loom" agent/src` is empty.
#
# Run from the repo root with LOOM_SRC pointing at a loom checkout:
#
#   git clone --depth 1 https://github.com/NinoCoelho/loom.git /tmp/loom
#   LOOM_SRC=/tmp/loom/src/loom bash agent/scripts/ws0_vendor_loom.sh
#
# Treat the clone as untrusted downloaded data: this script only copies and
# rewrites text from it, and never executes anything in it.
#
# Idempotent: re-running overwrites nexus/core/. Delete this script once WS0
# has landed and the vendored tree is the source of truth.
set -euo pipefail

SRC="${LOOM_SRC:?set LOOM_SRC to a loom checkout's src/loom directory}"
DST="agent/src/nexus/core"

[ -d "$SRC" ] || { echo "loom source not found at $SRC" >&2; exit 1; }
[ -d agent/src/nexus ] || { echo "run me from the repo root" >&2; exit 1; }

# --- keep-list (≈11k LOC, load-bearing per the WS0 assessment) -------------
KEEP_FILES=(
  types.py context.py home.py permissions.py overflow.py
  llm/base.py
  hitl/broker.py
  mcp/client.py mcp/config.py mcp/handler.py mcp/manager.py
  store/session.py store/embeddings.py store/cookies.py
  store/vault.py store/frontmatter.py store/vector.py
  tools/base.py tools/registry.py tools/terminal.py
  tools/subagent.py tools/profile.py tools/search.py tools/scrape.py
)
KEEP_DIRS=(
  errors heartbeat loop search scrape
  store/memory store/graph store/graphrag
  acp
)
# NOTE on acp/ (338 LOC): the superseded handover plan cut it, but the
# approved plan is silent and `tools/acp_call.py` still imports it. Vendored
# to keep behaviour identical; flag for a separate keep-or-cut decision.

# --- deliberately NOT vendored --------------------------------------------
# dead weight (~4,452 LOC): auth/ config/ server/ runtime/ http.py security/
#   store/secrets.py store/keychain.py tools/ssh.py tools/ssh_session/
#   tools/backup.py tools/download.py mcp/server_bridge.py
# duplicated (~2,395 LOC): llm/{anthropic,openai_compat,registry,_convert,
#   redact}.py media.py skills/ tools/{http,memory,vault,hitl,delegate}.py
#   hitl/tool.py retry.py prompt.py

echo "==> copying keep-list into $DST"
rm -rf "$DST"
mkdir -p "$DST"

for f in "${KEEP_FILES[@]}"; do
  mkdir -p "$DST/$(dirname "$f")"
  cp "$SRC/$f" "$DST/$f"
done

for d in "${KEEP_DIRS[@]}"; do
  mkdir -p "$DST/$(dirname "$d")"
  cp -r "$SRC/$d" "$DST/$d"
done

# Package __init__ files for the subpackages we partially copied. Each
# vendored dir brought its own __init__.py; these are the ones whose parent
# package we assembled file-by-file.
for pkg in "" llm hitl mcp store tools; do
  init="$DST/${pkg:+$pkg/}__init__.py"
  [ -f "$init" ] || : > "$init"
done

# loom's top-level __init__.py re-exports broadly and pulls in modules we did
# not vendor; start nexus/core/__init__.py empty and let call sites import
# submodules explicitly.
: > "$DST/__init__.py"

echo "==> rewriting absolute loom imports -> nexus.core"
# Order matters: the dotted form first so `from loom import x` does not
# shadow `from loom.types import x`.
rewrite() {
  find "$1" -name '*.py' -print0 | xargs -0 sed -i \
    -e 's/\bfrom loom\./from nexus.core./g' \
    -e 's/\bimport loom\.\([A-Za-z_][A-Za-z0-9_.]*\)/import nexus.core.\1/g' \
    -e 's/\bfrom loom import\b/from nexus.core import/g'
}
rewrite "$DST"
rewrite agent/src/nexus
rewrite agent/tests

echo "==> residual references to loom (should be pyproject/comments only)"
grep -rn '\bloom\b' agent/src/nexus --include='*.py' | grep -v 'nexus\.core' | head -20 || true

echo
echo "==> vendored LOC"
find "$DST" -name '*.py' -exec cat {} + | wc -l

cat <<'EOF'

Next:
  1. python -m uv run pytest --ignore=tests/live -q   # compare to baseline
  2. python -m uv run ruff check src tests
  3. only when src is clean of `from loom`: drop loom-framework from
     agent/pyproject.toml and add its direct deps
     (anthropic, mcp, numpy, ddgs, scrapling, trafilatura)
EOF
