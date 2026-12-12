#!/usr/bin/env bash
# Blocks the containers of the compose stack from reaching anything outside Docker's own address
# ranges, and counts every attempt. The CI job that proves "nothing phones home" runs the stack
# between `install` and `report`. Run as root (iptables); the commands are:
#
#   install  add the drop rules to the DOCKER-USER chain (the first stop for forwarded traffic)
#   probe    a throwaway container must fail to reach the internet, and the drop must be counted
#   report   fail when any attempt was dropped since the probe reset the counter
#   remove   take the rules out again (always run, even after a failure)
#
# Limits: the guard sees traffic the containers forward through the host. A dropped attempt is
# logged to the kernel log with its destination, so report names what the stack tried to reach
# (a lookup sent to an outside resolver shows up as port 53).
set -euo pipefail

CHAIN=SYNAPSE_EGRESS
# Docker hands out its default and compose networks from these ranges. Traffic to them stays local.
LOCAL_RANGES=(172.16.0.0/12 192.168.0.0/16)
PROBE_IMAGE=alpine:3.22
PROBE_TARGET=http://1.1.1.1/

drops() {
  iptables -L "$CHAIN" -n -v -x | awk '$3 == "DROP" { n = $1 } END { print n + 0 }'
}

install() {
  iptables -N "$CHAIN" 2>/dev/null || iptables -F "$CHAIN"
  iptables -A "$CHAIN" -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
  for range in "${LOCAL_RANGES[@]}"; do
    iptables -A "$CHAIN" -d "$range" -j ACCEPT
  done
  # Log each dropped attempt (kernel log, read by report) with its destination, port and protocol.
  # The LOG rule does not stop the packet, so the drop below still counts; if the LOG target is
  # missing on the runner, the logging is skipped and the count is unaffected.
  iptables -A "$CHAIN" -m limit --limit 60/minute --limit-burst 100 \
    -j LOG --log-prefix "synapse-egress: " 2>/dev/null || true
  iptables -A "$CHAIN" -j DROP
  iptables -C DOCKER-USER -j "$CHAIN" 2>/dev/null || iptables -I DOCKER-USER -j "$CHAIN"
  echo "outbound guard installed"
}

probe() {
  local before after
  before=$(drops)
  if docker run --rm --pull never "$PROBE_IMAGE" wget -q -T 5 -O /dev/null "$PROBE_TARGET" \
    >/dev/null 2>&1; then
    echo "outbound guard: a container reached $PROBE_TARGET, so the guard is not active" >&2
    exit 1
  fi
  after=$(drops)
  if [ "$after" -le "$before" ]; then
    echo "outbound guard: the probe failed but was not counted as a drop" >&2
    exit 1
  fi
  iptables -Z "$CHAIN"
  echo "outbound guard: probe blocked and counted; counters reset"
}

report() {
  local blocked
  blocked=$(drops)
  if [ "$blocked" -ne 0 ]; then
    echo "outbound guard: $blocked outbound attempt(s) were blocked during the run" >&2
    echo "outbound guard: the logged attempts (destination, port, protocol; the probe's come first):" >&2
    { dmesg 2>/dev/null || journalctl -k --no-pager 2>/dev/null; } \
      | grep "synapse-egress: " | tail -n 60 | cut -c1-300 >&2 || true
    exit 1
  fi
  echo "outbound guard: no outbound attempts during the run"
}

remove() {
  iptables -D DOCKER-USER -j "$CHAIN" 2>/dev/null || true
  iptables -F "$CHAIN" 2>/dev/null || true
  iptables -X "$CHAIN" 2>/dev/null || true
  echo "outbound guard removed"
}

if [ "$(id -u)" -ne 0 ]; then
  echo "run as root: sudo bash infra/compose/ci/egress-guard.sh $*" >&2
  exit 2
fi

case "${1:-}" in
  install | probe | report | remove) "$1" ;;
  *)
    echo "usage: egress-guard.sh install|probe|report|remove" >&2
    exit 2
    ;;
esac
