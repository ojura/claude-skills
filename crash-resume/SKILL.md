---
name: crash-resume
description: Bring back the Claude Code sessions, team leads, tmux teammates and GNOME Terminal windows and tabs that a crash ended, whether the machine froze, a suspend failed, or GNOME Shell or gnome-terminal-server crashed. A daemon with a top-bar menu keeps a receipt of the windows, tabs, sessions and swarms and restores it; without a receipt, finds what was running from transcripts and the journal. Restarts the leads as plain sessions with their team names, models and effort, resumes their teammates into tmux with agent-resume under the lead's environment, and gets each lead reading its team's mail again. Also restarts a tmux swarm that was started with the wrong environment, keeping its agents and layout. Use when the user asks to restore their Claude sessions, tabs, windows, leads or teammates after a crash.
---

# Crash resume

A crash ends the claude processes of the desktop session: sessions in terminal tabs,
team leads among them, and possibly the teammates in tmux swarms. This skill brings back
what was running: the terminal windows with their tabs, the leads, the teammates with
agent-resume (from the team-necromancy skill), and each lead reading its team's mail.

The first source is the receipt that `crash-resume-indicator.py` keeps while the desktop
runs (next section). When there is no receipt from before the crash, steps 1 to 5 find
what was running from transcripts, shell history and the journal, and restore it by hand.

A *lead* here is a session that spawned teammates. A *plain lead* runs as an ordinary
`claude --resume <uuid>`, with its team name given by the `CLAUDE_INTERNAL_ASSISTANT_TEAM_NAME`
environment variable. The user wants leads to run this way.

The scripts are in `~/.claude/skills/crash-resume/scripts/`. Shell variables do not
carry over between tool calls, so the commands below spell out that path.

## The receipt

`crash-resume-indicator.py` runs with the graphical session as the systemd user unit
`crash-resume-indicator.service`, which is in this directory. Install it with
`systemctl --user enable --now ~/.claude/skills/crash-resume/crash-resume-indicator.service`,
and read its log with `journalctl --user -u crash-resume-indicator`.

It keeps the receipt in `~/.local/state/crash-resume/receipts/current.json`: every terminal
window with its tabs in order, and for each tab its working directory and title, and what
runs in it. For a Claude Code session the receipt has its session id, team name, proxy
choice and command line; for a tab attached to a tmux swarm, the socket; for any other
command, its command line. It also has every tmux swarm server with the agent id,
transcript, team and proxy choice of the teammate in each pane. The daemon rewrites the
receipt, synced to disk, whenever something a restore uses changes, so a power loss leaves
the receipt from the last change before it. Tab titles alone refresh it every five minutes.

A receipt describes one run of gnome-terminal-server. When that server ends while the
daemon runs (a crash ends every tab at once), when every tab or every Claude Code session
in the receipt ends while the server still runs (the last window was closed), or when the
daemon starts after a reboot, a logout and new login, or a GNOME Shell crash and finds a
receipt of a server that no longer runs, it moves that receipt to `receipts/archive/`
before writing anything new; the newest 30 stay. A logout stops the daemon together with
the graphical session, before GNOME Shell's display goes away and takes the terminal
server with it; the daemon writes nothing once it is told to stop, so the receipt from
before the logout is the one archived at the next login.
A scan that finds tabs or sessions gone is written only when the next scan, three seconds
later, still finds the same server, so a crash in progress does not replace the receipt
from before it. The top-bar icon's menu shows when the current receipt was taken and offers
an archived receipt to resume: everything, one window, or one session. It offers the newest
one that holds something not running now: a teammate, or a Claude Code session with a reply
from a model in its transcript. Running means a live Claude Code process with that session id
or agent id, as `crash-inventory.py` finds it and `restore-receipt.py` skips it, wherever it
runs: a terminal tab, a tmux pane, an IDE or the background. The receipts written after a
crash hold only what was opened since, such as a session started and quit before the model
replied, so they do not push the receipt from before the crash down the list. Without such a
receipt it offers the newest.
Each entry says how many of its sessions and teammates do not run, and the other receipts
are in a submenu.

