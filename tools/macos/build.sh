#!/bin/sh
# Build the macOS audio helper next to this script. Needs Xcode or the Command
# Line Tools (xcode-select --install); nothing is downloaded.
#
# Info.plist is embedded in the binary: it carries the text macOS shows when it
# asks for permission to record system audio.
set -e
cd "$(dirname "$0")"
swiftc -O susurro-mac-audio.swift -o susurro-mac-audio \
  -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker Info.plist
echo "built $(pwd)/susurro-mac-audio"
