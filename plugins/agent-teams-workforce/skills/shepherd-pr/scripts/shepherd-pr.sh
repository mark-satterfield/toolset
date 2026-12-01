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
#   something to fix after      -> ends, exit 2, naming what is still unfixed
#   MAX_PASSES working passes
#   everything left has a cause -> ends, exit 2, giving each cause
#   outside the repository
#   not qualified past MAX_WAIT -> ends, exit 2, naming what it waited on
#   passes blocked, or GitHub   -> wait and try again; past MAX_WAIT ends, exit 3,
#   unreadable                     naming what blocks it
#
# "Blocked" for a pass: something other than the pull request stopped it. Its
# session did not start, ended in an error (an account limit, for example), made
# no tool call or did not load fix-pr; or the pass wrote what blocked it to
# $SHEPHERD_BLOCKED_FILE; or the session's agents were refused and the pass left
# the open threads and the head commit as they were. The wait before the next
# pass starts at the poll interval and doubles for every blocked pass in a row.
#
# "Working pass": every pass that is not blocked, whatever it did. The limit is
# applied only when GitHub, read again, shows something another pass would have
# to fix. The count of a run that was cut off before its ending is kept in
# $SHEPHERD_LOG_DIR/working-passes, and the next run there carries it on.
#
# "Cause outside the repository": a pass that finds one records it in
# $SHEPHERD_OUTSIDE_FILE, one line each, tab-separated: the head commit it left,
# what the cause keeps unfixed, and the cause. What it can keep unfixed is a
# failing check ("check:<workflow>/<name>") or a changes-requested review whose
# dismissal GitHub refuses ("review:<id>"), and nothing else. The record is never
# trusted alone and counts only until the next pass: the loop reads GitHub again,
# and ends on the record only when the head commit is the recorded one, the
# record covers everything there is to fix, every read worked, no check is
# still running and GitHub has worked out the merge state. It waits for those,
# and starts another pass when anything else is there to fix.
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
# merges, and does not wait for a merge. Every pass session runs with deny
# rules on `gh pr merge`, and on `obsidian-cli` and `bd`: a pass uses nothing
# but the PR and the files of its repository (fix-pr says this in full).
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
#   SHEPHERD_MAX_PASSES           working passes in all (see above) before the
#                                 shepherd ends as unable to fix the PR (3); a
#                                 whole number of at least 1
#   SHEPHERD_MAX_WAIT_SECONDS     seconds the loop may wait, since its last pass,
#                                 for a PR that does not qualify for merging and
#                                 has nothing the shepherd can act on, before it
#                                 ends as unable to fix the PR; also the most
#                                 it waits in all between blocked passes in a
#                                 row before it ends as blocked (7200; below
#                                 shepherd-prs.sh's 4 h per-PR timeout)
#   SHEPHERD_LOG_DIR              where loop.log, pass-<time>-<n>.jsonl, the
#                                 blocked records blocked-pass-<n>.txt, the
#                                 outside-cause records outside-pass-<n>.tsv,
#                                 working-passes and ending are written
#                                 (${CLAUDE_CONFIG_DIR:-~/.claude}/shepherd-pr/<owner>-<repo>-<pr>)
#
# Exit status:
#   0  the job is done: the PR qualifies for merging, or it is already merged
#      or closed
#   1  the shepherd could not start (bad arguments, a missing tool, not the
#      plugin root)
#   2  the shepherd could not fix the PR: what is still unfixed is printed, with
#      its cause when everything left has a cause outside the repository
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
MAX_PASSES="${SHEPHERD_MAX_PASSES:-3}"
MAX_WAIT="${SHEPHERD_MAX_WAIT_SECONDS:-7200}"
PLUGIN_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd)"
LOG_DIR="${SHEPHERD_LOG_DIR:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}/shepherd-pr/$OWNER-$REPO-$PR_NUMBER}"
FIX_COMMAND="agent-teams-workforce:fix-pr"
NL=$'\n'

if ! [[ "$MAX_PASSES" =~ ^[1-9][0-9]{0,3}$ ]]; then
  echo "Error: SHEPHERD_MAX_PASSES must be a whole number from 1 to 9999, got '$MAX_PASSES'" >&2
  exit 1