"Save a snapshot now" in the menu scans the terminals and keeps the result in
`receipts/saves/` as a save slot, and a notification says what it holds. Save slots are
not rotated: each stays until it is deleted from its entry in the "Saved snapshots"
submenu, which offers the same resume items as an archived receipt. A restore from a slot
leaves the sessions that still run alone, as every restore does, but opens the slot's
shell tabs and other tabs again.

How it ties tabs to windows and processes: gnome-terminal-server puts
`GNOME_TERMINAL_SCREEN=/org/gnome/Terminal/screen/<uuid>` into the environment of the
process it starts in each tab, so every process in a tab belongs to its tab exactly. The
terminal's GNOME Shell search provider lists every tab's uuid, windows in the order they
last had focus and each window's tabs in tab order; AT-SPI gives each window's tab count
and tells the daemon when a window gets focus, which is when GTK moves it to the front of
that order. The daemon reads AT-SPI through `cdp-daemon/atspi_bus.py`, which contacts
only the terminal server's application: libatspi would ask every application on the
desktop for its accessibility cache, and GNOME Shell can crash while it answers. Windows
that existed before the daemon started and have not had focus since are in an order the
daemon has not seen: with two or more of them holding different numbers of tabs, the
receipt says "window grouping not determinable" (the menu shows it) and keeps every tab
in order, but where one of those windows ends is a guess until each of them, or all but
one, has had focus once. The search provider exists only while
`gsettings get org.gnome.Terminal.Legacy.Settings shell-integration-enabled` is true.

To restore from the receipt:

1. Check that the receipt covers the crash. `restore-receipt.py` takes an archived receipt
   from `ls -t ~/.local/state/crash-resume/receipts/archive/`. Its `taken_at` is the last
   change before the crash, `archived_at` when the daemon kept it, and `archive_reason`
   "the terminal server ended", "the daemon started and its terminal server no longer
   ran", or that every tab or every Claude Code session ended while the server ran. When
   the daemon was not running before the crash (its journal shows when it ran), the
   receipt is older than the crash; go to step 1 below. It also takes a save slot from
   `receipts/saves/`, which has `saved_at`, the time it was saved, instead of the
   archive fields.
2. `~/.claude/skills/crash-resume/scripts/restore-receipt.py <receipt> --dry-run` prints the
   tabs it would open, the agent-resume commands it would run, and the teammates it would
   leave alone because they run already or their lead does not. It asks agent-resume's own
   dry run about each teammate, as a restore does, which takes seconds per teammate. Agree
   with the user on what comes back, as in step 1.4 below.
3. Run it from the menu, or `restore-receipt.py <receipt>` with `--window N` (the window's
   number in the receipt, from 1) or `--session <uuid>`, each repeatable. From the menu, its
   log and a JSON summary go to `~/.local/state/crash-resume/restores/`, and a notification
   shows the result. When the leads run again but their teammates do not,
   `--teammates-only` (in the menu, "Resume only the teammates") resumes the teammates
   without opening tabs and reports the server each swarm runs on now.
4. Its report lists the leads that need a teammate spawn before they read their team's
   mail (step 4 below), teammates it did not resume with the reason, and notes, such as a
   lead that ran without `CLAUDE_INTERNAL_ASSISTANT_TEAM_NAME` after a resume: its process
   did not show its old team name, and step 2 below finds it.

What `restore-receipt.py` does, following steps 2 to 5 below:

- It opens each window with its tabs in their order over D-Bus (`tab-in-window.py`'s
  `create_tab`): the first tab opens the window and every further tab goes into the window
  that holds the first one. The most recently focused window opens last, so it ends up in
  front, and each window selects the tab it had selected.
