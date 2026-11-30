import html
from typing import Any, Dict
import streamlit as st

from database.repository import DeploymentRepository
from ui.resources_view import extract_deployment_resources
from ui.theme import icon, render_top_header, status_dot


def _extract_summary_details(rec) -> Dict[str, Any]:
    """Helper to extract instance ID and IP details using canonical extraction function."""
    return extract_deployment_resources(rec)


def render_history_view():
    """Renders Page 3: Deployment History."""
    render_top_header("Deployment History")

    st.markdown(
        '<div style="color:var(--text-secondary); font-size:14px; margin-bottom:20px;">'
        'Search and inspect past infrastructure deployment records and verification statuses.'
        '</div>',
        unsafe_allow_html=True,
    )

    repo = DeploymentRepository()
    try:
        deployments = repo.list_recent(limit=100)
    except Exception as e:
        st.error(f"Failed to fetch deployment history: {e}")
        return

    if not deployments:
        st.markdown(
            f"""
            <div class="cloud-card" style="text-align:center; padding:48px 24px; margin-top:16px;">
                <div style="color:var(--text-muted); margin-bottom:12px;">{icon("history", size=28)}</div>
                <h4 style="margin-bottom:8px;">No Deployments Found</h4>
                <p style="color:var(--text-secondary); font-size:14px; max-width:480px; margin:0 auto;">
                    You have not provisioned any infrastructure yet. New deployments will be recorded here.
                </p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        bcol1, bcol2, bcol3 = st.columns([1.8, 1.8, 1.8])
        with bcol2:
            if st.button("Start a New Deployment", type="primary", width="stretch"):
                st.session_state["current_page"] = "New Deployment"
                st.rerun()
        return

    scol1, scol2 = st.columns([3, 1.2])
    with scol1:
        search_query = st.text_input(
            "Search by Deployment ID, Plan ID, or Request",
            placeholder="Type deployment ID, plan hash, or request keywords...",
        ).strip().lower()
    with scol2:
        sort_by = st.selectbox(
            "Sort by",
            ["Date (Newest)", "Date (Oldest)", "Status", "Deployment ID"],
            key="history_sort_by",
        )

    filtered = []
    for d in deployments:
        if search_query:
            matches_dep_id = search_query in d.deployment_id.lower()
            matches_request = search_query in d.user_request.lower()
            matches_plan = bool(d.plan_hash and search_query in d.plan_hash.lower())
            if not (matches_dep_id or matches_request or matches_plan):
                continue
        filtered.append(d)

    if sort_by == "Date (Oldest)":
        filtered.sort(key=lambda d: (d.created_at is None, d.created_at))
    elif sort_by == "Status":
        filtered.sort(key=lambda d: d.status.value)
    elif sort_by == "Deployment ID":
        filtered.sort(key=lambda d: d.deployment_id)

    st.caption(f"Showing {len(filtered)} deployment record(s)")

    details_map = {}
    selected_idx = 0
    if filtered:
        dep_options = [f"{d.deployment_id[:8]} — {d.user_request[:50]}" for d in filtered]
        selected_idx = st.selectbox(
            "Select record to inspect",
            range(len(dep_options)),
            format_func=lambda i: dep_options[i],
        )

    rows_html = []
    for idx, d in enumerate(filtered):
        info = _extract_summary_details(d)
        details_map[d.deployment_id] = info
        date_str = d.created_at.strftime("%Y-%m-%d %H:%M") if d.created_at else "N/A"
        req_summary = d.user_request[:60] + ("..." if len(d.user_request) > 60 else "")
        st_val = d.status.value.upper()
        badge_cls = "cc-badge-positive" if st_val == "COMPLETED" else ("cc-badge-negative" if st_val == "FAILED" else ("cc-badge-warning" if "PARTIAL" in st_val else "cc-badge-accent"))
        row_cls = "cc-row-selected" if idx == selected_idx else ""
        rows_html.append(
            f'<tr class="{row_cls}">'
            f'<td class="cc-mono-cell">{html.escape(d.deployment_id[:8])}</td>'
            f'<td>{html.escape(req_summary)}</td>'
            f'<td class="cc-mono-cell">{html.escape(date_str)}</td>'
            f'<td><span class="cc-badge {badge_cls}">{html.escape(st_val)}</span></td>'
            f'</tr>'
        )

    empty_row = '<tr><td colspan="4" style="text-align:center; color:var(--text-muted); padding:20px;">No matching records.</td></tr>'
    st.markdown(
        f"""
        <div class="cc-table-wrap">
            <table class="cc-history-table">
                <thead>
                    <tr>
                        <th>Deployment ID</th>
                        <th>Request</th>
                        <th>Date</th>
                        <th>Status</th>
                    </tr>
                </thead>
                <tbody>
                    {"".join(rows_html) if rows_html else empty_row}
                </tbody>
            </table>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if filtered:
        rec = filtered[selected_idx]
        info = details_map.get(rec.deployment_id, _extract_summary_details(rec))

        st_val = rec.status.value.upper()
        apply_tone = "positive" if st_val == "COMPLETED" else ("negative" if st_val == "FAILED" else "accent")
        verif_val = rec.verification_status.value.upper()
        verif_tone = "positive" if verif_val == "VERIFIED" else ("warning" if "WARN" in verif_val else "negative")
        inst_id_val = info.get("instance_id") or "Not Available / Not Provisioned"

        st.markdown(
            f"""
            <div class="cloud-card" style="margin-top:14px; border-left:3px solid var(--accent);">
                <div class="cc-card-title">
                    <span class="cc-card-title-left">{icon("history", size=16)} Selected Record Details</span>
                    <span class="cc-badge">{html.escape(rec.aws_region or 'ap-south-1')}</span>
                </div>
                <div class="cc-kv-grid">
                    <div>
                        <div class="cc-kv-label">Deployment ID</div>
                        <div class="cc-kv-val"><code>{html.escape(rec.deployment_id)}</code></div>
                    </div>
                    <div>
                        <div class="cc-kv-label">Deployment status</div>
                        <div class="cc-kv-val" style="display:flex; align-items:center; gap:6px;">
                            {status_dot(apply_tone)}<span>{html.escape(st_val)}</span>
                        </div>
                    </div>
                    <div>
                        <div class="cc-kv-label">AWS verification status</div>
                        <div class="cc-kv-val" style="display:flex; align-items:center; gap:6px;">
                            {status_dot(verif_tone)}<span>{html.escape(verif_val)}</span>
                        </div>
                    </div>
                    <div>
                        <div class="cc-kv-label">Primary resource ID</div>
                        <div class="cc-kv-val"><code>{html.escape(str(inst_id_val))}</code></div>
                    </div>
                </div>
                <div style="margin-top:16px;">
                    <div class="cc-kv-label">Original user request</div>
                    <div style="font-size:13px; color:var(--text-secondary); margin-top:4px; background:var(--glass-subtle); border:1px solid var(--glass-border); padding:10px 14px; border-radius:8px;">
                        {html.escape(rec.user_request)}
                    </div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
