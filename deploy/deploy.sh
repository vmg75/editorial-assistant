#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "$0")/.."
main=$(git rev-parse --verify refs/heads/main^{commit})
mode=deploy
revision=$main
if [[ ${1:-} == --rollback ]]; then
    mode=rollback
    [[ $# -ge 2 ]] || { echo 'Нужен SHA ранее установленного коммита.' >&2; exit 2; }
    revision=$(git rev-parse --verify --end-of-options "$2^{commit}")
    git merge-base --is-ancestor "$revision" "$main"
    shift 2
fi
host=${1:-codex@tw.ggrn.ru}
if [[ $# -gt 1 || $host == -* ]]; then
    echo 'Использование: bash deploy/deploy.sh [--rollback SHA] [SSH-адрес]' >&2
    exit 2
fi

# Both the installer and the payload come from Git, even with local edits.
installer=$(git show "$main:deploy/install-release.sh")
installer=${installer//\'/\'\\\'\'}
remote="sudo -n /usr/bin/bash -c '$installer' installer '$mode' '$revision'"
if [[ $mode == deploy ]]; then
    git archive "$revision" deploy/editorial-assistant.service editorial_assistant examples tests |
        ssh -T -o BatchMode=yes "$host" "$remote"
else
    ssh -nT -o BatchMode=yes "$host" "$remote"
fi