- A tab gets the terminal server's environment, which every new tab starts from, and runs
  its command from an interactive zsh, `zsh -i -c`, which reads `~/.zshrc` first, as in a
  new tab. That gives a lead the user's shell environment without a claude process to copy
  it from, as after a reboot, and without the restoring program's own environment.
- A lead runs through `restore-tab.sh` with its team name and proxy choice, the model and
  effort that `crash-inventory.py --sessions --json` reads from its transcript, the flags
  of its old command line that agent-resume forwards to a resumed session, and its launch
  directory. A session that runs already is left alone and its tab is not opened.
- Before it opens a tab, it records the teammates it brings back in
  `~/.local/state/crash-resume/pending-teammates.json`, each with the receipt that lists it.
  Every receipt the daemon writes keeps those of them that do not run, as that receipt
  records them, until they run again. A crash during a restore therefore leaves a receipt
  that still lists the teammates: the receipt of the reopened tabs lists the swarm tabs, but
  the swarm servers do not run yet. When a receipt has a tab attached to a swarm that it
  does not list, the restore says so and names the newest receipt that lists it.
- A lead counts as started once its session runs. Its tab's process can take seconds to
  appear when many tabs open at once; only a tab that closes, or that is back at an
  interactive shell because `restore-tab.sh` refused, counts as not started.
- Teammates come back one at a time with agent-resume after their leads run, each with a
  dry run first and with `--model` or `--effort` where the dry run's command differs from
  the transcript. A teammate is left alone when its lead is in the receipt but did not
  start; a teammate of a team without a lead in the receipt starts with `--caller-env`,
  through `with-proxy.sh` when it used the proxy. A teammate that runs already keeps
  running. When its team config lacks its entry or its inbox, its lead's messages do not
  reach it, and the restore runs agent-resume for it once more, which writes both without
  restarting it; the report lists those teammates.
- A tab attached to a swarm runs `swarm-attach.sh`, which waits for the restore to name the
  server agent-resume put the swarm on, or the surviving server, and attaches to it.
- A tab that ran another command opens with that command typed at the prompt, ready to run
  with Enter (`prefill-shell.sh`). A shell tab opens in its working directory.

## What a crash leaves behind

- A claude process appends `cost-state` records to its transcript
  (`~/.claude/projects/<project>/<uuid>.jsonl`) when it exits normally, and also when a
  resume starts. After a crash that ends processes through their exit path, such as a
  GNOME Shell crash, the transcripts last modified around the crash time belong to the
  processes that were running. A freeze or a failed suspend ends them without that
  record, and a transcript can end in NUL bytes: writes that did not reach the disk.
  Leave transcripts as they are.
- A live lead or plain session touches its transcript about once an hour while the
  machine is awake, without adding records, so a transcript's modification time is not
  the time of its last record. An idle teammate is not touched this way.
- What survives depends on the crash. When gnome-terminal-server crashes, the tabs end
  and the tmux swarm servers keep running, because they are children of the systemd user
  manager. When GNOME Shell crashed and the login session ended, the swarm panes ended
  together with the tabs.
- `~/.claude/sessions/<pid>.json` holds entries for live processes only; teammates have
  only a `.key` file there.
- After a lead restarts, its team's `~/.claude/teams/<team>/config.json` lists only the
  lead. The teammates' transcripts still name their team in their `teamName` and
  `agentName` fields. The task lists under `~/.claude/tasks/session-<team>` survive.
- zsh here writes a shell's history when the shell exits, so a launch typed in a shell
  that a freeze killed is missing from `~/.zsh_history`. A history entry with a 0s
  duration is a command that was still running when its shell exited, or that took under
  a second.
- `startTime` plus `totalDuration` in `cost-state` is not an exit time: `startTime` stays
  the same across resumes. Transcript timestamps are UTC.

## 1. Find what was running, and what still runs

Without a receipt from before the crash, run the inventory before resuming anything: a session resumed since the crash has a new
modification time and drops out of the time-based selections.

