# FreeLLMAPI is pinned to an inspected upstream commit. Frontends use separate
# path prefixes and browser session-token keys for the five isolated slots.
FROM node:24.22.1-bookworm-slim AS freellm-build
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates python3 make g++ && rm -rf /var/lib/apt/lists/*
WORKDIR /build
RUN curl -fsSL https://codeload.github.com/tashfeenahmed/freellmapi/tar.gz/ca0a2741bad71fe6ca8b4f0e09ae6b918937d2fe -o /tmp/source.tar.gz && tar -xzf /tmp/source.tar.gz --strip-components=1 && rm /tmp/source.tar.gz
RUN npm ci --no-audit --no-fund
RUN sed -i "s/const TOKEN_KEY = 'freellmapi_dashboard_token';/const TOKEN_KEY = 'freellmapi_dashboard_token:' + BASE;/" client/src/lib/api.ts && npm run build -w server && \
    for n in 1 2 3 4 5; do VITE_BASE="/free${n}/" npm run build -w client && mv client/dist "client/dist-${n}"; done
FROM node:22-bookworm-slim AS freellm-deps
RUN apt-get update && apt-get install -y --no-install-recommends python3 make g++ && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY --from=freellm-build /build/package.json /build/package-lock.json ./
COPY --from=freellm-build /build/server/package.json ./server/package.json
COPY --from=freellm-build /build/shared/package.json ./shared/package.json
COPY --from=freellm-build /build/client/package.json ./client/package.json
COPY --from=freellm-build /build/cli/package.json ./cli/package.json
RUN npm ci --omit=dev --workspace server --no-audit --no-fund && npm cache clean --force

FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive PIP_BREAK_SYSTEM_PACKAGES=1 TZ=UTC LANG=C.UTF-8
# Ubuntu 24.04 (real base, per deployment requirement). Google Chrome replaces
# the snap-only chromium-browser; /usr/bin/chromium symlinks to it for callers.
RUN apt-get update && apt-get install -y --no-install-recommends     bash git curl procps bubblewrap tini ca-certificates     python3     xvfb x11vnc openbox tint2 feh novnc websockify     xdg-utils xdotool xterm libnotify4 libxtst6 libatspi2.0-0 libsecret-1-0 libayatana-appindicator3-1     libgtk-3-0t64 libnss3 libasound2t64 libgbm1 libxss1 libxshmfence1 libdbus-1-3 libx11-xcb1 libxcb-dri3-0     yaru-theme-gtk fonts-ubuntu fonts-noto-color-emoji fonts-dejavu fonts-hosny-amiri fonts-kacst     htop rsync sqlite3     tmux screen expect sshpass     unzip zip xz-utils bzip2 p7zip-full zstd file less nano vim lsof net-tools dnsutils iputils-ping     jq tree     gnupg2 gettext-base && rm -rf /var/lib/apt/lists/* /var/cache/apt/*
# Node 22 from NodeSource (Ubuntu's apt node is too old for current toolchains)
RUN curl -fsSL https://deb.nodesource.com/setup_22.x | bash - && apt-get install -y --no-install-recommends nodejs && rm -rf /var/lib/apt/lists/*
# Keep the installed native glibc x64 executables and their packaged runtime;
# npm also downloads unused musl variants on this glibc host.
RUN npm install -g opencode-ai@1.19.5 @kilocode/cli@7.8.27 @anthropic-ai/claude-code@2.1.332 --no-audit --no-fund && \
    rm -rf /usr/local/lib/node_modules/opencode-ai/node_modules/opencode-linux-x64-baseline-musl \
           /usr/local/lib/node_modules/opencode-ai/node_modules/opencode-linux-x64-musl \
           /usr/local/lib/node_modules/opencode-ai/node_modules/opencode-linux-x64-baseline \
           /usr/local/lib/node_modules/@kilocode/cli/node_modules/@kilocode/cli-linux-x64-baseline-musl \
           /usr/local/lib/node_modules/@kilocode/cli/node_modules/@kilocode/cli-linux-x64-musl \
           /usr/local/lib/node_modules/@kilocode/cli/node_modules/@kilocode/cli-linux-x64-baseline && \
    opencode --version && kilo --version && claude --version && npm cache clean --force
RUN for n in 1 2 3 4 5; do useradd -M -s /usr/sbin/nologin freellm$n; done
RUN useradd -m -s /bin/bash desktop && useradd -m -s /bin/bash kilouser && useradd -m -s /bin/bash codexuser && useradd -m -s /bin/bash codexweb && useradd -m -s /bin/bash devinuser && mkdir -p /opt/antigravity && \
    curl -fsSL 'https://edgedl.me.gvt1.com/edgedl/release2/j0qc3/antigravity/stable/2.7.0-4507555968450560/linux-x64/Antigravity%20IDE.tar.gz' | tar -xz -C /opt/antigravity --strip-components=1 && \
    find /opt/antigravity/locales -name '*.pak' ! -name 'en-US.pak' ! -name 'ar.pak' -delete 2>/dev/null; strip /opt/antigravity/antigravity-ide 2>/dev/null || true
RUN groupadd -f devtools && useradd -m -s /bin/bash -G devtools codeuser && useradd -m -s /bin/bash -G devtools androiduser
RUN curl -fsSL https://pkgs.tailscale.com/stable/tailscale_1.104.7_amd64.tgz | tar -xz -C /tmp && \
    cp /tmp/tailscale_1.104.7_amd64/tailscale /tmp/tailscale_1.104.7_amd64/tailscaled /usr/local/bin/ && rm -rf /tmp/tailscale_1.104.7_amd64
RUN curl -fsSL https://autoupdate.desktop.anaconda.com/kilo-desktop/latest/latest/linux/x64/kilo-desktop.deb -o /tmp/kilo.deb && echo '5d9d8b00ac958cba8722bce54eefc502a6fa092a5dad27cf34984800ed388b81  /tmp/kilo.deb' | sha256sum -c - && apt-get update && apt-get install -y --no-install-recommends /tmp/kilo.deb && rm -f /tmp/kilo.deb && rm -rf /var/lib/apt/lists/* && \
    find /usr/lib/kilo-desktop/locales -name '*.pak' ! -name 'en-US.pak' ! -name 'ar.pak' -delete 2>/dev/null; strip /usr/lib/kilo-desktop/kilo-desktop 2>/dev/null || true
RUN curl -fsSL https://persistent.oaistatic.com/codex-app-prod/linux/deb/latest/chatgpt_amd64.deb -o /tmp/chatgpt.deb && echo 'e8ab38df96d6070fd5d4582a606490637728243bb529e9edae19b3f0a6e664d2  /tmp/chatgpt.deb' | sha256sum -c - && apt-get update && apt-get install -y --no-install-recommends /tmp/chatgpt.deb && rm -f /tmp/chatgpt.deb && rm -rf /var/lib/apt/lists/* && \
    find /usr/lib/chatgpt/locales -name '*.pak' ! -name 'en-US.pak' ! -name 'ar.pak' -delete 2>/dev/null; strip /usr/lib/chatgpt/ChatGPT 2>/dev/null || true
RUN curl -fsSL 'https://windsurf-stable.codeiumdata.com/wVxQEIWkwPUEAGf3/apt/pool/main/d/devin-desktop/Devin-linux-x64-3.14.30833.deb' -o /tmp/devin.deb && echo '3bd479e1c679c4b7a7c16fb89c8eecff0eecfc8eac17809b7b2dfa18139609e1  /tmp/devin.deb' | sha256sum -c - && apt-get update && apt-get install -y --no-install-recommends dbus-x11 gnome-keyring /tmp/devin.deb && rm -f /tmp/devin.deb && rm -rf /var/lib/apt/lists/* && \
    find /usr/share/devin-desktop/locales -name '*.pak' ! -name 'en-US.pak' ! -name 'ar.pak' -delete 2>/dev/null; strip /usr/share/devin-desktop/devin-desktop 2>/dev/null || true
RUN ln -s /usr/lib/chatgpt/resources/codex /usr/local/bin/codex
COPY --from=freellm-deps /build/node_modules /opt/freellmapi/node_modules
COPY --from=freellm-deps /build/server/node_modules /opt/freellmapi/server/node_modules
COPY --from=freellm-build /build/server/dist /opt/freellmapi/server/dist
COPY --from=freellm-build /build/server/package.json /opt/freellmapi/server/package.json
COPY --from=freellm-build /build/shared /opt/freellmapi/shared
COPY --from=freellm-build /build/client/dist-1 /opt/freellmapi/client/dist-1
COPY --from=freellm-build /build/client/dist-2 /opt/freellmapi/client/dist-2
COPY --from=freellm-build /build/client/dist-3 /opt/freellmapi/client/dist-3
COPY --from=freellm-build /build/client/dist-4 /opt/freellmapi/client/dist-4
COPY --from=freellm-build /build/client/dist-5 /opt/freellmapi/client/dist-5
RUN ln -s /usr/bin/node /usr/local/bin/freellm-node
# Ubuntu 24.04 look: global GTK settings (Yaru + Ubuntu font) and a Yaru-tinted top bar.
RUN mkdir -p /etc/gtk-3.0 /etc/xdg/tint2
# noVNC 1.6.0 (Ubuntu ships 1.3.0 without ExtendedClipboard -> UTF-8 clipboard for long Kurdish texts)
RUN curl -fsSL --retry 3 --retry-all-errors https://github.com/novnc/noVNC/archive/refs/tags/v1.6.0.tar.gz -o /tmp/novnc.tar.gz \
  && rm -rf /usr/share/novnc && mkdir -p /usr/share/novnc \
  && tar -xzf /tmp/novnc.tar.gz -C /usr/share/novnc --strip-components=1 \
  && rm -f /tmp/novnc.tar.gz
COPY ubuntu-look/gtk-settings.ini /etc/gtk-3.0/settings.ini
COPY ubuntu-look/tint2rc /etc/xdg/tint2/tint2rc
COPY ubuntu-look/wallpaper.png /usr/share/backgrounds/ubuntu24.png
RUN mkdir -p /usr/local/share/ubuntu-look
COPY ubuntu-look/menu.xml /usr/local/share/ubuntu-look/menu.xml
COPY ubuntu-look/openbox-rc.xml /usr/local/share/ubuntu-look/openbox-rc.xml
COPY static/icons/yousf1 /usr/share/app-icons/yousf1
COPY static/icons/yousf2 /usr/share/app-icons/yousf2
WORKDIR /app
# Cursor CLI lives on the /data volume (installed at first boot by start.sh):
# baking it into the image pushed the uncompressed size over the 8 GiB unpack
# limit of Fly machines.
RUN useradd -m -s /bin/bash cursorweb && useradd -m -s /bin/bash agyweb && useradd -m -s /bin/bash cyberstrikeuser && \
    groupadd -f claudedg && groupadd -f opencodedg && \
    useradd -m -s /bin/bash -G claudedg claudeuser && \
    useradd -m -s /bin/bash -G opencodedg opencodeuser && \
    groupadd -f ubuntudg && \
    useradd -m -s /bin/bash -G ubuntudg ubuntuuser
# One owned user per on-demand browser/IDE desktop (extra-desktop-start.sh).
RUN for n in 12 13 14 15 16 17; do groupadd -f "ide$n" || true; useradd -m -s /bin/bash -G "ide$n" "ide$n" 2>/dev/null || true; done
RUN rm -rf /usr/share/doc/* /usr/share/man/* /usr/share/info/* /root/.cache /tmp/* /var/log/*.log /var/lib/apt/lists/* /var/cache/debconf/*-old && \
    find /usr/share/locale -mindepth 1 -maxdepth 1 ! -name 'en*' ! -name 'ar*' ! -name 'ku*' ! -name 'ckb*' ! -name 'fa*' ! -name 'tr*' ! -name 'locale.alias' -exec rm -rf {} +
ENV PATH="/root/.local/bin:${PATH}"
COPY *.py *.sh ./
COPY assets ./assets
COPY cursor-web.html antigravity-web.html ./
COPY codex_web_repo ./codex_web_repo
COPY devin-login-browser.desktop /usr/share/applications/devin-login-browser.desktop
COPY static ./static
RUN chmod +x start.sh
ENV PORT=8080
EXPOSE 8080
CMD ["./start.sh"]
