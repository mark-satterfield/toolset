#!/usr/bin/env bash
# shepherd-pr.sh — the shepherd-pr skill's loop.
#
# Works through the issues on ONE pull request until the PR qualifies for
# merging, it cannot fix what is left, or something other than the PR blocks
# it. Every iteration re-reads the PR from GitHub and decides from that alone:
#
#   MERGED or CLOSED            -> ends, exit 0
#   something to fix            -> start one headless pass session (/agent-teams-workforce:fix-pr)
#   qualifies for merging       -> ends, exit 0
#   checks running, or nothing  -> wait, poll again
#   the shepherd can act on
#   nothing new for MAX_STALLED -> ends, exit 2, naming what is still unfixed
#   passes in a row, or not
#   qualified past MAX_WAIT
#   passes blocked, or GitHub   -> wait and try again; past MAX_WAIT ends, exit 3,
#   unreadable                     naming what blocks it
#
# "Blocked" for a pass: something other than the pull request stopped it. Its
# session did not start, ended in an error (an account limit, for example), made
# no tool call or did not load fix-pr; or the pass wrote what blocked it to
# $SHEPHERD_BLOCKED_FILE; or the session's agents were refused and the pass left
# the open threads and the head commit as they were. A blocked pass is never
# counted as one that changed nothing. The wait before the next pass starts at
# the poll interval and doubles for every blocked pass in a row.
#
# "Nothing new" for a pass: the open review threads that are not repeats of
# a thread already addressed (the pass records its repeats in
# $SHEPHERD_REPEATS_FILE), and the names of the failing checks, are the same
# as when the previous pass started. A thread fixed in code, or answered with
# a reasoned decline and resolved, is addressed and leaves the set: that is
# progress even with no commit. A finding raised again after it was
# addressed is a repeat, not new. A fix that makes a different check fail,
# or a genuinely new thread, is new. The head commit, the review decision and
# the merge state are not part of it.
#
# "Qualifies for merging" is GitHub's own merge requirement facts: nothing
# below is left to fix, no review decision of CHANGES_REQUESTED, no unresolved
# review thread, every required check passed, and a merge state of CLEAN,
# HAS_HOOKS or UNSTABLE (GitHub reports BEHIND only when the repository
# requires the branch to be current, and BLOCKED while a requirement is unmet).
#
# "Something to fix" is: a failing or cancelled check, an unresolved review
# thread, a merge conflict (DIRTY), a branch behind its base (BEHIND), a review
# decision of CHANGES_REQUESTED with a changes-requested review none of whose
# threads is still open (the pass dismisses it), or a reviewer comment,
# CodeRabbit reply or changes-requested review newer than the last pass's
# audit comment.
#
# MERGE: merging and closing are not the shepherd's job. The loop never
# merges, and does not wait for a merge. Every pass session runs with a deny
# rule on `Bash(gh pr merge:*)`.
#
# Each pass session loads the plugin this script belongs to (--plugin-dir), so
# the fix-pr command exists whatever repository the PR's worktree is in. Each
# pass's full stream-json output is kept in the log directory, and the loop's
# own lines are copied to loop.log there.
#
# Usage: shepherd-pr.sh <pr-number> [owner/repo] [working-directory]
#
# Environment:
#   SHEPHERD_POLL_SECONDS         seconds between GitHub reads while waiting (60)
#   SHEPHERD_MAX_STALLED_PASSES   passes in a row with nothing new (see above)
#                                 before the shepherd ends as unable to fix the
#                                 PR (3)
#   SHEPHERD_MAX_WAIT_SECONDS     seconds the loop may wait, since its last pass,
#                                 for a PR that does not qualify for merging and
#                                 has nothing the shepherd can act on, before it
#                                 ends as unable to fix the PR; also the most
#                                 it waits in all between blocked passes in a
#                                 row before it ends as blocked (7200; below
#                                 shepherd-prs.sh's 4 h per-PR timeout)
#   SHEPHERD_LOG_DIR              where loop.log, pass-<n>.jsonl, the repeat
#                                 records repeats-pass-<n>.tsv, the blocked
#                                 records blocked-pass-<n>.txt and ending are
#                                 written
#                                 (${CLAUDE_CONFIG_DIR:-~/.claude}/shepherd-pr/<owner>-<repo>-<pr>)
#
# Exit status:
#   0  the job is done: the PR qualifies for merging, or it is already merged
#      or closed
#   1  the shepherd could not start (bad arguments, a missing tool, not the
#      plugin root)
#   2  the shepherd could not fix the PR: what is still unfixed is printed
#   3  something other than the PR blocked the shepherd: the cause is printed
# The same ending is written as one tab-separated line, "<exit> <outcome>
# <message>", to $SHEPHERD_LOG_DIR/ending, where outcome is qualifies,
# merged, closed, could-not-fix or blocked; a caller that cannot see the exit status
# reads it there.

