# FP&A Executive Cockpit

An interactive monthly review for a fictional automotive parts group. It compares operating profit against budget, shows base, upside, and downside scenarios, and lets reviewers drill into variance drivers and exchange-rate effects.

[Open the live dashboard](https://fpa-cockpit-demo.hirorinponpon.chatgpt.site/) · No sign-in required

## Generate the review

From the repository root, run the following with Python 3.14 (the version tested for this release).

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python cockpit/make.py data/parts.json data/submissions.json out 2025 6
```

Open the HTML in `out/` to explore the dashboard. The same run produces a PowerPoint deck, an Excel workbook, and JSON files that trace the reported figures. This command uses rule-based summaries and needs no API key. Use **English / 日本語** in the HTML header to switch languages without resetting the active scenario or drill-down. PowerPoint and Excel exports remain in Japanese.

All companies, customers, and financial figures are fictional. The examples illustrate an FP&A workflow.