fi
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
WORKED_FILE="$LOG_DIR/working-passes"
# A run that reached its ending is over; one that did not was cut off, and this
# run carries on its count of working passes.
worked=0
if [ ! -f "$ENDING_FILE" ] && [ -s "$WORKED_FILE" ]; then worked=$(< "$WORKED_FILE"); fi
printf '%s\n' "$worked" > "$WORKED_FILE"
rm -f "$ENDING_FILE"
GH_ERRORS="$LOG_DIR/gh-errors.txt"
: > "$GH_ERRORS"
exec > >(tee -a "$LOG_DIR/loop.log") 2>&1

echo "Shepherding PR #$PR_NUMBER in $OWNER/$REPO from $WORKDIR"
echo "Plugin: $PLUGIN_ROOT  Logs: $LOG_DIR"

# Review threads across EVERY page, and the changes-requested reviews. Prints
# "<unresolved> <dismissable> <open-thread-ids>": how many threads are
# unresolved, the ids of the CHANGES_REQUESTED reviews none of whose threads is
# still open (each pass dismisses those) as "id,id" or "none", and the node ids
# of the unresolved threads as ",id,id,".
# A value is ERROR when its query is unreadable.
thread_state() {
  local cursor_arg=(-F cursor=null) page count has_next cursor ids tids open_ids="," open_tids="," total=0
  local requested id dismissable=""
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
      *) dismissable="${dismissable:+$dismissable,}$id" ;;
    esac
  done
  echo "$total ${dismissable:-none} $open_tids"
}

# Check state, from one read, in two lines and more: PASS, FAIL <n>, PENDING
# <n>, or ERROR <why> (only PASS is passing); how many checks are still running;
# then each failing (fail or cancel) check as "check:<workflow>/<name>".
ci_state() {
  local out rc=0 failing pending names
  out=$(gh pr checks "$PR_NUMBER" --repo "$OWNER/$REPO" --json name,workflow,bucket \
          --jq 'def failing: map(select(.bucket == "fail" or .bucket == "cancel"));
                "\(failing | length) \(map(select(.bucket == "pending")) | length)",
                (failing | map("check:\(.workflow)/\(.name)") | unique | .[])') || rc=$?
  if [ "$rc" -ne 0 ]; then
    printf 'ERROR %s\n0\n' "$rc"
    return 0
  fi
  read -r failing pending <<<"$out"
  case "$failing$pending" in
    ''|*[!0-9]*) printf 'ERROR unparseable\n0\n'; return 0 ;;
  esac
  names="${out#*"$NL"}"
  if [ "$failing" -gt 0 ]; then
    printf 'FAIL %s\n%s\n%s\n' "$failing" "$pending" "$names"
  elif [ "$pending" -gt 0 ]; then
    printf 'PENDING %s\n%s\n' "$pending" "$pending"
  else
    printf 'PASS\n0\n'
  fi
}

# The cause recorded in $1 for every item of $3 (one per line), as one line;
# fails when one has no cause recorded at the head commit $2. Only failing
# checks and changes-requested reviews can have one.
outside_causes() {
  printf '%s\n' "$3" | awk -F '\t' -v head="$2" '
    FILENAME == ARGV[1] { if ($1 == head && $2 ~ /^(check|review):/ && $3 != "") cause[$2] = substr($3, 1, 300); next }
    !($0 in cause) { uncovered = 1; exit }
    { text = text (text == "" ? "" : "; ") $0 ": " cause[$0] }
    END { if (uncovered || text == "") exit 1; print text }
  ' "$1" -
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
  echo "$(date -u +%FT%TZ) pass $pass was blocked by something other than the PR: $1. It does not count as a working pass. Next try in ${seconds}s."
  sleep "$seconds"
  blocked_waited=$((blocked_waited + seconds))
  blocked_delay=$((blocked_delay * 2))
}

