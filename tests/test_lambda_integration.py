import base64
from dataclasses import replace
import io
from pathlib import Path
from unittest.mock import MagicMock, patch
import zipfile
import pytest
from botocore.exceptions import ClientError

import config as app_config
from core.exceptions import ApprovalError
from core.models import (
    ApprovalStatus,
    AWSAuthMethod,
    AWSIdentity,
    AWSService,
    DeploymentRecord,
    DeploymentStatus,
    InterpretedInfrastructure,
    LambdaSpec,
    NormalizedInfrastructureSpec,
    PlannerReadinessStatus,
    ServiceResourceItem,
    VerificationStatus,
)
from database.db import init_db
from database.repository import DeploymentRepository
from services.ai_parser import AIInfrastructureParser
from services.aws_auth_service import AWSAuthService, AWSCredentialsContainer
from services.aws_verification_service import AWSVerificationService
from services.boto3_deployer import Boto3Deployer
from services.boto3_service_handlers import deploy_iam_role_item, deploy_lambda_item, scan_multi_service_spec
from services.deployment_service import DeploymentService
from services.infrastructure_planner import InfrastructurePlanner


def _make_auth() -> AWSAuthService:
    auth = AWSAuthService()
    creds = AWSCredentialsContainer(
        access_key_id="AKIAIOSFODNN7EXAMPLE",
        secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="ap-south-1",
    )
    identity = AWSIdentity(
        account_id="082229155432",
        arn="arn:aws:iam::082229155432:user/cloud-chat-deploy",
        user_id="AIDAEXAMPLE",
        region="ap-south-1",
        auth_method=AWSAuthMethod.ACCESS_KEY,
        is_valid=True,
    )
    auth.set_active_credentials(creds, identity)
    return auth


def _make_zip_b64(filename: str = "index.py", content: str = "def handler(e, c): return 'ok'") -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(filename, content)
    return base64.b64encode(buf.getvalue()).decode("ascii")


# ---------------------------------------------------------------------------
# 1. AI Parsing & Validation
# ---------------------------------------------------------------------------

def test_lambda_ai_parser_requests_clarification_when_code_missing():
    parser = AIInfrastructureParser()
    model = InterpretedInfrastructure(
        service=AWSService.LAMBDA,
        region="ap-south-1",
        user_request="Create a Python 3.12 Lambda function named data-processor.",
        service_specs=[
            ServiceResourceItem(
                logical_id="fn1",
                service=AWSService.LAMBDA,
                config={"function_name": "data-processor", "runtime": "python3.12"},
            )
        ],
    )
    parser._enforce_multi_service_rules(model, model.user_request)
    assert model.requires_clarification is True
    assert "Lambda deployment code or container image required" in model.missing_information


def test_lambda_spec_validation_runtime_arch_and_name():
    with pytest.raises(ValueError, match="Unsupported Lambda runtime"):
        LambdaSpec(function_name="fn1", runtime="ruby3.2")
    with pytest.raises(ValueError, match="Invalid Lambda architecture"):
        LambdaSpec(function_name="fn1", architecture="mips64")
    with pytest.raises(ValueError, match="Invalid Lambda function_name"):
        LambdaSpec(function_name="bad function name!")

    node_spec = LambdaSpec(
        function_name="node-api-handler",
        description="Node.js 20 API handler",
        runtime="nodejs20.x",
        architecture="arm64",
        memory_size=512,
        timeout=60,
        ephemeral_storage_mb=1024,
        zip_bytes_b64=_make_zip_b64("index.js", "exports.handler = async () => ({statusCode: 200});"),
    )
    assert node_spec.runtime == "nodejs20.x"
    assert node_spec.architecture == "arm64"
    assert node_spec.ephemeral_storage_mb == 1024


# ---------------------------------------------------------------------------
# 2. Planner Validation & Least-Privilege IAM Scan
# ---------------------------------------------------------------------------

