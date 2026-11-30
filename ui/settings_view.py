import html
import streamlit as st

from services.aws_auth_service import aws_auth_service
from ui.theme import icon, render_top_header, status_dot


def _revoke_active_unexecuted_approval(dep_id: str | None) -> None:
    """Safely revokes approval only for an unexecuted draft/pending deployment.

    Never revokes approval for terminal deployments (COMPLETED or PARTIALLY_DEPLOYED).
    Always inspects the actual database record before taking action.
    """
    if not dep_id:
        return
    try:
        from core.models import ApprovalStatus, DeploymentStatus
        from database.repository import DeploymentRepository
        repo = DeploymentRepository()
        rec = repo.get(dep_id)
        if rec and rec.status not in (DeploymentStatus.COMPLETED, DeploymentStatus.PARTIALLY_DEPLOYED):
            repo.update_approval(dep_id, ApprovalStatus.REVOKED)
            st.session_state["plan_approved"] = False
    except Exception:
        pass


def render_settings_view():
    """Renders Page 4: Settings (Simplified single AWS Connection card)."""
    render_top_header("Settings")

    st.markdown(
        '<div style="color:var(--text-secondary); font-size:14px; margin-bottom:20px;">'
        'Inspect AWS connectivity and account status for Cloud-Chat infrastructure deployments.'
        '</div>',
        unsafe_allow_html=True,
    )

    active_identity = aws_auth_service.get_active_identity()
    is_connected = bool(active_identity and active_identity.is_valid)

    status_label = "Connected" if is_connected else "Disconnected"
    status_tone = "positive" if is_connected else "negative"
    badge_cls = "cc-badge-positive" if is_connected else "cc-badge-negative"
    account_str = active_identity.account_id if is_connected else "Not authenticated"

    st.markdown(
        f"""
        <div class="cloud-card">
            <div style="font-size:12px; color:var(--text-muted); margin-bottom:4px;">AWS Connection Management</div>
            <div class="cc-card-title">
                <span class="cc-card-title-left">{icon("key", size=16)} AWS Cloud Connectivity</span>
                <span class="cc-badge {badge_cls}">{status_dot(status_tone)} {status_label}</span>
            </div>
            <div class="cc-kv-grid">
                <div>
                    <div class="cc-kv-label">AWS connection status</div>
                    <div class="cc-kv-val" style="display:flex; align-items:center; gap:6px;">
                        {status_dot(status_tone)}<span>{status_label}</span>
                    </div>
                </div>
                <div>
                    <div class="cc-kv-label">AWS CLI profile</div>
                    <div class="cc-kv-val"><code>cloud-chat-deploy</code></div>
                </div>
                <div>
                    <div class="cc-kv-label">Fixed AWS region</div>
                    <div class="cc-kv-val"><code>ap-south-1 (Mumbai)</code></div>
                </div>
                <div>
                    <div class="cc-kv-label">Active account ID</div>
                    <div class="cc-kv-val"><code>{html.escape(str(account_str))}</code></div>
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    bcol1, bcol2, _ = st.columns([1.6, 1.6, 2.8])
    with bcol1:
        if st.button("Test Connection", type="primary", width="stretch"):
            with st.spinner("Testing AWS connection with profile 'cloud-chat-deploy' in ap-south-1..."):
                try:
                    ident = aws_auth_service.authenticate_profile(
                        profile_name="cloud-chat-deploy",
                        region="ap-south-1",
                    )
                    st.session_state["aws_identity"] = ident
                    st.session_state["aws_credentials"] = aws_auth_service.get_active_credentials()
                    _revoke_active_unexecuted_approval(st.session_state.get("active_deployment_id"))
                    st.success(f"Connected to AWS Account {ident.account_id} ({ident.arn})")
                    st.rerun()
                except Exception as e:
                    st.error(f"AWS connection test failed: {e}")

    with bcol2:
        if st.button("Save Settings", width="stretch"):
            st.success("Settings saved.")
