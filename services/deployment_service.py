import os
import re
from typing import Any, Dict, List, Optional
from config import config
from core.exceptions import ApprovalError, ConfigurationError
from core.models import (
    ApprovalStatus,
    DeploymentRecord,
    DeploymentStatus,
    NormalizedInfrastructureSpec,
    VerificationStatus,
)
from database.repository import DeploymentRepository
from services.aws_auth_service import AWSAuthService, aws_auth_service
from services.aws_permission_service import (
    AWSPermissionService,
    validate_stage1_deployment_spec,
)
from services.aws_verification_service import AWSVerificationService
from services.boto3_deployer import Boto3Deployer, spec_hash
from services.boto3_service_handlers import infer_resource_type
from services.resource_approval_gate import ResourceApprovalGate


class DeploymentService:
    """Orchestrates controlled AWS deployment execution via Boto3, specification integrity verification,
    and partial deployment tracking."""

    def __init__(
        self,
        repository: Optional[DeploymentRepository] = None,
        auth_service: Optional[AWSAuthService] = None,
        terraform_service: Optional[Any] = None,
        verification_service: Optional[AWSVerificationService] = None,
        terraform_binary: Optional[str] = None,
        boto3_deployer: Optional[Boto3Deployer] = None,
        permission_service: Optional[AWSPermissionService] = None,
    ):
        self.repo = repository or DeploymentRepository()
        self.auth_service = auth_service or aws_auth_service
        self.tf_service = terraform_service
        self.verification_service = verification_service or AWSVerificationService(
            repository=self.repo,
            auth_service=self.auth_service,
        )
        self._terraform_binary = terraform_binary
        self.boto3_deployer = boto3_deployer or Boto3Deployer(auth_service=self.auth_service)
        self.permission_service = permission_service or AWSPermissionService(auth_service=self.auth_service)

    def approve_resource_step(self, deployment_id: str, step_key: str) -> bool:
        """Records explicit operator approval for ONE specific resource creation checkpoint."""
        return self.repo.set_resource_checkpoint_approval(deployment_id, step_key, "approved")

    def reject_resource_step(self, deployment_id: str, step_key: str) -> bool:
        """Records explicit operator rejection for ONE specific resource creation checkpoint."""
        return self.repo.set_resource_checkpoint_approval(deployment_id, step_key, "rejected")

    def get_resource_checkpoints(self, deployment_id: str) -> List[Dict[str, Any]]:
        """Returns all persisted per-resource approval/execution checkpoints for a deployment."""
        return self.repo.list_resource_checkpoints(deployment_id)

    def execute_stage1_deployment(
        self,
        deployment_id: str,
        spec: NormalizedInfrastructureSpec,
        approved_plan_hash: str,
        require_per_resource_approval: bool = False,
    ) -> Dict[str, Any]:
        """Executes a Stage 1 deployment locked strictly to the dedicated EC2 path and Stage 1 guardrails."""
        return self.execute_deployment(
            deployment_id=deployment_id,
            spec=spec,
            approved_plan_hash=approved_plan_hash,
            stage1_only=True,
            require_per_resource_approval=require_per_resource_approval,
        )

    def execute_deployment(
        self,
        deployment_id: str,
        spec: NormalizedInfrastructureSpec,
        approved_plan_hash: str,
        stage1_only: bool = False,
        require_per_resource_approval: bool = False,
    ) -> Dict[str, Any]:
        """Executes deployment with strict cryptographic plan-hash integrity and target account verification."""
        record = self.repo.get(deployment_id)
        if not record:
            raise ApprovalError(f"Deployment record '{deployment_id}' not found in database.")

        # 1. Concurrency Lock: Prevent simultaneous executions
        if record.status == DeploymentStatus.IN_PROGRESS:
            raise ApprovalError(f"Deployment '{deployment_id}' is already in progress.")

        # 2. Terminal State Lock: Prevent duplicate execution of already executed deployments
        if record.status in (DeploymentStatus.COMPLETED, DeploymentStatus.PARTIALLY_DEPLOYED):
            raise ApprovalError(
                f"Deployment '{deployment_id}' cannot be re-executed because it has already reached terminal status '{record.status.value}'. "
                f"Please initiate a new planning cycle."
            )

        # 3. Explicit Approval Verification
        if record.approval_status != ApprovalStatus.APPROVED:
            raise ApprovalError("Cannot execute deployment: Deployment has not received explicit operator approval.")

        # 4. Cryptographic Plan Integrity Check (Database vs Approved Parameter)
        if record.plan_hash != approved_plan_hash:
            raise ApprovalError(
                f"Plan integrity verification failed! Stored plan hash does not match current plan hash. "
                f"Re-approval is required."
            )

        # Use normalized_spec stored in the deployment record as the source of truth when available
        effective_spec = spec
        if record.normalized_spec:
            effective_spec = NormalizedInfrastructureSpec.model_validate(record.normalized_spec)

        # 5. Routing: Real vs Mock Mode
        if config.is_real_deployment_allowed():
            return self._execute_real_deployment(
                deployment_id,
                effective_spec,
                record,
                approved_plan_hash,
                stage1_only=stage1_only,
                require_per_resource_approval=require_per_resource_approval,
            )
        else:
            if stage1_only:
                valid, _, _, stage1_err = validate_stage1_deployment_spec(effective_spec, deployment_id)
                if not valid:
                    self.repo.record_execution_complete(
                        deployment_id=deployment_id,
                        status=DeploymentStatus.FAILED,
                        exit_code=-1,
                        error_message=stage1_err,
                    )
                    raise ApprovalError(stage1_err)
            return self._simulate_mock_deployment(deployment_id, effective_spec, record, approved_plan_hash)

    def _simulate_mock_deployment(
        self,
        deployment_id: str,
        spec: NormalizedInfrastructureSpec,
        record: DeploymentRecord,
        approved_plan_hash: str,
    ) -> Dict[str, Any]:
        """Simulates deployment steps cleanly for mock mode with complete SQLite audit trail."""
        target_account = record.aws_account_id or "123456789012"
        target_region = record.aws_region or spec.region
        short_id = deployment_id.replace("-", "")[:8]

        if spec.service_specs:
            self.repo.record_execution_start(
                deployment_id=deployment_id,
                execution_mode="mock",
                aws_account_id=target_account,
                aws_identity_arn=record.aws_identity_arn or f"arn:aws:iam::{target_account}:role/MockDeploymentRole",
                aws_region=target_region,
                credential_source_type="mock",
            )
            sim_ids: List[str] = []
            sim_state_res: List[Dict[str, Any]] = []
            log_lines = [
                "=== MOCK MULTI-SERVICE DEPLOYMENT LOG ===",
                "Execution Mode: MOCK (Simulation - No AWS resources created)",
                f"Target Account: {target_account} | Region: {target_region}",
            ]
            for item in spec.service_specs:
                sim_id = f"{item.service.value}-sim-{item.logical_id}-{short_id}"
                sim_ids.append(sim_id)
                sim_state_res.append({"address": f"aws_{item.service.value}.{item.logical_id}", "type": item.service.value, "id": sim_id})
                log_lines.append(f"[MOCK] {item.service.value.upper()} '{item.logical_id}': Simulated creation complete [id={sim_id}]")
            mock_logs = "\n".join(log_lines)
            self.repo.record_execution_complete(
                deployment_id=deployment_id,
                status=DeploymentStatus.COMPLETED,
                exit_code=0,
                aws_resource_ids=sim_ids,
                execution_logs=mock_logs,
            )
            verif = self.verify_deployment(
                deployment_id=deployment_id,
                spec=spec,
                instance_id="unknown",
                resource_ids=sim_ids,
                is_mock=True,
                account_id=target_account,
                region=target_region,
            )
            return {
                "deployment_id": deployment_id,
                "status": "COMPLETED (MOCK)",
                "execution_mode": "mock",
                "resource_ids": sim_ids,
                "resources": sim_state_res,
                "region": target_region,
                "account_id": target_account,
                "verification": verif,
                "logs": mock_logs,
            }

        res = spec.resources[0] if spec.resources else None
        inst_name = res.name if res else "app-server"
        short_id = deployment_id.replace("-", "")[:8]
        mock_instance_id = f"i-sim-{short_id}"
        mock_sg_id = f"sg-sim-{short_id}"
        mock_role_name = f"{inst_name}-role-{short_id}"
        mock_profile_name = f"{inst_name}-profile-{short_id}"

        # Record Execution Start
        self.repo.record_execution_start(
            deployment_id=deployment_id,
            execution_mode="mock",
            aws_account_id=target_account,
            aws_identity_arn=record.aws_identity_arn or f"arn:aws:iam::{target_account}:role/MockDeploymentRole",
            aws_region=target_region,
            credential_source_type="mock",
        )

        mock_logs = (
            f"=== MOCK DEPLOYMENT LOG ===\n"
            f"Execution Mode: MOCK (Simulation)\n"
            f"Target Account: {target_account}\n"
            f"Target Region: {target_region}\n"
            f"Applying compiled plan: tfplan\n"
            f"aws_iam_role.app_role: Creating...\n"
            f"aws_iam_role.app_role: Creation complete after 1s [id={mock_role_name}]\n"
            f"aws_iam_role_policy_attachment.app_role_ssm: Creating...\n"
            f"aws_iam_role_policy_attachment.app_role_ssm: Creation complete after 1s\n"
            f"aws_iam_instance_profile.app_instance_profile: Creating...\n"
            f"aws_iam_instance_profile.app_instance_profile: Creation complete after 1s [id={mock_profile_name}]\n"
            f"aws_security_group.app_sg: Creating...\n"
            f"aws_security_group.app_sg: Creation complete after 2s [id={mock_sg_id}]\n"
            f"aws_instance.app_server: Creating...\n"
            f"aws_instance.app_server: Creation complete after 5s [id={mock_instance_id}]\n"
            f"Apply complete! Resources: 5 added, 0 changed, 0 destroyed.\n"
        )

        # Record Execution Completion
        self.repo.record_execution_complete(
            deployment_id=deployment_id,
            status=DeploymentStatus.COMPLETED,
            exit_code=0,
            aws_resource_ids=[mock_instance_id, mock_sg_id, mock_role_name, mock_profile_name],
            execution_logs=mock_logs,
        )

        # Run simulated verification
        verification_results = self.verify_deployment(
            deployment_id=deployment_id,
            spec=spec,
            instance_id=mock_instance_id,
            resource_ids=[mock_instance_id, mock_sg_id],
            is_mock=True,
            account_id=target_account,
            region=target_region,
        )

        return {
            "deployment_id": deployment_id,
            "status": "COMPLETED (MOCK)",
            "execution_mode": "mock",
            "instance_id": mock_instance_id,
            "security_group_id": mock_sg_id,
            "private_ip": "10.0.1.45",
            "public_ip": "3.109.12.88" if (res and res.network.public_ip) else None,
            "region": target_region,
            "account_id": target_account,
            "verification": verification_results,
            "logs": mock_logs,
        }

    def _execute_real_deployment(
        self,
        deployment_id: str,
        spec: NormalizedInfrastructureSpec,
        record: DeploymentRecord,
        approved_plan_hash: str,
        stage1_only: bool = False,
        require_per_resource_approval: bool = False,
    ) -> Dict[str, Any]:
        """Executes real Boto3 deployment using active in-memory AWS credentials.

        CRITICAL SECURITY & SAFETY RULES:
        1. Only executed if ENABLE_MOCK_MODE=False AND real deployment is explicitly enabled.
        2. In-memory credentials only — never written to disk or configuration files.
        3. Immediate recalculation of canonical specification hash before deploy.
        4. Target AWS Account and Region binding verified; mismatch revokes approval.
        5. All output and logs redacted of secrets before persistence or return.
        6. On failure, NEVER auto-destroy or trigger rollback. Partial resource IDs are preserved.
        """
        # Guard: Ensure deliberate configuration
        if not config.is_real_deployment_allowed():
            raise ConfigurationError(
                "Real AWS deployment is blocked: ENABLE_REAL_BOTO3_DEPLOY must be True and "
                "ENABLE_MOCK_MODE must be False."
            )

        # Validate Active AWS Credentials
        os.environ.setdefault("AWS_SDK_LOAD_CONFIG", "1")
        creds = self.auth_service.get_active_credentials()
        identity = self.auth_service.get_active_identity()
        if not creds or not identity or not identity.is_valid:
            target_region = record.aws_region or spec.region or "ap-south-1"
            for prof in [os.environ.get("AWS_PROFILE"), "cloud-chat-deploy", "default"]:
                if prof:
                    try:
                        identity = self.auth_service.authenticate_profile(prof, region=target_region)
                        if identity and identity.is_valid:
                            creds = self.auth_service.get_active_credentials()
                            break
                    except Exception:
                        continue

        if not creds or not identity or not identity.is_valid:
            raise ApprovalError(
                "No active authenticated AWS session found. Please authenticate with AWS in Settings before deploying."
            )

        # Target Account & Region Integrity Binding
        if record.aws_account_id and record.aws_account_id != identity.account_id:
            self.repo.update_approval(deployment_id, ApprovalStatus.REVOKED)
            raise ApprovalError(
                f"Security mismatch: Plan was approved for AWS Account '{record.aws_account_id}', "
                f"but active session is Account '{identity.account_id}'. Approval is revoked; re-approval is required."
            )

        if record.aws_region and record.aws_region != identity.region:
            self.repo.update_approval(deployment_id, ApprovalStatus.REVOKED)
            raise ApprovalError(
                f"Security mismatch: Plan was approved for Region '{record.aws_region}', "
                f"but active session is Region '{identity.region}'. Approval is revoked; re-approval is required."
            )

        # MANDATORY SAFETY CHECK: Block deployment if plan contains destructions or replacements
        if record.plan_summary:
            to_destroy = record.plan_summary.get("to_destroy", 0)
            is_destructive = record.plan_summary.get("is_destructive", False)
            if to_destroy > 0 or is_destructive:
                err_msg = (
                    f"Deployment blocked: Approved plan contains destructive changes ({to_destroy} resource(s) to destroy). "
                    f"Destructive replacements are not permitted in Cloud-Chat without explicit recovery."
                )
                self.repo.record_execution_complete(
                    deployment_id=deployment_id,
                    status=DeploymentStatus.FAILED,
                    exit_code=-1,
                    error_message=err_msg,
                )
                raise ApprovalError(err_msg)

        # MANDATORY PRE-DEPLOY CANONICAL SPEC HASH RECALCULATION
        recalculated_hash = spec_hash(spec)
        if recalculated_hash != record.plan_hash or recalculated_hash != approved_plan_hash:
            self.repo.update_approval(deployment_id, ApprovalStatus.REVOKED)
            err_msg = (
                f"Plan integrity verification failed! The normalized infrastructure specification "
                f"has been altered since approval (recalculated: {recalculated_hash[:12]}..., "
                f"expected: {record.plan_hash[:12] if record.plan_hash else 'None'}...). "
                f"Approval is revoked and re-planning is required."
            )
            self.repo.record_execution_complete(
                deployment_id=deployment_id,
                status=DeploymentStatus.FAILED,
                exit_code=-1,
                error_message=err_msg,
            )
            raise ApprovalError(err_msg)

        # MANDATORY STAGE 1 GUARDRAIL VALIDATION (when locked to Stage 1)
        stage1_role_name: Optional[str] = None
        stage1_profile_name: Optional[str] = None
        stage1_instance_type: str = "t3.micro"
        if stage1_only:
            s1_ok, stage1_role_name, stage1_profile_name, s1_err = validate_stage1_deployment_spec(spec, deployment_id)
            if not s1_ok:
                self.repo.record_execution_complete(
                    deployment_id=deployment_id,
                    status=DeploymentStatus.FAILED,
                    exit_code=-1,
                    error_message=s1_err,
                )
                raise ApprovalError(s1_err)
            stage1_instance_type = spec.resources[0].instance_type

        # MANDATORY PRE-DEPLOYMENT AWS PERMISSION GATE
        if self.permission_service.auth_service is not self.auth_service:
            self.permission_service.auth_service = self.auth_service
        if stage1_only:
            perm_report = self.permission_service.check_stage1_readiness(
                expected_account_id=record.aws_account_id or identity.account_id,
                expected_region=record.aws_region or identity.region,
                instance_type=stage1_instance_type,
                role_name=stage1_role_name,
                profile_name=stage1_profile_name,
            )
        else:
            perm_report = self.permission_service.check_plan_readiness(
                spec=spec,
                expected_account_id=record.aws_account_id or identity.account_id,
                expected_region=record.aws_region or identity.region,
            )
        if not perm_report.ready:
            err_msg = "Pre-deployment AWS permission gate blocked deployment: " + "; ".join(perm_report.blocking_reasons)
            self.repo.record_execution_complete(
                deployment_id=deployment_id,
                status=DeploymentStatus.FAILED,
                exit_code=-1,
                error_message=err_msg,
            )
            raise ApprovalError(err_msg)

        # Record Execution Start in SQLite
        self.repo.record_execution_start(
            deployment_id=deployment_id,
            execution_mode="real",
            aws_account_id=identity.account_id,
            aws_identity_arn=identity.arn,
            aws_region=identity.region,
            credential_source_type=identity.auth_method.value,
        )

        # Ensure Boto3Deployer uses the same auth_service
        if self.boto3_deployer.auth_service is not self.auth_service:
            self.boto3_deployer.auth_service = self.auth_service

        def _persist_incremental_resources(ids: List[str]) -> None:
            self.repo.update_deployment_record(
                deployment_id=deployment_id,
                aws_resource_ids=ids,
            )

        resource_gate = ResourceApprovalGate(self.repo, deployment_id) if require_per_resource_approval else None

        if not stage1_only and spec.service_specs:
            deploy_kwargs: Dict[str, Any] = {
                "spec": spec,
                "deployment_id": deployment_id,
                "on_resource_created": _persist_incremental_resources,
            }
            if resource_gate is not None:
                deploy_kwargs["resource_gate"] = resource_gate
            deploy_res = self.boto3_deployer.deploy_stack(**deploy_kwargs)
        else:
            deploy_kwargs = {
                "spec": spec,
                "deployment_id": deployment_id,
                "on_resource_created": _persist_incremental_resources,
            }
            if resource_gate is not None:
                deploy_kwargs["resource_gate"] = resource_gate
            deploy_res = self.boto3_deployer.deploy_ec2(**deploy_kwargs)

        full_logs = creds.redact_secrets(deploy_res.get("logs", ""))
        resource_ids: List[str] = deploy_res.get("resource_ids", [])
        state_resources: List[Dict[str, Any]] = deploy_res.get("state_resources", [])

        if deploy_res.get("status") == "AWAITING_RESOURCE_APPROVAL":
            self.repo.update_deployment_record(
                deployment_id=deployment_id,
                status=DeploymentStatus.PENDING_APPROVAL,
                aws_resource_ids=resource_ids,
                execution_logs=full_logs,
            )
            return {
                "deployment_id": deployment_id,
                "status": "AWAITING_RESOURCE_APPROVAL",
                "execution_mode": "real",
                "pending_checkpoint": deploy_res.get("pending_checkpoint"),
                "resource_ids": resource_ids,
                "resources": state_resources,
                "ref_map": deploy_res.get("ref_map", {}),
                "region": identity.region,
                "account_id": identity.account_id,
                "logs": full_logs,
            }

        if deploy_res.get("status") == "SUCCEEDED":
            primary_instance_id = (
                deploy_res.get("instance_id")
                or next((str(rid) for rid in resource_ids if str(rid).startswith("i-")), None)
            )
            primary_sg_id = (
                deploy_res.get("security_group_id")
                or next((str(rid) for rid in resource_ids if str(rid).startswith("sg-")), None)
            )

            verification_results = self.verify_deployment(
                deployment_id=deployment_id,
                spec=spec,
                instance_id=primary_instance_id or "",
                resource_ids=resource_ids,
                is_mock=False,
                account_id=identity.account_id,
                region=identity.region,
            )

            verif_status = verification_results.get("overall_status")
            if verif_status == VerificationStatus.CONFIGURATION_MISMATCH.value:
                final_status = DeploymentStatus.PARTIALLY_DEPLOYED
                err_msg = (
                    f"Boto3 deployment succeeded, but live AWS verification reported configuration mismatch: "
                    f"{verification_results.get('summary')}"
                )
            else:
                final_status = DeploymentStatus.COMPLETED
                err_msg = None

            self.repo.record_execution_complete(
                deployment_id=deployment_id,
                status=final_status,
                exit_code=0,
                aws_resource_ids=resource_ids,
                execution_logs=full_logs,
                error_message=err_msg,
            )

            return {
                "deployment_id": deployment_id,
                "status": "SUCCEEDED" if final_status == DeploymentStatus.COMPLETED else "PARTIALLY_DEPLOYED",
                "execution_mode": "real",
                "instance_id": primary_instance_id,
                "security_group_id": primary_sg_id,
                "private_ip": deploy_res.get("private_ip"),
                "public_ip": deploy_res.get("public_ip"),
                "resource_ids": resource_ids,
                "resources": state_resources,
                "ref_map": deploy_res.get("ref_map", {}),
                "region": identity.region,
                "account_id": identity.account_id,
                "verification": verification_results,
                "logs": full_logs,
                "error": err_msg,
            }

        # FAILED or PARTIALLY_DEPLOYED (Never auto-destroy)
        raw_err = deploy_res.get("error") or "Boto3 deployment failed."
        iam_error = self.extract_iam_permission_error(f"{raw_err}\n{full_logs}")
        err_summary = iam_error["message"] if iam_error else creds.redact_secrets(raw_err)[:400]

        if len(resource_ids) > 0:
            final_status = DeploymentStatus.PARTIALLY_DEPLOYED
            status_str = "PARTIALLY_DEPLOYED"
        else:
            final_status = DeploymentStatus.FAILED
            status_str = "FAILED"

        self.repo.record_execution_complete(
            deployment_id=deployment_id,
            status=final_status,
            exit_code=-1,
            aws_resource_ids=resource_ids,
            execution_logs=full_logs,
            error_message=f"Boto3 deployment terminated [{status_str}]: {err_summary}",
        )

        res_dict: Dict[str, Any] = {
            "deployment_id": deployment_id,
            "status": status_str,
            "execution_mode": "real",
            "exit_code": -1,
            "partial_resource_ids": resource_ids,
            "resources": state_resources,
            "error": err_summary,
            "logs": full_logs,
            "notice": "Safe state preserved: Cloud-Chat never destroys partially provisioned resources.",
        }
        if iam_error:
            res_dict["iam_error"] = iam_error
        return res_dict

    def cleanup_deployment(
        self,
        deployment_id: str,
        approved: bool = False,
        rds_skip_final_snapshot: Optional[bool] = None,
        rds_final_snapshot_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Safely deletes tracked resources created by a deployment in reverse dependency order.

        Requires explicit operator approval (`approved=True`). Never deletes pre-existing resources.
        """
        if not approved:
            raise ApprovalError("Cleanup blocked: explicit operator approval is required before deleting resources.")

        record = self.repo.get(deployment_id)
        if not record:
            raise ApprovalError(f"Deployment record '{deployment_id}' not found.")

        created_ids = list(record.aws_resource_ids or [])
        if not created_ids:
            return {
                "deployment_id": deployment_id,
                "overall_status": "NOTHING_TO_CLEAN",
                "results": [],
                "deleted_count": 0,
                "failed_count": 0,
                "logs": "No tracked AWS resources found for this deployment.",
            }

        region = record.aws_region or "ap-south-1"
        if record.execution_mode == "mock" or not config.is_real_deployment_allowed():
            mock_results = [
                {"type": infer_resource_type(str(rid)), "id": str(rid), "status": "DELETED (MOCK)", "error": None}
                for rid in reversed(created_ids)
            ]
            return {
                "deployment_id": deployment_id,
                "overall_status": "CLEANED_UP (MOCK)",
                "results": mock_results,
                "deleted_count": len(mock_results),
                "failed_count": 0,
                "logs": f"Simulated reverse-order cleanup of {len(mock_results)} mock resource(s).",
            }

        creds = self.auth_service.get_active_credentials()
        identity = self.auth_service.get_active_identity()
        if not creds or not identity or not identity.is_valid:
            raise ApprovalError("No active authenticated AWS session found for cleanup.")
        if record.aws_account_id and record.aws_account_id != identity.account_id:
            raise ApprovalError(
                f"Account mismatch during cleanup: deployment belongs to {record.aws_account_id}, "
                f"active session is {identity.account_id}."
            )

        resources_to_delete: List[Dict[str, str]] = []
        if record.verification_details and isinstance(record.verification_details, dict):
            for r in record.verification_details.get("resources", []):
                rtype = r.get("resource_type")
                rid = r.get("resource_id")
                if rtype and rid and rid in created_ids:
                    norm_type = rtype.replace("aws_", "") if rtype.startswith("aws_") else rtype
                    if norm_type == "instance":
                        norm_type = "ec2_instance"
                    resources_to_delete.append({"type": norm_type, "id": rid})

        s3_bucket_names = set()
        rds_db_ids = set()
        rds_subnet_groups = set()
        lambda_fn_names = set()
        ecr_repo_names = set()
        ecs_cluster_names = set()
        ecs_service_ids = set()
        if record.normalized_spec and isinstance(record.normalized_spec, dict):
            for s_item in record.normalized_spec.get("service_specs", []) or []:
                if not isinstance(s_item, dict):
                    continue
                svc_val = s_item.get("service")
                scfg = s_item.get("config") or {}
                if svc_val == "s3" and scfg.get("bucket_name"):
                    s3_bucket_names.add(str(scfg["bucket_name"]))
                elif svc_val == "rds" and scfg.get("db_identifier"):
                    db_id = str(scfg["db_identifier"])
                    rds_db_ids.add(db_id)
                    rds_subnet_groups.add(f"{db_id}-subnets")
                elif svc_val == "lambda" and scfg.get("function_name"):
                    lambda_fn_names.add(str(scfg["function_name"]))
                elif svc_val == "ecr" and scfg.get("repository_name"):
                    ecr_repo_names.add(str(scfg["repository_name"]))
                elif svc_val == "ecs":
                    cname = scfg.get("cluster_name")
                    sname = scfg.get("service_name")
                    if cname:
                        ecs_cluster_names.add(str(cname))
                    if cname and sname:
                        ecs_service_ids.add(f"{cname}/{sname}")

        tracked_set = {r["id"] for r in resources_to_delete}
        for rid in created_ids:
            if rid not in tracked_set:
                rid_str = str(rid)
                if rid_str in s3_bucket_names:
                    inferred = "s3_bucket"
                elif rid_str in rds_db_ids:
                    inferred = "rds_instance"
                elif rid_str in rds_subnet_groups:
                    inferred = "rds_subnet_group"
                elif rid_str in lambda_fn_names:
                    inferred = "lambda_function"
                elif rid_str in ecr_repo_names:
                    inferred = "ecr_repository"
                elif rid_str in ecs_service_ids:
                    inferred = "ecs_service"
                elif rid_str in ecs_cluster_names:
                    inferred = "ecs_cluster"
                elif ":task-definition/" in rid_str:
                    inferred = "ecs_task_definition"
                else:
                    inferred = infer_resource_type(rid_str)
                resources_to_delete.append({"type": inferred, "id": rid_str})

        # MANDATORY CLEANUP AWS PERMISSION GATE
        if self.permission_service.auth_service is not self.auth_service:
            self.permission_service.auth_service = self.auth_service
        cleanup_perm = self.permission_service.check_cleanup_readiness(
            resources_to_delete=resources_to_delete,
            expected_account_id=record.aws_account_id or identity.account_id,
            expected_region=region,
            allow_bucket_force_empty=False,
        )
        if not cleanup_perm.ready:
            raise ApprovalError(
                "Cleanup permission gate blocked cleanup: " + "; ".join(cleanup_perm.blocking_reasons)
            )

        if self.boto3_deployer.auth_service is not self.auth_service:
            self.boto3_deployer.auth_service = self.auth_service

        allow_rds_delete = bool(rds_skip_final_snapshot is True or rds_final_snapshot_id)
        cleanup_res = self.boto3_deployer.cleanup_deployment(
            resources_to_delete,
            region=region,
            allow_bucket_force_empty=False,
            allow_rds_delete=allow_rds_delete,
            rds_skip_final_snapshot=bool(rds_skip_final_snapshot),
            rds_final_snapshot_id=rds_final_snapshot_id,
            allow_ecr_force_delete=False,
        )
        cleanup_res["deployment_id"] = deployment_id
        return cleanup_res

    def verify_deployment(
        self,
        deployment_id: str,
        spec: NormalizedInfrastructureSpec,
        instance_id: str,
        resource_ids: Optional[List[str]] = None,
        is_mock: bool = False,
        account_id: Optional[str] = None,
        region: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Independently verifies provisioned infrastructure against approved requirements."""
        res_ids = resource_ids or ([instance_id] if instance_id and instance_id != "unknown" else [])
        report = self.verification_service.verify_deployment(
            deployment_id=deployment_id,
            spec=spec,
            resource_ids=res_ids,
            expected_account_id=account_id,
            expected_region=region,
            is_mock=is_mock,
        )

        formatted_checks = [
            {
                "check": f"{c.category}: {c.property_name}",
                "category": c.category,
                "property_name": c.property_name,
                "expected": str(c.expected_value),
                "actual": str(c.actual_value),
                "status": "PASS" if c.result.value == "MATCH" else ("WARN" if c.severity.value == "WARNING" else "FAIL"),
                "result": c.result.value,
                "severity": c.severity.value,
                "explanation": c.explanation or "",
            }
            for c in report.checks
        ]

        return {
            "overall_status": report.verification_status.value,
            "status": report.verification_status.value,
            "checks": formatted_checks,
            "resources": [r.model_dump(mode="json") for r in report.resources],
            "warnings": report.warnings,
            "errors": report.errors,
            "summary": report.summary,
            "verified_at": report.verified_at.isoformat(),
            "report": report.model_dump(mode="json"),
        }

    @staticmethod
    def extract_iam_permission_error(error_text: str) -> Optional[Dict[str, str]]:
        """Inspects execution stderr/logs for AWS AccessDenied / UnauthorizedOperation errors,
        extracting the specific missing action.
        
        CRITICAL: Never automatically broaden IAM permissions or modify AWS IAM policies.
        """
        if not error_text:
            return None

        # Pattern 1: "... not authorized to perform: <service>:<action> on resource: ..."
        m1 = re.search(r"not authorized to perform:\s*([a-zA-Z0-9_-]+:[a-zA-Z0-9_-]+)", error_text, re.IGNORECASE)
        if m1:
            missing_perm = m1.group(1)
            return {
                "error_type": "AccessDenied",
                "missing_permission": missing_perm,
                "message": f"AWS IAM AccessDenied: Missing required permission '{missing_perm}'. Please update the IAM policy in the AWS console to grant this permission.",
            }

        # Pattern 2: "operation error <SERVICE>: <Action>, ... api error UnauthorizedOperation"
        m2 = re.search(r"operation error ([A-Za-z0-9]+):\s*([A-Za-z0-9]+).*?(?:UnauthorizedOperation|AccessDenied)", error_text, re.DOTALL | re.IGNORECASE)
        if m2:
            svc = m2.group(1).lower()
            act = m2.group(2)
            missing_perm = f"{svc}:{act}"
            return {
                "error_type": "UnauthorizedOperation",
                "missing_permission": missing_perm,
                "message": f"AWS IAM AccessDenied: Missing required permission '{missing_perm}'. Please update the IAM policy in the AWS console to grant this permission.",
            }

        # Pattern 3: General UnauthorizedOperation / AccessDenied with context
        if "UnauthorizedOperation" in error_text or "AccessDenied" in error_text:
            m3 = re.search(r"(?:creating|updating|reading|deleting)\s+([A-Za-z0-9\s]+):.*?(?:UnauthorizedOperation|AccessDenied)", error_text, re.IGNORECASE)
            context = m3.group(1).strip() if m3 else "AWS resource operation"
            return {
                "error_type": "AccessDenied",
                "missing_permission": "unknown",
                "message": f"AWS IAM AccessDenied during {context}: Role is not authorized to perform this operation. Please grant the required IAM permissions in your AWS account and retry.",
            }

        return None
