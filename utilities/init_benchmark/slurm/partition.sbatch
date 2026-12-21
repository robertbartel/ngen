#!/usr/bin/env bash
#
# Write the partition config that the timed runs use: the hydrofabric split over RANKS ranks.
# Submitted by submit.sh, which sets SETTINGS.

set -euo pipefail
source "$SETTINGS"
setup_environment

PARTITIONS="$WORK/hydrofabric/partitions_$RANKS.json"

set -x
"$MPI_BUILD/partitionGenerator" "$HYDROFABRIC" "$HYDROFABRIC" "$PARTITIONS" "$RANKS" "" ""
ls -l "$PARTITIONS"
