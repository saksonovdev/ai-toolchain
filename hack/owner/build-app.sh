#!/bin/sh
set -eu

: "${CLIENT_ID:?Укажите Client ID GitHub App.}"
: "${BUNDLE_ID:?Укажите идентификатор приложения macOS.}"
: "${SIGN_ID:?Укажите сертификат подписи.}"
: "${PROFILE:?Укажите профиль подготовки macOS.}"

umask 077
dir=$(mktemp -d)
app="$dir/IssueApproval.app"
contents="$app/Contents"
mkdir -p "$contents/MacOS"
cp "$PROFILE" "$contents/embedded.provisionprofile"
/usr/bin/security cms -D -i "$PROFILE" -o "$dir/profile.plist"
team=$(/usr/bin/plutil -extract TeamIdentifier.0 raw "$dir/profile.plist")
identifier=$(/usr/libexec/PlistBuddy -c 'Print :Entitlements:com.apple.application-identifier' "$dir/profile.plist")
if [ "$identifier" != "$team.$BUNDLE_ID" ]; then
  echo 'Проверьте явный App ID в профиле macOS.' >&2
  exit 1
fi

info="$contents/Info.plist"
rights="$dir/rights.plist"
plutil -create xml1 "$info"
plutil -insert CFBundleIdentifier -string "$BUNDLE_ID" "$info"
plutil -insert CFBundleExecutable -string IssueApproval "$info"
plutil -insert CFBundlePackageType -string APPL "$info"
plutil -insert CFBundleVersion -string 1 "$info"
plutil -insert GitHubClientID -string "$CLIENT_ID" "$info"
plutil -create xml1 "$rights"
plutil -insert 'com\.apple\.application-identifier' -string "$identifier" "$rights"
plutil -insert 'com\.apple\.developer\.team-identifier' -string "$team" "$rights"
plutil -insert keychain-access-groups -array "$rights"
plutil -insert keychain-access-groups.0 -string "$identifier" "$rights"
/usr/bin/xcrun swiftc -parse-as-library "$(dirname "$0")/IssueApproval.swift" \
  -o "$contents/MacOS/IssueApproval"
/usr/bin/codesign --force --options runtime --sign "$SIGN_ID" --entitlements "$rights" "$app"
/usr/bin/codesign --verify --strict "$app"
echo "$app"
