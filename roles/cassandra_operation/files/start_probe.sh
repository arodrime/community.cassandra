# shellcheck shell=sh
# What start_nodes reads on a node before it starts it (cassandra_start_diagnosis), one "<key> <value>" line each,
# read only. uptime and now (seconds). From system.log ($LOG_DIR: system.log's own dir; log_missing <path> when it
# is not there), read after its 2 newest rotated files as one stream (zipped, gzipped or not): log_last, the time of
# its last line; served_until, the time of the last line of the last run that served (from "Starting listening for
# CQL clients", or its own "state jump to NORMAL", to the first line of the next start; none read but a start:
# served_before_start, the time of the last line before the first start read, else down_since_before, the time of
# the first line read, a start); log_start, the time of the
# first line of its last start; the lines since that start that say why it went down (log). The kernel's OOM kills
# of a java process (kernel, its monotonic time first); each Cassandra JVM (jvm <pid> <seconds up>); the JVM crash
# files and heap dumps of $CRASH_DIRS (file <mtime> <path>); the free space of each of $DATA_DIRS (df <free kB>
# <size kB> <dir>) and those mounted read-only (ro <dir>). $CRASH_DIRS, $DATA_DIRS: one dir a line. A time is the
# log's "2026-11-24 10:00:00" or "2026-11-24T10:00:00", read in the node's time zone.
stamp='[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9][ T][0-9][0-9]:[0-9][0-9]:[0-9][0-9]'
first='Configuration location:|Loading settings from|JVM vendor/version'
epoch() { [ -n "$1" ] && date -d "$1" +%s 2>/dev/null; }
rotated() { find "$LOG_DIR" -maxdepth 1 -name 'system.log.*' -printf '%T@ %p\n' 2>/dev/null | sort -n | tail -n 2 | cut -d' ' -f2-; }
unpacked() { case $1 in *.zip) unzip -p "$1" 2>/dev/null || gzip -dc "$1" 2>/dev/null ;; *.gz) gzip -dc "$1" 2>/dev/null ;; *) cat "$1" ;; esac; }
stream() { rotated | while IFS= read -r f; do unpacked "$f"; done; cat "$LOG_DIR/system.log"; }
echo "uptime $(cut -d' ' -f1 /proc/uptime)"
echo "now $(date +%s)"
log="$LOG_DIR/system.log"
tmp=$(mktemp)
if [ -f "$log" ]; then
  # (any start line ends a run that served: a start failing before its JVM line, a yaml error, too)
  stream | awk -v s="$stamp" -v f="$first" '
    {t = ""} match($0, s) {t = substr($0, RSTART, RLENGTH); last = t; if (!w) w = t}
    $0 ~ f && !seen {seen = 1; before = pre}
    t != "" && !seen {pre = t}
    $0 ~ f {on = 0}
    /Starting listening for CQL clients/ || (/\[main\]/ && /state jump to NORMAL/) {on = 1}
    on && t != "" {served = t}
    /Configuration location:/ {c = NR; ct = t}  /Loading settings from/ {l = NR; lt = t}  /JVM vendor\/version/ {j = NR; jt = t}
    END {if (c) {n = c; st = ct} else if (l) {n = l; st = lt} else {n = j; st = jt}
         print "log_last " last; print "served_until " served; print "log_start " st; print "from " n
         if (served == "" && seen) print (before != "" ? "served_before_start " before : "down_since_before " w)}' \
    | while read -r k a b; do
        if [ "$k" = from ]; then echo "$a" > "$tmp"; elif [ -n "$a" ]; then echo "$k $(epoch "$a $b")"; fi
      done
  n=$(cat "$tmp")
  stream | tail -n +"${n:-1}" | grep -E 'java\.lang\.OutOfMemoryError|[^A-Za-z+]OutOfMemoryError:|Corrupt(SSTable|Block)Exception|FS(Read|Write)?Error|CommitLogReplayException|Exception encountered during startup|No space left on device|Read-only file system' | tail -n 5 | sed 's/^/log /'
  rm -f "$tmp"
else
  echo "log_missing $log"
  rm -f "$tmp"
fi
journalctl -k -q --no-pager -o short-monotonic 2>/dev/null | grep -E 'Killed process [0-9]+ \(java\)' | tail -n 3 | sed 's/^/kernel /'
for p in $(pgrep -f '[o]rg.apache.cassandra.service.CassandraDaemon'); do echo "jvm $p $(ps -o etimes= -p "$p" | tr -d ' ')"; done
printf '%s\n' "$CRASH_DIRS" | while IFS= read -r d; do
  [ -d "$d" ] && find "$d" -maxdepth 1 \( -name 'hs_err_pid*.log' -o -name '*.hprof' \) -printf 'file %T@ %p\n' 2>/dev/null
done
printf '%s\n' "$DATA_DIRS" | while IFS= read -r d; do
  [ -d "$d" ] || continue
  df -Pk "$d" | awk -v d="$d" 'NR == 2 {print "df " $4 " " $2 " " d}'
  findmnt -n -o OPTIONS --target "$d" 2>/dev/null | grep -qE '(^|,)ro(,|$)' && echo "ro $d"
done
true