1. Find the crash time:
   `journalctl -o short-iso --since '<day>' | grep -iE 'gnome-shell.*crashed|gnome-terminal-server.service: Main process exited|systemd-oomd.*Killed|core-dump|Removed session'`.
   For a freeze or a failed suspend, `journalctl --list-boots` gives the index of the boot
   that ended in it, and `journalctl -b <index> -n 20` shows how it ended. Its first
   entry is the boot's oldest entry that journald kept: on a boot that ran for days,
   the start can already be deleted, and so can the scope records of everything started
   then.
2. Run the inventory. It only reads.
   - First, everything since the last restore:
     `~/.claude/skills/crash-resume/scripts/crash-inventory.py --since "<time of the last line in ~/.local/state/crash-resume/launches.log>" --until "<crash time>"`.
     Every process that was running at the crash came back in that restore or was
     started after it, and a start writes to the transcript, so this list holds every
     candidate, whatever the journal kept. Sessions with an earlier modification time
     that the restore brought back show up too, because the restore wrote to them.
     Without a launch log, use the start of the boot (`uptime -s` on the crashed boot is
     gone, so take the earliest `Started` scope or login in its journal, or ask). The
     candidates that end in `cost-state` either exited or were resumed and stayed idle;
     the methods below and the user tell them apart.
   - After a crash with a time:
     `~/.claude/skills/crash-resume/scripts/crash-inventory.py --at "YYYY-MM-DD HH:MM:SS"`
     (local time) lists the transcripts last modified from a minute before to three
     minutes after it, leaving out sessions that started after it.
   - After a freeze, a failed suspend or a battery that died during suspend:
     `~/.claude/skills/crash-resume/scripts/crash-inventory.py --boot <index>` lists every
     transcript modified during that boot. Those that end without an exit record were
     cut off. Those that end in `cost-state` either exited or were resumed and stayed idle
     until the end. To tell which were running:
     - Find when the machine was last awake:
       `journalctl -b <index> -o short-iso | grep -E 'PM: suspend (entry|exit)|Lid (closed|opened)'`.
       Leads and plain sessions that were running touched their transcripts during the
       last hour of awake time, which can lie before a long sleep, so they appear in
       `crash-inventory.py --at "<last suspend entry>" --before <seconds>` with `--before`
       reaching back over the sleeps to cover that hour, run before anything is resumed.
     - Idle teammates are not touched. For them, look for tmux panes that started and
       never stopped: `journalctl --user -b <index> -o short-iso | grep -E 'Started tmux-spawn'`,
       compared with the scopes that report "Consumed" or "Deactivated". Count only scopes
       logged by the systemd user manager that ran at the end of the boot (the PID in
       `systemd[<pid>]` on the last lines): when a terminal server or the user manager
       crashed earlier in the boot, the stops of its scopes were never logged. A pane that
       started within a second of a teammate's last modification (its resume) and never
       stopped was running it.
   - `~/.claude/skills/crash-resume/scripts/crash-inventory.py --sessions <uuid or prefix>...`
     inspects given sessions, including ones already resumed. With `--json` it prints one
     object per session (role, running PID, model, effort, launch directory and the rest of
     the table), without the evidence for a lead's team name; `restore-receipt.py` reads it.

   It starts with one line per session: its role, the PID that runs it now, last
   modification, how its transcript ends, model, effort, entrypoint, launch directory and
   title. Details per session follow: whether a process runs it now (RUNNING NOW, from
   the registry and from `--resume <uuid>` or `--agent-id <name>@<team>` in process
   command lines), lead or plain session versus teammate (a teammate's first message is a
   `<teammate-message>`), reply and API-error counts, the time of the latest process's
   first record, the shell history lines and `restore-tab.sh` launch-log lines that
   resume it, and for a lead the evidence for its team name. A *converted teammate* is a
   side transcript that `agent-resume --promote` turned into a teammate: it starts with an
   ordinary message, so only its `agentName` and `teamName` show what it runs as. It comes
   back with agent-resume, like any teammate.
