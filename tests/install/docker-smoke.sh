#!/usr/bin/env bash
# tests/install/docker-smoke.sh: the install in throwaway containers.
#
# Three proofs from the EA image (docs/docker.md), none touching this
# machine's install:
#
#   setup  the container path: the entrypoint's setup role with
#          tests/install/answers-reviewer.json, against three named volumes
#          made for the run, the way `docker compose run --rm setup
#          --answers FILE` runs it. The role runs the config phases as
#          ea-bot, writes ~/.ea/.env, skips the logins (they need a
#          terminal) and ends with the doctor; the doctor's exit status is
#          the result, and its summary line is printed.
#   host   the host path of tests/install/smoke.sh: a container from the
#          image gets a fresh owner user with passwordless sudo and this
#          tree as a git repository in that user's home, and runs the
#          smoke as that user. The image already holds Claude Code for
#          ea-bot, so that download does not happen; pip still reaches the
#          index for requirements.txt. The image's prepared ea-bot space
#          and deployed copy are removed first, since a host has neither
#          before the installers run.
#
#   codex  Codex in the containers, through the compose files as they ship
#          and a project of its own: Codex's sandbox check passes with
#          compose.codex.yaml and refuses with compose.yaml alone; setup with
#          the answer codex refuses there too and records nothing; with the
#          settings and a made-up sign-in it ends with a doctor that says
#          nothing about Claude; and a Codex turn starts only in a container
#          that has the settings. Setup and the doctor name the owner's own
#          sign-in, for the mail; a made-up one stays when the containers
#          are made again, and ea-bot cannot read it. In a second project, an install with a
#          chat: Codex is picked while the bot runs, and the command that
#          setup prints last gives the bot a check of its own that passed.
#          There the web app's sign-in card is ready, with the image's own
#          Codex, and a login it saves is in the next container.
#          No real sign-in, no model call.
#
#   bash tests/install/docker-smoke.sh              # all, image ea-system:worktree-check
#   bash tests/install/docker-smoke.sh setup        # one of them: setup, host or codex
#   EA_SMOKE_IMAGE=ea-system:latest bash tests/install/docker-smoke.sh
#
# Settings: EA_SMOKE_IMAGE, EA_SMOKE_PROFILE (the setup role's mode,
# default reviewer), EA_SMOKE_ANSWERS (the answers file), EA_SMOKE_OWNER (the
# host part's owner user). Every container and volume the script makes
# is removed at the end, whatever the result.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
IMAGE="${EA_SMOKE_IMAGE:-ea-system:worktree-check}"
OWNER="${EA_SMOKE_OWNER:-smoke}"
PROFILE="${EA_SMOKE_PROFILE:-reviewer}"
ANSWERS="${EA_SMOKE_ANSWERS:-$REPO/tests/install/answers-reviewer.json}"
PART="${1:-all}"
NAME="ea-install-smoke-$$"
VOLUMES=("$NAME-data" "$NAME-private" "$NAME-claude")

cleanup() {
    [ "$PART" = setup ] || [ "$PART" = host ] || {
        codex_compose down -v --remove-orphans
        CODEX_MODE=assistant codex_compose --profile assistant down -v --remove-orphans
    } >/dev/null 2>&1 || true
    rm -rf "$WORK"
    docker rm -f "$NAME" "$NAME-setup" >/dev/null 2>&1 || true
    docker volume rm -f "${VOLUMES[@]}" >/dev/null 2>&1 || true
}
WORK="$(mktemp -d)"
trap cleanup EXIT

log() { printf '\n=== docker-smoke: %s ===\n' "$*"; }
die() { echo "docker-smoke: $*" >&2; exit 2; }

case "$PART" in
    setup|host|codex|all) ;;
    *) die "usage: docker-smoke.sh [setup|host|codex|all]" ;;
esac
[ -f "$ANSWERS" ] || die "answers file $ANSWERS is missing"
# A bind mount takes an absolute path.
ANSWERS="$(cd "$(dirname "$ANSWERS")" && pwd)/$(basename "$ANSWERS")"

# The owner user the image was built with (OWNER_USER): the private volume
# mounts on that user's home, as compose.yaml mounts it.
image_owner() {
    docker image inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$IMAGE" \
        | sed -n 's/^EA_OWNER_USER=//p'
}

