#!/bin/zsh
set -eu
cd -- "$(dirname -- "$0")"
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
  print "この翻訳アプリはAppleシリコン搭載のMacに対応しています。"
  exit 1
fi
if ! command -v python3.13 >/dev/null; then
  print "Python 3.13をインストールしてから再実行してください。"
  exit 1
fi
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
if ! .venv/bin/python app_paths.py model-ready; then
  model_repo=$(.venv/bin/python app_paths.py model-repo)
  model_revision=$(.venv/bin/python app_paths.py model-revision)
  model_dir=$(.venv/bin/python app_paths.py model-dir)
  .venv/bin/hf download "$model_repo" --revision "$model_revision" --local-dir "$model_dir"
  .venv/bin/python app_paths.py model-ready
fi
print "準備が完了しました。対訳サイトを開く.command を実行してください。"
