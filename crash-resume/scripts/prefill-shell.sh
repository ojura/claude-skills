#!/bin/sh
# usage: prefill-shell.sh <command line>
# Starts an interactive zsh that reads ~/.zshrc as a new terminal tab does and has
# <command line> typed at its first prompt, ready to run with Enter. restore-receipt.py
# starts it in a tab that ran a command other than claude before the crash.
# zsh reads its startup files from $ZDOTDIR; the .zshrc there reads ~/.zshrc and then
# puts the command on the line with print -z.
here=$(/usr/bin/dirname -- "$(/usr/bin/readlink -f -- "$0")")
CRASH_RESUME_PREFILL=$1 ZDOTDIR=$here/prefill-zdotdir exec zsh -i