smoke_setup() {
    local owner v out rc=0
    owner="$(image_owner)"
    [ -n "$owner" ] || die "$IMAGE names no owner user (EA_OWNER_USER)"
    log "setup role: mode $PROFILE, answers $ANSWERS, owner $owner, volumes ${VOLUMES[*]}"
    for v in "${VOLUMES[@]}"; do
        docker volume create "$v" >/dev/null
    done
    out="$(mktemp)"
    docker run --name "$NAME-setup" \
        -v "${VOLUMES[0]}:/home/ea-bot/.ea" \
        -v "${VOLUMES[1]}:/home/$owner/.ea-private" \
        -v "${VOLUMES[2]}:/home/ea-bot/.claude" \
        -v "$ANSWERS:/answers.json:ro" \
        -e "EA_PROFILE=$PROFILE" -e TZ=UTC \
        "$IMAGE" setup --answers /answers.json 2>&1 | tee "$out" || rc=$?
    docker rm -f "$NAME-setup" >/dev/null 2>&1 || true
    log "doctor: $(grep -E '^[0-9]+ ok, [0-9]+ warn, [0-9]+ FAIL' "$out" | tail -1)"
    if ! grep -q '^no unexpected FAIL$' "$out"; then
        echo "docker-smoke: the doctor reported an unexpected FAIL (or did not run)" >&2
        [ "$rc" != 0 ] || rc=1
    fi
    rm -f "$out"
    log "setup role exit $rc"
    return "$rc"
}

smoke_host() {
    log "host path: smoke.sh as user $OWNER in a container from $IMAGE"
    docker run -d --name "$NAME" --entrypoint sleep "$IMAGE" infinity >/dev/null

    docker exec -i -e "OWNER=$OWNER" "$NAME" bash -s <<'ROOT'
set -euo pipefail
rm -rf /home/ea-bot/.ea /home/ea-bot/ea-system
useradd -m -s /bin/bash "$OWNER"
printf '%s ALL=(ALL) NOPASSWD: ALL\n' "$OWNER" > "/etc/sudoers.d/$OWNER"
chmod 440 "/etc/sudoers.d/$OWNER"
install -d -o "$OWNER" -g "$OWNER" "/home/$OWNER/ea-system"
ROOT

    # The tree: every file git tracks or would track (ignored files stay
    # out), streamed as a tar into the owner's home.
    (cd "$REPO" && git ls-files -z --cached --others --exclude-standard \
        | tar --null -T - --ignore-failed-read -cf -) \
        | docker cp - "$NAME:/home/$OWNER/ea-system"

    docker exec -i -e "OWNER=$OWNER" "$NAME" bash -s <<'ROOT'
set -euo pipefail
chown -R "$OWNER:$OWNER" "/home/$OWNER/ea-system"
su - "$OWNER" -c 'cd ~/ea-system && git init -q && git add -A \
    && git -c user.name=smoke -c user.email=smoke@example.invalid commit -qm "smoke tree"'
ROOT

    docker exec -i "$NAME" su - "$OWNER" -c 'bash ~/ea-system/tests/install/smoke.sh'
    docker rm -f "$NAME" >/dev/null 2>&1 || true
}

# compose with the shipped files, this image and a project of this run. The
# computer's own .env is not read. CODEX_MODE is the install's mode, and
# each mode has a project of its own; Docker picks the web chat's port.
CODEX_MODE=reviewer
codex_compose() {
    local file=compose.codex.yaml name=unconfined project="$NAME-$CODEX_MODE"
    if [ "${1:-}" = --default ]; then file=compose.yaml; shift; fi
    # The line docs/docker.md (Codex) gives for this computer.
    [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null)" != 1 ] || name=runc
    env -u COMPOSE_FILE -u COMPOSE_PROJECT_NAME -u OWNER_USER \
        EA_IMAGE="$IMAGE" EA_PROFILE="$CODEX_MODE" TZ=UTC WEBCHAT_PORT=0 EA_CODEX_APPARMOR="$name" \
        docker compose --progress quiet --env-file /dev/null -p "$project" -f "$REPO/$file" "$@"
}

fail() { echo "docker-smoke: $*" >&2; exit 1; }

