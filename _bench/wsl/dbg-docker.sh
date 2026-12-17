#!/bin/bash
echo "--- init script sources default/docker? ---"
grep -n "default/docker" /etc/init.d/docker || echo "(no reference)"
echo "--- dockerd process ---"
pgrep -a dockerd || echo "(not running)"
echo "--- dockerd env ---"
for p in $(pgrep -x dockerd); do
  tr '\0' '\n' < /proc/$p/environ | grep -i proxy || echo "(no proxy env for pid $p)"
done
echo "--- /etc/default/docker ---"
cat /etc/default/docker 2>/dev/null
