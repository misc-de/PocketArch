#!/bin/bash
# Runs the host-side tests under tests/ (and the C tests of the packages that have a check()).
# Builds no package and touches neither the phone nor the running system.
#
# Usage: tools/run-tests.sh [--quick] [--coverage] [--jobs N] [PYTEST ARGS...]
#   --quick      leave out tests marked slow
#   --jobs N     N pytest processes side by side, each on a group of test files of about the same
#                running time (tools/test-shards.py; times of the last run in
#                build/test-durations.json); default: half the CPUs, --jobs 1 runs one process
#   --coverage   line coverage of the Python scripts and tools (needs python-coverage) and of
#                the C programs the tests compile (gcov, built with -O0 then), reports in
#                build/coverage/ (report.txt Python, c-report.txt C)
#
# With groups (--jobs above 1) a test that failed is run once more on its own; one that passes
# then is named WOBBLY, and the run counts as green. A group that did not get to its end (it
# crashed, was killed, or a file could not be collected) keeps the run red whatever passes then:
# nobody knows what its other tests would have said. A full run (no paths, no pytest arguments,
# no --quick) feeds the test gate of tools/publish.sh: green, it records the fingerprints of the
# package directories that did not change while it ran (tools/test-gate.py,
# build/test-pass.json); red, no package counts as tested until the next green full run.
set -euo pipefail
cd "$(dirname "$0")/.."

args=()
paths=()
coverage=0
jobs=$(($(nproc) / 2))
next_is_jobs=0
for a in "$@"; do
	if ((next_is_jobs)); then
		jobs=$a
		next_is_jobs=0
		continue
	fi
	case $a in
	--quick) args+=(-m "not slow") ;;
	--coverage) coverage=1 ;;
	--jobs) next_is_jobs=1 ;;
	--jobs=*) jobs=${a#--jobs=} ;;
	-*) args+=("$a") ;;
	*) if [[ -e ${a%%::*} ]]; then paths+=("$a"); else args+=("$a"); fi ;;
	esac