set -euo pipefail

# A shepherd is not a pipeline session: the pipeline's stop markers never reach
# its pass sessions. Every other variable does.
unset ATW_STOP_FILE ATW_KEEPER_STOP_FILE ATW_KEEPER_STOP_FD

PR_NUMBER="${1:?Usage: shepherd-pr.sh <pr-number> [owner/repo] [working-directory]}"
REPO_SLUG="${2:-$(gh repo view --json nameWithOwner --jq .nameWithOwner)}"
OWNER="${REPO_SLUG%%/*}"
REPO="${REPO_SLUG#*/}"
WORKDIR="${3:-$PWD}"
WORKDIR="${WORKDIR%\"}"
WORKDIR="${WORKDIR#\"}"
POLL="${SHEPHERD_POLL_SECONDS:-60}"
MAX_STALLED="${SHEPHERD_MAX_STALLED_PASSES:-3}"
MAX_WAIT="${SHEPHERD_MAX_WAIT_SECONDS:-7200}"
PLUGIN_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)"
LOG_DIR="${SHEPHERD_LOG_DIR:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}/shepherd-pr/$OWNER-$REPO-$PR_NUMBER}"
FIX_COMMAND="agent-teams-workforce:fix-pr"

if [ ! -d "$WORKDIR" ]; then
  echo "Error: working directory '$WORKDIR' does not exist" >&2
  exit 1
fi
if [ ! -f "$PLUGIN_ROOT/commands/fix-pr.md" ]; then
  echo "Error: '$PLUGIN_ROOT' is not the agent-teams-workforce plugin root (no commands/fix-pr.md)" >&2
  exit 1
fi
for tool in gh jq claude; do
  if ! command -v "$tool" > /dev/null; then
    echo "Error: '$tool' is required and is not on PATH" >&2
    exit 1
  fi
done
mkdir -p "$LOG_DIR"
ENDING_FILE="$LOG_DIR/ending"
rm -f "$ENDING_FILE"
GH_ERRORS="$LOG_DIR/gh-errors.txt"
: > "$GH_ERRORS"
exec > >(tee -a "$LOG_DIR/loop.log") 2>&1

echo "Shepherding PR #$PR_NUMBER in $OWNER/$REPO from $WORKDIR"
echo "Plugin: $PLUGIN_ROOT  Logs: $LOG_DIR"

