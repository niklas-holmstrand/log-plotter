#!/usr/bin/env bash

if [[ $# -ne 1 ]]; then
    printf 'Usage: %s FILE\n' "$0" >&2
    exit 2
fi

if [[ ! -f $1 || ! -r $1 ]]; then
    printf 'Error: cannot read file: %s\n' "$1" >&2
    exit 1
fi

first_line=1
while IFS= read -r line || [[ -n $line ]]; do
    if (( ! first_line )); then
        sleep 1
    fi
    printf '%s\n' "$line"
    first_line=0
done < "$1"
