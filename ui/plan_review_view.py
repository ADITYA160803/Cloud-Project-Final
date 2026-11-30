import html
import re
from typing import Any, Dict, List, Optional
import streamlit as st
from config import config
from core.models import ApprovalStatus, DeploymentMode, PlannerReadinessStatus, PlannerResult, TerraformPlanResult
from database.repository import DeploymentRepository
from services.aws_auth_service import aws_auth_service
from services.aws_permission_service import AWSPermissionService, PermissionStatus
from services.boto3_deployer import Boto3Deployer, spec_hash
from ui.theme import icon, render_stepper, render_top_header, status_dot


def resolve_plan_network_notice(res_spec: Optional[Any], has_vpc_service: bool = False) -> tuple[str, str]:
    """Returns a (level, message) network notice appropriate for EC2 vs non-EC2/VPC-only plans."""
    if res_spec is None:
        if has_vpc_service:
            return (
                "info",
                "**VPC-Only Network Plan**: Dedicated VPC and subnet routing will be provisioned with zero EC2 instances.",
            )
        return (
            "info",
            "**Infrastructure Plan**: No EC2 instances are included in this deployment specification.",
        )
    dep_mode_val = getattr(res_spec.network, "deployment_mode", DeploymentMode.PRIVATE).value
    if dep_mode_val == "PUBLIC" and res_spec.network.public_ip:
        return (
            "warning",
            "**Internet Exposure Notice**: The EC2 instance will receive a public IPv4 address and will be reachable on authorized security group ingress ports.",
        )
    return (
        "info",
        "**Internal Security Guarantee**: The EC2 instance has zero direct public internet exposure and is restricted to internal VPC routing.",
    )


def resolve_permission_gate_untested_notice(is_real_mode: bool) -> tuple[str, str]:
    """Returns an accurate status notice when no live permission check report is present."""
    if is_real_mode:
        return (
            "warning",
            "Real AWS Deployment Mode is active, but no AWS session is authenticated. Authenticate with AWS in **Settings** to run the read-only permission check.",
        )
    return (
        "info",
        "Mock Mode is active. Authenticate with AWS in Settings to run a read-only permission check.",
    )


