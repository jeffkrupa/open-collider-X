#!/bin/bash
# containers/run3/selfcontained/trace.sh <trace file> <command> [args...]
# Runs the command under strace and writes to <trace file> every system call that takes a file name (open, stat, exec, ...)
# and every connect(), of the whole process tree: which files a run needs (the input of mklist.py) and which addresses it
# contacts. Works unprivileged, and from the host around any command of the thin path (it follows into the apptainer
# images), so no script of the repository changes to be traced; no measurable slowdown at 1 event (.pi/design_step1.md).
# The exit status is the command's. TRACE_SYSCALLS selects other calls (e.g. execve, or connect alone).
#   trace.sh /tmp/t/trace.out env TMPDIR=/tmp/t REPO_TARBALL=... bash condor/job.sh ttbar_13p6TeV 150000 200 /tmp/t/out std 1
set -eo pipefail
OUT="${1:?trace file}"; shift; [ $# -ge 1 ] || { echo "usage: trace.sh <trace file> <command> [args...]" >&2; exit 2; }
exec strace -f --seccomp-bpf -e "trace=${TRACE_SYSCALLS:-%file,connect}" -o "${OUT}" "$@"
