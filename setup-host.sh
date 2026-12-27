#!/usr/bin/env bash
# setup-host.sh: install the host side of cells on macOS or Linux (idempotent).
#
# Run once with root:
#   sudo ./setup-host.sh
#
# Re-run after updating the ops tree; it replaces the installed CLI, shim,
# proxy policy and wrappers. Use a fresh base for the workspace command set.
#
# Layout:
#   /opt/cell/bin        installed CLI and helpers (root-owned)
#   /opt/cell/share      shim, bundles, templates, egress policy (root-owned)
#   /opt/cell/home       home for the cell user
#   /opt/cell/lima       LIMA_HOME for the cell user
#   /opt/cell/cells/<name>     one directory per cell
#   /opt/cell/keys       per-cell security keys and the model credential
#   /opt/cell/logs       host logs
#   /usr/local/bin/cell  wrapper: run the CLI as the cell user
#
# The host user runs no cell code; a guest compromise lands in the cell user,
# not the operator's account.

set -euo pipefail

PROG=${0##*/}
CELL_USER=cell
DEDICATED=
CELL_ROOT=/opt/cell
OPERATOR=${SUDO_USER:-}
if [ -z "$OPERATOR" ] || [ "$OPERATOR" = "root" ]; then
  # Under `do shell script ... with administrator privileges` SUDO_USER is
  # empty; the console owner is the human running the session.
  OPERATOR=$(stat -f %Su /dev/console 2>/dev/null || stat -c %U /dev/console 2>/dev/null || true)
fi
[ -n "$OPERATOR" ] || OPERATOR=$(logname 2>/dev/null || id -un)
BIN_DIR=/usr/local/bin
WRAPPER=1
LOCAL=0
TINFOIL=0
LOCAL_ARGS=()

usage() {
  sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
  cat <<'EOF'

Options:
  --offline           stage the installed LM Studio Qwen3.8 27B and llama.cpp on this Mac
  --qwen GGUF SERVER  stage a local Qwen GGUF and llama-server (Linux or macOS)
  --tinfoil           install Tinfoil SDK only (inference disabled by network policy)
  --dedicated <name>  separate single-cell installation, account and wrapper
  --user <name>       host user for cells (default: cell)
  --root <dir>        root dir for cells (default: /opt/cell)
  --operator <name>   user allowed to run `cell` via sudo (default: $SUDO_USER)
  --bin-dir <dir>     where to install the `cell` wrapper (default: /usr/local/bin)
  --no-wrapper        do not install the wrapper
  -h, --help          this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --offline) LOCAL=1; shift ;;
    --follow-near|--trust-near-updates) echo "Install with sudo ./setup-host.sh, then review automatic updates with cell model trust --provider near." >&2; exit 2 ;;
    --tinfoil) TINFOIL=1; shift ;;
    --qwen) LOCAL=1; LOCAL_ARGS=("${2:?GGUF path required}" "${3:?llama-server path required}"); shift 3 ;;
    --dedicated) DEDICATED=${2:?name required}; shift 2 ;;
    --user) CELL_USER=${2:-}; shift 2 ;;
    --root) CELL_ROOT=${2:-}; shift 2 ;;
    --operator) OPERATOR=${2:-}; shift 2 ;;
    --bin-dir) BIN_DIR=${2:-}; shift 2 ;;
    --creds) echo "Use cell model auth NAME with stdin" >&2; exit 2 ;;
    --no-wrapper) WRAPPER=0; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "$PROG: unknown argument $1" >&2; exit 2 ;;
  esac
done

OS=$(uname -s)
owner_uid() {
  if [[ "$OS" == Linux ]]; then stat -c %u "$1"; else stat -f %u "$1"; fi
}
if [[ -n "$DEDICATED" ]]; then
  [[ "$DEDICATED" =~ ^[a-z][a-z0-9]{1,15}$ && "$CELL_USER" == cell && "$CELL_ROOT" == /opt/cell && "$BIN_DIR" == /usr/local/bin ]] || {
    echo "Use --dedicated alone with a short lowercase name." >&2
    exit 2
  }
  # Reserve command names before allocating a service user.
  python3 -IB "$(dirname "$0")/bin/cell_labels.py" "$DEDICATED"
  CELL_USER="cell_$DEDICATED"
  CELL_ROOT="/opt/cell-$DEDICATED"
  BIN_DIR="$CELL_ROOT/bin-public"
  if [[ -e "$CELL_ROOT" || -L "$CELL_ROOT" ]] || id -u "$CELL_USER" >/dev/null 2>&1; then
    [[ ! -L "$CELL_ROOT" && -f "$CELL_ROOT/dedicated" && ! -L "$CELL_ROOT/dedicated" && $(owner_uid "$CELL_ROOT/dedicated") == 0 && $(cat "$CELL_ROOT/dedicated") == "$DEDICATED" ]] || {
      echo "Refusing to repurpose an existing account or installation" >&2
      exit 2
    }
  fi
