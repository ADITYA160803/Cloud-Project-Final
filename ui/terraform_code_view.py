import json
from typing import Optional
import streamlit as st
from core.models import ApprovalStatus, InterpretedInfrastructure, PlannerReadinessStatus, PlannerResult
from database.repository import DeploymentRepository
from services.boto3_deployer import Boto3Deployer, spec_hash
from services.infrastructure_planner import InfrastructurePlanner
from ui.theme import render_stepper, render_top_header


def render_terraform_code_view():
    """Renders Page 5: Deployment Specification & Boto3 Plan Preparation."""
    render_top_header("Deployment Plan")

    interpreted: Optional[InterpretedInfrastructure] = st.session_state.get("active_interpreted_infra")

    if not interpreted:
        st.info("No active infrastructure request in session. Start from **New Deployment**.")
        if st.button("Go to New Deployment"):
            st.session_state["current_page"] = "New Deployment"
            st.rerun()
        return

    render_stepper([
        ("Intent", "done"),
        ("Design", "done"),
        ("Plan", "active"),
        ("Deploy", "pending"),
        ("Verify", "pending"),
    ])

    planner = InfrastructurePlanner()
    plan_result: PlannerResult = planner.plan(interpreted)
    st.session_state["active_plan_result"] = plan_result

    if plan_result.readiness in (PlannerReadinessStatus.NEEDS_USER_INPUT, PlannerReadinessStatus.VALIDATION_FAILED):
        reasons = plan_result.missing_information or plan_result.validation_errors
        st.error(
            "**Plan Generation Blocked**: Required infrastructure inputs are missing or invalid: "
            f"{', '.join(reasons)}.\n\n"
            "Deployment plan cannot be prepared without these dependencies. "
            "Return to **Infrastructure Intent** to supply the required parameters."
        )
        c_act1, _ = st.columns([1.6, 3])
        with c_act1:
            if st.button("Return to Infrastructure Intent", type="primary", width="stretch"):
                st.session_state["current_page"] = "Infrastructure Intent"
                st.rerun()
        return

    norm_spec = plan_result.normalized_spec
    new_hash = spec_hash(norm_spec)
    prev_hash = st.session_state.get("active_plan_hash")
    if prev_hash and prev_hash != new_hash:
        st.session_state["plan_approved"] = False
        dep_id = st.session_state.get("active_deployment_id")
        if dep_id:
            DeploymentRepository().update_approval(dep_id, ApprovalStatus.PENDING, plan_hash=new_hash)
    st.session_state["active_plan_hash"] = new_hash

    st.markdown(
        '<div style="color:var(--text-secondary); font-size:14px; margin-bottom:16px;">'
        'Inspect the normalized AWS specification, encryption settings, and security group rules before building the Boto3 deployment plan.'
        '</div>',
        unsafe_allow_html=True,
    )

    if norm_spec.dependency_order:
        st.info(f"**Deployment Dependency Order**: `{' -> '.join(norm_spec.dependency_order)}`")

    deployer = Boto3Deployer()
    preview_plan = deployer.build_plan(st.session_state.get("active_deployment_id", "dep-preview"), norm_spec)

    tabs = st.tabs(["Normalized Specification (JSON)", "Planned Boto3 Actions"])
    with tabs[0]:
        st.code(json.dumps(norm_spec.model_dump(mode="json"), indent=2, sort_keys=True), language="json")
    with tabs[1]:
        st.code(json.dumps(preview_plan.actions, indent=2), language="json")

    st.markdown('<div style="height:1px; background:var(--glass-border); margin:20px 0 16px 0;"></div>', unsafe_allow_html=True)
    bcol1, bcol2, _ = st.columns([1.2, 2.5, 2.3])
    with bcol1:
        if st.button("Back to Cost"):
            st.session_state["current_page"] = "Cost Estimation"
            st.rerun()

    with bcol2:
        if st.button("Build & Validate Boto3 Plan", type="primary", width="stretch"):
            dep_id = st.session_state.get("active_deployment_id", "dep-default")
            st.session_state["active_deployment_id"] = dep_id
            with st.spinner("Validating specification and building Boto3 deployment plan..."):
                pipeline_result = deployer.build_plan(dep_id, norm_spec)
                st.session_state["active_tf_plan_result"] = pipeline_result
                st.session_state["active_plan_hash"] = pipeline_result.plan_hash
                st.session_state["current_page"] = "Terraform Plan Review"
                st.rerun()
