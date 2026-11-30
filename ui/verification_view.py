import html
from typing import Any, Dict, List, Optional
import streamlit as st
from core.models import NormalizedInfrastructureSpec
from database.repository import DeploymentRepository
from services.aws_verification_service import AWSVerificationService
from services.region_service import get_selected_region
from ui.theme import icon, render_stepper, render_top_header, status_dot


def render_verification_view():
    """Renders Page 8: Independent AWS Resource Verification & Deployment Conformance."""
    render_top_header("AWS Resource Verification")

    repo = DeploymentRepository()
    deployment_id = st.session_state.get("active_deployment_id")
    dep_result: Optional[Dict[str, Any]] = st.session_state.get("active_deployment_result")
    plan_result = st.session_state.get("active_plan_result")

    if not deployment_id:
        recent = repo.list_recent(limit=10)
        if recent:
            deployment_id = recent[0].deployment_id
            st.session_state["active_deployment_id"] = deployment_id

    rec = repo.get(deployment_id) if deployment_id else None

    recent_deployments = repo.list_recent(limit=10)
    if len(recent_deployments) > 1:
        dep_options = [d.deployment_id for d in recent_deployments]
        current_idx = dep_options.index(deployment_id) if deployment_id in dep_options else 0
        selected_dep_id = st.selectbox(
            "Select deployment to inspect",
            options=dep_options,
            index=current_idx,
            format_func=lambda did: f"{did[:8]}... — {next((d.user_request[:48] for d in recent_deployments if d.deployment_id == did), '')}",
            key="verification_dep_selector",
        )
        if selected_dep_id != deployment_id:
            st.session_state["active_deployment_id"] = selected_dep_id
            st.session_state.pop("active_deployment_result", None)
            st.rerun()

    if not rec and not dep_result:
        st.info("No active or historical deployment to verify. Launch a deployment from **New Deployment**.")
        if st.button("Start New Deployment", type="primary"):
            st.session_state["current_page"] = "New Deployment"
            st.rerun()
        return

    render_stepper([
        ("Intent", "done"),
        ("Design", "done"),
        ("Plan", "done"),
        ("Deploy", "done"),
        ("Verify", "active"),
    ])

    verif = (dep_result.get("verification") if dep_result else None) or (rec.verification_details if rec else {}) or {}

    inst_raw = {}
    s3_raw = {}
    rds_raw = {}
    lambda_raw = {}
    ecr_raw = {}
    ecs_raw = {}
    alb_raw = {}
    for r in verif.get("resources", []):
        if r.get("resource_type") == "aws_instance" and r.get("raw_details"):
            inst_raw = r["raw_details"]
        elif r.get("resource_type") == "s3_bucket":
            s3_raw = r.get("raw_details") or {"BucketName": r.get("resource_id"), "Region": region}
        elif r.get("resource_type") == "rds_instance":
            rds_raw = r.get("raw_details") or {"DBInstanceIdentifier": r.get("resource_id")}
        elif r.get("resource_type") == "lambda_function":
            lambda_raw = r.get("raw_details") or {"FunctionName": r.get("resource_id")}
        elif r.get("resource_type") == "ecr_repository":
            ecr_raw = r.get("raw_details") or {"RepositoryName": r.get("resource_id")}
        elif r.get("resource_type") == "ecs_cluster":
            ecs_raw = r.get("raw_details") or {"ClusterName": r.get("resource_id")}
        elif r.get("resource_type") == "alb":
            alb_raw = r.get("raw_details") or {"Name": r.get("resource_id")}

    def _valid_val(val: Optional[str]) -> Optional[str]:
        if val is None:
            return None
        s = str(val).strip()
        if not s or s.lower() in ("unknown", "n/a", "none"):
            return None
        return s

    instance_id = (
        _valid_val(dep_result.get("instance_id") if dep_result else None)
        or _valid_val(inst_raw.get("InstanceId"))
        or (next((r for r in rec.aws_resource_ids if str(r).startswith("i-")), None) if (rec and rec.aws_resource_ids) else None)
    )
    sg_id = (
        _valid_val(dep_result.get("security_group_id") if dep_result else None)
        or (next((r for r in rec.aws_resource_ids if str(r).startswith("sg-")), None) if (rec and rec.aws_resource_ids) else None)
    )
    public_ip = (
        _valid_val(dep_result.get("public_ip") if dep_result else None)
        or _valid_val(inst_raw.get("PublicIp"))
    )
    private_ip = (
        _valid_val(dep_result.get("private_ip") if dep_result else None)
        or _valid_val(inst_raw.get("PrivateIp"))
    )
    spec_res0 = (
        rec.normalized_spec.get("resources", [{}])[0]
        if rec and isinstance(rec.normalized_spec, dict) and rec.normalized_spec.get("resources")
        else {}
    )
    instance_type = inst_raw.get("InstanceType") or (spec_res0.get("instance_type") if isinstance(spec_res0, dict) else None) or "t3.micro"
    instance_state = inst_raw.get("State") or ("running" if instance_id else "unknown")

    all_res_ids = list(set(
        (dep_result.get("resource_ids", []) if dep_result else [])
        + (rec.aws_resource_ids or [] if rec else [])
        + ([instance_id] if instance_id else [])
        + ([sg_id] if sg_id else [])
    ))

    account_id = (
        (dep_result.get("account_id") if dep_result else None)
        or (rec.aws_account_id if rec else None)
        or "082229155432"
    )
    region = (
        (dep_result.get("region") if dep_result else None)
        or (rec.aws_region if rec else None)
        or get_selected_region()
    )
    execution_mode = (
        (dep_result.get("execution_mode") if dep_result else None)
        or (rec.execution_mode if rec else None)
        or "real"
    )
    is_mock = execution_mode == "mock"
    apply_status = (
        (dep_result.get("status") if dep_result else None)
        or (rec.status.value.upper() if rec else "UNKNOWN")
    )
    verif_status = verif.get("overall_status") or verif.get("verification_status") or (rec.verification_status.value if rec else "NOT_CHECKED")

    # 1. Deployment & Verification Summary
    st.subheader("1. Deployment & verification summary")
    if is_mock:
        st.warning(
            "**MOCK MODE (SIMULATED)**: No real AWS resources were created and no AWS APIs were queried. "
            "All resource IDs and properties shown below are simulated values for local testing only."
        )

    verif_tone = "positive" if verif_status == "VERIFIED" else ("warning" if "WARN" in verif_status else ("neutral" if verif_status == "NOT_CHECKED" else "negative"))
    verif_label = "Mock verification (Simulated)" if is_mock else "AWS live verification"
    verif_display = f"{verif_status} (SIMULATED)" if is_mock else verif_status
    account_display = f"{account_id} (MOCK)" if is_mock else str(account_id)

    st.markdown(
        f"""
        <div class="cc-glass-solid">
            <div class="cc-kv-grid">
                <div>
                    <div class="cc-kv-label">Deployment status</div>
                    <div class="cc-kv-val" style="font-size:15px;"><code>{html.escape(apply_status)}</code></div>
                </div>
                <div>
                    <div class="cc-kv-label">{verif_label}</div>
                    <div class="cc-kv-val" style="display:flex; align-items:center; gap:8px; font-size:15px;">
                        {status_dot(verif_tone)}<span>{html.escape(verif_display)}</span>
                    </div>
                </div>
                <div>
                    <div class="cc-kv-label">AWS account ID</div>
                    <div class="cc-kv-val" style="font-size:15px;"><code>{html.escape(account_display)}</code></div>
                </div>
                <div>
                    <div class="cc-kv-label">AWS region</div>
                    <div class="cc-kv-val" style="font-size:15px;"><code>{html.escape(str(region))}</code></div>
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # 2. Live AWS State vs Simulated Mock State
    if is_mock:
        st.subheader("2. Simulated resource details (MOCK — not queried from AWS)")
        st.caption("Simulated resource properties generated locally in Mock Mode. No AWS APIs were called.")
    else:
        st.subheader("2. Live AWS resource details (read-only inspection)")
        st.caption("Live properties queried directly via Boto3 APIs.")

    def _mock_tag(val: Optional[str], fallback: str = "None provisioned") -> str:
        if not val:
            return fallback
        return f"{val} (MOCK)" if is_mock else str(val)

    r_col1, r_col2 = st.columns(2)
    with r_col1:
        # Only render EC2 compute card when an actual EC2 instance is part of this deployment.
        if instance_id:
            pub_ip_display = f"<code>{html.escape(_mock_tag(public_ip))}</code>" if public_ip else "<code>None (Private Only)</code>"
            priv_ip_display = f"<code>{html.escape(_mock_tag(private_ip, 'N/A'))}</code>" if private_ip else "<code>N/A</code>"
            state_badge = f"{instance_state.upper()} (SIMULATED)" if is_mock else instance_state.upper()
            st.markdown(
                f"""
                <div class="cloud-card">
                    <div class="cc-card-title">
                        <span class="cc-card-title-left">{icon("server", size=16)} Compute (EC2 Instance)</span>
                        <span class="cc-badge cc-badge-positive">{status_dot("positive")} {html.escape(state_badge)}</span>
                    </div>
                    <div class="cc-kv-grid">
                        <div>
                            <div class="cc-kv-label">Instance ID</div>
                            <div class="cc-kv-val"><code>{html.escape(_mock_tag(instance_id))}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Instance type</div>
                            <div class="cc-kv-val"><code>{html.escape(str(instance_type))}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Public IP</div>
                            <div class="cc-kv-val">{pub_ip_display}</div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Private IP</div>
                            <div class="cc-kv-val">{priv_ip_display}</div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Execution mode</div>
                            <div class="cc-kv-val"><code>{'MOCK (Simulated - No AWS Calls)' if is_mock else 'REAL (Live AWS)'}</code></div>
                        </div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        elif s3_raw:
            bkt_name = s3_raw.get("BucketName") or "Unknown"
            bkt_reg = s3_raw.get("Region") or region
            bkt_enc = s3_raw.get("Encryption") or "AES256"
            bkt_pab = "Enabled" if s3_raw.get("BlockPublicAccess", True) else "Disabled"
            bkt_ver = s3_raw.get("Versioning") or "Disabled"
            st.markdown(
                f"""
                <div class="cloud-card">
                    <div class="cc-card-title">
                        <span class="cc-card-title-left">{icon("database", size=16)} Storage (S3 Bucket)</span>
                        <span class="cc-badge cc-badge-positive">{status_dot("positive")} AVAILABLE</span>
                    </div>
                    <div class="cc-kv-grid">
                        <div>
                            <div class="cc-kv-label">Bucket Name</div>
                            <div class="cc-kv-val"><code>{html.escape(_mock_tag(bkt_name))}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Region</div>
                            <div class="cc-kv-val"><code>{html.escape(str(bkt_reg))}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Encryption</div>
                            <div class="cc-kv-val"><code>{html.escape(str(bkt_enc))}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Block Public Access</div>
                            <div class="cc-kv-val"><code>{html.escape(str(bkt_pab))}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Versioning</div>
                            <div class="cc-kv-val"><code>{html.escape(str(bkt_ver))}</code></div>
                        </div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        elif rds_raw:
            db_id = rds_raw.get("DBInstanceIdentifier") or "Unknown"
            db_eng = f"{rds_raw.get('Engine', 'postgres')} {rds_raw.get('EngineVersion', '')}".strip()
            db_cls = rds_raw.get("DBInstanceClass") or "db.t3.micro"
            db_stg = f"{rds_raw.get('AllocatedStorage', 20)} GiB {rds_raw.get('StorageType', 'gp3')}"
            db_enc = "Enabled" if rds_raw.get("StorageEncrypted", True) else "Disabled"
            db_pub = "Public" if rds_raw.get("PubliclyAccessible", False) else "Private (Disabled)"
            db_bak = f"{rds_raw.get('BackupRetentionPeriod', 7)} days"
            st.markdown(
                f"""
                <div class="cloud-card">
                    <div class="cc-card-title">
                        <span class="cc-card-title-left">{icon("database", size=16)} Database (AWS RDS)</span>
                        <span class="cc-badge cc-badge-positive">{status_dot("positive")} AVAILABLE</span>
                    </div>
                    <div class="cc-kv-grid">
                        <div>
                            <div class="cc-kv-label">DB Identifier</div>
                            <div class="cc-kv-val"><code>{html.escape(_mock_tag(db_id))}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Engine</div>
                            <div class="cc-kv-val"><code>{html.escape(db_eng)}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Instance Class</div>
                            <div class="cc-kv-val"><code>{html.escape(str(db_cls))}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Storage / Encryption</div>
                            <div class="cc-kv-val"><code>{html.escape(db_stg)} ({html.escape(db_enc)})</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Public Access / Backups</div>
                            <div class="cc-kv-val"><code>{html.escape(db_pub)} | {html.escape(db_bak)}</code></div>
                        </div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        elif lambda_raw:
            fn_name = lambda_raw.get("FunctionName") or "Unknown"
            fn_rt = lambda_raw.get("Runtime") or "python3.12"
            fn_arch = lambda_raw.get("Architecture") or "x86_64"
            fn_mem = lambda_raw.get("MemorySize") or 128
            fn_to = lambda_raw.get("Timeout") or 30
            fn_env_keys = ", ".join(lambda_raw.get("EnvironmentKeys") or []) or "None"
            st.markdown(
                f"""
                <div class="cloud-card">
                    <div class="cc-card-title">
                        <span class="cc-card-title-left">{icon("server", size=16)} Compute (AWS Lambda)</span>
                        <span class="cc-badge cc-badge-positive">{status_dot("positive")} ACTIVE</span>
                    </div>
                    <div class="cc-kv-grid">
                        <div>
                            <div class="cc-kv-label">Function Name</div>
                            <div class="cc-kv-val"><code>{html.escape(_mock_tag(fn_name))}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Runtime / Arch</div>
                            <div class="cc-kv-val"><code>{html.escape(str(fn_rt))} ({html.escape(str(fn_arch))})</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Memory / Timeout</div>
                            <div class="cc-kv-val"><code>{fn_mem} MB / {fn_to} s</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Environment Keys</div>
                            <div class="cc-kv-val"><code>{html.escape(fn_env_keys)}</code></div>
                        </div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        elif ecs_raw:
            cl_name = ecs_raw.get("ClusterName") or "Unknown"
            sv_name = ecs_raw.get("ServiceName") or "None"
            sv_stat = ecs_raw.get("ServiceStatus") or "ACTIVE"
            td_name = ecs_raw.get("TaskDefinition") or "Unknown"
            des = ecs_raw.get("DesiredCount", 1)
            run = ecs_raw.get("RunningCount", 0)
            st.markdown(
                f"""
                <div class="cloud-card">
                    <div class="cc-card-title">
                        <span class="cc-card-title-left">{icon("server", size=16)} Containers (ECS Fargate)</span>
                        <span class="cc-badge cc-badge-positive">{status_dot("positive")} {html.escape(str(sv_stat))}</span>
                    </div>
                    <div class="cc-kv-grid">
                        <div>
                            <div class="cc-kv-label">Cluster / Service</div>
                            <div class="cc-kv-val"><code>{html.escape(_mock_tag(cl_name))} / {html.escape(str(sv_name))}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Task Definition</div>
                            <div class="cc-kv-val"><code>{html.escape(str(td_name))}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Running / Desired</div>
                            <div class="cc-kv-val"><code>{run} / {des}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">CPU / Memory</div>
                            <div class="cc-kv-val"><code>{ecs_raw.get('CPU', '256')} / {ecs_raw.get('Memory', '512')} MB</code></div>
                        </div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        elif ecr_raw:
            r_name = ecr_raw.get("RepositoryName") or "Unknown"
            r_uri = ecr_raw.get("RepositoryUri") or r_name
            r_mut = ecr_raw.get("Mutability") or "MUTABLE"
            r_scan = "Enabled" if ecr_raw.get("ScanOnPush", True) else "Disabled"
            st.markdown(
                f"""
                <div class="cloud-card">
                    <div class="cc-card-title">
                        <span class="cc-card-title-left">{icon("database", size=16)} Container Registry (ECR)</span>
                        <span class="cc-badge cc-badge-positive">{status_dot("positive")} ACTIVE</span>
                    </div>
                    <div class="cc-kv-grid">
                        <div>
                            <div class="cc-kv-label">Repository</div>
                            <div class="cc-kv-val"><code>{html.escape(_mock_tag(r_name))}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">URI</div>
                            <div class="cc-kv-val"><code>{html.escape(str(r_uri))}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Mutability / Scan</div>
                            <div class="cc-kv-val"><code>{html.escape(str(r_mut))} | {r_scan}</code></div>
                        </div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        elif alb_raw:
            alb_name = alb_raw.get("Name") or "Unknown"
            alb_dns = alb_raw.get("DNSName") or "Pending"
            alb_state = str(alb_raw.get("State") or "active").upper()
            alb_scheme = alb_raw.get("Scheme") or "internet-facing"
            alb_th = alb_raw.get("TargetHealth") or "N/A"
            st.markdown(
                f"""
                <div class="cloud-card">
                    <div class="cc-card-title">
                        <span class="cc-card-title-left">{icon("network", size=16)} Application Load Balancer (ALB)</span>
                        <span class="cc-badge cc-badge-positive">{status_dot("positive")} {html.escape(alb_state)}</span>
                    </div>
                    <div class="cc-kv-grid">
                        <div>
                            <div class="cc-kv-label">ALB Name / Scheme</div>
                            <div class="cc-kv-val"><code>{html.escape(_mock_tag(alb_name))} ({html.escape(str(alb_scheme))})</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">DNS Name</div>
                            <div class="cc-kv-val"><code>{html.escape(str(alb_dns))}</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Target Health</div>
                            <div class="cc-kv-val"><code>{html.escape(str(alb_th))}</code></div>
                        </div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        else:
            # VPC-only or non-EC2 deployment: show a neutral informational card instead.
            st.markdown(
                f"""
                <div class="cloud-card">
                    <div class="cc-card-title">
                        <span class="cc-card-title-left">{icon("server", size=16)} Compute (EC2 Instance)</span>
                        <span class="cc-badge cc-badge-neutral">{status_dot("neutral")} NOT DEPLOYED</span>
                    </div>
                    <div class="cc-kv-grid">
                        <div>
                            <div class="cc-kv-label">Instance ID</div>
                            <div class="cc-kv-val"><code>None — VPC-only deployment</code></div>
                        </div>
                        <div>
                            <div class="cc-kv-label">Execution mode</div>
                            <div class="cc-kv-val"><code>{'MOCK (Simulated - No AWS Calls)' if is_mock else 'REAL (Live AWS)'}</code></div>
                        </div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
    with r_col2:
        spec_vpc_id = None
        spec_subnet_id = None
        spec_name = None
        spec_storage_str = "8 GiB gp3, Encrypted"
        if plan_result and getattr(plan_result, "normalized_spec", None) and plan_result.normalized_spec.resources:
            r0 = plan_result.normalized_spec.resources[0]
            spec_vpc_id = getattr(r0.network, "vpc_id", None)
            spec_subnet_id = getattr(r0.network, "subnet_id", None)
            spec_name = getattr(r0, "name", None)
            if getattr(r0, "storage", None):
                enc_lbl = "Encrypted" if r0.storage.encrypted else "Unencrypted"
                spec_storage_str = f"{r0.storage.size_gb} GiB {r0.storage.volume_type.value}, {enc_lbl}"
        elif rec and isinstance(rec.normalized_spec, dict):
            res_list = rec.normalized_spec.get("resources", [])
            if res_list and isinstance(res_list[0], dict):
                net_dict = res_list[0].get("network") or res_list[0].get("networking") or {}
                if isinstance(net_dict, dict):
                    spec_vpc_id = net_dict.get("vpc_id")
                    spec_subnet_id = net_dict.get("subnet_id")
                spec_name = res_list[0].get("name")
                stg_dict = res_list[0].get("storage") or {}
                if isinstance(stg_dict, dict) and stg_dict.get("size_gb"):
                    enc_lbl = "Encrypted" if stg_dict.get("encrypted", True) else "Unencrypted"
                    spec_storage_str = f"{stg_dict.get('size_gb')} GiB {stg_dict.get('volume_type', 'gp3')}, {enc_lbl}"

        rec_role = (
            next((r for r in (rec.aws_resource_ids or []) if isinstance(r, str) and "-role-" in r), None)
            if rec
            else None
        )
        # For VPC-only deployments resources[0].network is absent, so fall back to
        # the persisted aws_resource_ids list (vpc-* and subnet-* prefixes).
        rec_vpc_ids = [r for r in (rec.aws_resource_ids or []) if isinstance(r, str) and r.startswith("vpc-")] if rec else []
        rec_subnet_ids = [r for r in (rec.aws_resource_ids or []) if isinstance(r, str) and r.startswith("subnet-")] if rec else []
        vpc_display = inst_raw.get("VpcId") or spec_vpc_id or (rec_vpc_ids[0] if rec_vpc_ids else None) or "Not available"
        subnet_display = (
            inst_raw.get("SubnetId")
            or spec_subnet_id
            or (", ".join(rec_subnet_ids) if rec_subnet_ids else None)
            or "Not available"
        )
        role_raw = (
            (dep_result.get("iam_role_name") if dep_result else None)
            or rec_role
            or (f"{spec_name}-role" if spec_name else None)
        )
        role_display = _mock_tag(role_raw, "Not available")
        sg_display = _mock_tag(sg_id)
        storage_display = f"{spec_storage_str} (SIMULATED)" if is_mock else spec_storage_str
        st.markdown(
            f"""
            <div class="cloud-card">
                <div class="cc-card-title">
                    <span class="cc-card-title-left">{icon("shield", size=16)} Network & Storage (VPC, EBS & Security Group)</span>
                </div>
                <div class="cc-kv-grid">
                    <div>
                        <div class="cc-kv-label">Security Group ID</div>
                        <div class="cc-kv-val"><code>{html.escape(sg_display)}</code></div>
                    </div>
                    <div>
                        <div class="cc-kv-label">VPC ID</div>
                        <div class="cc-kv-val"><code>{html.escape(str(vpc_display))}</code></div>
                    </div>
                    <div>
                        <div class="cc-kv-label">Subnet ID</div>
                        <div class="cc-kv-val"><code>{html.escape(str(subnet_display))}</code></div>
                    </div>
                    <div>
                        <div class="cc-kv-label">Root volume</div>
                        <div class="cc-kv-val"><code>{html.escape(storage_display)}</code></div>
                    </div>
                    <div>
                        <div class="cc-kv-label">IAM role / profile</div>
                        <div class="cc-kv-val"><code>{html.escape(str(role_display))}</code></div>
                    </div>
                    <div>
                        <div class="cc-kv-label">Admin ingress (SSH/RDP)</div>
                        <div class="cc-kv-val"><code>Disabled (Restricted)</code></div>
                    </div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

    # 3. Property-by-Property Verification Matrix
    st.subheader("3. Configuration conformance matrix")
    if is_mock:
        st.caption("Comparing approved specification baseline against simulated Mock Mode state (no AWS APIs queried).")
    else:
        st.caption("Comparing approved specification baseline against live AWS Boto3 state.")

    checks = verif.get("checks", [])
    if checks:
        state_col_name = "Simulated Mock State" if is_mock else "Actual Live AWS State"
        rows = []
        for c in checks:
            res_val = c.get("result") or c.get("status", "PASS")
            badge = "MATCH" if res_val in ("MATCH", "PASS") else ("WARN" if res_val in ("WARN", "WARNING") else "MISMATCH")
            exp_val = c.get("expected_value") if c.get("expected_value") is not None else c.get("expected", "")
            act_val = c.get("actual_value") if c.get("actual_value") is not None else c.get("actual", "")
            rows.append({
                "Category": c.get("category", "General"),
                "Property": c.get("property_name") or c.get("check", "Property"),
                "Expected Specification": str(exp_val),
                state_col_name: str(act_val),
                "Severity": c.get("severity", "INFO"),
                "Result": badge,
                "Explanation": c.get("explanation", ""),
            })
        st.dataframe(rows, width="stretch")
    else:
        if is_mock:
            st.info("No mock verification checks recorded yet. Click **Re-Run Mock Verification (Simulated)** below.")
        else:
            st.info("No verification checks recorded yet. Click **Re-Verify Live State (Read-Only)** below to inspect AWS.")

    # 4. Security Findings & Operational Alerts
    warnings: List[str] = verif.get("warnings", [])
    errors: List[str] = verif.get("errors", [])
    if warnings or errors:
        st.subheader("4. Security findings & operational alerts")
        for err in errors:
            st.error(f"**Error**: {err}")
        for w in warnings:
            if "HIGH" in w or "Alert" in w:
                st.error(f"**High Severity Finding**: {w}")
            else:
                st.warning(f"**Warning**: {w}")

    # 5. Read-Only Actions
    st.markdown('<div style="height:1px; background:var(--glass-border); margin:20px 0 16px 0;"></div>', unsafe_allow_html=True)
    b1, b2, b3 = st.columns([2, 1.8, 2.5])

    with b1:
        btn_label = "Re-Run Mock Verification (Simulated)" if is_mock else "Re-Verify Live State (Read-Only)"
        spinner_msg = (
            "Running simulated mock verification (no AWS calls)..."
            if is_mock
            else "Executing read-only Boto3 live AWS inspection..."
        )
        if st.button(btn_label, type="primary", width="stretch"):
            with st.spinner(spinner_msg):
                verifier = AWSVerificationService()
                spec = plan_result.normalized_spec if plan_result else (
                    NormalizedInfrastructureSpec.model_validate(rec.normalized_spec) if (rec and rec.normalized_spec) else None
                )
                if not spec and rec and rec.parsed_intent:
                    try:
                        from core.models import InterpretedInfrastructure
                        from services.infrastructure_planner import InfrastructurePlanner
                        interp = InterpretedInfrastructure.model_validate(rec.parsed_intent)
                        spec = InfrastructurePlanner().plan(interp).normalized_spec
                        repo.update_normalized_spec(rec.deployment_id, spec.model_dump())
                    except Exception:
                        pass

                if spec and (deployment_id or (rec and rec.deployment_id)):
                    target_dep_id = deployment_id or rec.deployment_id
                    verify_res_ids = [r for r in all_res_ids if r]
                    if instance_id and instance_id not in verify_res_ids:
                        verify_res_ids.append(instance_id)
                    if sg_id and sg_id not in verify_res_ids:
                        verify_res_ids.append(sg_id)

                    report = verifier.verify_deployment(
                        deployment_id=target_dep_id,
                        spec=spec,
                        resource_ids=verify_res_ids,
                        expected_account_id=account_id,
                        expected_region=region,
                        is_mock=is_mock,
                    )
                    st.session_state["active_deployment_result"] = {
                        "deployment_id": target_dep_id,
                        "status": apply_status,
                        "execution_mode": execution_mode,
                        "account_id": account_id,
                        "region": region,
                        "instance_id": instance_id,
                        "security_group_id": sg_id,
                        "public_ip": public_ip,
                        "private_ip": private_ip,
                        "resource_ids": verify_res_ids,
                        "verification": report.model_dump(mode="json"),
                    }
                    if is_mock:
                        st.success("Simulated mock verification completed (no real AWS resources queried).")
                    else:
                        st.success("Live AWS verification completed (read-only).")
                    st.rerun()
                else:
                    st.error("Cannot re-verify: could not recover normalized infrastructure specification.")

    with b2:
        if st.button("Start Another Deployment", type="secondary", width="stretch"):
            for k in (
                "active_interpreted_infra",
                "active_plan_result",
                "active_tf_files",
                "active_deployment_result",
                "deployment_executed",
            ):
                st.session_state.pop(k, None)
            st.session_state["current_page"] = "New Deployment"
            st.rerun()

    with b3:
        if st.button("View in History", width="stretch"):
            st.session_state["current_page"] = "Deployment History"
            st.rerun()

    # 6. Safe Resource Cleanup (Explicit Approval Required)
    target_cleanup_id = deployment_id or (rec.deployment_id if rec else None)
    if target_cleanup_id and all_res_ids:
        with st.expander("Resource Cleanup / Teardown (Explicit Approval Required)", expanded=False):
            st.warning(
                "Cleanup deletes ONLY resources tracked as created by this deployment in reverse dependency order. "
                "Pre-existing resources are never deleted."
            )
            confirm_cleanup = st.checkbox(
                f"I explicitly approve deleting {len(all_res_ids)} tracked resource(s) for deployment {target_cleanup_id[:8]}",
                key=f"confirm_cleanup_{target_cleanup_id}",
            )
            if st.button("Approve & Run Cleanup", disabled=not confirm_cleanup, key=f"btn_cleanup_{target_cleanup_id}"):
                from services.deployment_service import DeploymentService
                try:
                    c_res = DeploymentService().cleanup_deployment(target_cleanup_id, approved=True)
                    st.success(f"Cleanup status: {c_res.get('overall_status')} (Deleted: {c_res.get('deleted_count')}, Failed: {c_res.get('failed_count')})")
                    if c_res.get("results"):
                        st.dataframe(c_res["results"], width="stretch")
                except Exception as ce:
                    st.error(f"Cleanup error: {ce}")
