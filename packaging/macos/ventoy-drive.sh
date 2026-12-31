#!/usr/bin/env bash
# Attach an empty disk with the two partitions Ventoy makes, for a test.
#
#   packaging/macos/ventoy-drive.sh <image file>
#
# Prints where its data partition is mounted. Ejecting it is enough to be rid of
# it; the file stays.
set -euo pipefail

IMAGE="${1:?usage: ventoy-drive.sh <image file>}"
hdiutil create -size 2g -type SPARSE -layout NONE -ov "$IMAGE" >&2
IMAGE="${IMAGE%.sparseimage}.sparseimage"
DISK="$(hdiutil attach -nomount "$IMAGE" | awk 'NR == 1 {print $1}')"
diskutil partitionDisk "$DISK" 2 MBR ExFAT Ventoy R "MS-DOS FAT16" VTOYEFI 32M >&2
diskutil list "$DISK" >&2
echo /Volumes/Ventoy
