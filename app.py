"""
Streamlit chat UI for the Skylark Drones BI agent.

Run locally:   streamlit run app.py
Deploy:        push to GitHub, deploy on Streamlit Community Cloud (free),
                set MONDAY_API_TOKEN and ANTHROPIC_API_KEY as app secrets.
                Without them, the app runs fully in demo mode (see sidebar).
"""

import os
import sys

import streamlit as st

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "src"))

from agent import get_agent, get_data  # noqa: E402
from leadership_update import generate_leadership_update  # noqa: E402

st.set_page_config(page_title="Skylark BI Agent", page_icon="📊", layout="wide")

st.title("📊 Skylark Drones — Business Intelligence Agent")

with st.sidebar:
    st.header("Status")
    live = bool(os.environ.get("MONDAY_API_TOKEN")) and os.environ.get("DEMO_MODE") != "1"
    st.markdown(f"**Data source:** {'🟢 monday.com (live)' if live else '🟡 Demo mode (local file — no MONDAY_API_TOKEN set)'}")
    llm = bool(os.environ.get("ANTHROPIC_API_KEY"))
    st.markdown(f"**Query understanding:** {'🟢 Claude (free-form NL)' if llm else '🟡 Rule-based fallback (no ANTHROPIC_API_KEY set)'}")

    st.divider()
    st.subheader("Try asking")
    st.markdown(
        "- How's our pipeline looking for mining this quarter?\n"
        "- What's our win rate in renewables?\n"
        "- Which sector has the best collection rate?\n"
        "- Any deals stuck in the pipeline?\n"
        "- Who are our AR priority accounts?\n"
        "- What data quality issues should I know about?\n"
        "- Give me a leadership update"
    )

    st.divider()
    if st.button("🔄 Refresh data from source"):
        get_data(refresh=True)
        st.success("Reloaded.")

    st.divider()
    if st.button("📋 Generate leadership update"):
        st.session_state["show_leadership_update"] = True

if st.session_state.get("show_leadership_update"):
    st.subheader("Leadership Update")
    st.markdown(generate_leadership_update(get_data()))
    st.download_button(
        "Download as Markdown",
        generate_leadership_update(get_data()),
        file_name="leadership_update.md",
    )
    st.divider()

if "messages" not in st.session_state:
    st.session_state.messages = []
if "agent_history" not in st.session_state:
    st.session_state.agent_history = []

for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])

if prompt := st.chat_input("Ask about pipeline, revenue, sectors, ops, or collections..."):
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        with st.spinner("Checking the boards..."):
            try:
                agent = get_agent()
                answer, st.session_state.agent_history = agent.chat(prompt, st.session_state.agent_history)
            except Exception as e:  # noqa: BLE001
                answer = f"Something went wrong answering that: {e}"
        st.markdown(answer)
    st.session_state.messages.append({"role": "assistant", "content": answer})
