# TraceTale

> Work in progress: the workspace, data profile and Python sandbox work today. The AI agents are being built next.

AI data analyst for Windows. Agents clean your data, answer business questions with charts and summaries, and flag risks. Every number traces back to its query. Built with Python, LangGraph, DuckDB, Electron and React.

## Datasets

TraceTale is built and tested with public datasets only. They are not included in this repository; download each one from its official source.

| Dataset | Used for | Source | Licence |
|---|---|---|---|
| Raha cleaning sets (hospital, flights, beers, movies_1, rayyan) | Cleaner tests and scoring | [BigDaMa/raha](https://github.com/BigDaMa/raha/tree/master/datasets) | [Apache 2.0](https://github.com/BigDaMa/raha/blob/master/LICENSE.md) |
| Olist Brazilian e-commerce | Storyteller demo | [olist/work-at-olist-data](https://github.com/olist/work-at-olist-data) | [MIT](https://github.com/olist/work-at-olist-data/blob/master/LICENSE) (the GitHub copy; the Kaggle copy may have different terms) |
| nycflights13 | Risk monitor | [nycflights13 0.0.3 on PyPI](https://pypi.org/project/nycflights13/0.0.3/) | CC0 1.0 (public domain) |
| DABench (InfiAgent-DABench) | Agent accuracy tests | [InfiAgent/InfiAgent](https://github.com/InfiAgent/InfiAgent/tree/main/examples/DA-Agent/data) | [Apache 2.0](https://github.com/InfiAgent/InfiAgent/blob/main/LICENSE) |
| Chinook | SQL demo | [lerocha/chinook-database](https://github.com/lerocha/chinook-database) | [MIT](https://github.com/lerocha/chinook-database/blob/master/LICENSE.md) |
