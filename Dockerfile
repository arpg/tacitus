# The EA in one image, for compose.yaml (see docs/docker.md).
#
# Two users, as on a host install (scripts/install/setup-ea-user.sh):
#   owner   runs the chat bot, the mail mediator and the cron jobs; holds the
#           tokens and the secrets.
#   ea-bot  runs Claude Code or Codex and the agent tools; the owner reaches
#           it only through `sudo -u ea-bot`.
# Every download is pinned: the base image by digest, the Python packages by
# exact version (deploy/docker/requirements.lock), supercronic, Claude Code
# and Codex by version and checksum.

ARG PYTHON_IMAGE=python:3.14.4-slim-trixie@sha256:2ca02f32b4d9d893863367ce07ec1972819f476dd38d8612f2a9cb6a41cbb727
FROM ${PYTHON_IMAGE}

ARG OWNER_USER=owner
ARG OWNER_UID=1000
ARG OWNER_GID=1000
ARG EA_GID=1001
ARG EA_BOT_UID=999
# scripts/dev/bump_image_pins.py moves the versions and sums below to newer
# ones (docs/docker.md, Upgrade).
# Claude Code: the release manifest at
# https://downloads.claude.ai/claude-code-releases/<version>/manifest.json
# publishes the SHA-256 of each platform's binary.
ARG CLAUDE_CODE_VERSION=2.1.345
ARG CLAUDE_CODE_SHA256_X64=ae700e8ead0ca546017716bb07d708b13647de63e0cb9218eed14f3ec59139d6
ARG CLAUDE_CODE_SHA256_ARM64=15c947b38f057fae24a172a02f236e5d08dab8377f2c7b152c41905f59975ac1
# Codex: the vendor's Linux builds, from the npm registry
# (https://www.npmjs.com/package/@openai/codex, versions <version>-linux-x64
# and <version>-linux-arm64). The vendor's GitHub release, rust-v<version>,
# publishes the SHA-256 of the same packages (codex-npm-linux-*.tgz).
ARG CODEX_VERSION=0.179.0
ARG CODEX_SHA256_X64=d30846a4ec4cf6176887936b204af7cf2125c06869958194856a4cc5d08e4810
ARG CODEX_SHA256_ARM64=8a712f8d26f108851f47c6c0ae84d6992b2e885bf5ef7754327824226307c233
# supercronic: the vendor's GitHub release publishes the SHA-256 of each binary.
ARG SUPERCRONIC_VERSION=v0.2.52
ARG SUPERCRONIC_SHA256_X64=e618162b8c48b42027460defcfebf68349011c99c65e263a9965623a035be48f
ARG SUPERCRONIC_SHA256_ARM64=24b5a952bd025cb4d49f900b9c68e3d7c525e155296b08457cb9bc6514be2a1d
# 1 installs Playwright's Chromium (When2Meet polls, JavaScript pages, email
# to PDF, reimbursement portals). 0 builds a smaller image without it.
ARG WITH_BROWSER=1
ARG TARGETARCH

ENV PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    EA_OWNER_USER=${OWNER_USER}

# Debian packages come from the trixie archive at build time. The base
# image keeps its interpreter at /usr/local/bin/python3 and installs no
# Debian python3; the host tools name /usr/bin/python3 (the doctor's
# ea-bot probes, run-plugin.sh, the sudoers render line), so the image
# gives that path to the same interpreter rather than a second one
# without the pinned packages. libatomic1 is what the Playwright driver's
# own node needs (1.65 and later).
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        ca-certificates curl git jq less libatomic1 poppler-utils procps rsync sudo tmux tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && ln -s /usr/local/bin/python3 /usr/bin/python3

# TARGETARCH comes from BuildKit; the classic builder leaves it empty, so
# the architecture falls back to the base image's own.
RUN set -eu; \
    arch="${TARGETARCH:-$(dpkg --print-architecture)}"; \
    case "$arch" in \
        amd64) sum="$SUPERCRONIC_SHA256_X64" ;; \
        arm64) sum="$SUPERCRONIC_SHA256_ARM64" ;; \
        *) echo "unsupported architecture: $arch" >&2; exit 1 ;; \
    esac; \
    curl -fsSLo /usr/local/bin/supercronic \
        "https://github.com/aptible/supercronic/releases/download/${SUPERCRONIC_VERSION}/supercronic-linux-${arch}"; \
    echo "${sum}  /usr/local/bin/supercronic" | sha256sum -c -; \
    chmod 0755 /usr/local/bin/supercronic

