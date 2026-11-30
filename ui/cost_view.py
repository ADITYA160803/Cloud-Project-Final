from typing import Optional
import streamlit as st
from core.models import CostEstimate, InterpretedInfrastructure, PlannerReadinessStatus
from services.cost_estimator import CostEstimator
from services.infrastructure_planner import InfrastructurePlanner
from ui.theme import icon, render_stepper, render_top_header


def render_cost_view():
    """Renders Page 4: Cost Estimation."""
    render_top_header("Cost Estimation")

    interpreted: Optional[InterpretedInfrastructure] = st.session_state.get("active_interpreted_infra")

    if not interpreted:
        st.info("No active infrastructure request in session. Start from **New Deployment**.")
        if st.button("Go to New Deployment"):
            st.session_state["current_page"] = "New Deployment"
            st.rerun()
        return

    render_stepper([
        ("Intent", "done"),
        ("Design", "active"),
        ("Plan", "pending"),
        ("Deploy", "pending"),
        ("Verify", "pending"),
    ])

    res = interpreted.resources[0] if interpreted.resources else None
    if not res and interpreted.service_specs:
        st.info(
            "Multi-service infrastructure detected. Exact AWS pricing depends on runtime usage and is not fabricated; "
            "review resource configurations and dependency order on the next step."
        )
        bcol1, bcol2, _ = st.columns([1.2, 2.0, 2.8])
        with bcol1:
            if st.button("Back to Intent"):
                st.session_state["current_page"] = "Infrastructure Intent"
                st.rerun()
        with bcol2:
            if st.button("Continue to Plan", type="primary", width="stretch"):
                st.session_state["current_page"] = "Deployment Plan"
                st.rerun()
        return

    estimator = CostEstimator()
    cost: CostEstimate = estimator.estimate_ec2(interpreted.region, res)
    st.session_state["active_cost_estimate"] = cost

    st.markdown(
        '<div style="color:var(--text-secondary); font-size:14px; margin-bottom:16px;">'
        'Estimated AWS On-Demand regional pricing before building the Boto3 deployment plan.'
        '</div>',
        unsafe_allow_html=True,
    )

    # Top Metrics in Frosted Glass Card
    st.markdown(
        f"""
        <div class="cloud-card">
            <div class="cc-card-title">
                <span class="cc-card-title-left">{icon("activity", size=16)} Monthly & Hourly Projection</span>
                <span class="cc-badge">{cost.region}</span>
            </div>
            <div class="cc-kv-grid">
                <div>
                    <div class="cc-kv-label">Hourly running cost</div>
                    <div class="cc-tabular" style="font-size:28px; font-weight:500; color:var(--text-primary); line-height:1.15;">
                        ${cost.total_hourly_cost:.4f}
                    </div>
                </div>
                <div>
                    <div class="cc-kv-label">Estimated monthly cost (730h)</div>
                    <div class="cc-tabular" style="font-size:28px; font-weight:500; color:var(--accent); line-height:1.15;">
                        ${cost.total_monthly_cost:.2f}
                    </div>
                </div>
                <div>
                    <div class="cc-kv-label">Stopped monthly cost (storage)</div>
                    <div class="cc-tabular" style="font-size:28px; font-weight:500; color:var(--text-primary); line-height:1.15;">
                        ${cost.stopped_monthly_cost:.2f}
                    </div>
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # Resource Cost Breakdown Table
    st.subheader("Resource cost breakdown")
    cost_rows = [
        {
            "Resource Component": item.resource_type,
            "Hourly (USD)": f"${item.hourly_cost:.4f}",
            "Monthly (USD)": f"${item.monthly_cost:.2f}",
            "Pricing Basis": item.notes,
        }
        for item in cost.items
    ]
    st.dataframe(cost_rows, width="stretch")

    st.info(
        f"Estimates are based on standard AWS On-Demand rates in **{cost.region}** for 730 hours/month. "
        "Actual charges depend on usage, data transfer egress, and account-level discounts."
    )

    # Check planner readiness
    planner = InfrastructurePlanner()
    plan_result = planner.plan(interpreted)
    has_unresolved_inputs = plan_result.readiness in (
        PlannerReadinessStatus.NEEDS_USER_INPUT,
        PlannerReadinessStatus.VALIDATION_FAILED,
    )

    if has_unresolved_inputs:
        reasons = plan_result.missing_information or plan_result.validation_errors
        st.error(
            f"**Cannot proceed to Plan**: Unresolved requirements: {', '.join(reasons)}. "
            "Return to **Infrastructure Intent** to supply the required inputs."
        )

    # Actions
    st.markdown('<div style="height:1px; background:var(--glass-border); margin:20px 0 16px 0;"></div>', unsafe_allow_html=True)
    bcol1, bcol2, bcol3 = st.columns([1.2, 2.0, 2.8])
    with bcol1:
        if st.button("Back to Intent"):
            st.session_state["current_page"] = "Infrastructure Intent"
            st.rerun()

    with bcol2:
        if st.button(
            "Continue to Plan",
            type="primary",
            width="stretch",
            disabled=has_unresolved_inputs,
        ):
            st.session_state["current_page"] = "Deployment Plan"
            st.rerun()
