#!/usr/bin/env bash
# Run only against a clean, throwaway AVD created by the dedicated CI job.
set -euo pipefail
apk="${1:?Expected Preview APK path}"
evidence="${2:?Expected evidence directory}"
sdk="${ANDROID_HOME:?Expected Android SDK}"
pkg=com.andrin.examcountdown.preview
target="com.andrin.examcountdown.MainActivity"
serial=emulator-5560
adb=("$sdk/platform-tools/adb" -s "$serial")
emu="$sdk/emulator/emulator"
boot_seconds=220
launch_seconds=70

mkdir -p "$evidence"
sha256sum "$apk" > "$evidence/preview-sha256.txt"
test -f "${ANDROID_AVD_HOME:?Expected fresh AVD home}/TestColdownPreview.avd/config.ini"
"$sdk/platform-tools/adb" start-server
# Do not install on any pre-existing device (even one with our reserved serial).
devices="$("$sdk/platform-tools/adb" devices)"
if [[ "$(awk 'NR > 1 && NF {print $1}' <<<"$devices")" != "" ]]; then
  echo "A device was already connected; refusing to run the disposable AVD test." >&2
  exit 1
fi
"$emu" -avd TestColdownPreview -port 5560 -no-window -no-audio -no-snapshot \
  -no-boot-anim -no-metrics -gpu swiftshader > "$evidence/emulator.log" 2>&1 &
emulator_pid=$!
cleanup() {
  kill "$emulator_pid" 2>/dev/null || true
  wait "$emulator_pid" 2>/dev/null || true
}
trap cleanup EXIT

device() { timeout 12 "${adb[@]}" shell "$@"; }
resume_state() {
  device dumpsys activity activities | awk '/[tT]opResumedActivity|mResumedActivity/ {print}' | tr -d '\r'
}
is_preview() {
  [[ "$1" == *"$pkg/$target"* || "$1" == *"$pkg/.MainActivity"* ]]
}

deadline=$((SECONDS + boot_seconds))
ready=false
while (( SECONDS < deadline )); do
  if ! kill -0 "$emulator_pid" 2>/dev/null; then
    echo "The emulator stopped before a usable Android launcher was available." >&2
    exit 1
  fi
  boot="$(device getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)"
  if [[ "$boot" == 1 ]]; then
    user="$(device dumpsys user 2>/dev/null || true)"
    foreground="$(resume_state 2>/dev/null || true)"
    if [[ "$user" == *RUNNING_UNLOCKED* && -n "$foreground" && "$foreground" != *FallbackHome* ]]; then
      ready=true
      break
    fi
  fi
  sleep 3
done
if [[ "$ready" != true ]]; then
  echo "Android did not reach an unlocked non-fallback launcher; Preview startup was not tested." >&2
  exit 1
fi
printf '%s\n' "$foreground" > "$evidence/boot-foreground.txt"
timeout 45 "${adb[@]}" install "$apk" | tee "$evidence/install.txt"
launcher="$(device cmd package resolve-activity --brief --user 0 \
  -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -p "$pkg" | tr -d '\r' | tail -n1)"
if [[ "$launcher" != "$pkg/$target" && "$launcher" != "$pkg/.MainActivity" ]]; then
  echo "The installed Preview did not resolve to its own launcher: $launcher" >&2
  exit 1
fi
printf '%s\n' "$launcher" > "$evidence/launcher.txt"
timeout 45 "${adb[@]}" shell am start -W --user 0 -n "$launcher" | tee "$evidence/start.txt"

deadline=$((SECONDS + launch_seconds))
while (( SECONDS < deadline )); do
  foreground="$(resume_state 2>/dev/null || true)"
  if is_preview "$foreground" &&
     timeout 15 "${adb[@]}" shell uiautomator dump /sdcard/testcoldown-startup.xml >/dev/null &&
     device cat /sdcard/testcoldown-startup.xml > "$evidence/visible-ui.xml" &&
     python3 - "$evidence/visible-ui.xml" "$pkg" <<'PY'
from pathlib import Path
import re
from xml.etree import ElementTree
import sys

try:
    root = ElementTree.fromstring(Path(sys.argv[1]).read_bytes())
except (OSError, ElementTree.ParseError):
    raise SystemExit(1)
for node in root.iter("node"):
    if node.get("package") != sys.argv[2] or not (node.get("text") or node.get("content-desc") or "").strip():
        continue
    bounds = re.fullmatch(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", node.get("bounds", ""))
    if bounds:
        left, top, right, bottom = map(int, bounds.groups())
        if right > left and bottom > top:
            raise SystemExit(0)
raise SystemExit(1)
PY
  then
    # Recheck after the UI capture: a splash or a background process is not enough.
    foreground="$(resume_state)"
    if is_preview "$foreground"; then
      printf '%s\n' "$foreground" > "$evidence/preview-foreground.txt"
      echo "Android Preview launcher is in the foreground and its UI contains app-owned visible content."
      exit 0
    fi
  fi
  sleep 3
done
echo "Preview was installed, but its foreground UI was not confirmed." >&2
exit 1
