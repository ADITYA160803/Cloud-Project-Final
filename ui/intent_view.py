import re
from typing import List, Optional
import streamlit as st
from core.models import DeploymentMode, InterpretedInfrastructure, SubnetClassification
from database.repository import DeploymentRepository
from services.aws_auth_service import aws_auth_service
from services.dependency_resolver import DependencyResolver
from ui.theme import icon, render_stepper, render_top_header


def recalculate_missing_details(
    missing_info: Optional[List[str]],
    vpc_id: Optional[str],
    subnet_id: Optional[str],
    is_vpc_valid: bool = True,
    is_subnet_valid: bool = True,
    has_ssh: bool = False,
    ssh_input: Optional[str] = None,
    is_ssh_valid: bool = True,
) -> List[str]:
    """Recalculates missing details list dynamically from currently validated VPC and subnet selections.

    Removes VPC and Subnet missing detail items as soon as valid IDs are present.
    Adds them if IDs are missing or invalid.
    Preserves any other non-network missing details.
    """
    cleaned: List[str] = []

    if missing_info:
        for m in missing_info:
            low = m.lower()
            if "vpc" in low or "subnet" in low or "ssh" in low or "networking" in low or "deployment mode" in low:
                continue
            cleaned.append(m)

    if not vpc_id or not is_vpc_valid:
        cleaned.append("Existing VPC ID or selection required")

    if not subnet_id or not is_subnet_valid:
        cleaned.append("Existing Subnet ID or selection required")

    if has_ssh and (not ssh_input or not is_ssh_valid):
        cleaned.append("Trusted SSH Ingress CIDR required")

    return cleaned


