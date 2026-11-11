# prefill-shell.sh points ZDOTDIR here. Read the user's own ~/.zshenv as usual.
[[ -r $HOME/.zshenv ]] && source $HOME/.zshenv
# Ubuntu's /etc/zsh/zshrc runs compinit before $ZDOTDIR/.zshrc, while ZDOTDIR still points
# here, and would write its cache file into this directory. ~/.zshrc runs compinit itself.
skip_global_compinit=1
