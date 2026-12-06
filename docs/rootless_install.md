# Rootless Playwright installation (e2e tests without root)

Instructions for running the GUI e2e tests (`pytest -m e2e tests/e2e`) in an
environment **without root/sudo**: Chromium plus system libraries are
downloaded via `apt-get download` + `dpkg -x` into a local directory and
wired up via `LD_LIBRARY_PATH` resp. `FONTCONFIG_FILE`.

Prerequisite: network access to PyPI and the apt repositories (Debian/Ubuntu).

## Quick path: setup script

```bash
pip install -e ".[dev]"
python3 -m playwright install chromium   # downloads the browser binary to ~/.cache/ms-playwright
./scripts/setup_rootless_e2e.sh          # installs the Chromium libs, idempotent, see below
. /tmp/e2e-env.sh                         # sets FONTCONFIG_FILE + LD_LIBRARY_PATH
python3 -m pytest -m e2e tests/e2e
```

`scripts/setup_rootless_e2e.sh` automates steps 2–3 below
(package download with fallback without the `t64` suffix, unpacking, fontconfig,
`ldd` check for missing libraries) and writes the env vars to
`/tmp/e2e-env.sh`. All directories are overridable via environment
variables (`LIBS_DIR`, `DEBS_DIR`, `FONTS_CONF`, `ENV_FILE`, ...).

## 1. Python packages

```bash
pip install -e ".[dev]"   # installs pytest, playwright, fastapi, uvicorn, among others
python3 -m playwright install chromium   # downloads the browser binary to ~/.cache/ms-playwright
```

PyPI; `scripts/setup_rootless_e2e.sh` installs them too (step 0).

## 2. Load system libraries without root

Put apt lists and downloads into user-writable directories:

```bash
mkdir -p /tmp/apt/lists/partial /tmp/apt/cache/archives/partial /tmp/debs /tmp/libs
APT_OPTS="-o Dir::State::Lists=/tmp/apt/lists -o Dir::Cache=/tmp/apt/cache -o APT::Get::List-Cleanup=0"
apt-get $APT_OPTS update
```

Download the required packages (on Debian 13/trixie with the `t64` suffix, adjust the package list if needed; skip a single failing package):

```bash
cd /tmp/debs
for p in libglib2.0-0t64 libnss3 libnspr4 libdbus-1-3 libatk1.0-0t64 \
         libatk-bridge2.0-0t64 libcups2t64 libdrm2 libxkbcommon0 libxcomposite1 \
         libxdamage1 libxfixes3 libxrandr2 libgbm1 libasound2t64 libpango-1.0-0 \
         libcairo2 libatspi2.0-0t64 libx11-6 libxcb1 libxext6 libexpat1 libffi8 \
         libpcre2-8-0 libselinux1 libmount1 libblkid1 liblzma5 libbz2-1.0 libbsd0 \
         libmd0 libsystemd0 libudev1 libgcrypt20 libgpg-error0 libpng16-16t64 \
         libfreetype6 libfontconfig1 libuuid1 libwayland-client0 libxshmfence1 \
         libxxf86vm1 libxrender1 libxinerama1 libxi6 libxtst6 libxss1 libxcursor1 \
         libxau6 libxdmcp6 fontconfig-config fonts-dejavu-core; do
  apt-get $APT_OPTS download "$p" >/dev/null 2>&1 || echo "FAIL: $p"
done
for d in *.deb; do dpkg -x "$d" /tmp/libs; done
```

Check remaining missing libraries:

```bash
LD_LIBRARY_PATH=/tmp/libs/usr/lib/x86_64-linux-gnu \
  ldd ~/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell \
  | grep "not found"   # must be empty
```

## 3. Fontconfig (otherwise the renderer crashes with SkFontMgr-FATAL)

```bash
sed -e 's|/usr/share/fonts|/tmp/libs/usr/share/fonts|g' \
    -e 's|/usr/local/share/fonts|/tmp/libs/usr/local/share/fonts|g' \
    -e 's|~/.fonts|/tmp/libs/home/fonts|g' \
    /tmp/libs/etc/fonts/fonts.conf > /tmp/fonts.conf
```

## 4. Run the e2e tests

```bash
cd <repo-root>
# after the setup script it is enough to: . /tmp/e2e-env.sh
FONTCONFIG_FILE=/tmp/fonts.conf \
LD_LIBRARY_PATH=/tmp/libs/usr/lib/x86_64-linux-gnu \
  python3 -m pytest -m e2e tests/e2e
```

## Notes

- Without `FONTCONFIG_FILE` the headless renderer aborts on the first page load
  with `FATAL: .../SkFontMgr_FontConfigInterface.cpp:163 Not implemented`;
  `page.fill`/clicks then never land in the DOM.
- `playwright install chromium --with-deps` needs root and fails in
  rootless sandboxes — hence the manual path above.
- In normal CI environments with root, `python3 -m playwright install --with-deps chromium` is enough.