# Codex picked while the bot runs on Claude: the command that setup prints
# is run as it stands, so a command that leaves the bot out fails here.
smoke_codex_chat() {
    local CODEX_MODE=assistant word record=/run/ea-codex/sandbox.json line cmd
    for word in claude codex; do
        jq --arg ai "$word" '. + {ai: $ai}' "$REPO/tests/install/answers-assistant.json" > "$WORK/chat.json"
        chmod 644 "$WORK/chat.json"
        log "codex: an install with a chat, setup with the answer $word"
        [ "$word" = claude ] || codex_compose run --rm -T agent \
            sh -c 'umask 077; echo "{\"made_up\": true}" > "$HOME/.codex/auth.json"'
        codex_compose run --rm -T -v "$WORK/chat.json:/answers.json:ro" \
            setup --answers /answers.json 2>&1 | tee "$WORK/chat" || fail "setup did not end well"
        line="$(grep -o 'run: docker compose .*up -d.*' "$WORK/chat" | tail -1)"
        cmd="${line#run: docker compose }"; cmd="${cmd% ==}"
        [ -n "$line" ] || fail "setup named no command to start"
        log "codex: docker compose $cmd"
        # shellcheck disable=SC2086
        codex_compose $cmd
        if [ "$word" = claude ]; then
            names_owner_login "$WORK/chat" claude "claude auth login"
            codex_compose --profile assistant exec -T bot test ! -e "$record" || fail "a check ran for Claude alone"
        fi
    done
    for _ in $(seq 30); do
        ! codex_compose --profile assistant exec -T bot cat "$record" 2>/dev/null > "$WORK/record" || break
        sleep 1
    done
    jq -e '.ok == true' "$WORK/record" || fail "the bot that runs has no check that passed"
    smoke_codex_card
}

# The web app's sign-in card, in the bot's container and as its account: the
# program that would show the link and the code is the image's own, only
# ea-bot's sign-in is asked for, and a login that the card saves is there for
# the next turn after the container is made again. The login is made up.
in_bot() {
    local owner; owner="$(image_owner)"
    codex_compose --profile assistant exec -T --user "$owner" -e "HOME=/home/$owner" -e "USER=$owner" bot "$@"
}
smoke_codex_card() {
    local login head='import json, sys; sys.path.insert(0, "/opt/ea-system/preprocessor")
import codex_login as cl, hosted_signin as hs'
    login="$(PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$REPO/tests" python3 -c \
        'import json, fake_codex_signin as f; print(json.dumps(f.login("pat")))')"
    log "codex: the sign-in card in the bot's container"
    in_bot ea-entrypoint __with_env python3 -c "$head"'
plan = hs.plan("codex")
assert plan["status"] == "ok" and plan["accounts"] == [cl.ASSISTANT], plan
assert hs.available("codex")[0] and hs.trusted_program("codex") == "/opt/codex/bin/codex"
print("saved over:", hs._put(hs.PROVIDERS["codex"], cl.ASSISTANT, sys.argv[1].encode()))' "$login" \
        || fail "the sign-in card does not work in the container"
    codex_compose --profile assistant up -d --force-recreate
    in_bot ea-entrypoint __with_env python3 -c "$head"'
assert cl.state(cl.ASSISTANT) == cl.SIGNED_IN, cl.state(cl.ASSISTANT)
assert hs._store("look", cl.ASSISTANT) == "there"' || fail "the next container does not have the saved sign-in"
    [ "$(codex_compose run --rm -T agent sh -c 'cat "$HOME/.codex/auth.json"')" = "$login" ] \
        || fail "the saved sign-in is not the one in ea-bot's volume"
}

# The owner's own sign-ins, for the mail: with loose modes at the start of a
# container each is closed again, and ea-bot reads it in no container.
smoke_owner_logins() {
    log "the owner's own sign-ins"
    names_owner_login "$WORK/setup" codex "codex login --device-auth"
    owner_login_is_closed .codex auth.json
    owner_login_is_closed .claude .credentials.json
    codex_compose run --rm -T owner sh -c 'claude --version && ! test -w "$(readlink -f "$(command -v claude)")"' \
        || fail "the owner has no Claude Code, or can change it"
}

# What setup printed names the command of the second sign-in, in its own
# words and in the doctor's row at its end (a warning has its command on the
# line under it).
names_owner_login() {
    local cmd="docker compose run --rm owner $3"
    grep -qF "    $cmd" "$1" || fail "setup does not name the command of the second $2 sign-in"
    grep -E -A1 "^\\[.*$2: sorting mail" "$1" | grep -qF "$cmd" \
        || fail "the doctor does not name the command of the second $2 sign-in"
}

