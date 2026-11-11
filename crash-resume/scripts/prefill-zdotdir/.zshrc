# prefill-shell.sh points ZDOTDIR here. Read ~/.zshrc as a new tab does, with ZDOTDIR unset
# first so that ~/.zshrc and oh-my-zsh keep their files in $HOME, then put the command from
# CRASH_RESUME_PREFILL on the command line, where Enter runs it.
unset ZDOTDIR skip_global_compinit
[[ -r $HOME/.zshrc ]] && source $HOME/.zshrc
[[ -n $CRASH_RESUME_PREFILL ]] && print -rz -- "$CRASH_RESUME_PREFILL"
unset CRASH_RESUME_PREFILL