3. List the tmux swarm servers that survived: `ls /tmp/tmux-$UID/ | grep claude-swarm`,
   then `tmux -L <socket> list-panes -a -F '#{pane_id} #{pane_pid}'` for each, and the
   agent of each pane from `--agent-id` or `--resume` in `/proc/<pane_pid>/cmdline`. Leave
   survivors running: the restored lead takes their team name, and the attach tab goes
   to the surviving server.
4. Agree with the user on which sessions come back. Sessions the user had closed stay
   closed. Ask about sessions with an entrypoint other than `cli` (`sdk-cli` is
   `claude -p`), teammates that replied only with API errors, and no-op teammates that a
   lead spawned only to start reading its mail.

## 2. Work out how each lead was launched

- **Team name.** The lead has to run as the team name its teammates carry in their
  `teamName` field; for a lead with teammates that is the strongest evidence. To find it:
  1. The `CLAUDE_INTERNAL_ASSISTANT_TEAM_NAME` value of the last launch. The inventory
     prints the history lines that resume the session by uuid or by title, and before
     each one the `export`, `unset` and `source` lines for that variable and the proxy
     that came before it, possibly in the same shell, and the `restore-tab.sh` launch log.
     A resume chosen in the picker does not name the session.
  2. A session that was never resumed runs as `session-<first 8 hex digits of its uuid>`.
     The inventory shows whether that task list exists.
  3. A resumed session started without the variable gets a new random team name in each
     process. Take the task list that the inventory matches to the session's task calls
     and task reminders, and the teams it spawned into. Both cover every process of the
     transcript; the inventory prints the latest spawn per team, the latest match per
     task list, and the latest process's first record, and the team in use at the crash
     is the one with activity after that first record.
- **Model and effort**: the inventory's "model now" and "effort". The model comes from
  the latest of the last reply, a `model` attachment (which keeps variants such as
  `[1m]` when the reply names the same model without it), and a confirmed `/model`
  command. When the inventory says the model came from the picker, ask. When the effort
  is "none recorded" or `auto`, leave out `--effort`.
- **Launch directory**: the inventory's launch directory, the first working directory in
  the transcript.
- **Other flags**: from the launch command in the history.
- **Proxy**: sessions on GPT models run through CLIProxyAPI. The `source proxy-codex.sh`
  lines before a launch show whether its shell had the proxy; for a Claude model that ran
  through the proxy, ask.

## 3. Start the leads

- Start every lead as a plain lead. Do not give it the teammate identity that agent-resume
  builds when it resumes a lead (`--agent-id team-lead@...`, `--agent-name`,
  `--team-name`, `--parent-session-id`).
- Start it with the launch environment of a claude process that the user started from a
  shell, through `env-of-claude.sh <pid>`: the user's shell environment, with
  `~/.zshrc`'s exports and unsets. Use `$CLAUDE_PID`, the restoring agent's own process,
  unless that process runs through the proxy; then take the PID of a claude process
  started without it, because `restore-tab.sh` refuses `direct` tabs that inherit
  `ANTHROPIC_BASE_URL`. The environment of the agent's own tool calls is wrong: it adds
  `CLAUDECODE`, `CLAUDE_CODE_SESSION_ID`, `CLAUDE_PID`, `CLAUDE_CODE_CHILD_SESSION`, the
  messaging variables and others, and gnome-terminal passes the caller's environment to
  its tabs. `systemctl --user show-environment` is wrong too: it lacks every `~/.zshrc`
  export, among them `CLAUDE_CODE_GB_DISK_CACHE_WHEN_TELEMETRY_OFF`, which Claude Code
  reads only from the launch environment. `env-of-claude.sh` refuses a process that is
  not claude or that a tool call or a teammate launch started, and drops `TMUX` and
  `TMUX_PANE`. The script delegates these checks and reads to agent-resume's
  `--env-of` mode.