def render_intent_view():
    """Renders Page 3: Infrastructure Intent / Parsed Output."""
    render_top_header("Infrastructure Intent")

    interpreted: Optional[InterpretedInfrastructure] = st.session_state.get("active_interpreted_infra")

    if not interpreted:
        st.info("No active infrastructure intent found. Submit a request in **New Deployment** first.")
        if st.button("Go to New Deployment", type="primary"):
            st.session_state["current_page"] = "New Deployment"
            st.rerun()
        return

    render_stepper([
        ("Intent", "active"),
        ("Design", "pending"),
        ("Plan", "pending"),
        ("Deploy", "pending"),
        ("Verify", "pending"),
    ])

    st.markdown(
        '<div style="color:var(--text-secondary); font-size:14px; margin-bottom:16px;">'
        'Review the structured requirements interpreted from your request before cost estimation and planning.'
        '</div>',
        unsafe_allow_html=True,
    )

    if interpreted.requires_clarification:
        st.warning(f"**Clarification Needed**: {interpreted.clarification_question or 'Missing critical details.'}")

    active_identity = aws_auth_service.get_active_identity()
    if not aws_auth_service.get_active_credentials() and "aws_credentials" in st.session_state:
        aws_auth_service.set_active_credentials(
            st.session_state["aws_credentials"],
            st.session_state.get("aws_identity"),
        )
        active_identity = aws_auth_service.get_active_identity()

    if active_identity and active_identity.is_valid and not aws_auth_service.get_active_credentials():
        st.error(
            f"**AWS Session Expired**: Active session for `{active_identity.profile_name or active_identity.account_id}` "
            "has expired or credentials need to be reloaded. Visit **Settings** to re-authenticate."
        )

    # Lambda does not use the EC2ResourceSpec/network/AMI workflow.
    # Keep Lambda on the service_specs path so EC2-only validation is skipped.
    is_lambda_service = getattr(interpreted.service, "value", str(interpreted.service)).lower() == "lambda"
    res = None if is_lambda_service else (interpreted.resources[0] if interpreted.resources else None)

    if is_lambda_service and not interpreted.service_specs:
        st.error(
            "Lambda configuration is missing. Please return to New Deployment and submit "
            "the Lambda request again so Cloud-Chat can generate a Lambda service specification."
        )
        if st.button("Back to New Deployment", type="primary"):
            st.session_state["current_page"] = "New Deployment"
            st.rerun()
        return
    if not res and interpreted.service_specs:
        st.subheader("Multi-Service Infrastructure Specification")
        for idx, item in enumerate(interpreted.service_specs):
            deps_str = ", ".join(item.depends_on) if item.depends_on else "None"
            st.markdown(
                f"- **{item.service.value.upper()}** (`{item.logical_id}`) — Depends on: `{deps_str}`"
            )
            if item.service.value == "s3" and isinstance(item.config, dict):
                import uuid as _uuid
                c1, c2 = st.columns([3, 1.4])
                with c1:
                    new_bkt = st.text_input(
                        "S3 Bucket Name (globally unique, 3-63 lowercase chars)",
                        value=str(item.config.get("bucket_name") or ""),
                        key=f"s3_bucket_name_{item.logical_id}_{idx}",
                    ).strip()
                    item.config["bucket_name"] = new_bkt
                with c2:
                    st.markdown("<div style='height:26px'></div>", unsafe_allow_html=True)
                    if st.button("Generate Unique Name", key=f"s3_gen_name_{item.logical_id}_{idx}"):
                        reg_slug = re.sub(r"[^a-z0-9-]", "-", (interpreted.region or "ap-south-1").lower())
                        gen_name = f"cloud-chat-{reg_slug}-{_uuid.uuid4().hex[:8]}"[:63]
                        item.config["bucket_name"] = gen_name
                        st.session_state[f"s3_bucket_name_{item.logical_id}_{idx}"] = gen_name
                        if "S3 bucket name required" in interpreted.missing_information:
                            interpreted.missing_information.remove("S3 bucket name required")
                        interpreted.requires_clarification = bool(interpreted.missing_information)
                        st.rerun()

                s1, s2, s3 = st.columns(3)
                with s1:
                    item.config["encrypted"] = st.checkbox(
                        "SSE-S3 Encryption",
                        value=bool(item.config.get("encrypted", True)),
                        key=f"s3_enc_{item.logical_id}_{idx}",
                    )
                with s2:
                    item.config["block_public_access"] = st.checkbox(
                        "Block Public Access",
                        value=bool(item.config.get("block_public_access", True)),
                        key=f"s3_pab_{item.logical_id}_{idx}",
                    )
                with s3:
                    item.config["versioning"] = st.checkbox(
                        "Versioning",
                        value=bool(item.config.get("versioning", False)),
                        key=f"s3_ver_{item.logical_id}_{idx}",
                    )

                if len(item.config.get("bucket_name") or "") >= 3:
                    if "S3 bucket name required" in interpreted.missing_information:
                        interpreted.missing_information.remove("S3 bucket name required")
                    interpreted.requires_clarification = bool(interpreted.missing_information)

            elif item.service.value == "rds" and isinstance(item.config, dict):
                r1, r2, r3 = st.columns(3)
                with r1:
                    item.config["db_identifier"] = st.text_input(
                        "DB Instance Identifier",
                        value=str(item.config.get("db_identifier") or "app-db"),
                        key=f"rds_id_{item.logical_id}_{idx}",
                    ).strip()
                with r2:
                    eng_opts = ["postgres", "mysql"]
                    cur_eng = str(item.config.get("engine") or "postgres").lower()
                    item.config["engine"] = st.selectbox(
                        "Database Engine",
                        options=eng_opts,
                        index=eng_opts.index(cur_eng) if cur_eng in eng_opts else 0,
                        key=f"rds_eng_{item.logical_id}_{idx}",
                    )
                with r3:
                    item.config["instance_class"] = st.text_input(
                        "Instance Class",
                        value=str(item.config.get("instance_class") or "db.t3.micro"),
                        key=f"rds_cls_{item.logical_id}_{idx}",
                    ).strip()

                r4, r5, r6 = st.columns(3)
                with r4:
                    item.config["allocated_storage_gb"] = int(st.number_input(
                        "Storage (GiB)",
                        min_value=20,
                        max_value=65536,
                        value=int(item.config.get("allocated_storage_gb") or 20),
                        key=f"rds_stg_{item.logical_id}_{idx}",
                    ))
                with r5:
                    item.config["backup_retention_period"] = int(st.number_input(
                        "Backup Retention (Days)",
                        min_value=0,
                        max_value=35,
                        value=int(item.config.get("backup_retention_period", 7)),
                        key=f"rds_bak_{item.logical_id}_{idx}",
                    ))
                with r6:
                    item.config["vpc_id"] = st.text_input(
                        "VPC ID (for DB Subnet Group)",
                        value=str(item.config.get("vpc_id") or ""),
                        key=f"rds_vpc_{item.logical_id}_{idx}",
                    ).strip() or None

                c1, c2, c3 = st.columns(3)
                with c1:
                    item.config["storage_encrypted"] = st.checkbox(
                        "Storage Encryption",
                        value=bool(item.config.get("storage_encrypted", True)),
                        key=f"rds_enc_{item.logical_id}_{idx}",
                    )
                with c2:
                    item.config["publicly_accessible"] = st.checkbox(
                        "Publicly Accessible",
                        value=bool(item.config.get("publicly_accessible", False)),
                        key=f"rds_pub_{item.logical_id}_{idx}",
                    )
                with c3:
                    item.config["deletion_protection"] = st.checkbox(
                        "Deletion Protection",
                        value=bool(item.config.get("deletion_protection", True)),
                        key=f"rds_delprot_{item.logical_id}_{idx}",
                    )

                subs_str = st.text_input(
                    "DB Subnet IDs (comma-separated, >=2 Availability Zones required)",
                    value=", ".join(item.config.get("subnet_ids") or []),
                    key=f"rds_subs_{item.logical_id}_{idx}",
                )
                item.config["subnet_ids"] = [s.strip() for s in subs_str.split(",") if s.strip()]
                if item.config.get("vpc_id") and len(item.config["subnet_ids"]) < 2 and not item.config.get("subnet_refs"):
                    st.warning(
                        "AWS RDS requires a DB Subnet Group covering at least **2 Availability Zones**. "
                        "Provide >=2 private subnet IDs across 2 AZs (public subnets are never silently used as private)."
                    )
                elif item.config.get("vpc_id") and len(item.config["subnet_ids"]) >= 2:
                    if "Existing VPC ID required for RDS" in interpreted.missing_information:
                        interpreted.missing_information.remove("Existing VPC ID required for RDS")
                    interpreted.requires_clarification = bool(interpreted.missing_information)

            elif item.service.value == "lambda" and isinstance(item.config, dict):
                import base64 as _b64
                from core.models import SUPPORTED_LAMBDA_RUNTIMES
                l1, l2, l3 = st.columns(3)
                with l1:
                    item.config["function_name"] = st.text_input(
                        "Function Name",
                        value=str(item.config.get("function_name") or "app-function"),
                        key=f"lam_name_{item.logical_id}_{idx}",
                    ).strip()
                with l2:
                    rt_opts = list(SUPPORTED_LAMBDA_RUNTIMES)
                    cur_rt = str(item.config.get("runtime") or "python3.12").lower()
                    item.config["runtime"] = st.selectbox(
                        "Runtime",
                        options=rt_opts,
                        index=rt_opts.index(cur_rt) if cur_rt in rt_opts else rt_opts.index("python3.12"),
                        key=f"lam_rt_{item.logical_id}_{idx}",
                    )
                with l3:
                    arch_opts = ["x86_64", "arm64"]
                    cur_arch = str(item.config.get("architecture") or "x86_64").lower()
                    item.config["architecture"] = st.selectbox(
                        "Architecture",
                        options=arch_opts,
                        index=arch_opts.index(cur_arch) if cur_arch in arch_opts else 0,
                        key=f"lam_arch_{item.logical_id}_{idx}",
                    )

                l4, l5, l6 = st.columns(3)
                with l4:
                    item.config["memory_size"] = int(st.number_input(
                        "Memory (MB)",
                        min_value=128,
                        max_value=10240,
                        value=int(item.config.get("memory_size") or 128),
                        key=f"lam_mem_{item.logical_id}_{idx}",
                    ))
                with l5:
                    item.config["timeout"] = int(st.number_input(
                        "Timeout (seconds)",
                        min_value=1,
                        max_value=900,
                        value=int(item.config.get("timeout") or 10),
                        key=f"lam_to_{item.logical_id}_{idx}",
                    ))
                with l6:
                    item.config["ephemeral_storage_mb"] = int(st.number_input(
                        "Ephemeral Storage (MB)",
                        min_value=512,
                        max_value=10240,
                        value=int(item.config.get("ephemeral_storage_mb") or 512),
                        key=f"lam_eph_{item.logical_id}_{idx}",
                    ))

                uploaded_zip = st.file_uploader(
                    "Upload Lambda Deployment Package (.zip)",
                    type=["zip"],
                    key=f"lam_zip_{item.logical_id}_{idx}",
                )
                if uploaded_zip is not None:
                    item.config["zip_bytes_b64"] = _b64.b64encode(uploaded_zip.getvalue()).decode("ascii")

                if not item.config.get("zip_bytes_b64") and not (item.config.get("s3_bucket") and item.config.get("s3_key")) and not item.config.get("image_uri"):
                    inline_val = st.text_area(
                        "Or paste inline handler code",
                        value=str(item.config.get("inline_code") or ""),
                        height=100,
                        key=f"lam_code_{item.logical_id}_{idx}",
                    )
                    if inline_val.strip():
                        item.config["inline_code"] = inline_val

                has_pkg = bool(
                    item.config.get("zip_bytes_b64")
                    or item.config.get("inline_code")
                    or item.config.get("image_uri")
                    or (item.config.get("s3_bucket") and item.config.get("s3_key"))
                )
                if has_pkg:
                    if "Lambda deployment code or container image required" in interpreted.missing_information:
                        interpreted.missing_information.remove("Lambda deployment code or container image required")
                    interpreted.requires_clarification = bool(interpreted.missing_information)

            elif item.service.value == "ecr" and isinstance(item.config, dict):
                e1, e2 = st.columns(2)
                with e1:
                    item.config["repository_name"] = st.text_input(
                        "ECR Repository Name",
                        value=str(item.config.get("repository_name") or ""),
                        key=f"ecr_name_{item.logical_id}_{idx}",
                    ).strip()
                with e2:
                    mut_opts = ["MUTABLE", "IMMUTABLE"]
                    cur_mut = str(item.config.get("image_tag_mutability") or "MUTABLE").upper()
                    item.config["image_tag_mutability"] = st.selectbox(
                        "Image Tag Mutability",
                        options=mut_opts,
                        index=mut_opts.index(cur_mut) if cur_mut in mut_opts else 0,
                        key=f"ecr_mut_{item.logical_id}_{idx}",
                    )
                ec1, ec2, ec3 = st.columns(3)
                with ec1:
                    item.config["scan_on_push"] = st.checkbox(
                        "Scan on Push",
                        value=bool(item.config.get("scan_on_push", True)),
                        key=f"ecr_scan_{item.logical_id}_{idx}",
                    )
                with ec2:
                    item.config["encrypted"] = st.checkbox(
                        "AES-256 Encryption",
                        value=bool(item.config.get("encrypted", True)),
                        key=f"ecr_enc_{item.logical_id}_{idx}",
                    )
                with ec3:
                    item.config["reuse_existing"] = st.checkbox(
                        "Reuse Existing Repo",
                        value=bool(item.config.get("reuse_existing", False)),
                        key=f"ecr_reuse_{item.logical_id}_{idx}",
                    )
                if item.config.get("repository_name"):
                    if "ECR repository name required" in interpreted.missing_information:
                        interpreted.missing_information.remove("ECR repository name required")
                    interpreted.requires_clarification = bool(interpreted.missing_information)

            elif item.service.value == "ecs" and isinstance(item.config, dict):
                from core.models import FARGATE_CPU_MEMORY_MAP
                c1, c2, c3 = st.columns(3)
                with c1:
                    item.config["cluster_name"] = st.text_input(
                        "ECS Cluster Name",
                        value=str(item.config.get("cluster_name") or "app-cluster"),
                        key=f"ecs_cl_{item.logical_id}_{idx}",
                    ).strip()
                with c2:
                    item.config["service_name"] = st.text_input(
                        "ECS Service Name",
                        value=str(item.config.get("service_name") or "app-service"),
                        key=f"ecs_svc_{item.logical_id}_{idx}",
                    ).strip()
                with c3:
                    item.config["task_family"] = st.text_input(
                        "Task Definition Family",
                        value=str(item.config.get("task_family") or "app-task"),
                        key=f"ecs_fam_{item.logical_id}_{idx}",
                    ).strip()

                c4, c5, c6 = st.columns(3)
                with c4:
                    item.config["image"] = st.text_input(
                        "Container Image URI (or leave blank if ecr_ref)",
                        value=str(item.config.get("image") or ""),
                        key=f"ecs_img_{item.logical_id}_{idx}",
                    ).strip() or None
                with c5:
                    item.config["container_port"] = int(st.number_input(
                        "Container Port",
                        min_value=1,
                        max_value=65535,
                        value=int(item.config.get("container_port") or 80),
                        key=f"ecs_port_{item.logical_id}_{idx}",
                    ))
                with c6:
                    item.config["desired_count"] = int(st.number_input(
                        "Desired Task Count",
                        min_value=0,
                        max_value=100,
                        value=int(item.config.get("desired_count", 1)),
                        key=f"ecs_cnt_{item.logical_id}_{idx}",
                    ))

                f1, f2, f3 = st.columns(3)
                with f1:
                    cpu_opts = list(FARGATE_CPU_MEMORY_MAP.keys())
                    cur_cpu = str(item.config.get("cpu") or "256")
                    chosen_cpu = st.selectbox(
                        "Fargate CPU",
                        options=cpu_opts,
                        index=cpu_opts.index(cur_cpu) if cur_cpu in cpu_opts else 0,
                        key=f"ecs_cpu_{item.logical_id}_{idx}",
                    )
                    item.config["cpu"] = chosen_cpu
                with f2:
                    mem_opts = list(FARGATE_CPU_MEMORY_MAP[chosen_cpu])
                    cur_mem = str(item.config.get("memory") or mem_opts[0])
                    item.config["memory"] = st.selectbox(
                        "Fargate Memory (MB)",
                        options=mem_opts,
                        index=mem_opts.index(cur_mem) if cur_mem in mem_opts else 0,
                        key=f"ecs_mem_{item.logical_id}_{idx}",
                    )
                with f3:
                    st.markdown("<div style='height:26px'></div>", unsafe_allow_html=True)
                    item.config["assign_public_ip"] = st.checkbox(
                        "Assign Public IP (awsvpc)",
                        value=bool(item.config.get("assign_public_ip", False)),
                        key=f"ecs_pub_{item.logical_id}_{idx}",
                    )

                n1, n2 = st.columns(2)
                with n1:
                    subs_txt = st.text_input(
                        "Subnet IDs (comma-separated)",
                        value=", ".join(item.config.get("subnet_ids") or []),
                        key=f"ecs_subs_{item.logical_id}_{idx}",
                    )
                    item.config["subnet_ids"] = [s.strip() for s in subs_txt.split(",") if s.strip()]
                with n2:
                    sgs_txt = st.text_input(
                        "Security Group IDs (comma-separated)",
                        value=", ".join(item.config.get("security_group_ids") or []),
                        key=f"ecs_sgs_{item.logical_id}_{idx}",
                    )
                    item.config["security_group_ids"] = [s.strip() for s in sgs_txt.split(",") if s.strip()]

                if (item.config.get("image") or item.config.get("ecr_ref")) and "Container image URI or ECR reference required for ECS" in interpreted.missing_information:
                    interpreted.missing_information.remove("Container image URI or ECR reference required for ECS")
                if (item.config.get("subnet_ids") or item.config.get("subnet_refs")) and "Existing VPC/Subnet selection required for ECS" in interpreted.missing_information:
                    interpreted.missing_information.remove("Existing VPC/Subnet selection required for ECS")
                interpreted.requires_clarification = bool(interpreted.missing_information)

            elif item.service.value == "alb" and isinstance(item.config, dict):
                a1, a2, a3 = st.columns(3)
                with a1:
                    item.config["name"] = st.text_input(
                        "ALB Name (1-32 chars)",
                        value=str(item.config.get("name") or "app-alb"),
                        key=f"alb_name_{item.logical_id}_{idx}",
                    ).strip()
                with a2:
                    sch_opts = ["internet-facing", "internal"]
                    cur_sch = str(item.config.get("scheme") or "internet-facing").lower()
                    item.config["scheme"] = st.selectbox(
                        "Scheme",
                        options=sch_opts,
                        index=sch_opts.index(cur_sch) if cur_sch in sch_opts else 0,
                        key=f"alb_scheme_{item.logical_id}_{idx}",
                    )
                with a3:
                    item.config["vpc_id"] = st.text_input(
                        "VPC ID",
                        value=str(item.config.get("vpc_id") or ""),
                        key=f"alb_vpc_{item.logical_id}_{idx}",
                    ).strip() or None

                an1, an2 = st.columns(2)
                with an1:
                    alb_subs = st.text_input(
                        "ALB Subnet IDs (comma-separated, >=2 AZs required)",
                        value=", ".join(item.config.get("subnet_ids") or []),
                        key=f"alb_subs_{item.logical_id}_{idx}",
                    )
                    item.config["subnet_ids"] = [s.strip() for s in alb_subs.split(",") if s.strip()]
                with an2:
                    alb_sgs = st.text_input(
                        "ALB Security Group IDs (comma-separated)",
                        value=", ".join(item.config.get("security_group_ids") or []),
                        key=f"alb_sgs_{item.logical_id}_{idx}",
                    )
                    item.config["security_group_ids"] = [s.strip() for s in alb_sgs.split(",") if s.strip()]

                tgs = item.config.setdefault("target_groups", [{"name": "app-tg", "port": 80, "protocol": "HTTP", "target_type": "ip", "health_check_path": "/"}])
                lsts = item.config.setdefault("listeners", [{"protocol": "HTTP", "port": 80}])
                if tgs and isinstance(tgs[0], dict) and lsts and isinstance(lsts[0], dict):
                    t1, t2, t3 = st.columns(3)
                    with t1:
                        tgs[0]["name"] = st.text_input("Target Group Name", value=str(tgs[0].get("name") or "app-tg"), key=f"alb_tg_{item.logical_id}_{idx}").strip()
                    with t2:
                        tgs[0]["port"] = int(st.number_input("Target Port", min_value=1, max_value=65535, value=int(tgs[0].get("port") or 80), key=f"alb_tport_{item.logical_id}_{idx}"))
                    with t3:
                        tgs[0]["health_check_path"] = st.text_input("Health Check Path", value=str(tgs[0].get("health_check_path") or "/"), key=f"alb_hc_{item.logical_id}_{idx}").strip()

                    l1, l2, l3 = st.columns(3)
                    with l1:
                        p_opts = ["HTTP", "HTTPS"]
                        cur_p = str(lsts[0].get("protocol") or "HTTP").upper()
                        lsts[0]["protocol"] = st.selectbox("Listener Protocol", options=p_opts, index=p_opts.index(cur_p) if cur_p in p_opts else 0, key=f"alb_lproto_{item.logical_id}_{idx}")
                    with l2:
                        lsts[0]["port"] = int(st.number_input("Listener Port", min_value=1, max_value=65535, value=int(lsts[0].get("port") or (443 if lsts[0]["protocol"] == "HTTPS" else 80)), key=f"alb_lport_{item.logical_id}_{idx}"))
                    with l3:
                        if lsts[0]["protocol"] == "HTTPS":
                            lsts[0]["certificate_arn"] = st.text_input("ACM Certificate ARN", value=str(lsts[0].get("certificate_arn") or ""), key=f"alb_cert_{item.logical_id}_{idx}").strip() or None

                if len(item.config.get("subnet_ids") or []) >= 2 and "ALB requires at least 2 subnets across 2 Availability Zones" in interpreted.missing_information:
                    interpreted.missing_information.remove("ALB requires at least 2 subnets across 2 Availability Zones")
                if lsts and lsts[0].get("protocol") == "HTTPS" and lsts[0].get("certificate_arn"):
                    if "ACM certificate ARN required for HTTPS ALB listener" in interpreted.missing_information:
                        interpreted.missing_information.remove("ACM certificate ARN required for HTTPS ALB listener")
                interpreted.requires_clarification = bool(interpreted.missing_information)

            with st.expander(f"Configuration: {item.logical_id}", expanded=False):
                st.json(item.config)
        b1, b2, _ = st.columns([1.4, 2.0, 2.6])
        with b1:
            if st.button("Back to Chat"):
                st.session_state["current_page"] = "New Deployment"
                st.rerun()
        with b2:
            if st.button("Continue to Cost & Plan", type="primary", width="stretch", disabled=interpreted.requires_clarification):
                st.session_state["current_page"] = "Cost Estimation"
                st.rerun()
        return

    dep_resolver = DependencyResolver(auth_service=aws_auth_service)

    validation_errors: List[str] = []
    suitability_errors: List[str] = []

    st.markdown(
        f"""
        <div class="cloud-card" style="padding:16px 20px;">
            <div class="cc-card-title" style="margin-bottom:6px;">
                <span class="cc-card-title-left">{icon("network", size=16)} Network infrastructure requirements</span>
                <span class="cc-badge cc-badge-warning">Explicit selection</span>
            </div>
            <div style="font-size:13px; color:var(--text-secondary);">
                Every EC2 deployment must be explicitly assigned to an existing VPC and Subnet. Default VPCs and auto-selected subnets are never silently assumed.
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    cur_mode = res.network.deployment_mode.value if (res and hasattr(res.network, "deployment_mode")) else "PRIVATE"
    mode_options = ["PRIVATE", "PUBLIC"]
    mode_idx = mode_options.index(cur_mode) if cur_mode in mode_options else 0

    mode_col1, mode_col2 = st.columns([1.5, 2.5])
    with mode_col1:
        chosen_mode = st.radio(
            "Deployment networking mode *",
            options=mode_options,
            index=mode_idx,
            horizontal=True,
            help="PUBLIC: Internet-facing workload in a public subnet with an Internet Gateway. PRIVATE: Internal workload in a private or isolated subnet with zero public IP exposure.",
            key="intent_deployment_mode_radio",
        )
        if res:
            res.network.deployment_mode = DeploymentMode(chosen_mode)

    is_private_workload = (chosen_mode == "PRIVATE")

    with mode_col2:
        from services.ai_parser import has_explicit_no_public_ip
        user_forbids_pub_ip = has_explicit_no_public_ip(getattr(interpreted, "user_request", "") or "")
        if not is_private_workload:
            default_pub_ip = False if user_forbids_pub_ip else (bool(res.network.public_ip) if res else False)
            allow_pub_ip = st.checkbox(
                "Assign Public IPv4 Address",
                value=default_pub_ip,
                help="Auto-assigns a public IPv4 address to the instance on launch. Requires an active Internet Gateway.",
                key="intent_public_ip_toggle",
            )
            if user_forbids_pub_ip and allow_pub_ip:
                st.error(
                    "**Public IP Conflict**: Your original request explicitly asked NOT to assign a public IP, "
                    "but 'Assign Public IPv4 Address' is currently checked. Uncheck it to proceed."
                )
                validation_errors.append(
                    "Conflict: Original request forbids public IP assignment, but Public IP checkbox is enabled."
                )
            if res:
                res.network.public_ip = allow_pub_ip
            if allow_pub_ip:
                st.caption("**Internet Accessible**: Auto-assigned public IPv4 address will be provisioned.")
            else:
                st.caption("**No Public IPv4**: Instance will not have a public IPv4 address.")
        else:
            if res:
                res.network.public_ip = False
            st.caption("**Strict Private Mode**: Public IP assignment is permanently disabled.")

    in_col1, in_col2 = st.columns(2)

    # 1. VPC Discovery & Selection
    discovered_vpcs = dep_resolver.discover_vpcs(interpreted.region)
    selected_vpc_id = ""
    is_vpc_valid = False

    with in_col1:
        if discovered_vpcs:
            vpc_options = [v["vpc_id"] for v in discovered_vpcs] + ["manual"]
            vpc_labels = {v["vpc_id"]: v["label"] for v in discovered_vpcs}
            vpc_labels["manual"] = "Enter VPC ID manually..."

            active_vpc = st.session_state.get("intent_selected_vpc") or (res.network.vpc_id if res else "")
            default_idx = 0
            if active_vpc in vpc_options:
                default_idx = vpc_options.index(active_vpc)

            chosen_vpc = st.selectbox(
                "Target VPC *",
                options=vpc_options,
                index=default_idx,
                format_func=lambda x: vpc_labels.get(x, x),
                key="intent_vpc_select",
            )
            if chosen_vpc == "manual":
                cur_val = (res.network.vpc_id or "") if res else ""
                selected_vpc_id = st.text_input(
                    "VPC ID *",
                    value=cur_val if cur_val != "manual" else "",
                    placeholder="vpc-0123456789abcdef0",
                    key="intent_vpc_manual_input",
                ).strip()
            else:
                selected_vpc_id = chosen_vpc
        else:
            cur_vpc = st.session_state.get("intent_selected_vpc") or ((res.network.vpc_id or "").strip() if res else "")
            selected_vpc_id = st.text_input(
                "Target VPC ID *",
                value=cur_vpc,
                placeholder="vpc-0123456789abcdef0",
                help="AWS VPC identifier (e.g. vpc-12345678 or vpc-0123456789abcdef0)",
                key="intent_vpc_text_input",
            ).strip()

        if not selected_vpc_id:
            st.error("Target VPC is required.")
        elif not re.match(r"^vpc-[0-9a-fA-F]{8,17}$", selected_vpc_id):
            st.error("Invalid VPC ID format. Expected `vpc-xxxxxxxx` or `vpc-xxxxxxxxxxxxxxxxx`.")
            validation_errors.append("Invalid VPC ID format.")
        else:
            vpc_ok, vpc_err = dep_resolver._validate_vpc(interpreted.region, selected_vpc_id)
            if not vpc_ok:
                st.error(f"{vpc_err}")
                validation_errors.append(vpc_err)
            else:
                is_vpc_valid = True
                st.session_state["intent_selected_vpc"] = selected_vpc_id
                if res:
                    res.network.vpc_id = selected_vpc_id
                    res.network.use_existing_vpc = True
                for spec_item in (interpreted.service_specs or []):
                    if getattr(spec_item.service, "value", str(spec_item.service)) == "security_group":
                        if isinstance(spec_item.config, dict) and not spec_item.config.get("vpc_ref"):
                            spec_item.config["vpc_id"] = selected_vpc_id

    prev_vpc = st.session_state.get("intent_last_vpc_id")
    if prev_vpc and prev_vpc != selected_vpc_id:
        st.session_state["intent_selected_subnet"] = ""
        if res:
            res.network.subnet_id = ""
            res.network.use_existing_subnet = False
        for key in ("intent_subnet_select", "intent_subnet_manual_input", "intent_subnet_text_input"):
            if key in st.session_state:
                del st.session_state[key]
    st.session_state["intent_last_vpc_id"] = selected_vpc_id

    # 2. Subnet Discovery & Selection
    selected_subnet_id = ""
    is_subnet_valid = False
    subnet_vpc_valid = False

    with in_col2:
        sub_top_col1, sub_top_col2 = st.columns([3, 1])
        with sub_top_col1:
            st.caption("Subnet Classification (Read-Only AWS Discovery)")
        with sub_top_col2:
            if st.button("Refresh", key="btn_refresh_subnets", help="Re-query AWS subnets and route tables"):
                dep_resolver.clear_cache()
                st.rerun()

        discovered_subnets = dep_resolver.discover_subnets(interpreted.region, vpc_id=selected_vpc_id if selected_vpc_id else None)
        if discovered_subnets:
            subnet_options = [""] + [s["subnet_id"] for s in discovered_subnets] + ["manual"]
            subnet_labels = {s["subnet_id"]: s["label"] for s in discovered_subnets}
            subnet_labels[""] = "-- Select a Subnet --"
            subnet_labels["manual"] = "Enter Subnet ID manually..."

            active_sub = st.session_state.get("intent_selected_subnet") or (res.network.subnet_id if res else "")
            default_s_idx = 0
            if active_sub and active_sub in subnet_options:
                default_s_idx = subnet_options.index(active_sub)

            chosen_subnet = st.selectbox(
                "Target Subnet *",
                options=subnet_options,
                index=default_s_idx,
                format_func=lambda x: subnet_labels.get(x, x),
                key="intent_subnet_select",
            )
            if chosen_subnet == "manual":
                cur_s_val = (res.network.subnet_id or "") if res else ""
                selected_subnet_id = st.text_input(
                    "Subnet ID *",
                    value=cur_s_val if cur_s_val != "manual" else "",
                    placeholder="subnet-0123456789abcdef0",
                    key="intent_subnet_manual_input",
                ).strip()
            else:
                selected_subnet_id = chosen_subnet

            if is_private_workload:
                has_private_subnets = any(
                    s.get("classification") in (
                        SubnetClassification.PRIVATE_WITH_NAT.value,
                        SubnetClassification.PRIVATE_WITH_EGRESS_ONLY_IGW.value,
                        SubnetClassification.ISOLATED.value,
                    )
                    for s in discovered_subnets
                )
                if not has_private_subnets:
                    st.error(
                        f"**Missing Infrastructure**: No suitable private subnets found in VPC `{selected_vpc_id}`. "
                        f"All {len(discovered_subnets)} discovered subnet(s) are **PUBLIC** (default route to an Internet Gateway). "
                        "A private workload requires an existing **PRIVATE_WITH_NAT**, **PRIVATE_WITH_EGRESS_ONLY_IGW**, or **ISOLATED** subnet."
                    )
            else:
                has_public_subnets = any(
                    s.get("classification") == SubnetClassification.PUBLIC.value
                    for s in discovered_subnets
                )
                if not has_public_subnets:
                    st.error(
                        f"**Missing Infrastructure**: No suitable public subnets found in VPC `{selected_vpc_id}`. "
                        "A PUBLIC workload requires an existing **PUBLIC** subnet with an active default route to an Internet Gateway (`igw-*`)."
                    )
        else:
            cur_subnet = st.session_state.get("intent_selected_subnet") or ((res.network.subnet_id or "").strip() if res else "")
            selected_subnet_id = st.text_input(
                "Target Subnet ID *",
                value=cur_subnet,
                placeholder="subnet-0123456789abcdef0",
                help="AWS Subnet identifier (e.g. subnet-12345678 or subnet-0123456789abcdef0)",
                key="intent_subnet_text_input",
            ).strip()

        if not selected_subnet_id:
            st.error("Target Subnet is required.")
        elif not re.match(r"^subnet-[0-9a-fA-F]{8,17}$", selected_subnet_id):
            st.error("Invalid Subnet ID format. Expected `subnet-xxxxxxxx` or `subnet-xxxxxxxxxxxxxxxxx`.")
            validation_errors.append("Invalid Subnet ID format.")
        else:
            sub_ok, classification, sub_details, expl = dep_resolver.inspect_and_classify_subnet(
                interpreted.region,
                selected_subnet_id,
                expected_vpc_id=selected_vpc_id if is_vpc_valid else None,
            )
            if not sub_ok:
                st.error(f"{expl}")
                validation_errors.append(expl)
            else:
                is_subnet_valid = True
                subnet_vpc_valid = True
                st.session_state["intent_selected_subnet"] = selected_subnet_id
                if res:
                    res.network.subnet_id = selected_subnet_id
                    res.network.use_existing_subnet = True

                cls_val = classification.value
                rt_id = (sub_details or {}).get("route_table_id") or "N/A"
                map_pub = "Yes" if (sub_details or {}).get("map_public_ip_on_launch") else "No"

                if is_private_workload:
                    if classification == SubnetClassification.PUBLIC:
                        st.error(
                            f"**Unsuitable Subnet**: Subnet `{selected_subnet_id}` is classified as **PUBLIC** ({expl}). "
                            "Select a `PRIVATE_WITH_NAT`, `PRIVATE_WITH_EGRESS_ONLY_IGW`, or `ISOLATED` subnet."
                        )
                        suitability_errors.append(f"Subnet '{selected_subnet_id}' is PUBLIC and unsuitable for a private workload.")
                    elif classification == SubnetClassification.UNKNOWN:
                        st.error(
                            f"**Unsuitable Subnet**: Subnet `{selected_subnet_id}` routing classification is **UNKNOWN** ({expl}). "
                            "A private EC2 workload requires a verified `PRIVATE_WITH_NAT`, `PRIVATE_WITH_EGRESS_ONLY_IGW`, or `ISOLATED` subnet."
                        )
                        suitability_errors.append(f"Subnet '{selected_subnet_id}' classification is UNKNOWN and cannot be verified as private.")
                    elif classification == SubnetClassification.PRIVATE_WITH_NAT:
                        st.success(f"Subnet `{selected_subnet_id}` is **PRIVATE_WITH_NAT** ({expl}). Outbound internet via NAT Gateway; zero inbound exposure.")
                    elif classification == SubnetClassification.PRIVATE_WITH_EGRESS_ONLY_IGW:
                        st.success(f"Subnet `{selected_subnet_id}` is **PRIVATE_WITH_EGRESS_ONLY_IGW** ({expl}). Outbound IPv6 enabled; zero inbound exposure.")
                    elif classification == SubnetClassification.ISOLATED:
                        st.success(f"Subnet `{selected_subnet_id}` is **ISOLATED** ({expl}). Pure internal routing with zero internet access.")
                    else:
                        st.info(f"Route Table: `{rt_id}` | Classification: **{cls_val}** | MapPublicIP: `{map_pub}`\n*{expl}*")
                else:
                    if classification == SubnetClassification.PUBLIC:
                        st.success(f"Subnet `{selected_subnet_id}` is **PUBLIC** ({expl}). Suitable for PUBLIC deployment mode.")
                    elif classification in (
                        SubnetClassification.PRIVATE_WITH_NAT,
                        SubnetClassification.PRIVATE_WITH_EGRESS_ONLY_IGW,
                        SubnetClassification.ISOLATED,
                    ):
                        st.error(
                            f"**Unsuitable Subnet**: Subnet `{selected_subnet_id}` is classified as **{classification.value}** ({expl}). "
                            "A PUBLIC deployment requires a verified PUBLIC subnet with an Internet Gateway (`igw-*`)."
                        )
                        suitability_errors.append(f"Subnet '{selected_subnet_id}' is {classification.value} and cannot be used for a PUBLIC deployment.")
                    else:
                        st.error(
                            f"**Unsuitable Subnet**: Subnet `{selected_subnet_id}` routing classification is **UNKNOWN** ({expl}). "
                            "A PUBLIC deployment requires a verified PUBLIC subnet."
                        )
                        suitability_errors.append(f"Subnet '{selected_subnet_id}' classification is UNKNOWN and cannot be verified as public.")

    if is_vpc_valid and is_subnet_valid and not subnet_vpc_valid and not validation_errors:
        sub_valid, sub_msg = dep_resolver._validate_subnet(
            interpreted.region, selected_subnet_id, selected_vpc_id, require_private=is_private_workload
        )
        if not sub_valid:
            st.error(f"{sub_msg}")
            validation_errors.append(sub_msg)
        else:
            subnet_vpc_valid = True

    # 4. Inbound Network Security (SSH Access)
    st.markdown("##### Inbound network security")
    has_ssh = bool(res and res.network.allowed_ssh_cidrs)
    allow_ssh = st.checkbox(
        "Configure SSH Ingress (Port 22)",
        value=has_ssh,
        help="Default is completely private: zero inbound access. If enabled, provide a trusted administrator CIDR.",
        key="intent_ssh_toggle",
    )
    is_ssh_valid = True
    ssh_input = ""
    if allow_ssh:
        curr_cidr = ", ".join(res.network.allowed_ssh_cidrs) if (res and res.network.allowed_ssh_cidrs) else ""
        ssh_input = st.text_input(
            "Trusted SSH Ingress CIDR *",
            value=curr_cidr,
            placeholder="e.g. 203.0.113.50/32 or 10.0.0.0/16",
            help="Unrestricted 0.0.0.0/0 is strictly prohibited by security guardrails.",
            key="intent_ssh_cidr_input",
        ).strip()
        if not ssh_input:
            st.error("A trusted CIDR is required when SSH access is enabled.")
            is_ssh_valid = False
        elif ssh_input in ("0.0.0.0/0", "::/0"):
            st.error("Unrestricted SSH access (0.0.0.0/0) is prohibited. Provide a specific administrator CIDR.")
            is_ssh_valid = False
            validation_errors.append("Unrestricted SSH prohibited.")
        elif not re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}/\d{1,2}$", ssh_input):
            st.error("Invalid CIDR notation. Expected format like `192.168.1.0/24` or `10.0.0.0/16`.")
            is_ssh_valid = False
            validation_errors.append("Invalid SSH CIDR format.")
        else:
            if res:
                res.network.allowed_ssh_cidrs = [ssh_input]
    else:
        if res:
            res.network.allowed_ssh_cidrs = []
        st.caption("Private mode: zero inbound ports or protocols will be exposed.")

    missing_details = recalculate_missing_details(
        missing_info=interpreted.missing_information,
        vpc_id=selected_vpc_id,
        subnet_id=selected_subnet_id,
        is_vpc_valid=is_vpc_valid,
        is_subnet_valid=(is_subnet_valid and (subnet_vpc_valid if (selected_vpc_id and selected_subnet_id) else False)),
        has_ssh=allow_ssh,
        ssh_input=ssh_input,
        is_ssh_valid=is_ssh_valid,
    )
    interpreted.missing_information = missing_details
    if not missing_details:
        interpreted.requires_clarification = False
        interpreted.clarification_question = None

    st.session_state["active_interpreted_infra"] = interpreted

    dep_id = st.session_state.get("active_deployment_id")
    if dep_id:
        try:
            repo = DeploymentRepository()
            conn = repo._get_conn()
            import json
            with conn:
                conn.execute(
                    "UPDATE deployments SET parsed_intent = ?, updated_at = CURRENT_TIMESTAMP WHERE deployment_id = ?",
                    (json.dumps(interpreted.model_dump()), dep_id)
                )
            conn.close()
        except Exception:
            pass

    # Structured Summary Section
    st.markdown('<div style="height:1px; background:var(--glass-border); margin:16px 0;"></div>', unsafe_allow_html=True)
    st.subheader("Structured requirements summary")

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Service", interpreted.service.value.upper())
    m2.metric("Region", interpreted.region)
    m3.metric("Instance Type", res.instance_type if res else "N/A")
    m4.metric("Storage", f"{res.storage.size_gb if res else 20} GiB ({res.storage.volume_type.value if res else 'gp3'})")

    st.markdown('<div style="height:1px; background:var(--glass-border); margin:16px 0;"></div>', unsafe_allow_html=True)

    c1, c2 = st.columns(2)
    with c1:
        st.markdown("##### Compute & sizing")
        st.write(f"- **Resource Name**: `{res.name if res else 'app-server'}`")
        st.write(f"- **Instance Sizing**: `{res.instance_type if res else 't3.micro'}`")
        st.write(f"- **AMI**: `{res.ami_id or 'Automatic resolution (Amazon Linux 2023)'}`")

        st.markdown("##### Networking")
        mode_val = res.network.deployment_mode.value if (res and hasattr(res.network, "deployment_mode")) else ("PRIVATE" if is_private_workload else "PUBLIC")
        st.write(f"- **Deployment Mode**: `{mode_val}`")
        pub_status = "ENABLED" if (res and res.network.public_ip) else "DISABLED (Private)"
        st.write(f"- **Public IP**: `{pub_status}`")
        vpc_ref = res.network.vpc_id if (res and res.network.vpc_id) else ("Existing VPC (ID required)" if (res and res.network.use_existing_vpc) else "Default VPC")
        subnet_ref = res.network.subnet_id if (res and res.network.subnet_id) else ("Existing Subnet (ID required)" if (res and res.network.use_existing_subnet) else "Auto-selected subnet")
        st.write(f"- **VPC Reference**: `{vpc_ref}`")
        st.write(f"- **Subnet Reference**: `{subnet_ref}`")

    with c2:
        st.markdown("##### Storage (EBS)")
        st.write(f"- **Volume Size**: `{res.storage.size_gb if res else 20} GiB`")
        st.write(f"- **Volume Type**: `{res.storage.volume_type.value if res else 'gp3'}`")
        enc_status = "ENCRYPTED (KMS)" if (res and res.storage.encrypted) else "UNENCRYPTED"
        st.write(f"- **Encryption**: `{enc_status}`")

        if res and res.tags:
            st.markdown("##### Tags")
            st.json(res.tags)

    if interpreted.assumptions:
        st.markdown("##### Applied safe defaults & assumptions")
        for a in interpreted.assumptions:
            st.write(f"- *{a}*")

    if interpreted.missing_information:
        st.markdown("##### Missing details")
        for m in interpreted.missing_information:
            st.write(f"- *{m}*")

    # Action Buttons
    st.markdown('<div style="height:1px; background:var(--glass-border); margin:20px 0 16px 0;"></div>', unsafe_allow_html=True)
    bcol1, bcol2, bcol3 = st.columns([1, 1.8, 2.7])
    with bcol1:
        if st.button("Edit Request"):
            st.session_state["current_page"] = "New Deployment"
            st.rerun()

    has_missing_inputs = bool(interpreted.missing_information)
    has_suitability_errors = bool(suitability_errors)
    has_validation_errors = bool(validation_errors)

    can_continue = (
        not has_missing_inputs
        and not has_suitability_errors
        and not has_validation_errors
        and not interpreted.requires_clarification
    )

    with bcol2:
        if st.button("Confirm & Continue", type="primary", width="stretch", disabled=not can_continue):
            st.session_state["current_page"] = "Cost Estimation"
            st.rerun()

    if not can_continue:
        with bcol3:
            if has_suitability_errors:
                if is_private_workload:
                    st.warning("Cannot continue: Selected subnet is PUBLIC or no private subnets exist in this VPC.")
                else:
                    st.warning("Cannot continue: Selected subnet is not PUBLIC or does not support internet access.")
            elif has_missing_inputs:
                st.warning("Provide all required infrastructure inputs above to continue.")
            else:
                st.warning("Resolve the validation issues above to continue.")