# The users and the one sudo rule: the owner may run any command as ea-bot
# without a password, which is how the bot, run-agent.sh and owner-io.sh
# start Claude and the agent tools as ea-bot; nothing else is granted and
# ea-bot has no sudo. The owner is in group ea, so it can read ea-bot's
# space; ea-bot cannot enter the owner's home. A process started as ea-bot
# keeps the two settings that say this is a container and whether mail
# mediation is on (mail_mediation.py), so both sides answer the same.
RUN set -eu; \
    # The IDs come from the host (compose passes the builder's own), so any
    # of them may already be taken in the base image or by one another:
    # an existing owner group is reused, and the ea group takes the next
    # free number when EA_GID is in use (it is used by name everywhere).
    getent group "$OWNER_GID" >/dev/null || groupadd -g "$OWNER_GID" "$OWNER_USER"; \
    if getent passwd "$OWNER_UID" >/dev/null; then \
        echo "OWNER_UID $OWNER_UID is taken in the base image" >&2; exit 1; fi; \
    useradd -m -u "$OWNER_UID" -g "$OWNER_GID" -s /bin/bash "$OWNER_USER"; \
    if getent group "$EA_GID" >/dev/null; then groupadd ea; else groupadd -g "$EA_GID" ea; fi; \
    usermod -aG ea "$OWNER_USER"; \
    useradd -r -m -u "$EA_BOT_UID" -g ea -s /usr/sbin/nologin ea-bot; \
    chmod 0750 "/home/$OWNER_USER" /home/ea-bot; \
    printf '%s ALL=(ea-bot) NOPASSWD: ALL\nDefaults:%s env_keep += "PYTHONPATH EA_CONTAINER EA_MAIL_MEDIATION"\n' \
        "$OWNER_USER" "$OWNER_USER" > /etc/sudoers.d/ea-bot; \
    chmod 0440 /etc/sudoers.d/ea-bot; \
    visudo -cf /etc/sudoers.d/ea-bot

# The directories each named volume starts with. Docker copies them, with
# their owners and modes, into a new volume, so no step has to chown a tree
# ea-bot can change. The modes are the ones scripts/install/setup-ea-user.sh sets on a host.
RUN set -eu; \
    ea=/home/ea-bot/.ea; \
    install -d -o ea-bot -g ea -m 0750 "$ea" "$ea/config"; \
    for d in state logs receipts uploads letters templates exports plugins; do \
        install -d -o ea-bot -g ea -m 2775 "$ea/$d"; \
    done; \
    install -d -o ea-bot -g ea -m 2770 "$ea/state/mail-queue"; \
    install -d -o "$OWNER_USER" -g ea -m 0750 "$ea/auth"; \
    install -d -o ea-bot -g ea -m 0710 /home/ea-bot/.claude; \
    install -d -o "$OWNER_USER" -g "$OWNER_GID" -m 0700 \
        "/home/$OWNER_USER/.ea-private" "/home/$OWNER_USER/.ea-private/logs"

# The base image ships its standard library uncompiled, and the users who
# run Python here cannot write to it, so every start would compile again
# each module it imports.
RUN python3 -m compileall -q -x site-packages \
        "$(python3 -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')"

COPY deploy/docker/requirements.lock /tmp/requirements.lock
RUN pip install --no-deps -r /tmp/requirements.lock \
 && pip check \
 && rm /tmp/requirements.lock

