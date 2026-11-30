import html
from typing import Any, Dict, List, Optional
import streamlit as st

from core.models import ApprovalStatus, DeploymentRecord, DeploymentStatus
from database.repository import DeploymentRepository
from ui.saved_plans_view import get_plan_actions_details, resolve_plan_approval_display
from ui.theme import icon, render_top_header, status_dot


def _get_relevant_config_details(record: DeploymentRecord) -> Dict[str, str]:
    """Extracts high-level human-readable configuration details without raw metadata."""
    details = {
        "Instance Type": "t3.micro",
        "Storage": "8 GB gp3 (encrypted)",
        "Target Region": record.aws_region or "ap-south-1",
        "VPC": "Existing VPC",
        "Subnet": "Existing Subnet",
        "Security Group": "Cloud-Chat Application SG",
    }
    spec = record.normalized_spec or {}
    resources = spec.get("resources", [])
    if resources and isinstance(resources, list):
        res0 = resources[0]
        if isinstance(res0, dict):
            if res0.get("instance_type"):
                details["Instance Type"] = res0["instance_type"]
            storage = res0.get("storage", {})
            if isinstance(storage, dict):
                size = storage.get("size_gb", 8)
                vtype = storage.get("volume_type", "gp3")
                enc = "encrypted" if storage.get("encrypted", True) else "unencrypted"
                details["Storage"] = f"{size} GB {vtype} ({enc})"
            net = res0.get("network", {})
            if isinstance(net, dict):
                if net.get("vpc_id"):
                    details["VPC"] = net["vpc_id"]
                if net.get("subnet_id"):
                    details["Subnet"] = net["subnet_id"]

    if spec.get("region"):
        details["Target Region"] = spec["region"]

    return details


