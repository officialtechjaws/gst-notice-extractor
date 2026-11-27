"""Core extraction logic: PDF -> Claude -> structured JSON, plus local checks and Excel export."""
import base64
import io
import json
import re
from datetime import datetime
from pathlib import Path

import anthropic
import pandas as pd

BASE = Path(__file__).parent
SYSTEM_PROMPT = (BASE / "prompts" / "system_prompt.txt").read_text(encoding="utf-8")
SCHEMA = (BASE / "prompts" / "output_schema.json").read_text(encoding="utf-8")

HEADS = {"igst": "IGST", "cgst": "CGST", "sgst_utgst": "SGST/UTGST", "cess": "Cess"}
COMPONENTS = ["tax", "interest", "penalty", "late_fee", "others"]

FULL_SYSTEM = (
    SYSTEM_PROMPT.strip()
    + "\n\nOUTPUT SCHEMA - return one JSON object with exactly these keys. "
    "Use null for anything not in the document; use [] for empty lists. "
    "Numbers must be plain numbers (no commas, no 'Rs.').\n"
    + SCHEMA
)


def _parse_json(text: str) -> dict:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("Model did not return JSON.")
    return json.loads(text[start : end + 1])


def extract_notice(pdf_bytes: bytes, api_key: str, model: str) -> tuple[dict, dict]:
    """Send the PDF to Claude and return (parsed_json, usage_info)."""
    client = anthropic.Anthropic(api_key=api_key)
    pdf_b64 = base64.standard_b64encode(pdf_bytes).decode()
    with client.messages.stream(
        model=model,
        max_tokens=32000,
        system=[{"type": "text", "text": FULL_SYSTEM, "cache_control": {"type": "ephemeral"}}],
        messages=[{
            "role": "user",
            "content": [
                {"type": "document",
                 "source": {"type": "base64", "media_type": "application/pdf", "data": pdf_b64}},
                {"type": "text",
                 "text": "Extract this GST notice/order into the JSON schema. Output ONLY the JSON object."},
            ],
        }],
    ) as stream:
        msg = stream.get_final_message()
    text = "".join(b.text for b in msg.content if b.type == "text")
    if msg.stop_reason == "max_tokens":
        raise ValueError("Output was cut off (document too long). Try splitting the PDF.")
    data = _parse_json(text)
    usage = {"input_tokens": msg.usage.input_tokens, "output_tokens": msg.usage.output_tokens}
    return data, usage


# ---------- helpers ----------
def num(v):
    if v is None or v == "":
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").replace("Rs.", "").replace("₹", "").strip())
    except ValueError:
        return 0.0


def g(d, *keys, default=None):
    for k in keys:
        if not isinstance(d, dict):
            return default
        d = d.get(k)
    return default if d is None else d


def issue_rows(data: dict) -> pd.DataFrame:
    rows = []
    for it in data.get("issues") or []:
        row = {
            "Issue #": it.get("issue_no"),
            "Title": it.get("title"),
            "Category": it.get("category"),
            "Section / Rule": it.get("section_rule"),
            "FY": it.get("financial_year"),
            "Period": it.get("tax_period"),
        }
        tot = 0.0
        for comp in ["tax", "interest", "penalty", "late_fee", "others"]:
            s = sum(num(g(it, "amounts", h, comp)) for h in HEADS)
            row[comp.replace("_", " ").title()] = s
            tot += s
        row["Total (computed)"] = tot
        row["Source"] = it.get("source_ref")
        row["Confidence"] = it.get("confidence")
        rows.append(row)
    return pd.DataFrame(rows)


def head_matrix(amounts: dict) -> pd.DataFrame:
    """Rows = tax heads, cols = components."""
    rows = []
    for h, label in HEADS.items():
        r = {"Head": label}
        for c in COMPONENTS:
            r[c.replace("_", " ").title()] = num(g(amounts, h, c))
        r["Total"] = sum(r[c.replace("_", " ").title()] for c in COMPONENTS)
        rows.append(r)
    df = pd.DataFrame(rows)
    total = {"Head": "Total"}
    for col in df.columns[1:]:
        total[col] = df[col].sum()
    return pd.concat([df, pd.DataFrame([total])], ignore_index=True)


def issues_sum_amounts(data: dict) -> dict:
    out = {h: {c: 0.0 for c in COMPONENTS} for h in HEADS}
    for it in data.get("issues") or []:
        for h in HEADS:
            for c in COMPONENTS:
                out[h][c] += num(g(it, "amounts", h, c))
    return out


def local_checks(data: dict) -> list[dict]:
    """Deterministic cross-checks done in code (not by the model)."""
    checks = []
    stated = data.get("totals_as_stated") or {}
    summed = issues_sum_amounts(data)
    has_stated = any(num(g(stated, h, c)) for h in HEADS for c in COMPONENTS)
    if has_stated:
        for h, label in HEADS.items():
            for c in COMPONENTS:
                a, b = num(g(stated, h, c)), summed[h][c]
                if abs(a - b) > 1:
                    checks.append({
                        "check": f"{label} {c.replace('_', ' ')}",
                        "result": f"Sum of issues = {b:,.0f} but stated total = {a:,.0f} (diff {b - a:,.0f})",
                    })
        gt = num(stated.get("grand_total"))
        if gt:
            s = sum(summed[h][c] for h in HEADS for c in COMPONENTS)
            if abs(gt - s) > 1:
                checks.append({"check": "Grand total",
                               "result": f"Sum of issues = {s:,.0f} but stated grand total = {gt:,.0f}"})
    fys = g(data, "period", "financial_years", default=[]) or []
    if len(fys) > 1:
        checks.append({"check": "Multiple FYs", "result": f"Notice covers {', '.join(fys)} in one document"})
    if g(data, "document", "issuing_authority_type") == "Central" and not g(data, "document", "din"):
        checks.append({"check": "DIN", "result": "Central tax communication with no DIN extracted"})
    issue_date = _d(g(data, "document", "date_of_issue"))
    due = _d(g(data, "action_points", "reply_due_date"))
    cat = (g(data, "document", "document_category") or "").lower()
    if issue_date and due and "show cause" in cat and (due - issue_date).days < 30:
        checks.append({"check": "Reply period",
                       "result": f"Only {(due - issue_date).days} days between issue date and reply due date"})
    return checks


