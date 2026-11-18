#!/usr/bin/env bash
# Start the three test engines with Docker and run the engine checks of the corpus.
#
# usage: tests/engines/run_engines.sh all [check options]     start, check (builds the fixture), then remove all
#        tests/engines/run_engines.sh up [postgres|oracle|mssql ...]   start (default: all three) and wait
#        tests/engines/run_engines.sh check [check options]   run tests/engines/check_tsql_engines.py
#        tests/engines/run_engines.sh down                    remove the containers, their volumes and env/
#
# Check options: see python tests/engines/check_tsql_engines.py --help (for example --category dml --quiet).
# The first check on new engines needs --build-shared-fixture ("all" passes it).
#
# Passwords: made at run time (random), kept only in tests/engines/env/ (mode 700, files 600; git ignores it) and
# never printed. Ports (127.0.0.1): TSQL_PG_PORT (15432), TSQL_ORA_PORT (15210), TSQL_MSSQL_PORT (14330).
# Python: TSQL_PYTHON (default python3) with pip install -e ".[engines]".
# Engines that already run elsewhere: write dbs.env and dbs-mssql.env (docs/testing.md) into a folder and run
# python tests/engines/check_tsql_engines.py --env-dir FOLDER.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_DIR="$HERE/env"
PY="${TSQL_PYTHON:-python3}"
COMPOSE=(docker compose -f "$HERE/docker-compose.yml" --env-file "$ENV_DIR/compose.env")
PG_PORT="${TSQL_PG_PORT:-15432}"
ORA_PORT="${TSQL_ORA_PORT:-15210}"
MSSQL_PORT="${TSQL_MSSQL_PORT:-14330}"

say() { echo "run_engines.sh: $*"; }

new_password() {
    "$PY" -I -c 'import secrets, string
a = string.ascii_letters + string.digits
print("Tt" + "".join(secrets.choice(a) for _ in range(22)) + "_9x")'
}

make_env() {
    if [[ -f "$ENV_DIR/compose.env" ]]; then
        return
    fi
    umask 077
    mkdir -p "$ENV_DIR"
    chmod 700 "$ENV_DIR"
    local pg ora mssql
    pg="$(new_password)"
    ora="$(new_password)"
    mssql="$(new_password)"
    printf 'TSQL_PG_PASSWORD=%s\nTSQL_ORA_PASSWORD=%s\nTSQL_MSSQL_PASSWORD=%s\nTSQL_PG_PORT=%s\nTSQL_ORA_PORT=%s\nTSQL_MSSQL_PORT=%s\n' \
        "$pg" "$ora" "$mssql" "$PG_PORT" "$ORA_PORT" "$MSSQL_PORT" > "$ENV_DIR/compose.env"
    printf 'PG_HOST=127.0.0.1\nPG_PORT=%s\nPG_USER=postgres\nPG_PASSWORD=%s\nORA_HOST=127.0.0.1\nORA_PORT=%s\nORA_SYSTEM_PASSWORD=%s\nORA_SERVICE=XEPDB1\n' \
        "$PG_PORT" "$pg" "$ORA_PORT" "$ora" > "$ENV_DIR/dbs.env"
    printf 'MSSQL_HOST=127.0.0.1\nMSSQL_PORT=%s\nMSSQL_USER=sa\nMSSQL_PASSWORD=%s\n' "$MSSQL_PORT" "$mssql" \
        > "$ENV_DIR/dbs-mssql.env"
}

wait_until() {
    local limit="$1" what="$2"
    shift 2
    local waited=0
    until "$@" >/dev/null 2>&1; do
        if [[ $waited -ge $limit ]]; then
            say "$what is not ready after $limit s"
            return 1
        fi
        sleep 5
        waited=$((waited + 5))
    done
    say "$what is ready after about $waited s"
}

engine_ready() {
    "$PY" -I -c 'import sys
sys.path.insert(0, sys.argv[1])
import tsql_engine as e
e.set_env_dir(sys.argv[2])
db = {"mssql": "master", "postgres": "postgres", "oracle": None}[sys.argv[3]]
sql = "SELECT 1 FROM DUAL" if sys.argv[3] == "oracle" else "SELECT 1"
sys.exit(0 if e.run(sys.argv[3], sql, db=db)["ok"] else 1)' "$HERE" "$ENV_DIR" "$1"
}

oracle_ready() {
    "${COMPOSE[@]}" logs oracle 2>&1 | grep -q "DATABASE IS READY TO USE!"
}

up() {
    local services=("$@")
    if [[ ${#services[@]} -eq 0 ]]; then
        services=(postgres oracle mssql)
    fi
    make_env
    say "starting ${services[*]}"
    "${COMPOSE[@]}" up -d "${services[@]}"
    for service in "${services[@]}"; do
        case "$service" in
            postgres) wait_until 120 "PostgreSQL" engine_ready postgres ;;
            mssql) wait_until 240 "SQL Server" engine_ready mssql ;;
            oracle) wait_until 900 "Oracle XE" oracle_ready ;;
            *) say "unknown service $service"; return 2 ;;
        esac
    done
}

down() {
    if [[ -f "$ENV_DIR/compose.env" ]]; then
        "${COMPOSE[@]}" down -v --remove-orphans
    fi
    rm -rf "$ENV_DIR"
    say "removed the engines, their volumes and $ENV_DIR"
}

check() {
    "$PY" -I "$HERE/check_tsql_engines.py" --env-dir "$ENV_DIR" "$@"
}

command="${1:-}"
shift || true
case "$command" in
    up) up "$@" ;;
    down) down ;;
    check) check "$@" ;;
    all)
        trap down EXIT
        up
        check --build-shared-fixture "$@"
        ;;
    *)
        sed -n '2,16p' "$0"
        exit 2
        ;;
esac
