#!/usr/bin/env bash
# User-level installation: desktop entry, icon and (optionally) autostart.
# No root required, nothing is copied outside $HOME.
set -euo pipefail

here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
app_id="cato-kde-connector"
data_dir="${XDG_DATA_HOME:-$HOME/.local/share}"
config_home="${XDG_CONFIG_HOME:-$HOME/.config}"
desktop_dir="$data_dir/applications"
icon_dir="$data_dir/icons/hicolor/scalable/apps"
autostart_dir="$config_home/autostart"

autostart=0
case "${1:-}" in
  "") ;;
  --autostart) autostart=1 ;;
  -h|--help)
    cat <<EOF
usage: ${0##*/} [--autostart]

  (no option)   install or update the launcher and resources
  --autostart   also start the tray automatically at login

If a tray instance is already running, it is stopped before files are updated.
EOF
    exit 0 ;;
  *)
    echo "${0##*/}: unknown option '$1' (try --help)" >&2
    exit 2 ;;
esac

# Stop a running checkout instance before replacing files it may use.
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

mkdir -p "$desktop_dir" "$icon_dir" "$data_dir/$app_id/resources"
install -m 0644 "$here/resources/icon.svg" "$icon_dir/$app_id.svg"
install -m 0644 "$here/resources"/*.png "$data_dir/$app_id/resources/"
install -m 0644 "$here/resources"/*.svg "$data_dir/$app_id/resources/"

sed -e "s|__EXEC__|$here/run.sh|" \
    -e "s|__ICON__|$app_id|" \
    "$here/packaging/$app_id.desktop" > "$desktop_dir/$app_id.desktop"
chmod 0644 "$desktop_dir/$app_id.desktop"

if (( autostart )); then
  mkdir -p "$autostart_dir"
  cp "$desktop_dir/$app_id.desktop" "$autostart_dir/$app_id.desktop"
  echo "autostart enabled: $autostart_dir/$app_id.desktop"
fi

command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$desktop_dir" || true

echo "installed:"
echo "  launcher : $desktop_dir/$app_id.desktop"
echo "  icon     : $icon_dir/$app_id.svg"
echo
echo "Start it now with: $here/run.sh"
(( autostart )) || echo "Enable autostart with: $0 --autostart"
