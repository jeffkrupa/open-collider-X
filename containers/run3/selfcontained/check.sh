#!/bin/bash
# check.sh (stage S6 and the closure test): is the built image closed over what a run needs?
#
#   check.sh [-x PREFIX]... [-X FILE] [-l LOG]... [-o MISSING.txt] STRACE...
#
#   STRACE   strace output(s) of a run INSIDE the built image: strace -f --seccomp-bpf -e trace=%file,connect -o F ...
#            (containers/run3/selfcontained/trace.sh does it), run on a host that mounts /cvmfs
#   -x P     a path prefix left out of the image on purpose (repeatable), e.g. /cvmfs/projects.cern.ch/lcg/releases/cuda
#   -X FILE  the same, one prefix per line (mklist.py writes OUTDIR/excludes.txt)
#   -l LOG   a job log to scan for PathResolver failures and download attempts (repeatable; shell globs fine)
#   -o FILE  write list 1 there (absolute paths: the input for one more software layer, then rerun the failing step)
#
# Prints three lists and exits 1 if any is non-empty (0 if all are empty, 2 on a usage error):
#   1. every path under /cvmfs that got ENOENT in the image but exists on THIS host's /cvmfs (files the image lacks).
#      One stat per distinct path; no directory is listed or walked. Paths under -x/-X prefixes are not reported.
#   2. log lines saying that PathResolver failed or that something was downloaded (a missing calibration file is not always
#      fatal in Athena: this check, not the exit code, guards against silently different physics).
#      Patterns: RE_PATHRESOLVER and RE_DOWNLOAD in the environment (extended regex, case-insensitive) replace the defaults.
#   3. every connect() to a non-loopback IPv4/IPv6 address (attempts count, whatever the result). Unix sockets are ignored.
# Handles strace's "<unfinished ...>" / "<... resumed>" pairs and "[pid N]" prefixes. Relative paths are not resolved
# (cwd tracking is mklist.py's business); only absolute /cvmfs paths are checked.
set -uo pipefail
EXC=(); LOGS=(); OUT=""
usage() { sed -n '2,/^set -uo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; exit 2; }
while getopts "x:X:l:o:h" o; do
  case "$o" in
    x) EXC+=("$OPTARG");;
    X) [ -r "$OPTARG" ] || { echo "check.sh: cannot read $OPTARG" >&2; exit 2; }
       while IFS= read -r l; do case "$l" in ''|'#'*) ;; *) EXC+=("$l");; esac; done < "$OPTARG";;
    l) LOGS+=("$OPTARG");;
    o) OUT="$OPTARG";;
    *) usage;;
  esac
