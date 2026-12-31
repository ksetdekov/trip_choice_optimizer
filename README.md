# Trip Choice Optimizer

Trip Choice Optimizer is a Telegram bot for decisions you make repeatedly. It
uses [mean-variance Thompson sampling](https://arxiv.org/pdf/2002.00232.pdf)
to suggest what to try next, then updates the ranking when you log a result.

## Try a commute decision

1. Send `/setup` and name the decision **Morning commute**.
2. Choose **Time**, **Lower is better**, **360 days** and **Use default** for risk tolerance.
3. Send `Bike` and `Train` as separate messages, then send `/done`.
4. Send `/recommend`. After the trip, tap **Log this result** or **I chose another option**.
5. Enter `00:35:30` or `35.5`. Both record 35½ minutes. The bot replies with the next recommendation.

For a numeric outcome, choose **Number** during setup. You can minimize a
cost or maximize a score. Time and numeric inputs accept a decimal point or comma.

## Commands

| Command | What it does |
| --- | --- |
| `/start` | Starts setup, asks you to pick a decision, or recommends an option for the active decision. |
| `/help` | Lists available commands. |
| `/setup`, `/new` | Creates a decision and makes it active. Send `/done` after adding at least one option. |
| `/recommend` | Suggests an option and displays up to five ranked options. |
| `/log` | Preselects the pending recommendation for the active decision or asks you to choose an option. |
| `/plots` | Sends a probability chart, distribution plot, timeline, or all three as PNGs. |
| `/options`, `/add_option` | Lists the active decision’s options or adds a new one. |
| `/remove_option` | Asks you to confirm permanent deletion of the selected option and its entire observation history. |
| `/settings` | Shows the metric, objective, history window, risk tolerance and options. |
| `/cancel` | Exits the current prompt. Previously saved changes remain in the database. |

When several decisions exist and none is active, `/recommend`, `/log` and
`/plots` offer a decision picker. Changing the active decision clears the
previous recommendation. The bot checks the active decision, owner and option
again when it saves a result or deletes an option.

## Reading the ranking

- The history window ends at the **latest logged observation**. Older results
  stay in the database. The distribution and timeline plots show the full history.
- `n` counts observations within that window. Options with `n = 0` get priority
  for exploration and show `—` for both `mean` and `risk95`.
- `mean` is the observed average. `risk95` uses the sampled mean plus 1.96 sampled
  standard deviations when minimizing, or minus 1.96 when maximizing.
- Once every option has data, the bot ranks options using sampled means and
  variances. A larger `rho` gives the mean more weight relative to variance.
  Rankings can change between requests. The probability plot shows how often
  each option ranks first across 1,000 draws.

## Run locally

Use Python 3.9, the version in the Dockerfile. If the project already has a
configured `venv`, activate it with `source venv/bin/activate`. For a fresh
checkout, run these commands from the repository root.

```bash
python3.9 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Set `BOT_TOKEN` in your environment or put `BOT_TOKEN=your_telegram_bot_token`
in a local `.env` file. Keep the token private. Start the bot with

```bash
python main.py
```

SQLite stores decisions, options, observations, the active selection and pending
recommendations in `main_db.db` in the working directory. Unfinished conversations
and deletion confirmations live in memory and expire when the process restarts.
The Telegram interface supports time and numeric outcomes. The binomial sampler
is available separately in `mvsampling/binomial_sampling.py`.

### Docker

Use a named volume to keep SQLite data across container restarts. This example
uses a separate database from a local run.

```bash
docker build -t trip-choice-optimizer .
docker run --rm --env-file .env -v trip-choice-data:/data -w /data \
  trip-choice-optimizer python /app/main.py
```

## Tests and coverage

**94 tests passed, including 33 Telegram handler tests.** The full run measured
**93.5% statement coverage** with coverage.py 6.5.0 on Python 3.9.6.

| Scope | Statements covered | Coverage |
| --- | ---: | ---: |
| All application modules | 1,099 / 1,175 | 93.5% |
| `handlers/optimizations.py` | 557 / 557 | 100.0% |
| `handlers/info_handler.py` | 10 / 10 | 100.0% |
| `handlers/text_formatting.py` | 9 / 9 | 100.0% |

Run the full suite from the repository root with the virtual environment active.
`.coveragerc` measures application code, including startup modules, and excludes
test files and virtual environments.

```bash
python -m coverage run -m unittest discover
python -m coverage report
python -m coverage xml
```

For just the Telegram flows, run `python -m unittest test_handlers test_plot_handlers`.
The tests dispatch simulated updates through aiogram, use in-memory SQLite and
mock the Telegram session. They need no bot token or network connection. Plot
tests render real PNGs with fewer simulation draws and check cleanup after errors.

The percentages measure executed statements. They do not measure branch coverage
or verify live Telegram delivery. The offline suite bypasses `config.py` and
`main.py`, which both count toward the application total.