def test_lambda_planner_validates_role_vpc_and_least_privilege_iam():
    planner = InfrastructurePlanner()

    # Missing role & mismatched VPC config fails validation
    bad = InterpretedInfrastructure(
        service=AWSService.LAMBDA,
        region="ap-south-1",
        user_request="Create lambda",
        service_specs=[
            ServiceResourceItem(
                logical_id="fn1",
                service=AWSService.LAMBDA,
                config={
                    "function_name": "bad-fn",
                    "inline_code": "def handler(e, c): return 'ok'",
                    "subnet_ids": ["subnet-1"],  # Missing security_group_ids
                },
            )
        ],
    )
    bad_res = planner.plan(bad)
    assert bad_res.readiness == PlannerReadinessStatus.VALIDATION_FAILED
    assert any("execution IAM role" in e for e in bad_res.validation_errors)
    assert any("both subnets and security groups" in e for e in bad_res.validation_errors)

    # Broad AdministratorAccess is flagged by security scan
    overperm = NormalizedInfrastructureSpec(
        service=AWSService.MULTI_SERVICE,
        region="ap-south-1",
        user_request="Create lambda",
        service_specs=[
            ServiceResourceItem(
                logical_id="role1",
                service=AWSService.IAM,
                config={
                    "name": "overperm-role",
                    "assume_role_service": "lambda.amazonaws.com",
                    "managed_policy_arns": ["arn:aws:iam::aws:policy/AdministratorAccess"],
                },
            )
        ],
    )
    scan = scan_multi_service_spec(overperm)
    assert any(f.rule_id == "IAM_OVERPERMISSIVE" for f in scan.unresolved_findings)

    # Valid scoped Lambda + IAM role passes planning
    good = InterpretedInfrastructure(
        service=AWSService.MULTI_SERVICE,
        region="ap-south-1",
        user_request="Create lambda",
        service_specs=[
            ServiceResourceItem(
                logical_id="role1",
                service=AWSService.IAM,
                config={
                    "name": "scoped-lambda-role",
                    "assume_role_service": "lambda.amazonaws.com",
                    "managed_policy_arns": ["arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"],
                    "create_instance_profile": False,
                },
            ),
            ServiceResourceItem(
                logical_id="fn1",
                service=AWSService.LAMBDA,
                config={
                    "function_name": "scoped-fn",
                    "runtime": "python3.12",
                    "architecture": "arm64",
                    "memory_size": 256,
                    "timeout": 45,
                    "ephemeral_storage_mb": 1024,
                    "role_ref": "role1",
                    "zip_bytes_b64": _make_zip_b64(),
                },
            ),
        ],
    )
    good_res = planner.plan(good)
    assert good_res.readiness == PlannerReadinessStatus.READY
    tf_plan = Boto3Deployer(auth_service=_make_auth()).build_plan("dep-lam-1", good_res.normalized_spec)
    assert any(a["type"] == "aws_lambda_function" for a in tf_plan.actions)
    assert len(tf_plan.security_scan.unresolved_findings) == 0


# ---------------------------------------------------------------------------
# 3. Boto3 Deployment (ZIP package, Architecture, Ephemeral, VPC, CREATE-ONLY)
# ---------------------------------------------------------------------------

def test_deploy_lambda_item_zip_package_create_only():
    lam_mock = MagicMock()
    lam_mock.create_function.return_value = {
        "FunctionArn": "arn:aws:lambda:ap-south-1:082229155432:function:zip-fn"
    }
    zip_b64 = _make_zip_b64()
    item = ServiceResourceItem(
        logical_id="fn1",
        service=AWSService.LAMBDA,
        config={
            "function_name": "zip-fn",
            "description": "ZIP-packaged function",
            "runtime": "python3.12",
            "architecture": "arm64",
            "memory_size": 256,
            "timeout": 60,
            "ephemeral_storage_mb": 1024,
            "role_ref": "role1",
            "zip_bytes_b64": zip_b64,
            "environment": {"API_SECRET": "super-secret-value"},
            "subnet_ids": ["subnet-a"],
            "security_group_ids": ["sg-1"],
            "tags": {"Env": "Test"},
        },
    )
    ref_map = {"role1": "arn:aws:iam::082229155432:role/scoped-lambda-role"}
    logs = []
    recorded = []
    deploy_lambda_item(
        lam_mock,
        item,
        ref_map,
        lambda t, rid, addr: recorded.append((t, rid, addr)),
        lambda s, m: logs.append(f"[{s}] {m}"),
        iam_retry_attempts=1,
        iam_retry_delay=0,
    )
    kw = lam_mock.create_function.call_args.kwargs
    assert kw["Runtime"] == "python3.12"
    assert kw["Architectures"] == ["arm64"]
    assert kw["EphemeralStorage"] == {"Size": 1024}
    assert kw["VpcConfig"] == {"SubnetIds": ["subnet-a"], "SecurityGroupIds": ["sg-1"]}
    assert kw["Code"]["ZipFile"] == base64.b64decode(zip_b64)
    assert "super-secret-value" not in "\n".join(logs)
    assert recorded == [("lambda_function", "zip-fn", "aws_lambda_function.fn1")]