first_blocked_delay=$((POLL > 0 ? POLL : 1))
blocked_passes=0
blocked_waited=0
blocked_delay=$first_blocked_delay
pass=0
waited=0
outside_file=""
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
  { read -r checks; read -r running; failing_checks=$(cat); } < <(ci_state)
  echo "$(date -u +%FT%TZ) state=$state merge=$merge_state review=$decision threads=$unresolved resolved-change-requests=$dismissable checks=$checks new-activity=$new_activity"

  # What is there to fix, one item per line.
  reasons=""
  case "$checks" in FAIL*) reasons+="$failing_checks$NL" ;; esac
  case "$unresolved" in ERROR|0) ;; *) reasons+="unresolved-threads ($unresolved)$NL" ;; esac
  if [ "$decision" = "CHANGES_REQUESTED" ]; then
    case "$dismissable" in ERROR|none) ;; *) reasons+="review:${dismissable//,/${NL}review:}$NL" ;; esac
  fi
  case "$merge_state" in
    DIRTY)  reasons+="merge-conflict$NL" ;;
    BEHIND) reasons+="behind-base$NL" ;;
  esac
  [ "$new_activity" = "yes" ] && reasons+="reviewer-activity$NL"
  reasons="${reasons%"$NL"}"
  reason_line="${reasons//$NL/, }"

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

  if [ -s "$outside_file" ] && causes=$(outside_causes "$outside_file" "$head" "$reasons"); then
    if [ "$unresolved" = ERROR ]; then
      wait_or_stop blocked "the review threads could not be read from GitHub: $thread_error"
    elif [ "$dismissable" = ERROR ]; then
      wait_or_stop blocked "the changes-requested reviews could not be read from GitHub: $thread_error"
    elif [[ "$checks" == ERROR* ]]; then
      wait_or_stop blocked "the checks could not be read from GitHub ($checks)"
    elif [ "$running" -gt 0 ]; then
      wait_or_stop pr "checks still running ($running); everything else left has a cause outside the repository: $causes"
    elif [ "$merge_state" = UNKNOWN ]; then
      wait_or_stop pr "merge state UNKNOWN; everything else left has a cause outside the repository: $causes"
    else
      finish 2 could-not-fix "PR #$PR_NUMBER does not qualify for merging, and everything still unfixed has a cause outside the repository: $causes."
    fi
    continue
  fi
  if [ "$worked" -ge "$MAX_PASSES" ]; then
    finish 2 could-not-fix "PR #$PR_NUMBER does not qualify for merging, and its shepherd reached its limit of $MAX_PASSES working pass(es). Still unfixed: $reason_line. The latest '## Shepherd-PR Run' audit comment on the PR records what its pass did."
  fi

  pass=$((pass + 1))
  worked=$((worked + 1))
  printf '%s\n' "$worked" > "$WORKED_FILE"
  waited=0
  outside_file="$LOG_DIR/outside-pass-$pass.tsv"
  : > "$outside_file"
  blocked_file="$LOG_DIR/blocked-pass-$pass.txt"
  : > "$blocked_file"
  echo "--- pass $pass (working pass $worked of $MAX_PASSES unless blocked): $reason_line ---"
  prompt="/${FIX_COMMAND} ${PR_NUMBER} ${OWNER}/${REPO} \"${WORKDIR}\""
  pass_log="$LOG_DIR/pass-$(date -u +%Y%m%dT%H%M%SZ)-$pass.jsonl"
  rc=0
  (cd "$WORKDIR" && printf '%s' "$prompt" \
    | env -u CLAUDECODE SHEPHERD_PR_PASS=1 SHEPHERD_BLOCKED_FILE="$blocked_file" \
        SHEPHERD_OUTSIDE_FILE="$outside_file" CI=1 TERM=dumb NO_COLOR=1 \
        claude --print --plugin-dir "$PLUGIN_ROOT" --permission-mode bypassPermissions \
          --output-format stream-json --verbose \
          --settings '{"permissions":{"deny":["Bash(gh pr merge:*)","Bash(gh pr merge)","Bash(obsidian-cli:*)","Bash(obsidian-cli)","Bash(bd:*)","Bash(bd)"]}}' \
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
    worked=$((worked - 1))
    printf '%s\n' "$worked" > "$WORKED_FILE"
    outside_file=""
    blocked_passes=$((blocked_passes + 1))
    blocked_wait_or_stop "$blocked_by"
    continue
  fi
  blocked_passes=0
  blocked_waited=0
  blocked_delay=$first_blocked_delay

  # Give CI and GitHub a moment to register what the pass pushed.
  sleep "$POLL"
done
