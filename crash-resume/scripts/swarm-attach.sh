#!/bin/zsh
# usage: swarm-attach.sh <rendezvous-file> <socket before the crash>
# Attaches this tab to a tmux swarm server once restore-receipt.py has resumed the swarm's
# teammates. The restore writes the server's socket name to <rendezvous-file>, or a line
# that starts with "failed:" and gives the reason. After tmux detaches, or when the attach
# cannot happen, the tab keeps a shell with the attach command typed at the prompt.
file=$1 old=$2
here=${0:A:h}
print -r -- "Waiting for restore-receipt.py to resume the teammates that ran on $old (Ctrl-C stops waiting) ..."
waiting=1
trap 'waiting=0' INT
while (( waiting )) && [[ ! -s $file ]]; do
  sleep 1
done
trap - INT
answer=$(<$file 2>/dev/null)
rm -f -- $file
if [[ -z $answer ]]; then
  exec $here/prefill-shell.sh "tmux -L $old attach"
fi
if [[ $answer == failed:* ]]; then
  print -r -- "The swarm was not resumed: ${answer#failed: }"
  exec $here/prefill-shell.sh "tmux -L $old attach"
fi
tmux -L $answer attach
exec $here/prefill-shell.sh "tmux -L $answer attach"
