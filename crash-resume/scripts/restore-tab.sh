#!/bin/zsh
# usage: restore-tab.sh <team-name> <proxy|direct> <claude args...>
# Runs claude in a terminal tab with CLAUDE_INTERNAL_ASSISTANT_TEAM_NAME set, through the
# CLIProxyAPI proxy for "proxy", records the launch in the log crash-inventory.py reads, and
# leaves an interactive shell in the tab when claude exits. It needs the user's shell
# environment: start it under env-of-claude.sh, which copies a plain claude's launch
# environment, or from an interactive zsh in a tab that has the terminal server's
# environment, as restore-receipt.py does, which reads ~/.zshrc as a new tab does.
if (( $# < 3 )) || [[ $2 != proxy && $2 != direct ]]; then
  print -u2 "usage: restore-tab.sh <team-name> <proxy|direct> <claude args...>"
  exec zsh -i
fi
# claude --resume takes a full session uuid or a title. A uuid prefix counts as a title that
# matches nothing, and claude then starts a new, empty session instead of the one meant.
for (( i = 3; i < $#; i++ )); do
  if [[ ${@[i]} == --resume && ${@[i+1]} =~ '^[0-9a-f-]+$' && ! ${@[i+1]} =~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' ]]; then
    print -u2 "restore-tab: --resume ${@[i+1]} is part of a session id; give the full uuid"
    exec zsh -i
  fi
done
export CLAUDE_INTERNAL_ASSISTANT_TEAM_NAME=$1
if [[ $2 == proxy ]] && ! source ~/.local/bin/proxy-codex.sh; then
  print -u2 "restore-tab: the proxy did not start, so claude was not started"
  unset CLAUDE_INTERNAL_ASSISTANT_TEAM_NAME
  exec zsh -i
fi
if [[ $2 == direct && -n $ANTHROPIC_BASE_URL ]]; then
  print -u2 "restore-tab: direct was asked for, but ANTHROPIC_BASE_URL=$ANTHROPIC_BASE_URL came with the environment; claude was not started"
  unset CLAUDE_INTERNAL_ASSISTANT_TEAM_NAME
  exec zsh -i
fi
shift 2
log=${XDG_STATE_HOME:-$HOME/.local/state}/crash-resume/launches.log
mkdir -p ${log:h}
print -r -- "$(date '+%F %T') team=$CLAUDE_INTERNAL_ASSISTANT_TEAM_NAME proxy=${ANTHROPIC_BASE_URL:-none} cwd=$PWD claude ${(j: :)${(q)@}}" >> $log
# A SIGINT that reaches the process group while claude runs would end this script and close
# the tab; claude handles Ctrl-C itself.
trap : INT
claude "$@"
trap - INT
team=$CLAUDE_INTERNAL_ASSISTANT_TEAM_NAME
unset CLAUDE_INTERNAL_ASSISTANT_TEAM_NAME
print -r -- "To run it again: CLAUDE_INTERNAL_ASSISTANT_TEAM_NAME=$team claude ${(j: :)${(q)@}}"
exec zsh -i