# Review threads across EVERY page, and the changes-requested reviews. Prints
# "<unresolved> <dismissable> <open-thread-ids>": the unresolved threads, the
# CHANGES_REQUESTED reviews none of whose threads is still open (each pass
# dismisses those), and the node ids of the unresolved threads as ",id,id,".
# A value is ERROR when its query is unreadable.
thread_state() {
  local cursor_arg=(-F cursor=null) page count has_next cursor ids tids open_ids="," open_tids="," total=0
  local requested id dismissable=0
  while :; do
    # shellcheck disable=SC2016  # GraphQL variables, bound via -f/-F
    page=$(gh api graphql -f query='
      query($owner:String!, $repo:String!, $number:Int!, $cursor:String) {
        repository(owner:$owner, name:$repo) {
          pullRequest(number:$number) {
            reviewThreads(first:100, after:$cursor) {
              pageInfo { hasNextPage endCursor }
              nodes {
                id
                isResolved
                comments(first:1) { nodes { pullRequestReview { databaseId } } }
              }
            }
          }
        }
      }
    ' -f owner="$OWNER" -f repo="$REPO" -F number="$PR_NUMBER" "${cursor_arg[@]}" \
      --jq '.data.repository.pullRequest.reviewThreads
            | [.nodes[] | select(.isResolved == false)] as $open
            | "\($open | length) \(.pageInfo.hasNextPage) \(.pageInfo.endCursor) ,\([$open[].comments.nodes[0].pullRequestReview.databaseId // empty | tostring] | join(",")), ,\([$open[].id] | join(",")),"') \
      || { echo "ERROR ERROR ERROR"; return 0; }
    read -r count has_next cursor ids tids <<<"$page"
    case "$count" in
      ''|*[!0-9]*) echo "ERROR ERROR ERROR"; return 0 ;;
    esac
    total=$((total + count))
    open_ids="$open_ids${ids#,}"
    open_tids="$open_tids${tids#,}"
    [ "$has_next" = "true" ] || break
    cursor_arg=(-f cursor="$cursor")
  done

  # shellcheck disable=SC2016  # GraphQL variables, bound via -f/-F
  requested=$(gh api graphql -f query='
    query($owner:String!, $repo:String!, $number:Int!) {
      repository(owner:$owner, name:$repo) {
        pullRequest(number:$number) {
          reviews(first:100, states:CHANGES_REQUESTED) { nodes { databaseId } }
        }
      }
    }
  ' -f owner="$OWNER" -f repo="$REPO" -F number="$PR_NUMBER" \
    --jq '[.data.repository.pullRequest.reviews.nodes[].databaseId | tostring] | join(" ")') \
    || { echo "$total ERROR $open_tids"; return 0; }
  for id in $requested; do
    case "$open_ids" in
      *",$id,"*) ;;
      *) dismissable=$((dismissable + 1)) ;;
    esac
  done
  echo "$total $dismissable $open_tids"
}

# The names of the checks failing (fail or cancel), sorted, one per line;
# ERROR when the checks cannot be read.
failing_check_names() {
  gh pr checks "$PR_NUMBER" --repo "$OWNER/$REPO" --json name,bucket \
    --jq '[.[] | select(.bucket == "fail" or .bucket == "cancel") | .name] | unique | .[]' \
    || echo ERROR
}

# The node ids in a ",id,id," list ($1) that are not in the first column of
# the repeat record $2: the open threads that are not repeats of a thread
# already addressed. Printed sorted, comma-separated.
non_repeat_threads() {
  local current="$1" record="$2" id first repeat kept=()
  local IFS=,
  for id in $current; do
    [ -n "$id" ] || continue
    repeat=no
    if [ -s "$record" ]; then
      while IFS=$'\t' read -r first _; do
        [ "$first" = "$id" ] && repeat=yes
      done < "$record"
    fi
    [ "$repeat" = yes ] || kept+=("$id")
  done
  [ "${#kept[@]}" -gt 0 ] || return 0
  printf '%s\n' "${kept[@]}" | sort | paste -sd, -
}

# Check state: PASS, FAIL <n>, PENDING <n>, or ERROR <why>. Only PASS is passing.
ci_state() {
  local out rc=0 failing pending
  out=$(gh pr checks "$PR_NUMBER" --repo "$OWNER/$REPO" --json bucket \
          --jq '[.[].bucket] | "\(map(select(. == "fail" or . == "cancel")) | length) \(map(select(. == "pending")) | length)"') || rc=$?
  if [ "$rc" -ne 0 ]; then
    printf 'ERROR %s\n' "$rc"
    return 0
  fi
  read -r failing pending <<<"$out"
  case "$failing$pending" in
    ''|*[!0-9]*) printf 'ERROR unparseable\n'; return 0 ;;
  esac
  if [ "$failing" -gt 0 ]; then
    printf 'FAIL %s\n' "$failing"
  elif [ "$pending" -gt 0 ]; then
    printf 'PENDING %s\n' "$pending"
  else
    printf 'PASS\n'
  fi
}