- Right before the launch, list the running claude processes and the registry again
  (`pgrep -ax claude`, `~/.claude/sessions/*.json`): the user may have resumed or started
  sessions while the restore was being prepared.
- Open all the leads with one gnome-terminal call; a separate call opens a new window or
  puts its tab in whichever window was last active. Run it with the Bash tool's
  background option, because the client can stay alive after it has created every tab:

  ```bash
  busctl --user tree org.gnome.Terminal | grep -o 'window/[0-9]*'   # windows before, in its own call
  ~/.claude/skills/crash-resume/scripts/env-of-claude.sh "$CLAUDE_PID" gnome-terminal --window \
    --working-directory=<launch directory> --title="<title>" \
      -e "/home/<user>/.claude/skills/crash-resume/scripts/restore-tab.sh session-<team> proxy --model <model> --effort <effort> --resume <uuid>" \
    --tab --working-directory=<launch directory> --title="<title>" \
      -e "/home/<user>/.claude/skills/crash-resume/scripts/restore-tab.sh session-<team> direct --model <model> --resume <uuid>"
  ```

  Inside an `-e` string, write absolute paths: gnome-terminal splits the string into
  words without expanding `~` or variables. Put the team name in `restore-tab.sh`'s
  argument: an `-e` string containing `VAR=value` makes GNOME Terminal 3.52 refuse the
  whole call with "Can only use --wait once". A title containing `"` needs escaping.
- When `busctl` shows the new window, check for a client that stays:
  `pgrep -f '^/usr/bin/gnome-terminal.real'`, then `ps -o pid,args -p <pid>`, and stop
  it by that PID. `/usr/bin/gnome-terminal` is a Python wrapper around
  `gnome-terminal.real` and exits with it. The tabs belong to gnome-terminal-server and
  stay open.
- `restore-tab.sh <team> <proxy|direct> <claude args>` sets the team variable, sources
  `~/.local/bin/proxy-codex.sh` for `proxy`, and refuses to start claude when the proxy
  does not come up or when `direct` was asked for and `ANTHROPIC_BASE_URL` came with the
  environment. It records the launch in `~/.local/state/crash-resume/launches.log`, and
  when claude exits it unsets the team variable, prints the command to run it again and
  leaves an interactive shell in the tab.
- Check each lead's `/proc/<pid>/environ`: the team variable, `ANTHROPIC_BASE_URL` for
  proxy leads and its absence for direct ones, the `~/.zshrc` exports, and the absence of
  `CLAUDECODE`, `CLAUDE_PID` and `CLAUDE_CODE_SESSION_ID`.

## 4. Get each lead reading its team's mail

A plain lead reads its team's mail only after it has spawned a teammate in the current
process. Ask the user to have each lead with teammates spawn a teammate once, for example
a no-op Haiku teammate, before the teammates are resumed: the spawn also records the team
the lead runs as, which agent-resume uses when it resumes the teammates.

