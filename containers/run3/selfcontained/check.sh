#!/bin/bash
# check.sh (stage S6 and the closure test): is the built image closed over what a run needs?
#
#   check.sh [-x PREFIX]... [-X FILE] [-N FILE] [-l LOG]... [-o MISSING.txt] STRACE...
#
#   STRACE   strace output(s) of a run INSIDE the built image, as containers/run3/selfcontained/trace.sh writes them
#            (strace -f -y -e trace=%file,connect,...; the older form without -y is read too), on a host that mounts /cvmfs
#   -x P     a file or directory left out of the image on purpose (repeatable), e.g. /cvmfs/projects.cern.ch/lcg/releases/cuda.
#            A whole path component: .../external/cuda does not cover .../external/cuda-compatible-runtime.
#   -X FILE  the same, one per line; `#` lines are comments (mklist.py writes OUTDIR/excludes.txt)
#   -N FILE  paths that did not exist on CVMFS when the reference runs were traced (mklist.py writes OUTDIR/enoent.txt.gz;
#            plain or .gz): an ENOENT on one of them in the image is the expected answer, so it is neither looked up nor reported
#   -l LOG   a job log to scan for PathResolver failures and download attempts (repeatable; shell globs fine)
#   -o FILE  write list 1 there (absolute paths: the input for one more software layer, then rerun the failing step)
#
# Prints three lists and exits 1 if any is non-empty (0 if all are empty, 2 on a usage error):
#   1. every path under /cvmfs that got ENOENT in the image but exists on THIS host's /cvmfs (files the image lacks).
#      One stat per distinct path that -N does not already answer; no directory is listed or walked. Paths under -x/-X are
#      not reported. A path whose repository is not a CVMFS mount on this host (no /cvmfs at all, or the image's own plain
#      /cvmfs directory, or a repository that does not exist) is printed as NOT CHECKED and counts as a failure: the
#      question is open, not answered.
#   2. log lines saying that PathResolver failed or that something was downloaded (a missing calibration file is not always
#      fatal in Athena: this check, not the exit code, guards against silently different physics).
#      Patterns: RE_PATHRESOLVER and RE_DOWNLOAD in the environment (extended regex, case-insensitive) replace the defaults.
#   3. every connect() to a non-loopback IPv4/IPv6 address (attempts count, whatever the result). Unix sockets are ignored.
# Calls that strace split into "<unfinished ...>" / "<... resumed>" are joined per pid first; "[pid N]" prefixes are read.
# A relative path is resolved when strace printed its directory (-y: `openat(7</cvmfs/dir>, "name"` or `AT_FDCWD</cwd>`);
# otherwise it is not checked (count printed).
# What this cannot see: a directory that the job only LISTS exists in the image with fewer entries and no call fails.
# CHECK_ROOT (tests only) is put in front of each path for the existence test.
set -uo pipefail
EXC=(); LOGS=(); OUT=""; NEG=""
usage() { sed -n '2,/^set -uo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; exit 2; }
while getopts "x:X:N:l:o:h" o; do
  case "$o" in
    x) EXC+=("${OPTARG%/}");;
    X) [ -r "$OPTARG" ] || { echo "check.sh: cannot read $OPTARG" >&2; exit 2; }
       while IFS= read -r l; do case "$l" in ''|'#'*) ;; *) EXC+=("${l%/}");; esac; done < "$OPTARG";;
    N) [ -r "$OPTARG" ] || { echo "check.sh: cannot read $OPTARG" >&2; exit 2; }; NEG="$OPTARG";;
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
ROOT="${CHECK_ROOT:-}"
T="$(mktemp -d "${TMPDIR:-/tmp}/ocx-check.XXXXXX")"; trap 'rm -rf "$T"' EXIT
cat_any() { case "$1" in *.gz) gzip -dc -- "$1";; *.zst) zstd -dc -- "$1";; *) cat -- "$1";; esac; }