# Required check state: PASS (every required check passed or was skipped, or
# the repository requires none), PENDING <n>, FAIL <n>, NOT-REPORTED (the branch
# has no check yet), or ERROR <why>. gh's stderr goes to $GH_ERRORS, never into
# the text that is parsed.
required_state() {
  local out rc=0 failing pending
  out=$(gh pr checks "$PR_NUMBER" --repo "$OWNER/$REPO" --required --json bucket \
          --jq '[.[].bucket] | "\(map(select(. == "fail" or . == "cancel")) | length) \(map(select(. == "pending")) | length)"' 2> "$GH_ERRORS") || rc=$?
  if [ "$rc" -ne 0 ]; then
    case "$(< "$GH_ERRORS")" in
      *"no required checks"*) printf 'PASS\n' ;;
      *"no checks reported"*) printf 'NOT-REPORTED\n' ;;
      *) printf 'ERROR %s\n' "$rc" ;;
    esac
    return 0
  fi
  read -r failing pending <<<"$out"
  case "$failing$pending" in
    ''|*[!0-9]*) printf 'ERROR unparseable\n'; return 0 ;;
  esac
  if [ "$failing" -gt 0 ]; then
    printf 'FAIL %s\n' "$failing"
  elif [ "$pending" -gt 0 ]; then
    printf 'PENDING %s\n' "$pending"
  else
    printf 'PASS\n'
  fi
}