def render_plan_review_view():
    """Renders Page 6: Deployment Plan Review."""
    render_top_header("Deployment Plan Review")

    plan_result: Optional[PlannerResult] = st.session_state.get("active_plan_result")
    pipeline_result: Optional[TerraformPlanResult] = st.session_state.get("active_tf_plan_result")
    deployment_id = st.session_state.get("active_deployment_id")

    if not plan_result or not plan_result.normalized_spec:
        st.info("No active deployment plan found. Build a plan from **Deployment Plan** first.")
        if st.button("Go to Deployment Plan"):
            st.session_state["current_page"] = "Deployment Plan"
            st.rerun()
        return

    render_stepper([
        ("Intent", "done"),
        ("Design", "done"),
        ("Plan", "active"),
        ("Deploy", "pending"),
        ("Verify", "pending"),
    ])

    # Rehydrate in-memory AWS credentials from Streamlit session state if missing
    if not aws_auth_service.get_active_credentials() and st.session_state.get("aws_credentials"):
        aws_auth_service.set_active_credentials(
            st.session_state["aws_credentials"],
            st.session_state.get("aws_identity"),
        )

    deployer = Boto3Deployer()
    if not pipeline_result:
        pipeline_result = deployer.build_plan(deployment_id or "dep-preview", plan_result.normalized_spec)
        st.session_state["active_tf_plan_result"] = pipeline_result

    to_add = pipeline_result.to_add
    to_change = pipeline_result.to_change
    to_destroy = pipeline_result.to_destroy
    actions = pipeline_result.actions
    plan_hash = pipeline_result.plan_hash or spec_hash(plan_result.normalized_spec)
    security_scan = pipeline_result.security_scan
    is_destructive = pipeline_result.is_destructive
    summary = {
        "to_add": to_add,
        "to_change": to_change,
        "to_destroy": to_destroy,
        "actions": actions,
    }

    st.session_state["active_plan_hash"] = plan_hash

    res_spec = plan_result.normalized_spec.resources[0] if (plan_result and plan_result.normalized_spec and plan_result.normalized_spec.resources) else None
    dep_mode_val = getattr(res_spec.network, "deployment_mode", DeploymentMode.PRIVATE).value if res_spec else "PRIVATE"
    pub_ip_val = "ENABLED (Auto-assigned Public IPv4)" if (res_spec and res_spec.network.public_ip) else "DISABLED (Private)"
    sub_val = (res_spec.network.subnet_id or "Unassigned") if res_spec else "N/A"

    st.markdown(
        '<div style="color:var(--text-secondary); font-size:14px; margin-bottom:16px;">'
        'Review proposed infrastructure modifications, security findings, and target binding before approving deployment. '
        'Any subsequent code change invalidates approval.'
        '</div>',
        unsafe_allow_html=True,
    )

    if is_destructive or to_destroy > 0:
        st.error(
            f"**Critical destructive action warning**: This plan contains **{to_destroy}** resource deletion action(s). "
            "Existing cloud data or instances may be permanently destroyed upon apply."
        )

    # 1. Validation & Pipeline Health Row
    spec_ok = bool(plan_result and plan_result.normalized_spec)
    sec_ok = bool(security_scan and len(getattr(security_scan, "unresolved_findings", [])) == 0)
    plan_ok = pipeline_result.plan_passed if pipeline_result else False
    mode_lbl = "Mock" if config.enable_mock_mode else "Live Boto3"

    vcol1, vcol2, vcol3, vcol4 = st.columns(4)
    for col, label, val_str, tone in [
        (vcol1, "Spec validation", "Valid" if spec_ok else "Failed", "positive" if spec_ok else "negative"),
        (vcol2, "Security policy", "Passed" if sec_ok else "Review", "positive" if sec_ok else "warning"),
        (vcol3, "Boto3 plan", "Ready" if plan_ok else "Failed", "positive" if plan_ok else "negative"),
        (vcol4, "Execution target", mode_lbl, "accent"),
    ]:
        col.markdown(
            f"""
            <div class="cloud-card" style="padding:14px 16px; margin-bottom:14px;">
                <div class="cc-kv-label">{label}</div>
                <div style="display:flex; align-items:center; gap:8px; font-size:14px; font-weight:500; color:var(--text-primary); margin-top:4px;">
                    {status_dot(tone)}<span>{val_str}</span>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    if pipeline_result and not pipeline_result.plan_passed:
        st.error(
            f"**Plan Validation Failed**: {pipeline_result.error_message or 'Unable to build deployment plan.'}\n\n"
            "**Deployment approval is disabled** until a valid plan is generated."
        )
        if pipeline_result.execution_logs:
            with st.expander("View planning logs", expanded=True):
                st.code(pipeline_result.execution_logs, language="text")

    # 2. Plan Modification Summary (High-opacity operational card)
    st.subheader("1. Planned resource modifications")
    b1, b2, b3 = st.columns(3)
    b1.markdown(
        f"""
        <div class="cc-glass-solid" style="padding:18px 20px; text-align:left;">
            <div class="cc-kv-label">Resources to add</div>
            <div class="cc-tabular cc-mono" style="font-size:30px; font-weight:500; color:var(--status-positive); line-height:1.15; margin-top:4px;">+{to_add}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    b2.markdown(
        f"""
        <div class="cc-glass-solid" style="padding:18px 20px; text-align:left;">
            <div class="cc-kv-label">Resources to modify</div>
            <div class="cc-tabular cc-mono" style="font-size:30px; font-weight:500; color:var(--accent); line-height:1.15; margin-top:4px;">~{to_change}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    b3.markdown(
        f"""
        <div class="cc-glass-solid" style="padding:18px 20px; text-align:left;">
            <div class="cc-kv-label">Resources to destroy</div>
            <div class="cc-tabular cc-mono" style="font-size:30px; font-weight:500; color:var(--status-negative); line-height:1.15; margin-top:4px;">-{to_destroy}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    for act in actions:
        res_name = act.get("resource") or act.get("name") or "Resource"
        with st.expander(f"{act.get('action', '').upper()}: {res_name}", expanded=True):
            st.write(f"- **Resource Type**: `{act.get('type', 'Unknown')}`")
            st.write(f"- **Action**: `{act.get('action', '').upper()}`")
            if act.get("details"):
                st.write(f"- **Details**: {act['details']}")

    # 3. Security Findings Section
    st.subheader("2. Security & compliance findings")
    if security_scan:
        accepted = getattr(security_scan, "accepted_findings", []) or [f for f in security_scan.findings if f.disposition == "ACCEPTED_RISK"]
        unresolved = getattr(security_scan, "unresolved_findings", []) or [f for f in security_scan.findings if f.disposition == "UNRESOLVED"]
        remediated = getattr(security_scan, "remediated_findings", []) or [f for f in security_scan.findings if f.disposition == "REMEDIATED"]

        mcol1, mcol2, mcol3, mcol4 = st.columns(4)
        mcol1.metric("Passed Checks", security_scan.passed_checks)
        mcol2.metric("Remediated Controls", len(remediated))
        mcol3.metric("Accepted Risks", len(accepted))
        mcol4.metric("Unresolved Findings", len(unresolved))

        if accepted:
            st.markdown("##### Accepted architecture exceptions")
            for f in accepted:
                with st.expander(f"[{f.severity}] {f.title} ({f.rule_id}) — Accepted risk", expanded=True):
                    st.markdown(
                        f'<span class="cc-badge cc-badge-warning">ACCEPTED RISK</span> '
                        f'<span style="font-size:13px; color:var(--text-secondary);">Resource: <code>{html.escape(str(f.resource))}</code></span>',
                        unsafe_allow_html=True,
                    )
                    st.write(f"**Security Context**: {f.explanation}")
                    if f.rationale:
                        display_rationale = f.rationale
                        if sub_val and sub_val not in ("N/A", "Unassigned"):
                            display_rationale = re.sub(r"subnet-[a-zA-Z0-9]+", sub_val, display_rationale)
                        st.info(f"**Architecture Justification**: {display_rationale}")
                    else:
                        st.info(f"**Remediation Guidance**: {f.remediation}")

        if remediated:
            with st.expander(f"Verified remediated security controls ({len(remediated)})", expanded=False):
                for r in remediated:
                    st.markdown(
                        f'- <span style="color:var(--status-positive); font-weight:500;">[{html.escape(str(r.rule_id))}]</span> '
                        f'<strong>{html.escape(str(r.title))}</strong> (<code>{html.escape(str(r.resource))}</code>): '
                        f'{html.escape(str(r.rationale or r.explanation))}',
                        unsafe_allow_html=True,
                    )

        if unresolved:
            st.markdown("##### Unresolved security vulnerabilities")
            for f in unresolved:
                badge_cls = "cc-badge-negative" if f.severity == "HIGH" else "cc-badge-warning"
                with st.expander(f"[{f.severity}] {f.title} ({f.rule_id}) — Unresolved", expanded=True):
                    st.markdown(
                        f'<span class="cc-badge {badge_cls}">{html.escape(str(f.severity))}</span> '
                        f'<span style="font-size:13px; color:var(--text-secondary);">Resource: <code>{html.escape(str(f.resource))}</code></span>',
                        unsafe_allow_html=True,
                    )
                    st.write(f"**Explanation**: {f.explanation}")
                    st.error(f"**Required Remediation**: {f.remediation}")
        else:
            st.success("Zero unresolved vulnerabilities: all flagged checks are remediated or contextually justified.")
    else:
        st.info("Security scan will execute during the validation pipeline.")

    # 4. Cryptographic Plan Integrity & Target Binding Card
    st.subheader("3. Plan integrity & AWS target binding")
    active_identity = aws_auth_service.get_active_identity()
    target_account = active_identity.account_id if active_identity else ("123456789012 (Mock Account)" if config.enable_mock_mode else "Unauthenticated")
    from services.region_service import get_selected_region
    target_region = plan_result.normalized_spec.region if (plan_result and plan_result.normalized_spec) else get_selected_region()
    target_arn = active_identity.arn if active_identity else ("arn:aws:iam::123456789012:role/MockDeploymentRole" if config.enable_mock_mode else "None")

    if not config.enable_mock_mode and active_identity and active_identity.is_valid and active_identity.region != target_region:
        st.warning(
            f"**Target Region Notice**: Active AWS session is authenticated in **{active_identity.region}**, "
            f"but this infrastructure plan is configured for **{target_region}**. "
            f"Approval will be strictly bound to **{target_region}**."
        )

    has_vpc_service = bool(
        plan_result
        and plan_result.normalized_spec
        and any(s.service.value == "vpc" for s in (plan_result.normalized_spec.service_specs or []))
    )
    notice_level, notice_msg = resolve_plan_network_notice(res_spec, has_vpc_service=has_vpc_service)
    if notice_level == "warning":
        st.warning(notice_msg)
    else:
        st.info(notice_msg)

    st.markdown(
        f"""
        <div class="cc-glass-solid">
            <div class="cc-card-title">
                <span class="cc-card-title-left">{icon("lock", size=16)} Cryptographic Plan Binding</span>
                <span class="cc-badge cc-badge-accent">{html.escape(str(target_region))}</span>
            </div>
            <div class="cc-kv-grid">
                <div>
                    <div class="cc-kv-label">Plan artifact SHA-256</div>
                    <div class="cc-kv-val"><code>{html.escape(str(plan_hash or 'None (Plan Pending/Failed)'))}</code></div>
                </div>
                <div>
                    <div class="cc-kv-label">Target AWS account</div>
                    <div class="cc-kv-val"><code>{html.escape(str(target_account))}</code></div>
                </div>
                <div>
                    <div class="cc-kv-label">Architecture & subnet</div>
                    <div class="cc-kv-val"><code>{html.escape(dep_mode_val)}</code> · <code>{html.escape(sub_val)}</code></div>
                </div>
                <div>
                    <div class="cc-kv-label">Public IP assignment</div>
                    <div class="cc-kv-val">{html.escape(pub_ip_val)}</div>
                </div>
            </div>
            <div style="margin-top:14px; padding-top:12px; border-top:1px solid var(--glass-border); font-size:12px; color:var(--text-muted);">
                Principal ARN: <code>{html.escape(str(target_arn))}</code> — Approval is cryptographically bound to this exact plan artifact and target account.
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # Validation of Approval Gate
    approval_blocked_reasons: List[str] = []

    if not pipeline_result:
        approval_blocked_reasons.append("Deployment validation pipeline has not been executed yet.")
    else:
        if not pipeline_result.plan_passed:
            approval_blocked_reasons.append(f"Plan validation failed: {pipeline_result.error_message or 'Validation error'}.")
        if not plan_hash or not plan_hash.strip():
            approval_blocked_reasons.append("Cryptographic plan hash is missing or empty.")

    has_spec_resources = bool(plan_result and plan_result.normalized_spec and plan_result.normalized_spec.resources)
    if has_spec_resources and to_add == 0 and to_change == 0 and to_destroy == 0:
        approval_blocked_reasons.append("Infrastructure creation was requested, but plan contains 0 resource changes.")

    if plan_result and plan_result.readiness in (PlannerReadinessStatus.NEEDS_USER_INPUT, PlannerReadinessStatus.VALIDATION_FAILED):
        reasons_str = ", ".join(plan_result.missing_information or plan_result.validation_errors)
        approval_blocked_reasons.append(f"Required infrastructure inputs remain unresolved: {reasons_str}.")

    if config.is_real_deployment_allowed() and pipeline_result and pipeline_result.is_mock_plan:
        approval_blocked_reasons.append("Mock or simulated plan cannot be approved for real AWS deployment.")

    # 5. AWS Readiness & Permission Gate Section
    st.subheader("4. AWS permission readiness")
    perm_report = st.session_state.get("active_permission_report")
    if config.is_real_deployment_allowed() and active_identity and active_identity.is_valid:
        perm_report = AWSPermissionService(auth_service=aws_auth_service).check_stage1_readiness(
            expected_account_id=active_identity.account_id,
            expected_region=target_region,
        )
        st.session_state["active_permission_report"] = perm_report
    elif active_identity and active_identity.is_valid:
        if st.button("Check Live AWS Permissions (Read-Only)", key="btn_check_aws_perms"):
            perm_report = AWSPermissionService(auth_service=aws_auth_service).check_stage1_readiness(
                expected_account_id=active_identity.account_id,
                expected_region=target_region,
            )
            st.session_state["active_permission_report"] = perm_report

    if perm_report is not None:
        allowed_cnt = sum(1 for c in perm_report.checks if c.status == PermissionStatus.VERIFIED_ALLOWED)
        denied_cnt = len(perm_report.denied_actions)
        unver_cnt = len(perm_report.unverified_actions)
        pcol1, pcol2, pcol3, pcol4 = st.columns(4)
        pcol1.metric("Readiness", "READY" if perm_report.ready else "BLOCKED")
        pcol2.metric("Verified Allowed", allowed_cnt)
        pcol3.metric("Verified Denied", denied_cnt)
        pcol4.metric("Unverified", unver_cnt)
        if not perm_report.ready:
            st.warning(
                "**Real AWS Deployment Blocked**: " + "; ".join(perm_report.blocking_reasons)
            )
            missing_list = perm_report.denied_actions + perm_report.unverified_actions
            if missing_list:
                with st.expander(f"Missing / Unverified AWS Permissions ({len(missing_list)})", expanded=False):
                    st.code("\n".join(missing_list), language="text")
        else:
            st.success(f"AWS permission gate passed for Account `{perm_report.account_id}` in `{perm_report.region}`.")
    else:
        gate_lvl, gate_msg = resolve_permission_gate_untested_notice(config.is_real_deployment_allowed())
        if gate_lvl == "warning":
            st.warning(gate_msg)
        else:
            st.info(gate_msg)

    if config.is_real_deployment_allowed():
        if perm_report is None:
            approval_blocked_reasons.append("AWS permission readiness check has not passed.")
        elif not perm_report.ready:
            approval_blocked_reasons.extend(perm_report.blocking_reasons)

    can_approve = len(approval_blocked_reasons) == 0

    if not can_approve:
        st.warning("**Approval Blocked**:\n" + "\n".join(f"- {r}" for r in approval_blocked_reasons))

    # Action Gateway
    st.markdown('<div style="height:1px; background:var(--glass-border); margin:20px 0 16px 0;"></div>', unsafe_allow_html=True)
    bcol1, bcol2, bcol3 = st.columns([1.2, 2.2, 2.6])
    with bcol1:
        if st.button("Back to Plan"):
            st.session_state["current_page"] = "Deployment Plan"
            st.rerun()

    with bcol2:
        if st.button("Approve & Deploy", type="primary", width="stretch", disabled=not can_approve):
            if deployment_id:
                repo = DeploymentRepository()
                rec = repo.get(deployment_id)
                if not rec:
                    st.error("Deployment record not found in database. Approval rejected.")
                    return
                bound_account = active_identity.account_id if active_identity else "123456789012"
                bound_region = target_region
                plan_summary_dict: Optional[Dict[str, Any]] = None
                if summary:
                    plan_summary_dict = (
                        summary.model_dump()
                        if hasattr(summary, "model_dump")
                        else (summary if isinstance(summary, dict) else None)
                    )
                if not plan_summary_dict and plan_result and plan_result.normalized_spec:
                    plan_summary_dict = {
                        "to_add": to_add,
                        "to_change": to_change,
                        "to_destroy": to_destroy,
                        "actions": actions,
                    }

                repo.update_approval(
                    deployment_id=deployment_id,
                    approval_status=ApprovalStatus.APPROVED,
                    plan_hash=plan_hash,
                    aws_account_id=bound_account,
                    aws_region=bound_region,
                    normalized_spec=plan_result.normalized_spec.model_dump() if (plan_result and plan_result.normalized_spec) else None,
                    plan_summary=plan_summary_dict,
                )
            st.session_state["plan_approved"] = True
            st.session_state.pop("deployment_executed", None)
            st.session_state.pop("active_deployment_result", None)
            st.session_state.pop("deployment_error", None)
            st.session_state["current_page"] = "Deployment in Progress"
            st.rerun()
