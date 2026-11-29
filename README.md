# GST Notice Extractor (AI)

![Python](https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white) ![Streamlit](https://img.shields.io/badge/Streamlit-FF4B4B?style=flat-square&logo=streamlit&logoColor=white) ![Claude API](https://img.shields.io/badge/Claude%20API-D97757?style=flat-square&logo=anthropic&logoColor=white) ![JSON Schema](https://img.shields.io/badge/JSON%20Schema-000000?style=flat-square)

> Upload a GST notice or order (DRC-01, ASMT-10, SCN...) and get every detail as structured data: issues, head-wise tax/interest/penalty, deadlines and red flags.

## Highlights
- LLM extraction against a strict JSON schema, works on scanned PDFs too
- Arithmetic and compliance checks run in code, not trusted to the model
- Export to an 8-sheet Excel workbook or JSON

---


Upload a GST notice/order PDF and get back every detail the extraction prompt asks for:
the document type, taxpayer, officer, each issue with head-wise Tax/Interest/Penalty/Late fee,
the deadlines (reply, hearing, DRC-03 payment, appeal), red flags and discrepancies.
You can download the result as Excel (8 sheets) or JSON.

## Run
1. Install Python 3.10+.
2. On Windows, double-click `run.bat`. On Mac/Linux, run `./run.sh`.
   The first run creates a virtual env and installs the packages.
3. The browser opens at http://localhost:8501. Paste your Anthropic API key in the sidebar,
   or set the `ANTHROPIC_API_KEY` environment variable before starting.
4. Upload one or more PDFs and click **Extract details**.

Scanned PDFs work too, because Claude reads the page images directly.

## Files
- `prompts/system_prompt.txt`: your extraction rules (you can edit them)
- `prompts/output_schema.json`: the JSON structure the model must return
- `extractor.py`: the API call, JSON parsing, arithmetic checks and Excel export
- `app.py`: the Streamlit UI
- `outputs/`: every extraction is saved here automatically as JSON
- `samples/`: a sample extraction. Open it from the sidebar ("Open saved JSON") to see the UI without an API key

## Built-in checks (these run in code, not in the model)
- Sum of the issue amounts vs. the totals stated in the notice, for each head and component
- More than one financial year in one notice
- Central notice without a DIN
- SCN reply period under 30 days

Limits: up to 100 pages / 32 MB per PDF (Claude API limit).
