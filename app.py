"""GST Notice Extractor - upload a GST notice/order PDF, get structured details."""
import json
import os
from pathlib import Path

import pandas as pd
import streamlit as st

from extractor import (HEADS, deadlines, extract_notice, g, head_matrix, issue_rows,
                       issues_sum_amounts, local_checks, num, to_excel)

st.set_page_config(page_title="GST Notice Extractor", page_icon="📄", layout="wide")
OUT_DIR = Path(__file__).parent / "outputs"
OUT_DIR.mkdir(exist_ok=True)

MODELS = {
    "Claude Sonnet 5.5 (fast, recommended)": "claude-sonnet-5-5",
    "Claude Opus 5.5 (most accurate)": "claude-opus-5-5",
}

# ---------------- sidebar ----------------
with st.sidebar:
    st.header("Settings")
    api_key = st.text_input("Anthropic API key", value=os.getenv("ANTHROPIC_API_KEY", ""),
                            type="password", help="Or set ANTHROPIC_API_KEY before starting the app.")
    model_label = st.selectbox("Model", list(MODELS))
    st.divider()
    st.caption("Already extracted? Re-open a saved JSON without calling the API.")
    saved = st.file_uploader("Open saved JSON", type=["json"], key="json_up")

st.title("📄 GST Notice Extractor")
st.caption("Upload a GST notice or order (ASMT-10, DRC-01, DRC-07, REG-17, ADT-02 …). "
           "Every field is extracted only from the document, with page references.")

if "results" not in st.session_state:
    st.session_state.results = {}

if saved is not None:
    st.session_state.results[saved.name] = {"data": json.load(saved), "usage": None}

pdfs = st.file_uploader("Upload notice PDF(s)", type=["pdf"], accept_multiple_files=True)
if pdfs and st.button("Extract details", type="primary", disabled=not api_key):
    for f in pdfs:
        with st.status(f"Reading {f.name} …", expanded=False) as s:
            try:
                data, usage = extract_notice(f.getvalue(), api_key, MODELS[model_label])
                st.session_state.results[f.name] = {"data": data, "usage": usage}
                (OUT_DIR / f"{Path(f.name).stem}.json").write_text(
                    json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
                s.update(label=f"✅ {f.name}", state="complete")
            except Exception as e:  # show error, continue with next file
                s.update(label=f"❌ {f.name}: {e}", state="error")
if pdfs and not api_key:
    st.info("Enter your Anthropic API key in the sidebar to extract.")


def inr(v):
    """Indian digit grouping: 1234567 -> 12,34,567"""
    n = round(num(v)); neg = n < 0; s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:]); head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return ("-" if neg else "") + s


def rs(v):
    return f"₹{inr(v)}"


def show_val(label, v):
    st.markdown(f"**{label}:** {v if v not in (None, '', []) else '—'}")


def money_df(df):
    cols = [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c]) and c != "Issue #"]
    return df.style.format({c: inr for c in cols})