def _d(s):
    try:
        return datetime.strptime(s, "%d-%m-%Y")
    except (TypeError, ValueError):
        return None


def deadlines(data: dict) -> pd.DataFrame:
    ap = data.get("action_points") or {}
    rows = []
    if ap.get("reply_due_date") or ap.get("reply_period_text"):
        rows.append({"Action": f"File reply ({ap.get('reply_form') or 'form not stated'})",
                     "Due": ap.get("reply_due_date"), "Detail": ap.get("reply_period_text")})
    ph = ap.get("personal_hearing") or {}
    if ph.get("date") or ph.get("venue") or ph.get("vc_link"):
        rows.append({"Action": "Personal hearing", "Due": ph.get("date"),
                     "Detail": " | ".join(x for x in [ph.get("time"), ph.get("venue"), ph.get("vc_link")] if x)})
    po = ap.get("payment_option") or {}
    if po.get("description"):
        rows.append({"Action": f"Voluntary payment ({po.get('form') or ''})".strip(),
                     "Due": po.get("due_date_or_period"),
                     "Detail": " | ".join(x for x in [po.get("description"), po.get("penalty_benefit")] if x)})
    ap_ = ap.get("appeal") or {}
    if ap_.get("applicable"):
        detail = ap_.get("deadline_text") or ""
        if ap_.get("pre_deposit_amount"):
            detail += f" | Pre-deposit: ₹{num(ap_['pre_deposit_amount']):,.0f}"
            detail += " (computed)" if ap_.get("computed") else ""
        rows.append({"Action": "File appeal (Sec 107)", "Due": ap_.get("deadline_date"), "Detail": detail})
    for o in ap.get("other_actions") or []:
        rows.append({"Action": o.get("action"), "Due": o.get("due_date"), "Detail": o.get("source_ref")})
    df = pd.DataFrame(rows, columns=["Action", "Due", "Detail"])
    if not df.empty:
        df["_s"] = df["Due"].map(lambda x: _d(x) or datetime.max)
        df = df.sort_values("_s").drop(columns="_s")
    return df


def to_excel(data: dict, filename: str = "") -> bytes:
    buf = io.BytesIO()
    doc = data.get("document") or {}
    tp = data.get("taxpayer") or {}
    off = data.get("officer") or {}
    summary = [
        ("Source file", filename),
        ("Form", doc.get("form")), ("Category", doc.get("document_category")),
        ("Section", doc.get("section_invoked")), ("Authority", doc.get("issuing_authority_type")),
        ("Office", doc.get("issuing_office")), ("Reference No", doc.get("reference_no")),
        ("DIN", doc.get("din")), ("Date of issue", doc.get("date_of_issue")),
        ("Taxpayer", tp.get("legal_name")), ("GSTIN", tp.get("gstin")),
        ("Financial years", ", ".join(g(data, "period", "financial_years", default=[]) or [])),
        ("Tax period", g(data, "period", "tax_period")),
        ("Officer", off.get("name")), ("Designation", off.get("designation")),
        ("Jurisdiction", off.get("jurisdiction")), ("Officer email", off.get("email")),
        ("Officer phone", off.get("phone")),
    ]
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        pd.DataFrame(summary, columns=["Field", "Value"]).to_excel(xw, sheet_name="Summary", index=False)
        issue_rows(data).to_excel(xw, sheet_name="Issues", index=False)
        det = []
        for it in data.get("issues") or []:
            for h, label in HEADS.items():
                r = {"Issue #": it.get("issue_no"), "Head": label}
                for c in COMPONENTS:
                    r[c] = num(g(it, "amounts", h, c))
                if any(r[c] for c in COMPONENTS):
                    det.append(r)
        pd.DataFrame(det).to_excel(xw, sheet_name="Amounts by head", index=False)
        pd.DataFrame([{
            "Issue #": it.get("issue_no"), "Title": it.get("title"),
            "Allegation": it.get("allegation_summary"), "Basis": it.get("department_basis"),
            "Calculation": it.get("calculation_method"),
            "Documents requested": "; ".join(it.get("documents_requested") or []),
            "Source text": it.get("source_text"), "Source": it.get("source_ref"),
        } for it in data.get("issues") or []]).to_excel(xw, sheet_name="Issue details", index=False)
        deadlines(data).to_excel(xw, sheet_name="Action points", index=False)
        pd.DataFrame(data.get("red_flags") or []).to_excel(xw, sheet_name="Red flags", index=False)
        pd.DataFrame(local_checks(data)).to_excel(xw, sheet_name="Arithmetic checks", index=False)
        pd.DataFrame(data.get("discrepancies") or []).to_excel(xw, sheet_name="Discrepancies", index=False)
        for ws in xw.book.worksheets:
            for col in ws.columns:
                width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
                ws.column_dimensions[col[0].column_letter].width = min(max(10, width + 2), 60)
            ws.freeze_panes = "A2"
    return buf.getvalue()
