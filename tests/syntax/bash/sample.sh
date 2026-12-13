#!/usr/bin/env bash
# Deploy helper: exercises every state of the bash definition.
set -euo pipefail

VERSION="1.2.3"; export PREFIX=/usr/local
count+=1
declare -a ITEMS=(alpha beta "gamma delta")
readonly LOG_FILE=${LOG_FILE:-/var/log/deploy.log}

function usage {
  echo "usage: $0 [-h|--help] [-v <version>] target..." >&2
  exit 2
}

log() {
  local level=$1; shift
  printf '%s [%s] %s\n' "$(date +%F\ %T)" "$level" "$*" | tee -a "$LOG_FILE"
}

cleanup () { rm -rf -- "${TMPDIR:-/tmp}/build.$$"; }
trap cleanup EXIT

while getopts ":hv:" opt; do
  case "$opt" in
    h) usage ;;
    v) VERSION=$OPTARG ;;
    \?|*) echo 'bad option' ; exit 1 ;;
  esac
done
shift $((OPTIND - 1))

if [[ -z "${1:-}" || $# -gt 3 ]]; then
  usage
elif [ -f ./config.sh ] && . ./config.sh; then
  log INFO "config loaded from ./config.sh (#args: $#)"
else
  log WARN "using defaults, \$HOME is $HOME and \`pwd\` is `pwd`"
fi

echo "length: ${#ITEMS[@]} first: ${ITEMS[0]} upper: ${VERSION^^} trim: ${VERSION%.*} sub: ${VERSION//./-}"
echo "nested: ${PREFIX:-${HOME}/local} $(basename "$(dirname "$PWD")")"
echo 'single $quoted \n text' $'ansi\tquoted\x41é\'s' "mixed 'inside' \"escaped\" done"
echo a#b http://example.com/x#frag
total=$(( (3 + 4) * 2 - ${count} % 5 ))
(( total >>= 1, i++ ))
for ((i = 0; i < 10; i++)); do
  echo $((i << 2)) 0xFF 42 3.14.15 7z
done

for f in /etc/*.conf ./local/*.sh ~/bin/tool ../up.d/x; do
  [ -r "$f" ] && source "$f" || continue
  grep -E --color=auto -n 'pattern' "$f" 2>/dev/null | sort -u > /tmp/out.txt
  diff <(sort a.txt) <(sort b.txt) &>/dev/null &
done

until false; do sleep 1; done
select choice in one two; do break; done

cat <<EOF > /tmp/report.txt
Version: $VERSION on $(hostname)
Home: ${HOME} total=$((total + 1)) \$escaped \\ backslash `date`
Plain EOF-like line
EOF

cat <<-'RAW' | sed 's/^/  /'
	literal $VERSION and $(not run)
	RAW
cat <<"QUOTED"
also literal $x
QUOTED
cat <<\SLASHED
slashed $x
SLASHED
grep -c . <<< "$VERSION"
. ./last.sh
: ${DEBUG:=0}
exit 0