done
shift $((OPTIND - 1))
[ $# -ge 1 ] || usage
for f in "$@"; do [ -r "$f" ] || { echo "check.sh: cannot read $f" >&2; exit 2; }; done
RE_PATHRESOLVER="${RE_PATHRESOLVER:-PathResolver.*(fail|unable|cannot|could not|not found|no such)|unable to find.*(in|on) .*PATH|failed to (find|locate|resolve) }"
RE_DOWNLOAD="${RE_DOWNLOAD:-download|wget |curl |trying to (fetch|retrieve|get|open) .*(http|root):}"
T="$(mktemp -d "${TMPDIR:-/tmp}/ocx-check.XXXXXX")"; trap 'rm -rf "$T"' EXIT

# ---- 1. ENOENT in the image, exists on the host --------------------------------------------------------------------
# awk: path of every syscall that returned ENOENT (also across unfinished/resumed), then lexical normalisation
awk '
function unesc(s) { gsub(/\\"/, "\"", s); gsub(/\\\\/, "\\", s); return s }
BEGIN { n = split("open openat openat2 creat stat lstat stat64 lstat64 newfstatat fstatat64 statx access faccessat faccessat2 readlink readlinkat execve execveat statfs statfs64 getxattr lgetxattr listxattr llistxattr chdir", a, " "); for (i = 1; i <= n; i++) ok[a[i]] = 1 }
{
  line = $0
  pid = "0"
  if (match(line, /^\[pid +[0-9]+\] +/)) { pid = substr(line, 6, RLENGTH - 5); gsub(/[^0-9]/, "", pid); line = substr(line, RLENGTH + 1) }
  else if (match(line, /^[0-9]+ +/)) { pid = substr(line, 1, RLENGTH); gsub(/ /, "", pid); line = substr(line, RLENGTH + 1) }
  if (line ~ /^<\.\.\. [a-z0-9_]+ resumed>/) {
    name = line; sub(/^<\.\.\. /, "", name); sub(/ resumed>.*/, "", name)
    if ((pid SUBSEP name) in pend) { if (line ~ /= -1 ENOENT/) print pend[pid SUBSEP name]; delete pend[pid SUBSEP name] }
    next
  }
  if (!match(line, /^[a-z0-9_]+\(/)) next
  name = substr(line, 1, RLENGTH - 1)
  if (!(name in ok)) next
  if (!match(line, /"([^"\\]|\\.)*"/)) next
  p = unesc(substr(line, RSTART + 1, RLENGTH - 2))
  if (p !~ /^\/cvmfs\//) next
  if (line ~ /<unfinished \.\.\.>$/) { pend[pid SUBSEP name] = p; next }
  if (line ~ /= -1 ENOENT/) print p
}' "$@" | sort -u | xargs -r -d '\n' realpath -ms -- 2>/dev/null | sort -u > "$T/enoent.txt"

: > "$T/missing.txt"; nexcl=0
while IFS= read -r p; do
  skip=0
  for x in "${EXC[@]+"${EXC[@]}"}"; do case "$p" in "$x"*) skip=1; break;; esac; done
  [ "$skip" = 1 ] && { nexcl=$((nexcl + 1)); continue; }
  { [ -e "$p" ] || [ -L "$p" ]; } && echo "$p" >> "$T/missing.txt"
done < "$T/enoent.txt"

# ---- 2. logs ------------------------------------------------------------------------------------------------------
: > "$T/logs.txt"
for l in "${LOGS[@]+"${LOGS[@]}"}"; do
  [ -r "$l" ] || { echo "check.sh: cannot read log $l" >&2; exit 2; }
  grep -n -i -E "$RE_PATHRESOLVER|$RE_DOWNLOAD" -- "$l" | sed "s|^|$l:|" >> "$T/logs.txt" || true
done

# ---- 3. connect() to non-loopback ---------------------------------------------------------------------------------
awk '
/connect\(/ {
  a = ""; port = ""
  if (match($0, /inet_addr\("[0-9.]+"\)/)) { a = substr($0, RSTART, RLENGTH); sub(/^inet_addr\("/, "", a); sub(/"\)$/, "", a) }
  else if (match($0, /inet_pton\(AF_INET6, "[0-9a-fA-F:.]+"/)) { a = substr($0, RSTART, RLENGTH); sub(/^inet_pton\(AF_INET6, "/, "", a); sub(/"$/, "", a) }
  if (a == "") next
  if (match($0, /htons\([0-9]+\)/)) { port = substr($0, RSTART, RLENGTH); gsub(/[^0-9]/, "", port) }
  if (a ~ /^127\./ || a == "0.0.0.0" || a == "::1" || a == "::" || a ~ /^::ffff:127\./) next
  res = "(no result: unfinished)"
  if (match($0, /\) += -?[0-9]+( [A-Z0-9_]+)?/)) { res = substr($0, RSTART, RLENGTH); sub(/^\) += /, "", res) }
  print a " port " port " -> " res
}' "$@" | sort | uniq -c | sort -rn > "$T/connect.txt"

n1=$(wc -l < "$T/missing.txt"); n2=$(wc -l < "$T/logs.txt"); n3=$(wc -l < "$T/connect.txt")
echo "== 1. ENOENT in the image, present on the host's /cvmfs: $n1  (ENOENT paths under /cvmfs: $(wc -l < "$T/enoent.txt"), left out by prefix: $nexcl)"
cat "$T/missing.txt"
echo "== 2. PathResolver failures / download attempts in ${#LOGS[@]} log file(s): $n2"
cat "$T/logs.txt"
echo "== 3. connect() to a non-loopback address: $n3   (count address:port result)"
cat "$T/connect.txt"
[ -z "$OUT" ] || cp "$T/missing.txt" "$OUT"
if [ $((n1 + n2 + n3)) -eq 0 ]; then echo "check.sh: CLEAN"; exit 0; fi
echo "check.sh: NOT CLEAN ($n1 missing, $n2 log lines, $n3 connect targets)"; exit 1
