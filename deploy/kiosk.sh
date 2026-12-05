#!/bin/sh
# Launch the thermal chamber UI full-screen. Restarts Firefox if it ever exits.
PROFILE="$HOME/thermal_chamber/ff-profile"
mkdir -p "$PROFILE"
cp "$HOME/thermal_chamber/user.js" "$PROFILE/user.js"
until curl -s -o /dev/null http://127.0.0.1:8080/api/health; do sleep 1; done
while true; do
  rm -f "$PROFILE/sessionstore.jsonlz4" "$PROFILE/lock" "$PROFILE/.parentlock"
  firefox --kiosk --no-remote --profile "$PROFILE" http://127.0.0.1:8080/
  sleep 2
done
