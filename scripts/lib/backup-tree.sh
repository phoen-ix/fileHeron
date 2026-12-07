# shellcheck shell=bash
# The file trees of a nightly backup - written by scripts/backup.sh, checked by
# scripts/restore.sh and scripts/restore_drill_e2e.sh. Sourced, never run.
#
# A backup keeps data/files and data/quarantine as plain directory trees, copied
# with `rsync --link-dest` against the previous backup: a file unchanged since
# then is a hard link to the same bytes, so seven nights cost one copy of the
# store plus what changed (they were seven gzipped tarballs of all of it).
#
# <tree>.index lists every file of <backup>/<tree>/, one NUL-terminated record
#     <sha256> TAB <device>:<inode> TAB <path relative to the backup directory>
# NUL-terminated so a file name may hold any byte but NUL, and read by bash
# itself, never by `sha256sum -c`: GNU and uutils coreutils disagree on escaped
# names and on --zero. manifest.txt hashes the index, so the index vouches for
# the tree and the manifest for the index.

# tree_index BACKUP TREE [PREVIOUS-BACKUP]
# Writes BACKUP/TREE.index. A file rsync linked to the previous backup carries
# the device:inode recorded there, so its hash is taken from that index instead
# of reading the file again: a night costs what changed, not the size of the
# store. Fails when a file cannot be read.
tree_index() {
    local backup="$1" tree="$2" prev="${3:-}" rec key path hash list
    local -A known=()
    if [ -n "$prev" ] && [ -f "$prev/$tree.index" ]; then
        while IFS= read -r -d '' rec; do
            hash="${rec%%$'\t'*}"
            rec="${rec#*$'\t'}"
            known["${rec%%$'\t'*}"]="$hash"
        done < "$prev/$tree.index"
    fi
    list="$(mktemp)"
    # A file, not a pipe: find's own failure must fail this function, and the
    # loop below must run in this shell to return one.
    if ! (cd "$backup" && find "$tree" -type f -printf '%D:%i\t%p\0') > "$list"; then
        rm -f "$list"
        return 1
    fi
    while IFS= read -r -d '' rec; do
        key="${rec%%$'\t'*}"
        path="${rec#*$'\t'}"
        hash="${known[$key]:-}"
        if [ -z "$hash" ]; then
            hash="$(sha256sum < "$backup/$path")" || { rm -f "$list"; return 1; }
            hash="${hash%% *}"
        fi
        printf '%s\t%s\t%s\0' "$hash" "$key" "$path"
    done < "$list" > "$backup/$tree.index"
    rm -f "$list"
}

# tree_verify BACKUP TREE
# 0 when BACKUP/TREE holds exactly the files TREE.index lists, each with the
# bytes it lists. Reads every file: a restore and the weekly drill can afford
# that, the nightly backup cannot (tree_index above).
tree_verify() {
    local backup="$1" tree="$2" rec want path got listed=0 bad=0 present
    if [ ! -f "$backup/$tree.index" ] || [ ! -d "$backup/$tree" ]; then
        echo "  $tree: no $tree.index or no $tree/ in $backup" >&2
        return 1
    fi
    while IFS= read -r -d '' rec; do
        listed=$((listed + 1))
        want="${rec%%$'\t'*}"
        path="${rec#*$'\t'}"
        path="${path#*$'\t'}"
        got="$(sha256sum < "$backup/$path" 2>/dev/null)" || got=""
        if [ "${got%% *}" != "$want" ]; then
            bad=$((bad + 1))
            if [ "$bad" -le 5 ]; then printf '  %q: missing or changed\n' "$path" >&2; fi
        fi
    done < "$backup/$tree.index"
    # Counted name-free (one byte per file), so no file name can skew it.
    present="$(find "$backup/$tree" -type f -printf x | wc -c)"
    if [ "$present" -ne "$listed" ]; then
        echo "  $tree: $tree/ holds $present files, $tree.index lists $listed" >&2
        bad=$((bad + 1))
    fi
    [ "$bad" -eq 0 ]
}
