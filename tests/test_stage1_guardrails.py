from unittest.mock import MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from config import AppConfig
from core.exceptions import ApprovalError
from core.models import (
    AMIResolutionResult,
    ApprovalStatus,
    AWSIdentity,
    AWSService,
    DeploymentRecord,
    DeploymentStatus,
    NormalizedEC2Spec,
    NormalizedInfrastructureSpec,
    ServiceResourceItem,
)
from database.db import init_db
from database.repository import DeploymentRepository
from services.aws_auth_service import AWSAuthService, AWSCredentialsContainer
from services.aws_permission_service import (
    STAGE1_REQUIRED_ACTIONS,
    AWSPermissionService,
    build_stage1_simulation_groups,
    validate_stage1_iam_names,
)
from services.boto3_deployer import Boto3Deployer, spec_hash
from services.deployment_service import DeploymentService


def _make_auth(account_id: str = "082229155432", region: str = "ap-south-1") -> AWSAuthService:
    auth = AWSAuthService()
    creds = AWSCredentialsContainer(profile_name="cloud-chat-deploy", region=region)
    ident = AWSIdentity(
        account_id=account_id,
        arn=f"arn:aws:sts::{account_id}:assumed-role/CloudChatTerraformDeployRole/sess",
        user_id="AROAXYZ",
        region=region,
        is_valid=True,
    )
    auth.set_active_credentials(creds, ident)
    return auth


def _make_stage1_spec(
    name: str = "cc-stage1-app",
    instance_type: str = "t3.micro",
    region: str = "ap-south-1",
    service_specs=None,
) -> NormalizedInfrastructureSpec:
    return NormalizedInfrastructureSpec(
        region=region,
        resources=[
            NormalizedEC2Spec(
                name=name,
                instance_type=instance_type,
                region=region,
                ami=AMIResolutionResult(ami_id="ami-0123456789abcdef0", status="resolved"),
            )
        ],
        service_specs=service_specs or [],
        user_request=f"Deploy {name}",
    )


def _setup_service(tmp_path, spec: NormalizedInfrastructureSpec, dep_id: str = "dep-stage1-001"):
    db_file = tmp_path / f"{dep_id}.db"
    init_db(db_file)
    repo = DeploymentRepository(db_path=db_file)
    h = spec_hash(spec)
    repo.create(
        DeploymentRecord(
            deployment_id=dep_id,
            user_request=spec.user_request,
            approval_status=ApprovalStatus.APPROVED,
            plan_hash=h,
            normalized_spec=spec.model_dump(mode="json"),
            aws_account_id="082229155432",
            aws_region="ap-south-1",
        )
    )
    auth = _make_auth()
    deployer_mock = MagicMock(spec=Boto3Deployer)
    deployer_mock.auth_service = auth
    deployer_mock.deploy_ec2.return_value = {
        "status": "SUCCEEDED",
        "instance_id": "i-0abc123",
        "security_group_id": "sg-0abc123",
        "resource_ids": ["i-0abc123", "sg-0abc123"],
        "state_resources": [],
        "logs": "ok",
    }
    svc = DeploymentService(
        repository=repo,
        auth_service=auth,
        boto3_deployer=deployer_mock,
        permission_service=AWSPermissionService(auth_service=auth),
    )
    return svc, repo, auth, deployer_mock, h


def _policy_sim(allowed_role_arn: str = "", allowed_profile_arn: str = "", deny_actions=None):
    deny_set = set(deny_actions or [])

    def _sim(**kwargs):
        actions = kwargs.get("ActionNames", [])
        resources = kwargs.get("ResourceArns", ["*"])
        evals = []
        for act in actions:
            for res in resources:
                dec = "allowed"
                if act in deny_set:
                    dec = "implicitDeny"
                elif allowed_role_arn and ":role/" in res and res != allowed_role_arn:
                    dec = "implicitDeny"
                elif allowed_profile_arn and ":instance-profile/" in res and res != allowed_profile_arn:
                    dec = "implicitDeny"
                evals.append({"EvalActionName": act, "EvalResourceName": res, "EvalDecision": dec})
        return {"EvaluationResults": evals, "IsTruncated": False}

    return _sim


