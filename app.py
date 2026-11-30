import streamlit as st
from config import config
from database.db import init_db
from ui.chat_view import render_chat_view
from ui.cost_view import render_cost_view
from ui.deployment_progress_view import render_deployment_progress_view
from ui.deployment_view import render_deployment_view
from ui.history_view import render_history_view
from ui.home_view import render_home_view
from ui.intent_view import render_intent_view
from ui.plan_review_view import render_plan_review_view
from ui.resources_view import render_resources_view
from ui.saved_plans_view import render_saved_plans_view
from ui.settings_view import render_settings_view
from ui.terraform_code_view import render_terraform_code_view
from ui.theme import apply_theme, get_effective_region, icon, status_dot
from ui.verification_view import render_verification_view

# Streamlit Page Configuration
st.set_page_config(
    page_title="Cloud-Chat V2",
    page_icon="☁",
    layout="wide",
    initial_sidebar_state="expanded",
)


def ensure_initialized():
    """Initializes SQLite database and session state lazily on startup."""
    if "db_initialized" not in st.session_state:
        init_db()
        st.session_state["db_initialized"] = True

    if "current_page" not in st.session_state:
        st.session_state["current_page"] = "New Deployment"

    if "last_rendered_page" not in st.session_state:
        st.session_state["last_rendered_page"] = "New Deployment"

    if "theme" not in st.session_state:
        st.session_state["theme"] = "dark"


def _resolve_plans_page() -> str:
    """Legacy helper maintained for backward compatibility. Direct routing now uses 'Deployments'."""
    return "Deployments"


def main():
    ensure_initialized()
    apply_theme()

    # Fixed Left Sidebar Branding
    st.sidebar.markdown(
        f"""
        <div class="cc-brand">
            <div class="cc-brand-row">
                <div class="cc-brand-mark">{icon("cloud", size=16)}</div>
                <span class="cc-brand-name">Cloud-Chat</span>
                <span class="cc-brand-ver">V2</span>
            </div>
            <div class="cc-brand-sub">AWS provisioning with Boto3</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # Sidebar Navigation Items — Exactly Four Pages
    sidebar_items = [
        "New Deployment",
        "Deployments",
        "Deployment History",
        "Settings",
    ]

    # Map wizard sub-steps to sidebar items
    page_to_sidebar = {
        "New Deployment": "New Deployment",
        "Infrastructure Intent": "New Deployment",
        "Cost Estimation": "New Deployment",
        "Deployment Plan": "New Deployment",
        "Deployment Plan Review": "New Deployment",
        "Terraform Configuration": "New Deployment",
        "Terraform Plan Review": "New Deployment",
        "Deployments": "Deployments",
        "Deployment in Progress": "Deployments",
        "Verification": "Deployments",
        "Deployment History": "Deployment History",
        "Settings": "Settings",
        # Legacy mappings for backward compatibility
        "Home": "New Deployment",
        "Deployment Plans": "Deployments",
        "My Resources": "Deployments",
    }

    # When user clicks a sidebar item directly, route to that view
    sidebar_to_page = {
        "New Deployment": "New Deployment",
        "Deployments": "Deployments",
        "Deployment History": "Deployment History",
        "Settings": "Settings",
    }

    current_page = st.session_state.get("current_page", "New Deployment")
    last_rendered = st.session_state.get("last_rendered_page", "New Deployment")

    # Synchronize sidebar widget value BEFORE creating the widget
    if current_page != last_rendered:
        st.session_state["nav_radio_sidebar"] = page_to_sidebar.get(current_page, "New Deployment")
        st.session_state["last_rendered_page"] = current_page

    if "nav_radio_sidebar" not in st.session_state or st.session_state["nav_radio_sidebar"] not in sidebar_items:
        st.session_state["nav_radio_sidebar"] = page_to_sidebar.get(current_page, "New Deployment")

    def on_sidebar_nav_change():
        selected = st.session_state.get("nav_radio_sidebar")
        if selected:
            routed = sidebar_to_page.get(selected, "New Deployment")
            st.session_state["current_page"] = routed
            st.session_state["last_rendered_page"] = routed

    st.sidebar.markdown('<div class="cc-sidebar-label">Workspace</div>', unsafe_allow_html=True)
    st.sidebar.radio(
        "Navigation",
        sidebar_items,
        key="nav_radio_sidebar",
        on_change=on_sidebar_nav_change,
        label_visibility="collapsed",
    )

    current_page = st.session_state.get("current_page", "New Deployment")

    # Sidebar Safety Guardrails
    st.sidebar.markdown(
        '<div style="height:1px; background:var(--glass-border); margin:16px 0 12px 0;"></div>',
        unsafe_allow_html=True,
    )
    st.sidebar.markdown('<div class="cc-sidebar-label">Safety guardrails</div>', unsafe_allow_html=True)

    mock_dot = status_dot("accent") if config.enable_mock_mode else status_dot("warning")
    mock_state = "Active" if config.enable_mock_mode else "Disabled"
    apply_dot = status_dot("positive") if not config.enable_real_boto3_deploy else status_dot("negative")
    apply_state = "Disabled" if not config.enable_real_boto3_deploy else "Enabled"

    st.sidebar.markdown(
        f"""
        <div class="cc-guardrail-item">
            <span class="cc-guardrail-left">{mock_dot} Mock mode</span>
            <span class="cc-guardrail-meta">{mock_state}</span>
        </div>
        <div class="cc-guardrail-item">
            <span class="cc-guardrail-left">{apply_dot} Real apply</span>
            <span class="cc-guardrail-meta">{apply_state}</span>
        </div>
        <div class="cc-guardrail-item">
            <span class="cc-guardrail-left">{icon("globe", size=14)} Region</span>
            <span class="cc-guardrail-meta">{get_effective_region()}</span>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # Render Active Page (4 core sidebar pages + seamless workflow steps)
    if current_page == "New Deployment":
        render_chat_view()
    elif current_page == "Deployments":
        render_deployment_view()
    elif current_page == "Deployment History":
        render_history_view()
    elif current_page == "Settings":
        render_settings_view()
    elif current_page == "Infrastructure Intent":
        render_intent_view()
    elif current_page == "Cost Estimation":
        render_cost_view()
    elif current_page in ("Terraform Configuration", "Deployment Plan"):
        render_terraform_code_view()
    elif current_page in ("Terraform Plan Review", "Deployment Plan Review"):
        render_plan_review_view()
    elif current_page == "Deployment in Progress":
        render_deployment_progress_view()
    elif current_page == "Verification":
        render_verification_view()
    elif current_page == "Home":
        render_chat_view()
    elif current_page in ("Deployment Plans", "My Resources"):
        render_deployment_view()


if __name__ == "__main__":
    main()
