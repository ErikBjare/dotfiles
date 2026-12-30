#!/bin/bash

# Format: "2025-05-05 14:30:45"
"${0%/*}/set.sh" label="$(date '+%Y-%m-%d %H:%M:%S')"
