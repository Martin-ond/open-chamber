#!/usr/bin/env bash
# CI only: the regular/historical converter paths are deliberately unchanged.
set -euo pipefail
case "${1:-}" in ''|--verify-only) ;; *) exit 2 ;; esac
if [ "${DOCUMENT_TOOLS_INSTALL_TIMEOUT_SECONDS:-300}" != 300 ]; then
  echo 'CI document setup requires the fixed 300-second budget' >&2; exit 2
fi
deadline=$((SECONDS+300))
usable() { command -v "$1" >/dev/null && timeout 5s "$@" >/dev/null 2>&1; }
ces_available() {
  command -v tesseract >/dev/null && timeout 5s tesseract --list-langs 2>/dev/null | grep -qx ces
}
missing() {
  packages=()
  if ! usable pdftotext -v || ! usable pdftoppm -v; then packages+=(poppler-utils); fi
  if ! usable antiword -h || ! test -r /usr/share/antiword/UTF-8.txt; then packages+=(antiword); fi
  if ! usable tesseract --version; then packages+=(tesseract-ocr); fi
  if ! ces_available; then packages+=(tesseract-ocr-ces); fi
}
missing
if [ "${#packages[@]}" = 0 ]; then
  echo 'Document tools and ces are usable; APT skipped'; exit 0
fi
if [ "${1:-}" = --verify-only ]; then
  echo "Document tools verification failed: ${packages[*]}" >&2; exit 1
fi

# Use the same Ubuntu archive/key, not the slow Azure mirror or third-party
# runner repositories. Do not edit the image's configured system source files.
source /etc/os-release
if [ "$ID" != ubuntu ] || [[ ! "$VERSION_CODENAME" =~ ^[a-z][a-z0-9]+$ ]] ||
   ! test -r /usr/share/keyrings/ubuntu-archive-keyring.gpg; then
  echo 'Unsupported CI image or missing Ubuntu archive key' >&2; exit 2
fi
setup_dir=$(mktemp -d "${RUNNER_TEMP:-/tmp}/ci-document-tools.XXXXXX")
sources="$setup_dir/ubuntu.sources"
trap 'rm -f -- "$sources"; rmdir -- "$setup_dir"' EXIT
cat > "$sources" <<EOF
Types: deb
URIs: https://archive.ubuntu.com/ubuntu
Suites: $VERSION_CODENAME $VERSION_CODENAME-updates
Components: main universe
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg

Types: deb
URIs: https://security.ubuntu.com/ubuntu
Suites: $VERSION_CODENAME-security
Components: main universe
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg
EOF
apt_options=(-o Acquire::Retries=0 -o Acquire::http::Timeout=10 -o Acquire::https::Timeout=10
  -o APT::Update::Error-Mode=any -o APT::Get::List-Cleanup=0
  -o "Dir::Etc::sourcelist=$sources" -o Dir::Etc::sourceparts=-)
apt_bounded() {
  # One shared deadline, with 30 seconds left for final functional verification.
  remaining=$((deadline-SECONDS-30))
  if [ "$remaining" -le 0 ]; then echo 'CI setup time reserve exhausted' >&2; exit 124; fi
  timeout "${remaining}s" sudo -n apt-get "${apt_options[@]}" "$@"
}
echo "Installing only unavailable capabilities: ${packages[*]}"
apt_bounded update
# Reinstall only a selected broken capability, rather than accepting dpkg's
# installed marker when its executable or antiword data is unusable.
apt_bounded install -y --no-install-recommends --reinstall "${packages[@]}"
missing
if [ "${#packages[@]}" != 0 ]; then
  echo "Installed capabilities failed verification: ${packages[*]}" >&2; exit 1
fi
echo 'Document tools and ces verified'