# ---- joined calls: one line per finished call, "pid name(args) = result" ---------------------------------------------
for f in "$@"; do cat_any "$f"; done | awk '
{
  line = $0; pid = "0"
  if (match(line, /^\[pid +[0-9]+\] +/)) { pid = substr(line, 6, RLENGTH - 5); gsub(/[^0-9]/, "", pid); line = substr(line, RLENGTH + 1) }
  else if (match(line, /^[0-9]+ +/)) { pid = substr(line, 1, RLENGTH); gsub(/ /, "", pid); line = substr(line, RLENGTH + 1) }
  if (line ~ /<unfinished \.\.\.>$/) { sub(/ ?<unfinished \.\.\.>$/, "", line); pend[pid] = line; next }
  if (line ~ /^<\.\.\. [a-z0-9_]+ resumed>/) {
    if (!(pid in pend)) next
    name = line; sub(/^<\.\.\. /, "", name); sub(/ resumed>.*/, "", name)
    if (index(pend[pid], name "(") != 1) { delete pend[pid]; next }
    sub(/^<\.\.\. [a-z0-9_]+ resumed> ?/, "", line); line = pend[pid] line; delete pend[pid]
  }
  if (line ~ /^[a-z0-9_]+\(/) print line
}' > "$T/calls.txt"

# ---- 1. ENOENT in the image, exists on the host --------------------------------------------------------------------
# the path of every file call that returned ENOENT, as the job named it; relative ones resolved from strace -y annotations
# strace writes a name as a C string: \" and \\, \t \r \v \f, and every byte outside printable ASCII as an octal number of one
# to three digits (\303\251 for the two bytes of an e with acute accent). unesc gives the bytes back (LC_ALL=C: %c of a
# number is then one byte in gawk too). A newline stays as strace wrote it: the lists here are one path per line.
LC_ALL=C awk -v relfile="$T/relative_unchecked.txt" '
function unesc(s,    out, i, c, n, k) {
  if (index(s, "\\") == 0) return s
  out = ""
  while ((i = index(s, "\\")) > 0) {
    out = out substr(s, 1, i - 1); c = substr(s, i + 1, 1)
    if (c ~ /^[0-7]$/) {
      n = 0; for (k = 1; k <= 3 && substr(s, i + k, 1) ~ /^[0-7]$/; k++) n = n * 8 + substr(s, i + k, 1)
      out = out (n == 10 || n == 0 ? substr(s, i, k) : sprintf("%c", n)); s = substr(s, i + k)
    } else {
      if (c == "t") c = "\t"; else if (c == "r") c = "\r"; else if (c == "v") c = "\v"; else if (c == "f") c = "\f"; else if (c == "n") c = "\\n"
      out = out c; s = substr(s, i + 2)
    }
  }
  return out s
}
BEGIN { n = split("open openat openat2 creat stat lstat stat64 lstat64 newfstatat fstatat64 statx access faccessat faccessat2 readlink readlinkat execve execveat statfs statfs64 getxattr lgetxattr listxattr llistxattr chdir", a, " "); for (i = 1; i <= n; i++) ok[a[i]] = 1; nrel = 0 }
/= -1 ENOENT/ {
  if (!match($0, /^[a-z0-9_]+\(/)) next
  name = substr($0, 1, RLENGTH - 1)
  if (!(name in ok)) next
  if (!match($0, /"([^"\\]|\\.)*"/)) next
  pre = substr($0, length(name) + 2, RSTART - length(name) - 2)
  p = unesc(substr($0, RSTART + 1, RLENGTH - 2))
  if (p !~ /^\//) {
    if (match(pre, /^(AT_FDCWD|[0-9]+)<\/.*>, *$/)) { b = pre; sub(/^(AT_FDCWD|[0-9]+)</, "", b); sub(/>, *$/, "", b); p = (b == "/" ? "" : b) "/" p }
    else { nrel++; next }
  }
  if (p ~ /^\/cvmfs\//) print p
}
END { print nrel > relfile }' "$T/calls.txt" | LC_ALL=C sort -u > "$T/enoent_raw.txt"
NREL=$(cat "$T/relative_unchecked.txt" 2>/dev/null || echo 0)
NRAW=$(wc -l < "$T/enoent_raw.txt")
nknown=0
if [ -n "$NEG" ]; then
  cat_any "$NEG" | LC_ALL=C sort -u > "$T/neg.txt"
  LC_ALL=C comm -23 "$T/enoent_raw.txt" "$T/neg.txt" > "$T/enoent_new.txt"
  nknown=$(( NRAW - $(wc -l < "$T/enoent_new.txt") ))
else cp "$T/enoent_raw.txt" "$T/enoent_new.txt"; fi
xargs -r -d '\n' realpath -ms -- < "$T/enoent_new.txt" 2>/dev/null | LC_ALL=C sort -u > "$T/enoent.txt"

# The reference must be the real CVMFS: a repository counts only if it is a cvmfs mount here (in the image itself /cvmfs/<repo>
# is a plain directory, and asking the image about its own files would always say "clean").
declare -A REPO_OK
repo_ok() {   # <repository name>
  [ -n "$ROOT" ] && return 0
  if [ -z "${REPO_OK[$1]+x}" ]; then
    ls -d "/cvmfs/$1" >/dev/null 2>&1                               # autofs: mount it if it exists
    if grep -q "^cvmfs2 /cvmfs/$1 " /proc/mounts 2>/dev/null; then REPO_OK[$1]=1; else REPO_OK[$1]=0; fi
  fi
  [ "${REPO_OK[$1]}" = 1 ]
}
: > "$T/missing.txt"; : > "$T/unchecked.txt"; nexcl=0
while IFS= read -r p; do
  skip=0
  for x in "${EXC[@]+"${EXC[@]}"}"; do case "$p" in "$x"|"$x"/*) skip=1; break;; esac; done
  [ "$skip" = 1 ] && { nexcl=$((nexcl + 1)); continue; }
  r="${p#/cvmfs/}"; r="${r%%/*}"
  if ! repo_ok "$r"; then echo "$p" >> "$T/unchecked.txt"; continue; fi
  { [ -e "$ROOT$p" ] || [ -L "$ROOT$p" ]; } && echo "$p" >> "$T/missing.txt"
done < "$T/enoent.txt"

# ---- 2. logs ------------------------------------------------------------------------------------------------------
: > "$T/logs.txt"
for l in "${LOGS[@]+"${LOGS[@]}"}"; do
  [ -r "$l" ] || { echo "check.sh: cannot read log $l" >&2; exit 2; }
  grep -n -i -E "$RE_PATHRESOLVER|$RE_DOWNLOAD" -- "$l" | sed "s|^|$l:|" >> "$T/logs.txt" || true
done

# ---- 3. connect() to non-loopback ---------------------------------------------------------------------------------
awk '
/^connect\(/ {
  a = ""; port = ""
  if (match($0, /inet_addr\("[0-9.]+"\)/)) { a = substr($0, RSTART, RLENGTH); sub(/^inet_addr\("/, "", a); sub(/"\)$/, "", a) }
  else if (match($0, /inet_pton\(AF_INET6, "[0-9a-fA-F:.]+"/)) { a = substr($0, RSTART, RLENGTH); sub(/^inet_pton\(AF_INET6, "/, "", a); sub(/"$/, "", a) }
  if (a == "") next
  if (match($0, /htons\([0-9]+\)/)) { port = substr($0, RSTART, RLENGTH); gsub(/[^0-9]/, "", port) }
  if (a ~ /^127\./ || a == "0.0.0.0" || a == "::1" || a == "::" || a ~ /^::ffff:127\./) next
  res = "(no result)"
  if (match($0, /\) += -?[0-9]+( [A-Z0-9_]+)?/)) { res = substr($0, RSTART, RLENGTH); sub(/^\) += /, "", res) }
  print a " port " port " -> " res
}' "$T/calls.txt" | sort | uniq -c | sort -rn > "$T/connect.txt"

n1=$(wc -l < "$T/missing.txt"); n2=$(wc -l < "$T/logs.txt"); n3=$(wc -l < "$T/connect.txt"); n4=$(wc -l < "$T/unchecked.txt")
echo "== 1. ENOENT in the image, present on the host's /cvmfs: $n1  (ENOENT paths under /cvmfs: $NRAW, expected from the reference traces (-N): $nknown, looked up: $(( $(wc -l < "$T/enoent.txt") - nexcl - n4 )), left out by prefix: $nexcl, relative without a directory, not checked: $NREL)"
cat "$T/missing.txt"
if [ "$n4" -gt 0 ]; then
  echo "== 1b. NOT CHECKED, repository not a CVMFS mount on this host: $n4 paths that -N does not answer (run check.sh where /cvmfs is mounted, or name the repository with -x if the image leaves it out)"
  head -50 "$T/unchecked.txt"; [ "$n4" -gt 50 ] && echo "... $((n4 - 50)) more"
fi
echo "== 2. PathResolver failures / download attempts in ${#LOGS[@]} log file(s): $n2"
cat "$T/logs.txt"
echo "== 3. connect() to a non-loopback address: $n3   (count address:port result)"
cat "$T/connect.txt"
[ -z "$OUT" ] || cp "$T/missing.txt" "$OUT"
if [ $((n1 + n2 + n3 + n4)) -eq 0 ]; then echo "check.sh: CLEAN"; exit 0; fi
echo "check.sh: NOT CLEAN ($n1 missing, $n2 log lines, $n3 connect targets$([ "$n4" -gt 0 ] && echo ", $n4 not checked"))"; exit 1