elif [[ -e "$CELL_ROOT/dedicated" ]]; then
  echo "Use --dedicated to update this installation" >&2
  exit 2
fi
[ "$(id -u)" -eq 0 ] || { echo "$PROG: run with sudo" >&2; exit 2; }
case "$CELL_ROOT" in
  /) echo "$PROG: --root cannot be /" >&2; exit 2 ;;
  *\'*) echo "$PROG: --root cannot contain a single quote" >&2; exit 2 ;;
esac
if [ -z "$CELL_USER" ] || [ -z "$OPERATOR" ]; then
  echo "$PROG: empty user" >&2
  exit 2
fi
id "$OPERATOR" >/dev/null 2>&1 || { echo "$PROG: no operator user $OPERATOR" >&2; exit 2; }

SRC=$(cd "$(dirname "$0")" && pwd -P)
for source in images/{acme,folio,purple}/cell.toml bin/cell bin/near-models.json bin/cell_{volume,cli,dashboard,output,export,prompt,keys,key_operator,directory,mounts,bulk,resources,workbench,pull,oci_cache,replay,preview,local,linux,providers,opencode,quota,billing,inspect,stop,watchdog,warm,lifecycle,checks,network,assurance,release,recovery,labels}.py templates/{volume,runner,tool_mcp,tool_worker,workbench,replay}.py templates/networks.json templates/workbench-images.json \
              scripts/install-status.py egress-policy.py model/{locked.mjs,wire.mjs,dcap.bundle.js,near.bundle.mjs,package.json}; do
  [[ -s "$SRC/$source" && ! -L "$SRC/$source" ]] || {
    echo "$PROG: missing or invalid Cell source $source" >&2
    exit 2
  }
done

