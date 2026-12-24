#!/usr/bin/env bash
# Shared Ubuntu prerequisites. The caller owns host policy and sudo prompts.
cell_install_packages() {
  local packages apt=(apt-get)
  if [[ ${1:-} == -y ]]; then apt=(env DEBIAN_FRONTEND=noninteractive apt-get); fi
  case "$(uname -m)" in
    aarch64) packages=(qemu-system-arm qemu-efi-aarch64) ;;
    x86_64) packages=(qemu-system-x86 ovmf) ;;
    *) echo 'Unsupported Linux architecture.' >&2; return 2 ;;
  esac
  sudo apt-get update -qq
  sudo "${apt[@]}" install --no-remove --no-install-recommends "$@" \
    "${packages[@]}" qemu-utils ipxe-qemu bubblewrap acl python3-venv ca-certificates curl openssh-client
}

cell_install_lima() (
  set -euo pipefail
  # Manifest digest published at https://github.com/lima-vm/lima/releases/tag/v2.2.1
  version=2.2.1
  digest=4805ceeb791229ecaddcde32bf04b14742f4d036b343ad5d8c478ba5d220fff2
  if command -v limactl >/dev/null; then
    if [[ $(limactl --version) != "limactl version $version" ]]; then
      echo "Existing Lima found. Review and install Lima $version before retrying." >&2
      exit 2
    fi
    return 0
  fi
  tmp=$(mktemp -d)
  trap 'rm -rf -- "$tmp"' EXIT
  cd "$tmp"
  archive="lima-$version-Linux-$(uname -m).tar.gz"
  url="https://github.com/lima-vm/lima/releases/download/v$version"
  fetch() {
    curl -q --proto '=https' --proto-redir '=https' -fsSL --retry 2 --max-time 240 "$url/$1" -o "$1"
  }
  fetch SHA256SUMS
  echo "$digest  SHA256SUMS" | sha256sum -c -
  hash=$(awk -v file="$archive" '$2 == file || $2 == "*"file {print $1}' SHA256SUMS)
  [[ $hash =~ ^[a-f0-9]{64}$ ]] || { echo 'Missing Lima archive digest.' >&2; exit 1; }
  fetch "$archive"
  echo "$hash  $archive" | sha256sum -c -
  sudo tar --keep-old-files --no-same-owner -xzf "$archive" -C /usr/local
  limactl --version
)
