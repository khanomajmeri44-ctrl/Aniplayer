#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
android_root="$project_root/android"

local_jdk="$project_root/.local-artifacts/android-toolchain/jdk17/Contents/Home"
if [[ -z "${JAVA_HOME:-}" && -x "$local_jdk/bin/java" ]]; then
    export JAVA_HOME="$local_jdk"
fi

java_command=java
if [[ -n "${JAVA_HOME:-}" ]]; then
    java_command="$JAVA_HOME/bin/java"
fi
if ! java_output="$("$java_command" -version 2>&1)"; then
    echo "Android verification needs a working JDK 17. Install Android Studio (bundled JDK) or configure JAVA_HOME."
    exit 1
fi
# A launcher may report VM options before the version. Read only the
# version field and keep raw launcher output out of build logs.
java_major="$(sed -nE 's/^(java|openjdk) version "(1\.)?([0-9]+).*/\3/p' <<<"$java_output")"
if [[ ! "$java_major" =~ ^[0-9]+$ || "$java_major" -lt 17 ]]; then
    echo "Android verification needs JDK 17 or newer. Check JAVA_HOME."
    exit 1
fi

has_android_platform() {
    [[ -n "$1" && ( -f "$1/platforms/android-37.0/android.jar" || -f "$1/platforms/android-37/android.jar" ) ]]
}

sdk_root="${ANDROID_SDK_ROOT:-${ANDROID_HOME:-}}"
if [[ -z "$sdk_root" && -f "$android_root/local.properties" ]]; then
    sdk_root="$(sed -n 's#^sdk.dir=##p' "$android_root/local.properties" | head -n 1 | sed 's#\\\\#/#g')"
fi
if [[ -z "$sdk_root" ]]; then
    for sdk in "$project_root/.local-artifacts/android-toolchain/sdk" "$HOME/Library/Android/sdk" "$HOME/Android/Sdk"; do
        if has_android_platform "$sdk"; then
            sdk_root="$sdk"
            break
        fi
    done
fi
if ! has_android_platform "$sdk_root"; then
    echo "Android SDK Platform 37 is missing. Set sdk.dir in android/local.properties or ANDROID_HOME."
    exit 1
fi

export ANDROID_SDK_ROOT="$sdk_root"
cd "$android_root"
exec ./gradlew :shared:jvmTest :androidApp:testDebugUnitTest :androidApp:lintDebug :androidApp:assembleDebug