# One read of the PR: state, merge state, review decision, head, and whether
# a reviewer spoke after the last shepherd audit comment. A CodeRabbit
# conversation reply, and any review with a body (a CodeRabbit review
# body carries its outside-diff findings, which have no thread), count as a
# reviewer speaking; CodeRabbit's PR summary and its acknowledgements of
# `@coderabbitai` commands do not. Tab-separated:
# state mergeState reviewDecision headOid newActivity(yes/no)
pr_facts() {
  # shellcheck disable=SC2016  # $last and $activity are jq variables
  gh pr view "$PR_NUMBER" --repo "$OWNER/$REPO" \
    --json state,mergeStateStatus,reviewDecision,headRefOid,comments,reviews \
    --jq '
      def isbot: (.author.login // "") | test("\\[bot\\]$|^coderabbitai|^github-actions");
      def iscr: (.author.login // "") | test("^coderabbitai");
      def crreply: iscr and ((.body | test("summarize by coderabbit\\.ai|review command invocation")) | not);
      ([.comments[] | select(.body | startswith("## Shepherd-PR Run")) | .createdAt] | max // "") as $last
      | ([.comments[] | select(((isbot | not) or crreply) and ((.body | startswith("## Shepherd-PR Run")) | not) and ((.body | startswith("@coderabbitai")) | not)) | .createdAt]
         + [.reviews[] | select(.state == "CHANGES_REQUESTED" or (((isbot | not) or iscr) and (.body // "") != "")) | .submittedAt]
        ) as $activity
      | [ .state, (.mergeStateStatus // "UNKNOWN"), ((.reviewDecision // "") | if . == "" then "NONE" else . end),
          .headRefOid,
          (if ([$activity[] | select(. > $last)] | length) > 0 then "yes" else "no" end) ]
      | @tsv'
}

# The last non-empty line of a file, in one line of at most 300 characters.
last_line() {
  awk 'NF { last = $0 } END { gsub(/\t/, " ", last); print substr(last, 1, 300) }' "$1"
}

# Print gh's stderr of the last read, which that read kept out of its data.
show_gh_errors() {
  if [ -s "$GH_ERRORS" ]; then cat "$GH_ERRORS"; fi
}

# Read one pass's stream-json log ($1), skipping any line that is not JSON.
# Prints five lines: whether the fix-pr command was loaded, how many tools the
# pass called, its final result, why its session failed (empty when it did
# not), and the first refusal of one of its agents (empty when none was).
pass_facts() {
  jq -nRr --arg cmd "$FIX_COMMAND" '
    def line: tostring | gsub("[\\t\\r\\n]+"; " ") | .[0:300];
    [inputs | fromjson? | select(type == "object")] as $rows
    | ([$rows[] | select(.type == "system" and .subtype == "init")] | first) as $init
    | ([$rows[] | select(.type == "result")] | last) as $result
    | ([$rows[] | select(.type == "rate_limit_event") | .rate_limit_info] | last) as $limit
    | (if $init == null then "unknown"
       elif ([$init.slash_commands[]? | select(. == $cmd)] | length) > 0 then "yes"
       else "NO" end) as $loaded
    | ([$rows[] | select(.type == "assistant") | .message.content[]? | objects
        | select(.type == "tool_use")] | length) as $tools
    | (if $result == null then ""
       else ($result.result // ($result.errors // [] | map(tostring) | join("; "))) end | line) as $said
    | $loaded, $tools,
      (if $result == null then "none"
       else "\($result.subtype) is_error=\($result.is_error) turns=\($result.num_turns): \($said)" end),
      (if $result != null and $result.is_error == true and $limit.status == "rejected" then
         "the Claude account limit was reached (\($limit.rateLimitType // "unknown limit"), resets at \($limit.resetsAt | if type == "number" then todate else "an unstated time" end)): \($said)"
       elif $result != null and $result.is_error == true then
         "the pass session ended in an error (\($result.subtype)): \($said)"
       elif $init == null then "the pass session did not start"
       elif $loaded != "yes" then "the pass session did not load \($cmd)"
       elif $result == null then "the pass session ended before it finished"
       elif $tools == 0 then "the pass session made no tool call: \($said)"
       else "" end),
      ([ ($rows[] | select(.type == "system") | .workflow_progress[]? | objects | .error | strings),
         ($rows[] | select(.type == "user") | .message.content | arrays | .[] | objects
          | select(.type == "tool_result" and .is_error == true) | .content
          | if type == "array" then (map(objects | .text // "") | join(" ")) else tostring end)
         | select(test("(spawn|resume) denied by a plugin")) ] | first // "" | line)
  ' "$1"
}

# End the shepherd: print the message, record the ending for a caller, exit.
finish() {
  local code="$1" outcome="$2" message="$3"
  echo "$(date -u +%FT%TZ) $message"
  printf '%s\t%s\t%s\n' "$code" "$outcome" "$message" > "$ENDING_FILE"
  exit "$code"
}

# Sleep one poll interval, counted against MAX_WAIT since the last pass. Past
# it, end naming what the loop was waiting on ($2): as unable to fix the PR, or
# as blocked when $1 is blocked (GitHub cannot be read).
wait_or_stop() {
  if [ "$waited" -ge "$MAX_WAIT" ]; then
    if [ "$1" = blocked ]; then
      finish 3 blocked "Something other than PR #$PR_NUMBER blocks its shepherd, ${waited}s since the last pass (limit ${MAX_WAIT}s): $2."
    fi
    finish 2 could-not-fix "PR #$PR_NUMBER does not qualify for merging after ${waited}s since the last pass (limit ${MAX_WAIT}s) with nothing the shepherd can act on; still waiting on: $2."
  fi
  sleep "$POLL"
  waited=$((waited + POLL))
}

# A blocked pass: wait, for longer each time in a row, or end as blocked once
# those waits add up to MAX_WAIT.
blocked_wait_or_stop() {
  local remaining=$((MAX_WAIT - blocked_waited)) seconds="$blocked_delay"
  if [ "$remaining" -le 0 ]; then
    finish 3 blocked "Something other than PR #$PR_NUMBER blocks its shepherd: $blocked_passes blocked pass(es) in a row, with ${blocked_waited}s of waiting between them (limit ${MAX_WAIT}s). Cause: $1."
  fi
  if [ "$seconds" -gt "$remaining" ]; then seconds="$remaining"; fi
  echo "$(date -u +%FT%TZ) pass $pass was blocked by something other than the PR: $1. It does not count as a pass that changed nothing. Next try in ${seconds}s."
  sleep "$seconds"
  blocked_waited=$((blocked_waited + seconds))
  blocked_delay=$((blocked_delay * 2))
}

first_blocked_delay=$((POLL > 0 ? POLL : 1))
blocked_passes=0
blocked_waited=0
blocked_delay=$first_blocked_delay
compared=no
stalled=0
pass=0
waited=0
prev_threads=""
prev_failing=""
while :; do
  if ! facts=$(pr_facts 2> "$GH_ERRORS"); then
    show_gh_errors
    echo "$(date -u +%FT%TZ) could not read the PR; retrying in ${POLL}s"
    wait_or_stop blocked "the PR could not be read from GitHub: $(last_line "$GH_ERRORS")"
    continue
  fi
  show_gh_errors
  IFS=$'\t' read -r state merge_state decision head new_activity <<<"$facts"

  case "$state" in
    MERGED) finish 0 merged "PR #$PR_NUMBER is MERGED." ;;
    CLOSED) finish 0 closed "PR #$PR_NUMBER is CLOSED." ;;
  esac

  read -r unresolved dismissable open_threads <<<"$(thread_state 2> "$GH_ERRORS")"
  show_gh_errors
  thread_error=$(last_line "$GH_ERRORS")
  checks=$(ci_state)
  echo "$(date -u +%FT%TZ) state=$state merge=$merge_state review=$decision threads=$unresolved resolved-change-requests=$dismissable checks=$checks new-activity=$new_activity"

  reasons=""
  case "$checks" in FAIL*) reasons="$reasons failing-checks" ;; esac
  case "$unresolved" in ERROR|0) ;; *) reasons="$reasons unresolved-threads" ;; esac
  if [ "$decision" = "CHANGES_REQUESTED" ]; then
    case "$dismissable" in ERROR|0) ;; *) reasons="$reasons changes-requested-review-to-dismiss" ;; esac
  fi
  case "$merge_state" in
    DIRTY)  reasons="$reasons merge-conflict" ;;
    BEHIND) reasons="$reasons behind-base" ;;
  esac
  [ "$new_activity" = "yes" ] && reasons="$reasons reviewer-activity"

  if [ -z "$reasons" ]; then
    required=$(required_state)
    show_gh_errors
    waiting_on=""
    unreadable=""
    case "$required" in
      PASS) ;;
      ERROR*)   unreadable="$unreadable, the required checks could not be read from GitHub: $(last_line "$GH_ERRORS") (gh ${required#ERROR })" ;;
      PENDING*) waiting_on="$waiting_on, required checks still running (${required#PENDING })" ;;
      *)        waiting_on="$waiting_on, required checks $required" ;;
    esac
    case "$unresolved" in
      0) ;;
      *) unreadable="$unreadable, the review threads could not be read from GitHub: $thread_error" ;;
    esac
    [ "$decision" = "CHANGES_REQUESTED" ] && waiting_on="$waiting_on, review decision CHANGES_REQUESTED"
    case "$merge_state" in
      CLEAN|HAS_HOOKS|UNSTABLE) ;;
      *) waiting_on="$waiting_on, merge state $merge_state (review decision $decision)" ;;
    esac
    if [ -n "$unreadable" ]; then
      wait_or_stop blocked "${unreadable#, }"
      continue
    fi
    if [ -z "$waiting_on" ]; then
      finish 0 qualifies "PR #$PR_NUMBER qualifies for merging (merge state $merge_state, required checks passed, no unresolved threads, review decision $decision)."
    fi
    wait_or_stop pr "${waiting_on#, }"
    continue
  fi

  pass=$((pass + 1))
  waited=0
  start_failing=$(failing_check_names)
  repeats_file="$LOG_DIR/repeats-pass-$pass.tsv"
  : > "$repeats_file"
  blocked_file="$LOG_DIR/blocked-pass-$pass.txt"
  : > "$blocked_file"
  echo "--- pass $pass:$reasons ---"
  prompt="/${FIX_COMMAND} ${PR_NUMBER} ${OWNER}/${REPO} \"${WORKDIR}\""
  pass_log="$LOG_DIR/pass-$(date -u +%Y%m%dT%H%M%SZ)-$pass.jsonl"
  rc=0
  (cd "$WORKDIR" && printf '%s' "$prompt" \
    | env -u CLAUDECODE SHEPHERD_PR_PASS=1 SHEPHERD_REPEATS_FILE="$repeats_file" \
        SHEPHERD_BLOCKED_FILE="$blocked_file" CI=1 TERM=dumb NO_COLOR=1 \
        claude --print --plugin-dir "$PLUGIN_ROOT" --permission-mode bypassPermissions \
          --output-format stream-json --verbose \
          --settings '{"permissions":{"deny":["Bash(gh pr merge:*)","Bash(gh pr merge)"]}}' \
          > "$pass_log" 2> "${pass_log%.jsonl}.stderr") || rc=$?
  echo "--- pass $pass ended (exit $rc) ---"
  cat "${pass_log%.jsonl}.stderr"
  session_said=$(last_line "${pass_log%.jsonl}.stderr")
  if ! { read -r loaded && read -r tools && read -r result && read -r session_failure && read -r refusal; } \
      < <(pass_facts "$pass_log"); then
    loaded=unknown tools=unknown result=unreadable refusal=""
    session_failure="the pass session's log $pass_log could not be read"
  fi
  echo "pass $pass: fix-pr loaded=$loaded tool-calls=$tools result=$result log=$pass_log"

  blocked_by=$(last_line "$blocked_file")
  if [ -z "$blocked_by" ] && [ -n "$session_failure" ]; then
    blocked_by="$session_failure (exit $rc${session_said:+; $session_said})"
  elif [ -z "$blocked_by" ] && [ "$rc" -ne 0 ]; then
    blocked_by="the pass session exited $rc${session_said:+: $session_said}"
  elif [ -z "$blocked_by" ] && [ -n "$refusal" ]; then
    # A pass that got past the refusal changed something; one that did not left
    # the PR as it was. Unreadable facts say nothing, and do not excuse a pass.
    read -r _ _ end_threads <<<"$(thread_state)"
    if end_facts=$(pr_facts); then
      IFS=$'\t' read -r _ _ _ end_head _ <<<"$end_facts"
      if [ "$end_threads" = "$open_threads" ] && [ "$end_head" = "$head" ]; then blocked_by="$refusal"; fi
    fi
  fi
  if [ -n "$blocked_by" ]; then
    blocked_passes=$((blocked_passes + 1))
    blocked_wait_or_stop "$blocked_by"
    continue
  fi
  blocked_passes=0
  blocked_waited=0
  blocked_delay=$first_blocked_delay

  # Nothing changed since the previous pass that was not blocked: the open threads that are not
  # repeats of an already-addressed thread, and the failing checks by name,
  # are the same as when the previous pass started. A thread the previous
  # pass fixed, or answered with a reasoned decline, is resolved and leaves
  # the set, so that pass counts as progress even without a commit.
  repeats=0
  [ -s "$repeats_file" ] && repeats=$(grep -c . "$repeats_file")
  start_threads=$(non_repeat_threads "$open_threads" "$repeats_file")
  failing_list=$(printf '%s' "$start_failing" | paste -sd, -)
  prev_failing_list=$(printf '%s' "$prev_failing" | paste -sd, -)
  if [ "$compared" = no ] || [ "$open_threads" = "ERROR" ] || [ "$start_failing" = "ERROR" ]; then
    stalled=0
  elif [ "$start_threads" = "$prev_threads" ] && [ "$start_failing" = "$prev_failing" ]; then
    stalled=$((stalled + 1))
    echo "Pass $pass: nothing changed since the previous pass: the same open threads apart from $repeats repeat(s) of threads already addressed (${start_threads:-none}), and the same checks fail (${failing_list:-none}) ($stalled of $MAX_STALLED in a row)."
  else
    stalled=0
    echo "Pass $pass: changed since the previous pass: open non-repeat threads ${prev_threads:-none} -> ${start_threads:-none}; failing checks ${prev_failing_list:-none} -> ${failing_list:-none}."
  fi
  compared=yes
  prev_threads="$start_threads"
  prev_failing="$start_failing"
  if [ "$stalled" -ge "$MAX_STALLED" ]; then
    finish 2 could-not-fix "PR #$PR_NUMBER does not qualify for merging: $MAX_STALLED passes in a row found nothing changed (the same open threads apart from repeats of threads already addressed, and the same checks failing: ${failing_list:-none}); the passes made every fix they could and decided the rest cannot or should not change. Still unfixed:${reasons}. The latest '## Shepherd-PR Run' audit comment on the PR records each pass."
  fi
  # Give CI and GitHub a moment to register what the pass pushed.
  sleep "$POLL"
done
