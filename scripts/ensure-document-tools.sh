#!/usr/bin/env bash
set -euo pipefail
install_timeout="${DOCUMENT_TOOLS_INSTALL_TIMEOUT_SECONDS:-60}"
case "$install_timeout" in
  60|300) ;;
  *) echo 'Unsupported document tools installation timeout' >&2; exit 2 ;;
esac
# Hosted runners already provide most converters. Never refresh the entire APT
# index for every sync; install only genuinely missing capabilities, fail closed.
packages=()
command -v pdftotext >/dev/null || packages+=(poppler-utils)
command -v antiword >/dev/null || packages+=(antiword)
if ! command -v tesseract >/dev/null; then
  packages+=(tesseract-ocr tesseract-ocr-ces)
elif ! tesseract --list-langs 2>/dev/null | grep -qx ces; then
  packages+=(tesseract-ocr-ces)
fi
if [ "${#packages[@]}" -gt 0 ]; then
  timeout "${install_timeout}s" sudo apt-get -o Acquire::Retries=0 -o Acquire::http::Timeout=10 \
    install -y --no-install-recommends "${packages[@]}"
fi
command -v pdftotext >/dev/null
command -v antiword >/dev/null
tesseract --list-langs 2>/dev/null | grep -qx ces
