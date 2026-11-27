#!/usr/bin/env bash
# Reverses install.sh: stops the tray, removes the installed application, the
# desktop entry, the icon and the autostart entry. Personal data (configuration and log) is kept unless
# --purge is given, and the checkout itself is never touched.
set -euo pipefail

here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
app_id="cato-kde-connector"
data_dir="${XDG_DATA_HOME:-$HOME/.local/share}"
config_home="${XDG_CONFIG_HOME:-$HOME/.config}"
state_dir="${XDG_STATE_HOME:-$HOME/.local/state}"

desktop_file="$data_dir/applications/$app_id.desktop"
icon_file="$data_dir/icons/hicolor/scalable/apps/$app_id.svg"
autostart_file="$config_home/autostart/$app_id.desktop"
app_dir="$data_dir/$app_id"
config_dir="$config_home/$app_id"
log_glob="$state_dir/$app_id.log"

purge=0
assume_yes=0
for arg in "$@"; do
  case "$arg" in
    --purge) purge=1 ;;
    -y|--yes) assume_yes=1 ;;
    -h|--help)
      cat <<EOF
usage: ${0##*/} [--purge] [--yes]

  (no option)  remove the installed application, launcher, icon and autostart entry
  --purge      also remove the configuration and the log files
  --yes        do not ask for confirmation when purging

The source checkout is never removed: delete $here yourself when done.
EOF
      exit 0 ;;
    *)
      echo "${0##*/}: unknown option '$arg' (try --help)" >&2
      exit 2 ;;
  esac
done

# --- stop a running instance ------------------------------------------------
# The pattern is anchored so this script's own command line cannot match it.
if pgrep -f -- '^python3 -m cato_kde_connector' >/dev/null 2>&1; then
  pkill -f -- '^python3 -m cato_kde_connector' || true
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    pgrep -f -- '^python3 -m cato_kde_connector' >/dev/null 2>&1 || break
    sleep 0.5
  done
  if pgrep -f -- '^python3 -m cato_kde_connector' >/dev/null 2>&1; then
    echo "warning: the tray application is still running, kill it manually" >&2
  else
    echo "stopped the running tray application"
  fi
fi

# --- remove what install.sh created ----------------------------------------
removed=0
for target in "$autostart_file" "$desktop_file" "$icon_file"; do
  if [[ -e "$target" ]]; then
    rm -f -- "$target"
    echo "removed  $target"
    removed=1
  fi
done
# Code, resources and launcher installed by install.sh. Configuration and log
# live elsewhere (~/.config, ~/.local/state) and are handled by --purge.
if [[ -n "$app_id" && -d "$app_dir" ]]; then
  rm -rf -- "$app_dir"
  echo "removed  $app_dir"
  removed=1
fi

(( removed )) || echo "nothing installed under $data_dir / $config_home/autostart"

command -v update-desktop-database >/dev/null 2>&1 &&
  update-desktop-database "$data_dir/applications" 2>/dev/null || true

# --- optional: personal data ------------------------------------------------
if (( purge )); then
  echo
  echo "About to delete:"
  [[ -d "$config_dir" ]] && echo "  $config_dir  (configuration, holds the user name)"
  compgen -G "$log_glob*" >/dev/null && echo "  $log_glob*  (log; may contain client output)"
  if [[ ! -d "$config_dir" ]] && ! compgen -G "$log_glob*" >/dev/null; then
    echo "  (nothing - already clean)"
  else
    if (( ! assume_yes )) && [[ -t 0 ]]; then
      read -r -p "Proceed? [y/N] " reply
      [[ "$reply" == [yY]* ]] || { echo "kept."; exit 0; }
    elif (( ! assume_yes )); then
      echo "refusing to purge without a terminal; re-run with --yes" >&2
      exit 1
    fi
    rm -rf -- "$config_dir"
    rm -f -- "$log_glob" "$log_glob".*
    echo "purged configuration and log"
  fi
else
  echo
  echo "Kept (use --purge to remove):"
  [[ -d "$config_dir" ]] && echo "  $config_dir"
  compgen -G "$log_glob*" >/dev/null && echo "  $log_glob*"
fi

# --- things this script must not touch -------------------------------------
if [[ -e "/etc/sudoers.d/$app_id" ]]; then
  echo
  echo "A sudoers rule is still installed and needs root to remove:"
  echo "  sudo rm /etc/sudoers.d/$app_id"
fi

echo
echo "Done. The checkout at $here was left untouched."
