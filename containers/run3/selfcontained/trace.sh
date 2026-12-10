#!/bin/bash
# containers/run3/selfcontained/trace.sh <trace file> <command> [args...]
# Runs the command under strace and writes to <trace file> every system call that takes a file name (open, stat, exec, ...)
# and every connect(), of the whole process tree: which files a run needs (the input of mklist.py) and which addresses it
# contacts. Works unprivileged, and from the host around any command of the thin path (it follows into the apptainer
# images), so no script of the repository changes to be traced; no measurable slowdown at 1 event (.pi/design_step1.md).
# The exit status is the command's. TRACE_SYSCALLS selects other calls (e.g. execve, or connect alone).
#   trace.sh /tmp/t/trace.out env TMPDIR=/tmp/t REPO_TARBALL=... bash condor/job.sh ttbar_13p6TeV 150000 200 /tmp/t/out std 1
#
# What is recorded besides the file calls, and why (each was found missing on the first real trace, 2026-12-10):
#   -y                    strace prints the path behind every descriptor: `newfstatat(5</cvmfs/x/dir>, "name", ...)` and
#                         `openat(AT_FDCWD</the/cwd>, "relative", ...)`. `find`, `rm -r`, `tar` and python's os.walk name
#                         files relative to a descriptor (often a dup, which a file trace does not show): without -y those
#                         paths cannot be resolved, and the job itself runs `find` on /cvmfs trees (asetup, scram).
#   clone,clone3,fork,vfork   who started which process or thread: the working directory is inherited (relative paths of
#                         access, readlink, execve, chdir, which take no descriptor), and a connect() of a thread can be
#                         attributed to its program.
#   fchdir                a change of working directory by descriptor (chdir is a file call already).
#   -s 512                command lines in full (the default cuts every argument at 32 characters).
# <trace file>.meta gets the date, host, working directory, strace version and the command.
set -eo pipefail
OUT="${1:?trace file}"; shift; [ $# -ge 1 ] || { echo "usage: trace.sh <trace file> <command> [args...]" >&2; exit 2; }
{ echo "date: $(date '+%F %T %Z')"; echo "host: $(hostname)"; echo "cwd: $(pwd)"; echo "strace: $(strace -V | head -1)"
  echo "syscalls: ${TRACE_SYSCALLS:-%file,connect,clone,clone3,fork,vfork,fchdir}"; printf 'command:'; printf ' %q' "$@"; echo; } > "${OUT}.meta"
exec strace -f -y -s "${TRACE_STRSIZE:-512}" --seccomp-bpf -e "trace=${TRACE_SYSCALLS:-%file,connect,clone,clone3,fork,vfork,fchdir}" -o "${OUT}" "$@"
