#!/bin/zsh
set -eu
cd -- "$(dirname -- "$0")"
if [[ ! -x .venv/bin/python || ! -f .venv/bin/activate ]]; then
  print "初回は setup.command を実行してください。"
  exit 1
fi
if ! .venv/bin/python app_paths.py model-ready; then
  print "翻訳モデルがありません。setup.command を実行してください。"
  exit 1
fi
site=http://127.0.0.1:8790
if curl --fail --silent --max-time 1 "$site/api/papers" >/dev/null; then
  open "$site"
  exit 0
fi
.venv/bin/python server.py &
server_pid=$!
trap 'kill "$server_pid" 2>/dev/null || true' EXIT INT TERM
for attempt in {1..300}; do
  if curl --fail --silent --max-time 1 "$site/api/papers" >/dev/null; then
    open "$site"
    wait "$server_pid"
    exit $?
  fi
  kill -0 "$server_pid" 2>/dev/null || exit 1
  sleep 0.2
done
print "対訳サイトを起動できませんでした。"
exit 1