done
((jobs >= 1)) || jobs=1
# Groups are made of whole files: single tests (file.py::test) run in one process
[[ ${paths[*]} != *::* ]] || jobs=1
full=$((${#args[@]} == 0 && ${#paths[@]} == 0))
wobbly=()

# One pytest, or one per group of test files side by side. Each group gets a short base
# directory of its own (Unix socket paths in it must stay below 108 bytes) and a JUnit report,
# from which the files' times are kept for the next split.
work=
keep_logs=0
snap=

# However the run ends (also on Ctrl-C, which the groups in the background do not get), what
# still runs from the work directory ends with it: groups, and the agents and buses their tests
# started. A red run keeps the logs of its groups to read, not the temporary directories of its
# tests, which take gigabytes in /tmp.
finish() {
	[[ -z $snap ]] || command rm -f "$snap"
	[[ -n $work && -d $work ]] || return 0
	pkill -TERM -f -- "${work//./\\.}/" 2>/dev/null || true
	wait 2>/dev/null || true
	local i
	for i in 1 2 3; do
		if ((keep_logs)); then
			: >"$work/.kept"  # a later run leaves them for a day (sweep_dead_runs)
			find "$work" -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} + 2>/dev/null && break
		else
			command rm -rf "$work" 2>/dev/null && break
		fi
		sleep 1  # an agent that got TERM may still be removing its sockets
	done
	return 0
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

run_pytest() {
	local -a runner=(python3 -m pytest)
	((coverage)) && runner=(python3 -m coverage run --rcfile=tools/coverage.ini -m pytest)
	if ((jobs == 1)); then
		"${runner[@]}" "${args[@]}" "${paths[@]}"
		return
	fi
	local groups=() pids=() status=0 i rc list died=()
	work=$(mktemp -d /tmp/plinius-tests.XXXXXX)
	# Who owns the directory: a run killed outright (SIGKILL, a stopped background task) never
	# gets to finish(), and the next run clears what it left once this process is gone
	# (sweep_dead_runs in tests/conftest.py)
	echo $$ >"$work/.owner"
	if ! list=$(python3 tools/test-shards.py "$jobs" "${paths[@]}") || [[ -z $list ]]; then
		echo "Error: no groups of test files (tools/test-shards.py), nothing was tested" >&2
		return 1
	fi
	mapfile -t groups <<<"$list"
	for i in "${!groups[@]}"; do
		read -ra files <<<"${groups[$i]}"
		"${runner[@]}" "${args[@]}" -q --basetemp="$work/$i" --junitxml="$work/$i.xml" \
			"${files[@]}" >"$work/$i.log" 2>&1 &
		pids+=($!)
	done
	for i in "${!pids[@]}"; do
		rc=0
		wait "${pids[$i]}" || rc=$?
		((rc == 0)) || status=1
		# At its end pytest writes the report, names each failure and exits with 0 or 1. Anything
		# else is a group whose tests did not all run (5: none of them was asked for, as with -k)
		if [[ ! -s $work/$i.xml ]] || ((rc > 1 && (full || rc != 5))) ||
			{ ((rc == 1)) && ! grep -qE '^(FAILED|ERROR) ' "$work/$i.log"; }; then
			died+=("group $i did not run to its end (exit status $rc)")
		fi
	done
	# A test that fails only among the others (timing, load) gets one more chance on its own
	local failed=()
	if ((status)); then
		for i in "${!groups[@]}"; do
			sed -nE '/^(FAILED|ERROR) /{s/^(FAILED|ERROR) //;s/ - .*$//;p}' "$work/$i.log"
		done | sort -u > "$work/failed"
		mapfile -t failed < "$work/failed"
	fi
	if ((${#failed[@]})); then
		if "${runner[@]}" "${args[@]}" -q -p no:cacheprovider --basetemp="$work/again" \
			"${failed[@]}" >"$work/again.log" 2>&1; then
			wobbly=("${failed[@]}")
			status=0
		fi
	fi
	((${#died[@]} == 0)) || status=1
	# The failures and the summary line of every group, the full output in the logs
	for i in "${!groups[@]}"; do
		grep -E '^(FAILED|ERROR|XPASS) ' "$work/$i.log" || true
	done
	for i in "${!groups[@]}"; do
		printf 'group %s: %s\n' "$i" "$(tail -n 1 "$work/$i.log")"
	done
	if ((${#failed[@]})); then
		printf 'again alone: %s\n' "$(tail -n 1 "$work/again.log")"
		((${#wobbly[@]} == 0)) || printf 'WOBBLY (failed among the others, passed alone): %s\n' "${wobbly[@]}"
	fi
	((${#died[@]} == 0)) || printf 'DIED: %s\n' "${died[@]}"
	python3 tools/test-shards.py --record "$work"/*.xml || true
	if ((status)); then
		echo "Logs of the groups: $work/*.log"
		keep_logs=1
	fi
	return $status
}

# The test gate: fingerprints before a full run, the verdict after it
if ((full)); then
	snap=$(mktemp -t plinius-gate.XXXXXX)
	python3 tools/test-gate.py snapshot "$snap"
fi
gate() {  # $1: exit status of the run
	[[ -n $snap ]] || return 0
	if (($1 == 0)); then
		python3 tools/test-gate.py pass "$snap" "${wobbly[@]}"
	else
		python3 tools/test-gate.py fail
	fi
}

export PYTHONDONTWRITEBYTECODE=1
if ((coverage)); then
	mkdir -p build/coverage
	# Absolute: the programs started by the tests run in their own directories
	export COVERAGE_FILE=$PWD/build/coverage/.coverage
	# C: a fresh directory for the list of builds; their counters sit next to them in pytest's
	# tmp_path until the report below is written
	export PLINIUS_TEST_GCOV=build/coverage/gcov
	command rm -rf "$PLINIUS_TEST_GCOV"
	mkdir -p "$PLINIUS_TEST_GCOV"
	PLINIUS_TEST_GCOV=$(realpath "$PLINIUS_TEST_GCOV")
	command rm -f build/coverage/.coverage build/coverage/.coverage.*
	run_pytest || status=$?
	python3 -m coverage combine --rcfile=tools/coverage.ini -q || true
	python3 -m coverage report --rcfile=tools/coverage.ini --skip-empty --sort=cover \
		>build/coverage/report.txt || true
	python3 -m coverage html --rcfile=tools/coverage.ini -q -d build/coverage/html --skip-empty || true
	tail -n 1 build/coverage/report.txt || true
	python3 tools/c-coverage.py "$PLINIUS_TEST_GCOV" build/coverage/c-report.txt \
		--json build/coverage/c-coverage.json || true
	echo "Coverage report: build/coverage/report.txt, build/coverage/html/index.html, build/coverage/c-report.txt"
	gate "${status:-0}"
	exit "${status:-0}"
fi
status=0
run_pytest || status=$?
gate "$status"
exit "$status"