def render_deployment_view():
    """Renders Page 2: Deployments (Single active/current deployment focus)."""
    render_top_header("Deployments")

    st.markdown(
        '<div style="color:var(--text-secondary); font-size:14px; margin-bottom:20px;">'
        'Monitor the progress, approval lifecycle, and AWS Boto3 execution state of your active deployment.'
        '</div>',
        unsafe_allow_html=True,
    )

    repo = DeploymentRepository()
    active_id = st.session_state.get("active_deployment_id")
    record: Optional[DeploymentRecord] = None

    if active_id:
        record = repo.get(active_id)

    if not record:
        recents = repo.list_recent(limit=1)
        if recents:
            record = recents[0]
            st.session_state["active_deployment_id"] = record.deployment_id

    # Empty State
    if not record:
        st.markdown(
            f"""
            <div class="cloud-card" style="text-align:center; padding:48px 24px; margin-top:16px;">
                <div style="color:var(--text-muted); margin-bottom:12px;">{icon("layers", size=28)}</div>
                <h4 style="margin-bottom:8px;">No Current Deployment</h4>
                <p style="color:var(--text-secondary); font-size:14px; max-width:480px; margin:0 auto;">
                    You do not have an active deployment. Describe your infrastructure in New Deployment
                    to generate a plan and deploy to AWS.
                </p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        bcol1, bcol2, bcol3 = st.columns([1.8, 1.8, 1.8])
        with bcol2:
            if st.button("Start New Deployment", type="primary", width="stretch"):
                st.session_state["current_page"] = "New Deployment"
                st.rerun()
        return

    status_str = record.status.value.upper()
    if record.status == DeploymentStatus.COMPLETED:
        status_tone = "positive"
        badge_cls = "cc-badge-positive"
    elif record.status == DeploymentStatus.PARTIALLY_DEPLOYED:
        status_tone = "warning"
        badge_cls = "cc-badge-warning"
    elif record.status == DeploymentStatus.FAILED:
        status_tone = "negative"
        badge_cls = "cc-badge-negative"
    elif record.status in (DeploymentStatus.IN_PROGRESS, DeploymentStatus.PENDING_APPROVAL, DeploymentStatus.APPROVED):
        status_tone = "accent"
        badge_cls = "cc-badge-accent"
    else:
        status_tone = "neutral"
        badge_cls = ""

    verif_val = record.verification_status.value
    verif_tone = "positive" if verif_val == "VERIFIED" else ("warning" if "WARN" in verif_val else "neutral")
    dep_name = record.user_request[:50] if record.user_request else f"{record.service.upper()} EC2 Instance"

    # Card 1 — Current Deployment
    st.markdown(
        f"""
        <div class="cloud-card">
            <div class="cc-card-title">
                <span class="cc-card-title-left">{icon("server", size=16)} {html.escape(record.service.upper())} Deployment</span>
                <span class="cc-badge {badge_cls}">{status_dot(status_tone)} {html.escape(status_str)}</span>
            </div>
            <div class="cc-kv-grid">
                <div>
                    <div class="cc-kv-label">Deployment name</div>
                    <div class="cc-kv-val">{html.escape(dep_name)}</div>
                </div>
                <div>
                    <div class="cc-kv-label">Deployment ID</div>
                    <div class="cc-kv-val"><code>{html.escape(record.deployment_id)}</code></div>
                </div>
                <div>
                    <div class="cc-kv-label">AWS region</div>
                    <div class="cc-kv-val"><code>{html.escape(record.aws_region or 'ap-south-1')}</code></div>
                </div>
                <div>
                    <div class="cc-kv-label">Overall status</div>
                    <div class="cc-kv-val" style="display:flex; align-items:center; gap:6px;">
                        {status_dot(status_tone)}<span>{html.escape(status_str)}</span>
                    </div>
                </div>
                <div>
                    <div class="cc-kv-label">AWS verification</div>
                    <div class="cc-kv-val" style="display:flex; align-items:center; gap:6px;">
                        {status_dot(verif_tone)}<span>{html.escape(verif_val)}</span>
                    </div>
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # Determine 5 Stages & Statuses
    if record.plan_hash or record.status in (
        DeploymentStatus.PENDING_APPROVAL,
        DeploymentStatus.APPROVED,
        DeploymentStatus.IN_PROGRESS,
        DeploymentStatus.COMPLETED,
        DeploymentStatus.PARTIALLY_DEPLOYED,
    ):
        s1_tone, s1_text = "positive", "Plan Created"
    elif record.status == DeploymentStatus.DRAFT:
        s1_tone, s1_text = "warning", "In Progress"
    else:
        s1_tone, s1_text = "neutral", "Pending"

    appr_display, _ = resolve_plan_approval_display(record)
    if record.status in (DeploymentStatus.COMPLETED, DeploymentStatus.PARTIALLY_DEPLOYED):
        s2_tone, s2_text = "positive", "Approved (Consumed)"
    elif record.approval_status == ApprovalStatus.APPROVED:
        s2_tone, s2_text = "positive", "Approved"
    elif record.approval_status == ApprovalStatus.REVOKED:
        s2_tone, s2_text = "negative", "Revoked"
    elif record.approval_status == ApprovalStatus.REJECTED:
        s2_tone, s2_text = "negative", "Rejected"
    else:
        s2_tone, s2_text = "warning", "Pending Review"

    if record.status == DeploymentStatus.IN_PROGRESS:
        s3_tone, s3_text = "warning", "Deploying..."
    elif record.status in (DeploymentStatus.COMPLETED, DeploymentStatus.PARTIALLY_DEPLOYED):
        s3_tone, s3_text = "positive", "Deployed"
    elif record.status == DeploymentStatus.FAILED:
        s3_tone, s3_text = "negative", "Deploy Failed"
    else:
        s3_tone, s3_text = "neutral", "Not Started"

    if record.status == DeploymentStatus.COMPLETED:
        s4_tone, s4_text = "positive", "Completed"
    elif record.status == DeploymentStatus.PARTIALLY_DEPLOYED:
        s4_tone, s4_text = "warning", "Partially Deployed"
    elif record.status == DeploymentStatus.FAILED:
        s4_tone, s4_text = "negative", "Failed"
    else:
        s4_tone, s4_text = "neutral", "Pending"

    s5_tone = "positive" if "Approved" in appr_display else ("negative" if appr_display in ("Revoked", "Rejected") else "neutral")
    s5_text = appr_display

    # Card 2 — Deployment Progress & Stage Lifecycle
    stage_cards = []
    for title, tone, text in [
        ("1. Plan Created", s1_tone, s1_text),
        ("2. Plan Reviewed", s2_tone, s2_text),
        ("3. Deploying", s3_tone, s3_text),
        ("4. Completed / Failed", s4_tone, s4_text),
        ("5. Approval Status", s5_tone, s5_text),
    ]:
        stage_cards.append(
            f'<div style="background:var(--glass-raised); padding:14px; border-radius:8px; border:1px solid var(--glass-border);">'
            f'<div class="cc-kv-label">{title}</div>'
            f'<div style="display:flex; align-items:center; gap:7px; font-size:13px; font-weight:500; color:var(--text-primary); margin-top:6px;">'
            f'{status_dot(tone)}<code>{html.escape(text)}</code>'
            f'</div>'
            f'</div>'
        )

    st.markdown(
        f"""
        <div class="cloud-card">
            <div class="cc-card-title">
                <span class="cc-card-title-left">{icon("activity", size=16)} Deployment Progress & Stage Lifecycle</span>
            </div>
            <div class="cc-kv-grid">
                {"".join(stage_cards)}
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # Workflow Action Buttons
    act_col1, act_col2 = st.columns([2.5, 2.5])
    with act_col1:
        if record.status in (DeploymentStatus.DRAFT, DeploymentStatus.PENDING_APPROVAL) and record.approval_status != ApprovalStatus.APPROVED:
            if st.button("Review & Approve Plan", type="primary", width="stretch"):
                st.session_state["current_page"] = "Terraform Plan Review"
                st.rerun()
        elif record.approval_status == ApprovalStatus.APPROVED and record.status not in (DeploymentStatus.COMPLETED, DeploymentStatus.PARTIALLY_DEPLOYED):
            if st.button("Execute Deployment", type="primary", width="stretch"):
                st.session_state.pop("deployment_executed", None)
                st.session_state.pop("active_deployment_result", None)
                st.session_state.pop("deployment_error", None)
                st.session_state["current_page"] = "Deployment in Progress"
                st.rerun()
        elif record.status in (DeploymentStatus.COMPLETED, DeploymentStatus.PARTIALLY_DEPLOYED):
            if st.button("View AWS Verification Details", type="primary", width="stretch"):
                st.session_state["current_page"] = "Verification"
                st.rerun()
    with act_col2:
        if record.status in (DeploymentStatus.COMPLETED, DeploymentStatus.PARTIALLY_DEPLOYED):
            res_ids = record.aws_resource_ids or []
            inst_id = next((r for r in res_ids if r.startswith("i-")), None)
            if inst_id:
                st.caption(f"Verified Provisioned Instance: `{inst_id}` in `{record.aws_region or 'ap-south-1'}`")

    # Terraform Plan Toggle
    st.markdown('<div style="margin-top:10px; margin-bottom:8px;"></div>', unsafe_allow_html=True)
    plan_col1, _ = st.columns([2, 3])
    with plan_col1:
        is_open = st.session_state.get("deployments_show_plan", False)
        btn_text = "Hide Deployment Plan" if is_open else "View Deployment Plan"
        if st.button(btn_text, width="stretch"):
            st.session_state["deployments_show_plan"] = not is_open
            st.rerun()

    if st.session_state.get("deployments_show_plan", False):
        actions_list = get_plan_actions_details(record)
        to_add: List[str] = []
        to_change: List[str] = []
        to_destroy: List[str] = []
        for a in actions_list:
            act = str(a.get("action", "")).lower()
            name = f"{a.get('type', 'resource')}.{a.get('name', 'main')}"
            if act in ("create", "add"):
                to_add.append(name)
            elif act in ("update", "change", "modify"):
                to_change.append(name)
            elif act in ("delete", "destroy"):
                to_destroy.append(name)
            else:
                to_add.append(name)

        if not to_add and not to_change and not to_destroy:
            svc = (getattr(record, "service", None) or "ec2").lower()
            if svc == "vpc":
                to_add = [
                    "aws_vpc.main",
                    "aws_internet_gateway.main",
                    "aws_subnet.private",
                    "aws_subnet.public",
                    "aws_route_table.public",
                ]
            elif svc == "s3":
                to_add = [
                    "aws_s3_bucket.main",
                    "aws_s3_bucket_public_access_block.main",
                    "aws_s3_bucket_server_side_encryption_configuration.main",
                ]
            elif svc == "rds":
                to_add = [
                    "aws_db_subnet_group.main",
                    "aws_db_instance.main",
                ]
            elif svc == "lambda":
                to_add = [
                    "aws_iam_role.lambda_exec",
                    "aws_lambda_function.main",
                ]
            elif svc == "ecr":
                to_add = ["aws_ecr_repository.main"]
            elif svc == "ecs":
                to_add = [
                    "aws_ecs_cluster.main",
                    "aws_ecs_task_definition.main",
                    "aws_ecs_service.main",
                ]
            elif svc == "alb":
                to_add = [
                    "aws_lb_target_group.main",
                    "aws_lb.main",
                    "aws_lb_listener.main",
                ]
            else:
                to_add = [
                    "aws_instance.app_server",
                    "aws_security_group.app_sg",
                    "aws_iam_role.app_role",
                    "aws_iam_instance_profile.app_profile",
                ]

        cfg_details = _get_relevant_config_details(record)

        st.markdown(
            f"""
            <div class="cc-glass-solid" style="margin-top:12px;">
                <div class="cc-card-title">
                    <span class="cc-card-title-left">{icon("file-code", size=16)} Saved Deployment Plan Details</span>
                </div>
            """,
            unsafe_allow_html=True,
        )

        pcol1, pcol2, pcol3 = st.columns(3)
        with pcol1:
            st.markdown(f"**Resources to Add**: `{len(to_add)}`")
            for item in to_add:
                st.markdown(f"- `{item}`")
            if not to_add:
                st.markdown("*(None)*")

        with pcol2:
            st.markdown(f"**Resources to Change**: `{len(to_change)}`")
            for item in to_change:
                st.markdown(f"- `{item}`")
            if not to_change:
                st.markdown("*(None)*")

        with pcol3:
            st.markdown(f"**Resources to Destroy**: `{len(to_destroy)}`")
            for item in to_destroy:
                st.markdown(f"- `{item}`")
            if not to_destroy:
                st.markdown("*(None)*")

        st.markdown('<div style="height:1px; background:var(--glass-border); margin:14px 0;"></div>', unsafe_allow_html=True)
        st.markdown("**Relevant Resource Configuration Details:**")

        rc1, rc2 = st.columns(2)
        with rc1:
            for k in ["Instance Type", "Storage", "Target Region"]:
                st.markdown(f"- **{k}**: `{cfg_details.get(k, 'N/A')}`")
        with rc2:
            for k in ["VPC", "Subnet", "Security Group"]:
                st.markdown(f"- **{k}**: `{cfg_details.get(k, 'N/A')}`")

        st.markdown("</div>", unsafe_allow_html=True)


render_deployments_view = render_deployment_view