def test_deploy_lambda_item_conflict_stops_without_updating_existing_function():
    lam_upd = MagicMock()
    lam_upd.create_function.side_effect = ClientError(
        {
            "Error": {
                "Code": "ResourceConflictException",
                "Message": "Function already exists: cloudchat-lambda-test-20261129",
            }
        },
        "CreateFunction",
    )
    item = ServiceResourceItem(
        logical_id="fn1",
        service=AWSService.LAMBDA,
        config={
            "function_name": "cloudchat-lambda-test-20261129",
            "role_arn": "arn:aws:iam::082229155432:role/cloudchat-lambda-execution",
            "runtime": "python3.12",
            "inline_code": "def handler(event, context): return 'ok'",
        },
    )
    ref_map = {}
    recorded = []
    logs = []

    with pytest.raises(RuntimeError, match="already exists; CREATE-ONLY deployment stopped"):
        deploy_lambda_item(
            lam_upd,
            item,
            ref_map,
            lambda *args: recorded.append(args),
            lambda stage, message: logs.append(message),
            iam_retry_attempts=1,
            iam_retry_delay=0,
        )

    lam_upd.create_function.assert_called_once()
    lam_upd.update_function_code.assert_not_called()
    lam_upd.update_function_configuration.assert_not_called()
    lam_upd.get_function.assert_not_called()
    assert ref_map == {}
    assert recorded == []
    assert any("CREATE-ONLY" in message and "without modifying it" in message for message in logs)


def test_lambda_execution_role_creation_omits_optional_role_tags():
    iam_mock = MagicMock()
    iam_mock.create_role.return_value = {
        "Role": {"Arn": "arn:aws:iam::082229155432:role/cloudchat-lambda-execution"}
    }
    item = ServiceResourceItem(
        logical_id="lambda_role",
        service=AWSService.IAM,
        config={
            "name": "cloudchat-lambda-execution",
            "assume_role_service": "lambda.amazonaws.com",
            "managed_policy_arns": [
                "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
            ],
            "tags": {"Environment": "test"},
        },
    )
    ref_map = {}

    deploy_iam_role_item(iam_mock, item, ref_map, lambda *args: None, lambda *args: None)

    assert "Tags" not in iam_mock.create_role.call_args.kwargs
    iam_mock.attach_role_policy.assert_called_once_with(
        RoleName="cloudchat-lambda-execution",
        PolicyArn="arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
    )


# ---------------------------------------------------------------------------
# 4. Verification & Secret Redaction
# ---------------------------------------------------------------------------

