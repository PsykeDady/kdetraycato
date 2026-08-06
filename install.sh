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
[[ "${1:-}" == "--autostart" ]] && autostart=1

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