[[ ( "$OS" == Darwin || "$OS" == Linux ) && "$CELL_USER" != root && "$OPERATOR" != "$CELL_USER" ]] || exit 2
[[ "$CELL_ROOT" =~ ^/[A-Za-z0-9_/-]+$ && "$CELL_ROOT" != / && "$CELL_ROOT" != *//* ]] || exit 2
[[ "$CELL_USER" =~ ^[a-zA-Z_][a-zA-Z0-9_-]*$ && "$OPERATOR" =~ ^[a-zA-Z_][a-zA-Z0-9_-]*$ ]] || exit 2
for dir in "$CELL_ROOT" "$CELL_ROOT"/{lima,home,keys,cells,archive,logs,venv,share,share/cells,share/cells/templates,bin}; do
  [[ ! -L "$dir" ]] || { echo "Refusing symbolic link at $dir" >&2; exit 2; }
done

# Check for unexpected installed files before replacing any code.
python3 -IB "$SRC/scripts/install-status.py" "$CELL_ROOT" --check-templates "$SRC/templates"
# Capture the old release before replacing any files. Never run the old CLI as root.
previous=$(python3 -IB "$SRC/scripts/install-status.py" "$CELL_ROOT" --previous)

# ---- cell user -------------------------------------------------------------

if [[ "$OS" == Linux ]]; then
  for tool in limactl setfacl bwrap python3; do command -v "$tool" >/dev/null || { echo "Missing $tool" >&2; exit 2; }; done
  if ! id -u "$CELL_USER" >/dev/null 2>&1; then
    # The directory setup below creates the private home and its parent.
    useradd -M -d "$CELL_ROOT/home" -s /bin/bash -U "$CELL_USER"
    for group in kvm render video; do
      if getent group "$group" >/dev/null; then usermod -aG "$group" "$CELL_USER"; fi
    done
  fi
  [[ "$(id -u "$CELL_USER")" != 0 && "$(getent passwd "$CELL_USER" | cut -d: -f6)" == "$CELL_ROOT/home" ]] || {
    echo "Existing account is not the expected service user" >&2; exit 2
  }
  sudo -u "$CELL_USER" test -w /dev/kvm || { echo "Grant the service account KVM access" >&2; exit 2; }
  sudo -u "$CELL_USER" /usr/bin/bwrap --unshare-net --bind / / --chdir / -- /bin/true || {
    echo "Private network namespaces required. On Ubuntu 24.04 check the Bubblewrap AppArmor profile in docs/LOCAL.md." >&2
    exit 2
  }
elif ! id -u "$CELL_USER" >/dev/null 2>&1; then
    uid=550
    while dscl . -list /Users UniqueID | awk '{print $2}' | grep -qx "$uid"; do
      uid=$((uid + 1))
    done
    dscl . -create "/Users/$CELL_USER"
    dscl . -create "/Users/$CELL_USER" RealName "Cell"
    dscl . -create "/Users/$CELL_USER" UniqueID "$uid"
    dscl . -create "/Users/$CELL_USER" PrimaryGroupID 20
    dscl . -create "/Users/$CELL_USER" NFSHomeDirectory "$CELL_ROOT/home"
    dscl . -create "/Users/$CELL_USER" UserShell /bin/bash
    dscl . -create "/Users/$CELL_USER" IsHidden 1
    dscl . -create "/Users/$CELL_USER" GeneratedUID "$(uuidgen)"
    dscl . -passwd "/Users/$CELL_USER" "$(openssl rand -hex 24)" >/dev/null
    dscacheutil -flushcache >/dev/null 2>&1 || true
else
  [[ "$(id -u "$CELL_USER")" != 0 ]] || exit 2
  dscl . -read "/Users/$CELL_USER" NFSHomeDirectory | grep -Fqx "NFSHomeDirectory: $CELL_ROOT/home" || {
    echo "Existing account is not the expected service user" >&2
    exit 2
  }
fi

# ---- directories -----------------------------------------------------------

install -d -m 755 "$CELL_ROOT"
if [[ -n "$DEDICATED" ]]; then
  printf '%s\n' "$DEDICATED" > "$CELL_ROOT/dedicated"
  chmod 644 "$CELL_ROOT/dedicated"
fi
install -d -m 755 "$CELL_ROOT/bin" "$CELL_ROOT/share" "$CELL_ROOT/share/cells"
install -d -m 711 "$CELL_ROOT/cells" "$CELL_ROOT/logs" "$CELL_ROOT/archive"
install -d -m 700 "$CELL_ROOT/home" "$CELL_ROOT/lima" "$CELL_ROOT/keys"
install -d -m 700 "$CELL_ROOT/home/tmp"

GROUP=staff
ADMIN_GROUP=wheel
if [[ "$OS" == Linux ]]; then GROUP=root; ADMIN_GROUP=root; fi
chown "$CELL_USER:$GROUP" "$CELL_ROOT/cells" "$CELL_ROOT/logs" "$CELL_ROOT/archive"
chown "$CELL_USER:$GROUP" "$CELL_ROOT/lima" "$CELL_ROOT/keys"
chown "$CELL_USER:$GROUP" "$CELL_ROOT/home" "$CELL_ROOT/home/tmp"
chown root:"$GROUP" "$CELL_ROOT" "$CELL_ROOT/bin" "$CELL_ROOT/share" "$CELL_ROOT/share/cells"
chmod 755 "$CELL_ROOT" "$CELL_ROOT/bin" "$CELL_ROOT/share" "$CELL_ROOT/share/cells"
chmod 711 "$CELL_ROOT/cells" "$CELL_ROOT/archive"
chmod 700 "$CELL_ROOT/logs"
chmod 700 "$CELL_ROOT/home" "$CELL_ROOT/lima"
chmod 700 "$CELL_ROOT/keys"

# ---- installed code (root-owned; the cell user cannot change policy) ------


install -d -m 755 "$CELL_ROOT/share/cells/images"
for family in acme folio purple; do
  install -d -m 755 "$CELL_ROOT/share/cells/images/$family"
  install -m 644 "$SRC/images/$family/cell.toml" "$CELL_ROOT/share/cells/images/$family/cell.toml"
done
install -d -m 755 "$CELL_ROOT/share/cells/templates"
python3 -IB "$SRC/scripts/install-status.py" "$CELL_ROOT" --templates "$SRC/templates"
cp "$SRC/egress-policy.py" "$CELL_ROOT/share/cells/egress-policy.py"
install -d -m 755 "$CELL_ROOT/share/cells/model"
install -m 644 "$SRC/model/locked.mjs" "$SRC/model/wire.mjs" "$SRC/model/dcap.bundle.js" "$SRC/model/near.bundle.mjs" "$SRC/model/package.json" "$CELL_ROOT/share/cells/model/"
install -m 644 "$SRC/bin/near-models.json" "$SRC"/bin/cell_*.py "$CELL_ROOT/bin/"

for f in cell cell_rotation.py cell-egress-test cell-incognito cell-export-db cell-show-db; do
  install -m 755 "$SRC/bin/$f" "$CELL_ROOT/bin/$f"
done

chown -R -P root:"$GROUP" "$CELL_ROOT/bin" "$CELL_ROOT/share/cells"
find "$CELL_ROOT/bin" "$CELL_ROOT/share/cells" -type d -exec chmod go-w {} +
find "$CELL_ROOT/bin" -type f -exec chmod 755 {} +
find "$CELL_ROOT/share/cells" -type d -exec chmod 755 {} +
find "$CELL_ROOT/share/cells" -type f -exec chmod 644 {} +
# ---- tool paths (stable for the cell user) --------------------------------

CELL_PATH="$CELL_ROOT/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
if [[ "$OS" == Darwin ]]; then
node_path=
for p in /opt/homebrew/bin/node /usr/local/bin/node; do
  [ -x "$p" ] && node_path=$p && break
done
if [ -z "$node_path" ]; then
  for p in "/Users/$OPERATOR"/.local/share/fnm/node-versions/*/installation/bin/node \
           "/Users/$OPERATOR"/.nvm/versions/node/*/bin/node; do
    [ -x "$p" ] && node_path=$p && break
  done
fi
if [ -z "$node_path" ]; then
  node_path=$(sudo -u "$OPERATOR" -H bash -lc 'command -v node' 2>/dev/null || true)
fi
if [ -n "$node_path" ] && [ -x "$node_path" ]; then
  node_real=$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$node_path")
  ln -sfn "$node_real" "$CELL_ROOT/bin/node"
  chown -h root:"$GROUP" "$CELL_ROOT/bin/node"
else
  echo "$PROG: Node is required" >&2; exit 2
fi

"$CELL_ROOT/bin/node" -e 'if (+process.versions.node.split(".")[0] < 22) process.exit(1)'
fi
# ---- Host cryptography and authenticated inference service -----------------
PY=python3
[ -x /opt/homebrew/bin/python3 ] && PY=/opt/homebrew/bin/python3
# sudo may preserve the operator's HOME. Never use their pip cache as root.
install_host_dependencies() {
  "$CELL_ROOT/venv/bin/python" -I -m pip install --no-cache-dir --disable-pip-version-check "$@"
}
if ! "$CELL_ROOT/venv/bin/python" -I -c 'import cryptography' 2>/dev/null; then
  "$PY" -m venv "$CELL_ROOT/venv"
  install_host_dependencies -q 'cryptography==50.0.2'
  chown -R root:"$GROUP" "$CELL_ROOT/venv"
  chmod -R go-w "$CELL_ROOT/venv"
fi
if ! "$CELL_ROOT/venv/bin/python" -I -c 'import yaml; assert yaml.__version__ == "6.0.3"' 2>/dev/null; then
  install_host_dependencies -q 'PyYAML==6.0.3'
fi
if [[ "$TINFOIL" == 1 ]]; then
  install_host_dependencies --only-binary=:all: \
    'cryptography==50.0.2' 'tinfoil[openai]==0.16.1'
  "$CELL_ROOT/venv/bin/python" -IB -c 'from tinfoil import create_client; import openai'
fi
if [[ "$LOCAL" == 1 ]]; then
  "$CELL_ROOT/venv/bin/python" -IB "$SRC/scripts/stage-local.py" "$CELL_ROOT" "$OPERATOR" "${LOCAL_ARGS[@]+"${LOCAL_ARGS[@]}"}"
fi
# Never lower permissions on old keys. New cells use explicit credentials.
"$CELL_ROOT/venv/bin/python" -I -c 'import cryptography,sqlite3,sys; assert sys.version_info >= (3,12) and hasattr(sqlite3.Connection,"deserialize")'
# Restrict sudo to the root-owned launcher. No privileged firewall commands.
[[ -d /etc/sudoers.d ]] || install -d -m 755 /etc/sudoers.d
launcher="$CELL_ROOT/bin/launch"
cat > "$launcher" <<EOF
#!/bin/bash
ulimit -c 0 || exit 1
exec /usr/bin/env -i HOME=$CELL_ROOT/home TMPDIR=$CELL_ROOT/home/tmp USER=$CELL_USER LOGNAME=$CELL_USER SHELL=/bin/bash LIMA_HOME=$CELL_ROOT/lima CELL_HOME=$CELL_ROOT CELL_OPERATOR=$OPERATOR CELL_DEDICATED=$DEDICATED PATH=$CELL_PATH $CELL_ROOT/venv/bin/python -I $CELL_ROOT/bin/cell "\$@"
EOF
chmod 755 "$launcher"
rules=$(mktemp /etc/sudoers.d/.cell.XXXXXX)
printf '%s ALL=(%s) NOPASSWD: %s\n' "$OPERATOR" "$CELL_USER" "$launcher" > "$rules"
chmod 440 "$rules"
visudo -cf "$rules" >/dev/null
sudoers_name=wyc-cell
[ "$CELL_USER" = cell ] || sudoers_name="wyc-cell-$CELL_USER"
mv -f "$rules" "/etc/sudoers.d/$sudoers_name"
if [ "$WRAPPER" = 1 ]; then
  if [[ ! -d "$BIN_DIR" ]]; then install -d -m 755 "$BIN_DIR"; fi
  [[ ! -L "$BIN_DIR/cell" ]] || exit 2
  cat > "$BIN_DIR/cell" <<EOF
#!/bin/bash
ulimit -c 0 || exit 1
if [ "\$1" = show ] || [ "\$1" = bundle ] || [ "\$1" = --version ] ||
    { [ "\$1" = data ] && { [ "\$2" = show ] || [ "\$2" = bundle ]; }; }; then
  exec /usr/bin/env -i HOME="\$HOME" CELL_HOME=$CELL_ROOT PATH=$CELL_PATH $CELL_ROOT/venv/bin/python -I $CELL_ROOT/bin/cell "\$@"
fi
# Validate private options before any argv is passed to sudo. Respect site
# recording policy and refuse private sessions if I/O logging is enabled.
for option in "\$@"; do
  case "\$option" in
    --incognito|--ephemeral)
      /usr/bin/env -i PATH=$CELL_PATH "$CELL_ROOT/venv/bin/python" -I -c '
import runpy, sys
code=runpy.run_path(sys.argv[1])
code["parse_cli"](sys.argv[2:])
' "$CELL_ROOT/bin/cell" "\$@" || exit 2
      listing=\$(/usr/bin/sudo -n -l) || { echo "Cannot verify sudo recording policy" >&2; exit 2; }
      if printf '%s\n' "\$listing" | /usr/bin/grep -Eiq '(^|[[:space:],:])log_(input|output|stdin|stdout|stderr|ttyin|ttyout|subcmds)'; then
        echo 'Private sessions unavailable under this recording policy.' >&2
        exit 2
      fi
      break ;;
  esac
done
export CELL_DEDICATED="$DEDICATED"
exec "$CELL_ROOT/venv/bin/python" -I "$CELL_ROOT/bin/cell_opencode.py" "$CELL_USER" "$launcher" "\$@"
EOF
  chown root:"$ADMIN_GROUP" "$BIN_DIR/cell"
  chmod 755 "$BIN_DIR/cell"
  install -m 755 "$SRC/bin/cell-egress-test" "$SRC/bin/cell-incognito" "$BIN_DIR/"
  installed=$("$BIN_DIR/cell" --version)
else
  installed=$("$CELL_ROOT/venv/bin/python" -I "$CELL_ROOT/bin/cell" --version)
fi
expected=$("$CELL_ROOT/venv/bin/python" -IB "$SRC/bin/cell" --version)
[[ "$installed" == "$expected" && "$installed" =~ ^cell\ 4\.[0-9]+\.[0-9]+(-rc\.[1-9][0-9]{0,2})?$ ]] || {
  echo "$PROG: installed launcher does not match the source release" >&2
  exit 2
}
source_manifest=$("$CELL_ROOT/venv/bin/python" -IB "$SRC/bin/cell" --version --json)
installed_manifest=$("$CELL_ROOT/venv/bin/python" -IB "$CELL_ROOT/bin/cell" --version --json)
if [[ "$source_manifest" != "$installed_manifest" ]]; then
  echo "$PROG: installed runtime fingerprint differs from this checkout. Check installed templates and bin/cell_*.py before launch." >&2
  exit 2
fi
status_args=("$CELL_ROOT" --installed "${installed#cell }" --from-version "$previous" --name "${DEDICATED:-acme}")
if [[ "$WRAPPER" == 1 ]]; then status_args+=(--bin-dir "$BIN_DIR"); fi
if [[ "$LOCAL" == 1 ]]; then status_args+=(--offline); fi
"$CELL_ROOT/venv/bin/python" -IB "$SRC/scripts/install-status.py" "${status_args[@]}"
