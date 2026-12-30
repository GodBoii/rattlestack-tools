#!/usr/bin/env bash
# Verify an init-only install before exposing optional readers to the tests.
set -euo pipefail
wheels="$1"
python3 -m venv "$RUNNER_TEMP/check-env"
export PATH="$RUNNER_TEMP/check-env/bin:$PATH"
python -m pip install --no-index --no-deps "$wheels"/rattle_init-*.whl
(
  cd "$RUNNER_TEMP"
  rattle-pack --version
  rattle-stack --version
  rattle-init init_only
  cd init_only
  rattle-add binary --dry-run
  rattle-add binary
  rattle-stack why bytes --json
  rattle-stack doctor --project . --json
  rattle-add --check --json
  rattle-lock --check --json
  rattle-check --dry-run --json
  rattle-stack check --dry-run --json
  rattle-stack lock --check
)
python -m pip install --no-index --no-deps "$wheels"/*.whl
python ci/check_installed.py

# Every test below makes its own project, and each would prove Rattle's standard library again.
# This wrapper gives them one build cache, which lasts as long as the job.
bazel=$(command -v bazel)
mkdir -p "$RUNNER_TEMP/shim"
cat > "$RUNNER_TEMP/shim/bazel" <<SHIM
#!/usr/bin/env bash
args=()
added=
for arg in "\$@"; do
  args+=("\$arg")
  case "\$added\$arg" in
    build|run|test) args+=("--disk_cache=$RUNNER_TEMP/proof-cache"); added=1 ;;
  esac
done
exec "$bazel" "\${args[@]}"
SHIM
chmod +x "$RUNNER_TEMP/shim/bazel"
export PATH="$RUNNER_TEMP/shim:$PATH"

case "${2:-all}" in
  libraries) python ci/native.py ;;
  examples)
    python ci/machine_consumer.py
    python ci/upgrade_consumer.py
    python ci/bundle_consumer.py
    ;;
  starters) python ci/setup_consumer.py ;;
  all)
    python ci/native.py
    python ci/machine_consumer.py
    python ci/upgrade_consumer.py
    python ci/setup_consumer.py
    python ci/bundle_consumer.py
    ;;
  *) echo "Unknown verification suite" >&2; exit 2 ;;
esac
