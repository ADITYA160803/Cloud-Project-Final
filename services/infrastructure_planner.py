import re
from typing import Any, Dict, List, Optional, Tuple
from core.exceptions import ValidationError
from core.models import (
    ALBSpec,
    AMIResolutionResult,
    AWSService,
    CloudWatchLogGroupSpec,
    CostEstimate,
    DependencyItem,
    DependencyStatus,
    EC2ResourceSpec,
    ECRRepositorySpec,
    ECSSpec,
    IAMRoleSpec,
    InterpretedInfrastructure,
    LambdaSpec,
    NetworkSpec,
    NormalizedEC2Spec,
    NormalizedInfrastructureSpec,
    PlannerReadinessStatus,
    PlannerResult,
    RDSSpec,
    S3BucketSpec,
    SecurityGroupSpec,
    ServiceResourceItem,
    StorageSpec,
    VPCSpec,
    VolumeType,
)
from services.ami_resolver import AMIResolver
from services.dependency_resolver import DependencyResolver
from services.cost_estimator import CostEstimator


class InfrastructurePlanner:
    """Transforms interpreted natural-language requirements into a normalized,

    validated, and cost-estimated infrastructure specification.
    """

    def __init__(
        self,
        ami_resolver: Optional[AMIResolver] = None,
        dependency_resolver: Optional[DependencyResolver] = None,
        cost_estimator: Optional[CostEstimator] = None,
    ):
        self.ami_resolver = ami_resolver or AMIResolver()
        self.dependency_resolver = dependency_resolver or DependencyResolver()
        self.cost_estimator = cost_estimator or CostEstimator()

    SERVICE_PRIORITY: Dict[AWSService, int] = {
        AWSService.VPC: 10,
        AWSService.SECURITY_GROUP: 20,
        AWSService.IAM: 30,
        AWSService.CLOUDWATCH: 40,
        AWSService.ECR: 50,
        AWSService.S3: 60,
        AWSService.RDS: 70,
        AWSService.ALB: 75,
        AWSService.EC2: 80,
        AWSService.LAMBDA: 90,
        AWSService.ECS: 100,
    }

    SERVICE_MODELS: Dict[AWSService, Any] = {
        AWSService.VPC: VPCSpec,
        AWSService.SECURITY_GROUP: SecurityGroupSpec,
        AWSService.IAM: IAMRoleSpec,
        AWSService.S3: S3BucketSpec,
        AWSService.RDS: RDSSpec,
        AWSService.LAMBDA: LambdaSpec,
        AWSService.ECR: ECRRepositorySpec,
        AWSService.ECS: ECSSpec,
        AWSService.CLOUDWATCH: CloudWatchLogGroupSpec,
        AWSService.ALB: ALBSpec,
        AWSService.EC2: EC2ResourceSpec,
    }

    def plan(self, interpreted: InterpretedInfrastructure) -> PlannerResult:
        """Main planning pipeline for converting interpreted requirements into a complete deployment plan."""
        validation_errors: List[str] = []
        assumptions: List[str] = list(interpreted.assumptions)
        missing_info: List[str] = list(interpreted.missing_information)

        if interpreted.service_specs:
            return self._plan_multi_service(interpreted, validation_errors, assumptions, missing_info)

        if not interpreted.resources:
            validation_errors.append("No resources defined in interpreted infrastructure.")
            return PlannerResult(
                readiness=PlannerReadinessStatus.VALIDATION_FAILED,
                validation_errors=validation_errors,
                assumptions=assumptions,
                missing_information=missing_info,
            )

        # Focus initially on EC2 (Milestone 3 primary objective)
        res = interpreted.resources[0]
        from services.region_service import get_selected_region
        target_region = (interpreted.region or "").strip() or get_selected_region()

        # 1. Validate instance sizing, storage constraints, and public IP intent
        self._validate_instance_and_storage(res, validation_errors)
        from services.ai_parser import has_explicit_no_public_ip, infer_os_preference
        if has_explicit_no_public_ip(interpreted.user_request) and res.network.public_ip:
            validation_errors.append(
                "Conflict: User request explicitly specifies no public IP, but public_ip=True is set."
            )

        # 2. Resolve AMI
        os_preference = infer_os_preference(interpreted.user_request, res.os_preference)

        ami_result = self.ami_resolver.resolve(
            region=target_region,
            instance_type=res.instance_type,
            explicit_ami_id=res.ami_id,
            os_preference=os_preference,
        )

        if ami_result.status == "lookup_failed":
            validation_errors.append(ami_result.message or "AMI resolution failed.")

        # 3. Resolve Dependencies
        dependencies = self.dependency_resolver.resolve_dependencies(
            region=target_region,
            resource=res,
            ami_result=ami_result,
        )

        # 4. Check for missing dependency inputs (e.g. existing VPC/subnet selection required)
        for dep in dependencies:
            if dep.status == DependencyStatus.REQUIRES_SELECTION:
                if dep.name not in [m.split()[0] for m in missing_info]:
                    missing_info.append(f"{dep.name} selection or ID required")

        # 5. Cost Estimation
        cost_estimate = self.cost_estimator.estimate_ec2(
            region=target_region,
            resource=res,
        )

        # 6. Build Normalized Infrastructure Spec
        # Ensure canonical Pydantic model instances for storage, network, and ami
        storage_input = res.storage
        if isinstance(storage_input, StorageSpec):
            pass
        elif hasattr(storage_input, "model_dump"):
            storage_input = StorageSpec.model_validate(storage_input.model_dump())
        elif isinstance(storage_input, dict):
            storage_input = StorageSpec.model_validate(storage_input)

        network_input = res.network
        if isinstance(network_input, NetworkSpec):
            pass
        elif hasattr(network_input, "model_dump"):
            network_input = NetworkSpec.model_validate(network_input.model_dump())
        elif isinstance(network_input, dict):
            network_input = NetworkSpec.model_validate(network_input)

        ami_input = ami_result
        if isinstance(ami_input, AMIResolutionResult):
            pass
        elif hasattr(ami_input, "model_dump"):
            ami_input = AMIResolutionResult.model_validate(ami_input.model_dump())
        elif isinstance(ami_input, dict):
            ami_input = AMIResolutionResult.model_validate(ami_input)

        normalized_ec2 = NormalizedEC2Spec(
            name=res.name,
            instance_type=res.instance_type,
            region=target_region,
            ami=ami_input,
            require_imdsv2=getattr(res, "require_imdsv2", True),
            detailed_monitoring=getattr(res, "detailed_monitoring", True),
            storage=storage_input,
            network=network_input,
            tags=res.tags,
        )

        normalized_spec = NormalizedInfrastructureSpec(
            service=interpreted.service,
            region=target_region,
            resources=[normalized_ec2],
            assumptions=assumptions,
            user_request=interpreted.user_request,
        )

        # 7. Evaluate Readiness
        readiness = self._evaluate_readiness(dependencies, validation_errors, ami_result)

        return PlannerResult(
            readiness=readiness,
            normalized_spec=normalized_spec,
            dependencies=dependencies,
            ami_resolution=ami_result,
            cost_estimate=cost_estimate,
            assumptions=assumptions,
            missing_information=missing_info,
            validation_errors=validation_errors,
        )

    def _validate_instance_and_storage(self, res: EC2ResourceSpec, errors: List[str]) -> None:
        """Validates instance type format and storage configuration bounds."""
        # Instance type format check
        if not re.match(r"^[a-z0-9]+\.[a-z0-9]+$", res.instance_type):
            errors.append(f"Invalid EC2 instance type format: '{res.instance_type}' (expected e.g. 't3.micro').")

        # Storage bounds check
        stg = res.storage
        if stg.size_gb < 1 or stg.size_gb > 16384:
            errors.append(f"EBS storage size {stg.size_gb} GiB is out of AWS bounds (must be between 1 and 16,384 GiB).")

        if stg.volume_type == VolumeType.GP3:
            if stg.iops is not None and (stg.iops < 3000 or stg.iops > 16000):
                errors.append(f"gp3 IOPS ({stg.iops}) must be between 3,000 and 16,000.")
            if stg.throughput is not None and (stg.throughput < 125 or stg.throughput > 1000):
                errors.append(f"gp3 throughput ({stg.throughput} MiB/s) must be between 125 and 1,000 MiB/s.")

    def _evaluate_readiness(
        self,
        dependencies: List[DependencyItem],
        validation_errors: List[str],
        ami_result: Any,
    ) -> PlannerReadinessStatus:
        """Determines overall readiness status based on dependency satisfaction and validation errors."""
        if validation_errors:
            return PlannerReadinessStatus.VALIDATION_FAILED

        # Check if any required dependency requires user selection (e.g. existing VPC/subnet)
        requires_selection = any(
            dep.required and dep.status == DependencyStatus.REQUIRES_SELECTION
            for dep in dependencies
        )
        if requires_selection:
            return PlannerReadinessStatus.NEEDS_USER_INPUT

        # Check if AMI lookup was unavailable due to missing credentials
        if ami_result.status == "unresolved":
            return PlannerReadinessStatus.AWS_LOOKUP_UNAVAILABLE

        # Check for any unresolved required dependency
        unresolved = any(
            dep.required and dep.status == DependencyStatus.UNRESOLVED
            for dep in dependencies
        )
        if unresolved:
            return PlannerReadinessStatus.NEEDS_USER_INPUT

        return PlannerReadinessStatus.READY

    def resolve_service_order(
        self,
        items: List[ServiceResourceItem],
        errors: List[str],
    ) -> Tuple[List[ServiceResourceItem], List[str]]:
        """Validates service configs and topologically sorts resources by explicit and implicit dependencies."""
        by_id: Dict[str, ServiceResourceItem] = {}
        for item in items:
            if item.logical_id in by_id:
                errors.append(f"Duplicate logical_id '{item.logical_id}' in service_specs.")
                return [], []
            model_cls = self.SERVICE_MODELS.get(item.service)
            if not model_cls:
                errors.append(f"Unsupported AWS service '{item.service.value}' for '{item.logical_id}'.")
                continue
            try:
                validated = model_cls.model_validate(item.config)
                item = ServiceResourceItem(
                    logical_id=item.logical_id,
                    service=item.service,
                    depends_on=list(item.depends_on),
                    config=validated.model_dump(mode="json"),
                )
            except Exception as e:
                errors.append(f"Invalid specification for {item.service.value} '{item.logical_id}': {e}")
            by_id[item.logical_id] = item

        if errors:
            return [], []

        # Collect explicit depends_on + implicit *_ref dependencies
        deps_map: Dict[str, set[str]] = {}
        for lid, item in by_id.items():
            deps = set(item.depends_on)
            cfg = item.config
            for ref_key in ("vpc_ref", "role_ref", "execution_role_ref", "task_role_ref", "ecr_ref", "log_group_ref", "target_group_ref"):
                val = cfg.get(ref_key)
                if isinstance(val, str) and val.strip():
                    deps.add(val.strip())
            for list_key in ("subnet_refs", "security_group_refs"):
                vals = cfg.get(list_key) or []
                for v in vals:
                    if isinstance(v, str) and v.strip():
                        deps.add(v.strip())
            # Allow referencing subnet by "<vpc_logical_id>:<subnet_name>"
            normalized_deps: set[str] = set()
            for d in deps:
                base_d = d.split(":")[0]
                if base_d not in by_id:
                    errors.append(f"Resource '{lid}' depends on unknown resource '{d}'.")
                elif base_d == lid:
                    errors.append(f"Resource '{lid}' cannot depend on itself.")
                else:
                    normalized_deps.add(base_d)
            deps_map[lid] = normalized_deps

        if errors:
            return [], []

        # Kahn's topological sort with deterministic service priority tie-breaking
        ordered: List[ServiceResourceItem] = []
        remaining = set(by_id.keys())
        while remaining:
            ready = [
                lid for lid in remaining
                if deps_map[lid].issubset({o.logical_id for o in ordered})
            ]
            if not ready:
                errors.append(
                    f"Circular dependency detected among resources: {', '.join(sorted(remaining))}."
                )
                return [], []
            ready.sort(key=lambda lid: (self.SERVICE_PRIORITY.get(by_id[lid].service, 999), lid))
            chosen = ready[0]
            ordered.append(by_id[chosen])
            remaining.remove(chosen)

        return ordered, [o.logical_id for o in ordered]

    def _plan_multi_service(
        self,
        interpreted: InterpretedInfrastructure,
        validation_errors: List[str],
        assumptions: List[str],
        missing_info: List[str],
    ) -> PlannerResult:
        """Plans multi-service or non-EC2 infrastructure with dependency validation."""
        from services.region_service import get_selected_region
        from services.ai_parser import has_explicit_no_public_ip, infer_os_preference
        target_region = (interpreted.region or "").strip() or get_selected_region()

        # Propagate EC2 VPC ID to any Security Group specs lacking vpc_id/vpc_ref
        ec2_vpc_id = (
            interpreted.resources[0].network.vpc_id
            if interpreted.resources and interpreted.resources[0].network
            else None
        )
        if ec2_vpc_id:
            for item in interpreted.service_specs:
                if item.service == AWSService.SECURITY_GROUP and isinstance(item.config, dict):
                    if not item.config.get("vpc_id") and not item.config.get("vpc_ref"):
                        item.config["vpc_id"] = ec2_vpc_id

        ordered_specs, dep_order = self.resolve_service_order(interpreted.service_specs, validation_errors)
        dependencies: List[DependencyItem] = []

        for item in ordered_specs:
            if item.service == AWSService.SECURITY_GROUP:
                sg_vpc_id = (item.config or {}).get("vpc_id")
                sg_vpc_ref = (item.config or {}).get("vpc_ref")
                if not sg_vpc_id and not sg_vpc_ref:
                    validation_errors.append(
                        f"Security Group '{item.logical_id}' requires an explicit vpc_id or vpc_ref (default VPC fallback is disabled)."
                    )
            dependencies.append(
                DependencyItem(
                    name=f"{item.service.value}:{item.logical_id}",
                    required=True,
                    status=DependencyStatus.SATISFIED,
                    value=item.logical_id,
                    source="user_supplied",
                    message=f"Depends on: {', '.join(item.depends_on) if item.depends_on else 'none'}",
                )
            )
            if item.service == AWSService.S3:
                bname = str((item.config or {}).get("bucket_name") or "").strip()
                if len(bname) < 3:
                    validation_errors.append(
                        f"S3 bucket '{item.logical_id}' name '{bname}' must be between 3 and 63 characters."
                    )
                else:
                    enc = (item.config or {}).get("encrypted", True)
                    pub_blk = (item.config or {}).get("block_public_access", True)
                    ver = (item.config or {}).get("versioning", False)
                    lc_count = len((item.config or {}).get("lifecycle_rules") or [])
                    assumptions.append(
                        f"S3 bucket '{bname}' in '{target_region}': encrypted={enc}, "
                        f"block_public_access={pub_blk}, versioning={ver}, lifecycle_rules={lc_count}."
                    )
            elif item.service == AWSService.RDS:
                rcfg = item.config or {}
                db_id = rcfg.get("db_identifier", item.logical_id)
                inst_cls = str(rcfg.get("instance_class") or "db.t3.micro").strip().lower()
                if not re.match(r"^db\.[a-z0-9]+\.[a-z0-9]+$", inst_cls):
                    validation_errors.append(
                        f"RDS '{db_id}' has invalid instance_class '{inst_cls}' (expected e.g. 'db.t3.micro')."
                    )
                stg_type = str(rcfg.get("storage_type") or "gp3").strip().lower()
                if stg_type not in ("gp3", "gp2", "io1", "io2", "standard"):
                    validation_errors.append(
                        f"RDS '{db_id}' has unsupported storage_type '{stg_type}'."
                    )

                rds_vpc_id = rcfg.get("vpc_id")
                rds_sub_ids = list(rcfg.get("subnet_ids") or [])
                rds_sub_refs = list(rcfg.get("subnet_refs") or [])
                is_pub_db = bool(rcfg.get("publicly_accessible", False))

                if rds_sub_ids:
                    if len(rds_sub_ids) < 2:
                        validation_errors.append(
                            f"RDS '{db_id}' DB Subnet Group requires at least 2 subnets across 2 distinct Availability Zones "
                            f"(only {len(rds_sub_ids)} subnet provided). Public subnets cannot be silently treated as private."
                        )
                    else:
                        discovered = self.dependency_resolver.discover_subnets(target_region, vpc_id=rds_vpc_id)
                        if discovered:
                            by_id = {s["subnet_id"]: s for s in discovered if s.get("subnet_id")}
                            matched = [by_id[sid] for sid in rds_sub_ids if sid in by_id]
                            if len(matched) == len(rds_sub_ids):
                                azs = {s.get("availability_zone") for s in matched if s.get("availability_zone")}
                                if len(azs) < 2:
                                    validation_errors.append(
                                        f"RDS '{db_id}' DB Subnet Group requires subnets in at least 2 distinct Availability Zones "
                                        f"(selected subnets only cover {len(azs)} AZ: {', '.join(sorted(azs)) or 'unknown'})."
                                    )
                                if not is_pub_db:
                                    pub_subs = [
                                        s["subnet_id"]
                                        for s in matched
                                        if str(s.get("classification", "")).upper().endswith("PUBLIC")
                                    ]
                                    if pub_subs:
                                        validation_errors.append(
                                            f"RDS '{db_id}' is private (publicly_accessible=False), but selected subnet(s) "
                                            f"{', '.join(pub_subs)} are PUBLIC. Insufficient private subnet coverage across 2 AZs; "
                                            "please provide private subnets in 2 AZs or approve adding a second private subnet."
                                        )
                elif rds_vpc_id and not rds_sub_refs:
                    discovered = self.dependency_resolver.discover_subnets(target_region, vpc_id=rds_vpc_id)
                    if discovered:
                        priv_subs = [
                            s for s in discovered
                            if not str(s.get("classification", "")).upper().endswith("PUBLIC")
                        ]
                        priv_azs = {s.get("availability_zone") for s in priv_subs if s.get("availability_zone")}
                        if not is_pub_db and len(priv_azs) < 2:
                            missing_info.append(
                                f"RDS '{db_id}' requires >=2 private subnets across 2 distinct Availability Zones in VPC '{rds_vpc_id}' "
                                f"(found {len(priv_subs)} private subnet(s) in {len(priv_azs)} AZ). Public subnets are not substituted."
                            )
                        else:
                            missing_info.append(f"RDS '{db_id}' requires >=2 subnet IDs across 2 AZs for DB Subnet Group.")

                assumptions.append(
                    f"RDS '{db_id}' ({rcfg.get('engine', 'postgres')}, {inst_cls}, "
                    f"{rcfg.get('allocated_storage_gb', 20)} GiB {stg_type}, "
                    f"encrypted={rcfg.get('storage_encrypted', True)}, "
                    f"publicly_accessible={is_pub_db}, "
                    f"backup_retention={rcfg.get('backup_retention_period', 7)}d) may incur ongoing hourly DB instance and storage charges."
                )
            elif item.service == AWSService.LAMBDA:
                lcfg = item.config or {}
                fn_name = lcfg.get("function_name", item.logical_id)
                has_pkg = bool(
                    lcfg.get("inline_code")
                    or lcfg.get("zip_bytes_b64")
                    or lcfg.get("image_uri")
                    or (lcfg.get("s3_bucket") and lcfg.get("s3_key"))
                )
                if not has_pkg:
                    missing_info.append(f"Lambda '{fn_name}' deployment package (ZIP, inline code, S3, or image) required")
                if not lcfg.get("role_arn") and not lcfg.get("role_ref"):
                    validation_errors.append(
                        f"Lambda '{fn_name}' requires an execution IAM role (role_arn or role_ref)."
                    )
                has_subs = bool(lcfg.get("subnet_ids") or lcfg.get("subnet_refs"))
                has_sgs = bool(lcfg.get("security_group_ids") or lcfg.get("security_group_refs"))
                if has_subs != has_sgs:
                    validation_errors.append(
                        f"Lambda '{fn_name}' VPC configuration requires both subnets and security groups."
                    )
                assumptions.append(
                    f"Lambda '{fn_name}' ({lcfg.get('runtime', 'python3.12')}, {lcfg.get('architecture', 'x86_64')}, "
                    f"{lcfg.get('memory_size', 128)} MB, timeout={lcfg.get('timeout', 30)}s, "
                    f"ephemeral={lcfg.get('ephemeral_storage_mb', 512)} MB)."
                )
            elif item.service == AWSService.ECR:
                ecrcfg = item.config or {}
                rname = ecrcfg.get("repository_name", item.logical_id)
                assumptions.append(
                    f"ECR repository '{rname}' (mutability={ecrcfg.get('image_tag_mutability', 'MUTABLE')}, "
                    f"scan_on_push={ecrcfg.get('scan_on_push', True)}, encrypted={ecrcfg.get('encrypted', True)}, "
                    f"reuse_existing={ecrcfg.get('reuse_existing', False)})."
                )
            elif item.service == AWSService.ECS:
                ecscfg = item.config or {}
                svc_name = ecscfg.get("service_name", item.logical_id)
                if not ecscfg.get("image") and not ecscfg.get("ecr_ref"):
                    missing_info.append(f"ECS '{svc_name}' requires a container image URI or ECR repository reference.")
                elif ecscfg.get("ecr_ref") and not ecscfg.get("image"):
                    assumptions.append(
                        f"ECS '{svc_name}' references ECR '{ecscfg.get('ecr_ref')}'; note that a container image must be pushed to ECR before tasks can reach RUNNING."
                    )
                if not ecscfg.get("execution_role_arn") and not ecscfg.get("execution_role_ref"):
                    validation_errors.append(
                        f"ECS '{svc_name}' requires an execution IAM role (execution_role_arn or execution_role_ref) for Fargate ECR image pull & logs."
                    )
                ecs_subs = list(ecscfg.get("subnet_ids") or [])
                ecs_sub_refs = list(ecscfg.get("subnet_refs") or [])
                if not ecs_subs and not ecs_sub_refs:
                    missing_info.append(f"ECS '{svc_name}' requires target subnet IDs or subnet_refs for awsvpc networking.")
                if not ecscfg.get("security_group_ids") and not ecscfg.get("security_group_refs"):
                    validation_errors.append(f"ECS '{svc_name}' requires security_group_ids or security_group_refs.")

                assign_pub = bool(ecscfg.get("assign_public_ip", False))
                if ecs_subs:
                    discovered = self.dependency_resolver.discover_subnets(target_region, vpc_id=ecscfg.get("vpc_id"))
                    if discovered:
                        by_id = {s["subnet_id"]: s for s in discovered if s.get("subnet_id")}
                        matched = [by_id[sid] for sid in ecs_subs if sid in by_id]
                        if matched and not assign_pub:
                            isolated_subs = [
                                s["subnet_id"]
                                for s in matched
                                if str(s.get("classification", "")).upper().endswith("ISOLATED")
                            ]
                            if isolated_subs:
                                validation_errors.append(
                                    f"ECS '{svc_name}' private subnet(s) {', '.join(isolated_subs)} are ISOLATED "
                                    "(no NAT Gateway or ECR VPC endpoints detected). Tasks cannot pull images from ECR without NAT/VPC endpoints."
                                )
                if assign_pub:
                    assumptions.append(
                        f"ECS '{svc_name}' Fargate tasks will have assign_public_ip=ENABLED in public subnet(s); Security Group rules govern inbound/outbound traffic."
                    )
                assumptions.append(
                    f"ECS Fargate service '{svc_name}' incurs vCPU/memory charges while desired_count ({ecscfg.get('desired_count', 1)}) > 0."
                )
                tg_ref = ecscfg.get("target_group_ref")
                if tg_ref:
                    base_tg = tg_ref.split(":")[0]
                    alb_item = next(
                        (s for s in ordered_specs if s.logical_id == base_tg and s.service == AWSService.ALB),
                        None,
                    )
                    if alb_item:
                        tgs = (alb_item.config or {}).get("target_groups") or []
                        for tg in tgs:
                            if str(tg.get("target_type", "ip")).lower() != "ip":
                                validation_errors.append(
                                    f"ECS Fargate service '{svc_name}' requires ALB target group '{tg.get('name')}' "
                                    f"to use target_type='ip' (found '{tg.get('target_type')}')."
                                )
            elif item.service == AWSService.ALB:
                albcfg = item.config or {}
                alb_name = albcfg.get("name", item.logical_id)
                scheme = str(albcfg.get("scheme") or "internet-facing").lower()
                alb_vpc = albcfg.get("vpc_id")
                alb_subs = list(albcfg.get("subnet_ids") or [])
                alb_sub_refs = list(albcfg.get("subnet_refs") or [])
                total_subs = len(alb_subs) + len(alb_sub_refs)

                if not alb_vpc and not albcfg.get("vpc_ref"):
                    validation_errors.append(f"ALB '{alb_name}' requires an explicit vpc_id or vpc_ref.")
                if not albcfg.get("security_group_ids") and not albcfg.get("security_group_refs"):
                    validation_errors.append(f"ALB '{alb_name}' requires security_group_ids or security_group_refs.")
                if total_subs < 2:
                    validation_errors.append(
                        f"ALB '{alb_name}' requires at least 2 subnets across 2 distinct Availability Zones "
                        f"(only {total_subs} subnet provided)."
                    )
                elif alb_subs:
                    discovered = self.dependency_resolver.discover_subnets(target_region, vpc_id=alb_vpc)
                    if discovered:
                        by_id = {s["subnet_id"]: s for s in discovered if s.get("subnet_id")}
                        matched = [by_id[sid] for sid in alb_subs if sid in by_id]
                        if len(matched) == len(alb_subs):
                            azs = {s.get("availability_zone") for s in matched if s.get("availability_zone")}
                            if len(azs) < 2:
                                validation_errors.append(
                                    f"ALB '{alb_name}' requires subnets in at least 2 distinct Availability Zones "
                                    f"(selected subnets cover only {len(azs)} AZ: {', '.join(sorted(azs)) or 'unknown'})."
                                )
                            if scheme == "internet-facing":
                                non_pub = [
                                    s["subnet_id"]
                                    for s in matched
                                    if not str(s.get("classification", "")).upper().endswith("PUBLIC")
                                ]
                                if non_pub:
                                    validation_errors.append(
                                        f"Internet-facing ALB '{alb_name}' requires PUBLIC subnets in >=2 AZs. "
                                        f"Selected subnet(s) {', '.join(non_pub)} are not PUBLIC; private subnets cannot be silently treated as public."
                                    )
                if scheme == "internet-facing":
                    assumptions.append(
                        f"Internet-facing ALB '{alb_name}' will be publicly reachable on listener ports; Security Group rules restrict allowed traffic."
                    )
                else:
                    assumptions.append(
                        f"Internal ALB '{alb_name}' is restricted to private VPC access (scheme=internal)."
                    )

        norm_ec2_list: List[NormalizedEC2Spec] = []
        ami_res: Optional[AMIResolutionResult] = None
        if interpreted.resources:
            ec2_res = interpreted.resources[0]
            self._validate_instance_and_storage(ec2_res, validation_errors)
            if has_explicit_no_public_ip(interpreted.user_request) and ec2_res.network.public_ip:
                validation_errors.append(
                    "Conflict: User request explicitly specifies no public IP, but public_ip=True is set."
                )
            os_preference = infer_os_preference(interpreted.user_request, getattr(ec2_res, "os_preference", None))
            ami_res = self.ami_resolver.resolve(
                region=target_region,
                instance_type=ec2_res.instance_type,
                explicit_ami_id=ec2_res.ami_id,
                os_preference=os_preference,
            )
            if ami_res.status == "lookup_failed":
                validation_errors.append(ami_res.message or "AMI resolution failed.")
            elif ami_res.status == "unresolved":
                missing_info.append(ami_res.message or "AMI resolution requires AWS credentials or explicit AMI ID.")

            # Link any planned security_group service_specs to EC2 if EC2 has no SG IDs yet
            sg_logical_ids = [
                s.logical_id for s in ordered_specs if s.service == AWSService.SECURITY_GROUP
            ]
            if sg_logical_ids and not ec2_res.network.security_group_ids:
                ec2_res.network.security_group_ids = list(sg_logical_ids)

            # Validate EC2 dependencies (VPC, Subnet compatibility, etc.)
            ec2_deps = self.dependency_resolver.resolve_dependencies(
                region=target_region,
                resource=ec2_res,
                ami_result=ami_res,
            )
            dependencies.extend(ec2_deps)
            for dep in ec2_deps:
                if dep.required and dep.status == DependencyStatus.REQUIRES_SELECTION:
                    if dep.name not in [m.split()[0] for m in missing_info]:
                        missing_info.append(f"{dep.name} selection or ID required")
                elif dep.required and dep.status == DependencyStatus.UNRESOLVED and dep.name != "AMI":
                    validation_errors.append(dep.message or f"{dep.name} validation failed.")

            norm_ec2_list.append(
                NormalizedEC2Spec(
                    name=ec2_res.name,
                    instance_type=ec2_res.instance_type,
                    region=target_region,
                    ami=ami_res,
                    require_imdsv2=getattr(ec2_res, "require_imdsv2", True),
                    detailed_monitoring=getattr(ec2_res, "detailed_monitoring", True),
                    storage=ec2_res.storage,
                    network=ec2_res.network,
                    tags=ec2_res.tags,
                )
            )

        norm_spec = NormalizedInfrastructureSpec(
            service=interpreted.service,
            region=target_region,
            resources=norm_ec2_list,
            service_specs=ordered_specs,
            dependency_order=dep_order,
            assumptions=assumptions,
            user_request=interpreted.user_request,
        )

        readiness = PlannerReadinessStatus.VALIDATION_FAILED if validation_errors else (
            PlannerReadinessStatus.NEEDS_USER_INPUT if (interpreted.requires_clarification or missing_info) else PlannerReadinessStatus.READY
        )

        return PlannerResult(
            readiness=readiness,
            normalized_spec=norm_spec,
            dependencies=dependencies,
            ami_resolution=ami_res,
            cost_estimate=CostEstimate(
                region=target_region,
                is_available=False,
                assumptions=["Multi-service pricing varies by usage; exact cost is not fabricated."],
            ),
            assumptions=assumptions,
            missing_information=missing_info,
            validation_errors=validation_errors,
        )
