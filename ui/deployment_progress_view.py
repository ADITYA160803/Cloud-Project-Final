from typing import Optional
import streamlit as st
from config import config
from core.exceptions import ApprovalError, ConfigurationError, TerraformExecutionError
from core.models import ApprovalStatus, DeploymentStatus, NormalizedInfrastructureSpec, PlannerReadinessStatus, PlannerResult
from database.repository import DeploymentRepository
from services.aws_auth_service import aws_auth_service
from services.boto3_deployer import spec_hash
from services.deployment_service import DeploymentService
from services.region_service import get_selected_region
from ui.theme import render_stepper, render_top_header


def render_deployment_progress_view():
    """Renders Page 7: Deployment in Progress."""
    render_top_header("Deployment in Progress")

    repo = DeploymentRepository()
    plan_result: Optional[PlannerResult] = st.session_state.get("active_plan_result")
    plan_hash: Optional[str] = st.session_state.get("active_plan_hash")
    deployment_id: Optional[str] = st.session_state.get("active_deployment_id")

    if not plan_result or not plan_hash:
        record = None
        if deployment_id:
            record = repo.get(deployment_id)
        if not record:
            recents = repo.list_recent(limit=1)
            if recents:
                record = recents[0]
                deployment_id = record.deployment_id
                st.session_state["active_deployment_id"] = deployment_id

        if not record:
            st.info("No approved deployment plan queued. Review and approve a plan in **Deployment Plan Review**.")
            if st.button("Go to Plan Review"):
                st.session_state["current_page"] = "Deployment Plan Review"
                st.rerun()
            return

        if record.approval_status != ApprovalStatus.APPROVED:
            st.warning(
                f"**Deployment Not Approved**: Deployment `{record.deployment_id}` has status "
                f"`{record.approval_status.value}`. It cannot be executed without explicit review and approval."
            )
            if st.button("Go to Plan Review", type="primary"):
                st.session_state["current_page"] = "Terraform Plan Review"
                st.rerun()
            return

        if not record.plan_hash or not record.plan_hash.strip():
            st.error(
                f"**Plan Hash Missing**: Deployment `{record.deployment_id}` lacks a valid cryptographic plan hash. "
                "A fresh deployment plan must be generated and approved."
            )
            if st.button("Go to Plan Review", type="primary"):
                st.session_state["current_page"] = "Terraform Plan Review"
                st.rerun()
            return

        if record.normalized_spec:
            try:
                norm_spec = NormalizedInfrastructureSpec(**record.normalized_spec)
                calc_full_hash = spec_hash(norm_spec)
                if calc_full_hash != record.plan_hash:
                    st.error(
                        f"**Plan Integrity Mismatch**: Stored specification for deployment `{record.deployment_id}` "
                        "does not match the approved cryptographic hash. Approval has been invalidated."
                    )
                    repo.update_approval(record.deployment_id, ApprovalStatus.PENDING, plan_hash=None)
                    if st.button("Go to Plan Review", type="primary"):
                        st.session_state["current_page"] = "Terraform Plan Review"
                        st.rerun()
                    return
                plan_result = PlannerResult(
                    readiness=PlannerReadinessStatus.READY,
                    normalized_spec=norm_spec,
                )
                plan_hash = record.plan_hash
                st.session_state["active_plan_result"] = plan_result
                st.session_state["active_plan_hash"] = plan_hash
            except Exception as e:
                st.error(f"Failed to recover infrastructure specification: {e}")
                return
        elif record.parsed_intent:
            try:
                from core.models import InterpretedInfrastructure
                from services.infrastructure_planner import InfrastructurePlanner
                interp = InterpretedInfrastructure.model_validate(record.parsed_intent)
                planner_res = InfrastructurePlanner().plan(interp)
                norm_spec = planner_res.normalized_spec
                plan_result = PlannerResult(
                    readiness=PlannerReadinessStatus.READY,
                    normalized_spec=norm_spec,
                )
                plan_hash = record.plan_hash
                st.session_state["active_plan_result"] = plan_result
                st.session_state["active_plan_hash"] = plan_hash
                repo.update_normalized_spec(record.deployment_id, norm_spec.model_dump())
            except Exception as e:
                st.error(f"Failed to recover infrastructure specification from intent: {e}")
                return
        else:
            st.error("No normalized infrastructure specification found in deployment record.")
            return

        if record.status in (DeploymentStatus.COMPLETED, DeploymentStatus.PARTIALLY_DEPLOYED) or record.execution_completed_at:
            st.session_state["deployment_executed"] = True
            if "active_deployment_result" not in st.session_state:
                res_ids = list(record.aws_resource_ids or [])
                inst_id = next((r for r in res_ids if r.startswith("i-")), "N/A")
                sg_id = next((r for r in res_ids if r.startswith("sg-")), "N/A")
                pub_ip = None
                priv_ip = None
                verif_details = record.verification_details or {}
                if isinstance(verif_details, dict):
                    for r in verif_details.get("resources", []):
                        if r.get("resource_type") == "aws_instance":
                            raw = r.get("raw_details", {}) or {}
                            inst_id = raw.get("InstanceId") or r.get("resource_id") or inst_id
                            pub_ip = raw.get("PublicIp") or pub_ip
                            priv_ip = raw.get("PrivateIp") or priv_ip
                status_str = "SUCCEEDED" if record.status == DeploymentStatus.COMPLETED else record.status.value.upper()
                st.session_state["active_deployment_result"] = {
                    "deployment_id": record.deployment_id,
                    "status": status_str,
                    "execution_mode": record.execution_mode or "real",
                    "instance_id": inst_id,
                    "security_group_id": sg_id,
                    "public_ip": pub_ip,
                    "private_ip": priv_ip,
                    "resource_ids": res_ids,
                    "region": record.aws_region or get_selected_region(),
                    "account_id": record.aws_account_id or "082229155432",
                    "verification": verif_details,
                    "logs": record.execution_logs or "",
                    "partial_resource_ids": res_ids if record.status == DeploymentStatus.PARTIALLY_DEPLOYED else [],
                }

    if not plan_hash or not plan_hash.strip():
        st.error(
            "**Invalid Plan Hash**: Cannot execute deployment with an empty or missing plan hash. "
            "Return to **Deployment Plan Review** and generate a valid plan."
        )
        if st.button("Go to Plan Review"):
            st.session_state["current_page"] = "Deployment Plan Review"
            st.rerun()
        return

    render_stepper([
        ("Intent", "done"),
        ("Design", "done"),
        ("Plan", "done"),
        ("Deploy", "active"),
        ("Verify", "pending"),
    ])

    # Rehydrate in-memory AWS credentials from Streamlit session state if missing
    if not aws_auth_service.get_active_credentials() and st.session_state.get("aws_credentials"):
        aws_auth_service.set_active_credentials(
            st.session_state["aws_credentials"],
            st.session_state.get("aws_identity"),
        )

    is_real = config.is_real_deployment_allowed()
    active_identity = aws_auth_service.get_active_identity()

    if not is_real:
        st.info(
            "**Mock Mode Active**: Simulating isolated AWS deployment execution with complete audit persistence. "
            "No real AWS resources will be created or billed."
        )
    else:
        st.warning(
            f"**Real AWS Deployment Active**: Executing Boto3 provisioning against AWS Account "
            f"**{active_identity.account_id if active_identity else 'Unknown'}** ({active_identity.region if active_identity else 'Unknown'}). "
            "Real cloud resources will be provisioned."
        )

    st.subheader("AWS Boto3 deployment execution")

    status_placeholder = st.empty()
    log_container = st.empty()

    def _render_outcome(dep_res: dict):
        st_val = dep_res.get("status", "")
        if dep_res.get("iam_error"):
            iam_err = dep_res["iam_error"]
            status_placeholder.error(
                f"**AWS IAM Permission Required**: `{iam_err.get('missing_permission', 'AccessDenied')}`\n\n"
                f"{iam_err.get('message')}"
            )
        elif st_val in ("COMPLETED (REAL)", "COMPLETED (MOCK)", "SUCCEEDED"):
            status_placeholder.success("Deployment and independent verification completed.")
        elif st_val == "AWAITING_RESOURCE_APPROVAL":
            cp = dep_res.get("pending_checkpoint") or {}
            step_key = cp.get("step_key", "")
            status_placeholder.warning(
                f"**Operator Approval Required — {cp.get('stage', 'Deployment')}**\n\n"
                f"- **Operation**: `{cp.get('operation', '')}`\n"
                f"- **Resource Type**: `{cp.get('resource_type', '')}`\n"
                f"- **Proposed Name**: `{cp.get('resource_name', '')}`\n"
                f"- **AWS Region**: `{cp.get('region', '')}`\n"
                f"- **Deployment ID**: `{cp.get('deployment_id', deployment_id)}`\n"
                f"- **Description**: {cp.get('explanation', '')}"
            )
            if cp.get("configuration"):
                st.json(cp["configuration"])
            acol1, acol2 = st.columns(2)
            with acol1:
                if st.button(f"Approve {cp.get('operation', 'Resource')}", key=f"approve_{step_key}", type="primary", width="stretch"):
                    DeploymentService().approve_resource_step(deployment_id or "dep-auto", step_key)
                    st.session_state.pop("deployment_executed", None)
                    st.rerun()
            with acol2:
                if st.button(f"Reject & Stop", key=f"reject_{step_key}", width="stretch"):
                    DeploymentService().reject_resource_step(deployment_id or "dep-auto", step_key)
                    st.session_state.pop("deployment_executed", None)
                    st.rerun()
        elif st_val == "PARTIALLY_DEPLOYED":
            partial_ids = dep_res.get("partial_resource_ids", [])
            status_placeholder.warning(
                f"**Partially Deployed**: Apply encountered an error, but {len(partial_ids)} resource(s) were created in AWS "
                f"({', '.join(partial_ids)}). State is preserved; no automatic destroy was performed."
            )
        elif st_val == "EXECUTION_STATUS_UNKNOWN":
            status_placeholder.info(
                "**Execution Status Unknown**: Process timed out or ended unexpectedly. "
                "Cloud resources will not be destroyed automatically. Inspect the verification tab."
            )
        else:
            status_placeholder.error(f"Deployment failed: {dep_res.get('error', 'Execution failure')}")

        if "logs" in dep_res:
            log_container.code(dep_res["logs"], language="text")

    if "deployment_executed" not in st.session_state:
        with status_placeholder.container():
            st.info("Initiating deployment orchestrator and verifying cryptographic approval...")

        try:
            with st.spinner("Executing AWS Boto3 deployment..."):
                service = DeploymentService()
                dep_result = service.execute_deployment(
                    deployment_id=deployment_id or "dep-auto",
                    spec=plan_result.normalized_spec,
                    approved_plan_hash=plan_hash,
                    require_per_resource_approval=False,
                )
            st.session_state["active_deployment_result"] = dep_result
            st.session_state["deployment_executed"] = True
            _render_outcome(dep_result)
        except (ApprovalError, ConfigurationError, TerraformExecutionError) as e:
            status_placeholder.error(f"Execution Error: {str(e)}")
            st.session_state["deployment_error"] = str(e)
            return
    else:
        dep_result = st.session_state.get("active_deployment_result", {})
        _render_outcome(dep_result)

    st.markdown('<div style="height:1px; background:var(--glass-border); margin:20px 0 16px 0;"></div>', unsafe_allow_html=True)
    bcol1, _ = st.columns([1.6, 3.4])
    with bcol1:
        if st.button("View AWS Verification", type="primary", width="stretch"):
            st.session_state["current_page"] = "Verification"
            st.rerun()
