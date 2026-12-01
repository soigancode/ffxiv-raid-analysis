# FFXIV Raid Analysis

A local command-line tool for investigating why Final Fantasy XIV pulls ended. It reads public FF Logs reports, traces attacks and debuffs through the party’s deaths, and compares what happened on wipes and clears. Each detailed finding points back to an event or report field. When the evidence leaves the cause open, the report says so.

## Run from a checkout

Use Python 3.11 or newer with SQLite 3.35 or newer and SQLite JSON support. The CLI uses the Python standard library. From the project root, create a virtual environment and install the CLI in editable mode.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
raid-analysis --help
```

Activate the environment again with `. .venv/bin/activate` in each new shell. Edits to the Python source take effect the next time you run the command. For a one-off invocation without installation, use `PYTHONPATH=src python3 -m raid_analysis --help`.

For online commands, create a client in your FF Logs API client settings. Copy `.env.example` to `.env` if you do not already have one, enter your client ID and secret, and restrict the file to your account. Exported environment variables of the same names take precedence. Offline commands work without credentials.

## Analyse a report

Pass a public FF Logs report code or paste its URL in quotes. A link containing a numeric `fight` opens the report with that pull listed first.

```sh
raid-analysis analyse REPORT
raid-analysis analyse "https://www.fflogs.com/reports/REPORT?fight=14"
```

On the first run, `analyse` creates `data/raids.sqlite3` under the current working directory and sets up its tables automatically. It imports the pulls and prints the path to the standalone HTML report. Later runs reuse the database and check FF Logs for updates. Use `--offline` to analyse a cached report.

Reports go in `data/reports/`, or in `reports/` beside a custom database. Use `--output FILE.html` to write elsewhere, or `--text` for terminal output. Use `--pull ID` to focus on a pull. Online imports also accept `--encounter ID`, `--difficulty ID`, `--echo` and `--no-echo`. These filters apply to each pull before its events are fetched. An unknown Echo flag passes neither Echo filter.

### Read the HTML report

Each pull starts with a short callout. Expand it and select a linked timestamp to see the mechanic map, party HP and active debuffs at that moment. [Reading a pull report](docs/analysis.md)

## Clear downloads and reports

```sh
raid-analysis clear
```

`clear` keeps only encounter knowledge in SQLite. For example, it can remember when an ability first appeared, which debuff an attack applied, and how fast a fitted expanding circle travelled. Each batch can add a new pattern or extend an observed range. Reprocessing an identical batch leaves those facts unchanged. [What the solver keeps](docs/analysis.md#encounter-knowledge-across-batches)

The command deletes report codes, player and pull records, event pages, unfinished downloads and cached analyses, then compacts the database. To review a cleared report, run `raid-analysis analyse REPORT` online again. Offline replay is available while that report is still cached.

`clear` also deletes generated HTML directly inside the default `reports/` folder beside the database. Databases in the same directory share that folder. To keep an exported report across a clear, save it elsewhere with `--output`. Other files in the folder are preserved.

## Data and privacy

SQLite uses your local file permissions and requires no database login. New database files are readable and writable only by their owner. The database is unencrypted and contains player names and combat events while reports are cached.

The FF Logs client ID and secret are used only to authenticate with FF Logs. The access token stays in memory. Online imports check report visibility and respect cache expiry. The CLI sends no combat data to other services. FF Logs API Terms and Conditions apply to use of the service.

Use `raid-analysis analyse REPORT --transient` for an isolated in-memory analysis with terminal output. Adding `--output FILE.html` saves an HTML report when the responses allow reuse. HTML exports include the names in the snapshot, the analysis, evidence references and embedded artwork. They can still be read after the cache expires.

Git ignores `.env`, the `data/` directory, standard database filenames ending in `.db`, `.sqlite` or `.sqlite3`, and HTML exports in any directory. To change the database path, pass `--database PATH` before the command. If you choose a filename such as `cache` with no extension, keep it under `data/` or outside the checkout. Elsewhere in the checkout it can appear in `git status`.

## Development

Run the tests and compile the source in the activated environment.

```sh
python -m unittest discover -s tests -v
python -m compileall -q src tests
```

| Where | What to look for |
| --- | --- |
| [Package root](src/raid_analysis) | `cli.py` handles commands. `service.py` coordinates imports and reviews. `engine.py` exposes the observation, learning and analysis entry points. |
| [FF Logs client](src/raid_analysis/fflogs.py) and [SQLite store](src/raid_analysis/storage.py) | The client fetches reports and event pages. The store saves original events and derived results. `config.py` reads FF Logs credentials and `cache.py` interprets response cache rules. |
| [Mechanics](src/raid_analysis/mechanics) | Observation and evidence extraction, cast comparisons and the expanding-circle model. |
| [Reporting](src/raid_analysis/reporting) | HTML rendering, mechanic replay, party readouts and bundled styles, scripts and game artwork. |
| [Tests](tests) | Offline tests with synthetic events, including CLI workflows and evidence checks. |

FINAL FANTASY XIV © SQUARE ENIX. This is an independent project. [Square Enix materials usage policy](https://support.eu.square-enix.com/rule.php?id=5383&la=2&tag=authc)