RUN set -eu; \
    install -d -m 0755 /opt/ms-playwright; \
    if [ "$WITH_BROWSER" = 1 ]; then \
        apt-get update; \
        python3 -m playwright install --with-deps chromium; \
        rm -rf /var/lib/apt/lists/*; \
        chmod -R a+rX /opt/ms-playwright; \
    fi; \
    for home in "/home/$OWNER_USER" /home/ea-bot; do \
        install -d -m 0755 "$home/.cache"; \
        ln -s /opt/ms-playwright "$home/.cache/ms-playwright"; \
    done; \
    chown -R "$OWNER_USER:$OWNER_GID" "/home/$OWNER_USER/.cache"; \
    chown -R ea-bot:ea /home/ea-bot/.cache

# Claude Code, at the pinned version, for ea-bot and for the owner. Root owns
# it and no other user can write it, since the owner's processes run it (the
# mail tagger). The launcher in its folder, which /usr/local/bin/claude links
# to, points it at ~/.claude of the account that runs it, for its config file
# as well as its login: the ea-bot-claude volume for ea-bot, and the
# owner-claude volume, which no one else enters, for the owner. ea-bot's
# ~/.local/bin/claude, where a host install has it, leads there too.
RUN set -eu; \
    arch="${TARGETARCH:-$(dpkg --print-architecture)}"; \
    case "$arch" in \
        amd64) platform=linux-x64; sum="$CLAUDE_CODE_SHA256_X64" ;; \
        arm64) platform=linux-arm64; sum="$CLAUDE_CODE_SHA256_ARM64" ;; \
        *) echo "unsupported architecture: $arch" >&2; exit 1 ;; \
    esac; \
    curl -fsSLo /tmp/claude \
        "https://downloads.claude.ai/claude-code-releases/${CLAUDE_CODE_VERSION}/${platform}/claude"; \
    echo "${sum}  /tmp/claude" | sha256sum -c -; \
    install -D -o root -g root -m 0755 /tmp/claude "/opt/claude-code/${CLAUDE_CODE_VERSION}/claude"; \
    rm -f /tmp/claude; \
    printf '#!/bin/sh\n# The Claude Code launcher of the container image.\nexport CLAUDE_CONFIG_DIR="${CLAUDE_CONFIG_DIR:-$HOME/.claude}" DISABLE_AUTOUPDATER=1\nexec /opt/claude-code/%s/claude "$@"\n' \
        "$CLAUDE_CODE_VERSION" > /opt/claude-code/launch; \
    chmod 0755 /opt/claude-code/launch; \
    ln -s /opt/claude-code/launch /usr/local/bin/claude; \
    install -d -o ea-bot -g ea -m 0755 /home/ea-bot/.local /home/ea-bot/.local/bin; \
    ln -s /usr/local/bin/claude /home/ea-bot/.local/bin/claude; \
    install -d -o "$OWNER_USER" -g "$OWNER_GID" -m 0700 "/home/$OWNER_USER/.claude"; \
    su -s /bin/sh ea-bot -c '/home/ea-bot/.local/bin/claude --version'

# Codex, at the pinned version, for the person who picks it in setup. Root
# owns it and no other user can write it. A turn, the check at the start and
# the doctor run /opt/codex/bin/codex by that path
# (preprocessor/codex_confined.py, image_program). bwrap (codex-resources)
# makes the sandbox around each command of a turn and rg (codex-path) is its
# search, so both stay beside bin/, where Codex looks for them; the voice
# programs stay out. The file
# container-check says that no Codex turn runs here before the entrypoint
# has shown that the sandbox holds (preprocessor/codex_confined.py).
# ~ea-bot/.codex is the ea-bot-codex volume of compose.codex.yaml. The owner
# enters it through group ea, to see whether a sign-in is there; the sign-in
# itself is 0600 (preprocessor/model_routing.py, set_up). The owner's own
# ~/.codex is the owner-codex volume, which no one else enters.
RUN set -eu; \
    arch="${TARGETARCH:-$(dpkg --print-architecture)}"; \
    case "$arch" in \
        amd64) platform=linux-x64; sum="$CODEX_SHA256_X64" ;; \
        arm64) platform=linux-arm64; sum="$CODEX_SHA256_ARM64" ;; \
        *) echo "unsupported architecture: $arch" >&2; exit 1 ;; \
    esac; \
    curl -fsSLo /tmp/codex.tgz \
        "https://registry.npmjs.org/@openai/codex/-/codex-${CODEX_VERSION}-${platform}.tgz"; \
    echo "${sum}  /tmp/codex.tgz" | sha256sum -c -; \
    install -d -m 0755 /opt/codex; \
    tar -xzf /tmp/codex.tgz -C /opt/codex --strip-components=3 --no-same-owner \
        --exclude='*/codex-resources/voice' --wildcards 'package/vendor/*'; \
    rm -f /tmp/codex.tgz; \
    chown -R root:root /opt/codex; \
    chmod -R u+rwX,go+rX,go-w /opt/codex; \
    : > /opt/codex/container-check; \
    ln -s /opt/codex/bin/codex /usr/local/bin/codex; \
    install -d -o ea-bot -g ea -m 0750 /home/ea-bot/.codex; \
    install -d -o "$OWNER_USER" -g "$OWNER_GID" -m 0700 "/home/$OWNER_USER/.codex"; \
    install -d -o ea-bot -g ea -m 0755 /home/ea-bot/.local/state /home/ea-bot/.local/state/ea-lanes; \
    test -x /opt/codex/codex-resources/bwrap; \
    test -x /opt/codex/codex-path/rg; \
    su -s /bin/sh ea-bot -c '/usr/local/bin/codex --version'

# The code: /opt/ea-system for the owner's jobs and services, and the
# deployed copy in ea-bot's home, where the chat lanes run Claude. Both
# belong to the owner and no one else can write them (docs/security-model.md,
# owner trust rules); the deployed copy is readable by group ea. The
# install overlay (CLAUDE.local.md) is not in the image: the entrypoint
# renders it from the config and installs it in the deployed copy at start.
COPY --chown=${OWNER_UID}:${OWNER_GID} . /opt/ea-system
RUN set -eu; \
    chmod -R u+rwX,go+rX,go-w /opt/ea-system; \
    cp -a /opt/ea-system /home/ea-bot/ea-system; \
    chown -R "$OWNER_USER:ea" /home/ea-bot/ea-system; \
    chmod -R u+rwX,g+rX,g-w,o-rwx /home/ea-bot/ea-system; \
    ln -s /home/ea-bot/.ea "/home/$OWNER_USER/.ea"; \
    chown -h "$OWNER_USER:$OWNER_GID" "/home/$OWNER_USER/.ea"; \
    install -m 0755 /opt/ea-system/deploy/docker/entrypoint.sh /usr/local/bin/ea-entrypoint

# compose.yaml mounts named volumes on ~ea-bot/.ea, ~owner/.ea-private,
# ~ea-bot/.claude and ~owner/.claude; the image declares none, so a bare
# `docker run` leaves no anonymous volumes behind.
ENTRYPOINT ["/usr/local/bin/ea-entrypoint"]
CMD ["init"]
