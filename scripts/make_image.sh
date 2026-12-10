#!/bin/bash
# Build the QNX 8.0 x86_64 QEMU image Leash runs on: a standard mkqnximage image whose kernel is started with
# `procnto -P 39`, i.e. unprivileged processes can't use priorities above 39 (the AI drops root, every safety thread
# runs above 39). mkqnximage has no option for extra procnto arguments, so we patch its generated build file and
# rebuild the boot image with mkifs.
#   source ~/qnx800/qnxsdp-env.sh; scripts/make_image.sh <empty folder> <ssh public key>
set -euo pipefail
DIR=${1:?folder for the image}; KEY=${2:?ssh public key, e.g. ~/.ssh/id_ed25519.pub}
mkdir -p "$DIR" && cd "$DIR"
mkqnximage --type=qemu --arch=x86_64 --ssh-ident="$KEY" --cpu=2 --ram=1G --noprompt
sed -i 's#\(procnto-smp-instr -mr -d 0777 -u 0777\)\( *\)$#\1 -P 39#' output/build/ifs.build
grep -q -- "-P 39" output/build/ifs.build || { echo "could not patch the procnto line"; exit 1; }
export MKFS_PATH="output:local/misc_files:$QNX_TARGET/x86_64:$QNX_TARGET/x86_64/boot/sys:$QNX_TARGET"
mkifs -o output output/build/ifs.build output/ifs.bin
echo "image ready in $DIR (procnto -P 39). Boot it with: scripts/run_vm.sh $DIR"
