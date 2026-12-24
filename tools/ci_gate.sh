#!/usr/bin/env bash
set -euo pipefail

policy=.ecosystem/scripts/ci_policy.py
case "$DOCS_ONLY:$WINDOWS_REQUIRED" in
    true:false)
        python3 "$policy" gate --required classify docs \
            --skipped linux-oldest linux-newest linux-coverage mac-native windows-native
        ;;
    false:false)
        python3 "$policy" gate \
            --required classify docs linux-oldest linux-newest linux-coverage mac-native \
            --skipped windows-native
        ;;
    false:true)
        python3 "$policy" gate \
            --required classify docs linux-oldest linux-newest linux-coverage mac-native windows-native
        ;;
    *)
        echo "Missing or invalid CI classification" >&2
        exit 1
        ;;
esac
