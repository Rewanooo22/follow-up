#!/bin/sh
# usage: benchmark/run_all.sh test
cd "$(dirname "$0")/.."
PY=${PY:-python}
for v in "lexical 0" "lexical 1" "e5s-int8 0" "e5s-int8 1" "e5s-fp32 1"; do
  set -- $v
  $PY benchmark/run_benchmark.py --split "$SPLIT" --embedder "$1" --rules "$2" --out "benchmark/results/${SPLIT}_$1_rules$2.json" -q > /dev/null
done
