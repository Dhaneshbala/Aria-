"""Static shell-completion scripts for the ``aria`` CLI.

Completions are intentionally dependency-free (no argcomplete) so they work
in the same checkout or symlinked launcher as the CLI. The command list is
kept small and explicit; update it when a subcommand is added.
"""

from __future__ import annotations

COMMANDS = (
    "ask",
    "chat",
    "doctor",
    "login",
    "logout",
    "whoami",
    "unlock",
    "computer",
    "run",
    "completion",
)

GLOBAL_OPTIONS = (
    "--base-url",
    "--token",
    "--agent-token",
    "--json",
    "--no-color",
    "--debug",
    "--help",
    "--version",
)

MODE_OPTIONS = ("normal", "think", "fast", "socratic", "hype")
SHELLS = ("bash", "zsh", "fish")

_BASH = """# ARIA bash completion
_aria_complete() {
    local cur
    COMPREPLY=()
    cur="${COMP_WORDS[COMP_CWORD]}"

    if (( COMP_CWORD == 1 )); then
        COMPREPLY=( $(compgen -W "__COMMANDS__ __GLOBAL__" -- "$cur") )
        return 0
    fi

    case "${COMP_WORDS[1]}" in
        computer)
            COMPREPLY=( $(compgen -W "status grant revoke __GLOBAL__" -- "$cur") )
            ;;
        completion)
            COMPREPLY=( $(compgen -W "__SHELLS__" -- "$cur") )
            ;;
        ask|chat)
            COMPREPLY=( $(compgen -W "--mode __MODES__ --conversation --temp --verbose __GLOBAL__" -- "$cur") )
            ;;
        login|unlock)
            COMPREPLY=( $(compgen -W "--username --password-stdin __GLOBAL__" -- "$cur") )
            ;;
        run)
            COMPREPLY=( $(compgen -W "--cwd --timeout __GLOBAL__" -- "$cur") )
            ;;
        *)
            COMPREPLY=( $(compgen -W "__GLOBAL__" -- "$cur") )
            ;;
    esac
}
complete -F _aria_complete aria
"""

_ZSH = """#compdef aria
# ARIA zsh completion
_aria() {
    local -a commands
    commands=(
        'ask:ask one question and stream the answer'
        'chat:interactive chat with conversation continuity'
        'doctor:check backend, Ollama, models and computer grants'
        'login:sign in and store a session token'
        'logout:revoke the session and delete the stored token'
        'whoami:show the signed-in account'
        'unlock:re-enter your password for admin actions'
        'computer:inspect or change computer-access grants'
        'run:run an allowlisted command through the agent terminal'
        'completion:print a shell completion script'
    )
    _arguments -C \\
        '1:command:->command' \\
        '*::arg:->args' \\
        '--base-url[backend origin]:url:' \\
        '--token[bearer token]:token:' \\
        '--agent-token[agent token]:token:' \\
        '--json[machine-readable output]' \\
        '--no-color[disable colour]' \\
        '--debug[show tracebacks]' \\
        '--help[show help]' \\
        '--version[show version]'

    case $state in
        command)
            _describe -t commands 'aria command' commands
            ;;
        args)
            case $words[1] in
                computer) _values 'computer action' status grant revoke ;;
                completion) _values 'shell' __SHELLS__ ;;
                ask|chat) _values 'mode' __MODES__ ;;
            esac
            ;;
    esac
}
_aria "$@"
"""

_FISH_DESCRIPTIONS = {
    "ask": "ask one question and stream the answer",
    "chat": "interactive chat with conversation continuity",
    "doctor": "check backend, Ollama, models and computer grants",
    "login": "sign in and store a session token",
    "logout": "revoke the session and delete the stored token",
    "whoami": "show the signed-in account",
    "unlock": "re-enter your password for admin actions",
    "computer": "inspect or change computer-access grants",
    "run": "run an allowlisted command through the agent terminal",
    "completion": "print a shell completion script",
}


def bash_script() -> str:
    return (
        _BASH.replace("__COMMANDS__", " ".join(COMMANDS))
        .replace("__GLOBAL__", " ".join(GLOBAL_OPTIONS))
        .replace("__SHELLS__", " ".join(SHELLS))
        .replace("__MODES__", " ".join(MODE_OPTIONS))
    )


def zsh_script() -> str:
    return _ZSH.replace("__SHELLS__", " ".join(SHELLS)).replace(
        "__MODES__", " ".join(MODE_OPTIONS)
    )


def fish_script() -> str:
    lines = [
        "# ARIA fish completion",
        "complete -c aria -f",
    ]
    for command in COMMANDS:
        desc = _FISH_DESCRIPTIONS[command].replace("'", "\\'")
        lines.append(
            f"complete -c aria -n '__fish_use_subcommand' -a '{command}' -d '{desc}'"
        )
    lines.extend(
        [
            "complete -c aria -n '__fish_seen_subcommand_from computer' -a 'status grant revoke'",
            f"complete -c aria -n '__fish_seen_subcommand_from completion' -a '{' '.join(SHELLS)}'",
            f"complete -c aria -n '__fish_seen_subcommand_from ask chat' -l mode -a '{' '.join(MODE_OPTIONS)}'",
            "complete -c aria -n '__fish_seen_subcommand_from ask chat' -l conversation -r",
            "complete -c aria -n '__fish_seen_subcommand_from login unlock' -l username -r",
            "complete -c aria -n '__fish_seen_subcommand_from login unlock' -l password-stdin",
            "complete -c aria -n '__fish_seen_subcommand_from run' -l cwd -r",
            "complete -c aria -n '__fish_seen_subcommand_from run' -l timeout -r",
            "complete -c aria -l base-url -r",
            "complete -c aria -l token -r",
            "complete -c aria -l agent-token -r",
            "complete -c aria -l json",
            "complete -c aria -l no-color",
            "complete -c aria -l debug",
            "complete -c aria -l help",
            "complete -c aria -l version",
        ]
    )
    return "\n".join(lines) + "\n"


def completion_script(shell: str) -> str:
    """Return the completion script for bash, zsh or fish."""
    normalized = (shell or "").strip().lower()
    builders = {
        "bash": bash_script,
        "zsh": zsh_script,
        "fish": fish_script,
    }
    if normalized not in builders:
        raise ValueError(f"unsupported shell: {shell!r}")
    return builders[normalized]()