def test_stage1_permission_gate_covers_all_46_actions():
    groups = build_stage1_simulation_groups("082229155432", "ap-south-1")
    covered = {a for g in groups for a in g.actions}
    required = {a for a, _ in STAGE1_REQUIRED_ACTIONS}
    assert len(required) == 46
    assert required == covered


def test_stage1_valid_name_routes_to_deploy_ec2(tmp_path, monkeypatch):
    spec = _make_stage1_spec(name="cc-stage1-app", instance_type="t3.micro", region="ap-south-1")
    svc, repo, auth, deployer_mock, h = _setup_service(tmp_path, spec, dep_id="dep-stage1-valid")
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = _policy_sim(
        allowed_role_arn="arn:aws:iam::082229155432:role/cc-stage1-app-role-depstage",
        allowed_profile_arn="arn:aws:iam::082229155432:instance-profile/cc-stage1-app-profile-depstage",
    )
    with patch.object(auth, "get_boto3_client", return_value=iam_mock), patch.object(
        svc, "verify_deployment", return_value={"overall_status": "VERIFIED"}
    ):
        res = svc.execute_stage1_deployment(
            "dep-stage1-valid",
            spec,
            h,
            require_per_resource_approval=False,
        )

    assert res["status"] == "SUCCEEDED"
    deployer_mock.deploy_ec2.assert_called_once()
    deployer_mock.deploy_stack.assert_not_called()


def test_stage1_invalid_resource_name_blocks_and_skips_boto3(tmp_path, monkeypatch):
    spec = _make_stage1_spec(name="web-server")
    svc, repo, auth, deployer_mock, h = _setup_service(tmp_path, spec, dep_id="dep-stage1-badname")
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    with pytest.raises(ApprovalError, match="must start with 'cc-stage1-'"):
        svc.execute_stage1_deployment("dep-stage1-badname", spec, h)

    deployer_mock.deploy_ec2.assert_not_called()
    deployer_mock.deploy_stack.assert_not_called()
    assert repo.get("dep-stage1-badname").status == DeploymentStatus.FAILED


def test_stage1_iam_name_over_64_chars_rejected():
    long_name = "cc-stage1-" + ("a" * 45)
    ok, role_name, profile_name, err = validate_stage1_iam_names(long_name, "dep-stage1-1234")
    assert ok is False
    assert "64-char" in err
    assert len(profile_name) > 64


def test_stage1_rejects_multi_service_service_specs(tmp_path, monkeypatch):
    svc_item = ServiceResourceItem(
        logical_id="bad_iam",
        service=AWSService.IAM,
        config={"name": "cc-stage1-app-role-00000000"},
    )
    spec = _make_stage1_spec(name="cc-stage1-app", service_specs=[svc_item])
    svc, repo, auth, deployer_mock, h = _setup_service(tmp_path, spec, dep_id="dep-stage1-stack")
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    with pytest.raises(ApprovalError, match="locked to the dedicated EC2 path"):
        svc.execute_stage1_deployment("dep-stage1-stack", spec, h)

    deployer_mock.deploy_ec2.assert_not_called()
    deployer_mock.deploy_stack.assert_not_called()


def test_stage1_incorrect_instance_type_blocks_and_skips_boto3(tmp_path, monkeypatch):
    spec = _make_stage1_spec(name="cc-stage1-app", instance_type="t3.large")
    svc, repo, auth, deployer_mock, h = _setup_service(tmp_path, spec, dep_id="dep-stage1-type")
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    with pytest.raises(ApprovalError, match="instance_type must be 't3.micro'"):
        svc.execute_stage1_deployment("dep-stage1-type", spec, h)

    deployer_mock.deploy_ec2.assert_not_called()
    deployer_mock.deploy_stack.assert_not_called()


def test_stage1_incorrect_region_blocks_and_skips_boto3(tmp_path, monkeypatch):
    spec = _make_stage1_spec(name="cc-stage1-app", region="us-east-1")
    svc, repo, auth, deployer_mock, h = _setup_service(tmp_path, spec, dep_id="dep-stage1-reg")
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    with pytest.raises(ApprovalError, match="region must be 'ap-south-1'"):
        svc.execute_stage1_deployment("dep-stage1-reg", spec, h)

    deployer_mock.deploy_ec2.assert_not_called()
    deployer_mock.deploy_stack.assert_not_called()


