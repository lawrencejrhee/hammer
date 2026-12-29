# SledgeHammer

SledgeHammer is Hammer plus a server that runs your flow for you. You type
`sledgehammer par`, and it runs synthesis and place and route in the right
order. It skips stages that have not changed, takes finished results from a
cache, and continues a stage that crashed instead of starting it over. Your
hooks and plugins stay as they are, and one line in your config changes.

The server is a program called Airflow. It keeps its records in a database called
Postgres. Setup installs both, and you do not need to know either.

This page is all of SledgeHammer's documentation. You can read it in less than 20
minutes. Hammer itself (configs, hooks, plugins) is described in
[its own manual](https://hammer-vlsi.readthedocs.io).

1. [On one page](#on-one-page)
2. [Install](#install)
3. [The server](#the-server)
4. [Run a design](#run-a-design)
5. [What runs again](#what-runs-again)
6. [Work with others](#work-with-others)
7. [Databases and passwords](#databases-and-passwords)
8. [Settings](#settings)
9. [When something goes wrong](#when-something-goes-wrong)

## On one page

```bash
# Once, in your project folder (in Chipyard: vlsi/)
git clone https://github.com/lawrencejrhee/hammer.git hammer
./hammer/scripts/uv_setup.sh              # on Ubuntu or with conda: see Install

# Start the server, inside tmux
tmux new -s sledge
# First load your tools, as for plain Hammer (in Chipyard: source ../env.sh)
source hammer/venv.sh                     # asks for your passphrase
sledgehammer                              # starts the server
# Press Ctrl-b, let go, then press d: you leave tmux, and the server keeps running

# Run your design, in another terminal
source hammer/venv.sh
cd <Makefile folder>                      # in Chipyard you are there already
mode set sledgehammer
sledgehammer buildfile CONFIG=MyConfig    # the variables you would give make
sledgehammer par                          # syn, then par
```

The first time, `mode set` may say `Run buildfile first`. Then type the
`buildfile` line, `mode set sledgehammer`, and the `buildfile` line again.

Type `source hammer/venv.sh` in every new terminal, from the folder that holds
`hammer/`. It gives you the `sledgehammer`, `mode` and `studio` commands and asks
for your passphrase once. Use the `hammer/` of the project you are working in:
sourcing another one switches the terminal to it. In a Chipyard shell, source
Chipyard's `env.sh` first and `venv.sh` last.

## Install

Clone into a folder named `hammer`, next to your `hammer-*-plugin` folders if you
have any: SkyWater 130 and all tools except Calibre need none. In Chipyard that is
`vlsi/hammer`. If the plugins are git submodules, fetch them first (`git submodule
update --init <plugin>`). Setup installs every plugin next to `hammer/`, and it
skips an empty folder without telling you.

There are two ways to install. Both give the same result, and both need `conda`
or `micromamba` on your PATH to fetch Postgres. An installed Postgres works too,
if `initdb` is on your PATH.

**Red Hat, Rocky, Alma and the BWRC servers:**

```bash
./hammer/scripts/uv_setup.sh
```

It brings its own Python and needs no root.

**Everything else (Ubuntu, Debian, WSL), or if your plugins are installed in a
conda environment:** use that environment, or make a new one. Do it in a new
terminal: where another project's `venv.sh` is sourced, these commands can change
that project instead.

```bash
conda create -n sledge python=3.11 && conda activate sledge
pip install -e hammer
sledgehammer setup
```

At the end, setup asks three things:

1. *Set up a local Postgres?* Press Enter. This database holds the run history
   and the cached results. It is your own, runs without root, and lives in
   `~/.sledgehammer/postgres`. If this step fails, press Ctrl-C, fix what it
   names, and run setup again.
2. *Set up Postgres secrets?* Press Enter.
3. *Choose a passphrase.* You type it each time you source `venv.sh`, so pick
   one you will remember.

One cached result can take about 1 GB. If your home folder is small, put the
database somewhere else: write `SLEDGE_PG_DIR=/scratch/$USER/postgres` in front
of the setup command. Do the same for each new `hammer/` folder that you set up.

**To update,** stop the server and run `git -C hammer pull`. Then run the same
setup again and start the server. For each design, delete `hammer.d` in its build
folder and run `buildfile` again. Your secrets, database and settings stay.
Stages may run once more after an update, because SledgeHammer's own code counts
as an input.

**To replace an old `hammer/` folder,** stop the server and rename the folder. Do
not delete it yet: it can hold work you have not committed, and its hidden
`.sledgehammer/` folder holds your secrets.

```bash
mv hammer hammer-old
git clone https://github.com/lawrencejrhee/hammer.git hammer
cp -a hammer-old/.sledgehammer hammer/    # if it exists; do this before setup
```

Then open a new terminal and run setup there. After that, source `hammer/venv.sh`
and run `sledgehammer buildfile` once for each design.

Do not move, rename or copy a project folder afterwards: the install and the build
folders contain its path, and a copy can go on reading the RTL of the original. If
you must, delete `hammer/.venv`, the build folders and all else that your Makefile
generates. Then, in a new terminal, run setup (with conda, `pip install -e hammer`
first) and `buildfile` again. The cache brings syn and par back.

Do not run `uv sync` by hand in `hammer/`: it removes Airflow. Setup puts it back.

## The server

`sledgehammer` starts the server and stays in that terminal. Stages run only
while the server is up.

- **Start it inside `tmux`.** If the terminal closes or your SSH connection
  drops, the server stops, and the stage it is running stops too. `tmux attach
  -t sledge` brings you back to it.
- **Stop it with Ctrl-C.** This also ends the running stage.
- **Start it from a shell where your tools work.** Stages use the server's
  environment (Genus, Innovus, licenses), not the one of the terminal where you
  type `sledgehammer syn`.
- **To restart it with new settings,** such as another password or database, press
  Ctrl-C, type `source hammer/venv.sh` again, then `sledgehammer`. After a change
  to your tools' environment, type `exit` instead, which closes `tmux`, and start
  it from a new terminal: the old shell keeps the old values.
- **Run one server at a time.** All your `hammer/` folders share one local
  database.
- **After a reboot,** start it again. It starts your local Postgres too.

You do not need the web page, but it shows every run and its logs. It listens
only on the server's own machine. From your laptop, open a tunnel, then go to
`http://localhost:8081`:

```bash
ssh -L 8081:localhost:8081 <the host you ssh to>
```

The server prints this line with the right port when it starts. Your login is
your username, and the password is in
`hammer/.sledgehammer/airflow-ui-password.json`.

There are two sizes. `sledgehammer lite` runs two stages at once and fits a small
machine. New installs start this one. `sledgehammer full` runs up to 30 at once
and shows the log of a stage while it is still running.

## Run a design

### Set it up once

Go to the folder with your project's Makefile. If you have no project yet, try
`hammer/e2e`: it has small SkyWater 130 designs, one with an SRAM, and its
[README](e2e/README.md) explains the variables. Results go to another folder, the
build folder, for example `build/gcd`. Make calls it `OBJ_DIR`.

`mode set sledgehammer` changes one line in your project config,
`vlsi.core.build_system`. Stages you finished with plain Hammer run once more,
because SledgeHammer has no record of them. `mode set hammer` changes the line
back: `make syn`, `make par`, no server, no cache. `mode` alone tells you which
one it is now.

In sledgehammer mode, do not type `make par` and the like. Make sees no edited
hook, SDC or library, does not use the cache, and does not notice a run of the
server in the same build folder.

`sledgehammer buildfile` runs `make buildfile` and registers your design with
the server. Messages and the web page call a registered design a DAG, and name it
after the path of its build folder. Give `buildfile` the same variables you would
give make. Run it again when:

- your Makefile generates the RTL, as in Chipyard after a Chisel change
- you add, remove or rename a config file, or change the module hierarchy. Delete
  `hammer.d` in the build folder first, or make sees nothing new.

Changing a value in a config, or editing RTL that is already listed, needs no
`buildfile`. SRAMs are the exception: after a change to their list, or to the
folder of their macros, delete `sram_generator-output.json` in the build folder
and run `buildfile`. Until then every stage keeps the old SRAMs. Another exception
is `power.inputs.activity_from` ([Faster power runs](#faster-power-runs)).

### Run stages

```bash
sledgehammer syn
sledgehammer par
sledgehammer drc lvs          # both, side by side
```

The stages are `sim-rtl`, `power-rtl`, `syn`, `sim-syn`, `timing-syn`,
`formal-syn`, `power-syn`, `par`, `sim-par`, `timing-par`, `formal-par`,
`power-par`, `drc`, `lvs` and `pcb`.

A stage brings in the stages before it. `sledgehammer drc` checks syn and par
first, and runs them if something they depend on changed. That can take hours.
`power-par` also runs `sim-par`, so it needs your testbench.

The server reads only the config files that `buildfile` reads. If your Makefile
adds others for a simulation or a power stage, as `hammer/e2e` does, list them in
`vlsi.core.stage_configs` ([Settings](#settings)).

The command prints the state of each stage until the run ends. Ctrl-C only stops
watching: the run goes on. Use these to look at a run or to end it:

```bash
sledgehammer status           # the latest run of each design
sledgehammer runs             # recent runs
sledgehammer cancel           # stop the run in this build folder
```

If you are outside the project folder, or it has several designs, add `-t <build
folder>` to a stage command. The end of the path is enough: `-t gcd`, or `-t
build-sky130/gcd` if you also have a `build-asap7/gcd`.

In a hierarchical design, name one block with `sledgehammer par-<module>`.
Without a module, the stage runs for every block.

### Look at the results

Results are in the build folder: `syn-rundir`, `par-rundir`, `drc-rundir` and so
on. In a hierarchical design they are `syn-<module>`, `par-<module>` and so on.

**A stage that succeeded is not yet a clean chip: read its report.** `drc` also
succeeds when the layout breaks rules, and a simulation when your test bench only
prints that a test failed. `lvs` fails on a mismatch with Calibre and Pegasus, but
not with ICV and Netgen. Without `vlsi.core.drc_tool` or `vlsi.core.lvs_tool` in
your config, that stage checks nothing and succeeds.

When a stage fails, `sledgehammer status` shows which one. The reason is in one of
two places:

- the tool's own log, such as `syn-rundir/genus.log` or `par-rundir/innovus.log`.
  After a rerun, open the newest one, such as `genus.log1`.
- the stage's log on the web page, also kept under `hammer/logs/`

### Faster power runs

`power-par` first simulates the finished netlist, which is slow, and then Voltus
does four kinds of analysis. If you only want the average power of what `sim-rtl`
simulates, put this in the config that all stages get. Then, and also when you take
it out again, delete `hammer.d` in the build folder and run `buildfile`:

```yaml
power.inputs.activity_from: "rtl"        # power-syn and power-par use sim-rtl
power.voltus.analyses: ["average"]
sim.inputs.saif.mode: "full"
```

On a RISC-V CPU, a program of 29 million cycles then took 7 minutes instead of 8
hours. This power is an estimate: `sim-rtl` has no gates, so Voltus works out how
often each gate toggles. On 18 designs, the power after layout was off by 7% on
average and by 26% at most. Measure one short program the slow way too, to see how
far off your design is.

`sim-rtl` must run with the clock period that the netlist is made for. The tests of
`sim.tests.suites` record no activity. To measure such a program, set
`sim.inputs.execute_sim: true` and put its flags into `sim.inputs.execution_flags`.

Joules builds the design once. After that, `power-rtl` and `power-syn` with another
program only measure its power. When something in the design changed, or with
`--force`, they build it again.

### Two builds at once

A build folder takes one run at a time. To build a second version at the same
time, give it a build folder of its own:

```bash
sledgehammer buildfile CONFIG=MyConfig OBJ_DIR=$PWD/build/try2
sledgehammer syn -t try2
```

The `studio` commands [share designs and clean the cache](#work-with-others). They
know a design only by the name of its build folder, without the rest of the path.
To them, `build-sky130/gcd` and `build-asap7/gcd` are one design.

## What runs again

syn, par, drc and lvs run only when something they depend on changed. In a
hierarchical design this holds for each block, and when syn or par of a block runs
again, every block above it runs again from syn.

| You change | These run again |
|---|---|
| comments or whitespace in the RTL | nothing |
| the RTL | syn and everything after it |
| a `synthesis.*` setting | syn and everything after it |
| a `par.*` setting | par and everything after it |
| a `drc.*` or `lvs.*` setting, or a rule deck | only that check |
| a hook | the stage it belongs to, and everything after it. If you only add or remove its line in the hook list and keep its function: every stage |
| `vlsi.*` or `technology.*` settings, except `vlsi.submit.*` and `vlsi.error_scan.*` | every stage |
| a library, LEF, SRAM or SDC file | every stage. The SPICE netlist of a library: only lvs |
| a file or an environment variable that a script, a hook or a rule deck reads | the stages that read it, and everything after them |

The clock, the placement constraints and the choice of tools are `vlsi.*`
settings, so they run synthesis again too. Simulation, power, timing, formal and
pcb always run when you ask for them.

**The cache.** When syn or par has to run, SledgeHammer first looks for a result
with the same inputs, from any earlier run by anyone who uses the same cache
database. If there is one, it restores the whole run folder and does not start
the tool. So undoing an edit usually brings the old result straight back. drc and
lvs are not cached.

The stage's log says what happened:

| Log | Meaning |
|---|---|
| `Database unchanged, can skip syn` | no setting changed, so it was skipped, unless a later line ends with `; running syn.` |
| `; running syn.` | the line says why it runs all the same, for example because a file that a script reads was edited |
| `PD cache HIT for synthesis` | restored from the cache |
| `PD cache MISS for synthesis` | not in the cache, so the tool runs |
| `DEBUG DEPENDENCY CHECK` | names what changed. `fingerprint` in a name means files, hooks, code or environment variables; `NEEDS TO RERUN` means an earlier stage ran again or this one failed |
| `so syn is not recorded as done` | the tool ended with an error code or left an old result, or an input was edited while it ran. The next call runs it again |

### Run it anyway

```bash
sledgehammer par --force      # run par from the start; syn keeps its normal check
sledgehammer par --forceall   # run syn and par from the start
```

Deleting the build folder does not start you from scratch, because the cache
brings syn and par back. Use `--forceall`.

### After a crash

If Genus or Innovus fails or is stopped, type the same command again. It
continues from the last step that was saved. Two exceptions:

- The command had `--force` or `--forceall`, which start from the first step. Write
  `--local` instead: it continues, and takes nothing from the cache.
- The command had `--from_step`. Leave it out, unless you changed something first
  (see below).

If a run that continued fails before it saves another step, the next one starts
from the first step.

**This works only if nothing changed.** If you change a setting, a hook or the RTL
first and then run the stage as usual, it starts from the first step. After a
change to a `par.*` setting or a hook you can still continue from a saved step.
Name it, and after another crash name the last one that was saved:

```bash
sledgehammer par --from_step clock_tree
```

The steps you can name are the `pre_<step>` entries in `par-rundir` or
`syn-rundir`. Look at their dates: those of older runs are still there. Everything
before that step keeps its old result, so **a change to the RTL does not reach the
layout this way**, and the stage still counts as done. For your final run, use
`--forceall`.

To stop early on purpose, use `--to_step <step>`. It starts from the first step
unless you add `--from_step`. The stage then shows as failed, because it is not
finished. Run it again without these options to go on. If you changed something
first, go on with `--from_step` alone.

### Three things to watch

- A result from the cache replaces the whole `syn-rundir` or `par-rundir`. Do
  not keep your own notes, scripts or databases in there.
- Three kinds of files are not watched: a GDS or other binary file that only a Tcl
  script names, a file whose name a script or hook works out while it runs (for
  example with `glob -directory`), and a file that a program started by a hook
  opens by itself. After you change one, use `--forceall`.
- A stage can succeed and still have tool errors. Genus and Innovus often print
  `ERROR` and exit normally. The log then says `Error scan: par succeeded but its
  tool log has 12 ERROR line(s)`. To make a certain error fail the stage, list
  its code in `vlsi.error_scan.fail_on`. A finished stage is not checked again, so
  run it with `--force` then, and also after such a failure.

## Work with others

### One cache for the team

After a normal install the cache is yours alone. To share results, everybody
points their cache at one Postgres that all machines can reach. The one that setup
made cannot be used for this, because it answers only on its own machine. Run
history stays with each person.

**The administrator of that Postgres,** once, in `psql`. `<owner>` is the person
who looks after the cache:

```sql
CREATE ROLE <person> LOGIN;          -- one for each person, the owner too
\password <person>
CREATE ROLE sledgehammer_users NOLOGIN;
GRANT sledgehammer_users TO <owner> WITH ADMIN OPTION;
CREATE DATABASE sledgehammer_studio OWNER <owner>;
```

**The owner,** after `source hammer/venv.sh`:

```bash
sledgehammer postgres cache   # host, port (often 5432), your name, your password
source hammer/venv.sh         # again, to load the new password
studio init                   # creates the tables; run it again after an update
studio grant <teammate>       # one for each person
```

**Each teammate:**

```bash
sledgehammer postgres cache   # the same host and port, your own name and password
source hammer/venv.sh         # again, to load the new password
studio blob-list              # lists what the team has cached
```

Everybody then [restarts the server](#the-server). If you have more than one
`hammer/` folder, do this in each. When someone leaves, the administrator types
`ALTER ROLE <person> NOLOGIN;` in `psql`.

Two people get each other's results when their design, settings, plugins and
SledgeHammer version are the same, and they use the same PDK files at the same
path. A second copy of the PDK counts as a different one. So does a second copy of
your SDC, library or Tcl files, if they lie outside the folder with the Makefile.

### Give someone your design

Both of you must use the same team cache. Here alice gives her design to bob:

```bash
studio share ChipTop bob      # alice, once. ChipTop is the build folder's name

studio pull alice ChipTop     # bob: gets the files in ./ChipTop-from-alice
cd ChipTop-from-alice
sledgehammer syn par          # bob: restores alice's results
```

Only files in the folder with the Makefile are copied. RTL or scripts outside it,
such as `../src/top.v`, do not reach bob.

Alice's later runs update the shared copy. To get them, bob types `cd ..` and then
the same `studio pull` line again.
**Pulling again overwrites bob's edits to the files that came from alice.** A pull
also runs alice's Python driver script on bob's machine, so pull only from people
you trust. `studio unshare ChipTop bob` ends it.

If alice has two build folders called `ChipTop`, `studio share` also needs
`--obj-dir <build folder>`. Only one of the two can be shared at a time: the
second takes the place of the first.

### Keep the cache small

Nothing leaves the cache by itself. This keeps the newest three results of each
stage of each design, for each person, and deletes the rest:

```bash
studio blob-prune --keep 3 --dry-run   # shows what would go
studio blob-prune --keep 3
studio checkpoints-clear --older-than-days 30   # saved steps of unfinished runs
```

Postgres reuses that space for new results, but the disk does not get it back.

On a team cache, these commands delete other people's data too, and so do `studio
wipe-blobs` and `studio wipe-all`. To delete only your own results, use `studio
blob-delete --owner <you>`.

### Mail when a run ends

Set the sender once for your server:

```bash
studio smtp-setup --user <sender address>            # Gmail needs an app password
studio notify-test --to <your address>               # sends a test mail
cp ~/.sledgehammer/smtp.env hammer/.sledgehammer/    # the server reads this copy
```

For a mail server other than Gmail's, add `--host <server>` to the first line.
Restart the server. Then register your address with `studio notify-email <your
username> <address>`.

### Time saved

`studio time-saved` adds up the hours that the cache, resume and parallel stages
have saved. Add `-g design` for one line per design, or `--csv <file>` for a table.

## Databases and passwords

SledgeHammer keeps two things in Postgres: Airflow's run history and the cache.
They can be in different places.

```bash
sledgehammer postgres show         # where each one is, and whether it answers
sledgehammer postgres use local    # both: your own Postgres on this machine
sledgehammer postgres configure    # both: another Postgres
sledgehammer postgres cache        # only the cache: another Postgres
```

After a switch, type `source hammer/venv.sh` again in every open terminal and
[restart the server](#the-server). A switch copies nothing: old runs and results
stay in the old Postgres. It counts for this `hammer/` folder only, so do the same
in your others.

There are two folders named `.sledgehammer`, and you need both:

| Folder | Holds |
|---|---|
| `hammer/.sledgehammer/` | the encrypted passwords, web login and settings of this `hammer/` folder |
| `~/.sledgehammer/` | your local Postgres, with its run history and cached results (unless you set `SLEDGE_PG_DIR`) |

Your local Postgres runs on one machine at a time. If your home folder is shared
between machines, stop it on the first with `hammer/scripts/sledge-local-postgres.sh
stop` before you start SledgeHammer on another.

### Forgotten passphrase

Nobody can recover it, but you lose no results. Move the old file away and make a
new one:

```bash
cd hammer
mv .sledgehammer/airflow-secrets.env.gpg .sledgehammer/airflow-secrets.env.gpg.old
source venv.sh
sledgehammer postgres use local    # or, if you use another one: postgres configure
sledgehammer postgres cache        # only if you use a team cache
```

Then source `venv.sh` again in every open terminal and restart the server.

### Change a password or the passphrase

Leave the password of your local Postgres as setup made it. For a new password on
another Postgres, change it there first (`\password` in `psql`). Then, for each
of your `hammer/` folders, source its `venv.sh`, use these commands, and source it
again after each one:

- For a team cache, run `sledgehammer postgres cache`, press Enter for every field
  and type the new password.
- If your run history is there too, do the same with `sledgehammer postgres
  configure`. That moves the cache as well, so run `cache` again afterwards if
  your cache is somewhere else.

For a new passphrase, or to edit another line of the encrypted file:

```bash
cd hammer
umask 077
f=$(mktemp -p /dev/shm)
gpg --no-symkey-cache --decrypt .sledgehammer/airflow-secrets.env.gpg > "$f"
nano "$f"                          # leave this out if you only want a new passphrase
[ -s "$f" ] && gpg --symmetric --cipher-algo AES256 -o .sledgehammer/new.gpg "$f"
mv .sledgehammer/new.gpg .sledgehammer/airflow-secrets.env.gpg
shred -u "$f"
```

The passphrase you type in the second `gpg` step is the new one. If `mv` says
`cannot stat`, the old one was wrong and nothing has changed: start again.

At the end, source `venv.sh` again in every open terminal. If you changed more
than the passphrase, [restart the server](#the-server) too.

### Merging back into the shared database

To go from your local Postgres back to a shared one, finish your runs and stop the
server. Run `sledgehammer postgres cache` if only the cache was shared, or
`sledgehammer postgres configure` if the run history was there too.

You do not have to merge anything, and no command does it. Stages that are
finished in your build folder are still skipped. Only the shared cache does not
have what you built locally.

## Settings

In your project config:

| Key | What it does |
|---|---|
| `vlsi.core.max_threads` | threads for Innovus, Pegasus and others. The default is 1. Set it to the number of cores you may use. Another number runs every stage again. |
| `vlsi.core.stage_configs.sim_rtl: ["sim-rtl.yml"]` | config files for one stage. The stages after it get their keys too. Works for every stage except `pcb`; write `_` instead of `-`. Put only keys in them that no other config sets: except in sim-rtl and syn, the other config wins. Afterwards delete `hammer.d` in the build folder and run `buildfile`. |
| `vlsi.error_scan.fail_on` | tool error codes that make a stage fail |
| `vlsi.submit.command`, `vlsi.submit.settings` | run the tools through Slurm or LSF. See [defaults.yml](hammer/config/defaults.yml). |
| `sim.tests.suites` | test programs for a simulator compiled by VCS. Also set `sim.inputs.execute_sim: false`. Run them with `sledgehammer sim-rtl --tests <suite>:all`. See [defaults.yml](hammer/config/defaults.yml). |

For the server, in `hammer/.sledgehammer/launch.env`, one `KEY=value` per line.
Restart the server afterwards.

| Key | What it does |
|---|---|
| `SLEDGE_LITE` | `1` starts the small server, `0` the full one |
| `SLEDGE_PORT` | the web page's port. The default is 8081. |
| `AIRFLOW__CORE__PARALLELISM` | how many stages run at once |

To run without the cache, start the server with `HAMMER_PD_CACHE=0 sledgehammer`,
and do not set `vlsi.pd_cache.enabled` to `true` in a config.

Every command is in `sledgehammer --help`, `sledgehammer run --help` and `studio
--help`. The other config keys are in [defaults.yml](hammer/config/defaults.yml).

## When something goes wrong

Two commands answer most questions: `sledgehammer status` and `sledgehammer
postgres show`.

| What you see | What to do |
|---|---|
| `sledgehammer: command not found`, or the same for `studio` or `mode` | `source hammer/venv.sh` |
| `sledgehammer: cd into a hammer checkout first` | A shell function from an old install is in the way. Type `unset -f sledgehammer`, then your command again. Setup removes the function from `~/.bashrc`. |
| `[sledgehammer] trigger failed` | The lines around it say why. If the server is not running, start it with `sledgehammer`, then type the stage again. |
| `no Airflow scheduler has been alive for over a minute` | The server is not running. Start it with `sledgehammer`. |
| `could not work out obj_dir`, or `no DAG registered` | You are not in the project's folder, or the design is new to this `hammer/` folder. Run `sledgehammer buildfile` there, or add `-t <build folder>`. |
| `make generated no DAG` | If your design is listed below the message, make saw nothing new. If you did change the list of config files or the modules, delete `hammer.d` in the build folder and run `buildfile` again. If no design is listed, type `mode set sledgehammer` and run `buildfile` again. |
| `run already in progress in <folder>` | Wait for the other run, or type `sledgehammer cancel`. Do not delete the lock file. |
| The run stopped after your connection dropped | Start the server again, this time in `tmux`, and type the stage again. If that says `run already in progress`, type `sledgehammer cancel` first. |
| `studio: database unavailable` | `sledgehammer postgres show` says which database and why. If the password is missing, or wrong after a switch, type `source hammer/venv.sh` again. |
| `port 8081 is already in use` | Your other server is still running: stop it with Ctrl-C. If someone else uses the port, put `SLEDGE_PORT=8082` in `hammer/.sledgehammer/launch.env`. |
| `another scheduler is already heartbeating` | Your other server is still running. Stop it with Ctrl-C in its terminal. |
| A stage finished in seconds | It was skipped or restored. To run the tool anyway, add `--force`. |
| A stage ran and you did not expect it | Search its log for `DEBUG DEPENDENCY CHECK` or `; running`, and the log of the run before for `not recorded as done`. |
| Everything ran again after you copied or touched the PDK | Files outside the folder with your Makefile are compared by path, size and date. If you copied them, point back to the originals. If you touched them, let it run once. |
| `Check your gdspy v1.4 installation` (ASAP7) | After each `uv_setup.sh`: `uv pip install --python hammer/.venv/bin/python 'gdstk>=0.9,<0.10'`. After `sledgehammer setup`, once: `hammer/.venv/bin/python -m pip install 'gdstk>=0.9,<0.10'`. |
| `sledgehammer` behaves like another version | The last line of `sledgehammer --help` says which folder it runs from. Go to your project and source its own `hammer/venv.sh`. |
| The disk is full | Delete old build folders and old folders in `hammer/logs/`. Then [prune the cache](#keep-the-cache-small), so that new results reuse its space. |