Then check `agent-resume --doctor session-<team>`: its "runs as" line should name the
team, and the verdict should be UNKNOWABLE. That is the best result a plain lead gets,
because the doctor reports CONNECTED only for a lead with its team on its command line
(recorded as a defect in team-necromancy's TODO.md). Before the spawn the verdict is
SEVERED. Two of the doctor's remedies conflict with running leads as plain leads; leave
both out: resuming the lead under the team-lead identity (worded as "resume the lead
under its own identity" or as `agent-resume team-lead@<team>`), and the whole-team run
`agent-resume session-<team>`, which brings the lead back under that identity too.

## 5. Resume the teammates

- Resume one teammate at a time. agent-resume reads its live lead's launch
  environment through Resolver:

  ```bash
  agent-resume <name>@session-<team> --no-attach --dry-run
  agent-resume <name>@session-<team> --no-attach [--model <m>] [--effort <e>]
  ```

  agent-resume picks the model from its own sources (the roster, the spawn record, the
  transcript) and can leave out the effort. Compare the dry run's command with the
  inventory's model and effort, and pass `--model` or `--effort` where they differ; an
  explicit flag replaces the derived one. The dry run's `socket` line names the tmux
  server the teammate will run in.
- agent-resume starts a new tmux server with the selected environment and applies
  that environment to each resumed pane, including panes on an existing server.
  The launch report names the source and variable count. Existing panes keep their
  environments; resuming another member does not repair a running member's values.
- A teammate with a lead that is not coming back (a converted teammate often has one) has
  a lead environment that cannot be read. Use the restoring agent's own, and for a GPT model put
  `with-proxy.sh` in front of agent-resume, which sources the proxy script first:
  `~/.claude/skills/crash-resume/scripts/env-of-claude.sh "$CLAUDE_PID" ~/.claude/skills/crash-resume/scripts/with-proxy.sh agent-resume <name>@<team> --caller-env --no-attach`.
  `--caller-env` preserves the proxy values that the wrapper supplied instead of
  replacing them with the restoring Claude process's launch values.
  agent-resume then starts the team's own server, `claude-swarm-<team>`. Such a teammate
  does not need a lead spawn first.
- Resume by agent id rather than with `--team`: `--team` resumes the members and then the
  lead under the team-lead identity unless `--no-lead` is given, and after a restart, when
  `config.json` lists only the lead, it needs `--all`, which also brings back every former
  member.
- Add a tab attached to each swarm to the leads' window:

  ```bash
  ~/.claude/skills/crash-resume/scripts/env-of-claude.sh "$CLAUDE_PID" python3 -I \
    ~/.claude/skills/crash-resume/scripts/tab-in-window.py <window> /tmp tmux -L claude-swarm-<lead pid> attach
  ```

## Restarting a tmux swarm with a different environment

A swarm server keeps the environment it was started with, and every teammate added to it
later gets that environment too. To restart it with the lead's environment and keep its
agents and layout:

1. Record the layout and the agent in each pane:
   `tmux -L <socket> list-windows -F '#{window_layout}'` and
   `tmux -L <socket> list-panes -F '#{pane_index} #{pane_id} #{pane_pid}'`, with the
   agent id and uuid from each pane process's command line. Take each agent's current
   model and effort from
   `~/.claude/skills/crash-resume/scripts/crash-inventory.py --sessions <uuid>...`.
2. Check that every agent is idle: `tmux -L <socket> capture-pane -p -t <pane>` does not
   show "esc to interrupt", its transcript's last turn has ended, and its inbox under
   `~/.claude/teams/<team>/inboxes/` holds only read messages. Wait or ask when one is busy.
3. Stop each agent with `agent-resume <name>@<team> --stop -y`. The server exits with its
   last pane, and its attach tab closes.
4. Resume the agents as in step 5, in the recorded pane order, with their current models
   and effort, and add the attach tab again.
5. Put the panes back in order with `tmux -L <socket> swap-pane -d -s <pane> -t <pane>`,
   and once the attach tab's client is attached, apply the layout with
   `tmux -L <socket> select-layout -t claude-swarm:0 '<layout>'`. The window takes the
   client's size, and the layout string carries the size it was recorded at.

## Rules

- Before stopping or restarting a session or teammate, check that it is idle (its status
  in `~/.claude/sessions/` where it has an entry, the end of its transcript, its pane, its
  unread mail), in the same command as the stop.
- Ask before stopping or restarting anything the user did not ask to restart.
- Claude Code's dangerous-removal check refuses a Bash command it cannot parse, with "This
  command could not be checked for dangerous rm operations". `zsh -c '...'` strings and
  zsh parameter flags such as `${(j:,:)name}` trigger it; put such commands in a script
  file and run that.
