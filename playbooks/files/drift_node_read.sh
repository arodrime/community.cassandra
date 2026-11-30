# shellcheck shell=sh
# drift's read of a node for WORTH A LOOK, after import_cluster's OS script: key=value lines (read only)
# the unit's restart policy (a unit not loaded: none to compare)
unit=$(systemctl show cassandra -p LoadState -p Restart 2>/dev/null)
case "$unit" in *LoadState=loaded*) echo "unit_restart=$(printf '%s\n' "$unit" | sed -n 's/^Restart=//p')" ;; esac
# Medusa where import_cluster looks for it (the PATH, /usr/local/bin, the usual places, a virtualenv under /opt; not
# its login shells nor import_medusa_path), and its config
m=$(PATH=$PATH:/usr/local/bin command -v medusa 2>/dev/null)
for c in /opt/cassandra-medusa/bin/medusa /opt/medusa/bin/medusa /usr/share/cassandra-medusa/bin/medusa /opt/*/bin/medusa; do
  [ -n "$m" ] || { [ -x "$c" ] && m=$c; }
done
echo "medusa_bin=$m"
[ -f /etc/medusa/medusa.ini ] && echo "medusa_ini=yes"
exit 0