def test_stage1_role_arn_mismatch_blocks_and_skips_boto3(tmp_path, monkeypatch):
    spec = _make_stage1_spec(name="cc-stage1-app")
    svc, repo, auth, deployer_mock, h = _setup_service(tmp_path, spec, dep_id="dep-stage1-rolemis")
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = _policy_sim(
        allowed_role_arn="arn:aws:iam::082229155432:role/some-other-role",
    )
    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        with pytest.raises(ApprovalError, match="Pre-deployment AWS permission gate blocked"):
            svc.execute_stage1_deployment("dep-stage1-rolemis", spec, h)

    deployer_mock.deploy_ec2.assert_not_called()
    deployer_mock.deploy_stack.assert_not_called()


def test_stage1_instance_profile_arn_mismatch_blocks_and_skips_boto3(tmp_path, monkeypatch):
    spec = _make_stage1_spec(name="cc-stage1-app")
    svc, repo, auth, deployer_mock, h = _setup_service(tmp_path, spec, dep_id="dep-stage1-profmis")
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = _policy_sim(
        allowed_profile_arn="arn:aws:iam::082229155432:instance-profile/some-other-profile",
    )
    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        with pytest.raises(ApprovalError, match="Pre-deployment AWS permission gate blocked"):
            svc.execute_stage1_deployment("dep-stage1-profmis", spec, h)

    deployer_mock.deploy_ec2.assert_not_called()
    deployer_mock.deploy_stack.assert_not_called()


def test_stage1_permission_gate_blocked_skips_boto3(tmp_path, monkeypatch):
    spec = _make_stage1_spec(name="cc-stage1-app")
    svc, repo, auth, deployer_mock, h = _setup_service(tmp_path, spec, dep_id="dep-stage1-denied")
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = _policy_sim(deny_actions={"ec2:DeleteVpc"})
    with patch.object(auth, "get_boto3_client", return_value=iam_mock):
        with pytest.raises(ApprovalError, match="Pre-deployment AWS permission gate blocked"):
            svc.execute_stage1_deployment("dep-stage1-denied", spec, h)

    deployer_mock.deploy_ec2.assert_not_called()
    deployer_mock.deploy_stack.assert_not_called()


def test_stage1_permission_gate_unverified_skips_boto3(tmp_path, monkeypatch):
    spec = _make_stage1_spec(name="cc-stage1-app")
    svc, repo, auth, deployer_mock, h = _setup_service(tmp_path, spec, dep_id="dep-stage1-unver")
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: True)

    iam_mock = MagicMock()
    iam_mock.simulate_principal_policy.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied", "Message": "Simulate denied"}},
        "SimulatePrincipalPolicy",
    )
    ec2_mock = MagicMock()
    with patch.object(auth, "get_boto3_client", side_effect=lambda s, **kw: iam_mock if s == "iam" else ec2_mock):
        with pytest.raises(ApprovalError, match="Pre-deployment AWS permission gate blocked"):
            svc.execute_stage1_deployment("dep-stage1-unver", spec, h)

    deployer_mock.deploy_ec2.assert_not_called()
    deployer_mock.deploy_stack.assert_not_called()


def test_stage1_mock_deployment_workflow_works(tmp_path, monkeypatch):
    spec = _make_stage1_spec(name="cc-stage1-app", instance_type="t3.micro", region="ap-south-1")
    svc, repo, auth, deployer_mock, h = _setup_service(tmp_path, spec, dep_id="dep-stage1-mock")
    monkeypatch.setattr(AppConfig, "is_real_deployment_allowed", lambda self: False)
    res = svc.execute_stage1_deployment("dep-stage1-mock", spec, h)
    assert res["status"] == "COMPLETED (MOCK)"
    assert res["execution_mode"] == "mock"
    deployer_mock.deploy_ec2.assert_not_called()