def test_lambda_verification_checks_properties_and_redacts_env_values():
    auth = _make_auth()
    lam_mock = MagicMock()
    lam_mock.get_function.return_value = {
        "Configuration": {
            "FunctionName": "zip-fn",
            "State": "Active",
            "Runtime": "python3.12",
            "MemorySize": 256,
            "Timeout": 60,
            "Architectures": ["arm64"],
            "Role": "arn:aws:iam::082229155432:role/scoped-lambda-role",
            "Environment": {"Variables": {"API_SECRET": "super-secret-value", "LOG_LEVEL": "INFO"}},
            "VpcConfig": {"SubnetIds": ["subnet-a"], "SecurityGroupIds": ["sg-1"]},
        },
        "Tags": {"Env": "Test"},
    }
    spec = NormalizedInfrastructureSpec(
        service=AWSService.LAMBDA,
        region="ap-south-1",
        user_request="Create lambda",
        service_specs=[
            ServiceResourceItem(
                logical_id="fn1",
                service=AWSService.LAMBDA,
                config={
                    "function_name": "zip-fn",
                    "runtime": "python3.12",
                    "architecture": "arm64",
                    "memory_size": 256,
                    "timeout": 60,
                    "environment": {"API_SECRET": "super-secret-value", "LOG_LEVEL": "INFO"},
                    "subnet_ids": ["subnet-a"],
                    "security_group_ids": ["sg-1"],
                    "tags": {"Env": "Test"},
                },
            )
        ],
    )
    with patch.object(auth, "get_boto3_client", return_value=lam_mock):
        verifier = AWSVerificationService(auth_service=auth)
        report = verifier.verify_deployment(
            deployment_id="dep-lam-verif",
            spec=spec,
            resource_ids=["zip-fn"],
            expected_account_id="082229155432",
            expected_region="ap-south-1",
        )

    assert report.verification_status == VerificationStatus.VERIFIED
    prop_names = {c.property_name for c in report.checks}
    assert "Runtime" in prop_names
    assert "Memory Size" in prop_names
    assert "Timeout" in prop_names
    assert "Architecture" in prop_names
    assert "Execution Role" in prop_names
    assert "Environment Keys" in prop_names
    assert "VPC Configuration" in prop_names
    assert "Function Tags" in prop_names
    # Secret values must NEVER appear anywhere in verification output
    assert "super-secret-value" not in str(report.model_dump())


# ---------------------------------------------------------------------------
# 5. Cleanup Scope, Approval & History Preservation
# ---------------------------------------------------------------------------

def test_lambda_cleanup_requires_approval_and_preserves_external_roles(tmp_path: Path, monkeypatch):
    import services.deployment_service as dep_svc_mod
    monkeypatch.setattr(
        dep_svc_mod,
        "config",
        replace(app_config.config, enable_mock_mode=False, enable_real_boto3_deploy=True),
    )

    db_path = tmp_path / "test_lambda.db"
    init_db(db_path)
    repo = DeploymentRepository(db_path=db_path)
    auth = _make_auth()

    rec = DeploymentRecord(
        deployment_id="dep-lam-clean",
        user_request="Create lambda with external role",
        service="lambda",
        status=DeploymentStatus.COMPLETED,
        approval_status=ApprovalStatus.APPROVED,
        execution_mode="real",
        aws_account_id="082229155432",
        aws_region="ap-south-1",
        aws_resource_ids=["zip-fn"],  # Only the function was created by this deployment
        normalized_spec={
            "service": "lambda",
            "region": "ap-south-1",
            "service_specs": [
                {
                    "logical_id": "fn1",
                    "service": "lambda",
                    "config": {
                        "function_name": "zip-fn",
                        "role_arn": "arn:aws:iam::082229155432:role/shared-external-role",
                    },
                }
            ],
        },
    )
    repo.create(rec)
    perm_ok = MagicMock()
    perm_ok.check_cleanup_readiness.return_value = MagicMock(ready=True)
    svc = DeploymentService(repository=repo, auth_service=auth, permission_service=perm_ok)

    with pytest.raises(ApprovalError):
        svc.cleanup_deployment("dep-lam-clean", approved=False)

    lam_mock = MagicMock()
    iam_mock = MagicMock()
    with patch.object(auth, "get_boto3_client", side_effect=lambda s, **kw: lam_mock if s == "lambda" else iam_mock):
        res = svc.cleanup_deployment("dep-lam-clean", approved=True)

    assert res["overall_status"] == "CLEANED_UP"
    lam_mock.delete_function.assert_called_once_with(FunctionName="zip-fn")
    iam_mock.delete_role.assert_not_called()
    assert repo.get("dep-lam-clean") is not None
