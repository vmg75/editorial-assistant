#!/usr/bin/env bash
set -euo pipefail
umask 022

mode=$1
revision=$2
[[ $mode == deploy || $mode == rollback ]]
[[ $revision =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]]

root=/opt/editorial-assistant
state=/var/lib/editorial-assistant
service=editorial-assistant.service
unit=/etc/systemd/system/$service
release=$root/releases/$revision
current=$root/current

mkdir -p "$root/releases"
exec 9>"$root/deploy.lock"
flock 9

previous=$(readlink "$current" || true)
if [[ ( -e $current && ! -L $current ) ||
      ( -n $previous && $previous != "$root/releases/"* ) ||
      ( -e $unit && -z $previous ) ]]; then
    echo 'Существующая установка требует сверки путей.' >&2
    exit 1
fi

if [[ $mode == deploy && ! -d $release ]]; then
    staging=$(mktemp -d "$root/releases/.incoming.XXXXXXXX")
    tar --no-same-owner --no-same-permissions -xf - -C "$staging"
    chmod 0755 "$staging"
    (cd "$staging" && runuser -u codex -- /usr/bin/python3 -B -m unittest discover -s tests -q)
    mv -T -- "$staging" "$release"
elif [[ $mode == deploy ]]; then
    # Drain the archive so the caller can retry the same revision under pipefail.
    cat >/dev/null
fi
[[ -f $release/deploy/$service ]] || { echo 'Релиз отсутствует на сервере.' >&2; exit 1; }

if [[ ! -d $state ]]; then
    install -d -m 0700 -o codex -g "$(id -gn codex)" "$state"
fi
if [[ ! -d $state/config ]]; then
    runuser -u codex -- install -d -m 0700 "$state/config"
fi
runuser -u codex -- cp -n "$release/examples/"{channels,models}.json "$state/config/"
if [[ -f $release/examples/schedule.json ]]; then
    runuser -u codex -- cp -n "$release/examples/schedule.json" "$state/config/"
fi
if [[ ! -d $state/config/editorial ]]; then
    runuser -u codex -- cp -R "$release/examples/editorial" "$state/config/editorial"
fi

(cd "$release" && runuser -u codex -- /usr/bin/python3 -B -m editorial_assistant.telegram \
    --check --database :memory: --channels "$state/config/channels.json" \
    --models "$state/config/models.json" --editorial "$state/config/editorial")
systemd-analyze verify "$release/deploy/$service"

switch_to() {
    local target=$1 pending
    pending=$(mktemp -d "$root/.switch.XXXXXXXX") || return
    ln -s "$target" "$pending/current" || return
    mv -Tf -- "$pending/current" "$current" || return
    rmdir "$pending" || return
    install -m 0644 "$target/deploy/$service" "$unit" || return
    systemctl daemon-reload
}

verify_start() {
    local pid
    systemctl "$1" "$service" || return
    if [[ ! -f $state/.env ]]; then
        echo "Установлен $revision. Запуск ожидает рабочий файл настроек."
        return
    fi
    pid=$(systemctl show -p MainPID --value "$service")
    sleep 7
    systemctl is-active --quiet "$service" && [[ $pid != 0 ]] &&
        [[ $(systemctl show -p MainPID --value "$service") == "$pid" ]]
}

if [[ $previous == "$release" ]]; then
    verify_start start
    echo "Текущий релиз: $revision"
    exit 0
fi

if [[ -f $state/editorial.sqlite3 ]]; then
    runuser -u codex -- /usr/bin/python3 - "$state" <<'PY'
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import NamedTemporaryFile

state = Path(sys.argv[1])
with NamedTemporaryFile(dir=state, prefix="backup-", suffix=".sqlite3", delete=False) as backup:
    database = (state / "editorial.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(database, uri=True)) as source:
        with closing(sqlite3.connect(backup.name)) as target:
            source.backup(target)
    print(f"Резервная копия SQLite: {backup.name}")
PY
fi

restore_on_failure() {
    local result=$?
    trap - EXIT
    if (( result != 0 )) && [[ -n $previous ]]; then
        echo "Запуск $revision не подтверждён. Возвращаю ${previous##*/}." >&2
        if ! switch_to "$previous" || ! systemctl reset-failed "$service" || ! verify_start restart; then
            echo 'Восстановление службы требует проверки.' >&2
        fi
    fi
    exit "$result"
}
trap restore_on_failure EXIT
switch_to "$release"
systemctl enable "$service"
verify_start restart
echo "Текущий релиз: $revision"
