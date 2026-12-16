{ cfg, lib }:
let
  uid = toString cfg.user.uid;
  home = "/home/${cfg.user.name}";
  bashHistorySize = "10000";
  bashHistoryFileSize = "20000";
in
{
  containerfile = ''
    FROM ${cfg.baseImage}
    RUN apk add --no-cache bash coreutils curl font-dejavu git grep openssh sudo xz
    RUN adduser -D -s /bin/bash -u ${uid} ${cfg.user.name} && \
        echo '${cfg.user.name} ALL=(ALL) NOPASSWD:ALL' >> /etc/sudoers
    RUN mkdir -p ${cfg.workspace} /commandhistory && \
        chown ${cfg.user.name}:${cfg.user.name} ${cfg.workspace} /commandhistory
    RUN curl --proto '=https' --tlsv1.2 -sSf -L \
        https://install.determinate.systems/nix/tag/${cfg.nixInstallerVersion} \
        -o /tmp/determinate-nix-installer.sh && \
        echo '${cfg.nixInstallerSha256}  /tmp/determinate-nix-installer.sh' | sha256sum -c - && \
        sh /tmp/determinate-nix-installer.sh install linux --no-confirm --init none \
        --extra-conf "experimental-features = nix-command flakes" \
        --extra-conf "http2 = false" \
        --extra-conf "download-attempts = 10" \
        --extra-conf "connect-timeout = 15" \
        --extra-conf "fallback = true" && \
        rm -f /tmp/determinate-nix-installer.sh && \
        chown -R ${uid}:${uid} /nix
    COPY --chown=${uid}:${uid} flake.nix flake.lock /tmp/flake/
    COPY --chown=${uid}:${uid} nix/ /tmp/flake/nix/
    COPY --chown=${uid}:${uid} src/compiler/python/ /tmp/flake/src/compiler/python/
    COPY --chown=${uid}:${uid} src/compiler/native_readers/NativeHeaderReader.cpp src/compiler/native_readers/NativeHeaderReaderPolicy.generated.h src/compiler/native_readers/JavaClassReader.c src/compiler/native_readers/JavaClassPolicy.generated.h /tmp/flake/src/compiler/native_readers/
    COPY --chown=${uid}:${uid} src/tools/lsp/ /tmp/flake/src/tools/lsp/
    COPY --chown=${uid}:${uid} src/language/ /tmp/flake/src/language/
    COPY --chown=${uid}:${uid} src/stdlib/ /tmp/flake/src/stdlib/
    COPY --chown=${uid}:${uid} src/runtime/gpu/ /tmp/flake/src/runtime/gpu/
    COPY --chown=${uid}:${uid} src/stdlib/GPU/ /tmp/flake/src/stdlib/GPU/
    COPY --chown=${uid}:${uid} src/runtime/core/ /tmp/flake/src/runtime/core/
    COPY --chown=${uid}:${uid} src/runtime/windows-win32/ /tmp/flake/src/runtime/windows-win32/
    COPY --chown=${uid}:${uid} src/runtime/windows-posix/ /tmp/flake/src/runtime/windows-posix/
    COPY --chown=${uid}:${uid} src/runtime/link_plan/native_plan.py src/runtime/link_plan/daemon_supervisor.py src/runtime/link_plan/direct_records.py src/runtime/link_plan/hot_units.py src/runtime/link_plan/plan_json.py src/runtime/link_plan/retained.py src/runtime/link_plan/windows_resources.py /tmp/flake/src/runtime/link_plan/
    COPY --chown=${uid}:${uid} src/tools/vscode/package.json /tmp/flake/src/tools/vscode/package.json
    COPY --chown=${uid}:${uid} LICENSE /tmp/flake/LICENSE
    COPY --chown=${uid}:${uid} src/tools/__init__.py /tmp/flake/src/tools/__init__.py
    COPY --chown=${uid}:${uid} src/tools/build/ /tmp/flake/src/tools/build/
    COPY --chown=${uid}:${uid} src/tools/goals/ /tmp/flake/src/tools/goals/
    COPY --chown=${uid}:${uid} src/tools/formatter/ /tmp/flake/src/tools/formatter/
    COPY --chown=${uid}:${uid} tests/fixtures/native-package/ /tmp/flake/tests/fixtures/native-package/
    USER ${uid}:${uid}
    ENV HOME="${home}" DEVCONTAINER=true LANG=C.UTF-8 BASH_ENV="${home}/.nix-devshell.sh" PATH="${home}/.local/bin:/nix/var/nix/profiles/default/bin:$PATH"
    # The bind-mounted checkout keeps the host UID. Trust only this configured
    # workspace so Git-backed build provenance works for the container user.
    RUN git config --global --add safe.directory '${cfg.workspace}'
    # The image fetches every store path from cache.nixos.org itself (the
    # host's Magic Nix Cache is not reachable from the build), and CI has lost
    # whole runs here to HTTP/2 framing errors and resumed downloads the cache
    # answered with 416. The installer's nix.conf therefore uses HTTP/1.1,
    # retries each download ten times and builds from source when a
    # substitute still fails; a failed evaluation is retried twice more, and
    # paths an earlier attempt copied are kept.
    RUN cd /tmp/flake && git init -q && git add -A && \
        for attempt in 1 2 3; do \
          nix print-dev-env ${cfg.devShell or "."} > ${home}/.nix-devshell.sh && break; \
          [ "$attempt" -lt 3 ] || exit 1; \
          echo "nix print-dev-env failed (attempt $attempt of 3); retrying" >&2; sleep 20; \
        done && \
        rm -rf /tmp/flake
    RUN bash -c '. ${home}/.nix-devshell.sh && \
        mkdir -p ${home}/.local/bin && \
        for dir in $(echo "$PATH" | tr ":" "\n" | grep /nix/store); do \
          for executable in "$dir"/*; do \
            target=${home}/.local/bin/$(basename "$executable"); \
            [ -e "$target" ] || [ -L "$target" ] || ln -s "$executable" "$target"; \
          done; \
        done && \
        cd ${home}/.local/bin && \
        rm -f bash sh env stty tput clear reset tset infocmp ldd getent getconf iconv locale'
    RUN printf '%s\n' \
        '#!/bin/bash' \
        '# Source the Nix dev shell once on container entry so direct podman commands' \
        '# (btrc-build, python3, env, ...) inherit BTRC_NATIVE_HEADER_READER and the' \
        '# rest of the dev shell. Unset BASH_ENV afterwards so child bash processes' \
        '# do not re-source it and nest another nix-shell.* TMPDIR directory.' \
        'if [ -z "''${IN_NIX_SHELL:-}" ] && [ -r "''${HOME}/.nix-devshell.sh" ]; then' \
        '  . "''${HOME}/.nix-devshell.sh"' \
        'fi' \
        'unset BASH_ENV' \
        '[ "$#" -gt 0 ] || set -- bash' \
        'exec "$@"' \
        > ${home}/.local/bin/btrc-devcontainer-entrypoint && \
        chmod 0755 ${home}/.local/bin/btrc-devcontainer-entrypoint
  '' + lib.optionalString cfg.claudeCode.enable ''
    RUN bash -c '. ${home}/.nix-devshell.sh && \
        npm config set prefix ${home}/.local && \
        npm install -g @anthropic-ai/claude-code@${cfg.claudeCode.version}'
  '' + ''
    COPY --chown=${uid}:${uid} .devcontainer/bashrc ${home}/.bashrc
    WORKDIR ${cfg.workspace}
    ENTRYPOINT ["${home}/.local/bin/btrc-devcontainer-entrypoint"]
    CMD ["bash"]
  '';

  bashrc = ''
    export HISTFILE=/commandhistory/.bash_history
    HISTSIZE=${bashHistorySize}
    HISTFILESIZE=${bashHistoryFileSize}
    PS1='${cfg.name} \w \$ '
    if [ -t 1 ]; then ${cfg.initialShellCmd}; fi
  '';
}