owner_login_is_closed() {
    local dir file="$2"
    dir="/home/$(image_owner)/$1"
    codex_compose run --rm -T owner sh -c '
        [ "$(stat -c "%U %a" "$1")" = "$USER 700" ] || exit 1
        echo "{\"made_up\": true}" > "$1/$2"
        chmod 666 "$1/$2"; chmod 777 "$1"' _ "$dir" "$file" \
        || fail "the owner's folder $dir is not the owner's alone"
    codex_compose run --rm -T owner sh -c '
        [ "$(stat -c %a "$1" "$1/$2" | xargs)" = "700 600" ] \
            && grep -q made_up "$1/$2" \
            && ! sudo -n -u ea-bot cat "$1/$2"' _ "$dir" "$file" \
        || fail "the next container lost the owner's sign-in in $dir, or ea-bot can read it"
    codex_compose run --rm -T agent sh -c "! cat $dir/$file && ! ls $dir && ! grep -q ' $dir ' /proc/mounts" \
        || fail "ea-bot's container has the owner's sign-in in $dir"
}

smoke_codex() {
    local check=/home/ea-bot/ea-system/preprocessor/codex_confined.py rc run
    log "codex: the sandbox check with the shipped settings (must pass)"
    codex_compose run --rm -T agent python3 "$check" check || fail "the check did not pass with compose.codex.yaml"

    log "codex: the sandbox check with Docker's defaults (must refuse)"
    rc=0
    codex_compose --default run --rm -T agent python3 "$check" check | tee "$WORK/refused" || rc=$?
    [ "$rc" = 1 ] || fail "the check gave $rc with compose.yaml alone, not 1"
    grep -q '"got_out": false' "$WORK/refused" || fail "a command got out of the sandbox"

    jq '. + {ai: "codex"}' "$ANSWERS" > "$WORK/answers.json"
    chmod 755 "$WORK"; chmod 644 "$WORK/answers.json"
    log "codex: setup with the answer codex and Docker's defaults (must stop)"
    rc=0
    codex_compose --default run --rm -T -v "$WORK/answers.json:/answers.json:ro" \
        setup --answers /answers.json 2>&1 | tee "$WORK/stopped" || rc=$?
    [ "$rc" = 1 ] || fail "setup gave $rc, not 1"
    grep -q "Nothing was changed." "$WORK/stopped" || fail "setup did not say that nothing changed"
    codex_compose run --rm -T owner sh -c '! test -e "$HOME/.ea-private/models"' \
        || fail "setup recorded an answer it had refused"

    log "codex: setup with the answer codex, the settings and a made-up sign-in"
    codex_compose run --rm -T agent sh -c 'umask 077; echo "{\"made_up\": true}" > "$HOME/.codex/auth.json"'
    codex_compose run --rm -T -v "$WORK/answers.json:/answers.json:ro" \
        setup --answers /answers.json 2>&1 | tee "$WORK/setup" || fail "setup did not end well"
    grep -q '^no unexpected FAIL$' "$WORK/setup" || fail "the doctor reported an unexpected FAIL"
    grep -q '^\[  ok  \] codex: sandbox' "$WORK/setup" || fail "the doctor has no row for the sandbox"
    ! grep -E '^\[ *[a-z]+ *\].*[Cc]laude (login|program)' "$WORK/setup" \
        || fail "the doctor names Claude with Codex alone"
    smoke_owner_logins

    # The program is one that ends at once: whether a turn starts is all this asks.
    run='import sys; sys.path.insert(0, "/opt/ea-system/preprocessor"); import codex_cli
print("exit", codex_cli.run("hello", cwd="/tmp", prefix=["false"], timeout=20)["exit_code"])'
    log "codex: a turn starts with the settings, and none without them"
    codex_compose run --rm -T owner python3 -c "$run" | tee "$WORK/turn"
    grep -qx "exit 1" "$WORK/turn" || fail "no Codex turn starts with the settings"
    codex_compose --default run --rm -T owner python3 -c "$run" | tee "$WORK/turn"
    grep -qx "exit 126" "$WORK/turn" || fail "a Codex turn starts without the settings"
    smoke_codex_chat
    log "codex: all passed"
}

case "$PART" in
    setup) smoke_setup ;;
    host) smoke_host ;;
    codex) smoke_codex ;;
    all) smoke_setup; smoke_host; smoke_codex ;;
esac
