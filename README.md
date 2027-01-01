# FP&A Executive Cockpit

An interactive monthly review for a fictional automotive parts group. It compares operating profit against budget, shows base, upside, and downside scenarios, and lets reviewers drill into variance drivers and exchange-rate effects.

The full-year outlook also applies contract-based customer rebates and eliminates intercompany profit held in inventory. These accounting rules are the author's own assumptions and have not been reviewed by a certified public accountant; the inventory quantities are fictional.

[Open the live dashboard](https://fpa-cockpit-demo.hirorinponpon.chatgpt.site/) · No sign-in required

## Generate the review

From the repository root, run the following with Python 3.14 (the version tested for this release).

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python cockpit/make.py data/parts.json data/submissions.json out 2025 6
```

Open the HTML in `out/` to explore the dashboard. The same run produces a PowerPoint deck, an Excel workbook, and JSON files that trace the reported figures. The dashboard and reports are in Japanese. This command uses rule-based summaries and needs no API key; the live dashboard shows summary lines selected by AI and approved by a person, so that section reads differently.

All companies, customers, and financial figures are fictional. The examples illustrate an FP&A workflow.