def render(name, data, usage):
    doc = data.get("document") or {}
    tp = data.get("taxpayer") or {}
    off = data.get("officer") or {}
    ap = data.get("action_points") or {}

    # header metrics
    issues = data.get("issues") or []
    summed = issues_sum_amounts(data)
    total_tax = sum(summed[h]["tax"] for h in HEADS)
    grand = sum(sum(v.values()) for v in summed.values())
    stated_gt = num(g(data, "totals_as_stated", "grand_total"))
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Document", doc.get("form") or "—", doc.get("document_category"), delta_color="off")
    c2.metric("Issues", len(issues))
    c3.metric("Tax demanded", rs(total_tax))
    c4.metric("Total demand", rs(stated_gt or grand),
              "as stated" if stated_gt else "sum of issues", delta_color="off")
    c5.metric("Reply due", ap.get("reply_due_date") or "—", ap.get("reply_form"), delta_color="off")

    flags = data.get("red_flags") or []
    checks = local_checks(data)
    if flags or checks:
        st.warning(f"⚠️ {len(flags)} red flag(s) and {len(checks)} check(s) need attention — see the Red flags tab.")

    tabs = st.tabs(["Overview", "Issues", "Amounts", "Action points", "Red flags & checks",
                    "Discrepancies", "Raw JSON"])

    with tabs[0]:
        a, b, c = st.columns(3)
        with a:
            st.subheader("Document")
            for k, l in [("form", "Form"), ("document_category", "Type"), ("title", "Title"),
                         ("section_invoked", "Section"), ("issuing_authority_type", "Authority"),
                         ("issuing_office", "Office"), ("reference_no", "Reference No"), ("din", "DIN"),
                         ("date_of_issue", "Date of issue"), ("date_of_communication", "Date of communication"),
                         ("is_signed", "Signed")]:
                show_val(l, doc.get(k))
        with b:
            st.subheader("Taxpayer")
            for k, l in [("legal_name", "Legal name"), ("trade_name", "Trade name"), ("gstin", "GSTIN"),
                         ("address", "Address"), ("state", "State")]:
                show_val(l, tp.get(k))
            show_val("Financial year(s)", ", ".join(g(data, "period", "financial_years", default=[]) or []))
            show_val("Tax period", g(data, "period", "tax_period"))
        with c:
            st.subheader("Officer")
            for k, l in [("name", "Name"), ("designation", "Designation"), ("jurisdiction", "Jurisdiction"),
                         ("office_address", "Address"), ("email", "Email"), ("phone", "Phone")]:
                show_val(l, off.get(k))
        lim = data.get("limitation_dates") or {}
        if any(lim.get(k) for k in ["notice_date", "scn_date", "order_date"]):
            st.subheader("Dates for limitation check")
            st.caption("Shown for your own check under Sec 73(10)/74(10)/74A — not a conclusion.")
            st.table(pd.DataFrame([{
                "Financial years": ", ".join(lim.get("financial_years") or []),
                "Notice date": lim.get("notice_date"), "SCN date": lim.get("scn_date"),
                "Order date": lim.get("order_date")}]))

    with tabs[1]:
        df = issue_rows(data)
        if df.empty:
            st.info("No issues extracted.")
        else:
            st.dataframe(money_df(df), hide_index=True, use_container_width=True)
            for it in issues:
                conf = it.get("confidence") or ""
                badge = {"low": "🔴", "medium": "🟡", "high": "🟢"}.get(conf, "")
                with st.expander(f"Issue {it.get('issue_no')}: {it.get('title')}  {badge} {conf}"):
                    x, y = st.columns([3, 2])
                    with x:
                        show_val("Category", it.get("category") + (
                            f" — {it['category_other_description']}" if it.get("category_other_description") else ""))
                        show_val("Section / Rule", it.get("section_rule"))
                        show_val("Period", f"{it.get('financial_year') or ''} {it.get('tax_period') or ''}".strip())
                        st.markdown("**Allegation**")
                        st.write(it.get("allegation_summary") or "—")
                        show_val("Department's basis", it.get("department_basis"))
                        show_val("Calculation method", it.get("calculation_method"))
                        docs = it.get("documents_requested") or []
                        if docs:
                            st.markdown("**Documents asked for**")
                            st.markdown("\n".join(f"- {d}" for d in docs))
                    with y:
                        st.dataframe(money_df(head_matrix(it.get("amounts") or {})),
                                     hide_index=True, use_container_width=True)
                        show_val("Source", it.get("source_ref"))
                        if it.get("source_text"):
                            st.caption(f"“{it['source_text']}”")

    with tabs[2]:
        st.subheader("Sum of all issues (computed)")
        st.dataframe(money_df(head_matrix(summed)), hide_index=True, use_container_width=True)
        stated = data.get("totals_as_stated") or {}
        if any(num(g(stated, h, c)) for h in HEADS for c in ["tax", "interest", "penalty", "late_fee", "others"]):
            st.subheader("Totals as stated in the document")
            st.dataframe(money_df(head_matrix(stated)), hide_index=True, use_container_width=True)
            show_val("Source", stated.get("source_ref"))

    with tabs[3]:
        dl = deadlines(data)
        if dl.empty:
            st.info("No deadlines found.")
        else:
            st.dataframe(dl, hide_index=True, use_container_width=True)
        docs = ap.get("documents_to_submit") or []
        if docs:
            st.subheader("Documents to submit")
            st.markdown("\n".join(f"- [ ] {d}" for d in docs))
        po = ap.get("payment_option") or {}
        if po.get("description"):
            st.subheader("Payment option")
            st.write(po.get("description"))
            if po.get("penalty_benefit"):
                st.caption(po["penalty_benefit"])

    with tabs[4]:
        st.subheader("Red flags (observations from the document)")
        if flags:
            for f in flags:
                st.markdown(f"- **{f.get('flag')}** — {f.get('observation')}"
                            + (f"  _( {f.get('source_ref')} )_" if f.get("source_ref") else ""))
        else:
            st.success("None reported.")
        st.subheader("Automatic checks (done by the app)")
        if checks:
            st.table(pd.DataFrame(checks))
        else:
            st.success("Issue amounts match stated totals; no other check triggered.")

    with tabs[5]:
        disc = data.get("discrepancies") or []
        if disc:
            st.dataframe(pd.DataFrame(disc), hide_index=True, use_container_width=True)
        else:
            st.success("No table-vs-narrative discrepancies reported.")

    with tabs[6]:
        st.json(data)
        if usage:
            st.caption(f"Tokens: {usage['input_tokens']:,} in / {usage['output_tokens']:,} out")

    stem = Path(name).stem
    d1, d2 = st.columns(2)
    d1.download_button("⬇️ Download Excel", to_excel(data, name), f"{stem}_extract.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                       key=f"x_{name}", use_container_width=True)
    d2.download_button("⬇️ Download JSON", json.dumps(data, indent=2, ensure_ascii=False),
                       f"{stem}_extract.json", "application/json", key=f"j_{name}",
                       use_container_width=True)


results = st.session_state.results
if results:
    st.divider()
    pick = st.selectbox("Notice", list(results), index=len(results) - 1) if len(results) > 1 else list(results)[0]
    render(pick, results[pick]["data"], results[pick]["usage"])
