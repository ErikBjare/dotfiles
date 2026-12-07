# ~/.config/fish/config.fish

# Set the default editor
set -x EDITOR nvim

# join .kube/config and all configs in .kube/config
set -x KUBECONFIG ~/.kube/config
test -d ~/.kube/configs; and set -x KUBECONFIG "$KUBECONFIG:"(find ~/.kube/configs -type f -name "*.yaml" | string join ":")

# Bind virtual Home and End keys with Cmd+Shift+Left and Cmd+Shift+Right
bind \e\[1\;4D beginning-of-line
bind \e\[1\;4C end-of-line

# PATH setup
begin
    # TODO: Check if already in PATH?

    function path_prepend
        if test -e $argv
            set -x PATH $argv $PATH
        end
    end

    function path_append
        if test -e $argv
            set -x PATH $PATH $argv
        end
    end

    # PATH PREPENDS (last has highest priority)
    path_prepend /opt/homebrew/bin
    path_prepend /opt/homebrew/opt/coreutils/libexec/gnubin
    path_prepend /opt/homebrew/opt/gnu-sed/libexec/gnubin
    path_prepend /opt/homebrew/opt/grep/libexec/gnubin
    path_prepend /opt/homebrew/opt/postgresql@15/bin

    path_prepend ~/.gem/ruby/2.4.0/bin
    path_prepend ~/.gem/ruby/2.5.0/bin
    path_prepend ~/.gem/ruby/2.6.0/bin
    path_prepend ~/.gem/ruby/2.7.0/bin
    # path_prepend /opt/homebrew/opt/ruby/bin
    # path_prepend /opt/homebrew/opt/ruby@2.7/bin
    path_prepend /opt/homebrew/opt/ruby@3/bin

    # gems
    path_prepend ~/.local/share/gem/ruby/3.0.0/bin       # linux
    path_prepend ~/.local/share/gem/ruby/3.3.0/bin       # linux
    path_prepend ~/.local/share/gem/ruby/3.4.0/bin
    path_prepend /opt/homebrew/lib/ruby/gems/3.2.0/bin/  # macos

    # Setting brew JDK on macOS
    path_prepend /opt/homebrew/opt/openjdk/bin

    # To set system Python as default on macOS
    path_prepend ~/Library/Python/3.9/bin
    path_prepend /opt/homebrew/opt/python@3.10/bin

    # Setting PATH for Python 3.9
    #set -x PATH "/Library/Frameworks/Python.framework/Versions/3.9/bin" "$PATH"

    # Setting PATH for Python 3.12
    path_prepend "/Library/Frameworks/Python.framework/Versions/3.12/bin"

    # I need 16 as my system node on macOS (Copilot)
    #path_prepend /opt/homebrew/opt/node@16/bin
    #path_prepend /opt/homebrew/opt/node@18/bin
    path_prepend /opt/homebrew/opt/node@22/bin

    path_prepend ~/.bin/git-subrepo/lib
    path_prepend ~/.local/bin
    path_prepend ~/.cargo/bin
    path_prepend ~/go/bin
    path_prepend ~/.bin

    # PATH APPENDS
    path_append /usr/games

    set -x MANPATH ":$MANPATH" ~/.bin/git-subrepo/man

    path_prepend ~/.npm-packages/$NPM_PACKAGES/bin
    set MANPATH ~/.npm-packages/share/man $MANPATH

    fish_add_path ~/.bun/bin
end

# Style
begin
    set fish_color_command green --bold
    set fish_color_error yellow
    set fish_color_redirection yellow --bold
end

# set default node version
set --universal nvm_default_version v20.10.0

begin
    # Try with the users install
    set --local AUTOJUMP_PATH $HOME/.autojump/share/autojump/autojump.fish

    # If user did not have his own, try the system one
    if test "! -e $AUTOJUMP_PATH"
        set AUTOJUMP_PATH /usr/share/autojump/autojump.fish
    end

    if test -e $AUTOJUMP_PATH
        source $AUTOJUMP_PATH
    else
        # echo "autojump was not found on system, won't be available"
    end
end

begin
    if type -f zoxide -q
        zoxide init fish | source
    else
        # echo "zoxide was not found on system, won't be available"
    end
end

# Virtualfish
# Needs `pip install --user virtualfish`
# https://github.com/excitedleigh/virtualfish
# NOTE: Replaced by `vf install` on first install
#begin
#    if type -q vf
#       eval (python -m virtualfish auto_activation)
#   end
#end

# pyenv
#begin
#    if type -q pyenv
#        source (pyenv init - | psub)
#    end
#end

# Set FREESURFER_HOME for easier surfin'
if test -d /opt/freesurfer
    set FREESURFER_HOME /opt/freesurfer
end

# I don't remember the exact purpose of this...
begin
    set -x GPG_TTY (tty)
end

# see https://wiki.archlinux.org/index.php/GNOME/Keyring#Terminal_applications
if test -n "$DESKTOP_SESSION"
    set -x (gnome-keyring-daemon --start | string split "=")
end

begin
    if type -f -q rbenv
        status --is-interactive; and rbenv init - fish | source
    else
        # echo "rbenv was not found on system, won't be available"
    end
end

# gptme stuff
export GPTME_TELEMETRY_ENABLED=true
export OTLP_ENDPOINT="http://192.168.1.211:4318"

if status is-interactive
    source ~/.config/fish/create_abbrs.fish

    # if atuin is installed, load it
    type -q atuin > /dev/null; and atuin init fish --disable-up-arrow | source
end

# Stable SSH agent socket for remote logins: point ~/.ssh/agent.sock at the
# newest forwarded agent and use the link, so shells (and tmux panes) opened
# before a reconnect keep a working agent. Interactive only: `ssh host cmd`
# would otherwise relink to a socket that is gone a moment later.
if status is-interactive; and set -q SSH_CONNECTION; and set -q SSH_AUTH_SOCK; and test -d ~/.ssh
    if test "$SSH_AUTH_SOCK" != ~/.ssh/agent.sock; and test -S "$SSH_AUTH_SOCK"
        set -g __agent_sock_own $SSH_AUTH_SOCK
        ln -sfn $__agent_sock_own ~/.ssh/agent.sock
    end
    # With concurrent logins the newest wins; if it disconnects, the link
    # dangles. Any shell whose own login is still connected points it back.
    function __agent_sock_repair --on-event fish_prompt
        if not test -S ~/.ssh/agent.sock; and set -q __agent_sock_own; and test -S $__agent_sock_own
            ln -sfn $__agent_sock_own ~/.ssh/agent.sock
        end
    end
    # Also covers a stale SSH_AUTH_SOCK inherited from an old tmux environment.
    test -S ~/.ssh/agent.sock; and set -gx SSH_AUTH_SOCK ~/.ssh/agent.sock
end

# fzf configuration
set -gx FZF_DEFAULT_OPTS '--height 40% --layout=reverse --border --preview "bat --style=numbers --color=always --line-range :500 {}"'

# Enhanced fzf key bindings
if functions -q fzf_configure_bindings
    fzf_configure_bindings \
        --directory=\cf \
        --git_status=\cs \
        --history=\cr \
        --git_log=\cg
end

# Added by LM Studio CLI (lms)
set -gx PATH $PATH /Users/erb/.cache/lm-studio/bin
# End of LM Studio CLI section
