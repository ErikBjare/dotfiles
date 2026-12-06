#!/bin/bash

REPO_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"

# Helper functions used for coloring output
CLEAR="\e[0m"
BOLD="\e[0;01m"
RED="\e[0;31m"
GREEN="\e[0;32m"
YELLOW="\e[0;33m"
echo_red()    { echo -e    "${RED}${1}${CLEAR}"; }
echo_green()  { echo -e  "${GREEN}${1}${CLEAR}"; }
echo_yellow() { echo -e "${YELLOW}${1}${CLEAR}"; }
echo_bold()   { echo -e   "${BOLD}${1}${CLEAR}"; }

NOCONFIRM=${NOCONFIRM:-false}
if [ "$NOCONFIRM" = true ]; then
    echo 'NOCONFIRM is set, skipping confirmation'
fi

# function to ask for confirmation, or skip if NOCONFIRM is set
# returns 0 if confirmed, 1 if not
function ask() {
    if [ "$NOCONFIRM" = false ]; then
        read -p "$1 (${GREEN}y${CLEAR}/${RED}n${CLEAR}): " -n 1 -r
        echo
    fi
    if [ "$NOCONFIRM" = true ] || [[ $REPLY =~ ^[Yy]$ ]]; then
        return 0
    else
        return 1
    fi
}

submodules () {
    git submodule update --init --recursive;
    echo_green "Submodules initalized and updated!"
}

symlinks () {
    ##########
    # This function is based on a blogpost by Michael Smalley
    # http://blog.smalleycreative.com/tutorials/using-git-and-github-to-manage-your-dotfiles/
    #
    # This function creates symlinks for all files/dirs in the ./home directory to ~/ and backs up any files/dirs that collide to ./backup
    #
    # Modifications by Erik Bjäreholt (github.com/ErikBjare)
    #  - Made so that it automatically symlinks all files/dirs in ./home
    #  - Improved output and added color
    # Modifications by Johan Bjäreholt (github.com/johan-bjareholt)
    ##########

    # Variables
    dir=$REPO_DIR/home                    # files will symlink to ~/
    backup=$REPO_DIR/backup               # old dotfiles backup directory

    # files="zshrc config/awesome oh-my-zsh Xdefaults vimrc xmonad"   # list of files/folders to symlink in homedir
    files=$( cd $dir && find ./ -maxdepth 1 -mindepth 1 )

    # create dotfiles_old in homedir
    # echo "Creating $backup for backup of any existing dotfiles"
    mkdir -p $backup
    # echo "...done"

    # change to the dotfiles directory
    # echo "Changing to the $dir directory"
    cd $dir
    # echo "...done"

    # move any existing dotfiles (excluding symlinks) in homedir to dotfiles_old directory, then create symlinks

    for file in $files; do
        if [ -e ~/$file ]; then
            if [ ! -h ~/$file ]; then
                echo_red "Collision: Moving existing ~/${file:2} to $backup"
                mv ~/$file $backup
            else
                echo_yellow "Symlink already existed at ~/${file:2}"
            fi
        fi
        if [ ! -h ~/$file ]; then
            echo_green "Creating symlink to ${file:2}"
            ln -si $dir/$file ~/$file
        fi
    done

    cd $REPO_DIR

    # Set certain permissions on the folders leading down to .ssh to prevent SSH issues
    chmod 744 .
    chmod 744 home
    chmod 744 home/.ssh
    chmod 600 home/.ssh/authorized_keys
}

fortunes() {
    cd $REPO_DIR/home/.fortunes
    ./generate-dat.sh 1>&/dev/null
    cd $REPO_DIR
    echo_green "Generated fortune .dat files!"
}

macos () {
    # macOS-only files that live OUTSIDE the ./home sweep (e.g. ~/Library/...).
    # Symlinks individual FILES from ./macos into ~, never whole directories —
    # we must not symlink/move something like ~/Library itself.
    if [ "$(uname)" != "Darwin" ]; then
        echo_yellow "Skipping macos section (not on macOS)"
        return
    fi
    backup=$REPO_DIR/backup
    mkdir -p "$backup"
    cd "$REPO_DIR/macos"
    for file in $(find . -type f); do
        target=~/"${file:2}"
        mkdir -p "$(dirname "$target")"
        if [ -e "$target" ] && [ ! -h "$target" ]; then
            echo_red "Collision: Moving existing $target to $backup"
            mv "$target" "$backup"
        fi
        if [ ! -h "$target" ]; then
            echo_green "Creating symlink to ${file:2}"
            ln -si "$REPO_DIR/macos/${file:2}" "$target"
        else
            echo_yellow "Symlink already existed at $target"
        fi
    done
    cd $REPO_DIR
}

agent_hooks () {
    # Per-file hook configs for agents whose config dir must not be symlinked
    # whole (it holds credentials). Codex's ~/.codex/hooks.json is local: see
    # the README (tmux agent status).
    target=~/.gemini/config/hooks.json  # Antigravity (agy) user-level hooks
    if [ -h "$target" ]; then
        echo_yellow "Symlink already existed at $target"
    elif [ -e "$target" ]; then
        echo_red "Not replacing existing $target: merge ~/.tmux/agy-hooks.json into it"
    else
        mkdir -p "$(dirname "$target")"
        echo_green "Creating symlink to $target"
        ln -s ~/.tmux/agy-hooks.json "$target"
    fi
}

echo_bold "Welcome to my dotfiles setup script!"

SECTIONS=(submodules symlinks fortunes macos agent_hooks)

for section in "${SECTIONS[@]}"; do
    ask "Would you like to setup $section?"
    if [ $? -eq 0 ]; then
        `echo $section`
    fi
done

echo_green "Done!"
