#!/usr/bin/env bash
# Run this package's unit tests against the local repo sources, not the copies
# installed in site-packages. Identical in every <Package>/test/ directory.
#   ./run.sh                     # discover all tests in this directory
#   ./run.sh test_module         # one module / class / method
# Override the interpreter with PYTHON=/path/to/python (e.g. the conda env `miner`).
set -euo pipefail

my_dir=$(cd "$(dirname "$0")" && pwd)
pkg_dir=$(cd "$my_dir/.." && pwd)
repo_root=$(cd "$pkg_dir/.." && pwd)

# This package first, then every other workspace package, all before site-packages.
src_paths="$pkg_dir"
for pkg in Detonator DataMiner MarketBreadth MinerWorkers BrowserScraper MinerService Maintainer MinerTrader MinerMCP Intel Research; do
  dir="$repo_root/$pkg"
  if [ -d "$dir" ] && [ "$dir" != "$pkg_dir" ]; then
    src_paths="$src_paths:$dir"
  fi
done
export PYTHONPATH="$src_paths${PYTHONPATH:+:$PYTHONPATH}"
# Outside Docker the default broker is the production queue.
export CELERY_BROKER_URL=amqp://a-test-must-not-publish.invalid//

cd "$my_dir"
if [ "$#" -ne 0 ]; then
  exec "${PYTHON:-python}" -m unittest -v "$@"
else
  exec "${PYTHON:-python}" -m unittest discover -v -c
fi
